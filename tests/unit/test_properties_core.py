"""Tests basados en propiedades (Hypothesis) de invariantes del núcleo determinista."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from peseta_core.electricity import ElectricityTariff, simulate_bill
from peseta_core.fiscal.rules import Territory
from peseta_core.gas import GasTariff, infer_gas_toll, simulate_gas_bill
from peseta_core.insurance import calculate_legal_deadlines, verify_grounding
from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    redact_pii,
)

pytestmark = pytest.mark.unit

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


@settings(max_examples=100, deadline=None, derandomize=True)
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


@settings(max_examples=100, deadline=None, derandomize=True)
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


@settings(max_examples=100, deadline=None, derandomize=True)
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


@settings(max_examples=100, deadline=None, derandomize=True)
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


@settings(max_examples=100, deadline=None, derandomize=True)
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
