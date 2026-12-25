"""Tests unitarios de rutas rápidas (MITECO provincial + caché) y Perfil unificado."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from textual.widgets import Button, Input, Select, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.miteco import (
    SPAIN_PROVINCE_BBOXES,
    MitecoClient,
    provinces_for_polyline,
)
from peseta_cli.mcp import create_mcp_server
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui.app import PesetaApp
from peseta_core.fuel import GeoPoint
from peseta_core.profile import ProfileSnapshot

pytestmark = pytest.mark.unit


def test_provinces_for_polyline_and_barcelona_bbox_sanitized() -> None:
    """Detecta provincias del corredor Palencia->Madrid y descarta el (0,0) corrupto de BCN."""
    poly = [(42.0096, -4.5288), (41.6523, -4.7245), (40.9429, -4.1088), (40.4168, -3.7038)]
    provs = provinces_for_polyline(poly)
    assert {"34", "47", "40", "28"}.issubset(provs)
    assert "08" not in provs
    assert SPAIN_PROVINCE_BBOXES["08"][0] > 41.0
    assert SPAIN_PROVINCE_BBOXES["08"][2] > 1.0
    assert "08" not in provinces_for_polyline([(0.0, 0.0)])


def test_miteco_corridor_fetch_caches_and_falls_back_cleanly(tmp_path: Path) -> None:
    """Descarga FiltroProvinciaProducto, parsea PrecioProducto, cachea y hace fallback."""
    db = LocalDatabase(tmp_path / "miteco_prov.db")
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        calls.append(url)
        if "FiltroProvinciaProducto/34/1" in url:
            return httpx.Response(
                200,
                json={
                    "Fecha": "22/12/2026 12:00:00",
                    "ListaEESSPrecio": [
                        {
                            "IDEESS": "6359",
                            "Rótulo": "REPSOL",
                            "Municipio": "Palencia",
                            "Provincia": "PALENCIA",
                            "Dirección": "AVDA 1",
                            "Horario": "L-D: 24H",
                            "Latitud": "42,0096",
                            "Longitud (WGS84)": "-4,5288",
                            "PrecioProducto": "1,489",
                        }
                    ],
                },
            )
        return httpx.Response(503, text="down")

    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    client = MitecoClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    res1 = client.fetch_stations_for_corridor([(42.50, -4.50)], "G95E5", now_utc=now)
    assert res1.source == "miteco_provincial"
    assert len(res1.stations) == 1
    assert res1.stations[0].prices["G95E5"] == Decimal("1.489")

    # Segunda llamada dentro de TTL -> caché SQLite provincial sin hits HTTP
    prev_calls = len(calls)
    res2 = client.fetch_stations_for_corridor([(42.50, -4.50)], "G95E5", now_utc=now)
    assert res2.source == "sqlite_cache:miteco_provincial"
    assert len(calls) == prev_calls

    # Si falla endpoint provincial, cae limpiamente al feed completo
    def fallback_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "FiltroProvinciaProducto" in url:
            return httpx.Response(503, text="down")
        return httpx.Response(
            200,
            json={
                "Fecha": "22/12/2026 12:00:00",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "9999",
                        "Rótulo": "FALLBACK",
                        "Municipio": "Madrid",
                        "Provincia": "MADRID",
                        "Dirección": "C/ TEST",
                        "Horario": "L-D: 24H",
                        "Latitud": "40,4168",
                        "Longitud (WGS84)": "-3,7038",
                        "Precio Gasolina 95 E5": "1,499",
                    }
                ],
            },
        )

    fb_client = MitecoClient(
        db=LocalDatabase(tmp_path / "miteco_fb.db"),
        http_client=httpx.Client(transport=httpx.MockTransport(fallback_handler)),
    )
    res_fb = fb_client.fetch_stations_for_corridor([(40.4168, -3.7038)], "G95E5", now_utc=now)
    assert res_fb.source == "miteco_direct"
    assert res_fb.stations[0].station_id == "9999"


def test_sqlite_v4_to_v5_migration_caches_and_policy(tmp_path: Path) -> None:
    """Migra v4 -> v5 añadiendo mcp_profile_policy, cache_geocode y cache_routes."""
    db_file = tmp_path / "legacy_v4.db"
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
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
                updated_at TEXT NOT NULL
            );
            PRAGMA user_version = 4;
            """
        )

    db = LocalDatabase(db_file)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert {"cache_geocode", "cache_routes"}.issubset(db.list_tables())

    # Cambiar solo política MCP no marca preferencias como persistidas
    snap_pol = db.set_mcp_profile_policy("always")
    assert snap_pol.mcp_profile_policy == "always"
    assert snap_pol.persisted is False

    # Geocodificación y ruta cacheadas
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    pt = GeoPoint(lat=42.0096, lon=-4.5288, label="Palencia")
    db.save_geocode_cache("Palencia", pt, fetched_at=now)
    assert db.get_cached_geocode("  palencia ", now_utc=now) == pt

    poly = [(42.0096, -4.5288), (40.4168, -3.7038)]
    db.save_route_cache("k1", Decimal("259.26"), Decimal("177.8"), poly, fetched_at=now)
    cached_route = db.get_cached_route("k1", now_utc=now)
    assert cached_route == (Decimal("259.26"), Decimal("177.8"), poly)


def test_mcp_profile_confirmation_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flujo MCP: get -> save -> ask en luz/gas/ruta -> new -> use_saved -> always -> reset."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_profile.db"))

    async def _exercise() -> None:
        server = create_mcp_server()
        assert len(await server.list_tools()) == 19

        # Sin perfil guardado: get devuelve fábrica
        g0 = json.loads((await server.call_tool("get_user_profile", {})).content[0].text)  # type: ignore[union-attr]
        assert g0["data"]["persisted"] is False
        assert g0["data"]["mcp_profile_policy"] == "ask"

        # Guardar perfil parcial con política ask
        saved = json.loads(
            (
                await server.call_tool(
                    "save_user_profile",
                    {
                        "territorio": "canarias",
                        "carburante": "GOA+",
                        "litros_repostaje": 52.0,
                        "consumo_l_100km": 5.4,
                        "potencia_p1_kw": 3.45,
                        "potencia_p2_kw": 3.45,
                    },
                )
            )
            .content[0]
            .text  # type: ignore[union-attr]
        )
        assert saved["data"]["persisted"] is True
        assert saved["data"]["mcp_profile_policy"] == "ask"

        # Luz, gas y ruta piden confirmación cuando policy == ask
        for tool_name, args in (
            (
                "simulate_electricity_20td",
                {"kwh_p1": 85.0, "kwh_p2": 95.0, "kwh_p3": 140.0, "offline": True},
            ),
            ("simulate_gas_tur", {"kwh": 450.0, "days": 60, "offline": True}),
            (
                "optimize_fuel_route",
                {"origin": "Palencia", "destination": "Madrid", "offline": True},
            ),
        ):
            prompt = json.loads((await server.call_tool(tool_name, args)).content[0].text)  # type: ignore[union-attr]
            assert prompt["source"] == "profile_confirmation_required"
            assert prompt["data"]["action_required"] == "choose_profile_mode"
            assert {opt["profile_mode"] for opt in prompt["data"]["options"]} == {
                "use_saved",
                "always",
                "new",
            }

        # profile_mode="new" ignora territorio canarias -> PENINSULA_BALEARES
        elec_new = json.loads(
            (
                await server.call_tool(
                    "simulate_electricity_20td",
                    {
                        "kwh_p1": 85.0,
                        "kwh_p2": 95.0,
                        "kwh_p3": 140.0,
                        "offline": True,
                        "profile_mode": "new",
                    },
                )
            )
            .content[0]
            .text  # type: ignore[union-attr]
        )
        assert elec_new["data"]["territory"] == "PENINSULA_BALEARES"

        # profile_mode="use_saved" aplica Canarias pero sigue en política ask
        elec_saved = json.loads(
            (
                await server.call_tool(
                    "simulate_electricity_20td",
                    {
                        "kwh_p1": 85.0,
                        "kwh_p2": 95.0,
                        "kwh_p3": 140.0,
                        "offline": True,
                        "profile_mode": "use_saved",
                    },
                )
            )
            .content[0]
            .text  # type: ignore[union-attr]
        )
        assert elec_saved["data"]["territory"] == "CANARIAS"

        # profile_mode="always" persiste política y ya no vuelve a preguntar
        gas_always = json.loads(
            (
                await server.call_tool(
                    "simulate_gas_tur",
                    {"kwh": 450.0, "days": 60, "offline": True, "profile_mode": "always"},
                )
            )
            .content[0]
            .text  # type: ignore[union-attr]
        )
        assert gas_always["data"]["territory"] == "CANARIAS"

        elec_auto = json.loads(
            (
                await server.call_tool(
                    "simulate_electricity_20td",
                    {"kwh_p1": 85.0, "kwh_p2": 95.0, "kwh_p3": 140.0, "offline": True},
                )
            )
            .content[0]
            .text  # type: ignore[union-attr]
        )
        assert elec_auto["data"]["territory"] == "CANARIAS"

        # Reset restaura fábrica y política ask
        reset = json.loads((await server.call_tool("reset_user_profile", {})).content[0].text)  # type: ignore[union-attr]
        assert reset["data"]["persisted"] is False
        assert reset["data"]["mcp_profile_policy"] == "ask"

    asyncio.run(_exercise())


@pytest.mark.parametrize("term_size", [(100, 30), (120, 36)])
def test_tui_profile_tab_save_reset_and_cli_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    term_size: tuple[int, int],
) -> None:
    """Pestaña Perfil (6) permite escribir dígitos, guardar y restablecer en 100x30 y 120x36."""
    db_path = tmp_path / f"tui_prof_{term_size[0]}.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    async def _exercise() -> None:
        tui = PesetaApp(initial_tab="tab-profile")
        async with tui.run_test(size=term_size) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-profile"
            assert "Perfil de preferencias local" in tui.sub_title

            p1 = tui.query_one("#profile-p1", Input)
            p1.focus()
            p1.value = ""
            await pilot.press("3", ".", "4", "5")
            await pilot.pause()
            # Escribir dígitos 3/4/5 no cambia de pestaña
            assert tabs.active == "tab-profile"
            assert p1.value == "3.45"

            tui.query_one("#profile-territorio", Select).value = "canarias"
            tui.query_one("#profile-mcp-policy", Select).value = "always"
            tui.query_one("#profile-ev-bateria", Input).value = "60"
            tui.query_one("#profile-ev-consumo", Input).value = "17.2"
            tui.query_one("#profile-ev-dc", Input).value = "150"
            tui.query_one("#profile-ev-margen", Input).value = "20"
            await pilot.pause()
            await pilot.click("#btn-profile-save")
            await pilot.pause()

            fb = str(tui.query_one("#profile-feedback", Static).render())
            assert "Perfil guardado" in fb
            assert db_path.is_file()
            snap = LocalDatabase(db_path).get_user_profile()
            assert snap.profile.potencia_p1_kw == Decimal("3.45")
            assert snap.profile.territorio == "canarias"
            assert snap.profile.bateria_kwh == Decimal("60")
            assert snap.profile.consumo_ev_kwh_100km == Decimal("17.2")
            assert snap.profile.potencia_max_dc_kw == Decimal("150")
            assert snap.profile.margen_llegada_pct == 20
            assert snap.mcp_profile_policy == "always"

            tui.query_one("#btn-profile-reset", Button).scroll_visible()
            await pilot.click("#btn-profile-reset")
            await pilot.pause()
            snap_after = LocalDatabase(db_path).get_user_profile()
            assert snap_after.persisted is False
            assert snap_after.profile.bateria_kwh is None
            assert snap_after.profile.margen_llegada_pct == 15
            assert snap_after.mcp_profile_policy == "ask"

    asyncio.run(_exercise())

    # CLI --politica-mcp y guards --tui / --json --tui
    runner = CliRunner()
    res_cfg = runner.invoke(app, ["perfil", "configurar", "--politica-mcp", "always", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    snap_cli = ProfileSnapshot.model_validate_json(res_cfg.stdout)
    assert snap_cli.mcp_profile_policy == "always"

    res_show = runner.invoke(app, ["perfil", "mostrar"])
    assert res_show.exit_code == 0
    assert "mcp_profile_policy" in res_show.stdout

    monkeypatch.setattr("peseta_cli.cli._stdin_is_tty", lambda: False)
    for args in (["perfil", "--tui"], ["perfil", "mostrar", "--tui"]):
        r_nontty = runner.invoke(app, args)
        assert r_nontty.exit_code == 2
        r_conf = runner.invoke(app, [*args, "--json"])
        assert r_conf.exit_code == 2
        assert json.loads(r_conf.stderr)["error"]["code"] == "CONFLICTING_OPTIONS"
