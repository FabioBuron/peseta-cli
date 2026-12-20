"""Hard Eval II: fuzzing Hypothesis (max_examples=500) y casos borde de dominio."""

from __future__ import annotations

import itertools
import json
import time
from datetime import date, timedelta
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from peseta_cli.services.insurance import validate_safe_output_path
from peseta_core.data import load_curated_gas_tariffs, load_curated_telco_offers
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import (
    ElectricityTariff,
    HourlyConsumptionPoint,
    HourlyPricePoint,
    simulate_bill,
)
from peseta_core.gas.models import DEFAULT_PCS_KWH_PER_M3, GasTariff, infer_gas_toll
from peseta_core.gas.qr import parse_cnmc_gas_qr
from peseta_core.gas.simulator import simulate_gas_bill
from peseta_core.insurance.cancellation import (
    CancellationLetterInput,
    generate_cancellation_letter,
)
from peseta_core.insurance.grounding import verify_grounding
from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import InsuranceError
from peseta_core.privacy import assert_no_pii, redact_pii
from peseta_core.telco.models import (
    MobileLineRequirement,
    TelcoError,
    TelcoOptimizationRequest,
    TelcoTariffOffer,
)
from peseta_core.telco.optimizer import _solve_lines_for_base, optimize_telco_bundle

pytestmark = pytest.mark.unit


def _make_dni(num: int) -> str:
    letters = "TRWAGMYFPDXBNJZSQVHLCKE"
    return f"{num:08d}{letters[num % 23]}"


def _make_nie(prefix: str, num: int) -> str:
    letters = "TRWAGMYFPDXBNJZSQVHLCKE"
    digit = {"X": 0, "Y": 1, "Z": 2}[prefix]
    return f"{prefix}{num:07d}{letters[(digit * 10_000_000 + num) % 23]}"


def _make_spanish_iban(bban20: str) -> str:
    rearranged = f"{bban20}142800"
    rem = int(rearranged) % 97
    check = 98 - rem
    return f"ES{check:02d}{bban20}"


# ---------------------------------------------------------------------------
# 1. Electricity 2.0TD: DST, negative PVPC, Bono Social, 5 territories
# ---------------------------------------------------------------------------


def test_electricity_dst_23h_and_25h_days_simulate_cleanly() -> None:
    tariff = ElectricityTariff(
        offer_id="pvpc-test",
        marketer="COR",
        tariff_name="PVPC",
        mode="pvpc",
        power_p1_eur_kw_year=Decimal("27.00"),
        power_p2_eur_kw_year=Decimal("1.50"),
    )
    for day, expected_hours in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
        local_hours = hours_in_local_day(day, MADRID_TZ)
        assert len(local_hours) == expected_hours
        cons = [HourlyConsumptionPoint(ts_utc=h, kwh=Decimal("0.5")) for h in local_hours]
        prices = [HourlyPricePoint(ts_utc=h, price_eur_kwh=Decimal("0.12")) for h in local_hours]
        res = simulate_bill(
            tariff=tariff,
            start_date=day,
            end_date=day,
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            hourly_consumption=cons,
            hourly_prices=prices,
        )
        assert res.total_kwh == Decimal("0.5") * expected_hours
        assert res.total_eur > Decimal("0")


def test_electricity_negative_pvpc_and_bono_social_clamp_and_cap_warning() -> None:
    tariff = ElectricityTariff(
        offer_id="pvpc-neg",
        marketer="COR",
        tariff_name="PVPC",
        mode="pvpc",
        power_p1_eur_kw_year=Decimal("27.00"),
        power_p2_eur_kw_year=Decimal("1.50"),
    )
    day = date(2026, 4, 15)
    local_hours = hours_in_local_day(day, MADRID_TZ)
    cons = [HourlyConsumptionPoint(ts_utc=h, kwh=Decimal("5.0")) for h in local_hours]
    # Precios fuertemente negativos para forzar sub_power + sub_energy < 0
    prices = [HourlyPricePoint(ts_utc=h, price_eur_kwh=Decimal("-0.05")) for h in local_hours]
    res = simulate_bill(
        tariff=tariff,
        start_date=day,
        end_date=day,
        contracted_power_p1_kw=Decimal("3.0"),
        contracted_power_p2_kw=Decimal("3.0"),
        hourly_consumption=cons,
        hourly_prices=prices,
        bono_social_active=True,
        bono_social_discount_rate=Decimal("0.425"),
    )
    assert res.bono_social_discount_eur == Decimal("0.00")
    assert res.iee_eur == Decimal("0.00")
    assert any("RD 897/2017" in w for w in res.warnings)
    assert any("financiación obligatoria" in w for w in res.warnings)


def test_electricity_zero_pvpc_territories_and_edge_periods() -> None:
    tariff = ElectricityTariff(
        offer_id="fija-edge",
        marketer="Demo",
        tariff_name="Fija",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("30.00"),
        power_p2_eur_kw_year=Decimal("10.00"),
        energy_p1_eur_kwh=Decimal("0.00"),
        energy_p2_eur_kwh=Decimal("0.00"),
        energy_p3_eur_kwh=Decimal("0.00"),
    )
    for territory in ("PENINSULA_BALEARES", "CANARIAS", "CEUTA", "MELILLA"):
        for power_kw in (Decimal("4.6"), Decimal("12.0")):
            res = simulate_bill(
                tariff=tariff,
                start_date=date(2024, 2, 29),
                end_date=date(2024, 2, 29),
                contracted_power_p1_kw=power_kw,
                contracted_power_p2_kw=Decimal("0.0"),
                territory=territory,  # type: ignore[arg-type]
                consumption_p1_kwh=Decimal("0"),
                consumption_p2_kwh=Decimal("0"),
                consumption_p3_kwh=Decimal("0"),
            )
            assert res.billing_days == 1
            assert res.total_kwh == Decimal("0")
            assert res.total_eur >= Decimal("0")


@settings(max_examples=500, deadline=None)
@given(
    k1=st.decimals(min_value=0, max_value=500, places=2, allow_nan=False, allow_infinity=False),
    k_extra=st.decimals(
        min_value=0, max_value=500, places=2, allow_nan=False, allow_infinity=False
    ),
)
def test_hypothesis_electricity_bill_monotonic_in_consumption(
    k1: Decimal, k_extra: Decimal
) -> None:
    tariff = ElectricityTariff(
        offer_id="hyp-e",
        marketer="Demo",
        tariff_name="Fija",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("35.00"),
        power_p2_eur_kw_year=Decimal("12.00"),
        energy_p1_eur_kwh=Decimal("0.15"),
        energy_p2_eur_kwh=Decimal("0.15"),
        energy_p3_eur_kwh=Decimal("0.15"),
    )
    r_low = simulate_bill(
        tariff=tariff,
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=k1,
        consumption_p2_kwh=Decimal("0"),
        consumption_p3_kwh=Decimal("0"),
    )
    r_hi = simulate_bill(
        tariff=tariff,
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=k1 + k_extra,
        consumption_p2_kwh=Decimal("0"),
        consumption_p3_kwh=Decimal("0"),
    )
    assert r_hi.total_eur >= r_low.total_eur
    assert r_low.total_eur >= Decimal("0")


# ---------------------------------------------------------------------------
# 2. Gas Natural TUR & QR CNMC
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwh_year", "expected_toll"),
    [
        (Decimal("4999.99"), "RL1"),
        (Decimal("5000.00"), "RL1"),
        (Decimal("5000.01"), "RL2"),
        (Decimal("15000.00"), "RL2"),
        (Decimal("15000.01"), "RL3"),
        (Decimal("50000.00"), "RL3"),
    ],
)
def test_gas_toll_exact_boundaries(kwh_year: Decimal, expected_toll: str) -> None:
    toll, warn = infer_gas_toll(kwh_year)
    assert toll == expected_toll
    assert warn is None


def _make_cups(digits16: str) -> str:
    alphabet = "TRWAGMYFPDXBNJZSQVHLCKE"
    rem = int(digits16) % 529
    q, r = divmod(rem, 23)
    return f"ES{digits16}{alphabet[q]}{alphabet[r]}"


def test_gas_double_encoded_qr_and_leap_period_and_zero_m3() -> None:
    cups = _make_cups("0217010000000001")
    # Double-encoded comma (%252C) and slash (%252F) in dates/consumption
    url = (
        "https://comparador.cnmc.gob.es/comparador/QRE"
        f"?cups={cups}%20&cp=28001&finF=29%252F02%252F2024&iniF=01%252F03%252F2023"
        "&m3=0%252C0&pcs=11%252C85&peaje=RL.1"
    )
    inv = parse_cnmc_gas_qr(url)
    assert inv.billing_days == 366
    assert inv.consumption_kwh == Decimal("0.00")
    assert inv.inferred_toll == "RL1"

    tur_rl1 = next(t for t in load_curated_gas_tariffs() if t.toll == "RL1")
    sim_1d = simulate_gas_bill(
        tariff=tur_rl1,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 1),
        consumption_kwh=Decimal("0"),
    )
    assert sim_1d.billing_days == 1
    assert sim_1d.total_eur > Decimal("0")


@settings(max_examples=500, deadline=None)
@given(
    m3=st.decimals(min_value=0, max_value=4000, places=2, allow_nan=False, allow_infinity=False),
    extra_m3=st.decimals(
        min_value=0, max_value=1000, places=2, allow_nan=False, allow_infinity=False
    ),
    pcs=st.decimals(
        min_value=Decimal("9.5"),
        max_value=Decimal("13.5"),
        places=2,
        allow_nan=False,
        allow_infinity=False,
    ),
)
def test_hypothesis_gas_m3_conversion_and_monotonic_cost(
    m3: Decimal, extra_m3: Decimal, pcs: Decimal
) -> None:
    k1 = (m3 * pcs).quantize(Decimal("0.01"))
    k2 = ((m3 + extra_m3) * pcs).quantize(Decimal("0.01"))
    assert k2 >= k1
    assert (Decimal("0") * DEFAULT_PCS_KWH_PER_M3).quantize(Decimal("0.01")) == Decimal("0.00")

    tariff = GasTariff(
        offer_id="hyp-g",
        marketer="COR",
        tariff_name="TUR.1",
        tariff_type="TUR",
        pricing_mode="tur",
        toll="RL1",
        fixed_eur_month=Decimal("3.83"),
        variable_eur_kwh=Decimal("0.052526"),
    )
    b1 = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_kwh=k1,
    )
    b2 = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_kwh=k2,
    )
    assert b2.total_eur >= b1.total_eur


# ---------------------------------------------------------------------------
# 3. Telco DP Optimizer, Worst-Case 10 Lines & Catalog Integrity
# ---------------------------------------------------------------------------


def test_telco_dp_matches_bruteforce_on_small_instances() -> None:
    base = TelcoTariffOffer(
        offer_id="conv-1",
        operator="OpA",
        tariff_name="Conv",
        kind="convergent",
        fiber_mbps=600,
        included_mobile_lines=1,
        mobile_gb=100,
        extra_mobile_line_eur_month=Decimal("8.00"),
        extra_mobile_line_gb=50,
        max_extra_lines=2,
        monthly_eur=Decimal("35.00"),
    )
    mobile_offers = [
        TelcoTariffOffer(
            offer_id="m1",
            operator="OpB",
            tariff_name="M50",
            kind="mobile_only",
            mobile_gb=50,
            monthly_eur=Decimal("6.00"),
        ),
        TelcoTariffOffer(
            offer_id="m2",
            operator="OpB",
            tariff_name="MUnl",
            kind="mobile_only",
            is_unlimited_gb=True,
            monthly_eur=Decimal("15.00"),
        ),
    ]
    lines = [
        MobileLineRequirement(min_gb=20),
        MobileLineRequirement(min_gb=80),
        MobileLineRequirement(min_gb=40),
        MobileLineRequirement(min_gb=200),
    ]
    dp_res = _solve_lines_for_base(
        base_offer=base,
        lines=lines,
        mobile_offers=mobile_offers,
        restrict_operator=None,
        global_needs_5g=False,
        include_promos=False,
    )
    assert dp_res is not None
    dp_total = sum((a.definitive_annual_eur for a in dp_res[0]), start=Decimal("0.00"))

    # Fuerza bruta exhaustiva sobre {inc, ext, std}
    best_bf: Decimal | None = None
    for choices in itertools.product(("inc", "ext", "std"), repeat=len(lines)):
        if choices.count("inc") > base.included_mobile_lines:
            continue
        if choices.count("ext") > base.max_extra_lines:
            continue
        total = Decimal("0.00")
        valid = True
        for req, ch in zip(lines, choices, strict=True):
            if ch == "inc":
                if req.min_gb > 100:
                    valid = False
                    break
            elif ch == "ext":
                if req.min_gb > 50:
                    valid = False
                    break
                total += Decimal("96.00")
            else:
                if req.min_gb <= 50:
                    total += Decimal("72.00")
                else:
                    total += Decimal("180.00")
        if valid and (best_bf is None or total < best_bf):
            best_bf = total
    assert dp_total == best_bf


def test_telco_worst_case_10_heterogeneous_lines_is_fast_and_edge_cases() -> None:
    offers = load_curated_telco_offers()
    lines = [
        MobileLineRequirement(min_gb=1000, needs_5g=True),
        MobileLineRequirement(min_gb=500, needs_5g=True),
        MobileLineRequirement(min_gb=100, needs_5g=True),
        MobileLineRequirement(min_gb=100, needs_5g=False),
        MobileLineRequirement(min_gb=50, needs_5g=True),
        MobileLineRequirement(min_gb=50, needs_5g=False),
        MobileLineRequirement(min_gb=25, needs_5g=False),
        MobileLineRequirement(min_gb=20, needs_5g=False),
        MobileLineRequirement(min_gb=10, needs_5g=False),
        MobileLineRequirement(min_gb=10, needs_5g=False),
    ]
    req = TelcoOptimizationRequest(
        min_fiber_mbps=1000,
        mobile_lines=lines,
        needs_landline=True,
        include_promos=False,
    )
    t0 = time.perf_counter()
    res = optimize_telco_bundle(req, offers)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0, f"telco 10-line worst-case too slow: {elapsed_ms:.1f}ms"
    assert len(res.best_overall.line_assignments) == 10

    # fib=0 + 0 líneas -> ValidationError (wrapping TelcoError)
    with pytest.raises((TelcoError, ValidationError)):
        TelcoOptimizationRequest(min_fiber_mbps=0, mobile_lines=[])

    # 10 líneas sin fibra
    mobile_only = optimize_telco_bundle(
        TelcoOptimizationRequest(min_fiber_mbps=0, mobile_lines=lines),
        offers,
    )
    assert mobile_only.best_overall.fiber_offer is None

    # Restricción imposible -> TelcoError limpio
    only_perm = [o for o in offers if o.permanence_months > 0]
    with pytest.raises(TelcoError):
        optimize_telco_bundle(
            TelcoOptimizationRequest(
                min_fiber_mbps=600,
                mobile_lines=[MobileLineRequirement(min_gb=50)],
                no_permanence_only=True,
            ),
            only_perm,
        )


def test_telco_curated_catalog_integrity() -> None:
    raw = json.loads(
        files("peseta_core.data").joinpath("telco_catalog_curated.json").read_text(encoding="utf-8")
    )
    ids: set[str] = set()
    for item in raw["offers"]:
        offer = TelcoTariffOffer.model_validate(item)
        assert offer.offer_id not in ids, f"Duplicado: {offer.offer_id}"
        ids.add(offer.offer_id)
        assert offer.monthly_eur >= Decimal("0")
        assert 0 <= offer.promo_months <= 12
        assert offer.kind in {"fiber_only", "mobile_only", "convergent"}


# ---------------------------------------------------------------------------
# 4. Insurance Art. 22 LCS, Grounding & Adversarial PII
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expiry", "ref", "exp_1m", "exp_2m", "exp_status"),
    [
        (date(2028, 2, 29), date(2028, 1, 10), date(2028, 1, 29), date(2027, 12, 29), "SAFE"),
        (date(2027, 3, 31), date(2027, 2, 20), date(2027, 2, 28), date(2027, 1, 31), "URGENT"),
        (date(2027, 5, 31), date(2027, 4, 1), date(2027, 4, 30), date(2027, 3, 31), "SAFE"),
        (
            date(2027, 1, 1),
            date(2026, 12, 10),
            date(2026, 12, 1),
            date(2026, 11, 1),
            "WINDOW_CLOSED",
        ),
        (
            date(2027, 6, 15),
            date(2027, 6, 15),
            date(2027, 5, 15),
            date(2027, 4, 15),
            "WINDOW_CLOSED",
        ),
        (date(2025, 1, 1), date(2027, 1, 1), date(2024, 12, 1), date(2024, 11, 1), "WINDOW_CLOSED"),
    ],
)
def test_insurance_art22_trap_dates(
    expiry: date,
    ref: date,
    exp_1m: date,
    exp_2m: date,
    exp_status: str,
) -> None:
    deadlines = calculate_legal_deadlines(expiry, reference_date=ref)
    assert deadlines.policyholder_cancel_deadline == exp_1m
    assert deadlines.insurer_notice_deadline == exp_2m
    assert deadlines.status == exp_status


def test_insurance_grounding_ligatures_midnumber_and_1cent_forgery() -> None:
    page = (
        "Bene\ufb01cios y franqui\u00adcia o\ufb02ine.\n"
        "Prima total anual:\u00a01.234,\n56 EUR\n"
        "Importe base: 492,00 EUR"
    )
    ok_rep = verify_grounding(
        {1: page},
        [
            ("a", "Beneficios y franquicia ofline.", 1),
            ("b", "Prima total anual: 1.234,56 EUR", 1),
        ],
    )
    assert ok_rep.all_verified is True

    forgery_rep = verify_grounding({1: page}, [("c", "Importe base: 492,01 EUR", 1)])
    assert forgery_rep.all_verified is False
    assert forgery_rep.failed_count == 1


def test_adversarial_pii_redaction_and_contract_trap_words() -> None:
    dni = _make_dni(12345678)
    nie = _make_nie("X", 1234567)
    iban = _make_spanish_iban("21000418450200051332")
    iban_3line = f"{iban[:4]}\n    {iban[4:12]}\n    {iban[12:20]} {iban[20:]}"
    sample = (
        f"Prima: 492,00 EUR. Franquicia: 300 EUR. Continente y Contenido. Potencia P1. Peaje RL1.\n"
        f"DNI: {dni[:4]}\u200b {dni[4:8]}-{dni[8:].lower()} NIE: \ufeff{nie.lower()}\n"
        f"IBAN:\n{iban_3line}\n"
        "Tel: +34 612 345 678 / 0034 722-333-444 / 979123456\n"
        "Email: titular@sub.dominio.es\n"
    )
    res = redact_pii(sample)
    red = res.redacted_text
    # Palabras de contrato NO deben ser tachadas
    for trap in ("Prima", "Franquicia", "Continente", "Contenido", "Potencia", "Peaje"):
        assert trap in red
    # Ningún dato sensible debe sobrevivir
    assert_no_pii(red, context="adversarial redaction check")
    types = {f.entity_type for f in res.findings}
    assert {"DNI_NIE", "IBAN", "TELEFONO", "EMAIL"}.issubset(types)


def test_cancellation_letter_path_traversal_symlink_and_null_byte(tmp_path: Path) -> None:
    with pytest.raises(InsuranceError):
        validate_safe_output_path(Path("../../etc/passwd"))
    with pytest.raises(InsuranceError):
        validate_safe_output_path(Path("carta\x00.md"))
    with pytest.raises(InsuranceError):
        validate_safe_output_path(Path("/etc/shadow.txt"))

    real_file = tmp_path / "real.md"
    real_file.write_text("hola", encoding="utf-8")
    link = tmp_path / "evil_link.md"
    link.symlink_to(real_file)
    with pytest.raises(InsuranceError, match="symlink"):
        validate_safe_output_path(link)

    letter = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="Aseguradora Demo",
            ramo="AUTO",
            expiry_date=date.today() + timedelta(days=90),
        )
    )
    assert_no_pii(letter.model_dump_json(), context="letter")
