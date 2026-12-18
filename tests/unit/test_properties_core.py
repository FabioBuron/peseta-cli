"""Tests basados en propiedades (Hypothesis) de invariantes del núcleo determinista."""

import os
from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from peseta_core.electricity import ElectricityTariff, simulate_bill
from peseta_core.fiscal.rules import Territory
from peseta_core.fuel import GeoPoint, StationCandidate, optimize_fuel_stops
from peseta_core.gas import GasTariff, infer_gas_toll, simulate_gas_bill
from peseta_core.insurance import calculate_legal_deadlines, verify_grounding
from peseta_core.models import McpToolResponse
from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    redact_pii,
)

pytestmark = pytest.mark.unit

settings.register_profile("ci", max_examples=100, deadline=None, derandomize=True)
settings.register_profile("nightly", max_examples=250, deadline=None, derandomize=True)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))

_TERRITORIES: tuple[Territory, ...] = ("PENINSULA_BALEARES", "CANARIAS", "CEUTA", "MELILLA")


def _is_cent_quantized(value: Decimal) -> bool:
    return value == value.quantize(Decimal("0.01"))


@st.composite
def valid_spanish_dni_nie(draw: st.DrawFn) -> str:
    prefix = draw(st.sampled_from(["", "X", "Y", "Z"]))
    digits = draw(st.integers(min_value=0, max_value=9_999_999 if prefix else 99_999_999))
    if prefix:
        nie_map = {"X": 0, "Y": 1, "Z": 2}
        body = f"{digits:07d}"
        num = int(f"{nie_map[prefix]}{body}")
        return f"{prefix}{body}{DNI_LETTERS[num % 23]}"
    body = f"{digits:08d}"
    return f"{body}{DNI_LETTERS[digits % 23]}"


@st.composite
def valid_spanish_iban(draw: st.DrawFn) -> str:
    bban = draw(st.from_regex(r"[0-9]{20}", fullmatch=True))
    numeric = int(f"{bban}142800")
    check = 98 - (numeric % 97)
    return f"ES{check:02d}{bban}"


@st.composite
def valid_spanish_cups(draw: st.DrawFn) -> str:
    digits16_int = draw(st.integers(min_value=1, max_value=10**15 - 1))
    digits16 = f"{digits16_int:016d}"
    rem = digits16_int % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    return f"ES{digits16}{ctrl}"


@given(
    p1_kw=st.decimals(min_value="1.0", max_value="15.0", places=2),
    p2_kw=st.decimals(min_value="1.0", max_value="15.0", places=2),
    kwh_p1=st.decimals(min_value="0.00", max_value="500.00", places=2),
    kwh_p2=st.decimals(min_value="0.00", max_value="500.00", places=2),
    kwh_p3=st.decimals(min_value="0.00", max_value="500.00", places=2),
    start_d=st.dates(min_value=date(2023, 1, 1), max_value=date(2026, 10, 1)),
    extra_days=st.integers(min_value=0, max_value=90),
    territory=st.sampled_from(_TERRITORIES),
)
def test_prop_electricity_20td_non_negative_quantized_and_monotone(
    p1_kw: Decimal,
    p2_kw: Decimal,
    kwh_p1: Decimal,
    kwh_p2: Decimal,
    kwh_p3: Decimal,
    start_d: date,
    extra_days: int,
    territory: Territory,
) -> None:
    """2.0TD es no negativo, cuantizado al céntimo y monótono en consumo y potencia."""
    end_d = start_d + timedelta(days=extra_days)
    tariff = ElectricityTariff(
        offer_id="prop-elec",
        marketer="PropTest",
        tariff_name="2.0TD 3P",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("26.50"),
        power_p2_eur_kw_year=Decimal("1.20"),
        energy_p1_eur_kwh=Decimal("0.185"),
        energy_p2_eur_kwh=Decimal("0.125"),
        energy_p3_eur_kwh=Decimal("0.085"),
    )
    sim = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=p1_kw,
        contracted_power_p2_kw=p2_kw,
        territory=territory,
        consumption_p1_kwh=kwh_p1,
        consumption_p2_kwh=kwh_p2,
        consumption_p3_kwh=kwh_p3,
    )
    for amount in (
        sim.power_eur,
        sim.energy_eur,
        sim.iee_eur,
        sim.meter_rental_eur,
        sim.vat_eur,
        sim.total_eur,
        sim.annualized_eur,
    ):
        assert amount >= Decimal("0.00")
        assert _is_cent_quantized(amount)

    sim_more_kwh = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=p1_kw,
        contracted_power_p2_kw=p2_kw,
        territory=territory,
        consumption_p1_kwh=kwh_p1 + Decimal("10.00"),
        consumption_p2_kwh=kwh_p2,
        consumption_p3_kwh=kwh_p3,
    )
    assert sim_more_kwh.total_eur >= sim.total_eur

    sim_more_kw = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=p1_kw + Decimal("1.00"),
        contracted_power_p2_kw=p2_kw,
        territory=territory,
        consumption_p1_kwh=kwh_p1,
        consumption_p2_kwh=kwh_p2,
        consumption_p3_kwh=kwh_p3,
    )
    assert sim_more_kw.total_eur >= sim.total_eur

    sim_zero = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=p1_kw,
        contracted_power_p2_kw=p2_kw,
        territory=territory,
        consumption_p1_kwh=Decimal("0"),
        consumption_p2_kwh=Decimal("0"),
        consumption_p3_kwh=Decimal("0"),
    )
    assert sim_zero.energy_eur == Decimal("0.00")
    assert sim_zero.total_eur >= Decimal("0.00")


@given(
    kwh=st.decimals(min_value="0.00", max_value="20000.00", places=2),
    start_d=st.dates(min_value=date(2023, 1, 1), max_value=date(2026, 10, 1)),
    extra_days=st.integers(min_value=0, max_value=120),
    territory=st.sampled_from(_TERRITORIES),
)
def test_prop_gas_tur_non_negative_monotone_and_cent_quantized(
    kwh: Decimal,
    start_d: date,
    extra_days: int,
    territory: Territory,
) -> None:
    """Gas TUR es no negativo, cuantizado al céntimo y monótono respecto al consumo."""
    end_d = start_d + timedelta(days=extra_days)
    tariff = GasTariff(
        offer_id="prop-gas-tur2",
        marketer="COR Referencia (TUR)",
        tariff_name="TUR.2 Prop",
        tariff_type="TUR",
        toll="RL2",
        fixed_eur_month=Decimal("9.52"),
        variable_eur_kwh=Decimal("0.0496"),
    )
    sim = simulate_gas_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        consumption_kwh=kwh,
        territory=territory,
    )
    for amount in (
        sim.fixed_eur,
        sim.variable_eur,
        sim.ieh_eur,
        sim.meter_rental_eur,
        sim.vat_eur,
        sim.total_eur,
        sim.annualized_eur,
    ):
        assert amount >= Decimal("0.00")
        assert _is_cent_quantized(amount)

    sim_more = simulate_gas_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        consumption_kwh=kwh + Decimal("50.00"),
        territory=territory,
    )
    assert sim_more.total_eur >= sim.total_eur

    sim_zero = simulate_gas_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        consumption_kwh=Decimal("0"),
        territory=territory,
    )
    assert sim_zero.variable_eur == Decimal("0.00")
    assert sim_zero.ieh_eur == Decimal("0.00")


def test_gas_toll_frontiers_exhaustive() -> None:
    """Cubre todas las fronteras exactas RL1/RL2/RL3 y aviso > 50.000 kWh."""
    assert infer_gas_toll(Decimal("0")) == ("RL1", None)
    assert infer_gas_toll(Decimal("5000")) == ("RL1", None)
    assert infer_gas_toll(Decimal("5000.01")) == ("RL2", None)
    assert infer_gas_toll(Decimal("5001")) == ("RL2", None)
    assert infer_gas_toll(Decimal("15000")) == ("RL2", None)
    assert infer_gas_toll(Decimal("15000.01")) == ("RL3", None)
    assert infer_gas_toll(Decimal("15001")) == ("RL3", None)
    toll_max, warn_max = infer_gas_toll(Decimal("50000"))
    assert toll_max == "RL3" and warn_max is None
    toll_over, warn_over = infer_gas_toll(Decimal("50000.01"))
    assert toll_over == "RL3" and warn_over is not None


@given(
    expiry_date=st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 12, 31)),
    reference_date=st.dates(min_value=date(1999, 1, 1), max_value=date(2041, 12, 31)),
)
def test_prop_art22_legal_deadlines_strict_order(
    expiry_date: date,
    reference_date: date,
) -> None:
    """Invariante art. 22 LCS: preaviso aseguradora < preaviso tomador < vencimiento."""
    deadlines = calculate_legal_deadlines(expiry_date, reference_date=reference_date)
    assert deadlines.insurer_notice_deadline < deadlines.policyholder_cancel_deadline
    assert deadlines.policyholder_cancel_deadline < deadlines.expiry_date
    days_left = (deadlines.policyholder_cancel_deadline - reference_date).days
    assert deadlines.days_until_cancel_deadline == days_left
    if days_left < 0:
        assert deadlines.status == "WINDOW_CLOSED"
    elif days_left <= 15:
        assert deadlines.status == "URGENT"
    else:
        assert deadlines.status == "SAFE"


@given(
    dni=valid_spanish_dni_nie(),
    iban=valid_spanish_iban(),
    cups=valid_spanish_cups(),
    prefix_txt=st.text(
        alphabet="abcdefghijklmnñopqrstuvwxyzABCDEFGHIJKLMNÑOPQRSTUVWXYZáéíóú€ ",
        min_size=0,
        max_size=24,
    ),
    suffix_txt=st.text(
        alphabet="abcdefghijklmnñopqrstuvwxyzABCDEFGHIJKLMNÑOPQRSTUVWXYZáéíóú€ ",
        min_size=0,
        max_size=24,
    ),
)
def test_prop_pii_redaction_idempotent_and_fail_closed(
    dni: str,
    iban: str,
    cups: str,
    prefix_txt: str,
    suffix_txt: str,
) -> None:
    """Redacta DNI/NIE, IBAN y CUPS aleatorios sin fugas, es idempotente y falla sin exponer."""
    payload = f"{prefix_txt} NIF {dni} IBAN {iban} CUPS {cups} {suffix_txt}"
    red1 = redact_pii(payload)
    assert dni not in red1.redacted_text
    assert iban not in red1.redacted_text
    assert cups not in red1.redacted_text
    assert not contains_pii(red1.redacted_text)
    assert assert_no_pii(red1.redacted_text, context="hypothesis") == red1.redacted_text

    # Idempotencia: redactar dos veces produce exactamente la misma salida sin nuevos hallazgos.
    red2 = redact_pii(red1.redacted_text)
    assert red2.redacted_text == red1.redacted_text
    assert not red2.has_pii

    with pytest.raises(PiiLeakError) as exc_info:
        assert_no_pii(payload, context="hypothesis dirty")
    err_msg = str(exc_info.value)
    assert dni not in err_msg
    assert iban not in err_msg
    assert cups not in err_msg


@given(
    word_a=st.text(alphabet="abcdefghijklmnopqrstuvwxyzáéíóú", min_size=3, max_size=12),
    word_b=st.text(alphabet="abcdefghijklmnopqrstuvwxyzáéíóú", min_size=3, max_size=12),
    cents=st.integers(min_value=100, max_value=99999),
    page_num=st.integers(min_value=1, max_value=8),
)
def test_prop_grounding_whitespace_hyphen_invariance_and_strict_rejection(
    word_a: str,
    word_b: str,
    cents: int,
    page_num: int,
) -> None:
    """Grounding tolera saltos con guion/espacios/\xa0 y rechaza 1 céntimo o página errónea."""
    amount = Decimal(cents) / Decimal("100")
    quote = f"{word_a}{word_b} prima {amount:.2f} EUR"
    page_text = f"Cabecera\n{word_a}-\n   {word_b}\xa0\xa0prima\n  {amount:.2f} EUR\nPie"

    ok = verify_grounding({page_num: page_text}, [("test.field", quote, page_num)])
    assert ok.all_verified and ok.verified_count == 1 and ok.failed_count == 0

    wrong_amount = (Decimal(cents + 1)) / Decimal("100")
    bad_amount_quote = f"{word_a}{word_b} prima {wrong_amount:.2f} EUR"
    bad_amt = verify_grounding({page_num: page_text}, [("test.field", bad_amount_quote, page_num)])
    assert not bad_amt.all_verified and bad_amt.failed_count == 1

    bad_page = verify_grounding({page_num: page_text}, [("test.field", quote, page_num + 1)])
    assert not bad_page.all_verified and bad_page.failed_count == 1


@given(
    territory=st.sampled_from(_TERRITORIES),
    power_kw=st.decimals(min_value="3.45", max_value="14.50", places=2),
    start_d=st.sampled_from(
        [
            date(2024, 2, 26),
            date(2024, 6, 27),
            date(2024, 12, 28),
            date(2025, 1, 15),
        ]
    ),
    bono_discount=st.sampled_from(
        [Decimal("0.00"), Decimal("0.25"), Decimal("0.40"), Decimal("0.65")]
    ),
    kwh=st.decimals(min_value="50.00", max_value="400.00", places=2),
)
def test_prop_fiscal_regimes_bono_social_and_rate_transitions(
    territory: Territory,
    power_kw: Decimal,
    start_d: date,
    bono_discount: Decimal,
    kwh: Decimal,
) -> None:
    """Península, Canarias (IGIC 0% <=10kW vs >10kW), Ceuta/Melilla, Bono Social y saltos IVA."""
    tariff = ElectricityTariff(
        offer_id="prop-fiscal",
        marketer="PropFiscal",
        tariff_name="2.0TD Fiscal",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("26.50"),
        power_p2_eur_kw_year=Decimal("1.20"),
        energy_p1_eur_kwh=Decimal("0.180"),
        energy_p2_eur_kwh=Decimal("0.120"),
        energy_p3_eur_kwh=Decimal("0.080"),
    )
    end_d = start_d + timedelta(days=10)
    no_bono = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=power_kw,
        contracted_power_p2_kw=power_kw,
        territory=territory,
        consumption_p1_kwh=kwh,
        consumption_p2_kwh=kwh,
        consumption_p3_kwh=kwh,
        bono_social_active=False,
        bono_social_discount_rate=Decimal("0.00"),
    )
    with_bono = simulate_bill(
        tariff=tariff,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=power_kw,
        contracted_power_p2_kw=power_kw,
        territory=territory,
        consumption_p1_kwh=kwh,
        consumption_p2_kwh=kwh,
        consumption_p3_kwh=kwh,
        bono_social_active=bono_discount > Decimal("0.00"),
        bono_social_discount_rate=bono_discount,
    )
    assert with_bono.total_eur <= no_bono.total_eur
    assert no_bono.vat_eur >= Decimal("0.00")
    assert _is_cent_quantized(with_bono.total_eur)
    if territory == "CANARIAS" and power_kw <= Decimal("10.00"):
        assert no_bono.vat_eur < no_bono.energy_eur


@given(
    liters=st.decimals(min_value="10.00", max_value="70.00", places=1),
    consumption=st.decimals(min_value="4.0", max_value="12.0", places=1),
    price_low=st.decimals(min_value="1.100", max_value="1.650", places=3),
    extra_km_small=st.decimals(min_value="0.00", max_value="3.00", places=2),
    extra_km_delta=st.decimals(min_value="0.50", max_value="12.00", places=2),
)
def test_prop_fuel_detour_monotonicity_and_zero_detour_dominance(
    liters: Decimal,
    consumption: Decimal,
    price_low: Decimal,
    extra_km_small: Decimal,
    extra_km_delta: Decimal,
) -> None:
    """Mayor desvío/consumo/litros no reduce coste; 0 km más barata domina siempre."""
    origin = GeoPoint(lat=42.0, lon=-4.5, label="Origen")
    dest = GeoPoint(lat=40.4, lon=-3.7, label="Destino")
    price_high = price_low + Decimal("0.050")
    extra_km_large = extra_km_small + extra_km_delta

    cand_zero_cheap = StationCandidate(
        station_id="ZERO-CHEAP",
        rotulo="BARATA EN RUTA",
        municipality="Valladolid",
        province="VALLADOLID",
        lat=41.5,
        lon=-4.3,
        price_eur_l=price_low,
        route_progress=Decimal("0.30"),
        distance_from_origin_km=Decimal("50.0"),
        extra_km=Decimal("0.00"),
        extra_min=Decimal("0.0"),
    )
    cand_near = cand_zero_cheap.model_copy(
        update={
            "station_id": "NEAR",
            "extra_km": extra_km_small,
            "extra_min": Decimal("1.0"),
        }
    )
    cand_far = cand_zero_cheap.model_copy(
        update={
            "station_id": "FAR",
            "extra_km": extra_km_large,
            "extra_min": Decimal("8.0"),
        }
    )
    cand_expensive_detour = cand_zero_cheap.model_copy(
        update={
            "station_id": "EXP-DETOUR",
            "price_eur_l": price_high,
            "extra_km": extra_km_large,
            "extra_min": Decimal("5.0"),
        }
    )

    res = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("240.0"),
        base_duration_min=Decimal("150.0"),
        liters_to_refuel=liters,
        consumption_l_per_100km=consumption,
        candidates=[cand_far, cand_expensive_detour, cand_zero_cheap, cand_near],
    )
    assert res.best_stop is not None
    assert res.best_stop.station_id == "ZERO-CHEAP"
    by_id = {s.station_id: s for s in res.stops}
    assert by_id["FAR"].detour_fuel_cost_eur >= by_id["NEAR"].detour_fuel_cost_eur
    assert by_id["FAR"].net_cost_eur >= by_id["NEAR"].net_cost_eur
    assert by_id["ZERO-CHEAP"].net_cost_eur < by_id["EXP-DETOUR"].net_cost_eur

    res_more_cons = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("240.0"),
        base_duration_min=Decimal("150.0"),
        liters_to_refuel=liters,
        consumption_l_per_100km=consumption + Decimal("2.0"),
        candidates=[cand_far],
    )
    assert res_more_cons.best_stop is not None
    assert res_more_cons.best_stop.net_cost_eur >= by_id["FAR"].net_cost_eur


@given(
    euros=st.integers(min_value=1, max_value=9),
    hundreds=st.integers(min_value=100, max_value=999),
    cents=st.integers(min_value=10, max_value=98),
    page_num=st.integers(min_value=1, max_value=12),
)
def test_prop_grounding_ligatures_european_amounts_and_strict_fuzz(
    euros: int,
    hundreds: int,
    cents: int,
    page_num: int,
) -> None:
    """Fuzzing de grounding con ligaduras PDF, \\u00ad, formato europeo y falsificaciones +0,01."""
    amount_str = f"{euros}.{hundreds},{cents:02d} €"
    tampered_str = f"{euros}.{hundreds},{cents + 1:02d} €"
    page_text = (
        f"Cláusula art. 22 Ley 50/1980:\n"
        f"Co\ufb01abilidad de\u00adfinida con franqui\ufb02cia y prima anual de  {amount_str}\n"
        "con pre-\n  aviso mínimo de un mes."
    )
    quote = f"Cofiabilidad definida con franquiflcia y prima anual de {amount_str} con preaviso"
    res = verify_grounding({page_num: page_text}, [("clause", quote, page_num)])
    assert res.all_verified and res.verified_count == 1

    bad_amt = verify_grounding(
        {page_num: page_text},
        [("clause", quote.replace(amount_str, tampered_str), page_num)],
    )
    assert not bad_amt.all_verified
    bad_page = verify_grounding({page_num: page_text}, [("clause", quote, page_num + 1)])
    assert not bad_page.all_verified


@given(
    dni=valid_spanish_dni_nie(),
    iban=valid_spanish_iban(),
    cups=valid_spanish_cups(),
)
def test_prop_mcp_contract_fail_closed_for_random_pii(dni: str, iban: str, cups: str) -> None:
    """Contratos MCP bloquean cualquier DNI/IBAN/CUPS aleatorio antes de serializar JSON."""
    for leak in (dni, iban, cups):
        env = McpToolResponse[dict[str, str]](
            data={"raw": leak},
            source="hypothesis-mcp",
        )
        with pytest.raises(PiiLeakError):
            env.to_safe_json()
