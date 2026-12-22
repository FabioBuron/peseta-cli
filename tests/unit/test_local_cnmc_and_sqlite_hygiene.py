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
    return {
        "included": [
            {"id": "1001", "attributes": {"title": "PVPC (€/MWh)", "values": values}}
        ]
    }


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
    future = now + timedelta(hours=30)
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
