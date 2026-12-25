"""Tests unitarios de Fase 3 v0.7.2: histórico 30d de gasolineras y --pasando-por."""

from __future__ import annotations

import asyncio
import json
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
    _merge_via_points,
    create_mcp_server,
)
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import EvChargerCandidate, optimize_ev_route
from peseta_core.fuel import (
    FuelError,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    compute_station_price_trend,
    optimize_fuel_stops,
)
from peseta_core.privacy import assert_no_pii


def _make_v11_db(path: Path) -> None:
    """Crea una BD v11 sintética válida (sin fuel_price_history) para probar migración 11->12."""
    db = LocalDatabase(path)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("DROP TABLE IF EXISTS fuel_price_history")
        conn.execute("PRAGMA user_version = 11")
        conn.commit()


def _valhalla_mock(dist_km: float = 240.0, dur_s: int = 8400) -> httpx.Client:
    # Polyline6 simple Madrid -> Burgos -> Palencia (3 puntos).
    def _encode_p6(coords: list[tuple[float, float]]) -> str:
        out: list[str] = []
        prev_lat = 0
        prev_lon = 0
        for lat, lon in coords:
            ilat = round(lat * 1_000_000)
            ilon = round(lon * 1_000_000)
            for v in (ilat - prev_lat, ilon - prev_lon):
                sv = ~(v << 1) if v < 0 else (v << 1)
                while sv >= 0x20:
                    out.append(chr((0x20 | (sv & 0x1F)) + 63))
                    sv >>= 5
                out.append(chr(sv + 63))
            prev_lat, prev_lon = ilat, ilon
        return "".join(out)

    shape = _encode_p6([(40.4168, -3.7038), (42.3440, -3.6969), (42.0096, -4.5339)])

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


def test_sqlite_v11_to_v12_migration_pruning_and_cap(tmp_path: Path) -> None:
    empty_path = tmp_path / "empty.db"
    empty_db = LocalDatabase(empty_path)
    assert empty_db.get_schema_version() == 12
    assert "fuel_price_history" in empty_db.list_tables()

    v11_path = tmp_path / "v11.db"
    _make_v11_db(v11_path)
    migrated = LocalDatabase(v11_path)
    assert migrated.get_schema_version() == 12
    assert "fuel_price_history" in migrated.list_tables()

    today = date(2026, 12, 24)
    # Poda automática > 30 días.
    migrated.record_fuel_price_history(
        [("ST1", "G95E5", Decimal("1.600"))], day=today - timedelta(days=35)
    )
    migrated.record_fuel_price_history(
        [("ST1", "G95E5", Decimal("1.520"))], day=today - timedelta(days=2)
    )
    migrated.record_fuel_price_history([("ST1", "G95E5", Decimal("1.480"))], day=today)
    hist = migrated.get_fuel_price_history(["ST1"], "G95E5", today=today)
    assert len(hist["ST1"]) == 2
    assert all(d >= today - timedelta(days=29) for d, _ in hist["ST1"])

    # Tope máximo <= 8.000 filas (y BD < 1 MB).
    big_obs = [(f"S{i}", "G95E5", Decimal("1.500")) for i in range(4200)]
    migrated.record_fuel_price_history(big_obs, day=today - timedelta(days=1))
    migrated.record_fuel_price_history(big_obs, day=today)
    with sqlite3.connect(migrated.db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM fuel_price_history").fetchone()[0]
    assert cnt == LocalDatabase.FUEL_PRICE_HISTORY_MAX_ROWS
    assert migrated.db_path.stat().st_size < 1_000_000


def test_price_trend_calculation_and_nearby_fuel_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    today = datetime.now(UTC).date()
    # < 3 días -> None
    assert (
        compute_station_price_trend(
            Decimal("1.500"), [(today - timedelta(days=1), Decimal("1.520"))], today=today
        )
        is None
    )
    # Barata hoy (<= -0.015 vs media 30d)
    t_cheap = compute_station_price_trend(
        Decimal("1.450"),
        [
            (today - timedelta(days=10), Decimal("1.500")),
            (today - timedelta(days=5), Decimal("1.510")),
            (today - timedelta(days=1), Decimal("1.500")),
        ],
        today=today,
    )
    assert t_cheap is not None and t_cheap.label == "barata hoy"
    assert t_cheap.delta_vs_avg_eur_l < Decimal("-0.015")

    # Cara hoy (>= +0.015 vs media 30d)
    t_exp = compute_station_price_trend(
        Decimal("1.560"),
        [
            (today - timedelta(days=8), Decimal("1.500")),
            (today - timedelta(days=4), Decimal("1.510")),
            (today - timedelta(days=1), Decimal("1.500")),
        ],
        today=today,
    )
    assert t_exp is not None and t_exp.label == "cara hoy"

    # En media
    t_mid = compute_station_price_trend(
        Decimal("1.505"),
        [
            (today - timedelta(days=8), Decimal("1.500")),
            (today - timedelta(days=2), Decimal("1.500")),
        ],
        today=today,
    )
    assert t_mid is not None and t_mid.label == "en media"

    # Integración con run_nearby_fuel y render CLI.
    db_path = tmp_path / "nearby_hist.db"
    db = LocalDatabase(db_path)
    db.record_fuel_price_history(
        [("ST_A", "G95E5", Decimal("1.560"))], day=today - timedelta(days=10)
    )
    db.record_fuel_price_history(
        [("ST_A", "G95E5", Decimal("1.550"))], day=today - timedelta(days=3)
    )
    db.save_geocode_cache("madrid", GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid"))

    class _FakeMiteco:
        def fetch_stations_for_corridor(self, *_a: Any, **_kw: Any) -> MitecoFetchResult:
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="ST_A",
                        rotulo="DEMO PETROL",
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

    bundle = run_nearby_fuel(
        location_query="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        db=db,
        miteco_client=_FakeMiteco(),  # type: ignore[arg-type]
        use_profile=False,
    )
    assert bundle.result.best_stop is not None
    assert bundle.result.best_stop.price_trend is not None
    assert bundle.result.best_stop.price_trend.label == "barata hoy"
    assert_no_pii(bundle.result.model_dump_json(), context="nearby fuel trend")

    # CLI validation: >3 --pasando-por -> exit 2
    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()
    r4 = runner.invoke(
        app,
        [
            "ruta",
            "Madrid",
            "Palencia",
            "--pasando-por",
            "A",
            "--pasando-por",
            "B",
            "--pasando-por",
            "C",
            "--pasando-por",
            "D",
            "--json",
        ],
    )
    assert r4.exit_code == 2


def test_via_points_ordering_maps_urls_ssrf_and_cache_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PESETA_VPS_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    via = GeoPoint(lat=42.3440, lon=-3.6969, label="Burgos")
    dest = GeoPoint(lat=42.0096, lon=-4.5339, label="Palencia")

    # 1. Combustión 1-parada con via_point antes de la estación -> orden exacto + avoid=tolls.
    cand = StationCandidate(
        station_id="F1",
        rotulo="MID OIL",
        municipality="Burgos",
        province="BURGOS",
        lat=42.15,
        lon=-4.10,
        price_eur_l=Decimal("1.45"),
        route_progress=Decimal("0.75"),
        distance_from_origin_km=Decimal("180"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    f_res = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("240"),
        base_duration_min=Decimal("140"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[cand],
        avoid_tolls=True,
        via_points=[via],
        via_progresses=[Decimal("0.40")],
    )
    assert f_res.via_points == [via]
    assert f_res.google_maps_itinerary_url is not None
    assert "avoid=tolls" in f_res.google_maps_itinerary_url
    g_url = f_res.google_maps_itinerary_url
    assert g_url.find("42.344") < g_url.find("42.15")

    # 2. EV 0-paradas y multi-parada con via_point y avoid=tolls.
    ev_0 = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("150"),
        base_duration_min=Decimal("90"),
        bateria_kwh=Decimal("75"),
        consumo_ev_kwh_100km=Decimal("17"),
        potencia_max_dc_kw=Decimal("150"),
        candidates=[],
        avoid_tolls=True,
        via_points=[via],
        via_progresses=[Decimal("0.50")],
    )
    assert ev_0.via_points == [via]
    assert ev_0.google_maps_itinerary_url is not None
    assert "avoid=tolls" in ev_0.google_maps_itinerary_url
    assert "42.344" in ev_0.google_maps_itinerary_url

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
    ev_1 = optimize_ev_route(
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
        via_progresses=[Decimal("0.40")],
    )
    assert ev_1.via_points == [via]
    assert ev_1.google_maps_itinerary_url is not None
    assert ev_1.google_maps_itinerary_url.find("42.344") < ev_1.google_maps_itinerary_url.find(
        "42.15"
    )

    # 3. Anti-SSRF en --pasando-por y caché aislada.
    db = LocalDatabase(tmp_path / "via_cache.db")
    with pytest.raises(MapUrlParseError):
        run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            waypoints=["https://evil.example/maps/place/foo"],
            offline=True,
            db=db,
            use_profile=False,
        )
    with pytest.raises(FuelError, match="Máximo 3"):
        run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            waypoints=["A", "B", "C", "D"],
            offline=True,
            db=db,
            use_profile=False,
        )

    db.save_geocode_cache("madrid", origin)
    db.save_geocode_cache("burgos", via)
    db.save_geocode_cache("palencia", dest)

    class _CorridorMiteco:
        def fetch_stations_for_corridor(self, *_a: Any, **_kw: Any) -> MitecoFetchResult:
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="M1",
                        rotulo="DEMO OIL",
                        municipality="Burgos",
                        province="BURGOS",
                        lat=42.34,
                        lon=-3.70,
                        prices={"G95E5": Decimal("1.499")},
                    )
                ],
                source="miteco_mock",
                degraded_mode=False,
                data_freshness=datetime.now(UTC),
            )

    with _valhalla_mock(240.0) as hc1:
        b_direct = run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            consumption_l_per_100km=Decimal("6.5"),
            db=db,
            miteco_client=_CorridorMiteco(),  # type: ignore[arg-type]
            valhalla_http_client=hc1,
            use_profile=False,
        )
    with _valhalla_mock(310.0) as hc2:
        b_via = run_fuel_optimization(
            origin="Madrid",
            destination="Palencia",
            waypoints=["Burgos"],
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            consumption_l_per_100km=Decimal("6.5"),
            avoid_tolls=True,
            db=db,
            miteco_client=_CorridorMiteco(),  # type: ignore[arg-type]
            valhalla_http_client=hc2,
            use_profile=False,
        )
    # Cachés aisladas: el trayecto directo (240 km) y el que pasa por Burgos (310 km) no colisionan.
    assert b_direct.result.base_distance_km == Decimal("240.00")
    assert b_via.result.base_distance_km == Decimal("310.00")
    assert b_via.result.via_points and b_via.result.via_points[0].label == "Burgos"
    assert b_via.result.google_maps_itinerary_url is not None
    assert "avoid=tolls" in b_via.result.google_maps_itinerary_url

    # MCP _merge_via_points y tamaño tools/list.
    assert _merge_via_points(["Burgos"], "Valladolid, Palencia") == [
        "Burgos",
        "Valladolid",
        "Palencia",
    ]
    with pytest.raises(Exception, match="Máximo 3"):
        _merge_via_points(["A", "B"], ["C", "D"])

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
