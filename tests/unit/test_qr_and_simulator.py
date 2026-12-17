"""Tests unitarios del parser QR CNMC, los 8 fixtures, simulador y recomendador de potencia."""

import tomllib
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from peseta_core.data import load_curated_tariffs, load_demo_profile
from peseta_core.electricity import (
    ElectricityError,
    ElectricityTariff,
    HourlyConsumptionPoint,
    HourlyPricePoint,
    QrParseError,
    UnsupportedTariffError,
    compare_tariffs,
    parse_cnmc_qr,
    recommend_optimal_power,
    simulate_bill,
    simulate_qr_invoice,
)
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

QR_FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "qr"

VALID_QR_FIXTURES = (
    "01_standard_20td",
    "02_pvpc_comma_decimals",
    "03_empty_optional_fields",
    "04_bono_social_active",
    "05_tax_bracket_transition",
    "06_leap_year_cross",
    "07_igic_ipsi_territory",
)


@pytest.mark.parametrize("fixture_stem", VALID_QR_FIXTURES)
def test_qr_fixtures_reconcile_to_exact_cent(fixture_stem: str) -> None:
    """Los 7 fixtures válidos cuadran a 0,00 EUR exactos contra su factura QR CNMC."""
    qr_url = (QR_FIXTURES_DIR / f"{fixture_stem}.qr.txt").read_text(encoding="utf-8").strip()
    tariff_data = tomllib.loads(
        (QR_FIXTURES_DIR / f"{fixture_stem}.tariff.toml").read_text(encoding="utf-8")
    )
    tariff = ElectricityTariff.model_validate(tariff_data)

    qr = parse_cnmc_qr(qr_url)
    sim = simulate_qr_invoice(qr, tariff)

    assert abs(sim.total_eur - qr.billed_total_eur) == Decimal("0.00")

    if fixture_stem == "03_empty_optional_fields":
        assert qr.meter_rental_eur is None
        assert any("vacío" in w for w in qr.warnings)
    if fixture_stem == "05_tax_bracket_transition":
        assert len(sim.subperiods) == 2
        assert sim.subperiods[0].vat_rate == Decimal("0.21")
        assert sim.subperiods[1].vat_rate == Decimal("0.10")
    if fixture_stem == "06_leap_year_cross":
        assert len(sim.subperiods) == 2
        assert sim.subperiods[0].days_in_year == 366
        assert sim.subperiods[1].days_in_year == 365
    if fixture_stem == "07_igic_ipsi_territory":
        assert qr.territory == "CANARIAS"
        assert sim.subperiods[0].vat_rate == Decimal("0.00")
        assert sim.subperiods[0].meter_rental_tax_rate == Decimal("0.07")
        assert any("CANARIAS" in w for w in sim.warnings)


def test_qr_non_20td_rejected_with_typed_error() -> None:
    """El fixture 08 de tarifa 3.0TD lanza UnsupportedTariffError."""
    qr_url = (QR_FIXTURES_DIR / "08_non_20td_rejection.qr.txt").read_text(encoding="utf-8").strip()
    with pytest.raises(UnsupportedTariffError):
        parse_cnmc_qr(qr_url)


def test_qr_parser_rejects_malformed_inputs() -> None:
    """El parser QR rechaza dominios no oficiales, CUPS inválidos y fechas invertidas."""
    with pytest.raises(QrParseError):
        parse_cnmc_qr("https://example.com/QRE?cups=ES0021000000000101YY")
    with pytest.raises(QrParseError):
        parse_cnmc_qr(
            "https://comparador.cnmc.gob.es/QRE?cups=ES0021000000000101AA&cp=28013"
            "&iniF=2025-02-01&finF=2025-02-28&pP1=4.6&pP2=4.6&cfP1=1&cfP2=1&cfP3=1&imp=10"
        )
    with pytest.raises(QrParseError):
        parse_cnmc_qr(
            "https://comparador.cnmc.gob.es/QRE?cups=ES0021000000000101YY&cp=28013"
            "&iniF=2025-03-01&finF=2025-02-01&pP1=4.6&pP2=4.6&cfP1=1&cfP2=1&cfP3=1&imp=10"
        )


def test_curated_catalog_and_demo_profile_end_to_end() -> None:
    """El catálogo curado (>=6 tarifas) y demo.json permiten comparar ahorros offline."""
    tariffs = load_curated_tariffs()
    assert len(tariffs) >= 6
    assert {t.mode for t in tariffs} == {"fixed_24h", "three_periods", "indexed"}

    demo = load_demo_profile()
    qr = parse_cnmc_qr(demo.qr_url)
    assert qr.cups == demo.cups
    assert_no_pii(qr.cups_masked)

    baseline = simulate_qr_invoice(qr, demo.current_tariff)
    assert baseline.total_eur == qr.billed_total_eur

    report = compare_tariffs(
        baseline_total_eur=qr.billed_total_eur,
        tariffs=tariffs,
        start_date=qr.start_date,
        end_date=qr.end_date,
        contracted_power_p1_kw=qr.contracted_power_p1_kw,
        contracted_power_p2_kw=qr.contracted_power_p2_kw,
        territory=qr.territory,
        consumption_p1_kwh=qr.consumption_p1_kwh,
        consumption_p2_kwh=qr.consumption_p2_kwh,
        consumption_p3_kwh=qr.consumption_p3_kwh,
        maximeter_peaks=demo.maximeter_peaks,
        meter_rental_eur=qr.meter_rental_eur,
    )

    assert report.best_offer is not None
    assert report.best_offer.savings_annual_eur > Decimal("0")
    assert report.power_recommendation.confidence == "exact"
    assert report.power_recommendation.recommended_p1_kw == Decimal("3.7")
    assert report.power_recommendation.recommended_p2_kw == Decimal("3.4")
    assert report.power_recommendation.estimated_annual_savings_eur > Decimal("0")


def test_hourly_pvpc_simulation_and_missing_hour_error() -> None:
    """Simula curva horaria PVPC exacta y falla si falta algún precio horario."""
    demo = load_demo_profile()
    pvpc_tariff = ElectricityTariff(
        offer_id="pvpc-20td",
        marketer="COR Referencia",
        tariff_name="PVPC",
        mode="pvpc",
        power_p1_eur_kw_year=Decimal("26.90"),
        power_p2_eur_kw_year=Decimal("0.80"),
    )
    sim = simulate_bill(
        tariff=pvpc_tariff,
        start_date=date(2025, 2, 10),
        end_date=date(2025, 2, 16),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        hourly_consumption=demo.hourly_consumption,
        hourly_prices=demo.pvpc_hourly_prices,
    )
    assert sim.total_eur > Decimal("0")
    assert sim.billing_days == 7
    assert not any("medias por periodo" in w for w in sim.warnings)

    # Si falta un precio horario en PVPC debe lanzar ElectricityError
    with pytest.raises(ElectricityError):
        simulate_bill(
            tariff=pvpc_tariff,
            start_date=date(2025, 2, 10),
            end_date=date(2025, 2, 16),
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            hourly_consumption=[
                HourlyConsumptionPoint(
                    ts_utc=datetime(2025, 2, 10, 12, 0, tzinfo=UTC),
                    kwh=Decimal("1.0"),
                )
            ],
            hourly_prices=[
                HourlyPricePoint(
                    ts_utc=datetime(2025, 2, 10, 13, 0, tzinfo=UTC),
                    price_eur_kwh=Decimal("0.15"),
                )
            ],
        )


def test_power_recommendation_confidence_levels() -> None:
    """Marca 'orientativo' con aviso de ICP cuando faltan picos de maxímetro."""
    demo = load_demo_profile()

    hourly_only = recommend_optimal_power(
        current_p1_kw=Decimal("5.75"),
        current_p2_kw=Decimal("5.75"),
        power_p1_eur_kw_year=Decimal("31.0"),
        power_p2_eur_kw_year=Decimal("10.0"),
        reference_date=date(2025, 2, 16),
        hourly_consumption=demo.hourly_consumption,
    )
    assert hourly_only.confidence == "orientativo"
    assert any("ICP" in w for w in hourly_only.warnings)

    qr_only = recommend_optimal_power(
        current_p1_kw=Decimal("5.75"),
        current_p2_kw=Decimal("5.75"),
        power_p1_eur_kw_year=Decimal("31.0"),
        power_p2_eur_kw_year=Decimal("10.0"),
        reference_date=date(2025, 2, 16),
    )
    assert qr_only.confidence == "orientativo"
    assert qr_only.recommended_p1_kw == Decimal("5.75")
    assert any("ICP" in w for w in qr_only.warnings)
