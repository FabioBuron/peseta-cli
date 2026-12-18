"""Tests unitarios de ramas críticas en peseta-core (Datadis, QR, Maps, Gas, Seguros y Fiscales)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from peseta_core.electricity import (
    ElectricityError,
    QrParseError,
    UnsupportedTariffError,
    parse_cnmc_qr,
    parse_datadis_hourly_csv,
    parse_datadis_maximeter_csv,
)
from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel import (
    FuelRouteRequest,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    optimize_fuel_stops,
    parse_maps_url,
)
from peseta_core.gas import GasConsumptionInput, GasError, GasTariff, simulate_gas_bill
from peseta_core.insurance import (
    CoverageItem,
    ExclusionClause,
    GroundedField,
    InsurancePolicyExtracted,
    PolicyGeneralConditions,
    PolicyParticularConditions,
    calculate_legal_deadlines,
    compare_insurance_policies,
    subtract_calendar_months,
)
from peseta_core.privacy import DNI_LETTERS
from peseta_core.reporting import render_markdown_report

pytestmark = pytest.mark.unit


def _valid_cups(digits16: str = "0021000000000101", suffix: str = "0F") -> str:
    rem = int(digits16) % 529
    return f"ES{digits16}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}{suffix}"


def _gf_dec(val: str, page: int = 1) -> GroundedField[Decimal]:
    return GroundedField(
        value=Decimal(val),
        source_quote=f"importe {val}",
        page_number=page,
    )


def _gf_date(val: date, page: int = 1) -> GroundedField[date]:
    return GroundedField(
        value=val,
        source_quote=val.strftime("%d/%m/%Y"),
        page_number=page,
    )


def _make_policy(
    *,
    insurer: str,
    premium: str,
    deductible: str | None,
    cap_rc: str | None,
    cov_capital: str | None,
    cov_deductible: str | None,
    extra_exclusion: bool = False,
) -> InsurancePolicyExtracted:
    capitals: dict[str, GroundedField[Decimal]] = {}
    if cap_rc is not None:
        capitals["responsabilidad_civil"] = _gf_dec(cap_rc, 2)
    exclusions = [
        ExclusionClause(
            category="Uso profesional",
            summary="No cubre transporte de mercancías peligrosas",
            source_quote="exclusión mercancías",
            page_number=3,
        )
    ]
    if extra_exclusion:
        exclusions.append(
            ExclusionClause(
                category="Jóvenes",
                summary="Excluye conductores menores de 26 años",
                source_quote="menores de 26",
                page_number=4,
            )
        )
    return InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer=insurer,
            product_name="Auto Todo Riesgo",
            line_of_business="AUTO",
            annual_premium_eur=_gf_dec(premium),
            effective_date=_gf_date(date(2026, 1, 1)),
            expiry_date=_gf_date(date(2027, 1, 1)),
            general_deductible_eur=_gf_dec(deductible) if deductible is not None else None,
            insured_capitals=capitals,
            coverages=[
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    insured_capital_eur=_gf_dec(cov_capital) if cov_capital is not None else None,
                    deductible_eur=_gf_dec(cov_deductible) if cov_deductible is not None else None,
                    source_quote="rotura de lunas",
                    page_number=2,
                )
            ],
        ),
        general_conditions=PolicyGeneralConditions(exclusions=exclusions),
    )


def test_datadis_hourly_latin1_comma_wh_and_error_branches() -> None:
    """Cubre Latin-1, separador ',', horas 'HH:00', conversión Wh->kWh y errores de esquema."""
    cups = _valid_cups()
    lines = ["CUPS,Fecha,Hora,Consumo_Wh"]
    for h in range(1, 25):
        hh = "00:00" if h == 24 else f"{h:02d}:00"
        lines.append(f"{cups},15/01/2026,{hh},500")
    raw_latin1 = ("# cabecera con ñ\n" if False else "\n".join(lines)).encode("latin-1")

    ds = parse_datadis_hourly_csv(raw_latin1)
    assert ds.cups == cups
    assert ds.cups_masked is not None and ds.cups_masked.startswith("ES00")
    assert ds.total_kwh == Decimal("12.000")

    latin_valid = (
        f"CUPS;Fecha;Hora;Consumo_kWh;Descripci\xf3n\n{cups};2026/01/15;1;1,25;ma\xf1ana\n".encode(
            "latin-1"
        )
    )
    assert parse_datadis_hourly_csv(latin_valid).total_kwh == Decimal("1.25")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(b"CUPS;Fecha;Consumo_kWh\nES00;2026/01/15;1,0\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv("CUPS;Fecha;Hora;Consumo_kWh\nES_BAD;2026/01/15;1;1,0\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;bad;1,0\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;xx:00;1,0\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;1;\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;1;-2,5\n")

    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv(f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;1;abc\n")

    dup_csv = f"CUPS;Fecha;Hora;Consumo_kWh\n{cups};2026/01/15;1;1,0\n{cups};2026/01/15;1;2,0\n"
    with pytest.raises(ElectricityError, match="duplicadas"):
        parse_datadis_hourly_csv(dup_csv)


def test_datadis_maximeter_24h_watts_dst_and_error_branches() -> None:
    """Cubre maxímetro 24:00, conversión W->kW, hueco DST primavera y errores."""
    cups = _valid_cups()
    watts_csv = (
        f"CUPS;Fecha;Hora;Valor_W\n{cups};2026/01/15;24:00;3450\n{cups};2026/01/15;12:15;2100\n"
    )
    mx = parse_datadis_maximeter_csv(watts_csv)
    assert mx.cups == cups
    assert mx.warnings and "vatios" in mx.warnings[0]
    assert mx.max_p1_kw == Decimal("2.100")

    with pytest.raises(ElectricityError):
        parse_datadis_maximeter_csv("Fecha;Hora\n2026/01/15;12:00\n")
    with pytest.raises(ElectricityError):
        parse_datadis_maximeter_csv("Fecha;Hora;Valor_kW\n2026/01/15;12;1,0\n")
    with pytest.raises(ElectricityError):
        parse_datadis_maximeter_csv("Fecha;Hora;Valor_kW\n2026/01/15;xx:00;1,0\n")
    with pytest.raises(ElectricityError):
        parse_datadis_maximeter_csv("Fecha;Hora;Valor_kW\n2026/01/15;25:00;1,0\n")
    # Hora inexistente DST primavera España (2026-03-29 02:15 no existe)
    with pytest.raises(ElectricityError, match="DST"):
        parse_datadis_maximeter_csv("Fecha;Hora;Valor_kW\n2026/03/29;02:15;1,0\n")
    # Más de 2 ocurrencias en una marca cuartohoraria (cambio otoño 2026-10-25 02:15)
    triple = "\n".join(["Fecha;Hora;Valor_kW", *["2026/10/25;02:15;1,5"] * 3])
    with pytest.raises(ElectricityError, match="más de dos veces"):
        parse_datadis_maximeter_csv(triple)


def test_cnmc_qr_dates_booleans_tariffs_canarias_and_warnings() -> None:
    """Cubre formatos fecha/decimal/booleano, Canarias IGIC, autoconsumo fA y rechazos QR."""
    cups = _valid_cups()
    base = (
        f"https://comparador.cnmc.gob.es/qr?cups={cups}&cp=35001&iniF=20260101&finF=31/01/2026"
        "&pP1=4,6&pP2=4,6&cfP1=80,5&cfP2=90&cfP3=120&imp=99,50&bs=si&bsSev=&al=&fA=15,0"
    )
    parsed = parse_cnmc_qr(base)
    assert parsed.territory == "CANARIAS"
    assert parsed.bono_social_active is True
    assert parsed.has_self_consumption is True
    assert parsed.cups_masked.startswith("ES00")
    assert len(parsed.warnings) >= 3  # territorio IGIC + bsSev vacío + al vacío

    with pytest.raises(QrParseError):
        parse_cnmc_qr("https://comparador.cnmc.gob.es/qr")
    with pytest.raises(UnsupportedTariffError):
        parse_cnmc_qr(base + "&tarifa=3.0TD")
    with pytest.raises(UnsupportedTariffError):
        parse_cnmc_qr(base + "&pP3=5.0")
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("finF=31/01/2026", "finF=20251201"))
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("bs=si", "bs=quizas"))
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("iniF=20260101", "iniF=bad-date"))
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("imp=99,50", "imp=-5"))
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("imp=99,50", "imp=abc"))
    with pytest.raises(QrParseError):
        parse_cnmc_qr(base.replace("cp=35001", "cp=abc"))


def test_gas_insurance_fuel_maps_and_reporting_edge_branches() -> None:
    """Cubre Gas Canarias/m3/errores, comparativa seguros, autonomía Maps y reporting."""
    tariff = GasTariff(
        offer_id="tur-1",
        marketer="COR",
        tariff_name="TUR.1",
        tariff_type="TUR",
        toll="RL1",
        fixed_eur_month=Decimal("5.00"),
        variable_eur_kwh=Decimal("0.0480"),
    )
    canarias_gas = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_kwh=Decimal("300"),
        territory="CANARIAS",
        meter_rental_eur=Decimal("1.50"),
    )
    assert canarias_gas.ieh_eur == Decimal("0.00")
    assert canarias_gas.warnings

    gas_in = GasConsumptionInput(
        postal_code="28013",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_m3=Decimal("100"),
    )
    assert gas_in.resolved_kwh > Decimal("1000")
    with pytest.raises((GasError, ValidationError)):
        GasConsumptionInput(start_date=date(2026, 1, 1), end_date=date(2026, 1, 31))
    with pytest.raises((GasError, ValidationError)):
        GasConsumptionInput(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            consumption_kwh=Decimal("10"),
            consumption_m3=Decimal("10"),
        )

    with pytest.raises(GasError):
        simulate_gas_bill(
            tariff=tariff,
            start_date=date(2026, 2, 1),
            end_date=date(2026, 1, 1),
            consumption_kwh=Decimal("100"),
        )
    with pytest.raises(GasError):
        simulate_gas_bill(
            tariff=tariff,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            consumption_kwh=Decimal("-1"),
        )

    # Seguros: franquicia de 0 -> 300, capital omitido, capital cobertura reducido y bisiesto
    assert subtract_calendar_months(date(2024, 3, 31), 1) == date(2024, 2, 29)
    calc_past = calculate_legal_deadlines(date(2020, 1, 1), reference_date=date(2025, 1, 1))
    assert calc_past.status == "WINDOW_CLOSED"

    curr = _make_policy(
        insurer="Actual",
        premium="500.00",
        deductible="0.00",
        cap_rc="500000.00",
        cov_capital="3000.00",
        cov_deductible="0.00",
    )
    worse_quote = _make_policy(
        insurer="Trampa",
        premium="450.00",
        deductible="300.00",
        cap_rc=None,
        cov_capital="1500.00",
        cov_deductible="150.00",
        extra_exclusion=True,
    )
    audit = compare_insurance_policies(
        curr,
        [worse_quote],
        reference_date=date(2026, 12, 1),
    )
    comp = audit.comparisons[0]
    assert comp.reduced_capitals and comp.coverage_alerts and comp.new_exclusions_count >= 1
    assert comp.has_coverage_trap is True

    # Maps & autonomía
    with pytest.raises(MapUrlParseError):
        parse_maps_url("https://www.google.com/maps/dir/Mi+ubicación/Madrid")
    with pytest.raises(MapUrlParseError):
        parse_maps_url("https://maps.apple.com/?saddr=Palencia")

    fuel_req = FuelRouteRequest(origin="Madrid", destination="Valencia")
    assert fuel_req.fuel_type == "G95E5"

    far_station = StationCandidate(
        station_id="FAR-1",
        rotulo="LEJANA",
        municipality="Teruel",
        province="TERUEL",
        lat=40.3,
        lon=-1.1,
        price_eur_l=Decimal("1.299"),
        route_progress=Decimal("0.80"),
        distance_from_origin_km=Decimal("250.0"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    exhausted = optimize_fuel_stops(
        origin=GeoPoint(lat=40.4, lon=-3.7),
        destination=GeoPoint(lat=39.4, lon=-0.3),
        fuel_type="G95E5",
        base_distance_km=Decimal("350"),
        base_duration_min=Decimal("210"),
        liters_to_refuel=Decimal("45"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[far_station],
        remaining_range_km=Decimal("50"),
    )
    assert exhausted.best_stop is None
    assert exhausted.warnings

    # Reporting sin verticales lanza ValueError; con una sola vertical funciona limpio
    with pytest.raises(ValueError, match="al menos una vertical"):
        render_markdown_report()

    from peseta_cli.services.gas import run_gas_simulation

    gas_out = run_gas_simulation(demo=True).output
    md = render_markdown_report(gas=gas_out)
    assert "0.00" in str(round_eur(Decimal("0")))
    assert "Gas Natural" in md
