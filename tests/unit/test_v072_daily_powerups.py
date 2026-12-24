"""Suite consolidada de integración unitaria y TUI para los 4 power-ups de peseta v0.7.2."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.miteco import MitecoFetchResult, MitecoStation
from peseta_cli.mcp.server import (
    analyze_electricity_csv as mcp_analyze_csv,
)
from peseta_cli.mcp.server import (
    analyze_insurance_deductible as mcp_deductible,
)
from peseta_cli.mcp.server import (
    compare_heating_systems as mcp_compare_heating,
)
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui import PesetaApp
from peseta_core.data import load_curated_catalog, load_curated_gas_catalog
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.electricity.simulator import (
    ElectricitySimulationOutput,
    ElectricityTariff,
    HourlyConsumptionPoint,
)
from peseta_core.energy.solar_ev_sim import (
    build_ev_hourly_charging_simulation,
    inject_ev_valley_charging_hourly,
    simulate_solar_self_consumption,
)
from peseta_core.ev import EvChargerCandidate, optimize_ev_route
from peseta_core.fuel import (
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    compute_station_price_trend,
    optimize_fuel_stops,
)
from peseta_core.gas import HeatingComparisonOutput, compare_heating_systems
from peseta_core.insurance import (
    InsuranceDeductibleAnalysisResult,
    analyze_insurance_deductible,
)
from peseta_core.privacy import assert_no_pii

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_SYNTHETIC_CUPS = "ES0021000000000099ZZ"


def _write_synthetic_datadis_csv(path: Path, *, days: int = 7) -> None:
    lines = ["CUPS;Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    start = datetime(2026, 6, 1)
    for d in range(days):
        cur = start + timedelta(days=d)
        date_str = cur.strftime("%Y/%m/%d")
        for hour in range(1, 25):
            if 1 <= hour <= 8:
                val = "0,350"
            elif 11 <= hour <= 18:
                val = "0,750"
            elif 19 <= hour <= 22:
                val = "1,100"
            else:
                val = "0,550"
            lines.append(f"{_SYNTHETIC_CUPS};{date_str};{hour};{val};R")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _hourly_points(days: int = 7) -> list[HourlyConsumptionPoint]:
    base = datetime.fromisoformat("2026-06-01T00:00:00+02:00").astimezone(UTC)
    pts: list[HourlyConsumptionPoint] = []
    for h in range(days * 24):
        ts = base + timedelta(hours=h)
        lh = h % 24
        if 0 <= lh < 8:
            kwh = Decimal("0.35")
        elif 10 <= lh < 18:
            kwh = Decimal("0.75")
        elif 18 <= lh < 22:
            kwh = Decimal("1.10")
        else:
            kwh = Decimal("0.55")
        pts.append(HourlyConsumptionPoint(ts_utc=ts, kwh=kwh))
    return pts


def _valhalla_mock(dist_km: float, dur_s: int = 8400) -> httpx.Client:
    def _enc(coords: list[tuple[float, float]]) -> str:
        out: list[str] = []
        plat = 0
        plon = 0
        for lat, lon in coords:
            ilat, ilon = round(lat * 1_000_000), round(lon * 1_000_000)
            for v in (ilat - plat, ilon - plon):
                sv = ~(v << 1) if v < 0 else (v << 1)
                while sv >= 0x20:
                    out.append(chr((0x20 | (sv & 0x1F)) + 63))
                    sv >>= 5
                out.append(chr(sv + 63))
            plat, plon = ilat, ilon
        return "".join(out)

    shape = _enc([(40.4168, -3.7038), (42.3440, -3.6969), (42.0096, -4.5339)])

    def _handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": dist_km, "time": dur_s, "has_toll": False},
                    "legs": [{"shape": shape, "summary": {}}],
                }
            },
            request=req,
        )

    return httpx.Client(transport=httpx.MockTransport(_handler))


def test_powerup1_gas_calefaccion_zones_describe_and_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    runner = CliRunner()

    gas_cat = load_curated_gas_catalog()
    elec_cat = load_curated_catalog()
    costs_by_zone: dict[str, Decimal] = {}
    for zone in ("A", "B", "C", "D", "E"):
        cmp_out = compare_heating_systems(
            gas_tariffs=gas_cat.tariffs,
            electricity_tariffs=elec_cat.tariffs,
            surface_m2=Decimal("90"),
            climate_zone=zone,
            insulation="medio",
            current_system="gasoleo",
            switch_cost_eur=Decimal("8500"),
        )
        assert len(cmp_out.systems) == 4
        assert cmp_out.payback is not None
        costs_by_zone[zone] = cmp_out.systems[0].total_annual_eur
    assert costs_by_zone["E"] > costs_by_zone["A"]

    r_json = runner.invoke(app, ["gas", "calefaccion", "--demo", "--json"])
    assert r_json.exit_code == 0, r_json.output
    parsed = HeatingComparisonOutput.model_validate_json(r_json.output)
    assert parsed.payback is not None
    assert_no_pii(r_json.output, context="v072 gas calefaccion json")

    r_hum = runner.invoke(app, ["gas", "calefaccion", "--demo"])
    assert r_hum.exit_code == 0, r_hum.output
    assert not _ANSI_RE.search(r_hum.output)
    assert "…" not in r_hum.output
    assert max(len(line) for line in r_hum.output.splitlines()) <= 80

    r_desc = runner.invoke(app, ["describe", "gas calefaccion", "--json"])
    assert r_desc.exit_code == 0, r_desc.output
    desc = json.loads(r_desc.output)
    assert desc["output_schema"]["title"] == "HeatingComparisonOutput"
    param_flags = {f for p in desc["parameters"] for f in p["flags"]}
    assert {"--m2", "--zona-climatica", "--coste-cambio-eur", "--acumuladores-valle"} <= param_flags
    assert_no_pii(r_desc.output, context="v072 describe gas calefaccion")

    ni = mcp_compare_heating()
    assert ni["status"] == "needs_input"
    comp = mcp_compare_heating(demo=True, detail_level="compact")
    full = mcp_compare_heating(demo=True, detail_level="full")
    assert comp["status"] == "ok"
    assert len(json.dumps(comp)) <= len(json.dumps(full))


def test_powerup2_luz_csv_ev_p2_solar_cte_describe_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_path = tmp_path / "curva_sintetica.csv"
    _write_synthetic_datadis_csv(csv_path, days=7)
    db_path = tmp_path / "luz_v072.db"
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    pts = _hourly_points(days=7)
    updated, added, proj_p2, _warns = inject_ev_valley_charging_hourly(
        pts,
        monthly_ev_kwh=Decimal("300"),
        charger_power_kw=Decimal("3.7"),
        baseline_max_p2_kw=Decimal("1.10"),
    )
    assert added == Decimal("70.00")
    assert all(
        o.kwh == n.kwh
        for o, n in zip(pts, updated, strict=True)
        if n.ts_utc.astimezone(MADRID_TZ).hour >= 8
    )
    ev_sim = build_ev_hourly_charging_simulation(
        monthly_ev_kwh=Decimal("300"),
        period_ev_kwh=added,
        monthly_ev_km=Decimal("1765"),
        consumption_kwh_per_100km=Decimal("17.0"),
        charger_power_kw=Decimal("3.7"),
        contracted_p1_kw=Decimal("4.6"),
        contracted_p2_kw=Decimal("3.45"),
        baseline_max_p2_kw=Decimal("1.10"),
        projected_max_p2_kw=proj_p2,
        p3_energy_eur_kwh=Decimal("0.08"),
        p2_power_eur_kw_year=Decimal("1.50"),
        territory="PENINSULA_BALEARES",
        reference_date=date(2026, 6, 7),
    )
    assert ev_sim.fits_current_p2 is False
    assert ev_sim.p1_impact_kw == Decimal("0.00")

    tariff = ElectricityTariff(
        offer_id="v072-solar",
        marketer="Demo",
        tariff_name="2.0TD Solar",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("26.90"),
        power_p2_eur_kw_year=Decimal("1.50"),
        energy_p1_eur_kwh=Decimal("0.20"),
        energy_p2_eur_kwh=Decimal("0.14"),
        energy_p3_eur_kwh=Decimal("0.08"),
        surplus_compensation_eur_kwh=Decimal("0.07"),
    )
    zone_kwh = [
        simulate_solar_self_consumption(
            pts,
            installed_kwp=Decimal("4.0"),
            tariff=tariff,
            territory="PENINSULA_BALEARES",
            solar_zone=z,
        ).kwh_generated_period
        for z in ("I", "II", "III", "IV", "V")
    ]
    assert zone_kwh == sorted(zone_kwh) and zone_kwh[-1] > zone_kwh[0]

    bat = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="IV",
        battery_kwh=Decimal("5.0"),
    )
    vb = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("8.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="V",
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("2.00"),
    )
    assert bat.kwh_battery_discharged > Decimal("0")
    assert vb.surplus_compensation_period_eur >= Decimal("0")

    runner = CliRunner()
    r_json = runner.invoke(
        app,
        [
            "luz",
            "--csv",
            str(csv_path),
            "--potencia-p1",
            "4.6",
            "--potencia-p2",
            "3.45",
            "--kwh-ev-mes",
            "250",
            "--potencia-cargador-kw",
            "3.7",
            "--placas-kwp",
            "4.0",
            "--zona-solar",
            "IV",
            "--coste-instalacion-eur",
            "6000",
            "--bateria-kwh",
            "2.5",
            "--offline",
            "--json",
        ],
    )
    assert r_json.exit_code == 0, r_json.output
    assert _SYNTHETIC_CUPS not in r_json.output
    assert_no_pii(r_json.output, context="v072 luz csv ev+solar")
    parsed = ElectricitySimulationOutput.model_validate_json(r_json.output)
    assert parsed.ev_charging_simulation is not None
    assert parsed.solar_simulation is not None

    if db_path.exists():
        raw_db = db_path.read_bytes()
        assert _SYNTHETIC_CUPS.encode() not in raw_db

    r_desc = runner.invoke(app, ["describe", "luz", "--json"])
    assert r_desc.exit_code == 0, r_desc.output
    flags = {f for p in json.loads(r_desc.output)["parameters"] for f in p["flags"]}
    assert {
        "--kwh-ev-mes",
        "--potencia-cargador-kw",
        "--placas-kwp",
        "--zona-solar",
        "--precio-excedente",
        "--coste-instalacion-eur",
        "--bateria-kwh",
    } <= flags

    mcp_res = mcp_analyze_csv(
        csv_path=str(csv_path),
        power_p1_kw=4.6,
        power_p2_kw=3.45,
        ev_monthly_kwh=250,
        solar_kwp=4.0,
        solar_zone="IV",
        offline=True,
        profile_mode="new",
        detail_level="compact",
    )
    assert mcp_res["status"] in {"ok", "degraded"}
    assert _SYNTHETIC_CUPS not in json.dumps(mcp_res, ensure_ascii=False)


def test_powerup3_fuel_history_cap_trends_and_waypoints_full(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PESETA_VPS_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    # Idempotencia v11 -> v12, poda 30d, tope 8.000 filas y BD < 1 MB.
    db_path = tmp_path / "hist_v072.db"
    init_db = LocalDatabase(db_path)
    with sqlite3.connect(init_db.db_path) as conn:
        conn.execute("DROP TABLE IF EXISTS fuel_price_history")
        conn.execute("PRAGMA user_version = 11")
        conn.commit()
    db = LocalDatabase(db_path)
    db_again = LocalDatabase(db_path)
    assert db.get_schema_version() == 12
    assert db_again.get_schema_version() == 12

    today = datetime.now(UTC).date()
    db.record_fuel_price_history(
        [("ST_HIST", "G95E5", Decimal("1.650"))], day=today - timedelta(days=34)
    )
    db.record_fuel_price_history(
        [("ST_HIST", "G95E5", Decimal("1.560"))], day=today - timedelta(days=8)
    )
    db.record_fuel_price_history(
        [("ST_HIST", "G95E5", Decimal("1.550"))], day=today - timedelta(days=3)
    )
    assert len(db.get_fuel_price_history(["ST_HIST"], "G95E5", today=today)["ST_HIST"]) == 2

    # Tendencias: None (<3d), barata hoy, en media, cara hoy.
    assert (
        compute_station_price_trend(
            Decimal("1.500"), [(today - timedelta(days=1), Decimal("1.520"))], today=today
        )
        is None
    )
    hist_base = [
        (today - timedelta(days=10), Decimal("1.500")),
        (today - timedelta(days=5), Decimal("1.510")),
        (today - timedelta(days=1), Decimal("1.500")),
    ]
    assert compute_station_price_trend(Decimal("1.450"), hist_base, today=today).label == (  # type: ignore[union-attr]
        "barata hoy"
    )
    assert compute_station_price_trend(Decimal("1.505"), hist_base, today=today).label == (  # type: ignore[union-attr]
        "en media"
    )
    assert compute_station_price_trend(Decimal("1.560"), hist_base, today=today).label == (  # type: ignore[union-attr]
        "cara hoy"
    )

    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    via = GeoPoint(lat=42.3440, lon=-3.6969, label="Burgos")
    dest = GeoPoint(lat=42.0096, lon=-4.5339, label="Palencia")
    db.save_geocode_cache("madrid", origin)
    db.save_geocode_cache("burgos", via)
    db.save_geocode_cache("palencia", dest)

    class _FakeMiteco:
        def fetch_stations_for_corridor(self, *_a: Any, **_kw: Any) -> MitecoFetchResult:
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="ST_HIST",
                        rotulo="DEMO OIL",
                        municipality="Madrid",
                        province="MADRID",
                        lat=40.42,
                        lon=-3.70,
                        prices={"G95E5": Decimal("1.480")},
                    )
                ],
                source="miteco_mock",
                degraded_mode=False,
                data_freshness=datetime.now(UTC),
            )

    nearby = run_nearby_fuel(
        location_query="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        db=db,
        miteco_client=_FakeMiteco(),  # type: ignore[arg-type]
        use_profile=False,
    )
    assert nearby.result.best_stop is not None
    assert nearby.result.best_stop.price_trend is not None
    assert nearby.result.best_stop.price_trend.label == "barata hoy"

    # Combustión multi-parada y 1-parada + EV con --pasando-por, avoid=tolls y orden Maps URLs.
    cand_a = StationCandidate(
        station_id="F1",
        rotulo="MID OIL",
        municipality="Burgos",
        province="BURGOS",
        lat=42.15,
        lon=-4.10,
        price_eur_l=Decimal("1.45"),
        route_progress=Decimal("0.65"),
        distance_from_origin_km=Decimal("220"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    cand_b = StationCandidate(
        station_id="F2",
        rotulo="NORTH OIL",
        municipality="Palencia",
        province="PALENCIA",
        lat=42.05,
        lon=-4.35,
        price_eur_l=Decimal("1.44"),
        route_progress=Decimal("0.85"),
        distance_from_origin_km=Decimal("420"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    f_multi = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("520"),
        base_duration_min=Decimal("300"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("8.0"),
        tank_capacity_l=Decimal("30"),
        initial_fuel_pct=Decimal("80"),
        candidates=[cand_a, cand_b],
        avoid_tolls=True,
        via_points=[via],
        via_progresses=[Decimal("0.30")],
    )
    assert f_multi.via_points == [via]
    assert f_multi.google_maps_itinerary_url is not None
    assert "avoid=tolls" in f_multi.google_maps_itinerary_url
    assert f_multi.google_maps_itinerary_url.find("42.344") < (
        f_multi.google_maps_itinerary_url.find("42.15")
    )
    assert f_multi.apple_maps_itinerary_url is not None
    assert "42.344" in f_multi.apple_maps_itinerary_url

    ev_c = EvChargerCandidate(
        charger_id="EV1",
        name="FAST DC",
        operator="Ionity",
        lat=42.15,
        lon=-4.10,
        max_power_kw=Decimal("150"),
        price_eur_kwh=Decimal("0.55"),
        route_progress=Decimal("0.70"),
        distance_from_origin_km=Decimal("200"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    ev_res = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("320"),
        base_duration_min=Decimal("190"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17"),
        potencia_max_dc_kw=Decimal("150"),
        candidates=[ev_c],
        soc_inicial_pct=Decimal("75"),
        margen_llegada_pct=Decimal("20"),
        avoid_tolls=True,
        via_points=[via],
        via_progresses=[Decimal("0.35")],
    )
    assert ev_res.google_maps_itinerary_url is not None
    assert "avoid=tolls" in ev_res.google_maps_itinerary_url
    assert ev_res.google_maps_itinerary_url.find("42.344") < (
        ev_res.google_maps_itinerary_url.find("42.15")
    )
    assert ev_res.apple_maps_itinerary_url is not None
    assert "42.344" in ev_res.apple_maps_itinerary_url

    # Caché aislada en run_fuel_optimization y anti-SSRF / max 3.
    with _valhalla_mock(240.0) as hc1:
        b_dir = run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            consumption_l_per_100km=Decimal("6.5"),
            db=db,
            miteco_client=_FakeMiteco(),  # type: ignore[arg-type]
            valhalla_http_client=hc1,
            use_profile=False,
        )
    with _valhalla_mock(305.0) as hc2:
        b_via = run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            waypoints=["Burgos"],
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            consumption_l_per_100km=Decimal("6.5"),
            avoid_tolls=True,
            db=db,
            miteco_client=_FakeMiteco(),  # type: ignore[arg-type]
            valhalla_http_client=hc2,
            use_profile=False,
        )
    assert b_dir.result.base_distance_km == Decimal("240.00")
    assert b_via.result.base_distance_km == Decimal("305.00")
    assert_no_pii(b_via.result.model_dump_json(), context="v072 ruta via")

    with pytest.raises(MapUrlParseError):
        run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            waypoints=["https://evil.invalid/maps/place/x"],
            offline=True,
            db=db,
            use_profile=False,
        )

    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()
    r4 = runner.invoke(
        app,
        [
            "ruta",
            "Madrid",
            "Palencia",
            "--pasando-por",
            "Burgos",
            "--pasando-por",
            "Valladolid",
            "--pasando-por",
            "Segovia",
            "--pasando-por",
            "Ávila",
            "--json",
        ],
    )
    assert r4.exit_code == 2

    # Verificar tope duro 8.000 filas y peseta.db < 1 MB.
    big = [(f"ST_{i}", "G95E5", Decimal("1.500")) for i in range(4200)]
    db.record_fuel_price_history(big, day=today - timedelta(days=1))
    db.record_fuel_price_history(big, day=today)
    with sqlite3.connect(db.db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM fuel_price_history").fetchone()[0]
    assert cnt == LocalDatabase.FUEL_PRICE_HISTORY_MAX_ROWS
    assert db.db_path.stat().st_size < 1_000_000


def test_powerup4_seguros_franquicia_scenarios_describe_and_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    runner = CliRunner()

    res = analyze_insurance_deductible(
        comprehensive_premium_eur=Decimal("820"),
        deductible_premium_eur=Decimal("490"),
        deductible_amount_eur=Decimal("300"),
        third_party_premium_eur=Decimal("260"),
        vehicle_market_value_eur=Decimal("5500"),
    )
    assert res.high_premium_to_value_alert is True
    assert res.break_even_years_no_claim == Decimal("0.91")
    by_pair = {(s.horizon_years, s.at_fault_claims): s for s in res.scenarios}
    assert by_pair[(1, 0)].cheaper_comprehensive_option == "franquicia"
    assert by_pair[(1, 1)].cheaper_comprehensive_option == "franquicia"
    assert by_pair[(1, 2)].cheaper_comprehensive_option == "todo_riesgo"

    r_json = runner.invoke(app, ["seguros", "franquicia", "--demo", "--json"])
    assert r_json.exit_code == 0, r_json.output
    parsed = InsuranceDeductibleAnalysisResult.model_validate_json(r_json.output)
    assert len(parsed.scenarios) == 9
    assert_no_pii(r_json.output, context="v072 seguros franquicia json")

    r_hum = runner.invoke(app, ["seguros", "franquicia", "--demo"])
    assert r_hum.exit_code == 0, r_hum.output
    assert not _ANSI_RE.search(r_hum.output)
    assert "…" not in r_hum.output
    assert max(len(line) for line in r_hum.output.splitlines()) <= 80

    assert runner.invoke(app, ["seguros", "franquicia", "--json"]).exit_code == 2

    r_desc = runner.invoke(app, ["describe", "seguros franquicia", "--json"])
    assert r_desc.exit_code == 0, r_desc.output
    desc = json.loads(r_desc.output)
    assert desc["output_schema"]["title"] == "InsuranceDeductibleAnalysisResult"
    flags = {f for p in desc["parameters"] for f in p["flags"]}
    assert {
        "--prima-todo-riesgo",
        "--prima-franquicia",
        "--franquicia",
        "--prima-terceros",
        "--valor-venal",
    } <= flags
    assert_no_pii(r_desc.output, context="v072 describe seguros franquicia")

    ni = mcp_deductible()
    assert ni["status"] == "needs_input"
    comp = mcp_deductible(demo=True, detail_level="compact")
    full = mcp_deductible(demo=True, detail_level="full")
    assert comp["status"] == "ok"
    assert len(json.dumps(comp)) <= len(json.dumps(full))


def test_tui_pilot_multi_size_smoke() -> None:
    """Verifica renderizado, foco inicial, pestañas 1..7 y ayuda en 80x24, 100x30 y 120x36."""

    async def _run() -> None:
        for size in ((80, 24), (100, 30), (120, 36)):
            tui = PesetaApp(demo=True)
            async with tui.run_test(size=size) as pilot:
                await pilot.pause()
                assert tui.focused is not None
                for key in ("1", "2", "3", "4", "5", "6", "7"):
                    await pilot.press(key)
                    await pilot.pause()
                    assert tui.focused is not None
                await pilot.press("question_mark")
                await pilot.pause()
                body = str(tui.screen.query_one("#help-modal-body").render())
                assert "7." in body and "Hipoteca" in body
                await pilot.press("escape")
                await pilot.pause()

    asyncio.run(_run())


def test_round1_qa_regressions_f1_f2_f3_f4_f5_f6_f8_f9(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regresiones verificadas tras la Ronda 1 de QA ciego (F1-F6, F8, F9)."""
    from peseta_cli.mcp.server import create_mcp_server, optimize_telco_bundle
    from peseta_core.electricity.errors import ElectricityError
    from peseta_core.gas import HeatingError

    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "r1_qa.db"))
    runner = CliRunner()

    # F1: Decimales absurdos/no finitos -> exit 2 JSON / error estructurado MCP (sin traceback).
    for cli_args in (
        [
            "seguros",
            "franquicia",
            "--prima-todo-riesgo",
            "1e400",
            "--prima-franquicia",
            "1",
            "--franquicia",
            "1",
            "--json",
        ],
        [
            "seguros",
            "franquicia",
            "--prima-todo-riesgo",
            "1" + "0" * 26,
            "--prima-franquicia",
            "1",
            "--franquicia",
            "1",
            "--json",
        ],
        ["gas", "calefaccion", "--m2", "1e400", "--offline", "--json"],
        ["luz", "--kwh-p1", "1e400", "--offline", "--json"],
    ):
        res = runner.invoke(app, cli_args)
        assert res.exit_code == 2, f"{cli_args} -> rc={res.exit_code} out={res.output}"
        assert "Traceback" not in res.output

    m_str = mcp_deductible(
        comprehensive_premium_eur="1e400", deductible_premium_eur=1, deductible_amount_eur=1
    )
    m_flt = mcp_deductible(
        comprehensive_premium_eur=1e308, deductible_premium_eur=1, deductible_amount_eur=1
    )
    assert m_str["status"] == "error" and m_str["error"]["code"] == "INVALID_INPUT"
    assert m_flt["status"] == "error" and m_flt["error"]["code"] == "INVALID_INPUT"

    with pytest.raises(HeatingError):
        compare_heating_systems(
            gas_tariffs=load_curated_gas_catalog().tariffs,
            electricity_tariffs=load_curated_catalog().tariffs,
            thermal_demand_kwh=Decimal("1e400"),
        )
    with pytest.raises(ElectricityError):
        inject_ev_valley_charging_hourly(
            _hourly_points(days=1),
            monthly_ev_kwh=Decimal("1e400"),
        )

    # F2: Potencia recomendada P2 coherente con carga EV nocturna (sin contradicción).
    csv_path = tmp_path / "curva_f2.csv"
    _write_synthetic_datadis_csv(csv_path, days=7)
    r_f2 = runner.invoke(
        app,
        [
            "luz",
            "--csv",
            str(csv_path),
            "--potencia-p1",
            "4.6",
            "--potencia-p2",
            "3.45",
            "--kwh-ev-mes",
            "250",
            "--potencia-cargador-kw",
            "3.7",
            "--offline",
            "--json",
        ],
    )
    assert r_f2.exit_code == 0, r_f2.output
    parsed_f2 = ElectricitySimulationOutput.model_validate_json(r_f2.output)
    assert parsed_f2.ev_charging_simulation is not None
    assert parsed_f2.power_optimization is not None
    ev_rec_p2 = parsed_f2.ev_charging_simulation.recommended_p2_kw
    assert parsed_f2.power_optimization.recommended_p2_kw >= ev_rec_p2
    assert parsed_f2.report.power_recommendation.recommended_p2_kw >= ev_rec_p2

    # F3: --placas-kwp sin --csv o fuera de rango -> exit 2 y hint correcto (no red).
    r_f3 = runner.invoke(
        app, ["luz", "--placas-kwp", "3.0", "--kwh-p1", "100", "--offline", "--json"]
    )
    assert r_f3.exit_code == 2
    err_txt = (getattr(r_f3, "stderr", "") or "") + r_f3.output
    assert "MISSING_CSV_FOR_SOLAR" in err_txt
    assert "--csv" in err_txt
    r_f3_rng = runner.invoke(
        app, ["luz", "--csv", str(csv_path), "--placas-kwp", "150", "--offline", "--json"]
    )
    assert r_f3_rng.exit_code == 2

    # F4 & F5: telco {} -> needs_input y mobile_lines acepta lista [50, 25].
    t_empty = optimize_telco_bundle()
    assert t_empty["status"] == "needs_input"
    mf_telco = {m["field"] for m in t_empty["data"]["missing_fields"]}
    assert {"min_fiber_mbps", "mobile_lines"} <= mf_telco

    t_arr = optimize_telco_bundle(min_fiber_mbps=600, mobile_lines=[50, 25], offline=True)
    assert t_arr["status"] == "ok"
    t_bad = optimize_telco_bundle(mobile_lines=[])
    assert t_bad["status"] == "error" and t_bad["error"]["code"] == "INVALID_INPUT"

    async def _tools_bytes() -> int:
        srv = create_mcp_server()
        tools = await srv.list_tools()
        return len(
            json.dumps(
                [t.to_mcp_tool().model_dump(mode="json", exclude_none=True) for t in tools],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )

    assert asyncio.run(_tools_bytes()) <= 19_500

    # F6: --pasando-por "A,B,C,D" rechazado con exit 2.
    r_f6 = runner.invoke(app, ["ruta", "Madrid", "Palencia", "--pasando-por", "A,B,C,D", "--json"])
    assert r_f6.exit_code == 2

    # F8: describe "gas calefaccion" --compact declara payback como ["object", "null"].
    r_f8 = runner.invoke(app, ["describe", "gas calefaccion", "--json", "--compact"])
    assert r_f8.exit_code == 0, r_f8.output
    f8_doc = json.loads(r_f8.output)
    assert f8_doc["output_schema"]["properties"]["payback"]["type"] == ["object", "null"]

    # F9: Etiqueta legible de territorio + aviso TUR en Canarias/Ceuta/Melilla.
    r_f9 = runner.invoke(app, ["gas", "calefaccion", "--demo"])
    assert r_f9.exit_code == 0, r_f9.output
    assert "Península/Baleares" in r_f9.output
    assert "PENINSULA_BALEARES" not in r_f9.output
    can_out = compare_heating_systems(
        gas_tariffs=load_curated_gas_catalog().tariffs,
        electricity_tariffs=load_curated_catalog().tariffs,
        surface_m2=Decimal("80"),
        climate_zone="A",
        postal_code="35001",
    )
    assert any("Canarias, Ceuta o Melilla" in w for w in can_out.warnings)
