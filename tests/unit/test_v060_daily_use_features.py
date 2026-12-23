"""Tests unitarios v0.6.0: ruta cerca, descuentos, ida/vuelta, CSV+P1/P2 y permanencia telco."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_cli.services.fuel import run_nearby_fuel
from peseta_cli.services.profile import configure_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui import PesetaApp
from peseta_core.electricity import ElectricityError
from peseta_core.energy import (
    MAX_DISTRIBUTOR_CSV_BYTES,
    optimize_contracted_power,
    parse_distributor_csv,
    validate_safe_csv_path,
)
from peseta_core.ev import EvChargerCandidate, optimize_ev_route
from peseta_core.fuel import (
    FuelDiscountValidationError,
    GeoPoint,
    StationCandidate,
    apply_discounts_to_candidates,
    compile_brand_discounts,
    compute_effective_price,
    optimize_fuel_multistop,
    optimize_nearby_fuel,
    parse_brand_discounts,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoOptimizationRequest,
    compute_commitment_analysis,
)

pytestmark = pytest.mark.unit
runner = CliRunner()

SYNTHETIC_CUPS = "ES0021000000000000AB1F"


# ---------------------------------------------------------------------------
# 1. Descuentos de fidelización + ruta cerca + --ida-y-vuelta
# ---------------------------------------------------------------------------


def test_brand_discounts_aliases_commas_pct_and_validation() -> None:
    """Soporta aliases españoles, €/L con coma decimal, %, suelo 0.010 y rechaza inválidos."""
    parsed = parse_brand_discounts(
        [
            "waylet:0,10,carrefour:8%",
            "moeve-gow:0.05",
            "mi-bp:0.04",
            "club-galp:0.03",
            "shell-clubsmart:5%",
            "plenergy:0.02",
        ]
    )
    assert parsed["waylet"] == "0.10"
    assert parsed["carrefour"] == "8%"
    assert parsed["moeve-gow"] == "0.05"
    assert parsed["mi-bp"] == "0.04"
    assert parsed["club-galp"] == "0.03"
    assert parsed["shell-clubsmart"] == "5%"
    assert parsed["plenergy"] == "0.02"

    rules = compile_brand_discounts(parsed)
    # Alias waylet aplica a REPSOL, CAMPSA y PETRONOR
    for brand in ("REPSOL A-6", "CAMPSA CENTRO", "PETRONOR NORTE"):
        pump, disc, eff = compute_effective_price(brand, Decimal("1.500"), rules)
        assert (pump, disc, eff) == (Decimal("1.500"), Decimal("0.100"), Decimal("1.400"))

    # Alias moeve-gow aplica a CEPSA y MOEVE
    for brand in ("CEPSA KM 12", "MOEVE SUR"):
        _, disc, eff = compute_effective_price(brand, Decimal("1.500"), rules)
        assert (disc, eff) == (Decimal("0.050"), Decimal("1.450"))

    # Alias carrefour porcentaje (8% sobre 1.500 = 0.120)
    _, disc_c, eff_c = compute_effective_price("CARREFOUR EXPRESS", Decimal("1.500"), rules)
    assert (disc_c, eff_c) == (Decimal("0.120"), Decimal("1.380"))

    # Suelo de seguridad 0.010 EUR/L
    floor_rules = compile_brand_discounts({"repsol": "4.00"})
    _, _, eff_floor = compute_effective_price("REPSOL", Decimal("1.500"), floor_rules)
    assert eff_floor == Decimal("0.010")

    # Inválidos -> FuelDiscountValidationError
    for bad in (["waylet:-0.05"], ["waylet:100%"], ["waylet:0"], ["formato_roto"], [":0.10"]):
        with pytest.raises(FuelDiscountValidationError):
            parse_brand_discounts(bad)


def test_nearby_fuel_2x_vs_1x_empty_radius_and_discount_winner_flip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica 2x ida/vuelta vs 1x, radio vacío gracioso y cambio de ganadora con Waylet."""
    origin = GeoPoint(lat=42.01, lon=-4.53, label="Palencia")
    low_cost = StationCandidate(
        station_id="lc-1",
        rotulo="PLENERGY PALENCIA",
        municipality="Palencia",
        province="PALENCIA",
        lat=42.02,
        lon=-4.53,
        price_eur_l=Decimal("1.420"),
        route_progress=Decimal("0"),
        distance_from_origin_km=Decimal("2.0"),
        extra_km=Decimal("4.0"),
        extra_min=Decimal("6.0"),
    )
    repsol = StationCandidate(
        station_id="rep-1",
        rotulo="REPSOL PALENCIA",
        municipality="Palencia",
        province="PALENCIA",
        lat=42.015,
        lon=-4.53,
        price_eur_l=Decimal("1.480"),
        route_progress=Decimal("0"),
        distance_from_origin_km=Decimal("2.0"),
        extra_km=Decimal("4.0"),
        extra_min=Decimal("6.0"),
    )

    # Sin descuento gana la low-cost
    res_no_disc = optimize_nearby_fuel(
        location=origin,
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
        consumption_l_per_100km=Decimal("6.5"),
        radius_km=Decimal("10"),
        candidates=[low_cost, repsol],
        one_way_detour=False,
    )
    assert res_no_disc.best_stop is not None
    assert res_no_disc.best_stop.station_id == "lc-1"
    assert res_no_disc.best_stop.detour_fuel_l == Decimal("0.260")

    # Con --solo-ida la mitad de desvío
    one_way_cand = low_cost.model_copy(
        update={"extra_km": Decimal("2.0"), "extra_min": Decimal("3.0")}
    )
    res_1x = optimize_nearby_fuel(
        location=origin,
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
        consumption_l_per_100km=Decimal("6.5"),
        radius_km=Decimal("10"),
        candidates=[one_way_cand],
        one_way_detour=True,
    )
    assert res_1x.best_stop is not None
    assert res_1x.best_stop.detour_fuel_l == Decimal("0.130")

    # Con waylet:0.10 Repsol baja a 1.380 €/L y supera a Plenergy (1.420 €/L)
    discounted, notes = apply_discounts_to_candidates([low_cost, repsol], {"waylet": "0.10"})
    assert notes
    res_disc = optimize_nearby_fuel(
        location=origin,
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
        consumption_l_per_100km=Decimal("6.5"),
        radius_km=Decimal("10"),
        candidates=discounted,
        brand_discounts_applied={"waylet": "0.10"},
    )
    assert res_disc.best_stop is not None
    assert res_disc.best_stop.station_id == "rep-1"
    assert res_disc.best_stop.pump_price_eur_l == Decimal("1.480")
    assert res_disc.best_stop.discount_applied_eur_l == Decimal("0.100")
    assert res_disc.best_stop.effective_price_eur_l == Decimal("1.380")

    # Radio vacío -> error claro sugiriendo ampliar radio
    with pytest.raises(Exception, match="radio"):
        optimize_nearby_fuel(
            location=origin,
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            consumption_l_per_100km=Decimal("6.5"),
            radius_km=Decimal("1"),
            candidates=[],
        )

    # Perfil SQLite persistencia + herencia + override --sin-descuentos vía CLI
    db_path = tmp_path / "profile_disc.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    r_cfg = runner.invoke(
        app,
        ["perfil", "configurar", "--descuento", "waylet:0,10", "--json"],
    )
    assert r_cfg.exit_code == 0, r_cfg.output
    cfg_data = json.loads(r_cfg.stdout)
    assert cfg_data["profile"]["descuentos_marca"] == {"waylet": "0.10"}

    bundle_inh = run_nearby_fuel(demo=True, db=LocalDatabase(db_path), use_profile=True)
    assert bundle_inh.result.fuel_type == "G95E5"

    r_demo = runner.invoke(
        app,
        [
            "ruta",
            "cerca",
            "Palencia",
            "--demo",
            "--sin-low-cost",
            "--descuento",
            "waylet:0.10",
            "--json",
        ],
    )
    assert r_demo.exit_code == 0, r_demo.output
    payload = json.loads(r_demo.stdout)
    assert payload["brand_discounts_applied"] == {"waylet": "0.10"}
    assert_no_pii(r_demo.stdout, context="ruta cerca demo")

    r_ignore = runner.invoke(
        app,
        ["ruta", "cerca", "Palencia", "--demo", "--sin-descuentos", "--json"],
    )
    assert r_ignore.exit_code == 0, r_ignore.output
    assert json.loads(r_ignore.stdout)["brand_discounts_applied"] == {}

    # Entrada inválida CLI -> exit 2
    r_bad = runner.invoke(
        app,
        ["ruta", "cerca", "Palencia", "--demo", "--descuento", "waylet:-0.10", "--json"],
    )
    assert r_bad.exit_code == 2


def test_round_trip_fuel_and_ev_multistop_leg_directions() -> None:
    """--ida-y-vuelta etiqueta paradas como outbound/return y planifica regreso a origen."""
    a = GeoPoint(lat=42.01, lon=-4.53, label="Palencia")
    b = GeoPoint(lat=40.42, lon=-3.70, label="Madrid")

    fuel_cands = [
        StationCandidate(
            station_id="ida-1",
            rotulo="REPSOL IDA",
            municipality="Valladolid",
            province="VALLADOLID",
            lat=41.65,
            lon=-4.72,
            price_eur_l=Decimal("1.350"),
            leg_direction="outbound",
            route_progress=Decimal("0.30"),
            distance_from_origin_km=Decimal("140"),
            extra_km=Decimal("1.0"),
            extra_min=Decimal("2.0"),
        ),
        StationCandidate(
            station_id="vta-1",
            rotulo="MOEVE VUELTA",
            municipality="Segovia",
            province="SEGOVIA",
            lat=40.95,
            lon=-4.12,
            price_eur_l=Decimal("1.320"),
            leg_direction="return",
            route_progress=Decimal("0.70"),
            distance_from_origin_km=Decimal("340"),
            extra_km=Decimal("1.0"),
            extra_min=Decimal("2.0"),
        ),
    ]
    fuel_res = optimize_fuel_multistop(
        origin=a,
        destination=b,
        fuel_type="G95E5",
        base_distance_km=Decimal("480"),
        base_duration_min=Decimal("280"),
        tank_capacity_l=Decimal("30"),
        consumption_l_per_100km=Decimal("7.5"),
        candidates=fuel_cands,
        initial_fuel_pct=Decimal("70"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        round_trip=True,
        round_trip_turnaround=b,
    )
    assert fuel_res.round_trip is True
    assert fuel_res.stops_required >= 2
    dirs = {s.leg_direction for s in fuel_res.stops}
    assert "outbound" in dirs and "return" in dirs
    assert fuel_res.google_maps_itinerary_url is not None
    assert "42.01" in fuel_res.google_maps_itinerary_url

    ev_cands = [
        EvChargerCandidate(
            charger_id="ev-ida",
            name="Hub Ida",
            operator="Ionity",
            municipality="Tordesillas",
            province="VALLADOLID",
            lat=41.50,
            lon=-5.00,
            max_power_kw=Decimal("150"),
            connector_type="CCS2",
            price_eur_kwh=Decimal("0.45"),
            price_source="reve_live",
            leg_direction="outbound",
            route_progress=Decimal("0.30"),
            distance_from_origin_km=Decimal("140"),
            extra_km=Decimal("1.0"),
            extra_min=Decimal("2.0"),
        ),
        EvChargerCandidate(
            charger_id="ev-vta",
            name="Hub Vuelta",
            operator="Zunder",
            municipality="Aranda",
            province="BURGOS",
            lat=41.67,
            lon=-3.69,
            max_power_kw=Decimal("180"),
            connector_type="CCS2",
            price_eur_kwh=Decimal("0.42"),
            price_source="reve_live",
            leg_direction="return",
            route_progress=Decimal("0.70"),
            distance_from_origin_km=Decimal("340"),
            extra_km=Decimal("1.0"),
            extra_min=Decimal("2.0"),
        ),
    ]
    ev_res = optimize_ev_route(
        origin=a,
        destination=b,
        base_distance_km=Decimal("480"),
        base_duration_min=Decimal("280"),
        bateria_kwh=Decimal("50"),
        consumo_ev_kwh_100km=Decimal("18.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        candidates=ev_cands,
        round_trip=True,
        round_trip_turnaround=b,
    )
    assert ev_res.round_trip is True
    assert ev_res.stops_required >= 2
    assert {s.leg_direction for s in ev_res.stops} >= {"outbound", "return"}
    assert ev_res.google_maps_itinerary_url is not None
    assert "42.01" in ev_res.google_maps_itinerary_url


# ---------------------------------------------------------------------------
# 2. luz --csv multi-distribuidora (cero PII/CUPS) + optimizador P1/P2
# ---------------------------------------------------------------------------


def _build_datadis_csv(*, cups: str = SYNTHETIC_CUPS, day: str = "2026/06/15") -> str:
    lines = ["CUPS;NIF;Titular;Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    for h in range(1, 25):
        kwh = "2,10" if h in (11, 12, 19, 20) else ("0,80" if h <= 8 else "1,20")
        lines.append(f"{cups};12345678Z;Usuario Ficticio;{day};{h};{kwh};R")
    return "\n".join(lines) + "\n"


def test_distributor_csv_formats_dst_granularity_and_zero_cups_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parsea Datadis/i-DE/e-distribución/UFD/E-REDES, DST 23h/25h, 15m y filtra CUPS al 100%."""
    # Datadis + PII columns
    ds_datadis = parse_distributor_csv(_build_datadis_csv().encode("utf-8-sig"))
    assert ds_datadis.distributor == "datadis"
    assert ds_datadis.granularity == "hourly"
    assert len(ds_datadis.points) == 24
    assert "cups" in ds_datadis.pii_columns_discarded
    assert "nif" in ds_datadis.pii_columns_discarded
    assert "titular" in ds_datadis.pii_columns_discarded
    assert SYNTHETIC_CUPS not in ds_datadis.model_dump_json()
    assert "12345678Z" not in ds_datadis.model_dump_json()
    assert "Usuario Ficticio" not in ds_datadis.model_dump_json()

    # i-DE (preámbulo + Wh + 0..23)
    ide_lines = [
        "Exportacion i-DE cliente privado",
        f"Suministro: {SYNTHETIC_CUPS}",
        "Fecha;Hora;Consumo_Wh",
    ]
    for h in range(0, 24):
        ide_lines.append(f"15/06/2026;{h};500")
    ds_ide = parse_distributor_csv("\n".join(ide_lines) + "\n")
    assert ds_ide.distributor == "i_de"
    assert ds_ide.total_kwh == Decimal("12.000")
    assert SYNTHETIC_CUPS not in ds_ide.model_dump_json()

    # e-distribución
    edis_csv = "CUPS;Fecha;Hora;Energia_activa_kWh;Tipo_consumo\n" + "\n".join(
        f"{SYNTHETIC_CUPS};2026-06-15;{h};0,40;Real" for h in range(1, 25)
    )
    ds_edis = parse_distributor_csv(edis_csv)
    assert ds_edis.distributor == "edistribucion"
    assert ds_edis.total_kwh == Decimal("9.60")

    # UFD (AE_kWh)
    ufd_csv = "Fecha;Hora;AE_kWh\n" + "\n".join(f"2026/06/15;{h};0.50" for h in range(1, 25))
    ds_ufd = parse_distributor_csv(ufd_csv)
    assert ds_ufd.distributor == "ufd"
    assert ds_ufd.total_kwh == Decimal("12.00")

    # E-REDES cuartohorario (15 min)
    er_lines = ["Fecha;Hora;Energia_kWh_EREDES"]
    for h in range(0, 24):
        for m in (0, 15, 30, 45):
            er_lines.append(f"2026-06-15;{h:02d}:{m:02d};0.25")
    ds_er = parse_distributor_csv("\n".join(er_lines) + "\n")
    assert ds_er.distributor == "eredes"
    assert ds_er.granularity == "quarter_hourly"
    assert len(ds_er.quarter_hourly_peaks) == 96
    assert len(ds_er.points) == 24
    assert ds_er.observed_max_p1_kw == Decimal("1.000")

    # DST primavera 2026 (29 marzo, 23 horas)
    spring_lines = ["Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    for h in [1, 2, *range(4, 25)]:
        spring_lines.append(f"2026/03/29;{h};0,50;R")
    ds_spring = parse_distributor_csv("\n".join(spring_lines) + "\n")
    assert len(ds_spring.points) == 23
    assert "2026-03-29" in ds_spring.dst_days_handled

    # DST otoño 2026 (25 octubre, 25 horas)
    autumn_lines = ["Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    for h in [1, 2, 3, 3, *range(4, 25)]:
        autumn_lines.append(f"2026/10/25;{h};0,50;R")
    ds_autumn = parse_distributor_csv("\n".join(autumn_lines) + "\n")
    assert len(ds_autumn.points) == 25
    assert "2026-10-25" in ds_autumn.dst_days_handled

    # Seguridad de rutas CSV (traversal '..' y > 25 MB)
    with pytest.raises(ElectricityError, match="relativa"):
        validate_safe_csv_path(Path("../evil.csv"))
    tiny_csv = tmp_path / "tiny.csv"
    tiny_csv.write_text(_build_datadis_csv(), encoding="utf-8")
    with pytest.raises(ElectricityError, match="tamaño máximo"):
        validate_safe_csv_path(tiny_csv, max_bytes=10)
    assert validate_safe_csv_path(tiny_csv, max_bytes=MAX_DISTRIBUTOR_CSV_BYTES) == tiny_csv

    # Verificación E2E CLI: cero rastro de CUPS en stdout, JSON y bytes crudos de peseta.db
    db_path = tmp_path / "zero_cups.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    r_luz = runner.invoke(
        app,
        [
            "luz",
            "--csv",
            str(tiny_csv),
            "--potencia-p1",
            "4.6",
            "--potencia-p2",
            "4.6",
            "--offline",
            "--json",
        ],
    )
    assert r_luz.exit_code == 0, r_luz.output
    assert SYNTHETIC_CUPS not in r_luz.stdout
    assert SYNTHETIC_CUPS not in r_luz.stderr
    assert_no_pii(r_luz.stdout, context="luz --csv json")
    payload = json.loads(r_luz.stdout)
    assert payload["cups_masked"] is None
    assert payload["power_optimization"] is not None
    assert payload["power_optimization"]["action"] == "downsize"
    if db_path.exists():
        assert SYNTHETIC_CUPS.encode("utf-8") not in db_path.read_bytes()


def test_power_optimizer_downsize_upsize_and_optimal() -> None:
    """Valida bajada con payback, subida con derechos RD 1955/2000 y estado óptimo."""
    down = optimize_contracted_power(
        current_p1_kw=Decimal("4.6"),
        current_p2_kw=Decimal("4.6"),
        observed_max_p1_kw=Decimal("2.1"),
        observed_max_p2_kw=Decimal("2.5"),
        power_p1_eur_kw_year=Decimal("27.00"),
        power_p2_eur_kw_year=Decimal("1.50"),
        granularity="hourly",
        distributor="datadis",
        territory="PENINSULA_BALEARES",
    )
    assert down.action == "downsize"
    assert down.confidence == "orientativo"
    assert down.safety_margin_pct == Decimal("15.0")
    assert down.recommended_p1_kw == Decimal("2.5")  # ceil(2.1 * 1.15 = 2.415) = 2.5
    assert down.recommended_p2_kw == Decimal("2.9")  # ceil(2.5 * 1.15 = 2.875) = 2.9
    assert down.annual_savings_eur > Decimal("0")
    assert down.change_cost_eur == Decimal("10.94")  # 9.04 * 1.21
    assert down.payback_months is not None and down.payback_months > Decimal("0")

    up = optimize_contracted_power(
        current_p1_kw=Decimal("3.4"),
        current_p2_kw=Decimal("3.4"),
        observed_max_p1_kw=Decimal("4.2"),
        observed_max_p2_kw=Decimal("4.0"),
        power_p1_eur_kw_year=Decimal("27.00"),
        power_p2_eur_kw_year=Decimal("1.50"),
        granularity="quarter_hourly",
        distributor="eredes",
        territory="PENINSULA_BALEARES",
    )
    assert up.action == "upsize"
    assert up.confidence == "exact"
    assert up.safety_margin_pct == Decimal("5.0")
    assert up.access_rights_eur > Decimal("0")
    assert up.extension_rights_eur > Decimal("0")
    assert up.extension_exemption_note is not None
    assert "3 años" in up.extension_exemption_note
    assert up.payback_months is None

    opt = optimize_contracted_power(
        current_p1_kw=Decimal("4.2"),
        current_p2_kw=Decimal("3.2"),
        observed_max_p1_kw=Decimal("4.0"),
        observed_max_p2_kw=Decimal("3.0"),
        power_p1_eur_kw_year=Decimal("27.00"),
        power_p2_eur_kw_year=Decimal("1.50"),
        granularity="quarter_hourly",
    )
    assert opt.action == "optimal"
    assert opt.change_cost_eur == Decimal("0.00")
    assert opt.annual_savings_eur == Decimal("0.00")


# ---------------------------------------------------------------------------
# 3. Simulador de permanencia en peseta telco
# ---------------------------------------------------------------------------


def test_telco_commitment_switch_wait_stay_and_cli_validation() -> None:
    """Valida switch_now (+55 €), wait (-105 €), stay_current, fija y error exit 2."""
    sw = compute_commitment_analysis(
        current_monthly_eur=Decimal("65.00"),
        best_offer_monthly_eur=Decimal("30.00"),
        cancellation_penalty_eur=Decimal("120.00"),
        remaining_commitment_months=5,
    )
    assert sw.recommendation == "switch_now"
    assert sw.monthly_savings_eur == Decimal("35.00")
    assert sw.net_advantage_switch_now_vs_wait_eur == Decimal("55.00")
    assert sw.break_even_months == Decimal("3.4")
    assert sw.switch_now_net_12m_eur == Decimal("300.00")
    assert sw.wait_net_12m_eur == Decimal("245.00")

    wt = compute_commitment_analysis(
        current_monthly_eur=Decimal("55.00"),
        best_offer_monthly_eur=Decimal("30.00"),
        cancellation_penalty_eur=Decimal("180.00"),
        remaining_commitment_months=3,
    )
    assert wt.recommendation == "wait_end_of_commitment"
    assert wt.monthly_savings_eur == Decimal("25.00")
    assert wt.net_advantage_switch_now_vs_wait_eur == Decimal("-105.00")
    assert wt.break_even_months == Decimal("7.2")

    st = compute_commitment_analysis(
        current_monthly_eur=Decimal("25.00"),
        best_offer_monthly_eur=Decimal("30.00"),
        cancellation_penalty_eur=Decimal("60.00"),
        remaining_commitment_months=6,
        fixed_penalty=True,
    )
    assert st.recommendation == "stay_current"
    assert st.fixed_penalty is True
    assert st.estimated_monthly_penalty_decay_eur == Decimal("0.00")
    assert st.break_even_months is None

    with pytest.raises(ValidationError, match="importe-actual"):
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            cancellation_penalty_eur=Decimal("120.00"),
        )

    # CLI exit 2 sin --importe-actual
    r_err = runner.invoke(
        app,
        ["telco", "--fibra", "600", "--moviles", "50,25", "--penalizacion-baja", "120", "--json"],
    )
    assert r_err.exit_code == 2

    # CLI happy path con switch_now
    r_ok = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25",
            "--sin-fijo",
            "--importe-actual",
            "78",
            "--penalizacion-baja",
            "120",
            "--meses-permanencia",
            "5",
            "--json",
        ],
    )
    assert r_ok.exit_code == 0, r_ok.output
    data = json.loads(r_ok.stdout)
    assert data["commitment_analysis"]["recommendation"] == "switch_now"
    assert_no_pii(r_ok.stdout, context="telco commitment json")


# ---------------------------------------------------------------------------
# 4. Migración SQLite en cadena + TUI Pilot + MCP JSON-RPC
# ---------------------------------------------------------------------------


def test_sqlite_chained_migration_to_v10(tmp_path: Path) -> None:
    """Migra BD desde esquema v9 (y vacía) hasta v10 sin perder preferencias existentes."""
    empty_db = LocalDatabase(tmp_path / "empty.db")
    assert empty_db.SCHEMA_VERSION == 11
    with sqlite3.connect(empty_db.db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
        cols = {row[1] for row in conn.execute("PRAGMA table_info(user_profile)").fetchall()}
    assert "descuentos_marca" in cols

    v9_path = tmp_path / "v9.db"
    # Clonamos un esquema v10 y retrocedemos user_version a 9 quitando columna descuentos_marca
    # para simular BD real v9 existente.
    LocalDatabase(v9_path)
    with sqlite3.connect(v9_path) as conn:
        conn.execute("DROP TABLE user_profile")
        conn.execute(
            """
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                territorio TEXT,
                bono_social TEXT,
                carburante TEXT,
                consumo_l_100km TEXT,
                litros_repostaje TEXT,
                potencia_p1_kw TEXT,
                potencia_p2_kw TEXT,
                mcp_profile_policy TEXT NOT NULL DEFAULT 'ask',
                updated_at TEXT NOT NULL,
                bateria_kwh TEXT,
                consumo_ev_kwh_100km TEXT,
                potencia_max_dc_kw TEXT,
                margen_llegada_pct INTEGER,
                deposito_litros TEXT,
                margen_reserva_pct INTEGER,
                excluir_low_cost INTEGER,
                solo_primeras_marcas INTEGER,
                marcas_preferidas TEXT,
                marcas_excluidas TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO user_profile (id, territorio, carburante, mcp_profile_policy, updated_at) "
            "VALUES (1, 'peninsula', 'GOA', 'always', '2026-12-20T10:00:00+00:00')"
        )
        conn.execute("PRAGMA user_version = 9")

    migrated = LocalDatabase(v9_path)
    snap = migrated.get_user_profile()
    assert snap.profile.territorio == "peninsula"
    assert snap.profile.carburante == "GOA"
    assert snap.profile.descuentos_marca == {}
    updated = configure_profile(descuentos_marca={"waylet": "0,10"}, db=migrated)
    assert updated.profile.descuentos_marca == {"waylet": "0.10"}


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
def test_tui_pilot_profile_discounts_all_sizes(
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica pestaña 6 · Perfil con #profile-descuentos en 80x24, 100x30 y 120x36."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / f"tui_{size[0]}.db"))

    async def _run() -> None:
        tui_app = PesetaApp(demo=True)
        async with tui_app.run_test(size=size) as pilot:
            await pilot.press("6")
            await pilot.pause()
            inp = tui_app.query_one("#profile-descuentos")
            assert inp is not None
            await pilot.press("q")

    asyncio.run(_run())


def test_mcp_stdio_new_v060_tools_zero_pii(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invoca find_nearby_fuel, optimize_telco_bundle (permanencia) y analyze_electricity_csv."""
    csv_path = tmp_path / "datadis_mcp.csv"
    csv_path.write_text(_build_datadis_csv(), encoding="utf-8")
    db_path = tmp_path / "mcp_v060.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    async def _check() -> None:
        server = create_mcp_server()
        tools = {t.name for t in await server.list_tools()}
        assert "find_nearby_fuel" in tools
        assert "analyze_electricity_csv" in tools
        assert "optimize_telco_bundle" in tools
        assert len(tools) == 17

        r_near = await server.call_tool(
            "find_nearby_fuel",
            {"location": "Palencia", "demo": True, "brand_discounts": ["waylet:0.10"]},
        )
        r_telco = await server.call_tool(
            "optimize_telco_bundle",
            {
                "min_fiber_mbps": 600,
                "mobile_lines": "50,25",
                "current_monthly_eur": 78.0,
                "cancellation_penalty_eur": 120.0,
                "remaining_commitment_months": 5,
                "offline": True,
            },
        )
        r_csv = await server.call_tool(
            "analyze_electricity_csv",
            {
                "csv_path": str(csv_path),
                "power_p1_kw": 4.6,
                "power_p2_kw": 4.6,
                "offline": True,
                "profile_mode": "new",
            },
        )
        for name, res in (("near", r_near), ("telco", r_telco), ("csv", r_csv)):
            raw = str(res)
            assert SYNTHETIC_CUPS not in raw, f"Fuga CUPS en {name}"
            assert_no_pii(raw, context=f"mcp {name}")

    asyncio.run(_check())
    if db_path.exists():
        assert SYNTHETIC_CUPS.encode("utf-8") not in db_path.read_bytes()
        assert db_path.stat().st_size < 1024 * 1024

    # Smoke test real de transporte stdio limpio (sin logs en stdout)
    env = {"PESETA_DB_PATH": str(tmp_path / "stdio_check.db"), "PATH": "/usr/bin:/bin"}
    peseta_bin = str(Path(sys.executable).parent / "peseta")
    proc = subprocess.Popen(
        [peseta_bin, "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:

        def _send(msg: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def _recv(expected_id: int) -> dict[str, Any]:
            assert proc.stdout is not None
            while True:
                line = proc.stdout.readline()
                assert line, "EOF prematuro en stdout MCP"
                if not line.strip():
                    continue
                obj: dict[str, Any] = json.loads(line)
                if obj.get("id") == expected_id:
                    return obj

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        )
        _recv(1)
        _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_msg = _recv(2)
        proc.stdin.close()
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    assert len(tools_msg["result"]["tools"]) == 17


def test_qa_r1_regressions_round_trip_urls_power_basis_and_80col_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regresión QA R1: URLs ida/vuelta, etiquetas Ida/Vuelta, aviso SoC, base PVPC y 0 '…'."""
    from peseta_core.fuel.optimizer import optimize_fuel_stops

    origin = GeoPoint(lat=41.995157, lon=-4.544268, label="Palencia")
    dest = GeoPoint(lat=40.416782, lon=-3.703507, label="Madrid")

    # P1 #1: ICE 1 parada --ida-y-vuelta incluye vuelta a origen en URLs
    ice_rt = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("518.52"),
        base_duration_min=Decimal("355.6"),
        liters_to_refuel=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        tank_capacity_l=Decimal("45"),
        initial_fuel_pct=Decimal("60"),
        round_trip=True,
        round_trip_turnaround=dest,
        candidates=[
            StationCandidate(
                station_id="rt-1",
                rotulo="REPSOL IDA",
                municipality="Valladolid",
                province="VALLADOLID",
                lat=41.66,
                lon=-4.75,
                price_eur_l=Decimal("1.400"),
                leg_direction="outbound",
                route_progress=Decimal("0.10"),
                distance_from_origin_km=Decimal("50"),
                extra_km=Decimal("1.0"),
                extra_min=Decimal("2.0"),
            )
        ],
    )
    assert ice_rt.google_maps_itinerary_url is not None
    assert "destination=41.995157%2C-4.544268" in ice_rt.google_maps_itinerary_url
    assert ice_rt.apple_maps_itinerary_url is not None
    assert ice_rt.apple_maps_itinerary_url.endswith("41.995157%2C-4.544268&dirflg=d")

    # P1 #2 + P2 #5: EV 1 parada --ida-y-vuelta URL vuelta + aviso SoC < margen destino
    ev_rt = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("518.52"),
        base_duration_min=Decimal("355.6"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        round_trip=True,
        round_trip_turnaround=dest,
        candidates=[
            EvChargerCandidate(
                charger_id="ev-rt-1",
                name="ENDESA X WAY - Pol. Carralero",
                operator="ENDESA X WAY, S.L.",
                municipality="Majadahonda",
                province="MADRID",
                lat=40.4558,
                lon=-3.8732,
                max_power_kw=Decimal("150"),
                connector_type="CCS2",
                price_eur_kwh=Decimal("0.45"),
                price_source="reve_live",
                leg_direction="outbound",
                route_progress=Decimal("0.48"),
                distance_from_origin_km=Decimal("246"),
                extra_km=Decimal("2.0"),
                extra_min=Decimal("3.0"),
            )
        ],
    )
    assert ev_rt.best_stop is not None
    assert "destination=41.995157%2C-4.544268" in ev_rt.best_stop.google_maps_url
    assert any("margen de destino 15%" in w for w in ev_rt.warnings)

    # P1 #3: base potencia y equivalente regulado PVPC en PowerOptimizationResult
    popt = optimize_contracted_power(
        current_p1_kw=Decimal("4.6"),
        current_p2_kw=Decimal("4.6"),
        observed_max_p1_kw=Decimal("2.65"),
        observed_max_p2_kw=Decimal("0.95"),
        power_p1_eur_kw_year=Decimal("41.06"),
        power_p2_eur_kw_year=Decimal("41.06"),
        reference_tariff_name="ENI — Tarifa Fácil",
        regulated_power_p1_eur_kw_year=Decimal("26.90"),
        regulated_power_p2_eur_kw_year=Decimal("0.80"),
        granularity="hourly",
        distributor="datadis",
    )
    assert popt.reference_tariff_name == "ENI — Tarifa Fácil"
    assert popt.regulated_annual_savings_eur is not None
    assert popt.regulated_annual_savings_eur < popt.annual_savings_eur

    # P2 #2/#3/#4: cero truncamientos '…' en COLUMNS=80 y etiquetas legibles en luz
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cols80.db"))
    narrow_runner = CliRunner(env={"COLUMNS": "80", "NO_COLOR": "1"})
    for args in (
        ["luz", "--demo"],
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25",
            "--sin-fijo",
            "--importe-actual",
            "78",
            "--penalizacion-baja",
            "120",
            "--meses-permanencia",
            "5",
        ],
        ["ruta", "--ev", "--demo"],
        ["ruta", "cerca", "Palencia", "--demo", "--descuento", "waylet:0.10"],
    ):
        r = narrow_runner.invoke(app, args)
        assert r.exit_code == 0, f"{args}: {r.output}"
        assert "\u2026" not in r.stdout, f"Truncamiento en {args}:\n{r.stdout}"
        if args[0] == "luz":
            assert "fixed_24h" not in r.stdout
            assert "three_periods" not in r.stdout
