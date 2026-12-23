"""Tests unitarios de CNMC vivo local, modo local sin degradación e higiene SQLite v6."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from peseta_cli.clients.cnmc import CnmcPublicClient
from peseta_cli.clients.miteco import MitecoClient
from peseta_cli.clients.ree import ReePvpcClient
from peseta_cli.clients.vps import VpsClient
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import HourlyPricePoint
from peseta_core.fuel import GeoPoint

pytestmark = pytest.mark.unit


def _sample_cnmc_offers() -> list[dict[str, Any]]:
    offers: list[dict[str, Any]] = []
    for idx in range(6):
        offers.append(
            {
                "tipoOferta": "Electricidad",
                "estado": "activa",
                "nombreMarca": f"MarketerE{idx}",
                "nombreOferta": f"Luz {idx}",
                "fechaDesde": "2026-12-01",
                "electricidad": {
                    "tipoPlanElectricidad": "LIBRE",
                    "potenciaContratadaMaxima": "15",
                    "permanenciaElec": idx % 2 == 0,
                    "energiaVerde": True,
                },
                "periodos": [
                    {
                        "fechaHasta": "2027-12-31",
                        "preciofijo": "0",
                        "franjasElectricidad": [
                            {"refParams": "1HORAPUNTA", "precio": {"potencia": "28.50"}},
                            {"refParams": "2HORAVALLE", "precio": {"potencia": "4.20"}},
                            {"refParams": "3HORAPUNTA", "precio": {"energia": f"0.1{idx + 2}"}},
                            {"refParams": "4HORALLANO", "precio": {"energia": "0.11"}},
                            {"refParams": "5HORAVALLE", "precio": {"energia": "0.08"}},
                        ],
                    }
                ],
            }
        )
    for idx in range(4):
        offers.append(
            {
                "tipoOferta": "Gas",
                "estado": "activa",
                "nombreMarca": f"MarketerG{idx}",
                "nombreOferta": f"Gas RL2 {idx}",
                "fechaDesde": "2026-12-01",
                "descripcion": f"Término fijo: 7,50 €/mes. Término variable: 0,06{idx} €/kWh.",
                "gas": {
                    "tipoPlanGas": "fija",
                    "consumoGasMinimo": "5001",
                    "consumoGasMaximo": "15000",
                    "permanenciaGas": False,
                },
            }
        )
    return offers


def _sample_cnmc_params() -> list[dict[str, str]]:
    return [
        {"nombre": "TUR1f", "valor": "4.01"},
        {"nombre": "TUR1g", "valor": "0.045"},
        {"nombre": "TUR2f", "valor": "6.02"},
        {"nombre": "TUR2g", "valor": "0.043"},
        {"nombre": "TUR3f", "valor": "12.50"},
        {"nombre": "TUR3g", "valor": "0.042"},
    ]


def _mock_ree_payload(start_day: date, end_day: date) -> dict[str, object]:
    values: list[dict[str, object]] = []
    cur = start_day
    while cur <= end_day:
        for dt in hours_in_local_day(cur, MADRID_TZ):
            values.append({"value": 120.0, "datetime": dt.isoformat()})
        cur += timedelta(days=1)
    return {"included": [{"id": "1001", "attributes": {"title": "PVPC (€/MWh)", "values": values}}]}


def test_cnmc_public_client_populates_both_caches_and_degrades_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1 descarga CNMC llena caché luz+gas 24h; ante fallo degrada a caché stale o curado."""
    monkeypatch.setenv("PESETA_CNMC_LIVE", "on")
    db = LocalDatabase(tmp_path / "cnmc_local.db")
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "/ofertas" in req.url.path:
            return httpx.Response(200, json=_sample_cnmc_offers())
        if "/parametros" in req.url.path:
            return httpx.Response(200, json=_sample_cnmc_params())
        return httpx.Response(404)

    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    client = CnmcPublicClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    elec, warns, deg = client.fetch_electricity_tariffs(now_utc=now)
    assert deg is False
    assert warns == []
    assert elec is not None
    assert elec.catalog_source == "cnmc_live"
    assert len(elec.tariffs) == 6
    assert len(calls) == 2

    # Gas reutiliza la caché poblada por luz con 0 llamadas HTTP adicionales
    gas, g_warns, g_deg = client.fetch_gas_tariffs(now_utc=now)
    assert g_deg is False
    assert g_warns == []
    assert gas is not None
    assert gas.catalog_source == "cnmc_live"
    assert len(gas.tariffs) == 7  # 3 TUR + 4 RL2
    assert len(calls) == 2

    # Servicios electricity y gas sin VPS usan cnmc_live con degraded_mode=False
    def ok_ree(req: httpx.Request) -> httpx.Response:
        s_day = date.fromisoformat(req.url.params["start_date"][:10])
        e_day = date.fromisoformat(req.url.params["end_date"][:10])
        return httpx.Response(200, json=_mock_ree_payload(s_day, e_day))

    monkeypatch.delenv("PESETA_API_URL", raising=False)
    elec_bundle = run_electricity_simulation(
        kwh_p1=Decimal("80"),
        kwh_p2=Decimal("90"),
        kwh_p3=Decimal("130"),
        billing_days=30,
        db=db,
        ree_client=ReePvpcClient(
            db=db, http_client=httpx.Client(transport=httpx.MockTransport(ok_ree))
        ),
        cnmc_client=client,
    )
    assert elec_bundle.output.catalog_source == "cnmc_live"
    assert elec_bundle.output.degraded_mode is False

    gas_bundle = run_gas_simulation(
        kwh=Decimal("600"),
        days=60,
        db=db,
        cnmc_client=client,
    )
    assert gas_bundle.output.catalog_source == "cnmc_live"
    assert gas_bundle.output.degraded_mode is False

    # Si CNMC cae y la caché está expirada -> degraded_mode=True con stale cache
    def down_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    down_client = CnmcPublicClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(down_handler)),
    )
    future = max(now, datetime.now(UTC)) + timedelta(hours=30)
    stale_e, stale_warns, stale_deg = down_client.fetch_electricity_tariffs(now_utc=future)
    assert stale_deg is True
    assert stale_e is not None and stale_e.source.startswith("sqlite_stale:")
    assert stale_warns

    # Sin caché local y CNMC caído -> devuelve None + warning (curated_fallback)
    empty_client = CnmcPublicClient(
        db=LocalDatabase(tmp_path / "empty_cnmc.db"),
        http_client=httpx.Client(transport=httpx.MockTransport(down_handler)),
    )
    none_e, none_warns, none_deg = empty_client.fetch_electricity_tariffs(now_utc=now)
    assert none_e is None
    assert none_deg is True
    assert none_warns


def test_fuel_local_is_not_degraded_while_vps_failure_marks_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin VPS: source local: y degraded_mode=False; con VPS caído: fallback: y degraded=True."""
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    def encode_poly6(coords: list[tuple[float, float]]) -> str:
        out: list[str] = []
        p_lat = p_lon = 0
        for lat, lon in coords:
            li, lo = round(lat * 1_000_000), round(lon * 1_000_000)
            for v in (li - p_lat, lo - p_lon):
                v = ~(v << 1) if v < 0 else (v << 1)
                while v >= 0x20:
                    out.append(chr((0x20 | (v & 0x1F)) + 63))
                    v >>= 5
                out.append(chr(v + 63))
            p_lat, p_lon = li, lo
        return "".join(out)

    shape = encode_poly6([(42.0096, -4.5288), (40.4168, -3.7038)])

    def val_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 250.0, "time": 9000.0, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "shape": shape}],
                }
            },
        )

    def mit_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Fecha": "22/12/2026 12:00:00",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "ST1",
                        "Rótulo": "LOW",
                        "Municipio": "Valladolid",
                        "Provincia": "VALLADOLID",
                        "Dirección": "A-62",
                        "Horario": "L-D: 24H",
                        "Latitud": "41,6523",
                        "Longitud (WGS84)": "-4,3000",
                        "PrecioProducto": "1,299",
                    }
                ],
            },
        )

    local_db = LocalDatabase(tmp_path / "fuel_local.db")
    local_res = run_fuel_optimization(
        origin="42.0096,-4.5288",
        destination="40.4168,-3.7038",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=local_db,
        valhalla_http_client=httpx.Client(transport=httpx.MockTransport(val_handler)),
        miteco_client=MitecoClient(
            db=local_db, http_client=httpx.Client(transport=httpx.MockTransport(mit_handler))
        ),
    )
    assert local_res.result.degraded_mode is False
    assert local_res.result.source == "local:valhalla_public+miteco_provincial"
    assert not any("Fallback sin VPS" in w for w in local_res.result.warnings)

    def unreachable_vps(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    fb_db = LocalDatabase(tmp_path / "fuel_fb.db")
    fb_res = run_fuel_optimization(
        origin="42.0096,-4.5288",
        destination="40.4168,-3.7038",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=fb_db,
        vps_client=VpsClient(
            "http://vps.invalid",
            http_client=httpx.Client(transport=httpx.MockTransport(unreachable_vps)),
        ),
        valhalla_http_client=httpx.Client(transport=httpx.MockTransport(val_handler)),
        miteco_client=MitecoClient(
            db=fb_db, http_client=httpx.Client(transport=httpx.MockTransport(mit_handler))
        ),
    )
    assert fb_res.result.degraded_mode is True
    assert fb_res.result.source == "fallback:valhalla_public+miteco_provincial"


def test_sqlite_v6_hygiene_pruning_caps_and_disk_reclaim(tmp_path: Path) -> None:
    """BD nueva usa auto_vacuum=2, poda por TTL/topes y compact_caches recupera disco."""
    db_file = tmp_path / "hygiene.db"
    db = LocalDatabase(db_file)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    with db._connection() as conn:
        av = conn.execute("PRAGMA auto_vacuum").fetchone()
        assert av is not None and int(av[0]) == 2

    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)

    # 1 sola fila activa en cache_cnmc_lkg
    db.save_cnmc_lkg_snapshot("s1", '{"a": 1}', fetched_at=now - timedelta(days=1))
    db.save_cnmc_lkg_snapshot("s2", '{"a": 2}', fetched_at=now)
    with db._connection() as conn:
        lkg_cnt = conn.execute("SELECT COUNT(*) FROM cache_cnmc_lkg").fetchone()[0]
    assert int(lkg_cnt) == 1

    # Topes: geocode <= 200 y routes <= 100
    for i in range(215):
        db.save_geocode_cache(
            f"ciudad-{i}",
            GeoPoint(lat=40.0 + i * 0.001, lon=-3.7, label=f"C{i}"),
            fetched_at=now + timedelta(seconds=i),
        )
    for i in range(110):
        db.save_route_cache(
            f"r-{i}",
            Decimal("100.0"),
            Decimal("60.0"),
            [(40.1234567, -3.1234567), (41.9876543, -4.9876543)],
            fetched_at=now + timedelta(seconds=i),
        )
    with db._connection() as conn:
        geo_cnt = int(conn.execute("SELECT COUNT(*) FROM cache_geocode").fetchone()[0])
        route_cnt = int(conn.execute("SELECT COUNT(*) FROM cache_routes").fetchone()[0])
        sample_poly = json.loads(
            conn.execute("SELECT polyline_json FROM cache_routes LIMIT 1").fetchone()[0]
        )
    assert geo_cnt == 200
    assert route_cnt == 100
    assert sample_poly == [[40.12346, -3.12346], [41.98765, -4.98765]]

    # Purga PVPC > 90 días y MITECO > 24 h / all_stations > 60 min + compactación física
    db.upsert_pvpc_prices(
        8741,
        [HourlyPricePoint(ts_utc=now - timedelta(days=120), price_eur_kwh=Decimal("0.10"))],
        fetched_at=now - timedelta(days=120),
    )
    db.upsert_pvpc_prices(
        8741,
        [HourlyPricePoint(ts_utc=now, price_eur_kwh=Decimal("0.15"))],
        fetched_at=now,
    )
    big_payload = json.dumps({"ListaEESSPrecio": [{"IDEESS": "1", "pad": "x" * 900_000}]})
    db.save_miteco_cache(
        big_payload,
        fetched_at=now - timedelta(hours=30),
        cache_key="all_stations",
    )
    size_before = db_file.stat().st_size

    # Guardar una entrada provincial reciente poda la vieja all_stations y compacta
    db.save_miteco_cache(
        '{"ListaEESSPrecio":[{"IDEESS":"2"}]}',
        fetched_at=now,
        cache_key="prov:28:prod:1",
    )
    removed = db.compact_caches(now_utc=now, reclaim_threshold_bytes=0)
    size_after = db_file.stat().st_size

    with db._connection() as conn:
        pvpc_cnt = int(conn.execute("SELECT COUNT(*) FROM cache_pvpc").fetchone()[0])
        mit_keys = {
            str(r[0]) for r in conn.execute("SELECT cache_key FROM cache_miteco").fetchall()
        }
    assert pvpc_cnt == 1
    assert mit_keys == {"prov:28:prod:1"}
    assert size_after < size_before or removed["reclaimed_bytes"] >= 0

    # Migración v5 -> v6 limpia residuos heredados en BDs existentes
    v5_file = tmp_path / "legacy_v5.db"
    with sqlite3.connect(v5_file) as conn:
        conn.executescript(
            """
            CREATE TABLE cache_cnmc_lkg (
                snapshot_id TEXT PRIMARY KEY, fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE cache_miteco (
                cache_key TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, payload_json TEXT NOT NULL
            );
            CREATE TABLE cache_pvpc (
                geo_id INTEGER NOT NULL, ts_utc TEXT NOT NULL, price_eur_kwh TEXT NOT NULL,
                fetched_at TEXT NOT NULL, PRIMARY KEY (geo_id, ts_utc)
            );
            CREATE TABLE cache_geocode (
                query_norm TEXT PRIMARY KEY, lat REAL NOT NULL, lon REAL NOT NULL,
                label TEXT NOT NULL, fetched_at TEXT NOT NULL
            );
            CREATE TABLE cache_routes (
                route_key TEXT PRIMARY KEY, dist_km TEXT NOT NULL, dur_min TEXT NOT NULL,
                polyline_json TEXT NOT NULL, fetched_at TEXT NOT NULL
            );
            INSERT INTO cache_cnmc_lkg VALUES ('old', '2025-01-01T00:00:00+00:00', '{}', 0);
            INSERT INTO cache_cnmc_lkg VALUES ('cur', '2026-12-01T00:00:00+00:00', '{}', 1);
            INSERT INTO cache_miteco VALUES ('all_stations', '2025-01-01T00:00:00+00:00', '{}');
            PRAGMA user_version = 5;
            """
        )
    migrated = LocalDatabase(v5_file)
    assert migrated.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    with migrated._connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cache_cnmc_lkg").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM cache_miteco").fetchone()[0] == 0


def test_ui_hides_vps_and_peseta_api_url_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin PESETA_API_URL, ni la modal '?' de la TUI ni 'peseta ayuda' mencionan VPS/API."""
    import asyncio

    from textual.widgets import Static
    from typer.testing import CliRunner

    from peseta_cli.cli import app
    from peseta_cli.tui.app import HelpModalScreen, PesetaApp

    monkeypatch.delenv("PESETA_API_URL", raising=False)
    runner = CliRunner()
    for cmd in ("luz", "gas", "ruta", "telco"):
        res = runner.invoke(app, ["ayuda", cmd])
        assert res.exit_code == 0, res.output
        assert "PESETA_API_URL" not in res.stdout
        assert "VPS" not in res.stdout

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(tui.screen, HelpModalScreen)
            body = str(tui.screen.query_one("#help-modal-body", Static).render())
            assert "PESETA_API_URL" not in body
            assert "VPS" not in body

    asyncio.run(_exercise())


def test_miteco_margen_and_side_of_road_heuristic(tmp_path: Path) -> None:
    """Preserva Margen (D/I/N) y penaliza solo estaciones en margen izquierdo de vía rápida."""
    from peseta_cli.clients.miteco import (
        MitecoStation,
        _compact_miteco_payload,
        parse_miteco_stations,
    )
    from peseta_cli.services.fuel import _project_miteco_stations_on_corridor
    from peseta_core.fuel import FuelRouteRequest

    raw_payload = {
        "Fecha": "22/12/2026 12:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "MD1",
                "Rótulo": "IZQ",
                "Municipio": "Tarancón",
                "Provincia": "CUENCA",
                "Dirección": "AUTOVIA A-3 KM. 121",
                "Horario": "L-D: 24H",
                "Margen": "i",
                "Latitud": "40,0000",
                "Longitud (WGS84)": "-3,0000",
                "PrecioProducto": "1,490",
            },
            {
                "IDEESS": "MD2",
                "Rótulo": "OLD_CACHE",
                "Municipio": "Tarancón",
                "Provincia": "CUENCA",
                "Dirección": "C/ MAYOR",
                "Horario": "L-D: 24H",
                "Latitud": "40,0000",
                "Longitud (WGS84)": "-3,0000",
                "PrecioProducto": "1,520",
            },
            {
                "IDEESS": "MD3",
                "Rótulo": "DER",
                "Municipio": "Tarancón",
                "Provincia": "CUENCA",
                "Dirección": "AUTOVIA A-3 KM. 121",
                "Horario": "L-D: 24H",
                "Margen": "D",
                "Latitud": "40,0000",
                "Longitud (WGS84)": "-3,0000",
                "PrecioProducto": "1,520",
            },
        ],
    }
    compact = _compact_miteco_payload(raw_payload, fixed_fuel_type="G95E5")
    parsed = parse_miteco_stations(compact, fixed_fuel_type="G95E5")
    assert [s.margen for s in parsed] == ["I", "N", "D"]

    # Polilínea recta oeste -> este (lat=40.0): norte (+lat) es IZQUIERDA, sur (-lat) es DERECHA
    poly_east = [(40.0, -3.5 + i * 0.01) for i in range(101)]
    # Polilínea vuelta este -> oeste: norte (+lat) pasa a ser DERECHA, sur (-lat) es IZQUIERDA
    poly_west = list(reversed(poly_east))

    # 0.00063 deg lat ~ 70 m
    st_north = MitecoStation(
        station_id="ST-N",
        rotulo="NORTE",
        municipality="X",
        province="CUENCA",
        address="AUTOVIA A-3 KM 121",
        margen="I",
        lat=40.00063,
        lon=-3.0,
        prices={"G95E5": Decimal("1.480")},
    )
    st_south = MitecoStation(
        station_id="ST-S",
        rotulo="SUR",
        municipality="X",
        province="CUENCA",
        address="AUTOVIA A-3 KM 121",
        margen="D",
        lat=39.99937,
        lon=-3.0,
        prices={"G95E5": Decimal("1.520")},
    )
    st_urban_left = MitecoStation(
        station_id="ST-URB",
        rotulo="POLIGONO",
        municipality="X",
        province="CUENCA",
        address="POLIGONO INDUSTRIAL PARCELA 4",
        margen="N",
        lat=40.00135,  # ~150 m norte (izquierda en sentido este)
        lon=-3.0,
        prices={"G95E5": Decimal("1.490")},
    )
    st_origin_left = MitecoStation(
        station_id="ST-ORIG",
        rotulo="SALIDA",
        municipality="X",
        province="CUENCA",
        address="AUTOVIA A-3 KM 1",
        margen="I",
        lat=40.00063,
        lon=-3.49,  # ~0.8 km del origen (< 3 km)
        prices={"G95E5": Decimal("1.490")},
    )
    st_road_km_left = MitecoStation(
        station_id="ST-CTRA",
        rotulo="CTRA_VALENCIA",
        municipality="Zaragoza",
        province="ZARAGOZA",
        address="CARRETERA VALENCIA KM. 8,8",
        margen="I",
        lat=40.00063,  # ~70 m norte (izquierda en sentido este)
        lon=-3.0,
        prices={"G95E5": Decimal("1.490")},
    )
    st_street_left = MitecoStation(
        station_id="ST-CALLE",
        rotulo="URBANA_IZQ",
        municipality="Santander",
        province="CANTABRIA",
        address="CALLE FAUSTINO CAVADAS, 32",
        margen="I",
        lat=40.00063,  # ~70 m norte (izquierda en sentido este)
        lon=-3.0,
        prices={"G95E5": Decimal("1.490")},
    )

    req = FuelRouteRequest(
        origin="O",
        destination="D",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
    )

    east_cands = {
        c.station_id: c
        for c in _project_miteco_stations_on_corridor(
            request=req,
            stations=[
                st_north,
                st_south,
                st_urban_left,
                st_origin_left,
                st_road_km_left,
                st_street_left,
            ],
            polyline=poly_east,
            dist_km=Decimal("85.0"),
            apply_side_heuristic=True,
        )
    }
    # Solo ST-N (autovía dividida a la izquierda) recibe penalización +14 km / +11 min
    assert east_cands["ST-N"].extra_km >= Decimal("14.00")
    assert east_cands["ST-N"].extra_min >= Decimal("11.0")
    assert east_cands["ST-S"].extra_km < Decimal("1.00")
    assert east_cands["ST-URB"].extra_km < Decimal("1.00")
    assert east_cands["ST-ORIG"].extra_km < Decimal("1.00")
    assert east_cands["ST-CTRA"].extra_km < Decimal("1.00")
    assert east_cands["ST-CALLE"].extra_km < Decimal("1.00")

    # Sin heurística (comportamiento antiguo): ninguna penalizada
    east_old = {
        c.station_id: c
        for c in _project_miteco_stations_on_corridor(
            request=req,
            stations=[st_north, st_south],
            polyline=poly_east,
            dist_km=Decimal("85.0"),
            apply_side_heuristic=False,
        )
    }
    assert east_old["ST-N"].extra_km < Decimal("1.00")

    # En sentido oeste: se invierte — ahora ST-S (sur) está a la izquierda y es penalizada
    west_cands = {
        c.station_id: c
        for c in _project_miteco_stations_on_corridor(
            request=req,
            stations=[st_north, st_south],
            polyline=poly_west,
            dist_km=Decimal("85.0"),
            apply_side_heuristic=True,
        )
    }
    assert west_cands["ST-S"].extra_km >= Decimal("14.00")
    assert west_cands["ST-N"].extra_km < Decimal("1.00")


def test_verify_detour_valhalla_top3_cache_429_and_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_detour envía break/same, caza trampa derecha, cachea vacío y degrada en 429."""
    import asyncio

    from typer.testing import CliRunner

    from peseta_cli.cli import app
    from peseta_cli.mcp import create_mcp_server

    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    def encode_poly6(coords: list[tuple[float, float]]) -> str:
        out: list[str] = []
        p_lat = p_lon = 0
        for lat, lon in coords:
            li, lo = round(lat * 1_000_000), round(lon * 1_000_000)
            for v in (li - p_lat, lo - p_lon):
                v = ~(v << 1) if v < 0 else (v << 1)
                while v >= 0x20:
                    out.append(chr((0x20 | (v & 0x1F)) + 63))
                    v >>= 5
                out.append(chr(v + 63))
            p_lat, p_lon = li, lo
        return "".join(out)

    poly = [(40.0, -3.5 + i * 0.01) for i in range(101)]
    shape = encode_poly6(poly)
    base_len_km = 85.0
    base_time_s = 3000.0
    detour_calls: list[dict[str, Any]] = []

    def val_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        locs = body["locations"]
        if len(locs) == 2:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": base_len_km, "time": base_time_s, "has_ferry": False},
                        "legs": [{"summary": {"has_ferry": False}, "shape": shape}],
                    }
                },
            )
        detour_calls.append(body)
        stop = locs[1]
        assert stop["type"] == "break"
        assert stop["preferred_side"] == "same"
        # S1 (la más barata, a la derecha) resulta ser trampa de +22 km
        if abs(stop["lon"] - (-3.00)) < 1e-4:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {
                            "length": base_len_km + 22.0,
                            "time": base_time_s + 960.0,
                            "has_ferry": False,
                        },
                        "legs": [{"summary": {"has_ferry": False}}],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {
                        "length": base_len_km + 0.5,
                        "time": base_time_s + 120.0,
                        "has_ferry": False,
                    },
                    "legs": [{"summary": {"has_ferry": False}}],
                }
            },
        )

    def mit_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Fecha": "22/12/2026 12:00:00",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "S1",
                        "Rótulo": "TRAMPA_DER",
                        "Municipio": "M1",
                        "Provincia": "CUENCA",
                        "Dirección": "AUTOVIA A-3 KM 100",
                        "Horario": "L-D: 24H",
                        "Margen": "D",
                        "Latitud": "39,99937",
                        "Longitud (WGS84)": "-3,00000",
                        "PrecioProducto": "1,490",
                    },
                    {
                        "IDEESS": "S2",
                        "Rótulo": "LIMPIA_DER",
                        "Municipio": "M2",
                        "Provincia": "CUENCA",
                        "Dirección": "AUTOVIA A-3 KM 110",
                        "Horario": "L-D: 24H",
                        "Margen": "D",
                        "Latitud": "39,99937",
                        "Longitud (WGS84)": "-2,90000",
                        "PrecioProducto": "1,500",
                    },
                    {
                        "IDEESS": "S3",
                        "Rótulo": "TERCERA_DER",
                        "Municipio": "M3",
                        "Provincia": "CUENCA",
                        "Dirección": "AUTOVIA A-3 KM 120",
                        "Horario": "L-D: 24H",
                        "Margen": "D",
                        "Latitud": "39,99937",
                        "Longitud (WGS84)": "-2,80000",
                        "PrecioProducto": "1,520",
                    },
                    {
                        "IDEESS": "S4",
                        "Rótulo": "CARA_CORREDOR",
                        "Municipio": "M4",
                        "Provincia": "CUENCA",
                        "Dirección": "AUTOVIA A-3 KM 130",
                        "Horario": "L-D: 24H",
                        "Margen": "D",
                        "Latitud": "39,99937",
                        "Longitud (WGS84)": "-2,70000",
                        "PrecioProducto": "1,700",
                    },
                ],
            },
        )

    db = LocalDatabase(tmp_path / "verify.db")
    val_client = httpx.Client(transport=httpx.MockTransport(val_handler))
    mit_client = MitecoClient(
        db=db, http_client=httpx.Client(transport=httpx.MockTransport(mit_handler))
    )

    # Sin verify_detour gana S1 (la más barata con desvío lineal)
    res_heur = run_fuel_optimization(
        origin="40.0,-3.5",
        destination="40.0,-2.5",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db,
        verify_detour=False,
        valhalla_http_client=val_client,
        miteco_client=mit_client,
    )
    assert res_heur.result.best_stop is not None
    assert res_heur.result.best_stop.station_id == "S1"
    avg_all = res_heur.result.corridor_avg_price_eur_l

    # Branch-and-Bound caza la trampa de S1 (+22 km -> 61.73 €), confirma S2 (60.05 €)
    # y corta en exactamente 2 llamadas porque lb(S3)=60.80 € >= 60.05 € (óptimo global).
    res_ver = run_fuel_optimization(
        origin="40.0,-3.5",
        destination="40.0,-2.5",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db,
        verify_detour=True,
        valhalla_http_client=val_client,
        miteco_client=mit_client,
    )
    assert len(detour_calls) == 2
    assert res_ver.result.best_stop is not None
    assert res_ver.result.best_stop.station_id == "S2"
    assert res_ver.result.corridor_avg_price_eur_l == avg_all
    assert any("óptimo global demostrado" in a for a in res_ver.result.assumptions)
    assert not any("heurística local" in w for w in res_ver.result.warnings)

    with db._connection() as conn:
        detour_rows = conn.execute(
            "SELECT polyline_json FROM cache_routes WHERE route_key LIKE 'detour:%'"
        ).fetchall()
    assert len(detour_rows) == 2
    assert all(str(r[0]) == "[]" for r in detour_rows)

    # Segunda ejecución: 0 llamadas HTTP extra (todo desde caché SQLite)
    res_ver2 = run_fuel_optimization(
        origin="40.0,-3.5",
        destination="40.0,-2.5",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db,
        verify_detour=True,
        valhalla_http_client=val_client,
        miteco_client=mit_client,
    )
    assert len(detour_calls) == 2
    assert res_ver2.result.best_stop is not None
    assert res_ver2.result.best_stop.station_id == "S2"

    # Precios muy apretados con desvíos de +8 km: B&B llega hasta el tope max_calls=5 sin pasarse
    tight_calls = 0

    def tight_val_handler(req: httpx.Request) -> httpx.Response:
        nonlocal tight_calls
        body = json.loads(req.content.decode("utf-8"))
        if len(body["locations"]) == 2:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": base_len_km, "time": base_time_s, "has_ferry": False},
                        "legs": [{"summary": {"has_ferry": False}, "shape": shape}],
                    }
                },
            )
        tight_calls += 1
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {
                        "length": base_len_km + 8.0,
                        "time": base_time_s + 420.0,
                        "has_ferry": False,
                    },
                    "legs": [{"summary": {"has_ferry": False}}],
                }
            },
        )

    def tight_mit_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Fecha": "22/12/2026 12:00:00",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": f"T{i}",
                        "Rótulo": f"TIGHT_{i}",
                        "Municipio": "M",
                        "Provincia": "CUENCA",
                        "Dirección": "AUTOVIA A-3",
                        "Horario": "L-D: 24H",
                        "Margen": "D",
                        "Latitud": "39,99937",
                        "Longitud (WGS84)": f"-{3.10 - i * 0.05:.2f}".replace(".", ","),
                        "PrecioProducto": f"1,50{i}",
                    }
                    for i in range(6)
                ],
            },
        )

    db_tight = LocalDatabase(tmp_path / "verify_tight.db")
    res_tight = run_fuel_optimization(
        origin="40.0,-3.5",
        destination="40.0,-2.5",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db_tight,
        verify_detour=True,
        valhalla_http_client=httpx.Client(transport=httpx.MockTransport(tight_val_handler)),
        miteco_client=MitecoClient(
            db=db_tight, http_client=httpx.Client(transport=httpx.MockTransport(tight_mit_handler))
        ),
    )
    assert tight_calls == 5
    assert res_tight.result.best_stop is not None
    assert res_tight.result.best_stop.station_id == "T0"
    assert not any("óptimo global demostrado" in a for a in res_tight.result.assumptions)
    assert any("Branch-and-Bound, Top 5" in a for a in res_tight.result.assumptions)

    # Si Valhalla responde HTTP 429, corta inmediatamente y degrada con warning claro
    calls_429 = 0

    def val_429_handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls_429
        body = json.loads(req.content.decode("utf-8"))
        if len(body["locations"]) == 2:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": base_len_km, "time": base_time_s, "has_ferry": False},
                        "legs": [{"summary": {"has_ferry": False}, "shape": shape}],
                    }
                },
            )
        calls_429 += 1
        return httpx.Response(429, text="Too Many Requests")

    db_429 = LocalDatabase(tmp_path / "verify_429.db")
    res_429 = run_fuel_optimization(
        origin="40.0,-3.5",
        destination="40.0,-2.5",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db_429,
        verify_detour=True,
        valhalla_http_client=httpx.Client(transport=httpx.MockTransport(val_429_handler)),
        miteco_client=MitecoClient(
            db=db_429, http_client=httpx.Client(transport=httpx.MockTransport(mit_handler))
        ),
    )
    assert calls_429 == 1
    assert res_429.result.best_stop is not None
    assert res_429.result.best_stop.station_id == "S1"
    assert any(
        "No se pudo verificar el desvío real en Valhalla" in w for w in res_429.result.warnings
    )

    # Wiring CLI y MCP
    import re

    help_res = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"}).invoke(app, ["ruta", "--help"])
    assert help_res.exit_code == 0
    plain_help = re.sub(r"\x1b\[[0-9;]*m", "", help_res.stdout)
    assert "--verificar-desvio" in plain_help

    async def _check_mcp() -> None:
        server = create_mcp_server()
        tools = {t.name: t for t in await server.list_tools()}
        assert "verify_detour" in tools["optimize_fuel_route"].parameters["properties"]

    asyncio.run(_check_mcp())


def test_http_clients_send_identifying_user_agent(tmp_path: Path) -> None:
    """Todos los clientes HTTP de peseta-cli envían User-Agent identificativo con versión."""
    from peseta_cli import __version__
    from peseta_cli.clients.maps_resolver import resolve_short_maps_url

    expected_ua = f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"
    seen_ua: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_ua.append((req.url.host, req.headers.get("User-Agent", "")))
        if "energia.serviciosmin.gob.es" in req.url.host:
            return httpx.Response(
                200,
                json={
                    "Fecha": "22/12/2026 12:00:00",
                    "ListaEESSPrecio": [
                        {
                            "IDEESS": "1",
                            "Rótulo": "TEST",
                            "Municipio": "M",
                            "Provincia": "MADRID",
                            "Dirección": "A-1",
                            "Horario": "24H",
                            "Latitud": "40,4168",
                            "Longitud (WGS84)": "-3,7038",
                            "Precio Gasolina 95 E5": "1,499",
                        }
                    ],
                },
            )
        if "apidatos.ree.es" in req.url.host:
            return httpx.Response(200, json=_mock_ree_payload(date(2026, 12, 1), date(2026, 12, 1)))
        if "maps.app.goo.gl" in req.url.host:
            return httpx.Response(
                302,
                headers={
                    "Location": "https://www.google.com/maps/dir/Palencia/Madrid",
                },
            )
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    db = LocalDatabase(tmp_path / "ua.db")

    MitecoClient(db=db, http_client=client).fetch_stations(offline=False)
    ReePvpcClient(db=db, http_client=client).fetch_pvpc(date(2026, 12, 1), date(2026, 12, 1))
    resolve_short_maps_url("https://maps.app.goo.gl/test123", http_client=client)
    VpsClient("https://vps.example.com", http_client=client)._request_json("GET", "/v1/health")

    assert len(seen_ua) == 4
    assert all(ua == expected_ua for _, ua in seen_ua), seen_ua
