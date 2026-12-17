"""Tests unitarios de reglas fiscales versionadas, IVA/OMIE, IEE, IGIC/IPSI y bisiestos."""

from datetime import date
from decimal import Decimal

import pytest

from peseta_core.fiscal import (
    get_fiscal_ruleset,
    resolve_vat_rate,
    round_eur,
    split_fiscal_subperiods,
    territory_from_postal_code,
)

pytestmark = pytest.mark.unit


def test_territory_from_postal_code() -> None:
    """Mapea códigos postales peninsulares, baleares, canarios, ceutíes y melillenses."""
    assert territory_from_postal_code("28013") == "PENINSULA_BALEARES"
    assert territory_from_postal_code("07001") == "PENINSULA_BALEARES"
    assert territory_from_postal_code("35001") == "CANARIAS"
    assert territory_from_postal_code("38001") == "CANARIAS"
    assert territory_from_postal_code("51001") == "CEUTA"
    assert territory_from_postal_code("52001") == "MELILLA"
    with pytest.raises(ValueError):
        territory_from_postal_code("2801")


def test_iee_and_bono_social_historical_transitions() -> None:
    """Verifica las transiciones de IEE y bono social de 2023 a 2025+."""
    r2023 = get_fiscal_ruleset(date(2023, 6, 15), "PENINSULA_BALEARES")
    r2024_q1 = get_fiscal_ruleset(date(2024, 2, 1), "PENINSULA_BALEARES")
    r2024_q2 = get_fiscal_ruleset(date(2024, 5, 1), "PENINSULA_BALEARES")
    r2024_h2 = get_fiscal_ruleset(date(2024, 7, 1), "PENINSULA_BALEARES")
    r2025 = get_fiscal_ruleset(date(2025, 1, 1), "PENINSULA_BALEARES")

    assert r2023.iee_rate == Decimal("0.005")
    assert r2024_q1.iee_rate == Decimal("0.025")
    assert r2024_q2.iee_rate == Decimal("0.038")
    assert r2024_h2.iee_rate == Decimal("0.0511269632")
    assert r2025.iee_rate == Decimal("0.0511269632")
    assert r2024_h2.iee_min_eur_mwh == Decimal("1.00")
    assert r2024_h2.bono_social_eur_day == Decimal("0.006282")
    assert r2025.bono_social_eur_day == Decimal("0.012742")


def test_vat_omie_rule_2024_and_2025_return_to_21() -> None:
    """Verifica IVA 5% 2023, regla OMIE 2024 (<=45 vs >45 y <=10 kW) y 21% en 2025+."""
    # 2023: 5% hasta 10 kW, 21% por encima
    r2023 = get_fiscal_ruleset(date(2023, 11, 10), "PENINSULA_BALEARES")
    assert resolve_vat_rate(r2023, date(2023, 11, 10), Decimal("4.6")) == Decimal("0.05")
    assert resolve_vat_rate(r2023, date(2023, 11, 10), Decimal("11.0")) == Decimal("0.21")

    # 2024: febrero 10%, marzo-junio 21%, julio 10%
    feb = date(2024, 2, 15)
    mar = date(2024, 3, 15)
    jun = date(2024, 6, 20)
    jul = date(2024, 7, 10)
    assert resolve_vat_rate(get_fiscal_ruleset(feb, "PENINSULA_BALEARES"), feb, Decimal("4.6")) == (
        Decimal("0.10")
    )
    assert resolve_vat_rate(get_fiscal_ruleset(mar, "PENINSULA_BALEARES"), mar, Decimal("4.6")) == (
        Decimal("0.21")
    )
    assert resolve_vat_rate(get_fiscal_ruleset(jun, "PENINSULA_BALEARES"), jun, Decimal("4.6")) == (
        Decimal("0.21")
    )
    assert resolve_vat_rate(get_fiscal_ruleset(jul, "PENINSULA_BALEARES"), jul, Decimal("4.6")) == (
        Decimal("0.10")
    )

    # Más de 10 kW en julio 2024 -> 21%, pero bono social severo mantiene 10% con <= 10 kW
    assert resolve_vat_rate(
        get_fiscal_ruleset(jul, "PENINSULA_BALEARES"), jul, Decimal("12.0")
    ) == Decimal("0.21")
    assert resolve_vat_rate(
        get_fiscal_ruleset(jun, "PENINSULA_BALEARES"),
        jun,
        Decimal("4.6"),
        bono_social_severe=True,
    ) == Decimal("0.10")
    # Override explícito del OMIE
    assert resolve_vat_rate(
        get_fiscal_ruleset(jul, "PENINSULA_BALEARES"),
        jul,
        Decimal("4.6"),
        omie_prev_month_eur_mwh=Decimal("44.99"),
    ) == Decimal("0.21")

    # 2025+: retorno general al 21%
    d2025 = date(2025, 2, 1)
    assert resolve_vat_rate(
        get_fiscal_ruleset(d2025, "PENINSULA_BALEARES"), d2025, Decimal("3.45")
    ) == Decimal("0.21")


def test_canary_ceuta_melilla_and_subperiod_splitting() -> None:
    """Verifica IGIC/IPSI y el troceado exacto en cambios fiscales y año bisiesto."""
    can = get_fiscal_ruleset(date(2025, 1, 15), "CANARIAS")
    assert resolve_vat_rate(can, date(2025, 1, 15), Decimal("4.6")) == Decimal("0.00")
    assert resolve_vat_rate(can, date(2025, 1, 15), Decimal("12.0")) == Decimal("0.03")
    assert can.meter_rental_tax_rate == Decimal("0.07")

    ceu = get_fiscal_ruleset(date(2025, 1, 15), "CEUTA")
    assert ceu.vat_rate == Decimal("0.01")
    assert ceu.meter_rental_tax_rate == Decimal("0.04")

    # Cruce de año bisiesto 2024-12-16 .. 2025-01-15
    leap_subs = split_fiscal_subperiods(date(2024, 12, 16), date(2025, 1, 15), "PENINSULA_BALEARES")
    assert len(leap_subs) == 2
    assert (leap_subs[0].days, leap_subs[0].days_in_year) == (16, 366)
    assert (leap_subs[1].days, leap_subs[1].days_in_year) == (15, 365)

    # Cruce de cambio OMIE en febrero->marzo 2024
    omie_subs = split_fiscal_subperiods(date(2024, 2, 20), date(2024, 3, 10), "PENINSULA_BALEARES")
    assert len(omie_subs) == 2
    assert omie_subs[0].end_date == date(2024, 2, 29)
    assert omie_subs[1].start_date == date(2024, 3, 1)

    # Redondeo ROUND_HALF_UP al céntimo
    assert round_eur(Decimal("10.005")) == Decimal("10.01")
    assert round_eur(Decimal("10.004")) == Decimal("10.00")
