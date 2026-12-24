"""Tests unitarios de detección de peajes y --sin-peajes / --con-peajes (v0.6.0)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from textual.widgets import Select
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.ev_chargers import EvChargersFetchResult, RawEvCharger
from peseta_cli.clients.miteco import MitecoFetchResult, MitecoStation
from peseta_cli.mcp.server import (
    get_user_profile,
    optimize_ev_route,
    optimize_fuel_route,
    save_user_profile,
)
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.fuel import (
    _extract_valhalla_toll_metadata,
    _valhalla_public_route_with_tolls,
    _valhalla_route_with_stop,
    run_fuel_optimization,
)
from peseta_cli.services.profile import configure_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui.app import PesetaApp
from peseta_core.fuel import (
    FuelRouteOptimizationResult,
    GeoPoint,
    StationCandidate,
    build_toll_notices,
    optimize_fuel_stops,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import PROFILE_FIELDS, ProfileSnapshot, ProfileValidationError, UserProfile

runner = CliRunner()


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    """Codifica pares (lat, lon) en polyline6 de Valhalla."""
    parts: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        ilat = round(lat * 1_000_000)
        ilon = round(lon * 1_000_000)
        for delta in (ilat - prev_lat, ilon - prev_lon):
            val = ~(delta << 1) if delta < 0 else (delta << 1)
            while val >= 0x20:
                parts.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            parts.append(chr(val + 63))
        prev_lat = ilat
        prev_lon = ilon
    return "".join(parts)


class _StubMiteco:
    def __init__(self) -> None:
        self.station = MitecoStation(
            station_id="st-ap6",
            rotulo="REPSOL",
            municipality="Adanero",
            province="AVILA",
            address="AP-6 km 108",
            schedule="L-D: 24H",
            lat=40.94,
            lon=-4.60,
            prices={"G95E5": Decimal("1.489"), "GOA": Decimal("1.389")},
        )

    def fetch_stations_for_corridor(
        self,
        polyline: list[tuple[float, float]],
        fuel_type: str,
        *,
        offline: bool = False,
    ) -> MitecoFetchResult:
        return MitecoFetchResult(
            stations=[self.station],
            data_freshness=datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
            source="miteco_provincial",
            degraded_mode=False,
            warnings=[],
        )


class _StubEvChargers:
    def fetch_chargers_for_corridor(
        self,
        polyline: list[tuple[float, float]],
        *,
        corridor_radius_m: int = 5000,
        min_power_kw: int = 50,
        offline: bool = False,
    ) -> EvChargersFetchResult:
        return EvChargersFetchResult(
            chargers=[
                RawEvCharger(
                    charger_id="ev-1",
                    name="Ionity Villacastin",
                    operator="IONITY",
                    municipality="Villacastin",
                    province="SEGOVIA",
                    address="AP-6 km 82",
                    lat=41.00,
                    lon=-4.55,
                    max_power_kw=Decimal("150"),
                    connector_type="CCS2",
                    price_eur_kwh=Decimal("0.49"),
                    price_source="cpo_curated",
                )
            ],
            data_freshness=datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
            source="reve_live",
            degraded_mode=False,
            warnings=[],
        )


def _mock_valhalla_transport(
    *,
    recorded_payloads: list[dict[str, Any]] | None = None,
    always_toll: bool = False,
) -> httpx.MockTransport:
    poly = _encode_polyline6([(41.99, -4.53), (41.00, -4.55), (40.42, -3.70)])

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if recorded_payloads is not None:
            recorded_payloads.append(body)
        avoid = body.get("costing_options", {}).get("auto", {}).get("use_tolls") == 0
        if avoid and not always_toll:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": 258.4, "time": 11400, "has_toll": False},
                        "legs": [
                            {
                                "summary": {"has_toll": False},
                                "maneuvers": [
                                    {"length": 120.0, "toll": False, "street_names": ["N-601"]},
                                    {"length": 138.4, "toll": False, "street_names": ["A-6"]},
                                ],
                                "shape": poly,
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 241.2, "time": 9300, "has_toll": True},
                    "legs": [
                        {
                            "summary": {"has_toll": True},
                            "maneuvers": [
                                {"length": 50.0, "toll": False, "street_names": ["A-62"]},
                                {
                                    "length": 34.125,
                                    "toll": True,
                                    "street_names": ["AP-6", "AP-68"],
                                },
                                {"length": 24.305, "toll": True, "street_names": ["AP-6"]},
                            ],
                            "shape": poly,
                        }
                    ],
                }
            },
        )

    return httpx.MockTransport(handler)


def test_extract_valhalla_toll_metadata_decimal_and_dedup() -> None:
    """Extrae has_toll, suma exacta Decimal y deduplica/ordena AP-6 y AP-68."""
    trip = {
        "summary": {"has_toll": True},
        "legs": [
            {
                "summary": {"has_toll": True},
                "maneuvers": [
                    {"length": 12.5, "toll": False, "street_names": ["A-62"]},
                    {"length": 34.125, "toll": True, "street_names": ["AP-68", "AP-6"]},
                    {"length": 24.305, "toll": True, "street_names": [" AP-6 "]},
                    {"length": "bad", "toll": True, "street_names": ["", "AP-6"]},
                ],
            }
        ],
    }
    meta = _extract_valhalla_toll_metadata(trip)
    assert meta.has_toll is True
    assert meta.toll_km == Decimal("58.43")
    assert meta.toll_roads == ["AP-6", "AP-68"]

    free_meta = _extract_valhalla_toll_metadata(
        {"summary": {"has_toll": False}, "legs": [{"maneuvers": [{"length": 10.0, "toll": False}]}]}
    )
    assert free_meta.has_toll is False
    assert free_meta.toll_km == Decimal("0.00")
    assert free_meta.toll_roads == []


def test_valhalla_requests_propagate_use_tolls_and_directions_type() -> None:
    """Verifica use_tolls=0 en ruta base y desvío, y directions_type='maneuvers'."""
    payloads: list[dict[str, Any]] = []
    client = httpx.Client(transport=_mock_valhalla_transport(recorded_payloads=payloads))
    try:
        pts = [GeoPoint(lat=41.99, lon=-4.53), GeoPoint(lat=40.42, lon=-3.70)]
        _, _, _, meta_norm = _valhalla_public_route_with_tolls(
            pts, "https://val.invalid", client, avoid_tolls=False
        )
        assert meta_norm.has_toll is True
        assert meta_norm.toll_km == Decimal("58.43")
        assert meta_norm.toll_roads == ["AP-6", "AP-68"]
        assert payloads[0]["directions_options"]["directions_type"] == "maneuvers"
        assert "costing_options" not in payloads[0]

        _, _, _, meta_free = _valhalla_public_route_with_tolls(
            pts, "https://val.invalid", client, avoid_tolls=True
        )
        assert meta_free.has_toll is False
        assert meta_free.toll_km == Decimal("0.00")
        assert payloads[1]["costing_options"] == {"auto": {"use_tolls": 0}}

        stop = StationCandidate(
            station_id="st-1",
            rotulo="REPSOL",
            municipality="Adanero",
            province="AVILA",
            lat=40.94,
            lon=-4.60,
            price_eur_l=Decimal("1.489"),
            route_progress=Decimal("0.5"),
            distance_from_origin_km=Decimal("120"),
            extra_km=Decimal("1.0"),
            extra_min=Decimal("2.0"),
        )
        _valhalla_route_with_stop(
            pts[0], stop, pts[1], [], "https://val.invalid", client, avoid_tolls=True
        )
        assert payloads[2]["costing_options"] == {"auto": {"use_tolls": 0}}
    finally:
        client.close()


def test_cache_routes_isolation_cold_warm_parity_and_legacy_rows(tmp_path: Path) -> None:
    """Rutas con tolls=1 y tolls=0 no colisionan y preservan metadatos frío == caliente."""
    db = LocalDatabase(tmp_path / "tolls_cache.db")
    payloads: list[dict[str, Any]] = []
    client = httpx.Client(transport=_mock_valhalla_transport(recorded_payloads=payloads))
    try:
        b_cold_toll = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            avoid_tolls=False,
            verify_detour=True,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert b_cold_toll.result.has_toll is True
        assert b_cold_toll.result.toll_km == Decimal("58.43")
        assert b_cold_toll.result.toll_roads == ["AP-6", "AP-68"]
        assert any("AP-6, AP-68" in w and "--sin-peajes" in w for w in b_cold_toll.result.warnings)
        calls_after_toll = len(payloads)

        b_warm_toll = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            avoid_tolls=False,
            verify_detour=True,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert len(payloads) == calls_after_toll
        assert b_warm_toll.result.has_toll == b_cold_toll.result.has_toll
        assert b_warm_toll.result.toll_km == b_cold_toll.result.toll_km
        assert b_warm_toll.result.toll_roads == b_cold_toll.result.toll_roads

        b_cold_free = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            avoid_tolls=True,
            verify_detour=True,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert len(payloads) > calls_after_toll
        assert payloads[calls_after_toll]["costing_options"] == {"auto": {"use_tolls": 0}}
        assert payloads[-1]["costing_options"] == {"auto": {"use_tolls": 0}}
        assert b_cold_free.result.avoid_tolls is True
        assert b_cold_free.result.has_toll is False
        assert b_cold_free.result.toll_km == Decimal("0.00")
        assert b_cold_free.result.toll_roads == []
        assert any(
            "Evitar peajes" in a and "Google/Apple Maps" in a
            for a in b_cold_free.result.assumptions
        )
        assert b_cold_free.result.base_distance_km > b_cold_toll.result.base_distance_km

        # Round-trip multiplica toll_km x2
        b_rt = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            round_trip=True,
            avoid_tolls=False,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert b_rt.result.toll_km == Decimal("116.86")

        # Verificar claves distintas en SQLite y compatibilidad con fila legada sin metadatos
        with sqlite3.connect(db.db_path) as conn:
            keys = {
                str(r[0]) for r in conn.execute("SELECT route_key FROM cache_routes").fetchall()
            }
        assert any(":tolls=1:" in k for k in keys)
        assert any(":tolls=0:" in k for k in keys)

        db.save_route_cache("legacy:key", Decimal("100.00"), Decimal("60.0"), [(40.0, -3.0)])
        legacy = db.get_cached_route_with_meta("legacy:key")
        assert legacy is not None
        assert legacy.has_toll is None
        assert legacy.toll_km is None
        assert legacy.toll_roads == ()
    finally:
        client.close()


def test_ev_route_propagates_use_tolls_and_notices(tmp_path: Path) -> None:
    """EV propaga use_tolls=0 en ruta base y --verificar-desvio y emite avisos de peaje."""
    db = LocalDatabase(tmp_path / "ev_tolls.db")
    payloads: list[dict[str, Any]] = []
    client = httpx.Client(transport=_mock_valhalla_transport(recorded_payloads=payloads))
    try:
        ev_toll = run_ev_route_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            bateria_kwh=Decimal("55"),
            consumo_ev_kwh_100km=Decimal("20"),
            potencia_max_dc_kw=Decimal("150"),
            soc_inicial_pct=Decimal("70"),
            avoid_tolls=False,
            verify_detour=True,
            include_qr=False,
            db=db,
            chargers_client=_StubEvChargers(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert ev_toll.result.has_toll is True
        assert ev_toll.result.toll_roads == ["AP-6", "AP-68"]
        assert any("--sin-peajes" in w for w in ev_toll.result.warnings)

        before_free = len(payloads)
        ev_free = run_ev_route_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            bateria_kwh=Decimal("55"),
            consumo_ev_kwh_100km=Decimal("20"),
            potencia_max_dc_kw=Decimal("150"),
            soc_inicial_pct=Decimal("70"),
            avoid_tolls=True,
            verify_detour=True,
            include_qr=False,
            db=db,
            chargers_client=_StubEvChargers(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert ev_free.result.avoid_tolls is True
        assert ev_free.result.has_toll is False
        assert ev_free.result.toll_km == Decimal("0.00")
        assert len(payloads[before_free:]) >= 2
        assert all(
            p.get("costing_options") == {"auto": {"use_tolls": 0}} for p in payloads[before_free:]
        )
        assert any("Evitar peajes" in a for a in ev_free.result.assumptions)
    finally:
        client.close()


def test_impossible_avoid_tolls_case_warns_honestly(tmp_path: Path) -> None:
    """Si Valhalla no puede evitar peajes (avoid_tolls=True y has_toll=True), avisa honestamente."""
    assumptions, warnings = build_toll_notices(
        avoid_tolls=True,
        has_toll=True,
        toll_km=Decimal("12.40"),
        toll_roads=["AP-6"],
    )
    assert any("Evitar peajes" in a for a in assumptions)
    assert any(
        "No se pudo evitar por completo" in w and "12,4 km" in w and "AP-6" in w for w in warnings
    )

    db = LocalDatabase(tmp_path / "impossible.db")
    client = httpx.Client(transport=_mock_valhalla_transport(always_toll=True))
    try:
        bundle = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            avoid_tolls=True,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert bundle.result.avoid_tolls is True
        assert bundle.result.has_toll is True
        assert any("No se pudo evitar por completo" in w for w in bundle.result.warnings)
    finally:
        client.close()


def test_cli_profile_precedence_override_and_conflicts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida precedencia CLI > perfil > default y error exit 2 ante flags conflictivos."""
    db_file = tmp_path / "cli_tolls.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_file))

    r_conflict_ruta = runner.invoke(
        app,
        ["ruta", "--demo", "--sin-peajes", "--con-peajes", "--json"],
    )
    assert r_conflict_ruta.exit_code == 2

    r_conflict_prof = runner.invoke(
        app,
        ["perfil", "configurar", "--sin-peajes", "--con-peajes", "--json"],
    )
    assert r_conflict_prof.exit_code == 2

    r_cfg = runner.invoke(app, ["perfil", "configurar", "--sin-peajes", "--json"])
    assert r_cfg.exit_code == 0, r_cfg.output
    snap = ProfileSnapshot.model_validate_json(r_cfg.stdout)
    assert snap.profile.evitar_peajes is True
    assert snap.sources["evitar_peajes"] == "perfil"
    assert snap.persisted is True

    r_show = runner.invoke(app, ["perfil", "mostrar"])
    assert r_show.exit_code == 0
    assert "evitar_peajes" in r_show.stdout
    assert "sí" in r_show.stdout

    db = LocalDatabase(db_file)
    client = httpx.Client(transport=_mock_valhalla_transport())
    try:
        inherited = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert inherited.result.avoid_tolls is True
        assert inherited.result.has_toll is False

        overridden = run_fuel_optimization(
            origin="41.99,-4.53",
            destination="40.42,-3.70",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("45"),
            avoid_tolls=False,
            include_qr=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=client,
        )
        assert overridden.result.avoid_tolls is False
        assert overridden.result.has_toll is True
    finally:
        client.close()

    r_reset_toll = runner.invoke(app, ["perfil", "configurar", "--con-peajes", "--json"])
    assert r_reset_toll.exit_code == 0
    snap_after = ProfileSnapshot.model_validate_json(r_reset_toll.stdout)
    assert snap_after.profile.evitar_peajes is False

    # Retrocompatibilidad JSON en optimize_fuel_stops sin peajes
    res_demo = optimize_fuel_stops(
        origin=GeoPoint(lat=40.4, lon=-3.7),
        destination=GeoPoint(lat=39.4, lon=-0.3),
        fuel_type="G95E5",
        base_distance_km=Decimal("350"),
        base_duration_min=Decimal("210"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[],
    )
    assert (
        FuelRouteOptimizationResult.model_validate_json(res_demo.model_dump_json()).has_toll is None
    )


def test_sqlite_atomic_migration_v10_to_v11(tmp_path: Path) -> None:
    """Migra BD v10 -> v11 sin perder datos y con evitar_peajes NOT NULL DEFAULT 0."""
    db_path = tmp_path / "v10.db"
    LocalDatabase(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE user_profile")
        conn.execute("DROP TABLE cache_routes")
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
                marcas_excluidas TEXT,
                descuentos_marca TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO user_profile (id, territorio, carburante, mcp_profile_policy, updated_at) "
            "VALUES (1, 'canarias', 'GOA', 'always', '2026-12-20T00:00:00+00:00')"
        )
        conn.execute(
            """
            CREATE TABLE cache_routes (
                route_key TEXT PRIMARY KEY,
                dist_km TEXT NOT NULL,
                dur_min TEXT NOT NULL,
                polyline_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO cache_routes VALUES "
            "('legacy', '10.0', '12.0', '[[40.0,-3.0]]', '2099-01-01T00:00:00+00:00')"
        )
        conn.execute("PRAGMA user_version = 10")

    migrated = LocalDatabase(db_path)
    assert migrated.get_schema_version() == 12
    assert len(PROFILE_FIELDS) == 19
    assert UserProfile().evitar_peajes is False
    snap = migrated.get_user_profile()
    assert snap.profile.territorio == "canarias"
    assert snap.profile.evitar_peajes is False
    assert snap.sources["evitar_peajes"] == "fabrica"
    assert snap.persisted is True

    legacy = migrated.get_cached_route_with_meta("legacy")
    assert legacy is not None
    assert legacy.has_toll is None
    assert legacy.toll_km is None
    assert legacy.toll_roads == ()

    with sqlite3.connect(db_path) as conn:
        prof_cols = {
            str(r[1]): (int(r[3]), r[4])
            for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
        }
        route_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(cache_routes)").fetchall()}
    assert prof_cols["evitar_peajes"] == (1, "0")
    assert {"has_toll", "toll_km", "toll_roads_json"}.issubset(route_cols)

    saved = configure_profile(evitar_peajes=True, db=migrated)
    assert saved.profile.evitar_peajes is True
    assert saved.sources["evitar_peajes"] == "perfil"


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
def test_tui_pilot_profile_avoid_tolls_all_sizes(
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica carga/guardado de #profile-evitar-peajes en 80x24, 100x30 y 120x36."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / f"tui_tolls_{size[0]}.db"))

    async def _run() -> None:
        tui_app = PesetaApp(demo=True)
        async with tui_app.run_test(size=size) as pilot:
            await pilot.press("6")
            await pilot.pause()
            sel = tui_app.query_one("#profile-evitar-peajes", Select)
            assert sel.value == "no"
            sel.value = "yes"
            await pilot.pause()
            await pilot.click("#btn-profile-save")
            await pilot.pause()
            assert tui_app.query_one("#profile-evitar-peajes", Select).value == "yes"
            snap = LocalDatabase().get_user_profile()
            assert snap.profile.evitar_peajes is True
            await pilot.press("q")

    import asyncio

    asyncio.run(_run())


def test_mcp_profile_and_route_avoid_tolls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida MCP save/get_user_profile y optimize_{fuel,ev}_route con avoid_tolls."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_tolls.db"))
    with pytest.raises(ProfileValidationError):
        save_user_profile(avoid_tolls=True, evitar_peajes=False)

    saved = save_user_profile(avoid_tolls=True, mcp_profile_policy="always")
    assert saved["data"]["profile"]["evitar_peajes"] is True
    loaded = get_user_profile()
    assert loaded["data"]["profile"]["evitar_peajes"] is True
    assert loaded["data"]["sources"]["evitar_peajes"] == "perfil"

    fuel_demo = optimize_fuel_route(demo=True, avoid_tolls=True)
    assert fuel_demo["data"]["avoid_tolls"] is True
    assert_no_pii(json.dumps(fuel_demo), context="mcp fuel avoid_tolls")

    ev_demo = optimize_ev_route(demo=True, avoid_tolls=True)
    assert ev_demo["data"]["avoid_tolls"] is True
    assert_no_pii(json.dumps(ev_demo), context="mcp ev avoid_tolls")
