"""Suite integral de protocolo MCP, presupuesto de tokens, elicitación y accesibilidad."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner

from peseta_cli import __version__
from peseta_cli.cli import app
from peseta_cli.mcp.guidance import GuidancePayload
from peseta_cli.mcp.normalize import (
    McpInputValidationError,
    normalize_brand_discounts,
    normalize_brands,
    normalize_decimal,
    normalize_fuel_type,
    normalize_percent_level,
    normalize_profile_mode,
    normalize_streaming,
    route_embedded_maps_url,
)
from peseta_cli.mcp.server import (
    analyze_electricity_csv,
    analyze_mortgage_bonuses,
    audit_insurance_policies,
    compare_insurance_renewals,
    compare_mortgage_switch,
    create_mcp_server,
    find_nearby_fuel,
    generate_cancellation_letter,
    optimize_ev_route,
    optimize_fuel_route,
    optimize_telco_bundle,
    save_user_profile,
    simulate_electricity_20td,
    simulate_gas_tur,
    simulate_mortgage_prepayment,
)
from peseta_cli.tui import PesetaApp
from peseta_core.fuel import FuelError, FuelRouteOptimizationResult, GeoPoint
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_EXPECTED_PROMPTS = frozenset(
    {
        "planificar_ruta",
        "optimizar_luz",
        "optimizar_telco",
        "revisar_hipoteca",
        "auditoria_hogar",
    }
)
_NET_RO_TOOLS = frozenset(
    {
        "simulate_electricity_20td",
        "analyze_electricity_csv",
        "simulate_gas_tur",
        "optimize_fuel_route",
        "find_nearby_fuel",
        "optimize_ev_route",
        "optimize_telco_bundle",
        "compare_mortgage_switch",
    }
)
_LOCAL_RO_TOOLS = frozenset(
    {
        "get_user_profile",
        "analyze_mortgage_bonuses",
        "simulate_mortgage_prepayment",
        "audit_insurance_policies",
        "compare_insurance_renewals",
        "generate_cancellation_letter",
        "generate_executive_report",
    }
)


def _clean_env(tmp_home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_home),
        "XDG_DATA_HOME": str(tmp_home / ".local" / "share"),
        "XDG_CACHE_HOME": str(tmp_home / ".cache"),
        "XDG_CONFIG_HOME": str(tmp_home / ".config"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUTF8": "1",
    }
    env.update(extra)
    return env


def test_mcp_protocol_instructions_annotations_budget_and_prompts() -> None:
    """Verifica instructions, 17 ToolAnnotations, techo de tokens tools/list y 5 prompts."""

    async def _check() -> None:
        server = create_mcp_server()
        assert server.version == __version__
        assert server.instructions
        assert len(server.instructions) <= 1000  # <= 250 tokens aprox.
        assert "maps.app.goo.gl" in server.instructions
        assert "needs_input" in server.instructions
        assert "CUPS" in server.instructions
        assert_no_pii(server.instructions, context="mcp instructions")

        tools = await server.list_tools()
        assert len(tools) == 17
        raw_tools: list[dict[str, Any]] = []
        by_name: dict[str, dict[str, Any]] = {}
        for tool in tools:
            wire = tool.to_mcp_tool().model_dump(by_alias=True, exclude_none=True)
            raw_tools.append(wire)
            by_name[tool.name] = wire
            assert "outputSchema" not in wire
            assert "title" not in wire
            assert "annotations" in wire

        tools_bytes = len(
            json.dumps(
                {"tools": raw_tools},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        assert tools_bytes <= 17_500, f"tools/list superó techo de regresión: {tools_bytes} B"

        for name in _NET_RO_TOOLS:
            ann = by_name[name]["annotations"]
            assert ann["readOnlyHint"] is True
            assert ann["destructiveHint"] is False
            assert ann["idempotentHint"] is True
            assert ann["openWorldHint"] is True

        for name in _LOCAL_RO_TOOLS:
            ann = by_name[name]["annotations"]
            assert ann["readOnlyHint"] is True
            assert ann["destructiveHint"] is False
            assert ann["idempotentHint"] is True
            assert ann["openWorldHint"] is False

        save_ann = by_name["save_user_profile"]["annotations"]
        assert save_ann["readOnlyHint"] is False
        assert save_ann["destructiveHint"] is False
        assert save_ann["openWorldHint"] is False

        reset_ann = by_name["reset_user_profile"]["annotations"]
        assert reset_ann["readOnlyHint"] is False
        assert reset_ann["destructiveHint"] is True
        assert reset_ann["openWorldHint"] is False

        prompts = await server.list_prompts()
        assert {p.name for p in prompts} == _EXPECTED_PROMPTS
        for p_name in _EXPECTED_PROMPTS:
            rendered = await server.render_prompt(p_name, {})
            text = str(rendered)
            assert text
            assert_no_pii(text, context=f"mcp prompt:{p_name}")

    asyncio.run(_check())


def test_mcp_compact_vs_full_and_describe_compact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirma recorte real compact vs full, agent_summary y describe --json --compact."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "compact.db"))

    async def _check() -> None:
        server = create_mcp_server()
        for tool_name in (
            "optimize_fuel_route",
            "optimize_telco_bundle",
            "simulate_electricity_20td",
            "find_nearby_fuel",
            "audit_insurance_policies",
            "generate_executive_report",
        ):
            r_compact = await server.call_tool(tool_name, {"demo": True, "detail_level": "compact"})
            r_full = await server.call_tool(tool_name, {"demo": True, "detail_level": "full"})
            assert not r_compact.is_error and not r_full.is_error
            assert r_compact.structured_content is None
            t_compact = r_compact.content[0].text  # type: ignore[union-attr]
            t_full = r_full.content[0].text  # type: ignore[union-attr]
            assert_no_pii(t_compact, context=f"compact:{tool_name}")
            assert_no_pii(t_full, context=f"full:{tool_name}")
            env_c = json.loads(t_compact)
            env_f = json.loads(t_full)
            assert env_c["detail_level"] == "compact"
            assert env_f["detail_level"] == "full"
            assert isinstance(env_c["agent_summary"], str) and env_c["agent_summary"]
            assert len(t_compact.encode("utf-8")) <= len(t_full.encode("utf-8"))

        # En telco e informe el recorte debe ser estrictamente menor.
        r_tc = await server.call_tool(
            "optimize_telco_bundle", {"demo": True, "detail_level": "compact"}
        )
        r_tf = await server.call_tool(
            "optimize_telco_bundle", {"demo": True, "detail_level": "full"}
        )
        assert len(r_tc.content[0].text) < len(r_tf.content[0].text)  # type: ignore[union-attr]

        r_rc = await server.call_tool(
            "generate_executive_report", {"demo": True, "detail_level": "compact"}
        )
        r_rf = await server.call_tool(
            "generate_executive_report", {"demo": True, "detail_level": "full"}
        )
        assert len(r_rc.content[0].text) < len(r_rf.content[0].text)  # type: ignore[union-attr]

    asyncio.run(_check())

    runner = CliRunner()
    full_desc = runner.invoke(app, ["describe", "ruta", "--json"])
    comp_desc = runner.invoke(app, ["describe", "ruta", "--json", "--compact"])
    assert full_desc.exit_code == 0 and comp_desc.exit_code == 0
    assert len(comp_desc.stdout) < len(full_desc.stdout) * 0.6
    desc_schema = json.loads(Path("docs/schemas/describe.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=json.loads(comp_desc.stdout), schema=desc_schema)


def test_forgiving_spanish_normalizers_and_structured_errors() -> None:
    """Valida normalización tolerante en español, rutas URL y errores sin traceback Pydantic."""
    assert normalize_fuel_type("gasolina 95") == "G95E5"
    assert normalize_fuel_type("diésel") == "GOA"
    assert normalize_fuel_type("diesel plus") == "GOA_PLUS"
    assert normalize_fuel_type("GLP") == "GLP"
    assert normalize_percent_level("lleno") == 100
    assert normalize_percent_level("3/4") == 75
    assert normalize_percent_level("medio") == 50
    assert normalize_percent_level("80%") == 80
    assert normalize_decimal("4,6", field="p1") == Decimal("4.6")
    assert normalize_decimal("6,8 L/100km", field="consumo") == Decimal("6.8")
    assert normalize_brands("Cepsa, Plenoil") == ["moeve", "plenergy"]
    assert normalize_brand_discounts("cepsa:0,10") == ["moeve:0.10"]
    assert normalize_brand_discounts("cepsa:0,10,repsol:0,05") == ["moeve:0.10", "repsol:0.05"]
    assert normalize_streaming("movistar+, Disney+") == ["movistar_plus", "disney"]
    assert normalize_profile_mode("ignore_saved") == "new"

    o, d, u = route_embedded_maps_url("https://www.google.com/maps/dir/Madrid/Valencia", None, None)
    assert o is None and d is None
    assert u == "https://www.google.com/maps/dir/Madrid/Valencia"

    with pytest.raises(McpInputValidationError) as exc_info:
        normalize_fuel_type("queroseno")
    assert exc_info.value.allowed_values is not None
    assert "G95E5" in exc_info.value.allowed_values

    # En MCP wire, una entrada inválida devuelve status="error" e isError=True sin traceback.
    async def _check_wire() -> None:
        server = create_mcp_server()
        bad_fuel = await server.call_tool(
            "optimize_fuel_route", {"demo": True, "fuel_type": "queroseno"}
        )
        assert bad_fuel.is_error is True
        payload = json.loads(bad_fuel.content[0].text)  # type: ignore[union-attr]
        assert payload["status"] == "error"
        assert "G95E5" in payload["error"]["allowed_values"]

        ssrf = await server.call_tool(
            "optimize_fuel_route",
            {"origin": "https://evil.example/maps/dir/Madrid/Valencia"},
        )
        assert ssrf.is_error is True
        ssrf_payload = json.loads(ssrf.content[0].text)  # type: ignore[union-attr]
        assert ssrf_payload["status"] == "error"
        assert ssrf_payload["error"]["code"] == "INVALID_MAPS_URL"

    asyncio.run(_check_wire())


def test_guided_elicitation_and_non_looping_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre todos los flujos needs_input, needs_confirmation sin bucle y degradado/error."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "guidance.db"))

    # 1. Ruta con URL sintética + depósito/consumo sin carburante/nivel.
    r_partial = optimize_fuel_route(
        maps_url="https://www.google.com/maps/dir/Calle+Falsa+12,+Palencia/Malaga?avoid=tolls",
        tank_capacity_l=40,
        consumption_l_per_100km="7,0",
    )
    assert r_partial["status"] == "needs_input"
    g_partial = GuidancePayload.model_validate(r_partial["data"])
    assert g_partial.already_known["origin"] == "Origen (Maps)"
    assert g_partial.already_known["avoid_tolls"] is True
    assert g_partial.already_known["tank_capacity_l"] == 40.0
    assert {m.field for m in g_partial.missing_fields} == {"fuel_type", "initial_fuel_pct"}
    assert "Calle Falsa" not in json.dumps(r_partial)
    assert_no_pii(json.dumps(r_partial), context="guidance partial route")

    # 2. Ruta móvil sin origen.
    r_mobile = optimize_fuel_route(maps_url="https://www.google.com/maps/dir//Aranda+de+Duero")
    assert r_mobile["status"] == "needs_input"
    g_mobile = GuidancePayload.model_validate(r_mobile["data"])
    assert [m.field for m in g_mobile.missing_fields] == ["origin"]
    assert "sin calle" in g_mobile.questions_for_user[0].lower()

    # 3. Luz, CSV, Gas, EV y Telco sin datos suficientes.
    r_elec = simulate_electricity_20td()
    assert r_elec["status"] == "needs_input"
    assert "CUPS" in r_elec["data"]["never_ask_for"]
    r_csv = analyze_electricity_csv()
    assert r_csv["status"] == "needs_input"
    assert "CUPS" in r_csv["data"]["never_ask_for"]
    r_gas = simulate_gas_tur()
    assert r_gas["status"] == "needs_input"
    assert "CUPS" in r_gas["data"]["never_ask_for"]
    r_ev = optimize_ev_route(origin="Madrid", destination="Valencia")
    assert r_ev["status"] == "needs_input"
    assert r_ev["data"]["missing_fields"][0]["field"] == "bateria_kwh"

    r_telco = optimize_telco_bundle(
        min_fiber_mbps=600,
        mobile_lines="50,25",
        streaming="netflix",
        cancellation_penalty_eur=120,
        remaining_commitment_months=5,
    )
    assert r_telco["status"] == "needs_input"
    g_telco = GuidancePayload.model_validate(r_telco["data"])
    assert g_telco.already_known["cancellation_penalty_eur"] == 120.0
    assert g_telco.already_known["streaming"] == ["netflix"]
    assert [m.field for m in g_telco.missing_fields] == ["current_monthly_eur"]

    # 4. Hipoteca (3 tools) y Seguros (3 tools) incompletos.
    for resp in (
        analyze_mortgage_bonuses(),
        simulate_mortgage_prepayment(),
        compare_mortgage_switch(),
        audit_insurance_policies(),
        compare_insurance_renewals(),
        generate_cancellation_letter(),
    ):
        assert resp["status"] == "needs_input"
        g = GuidancePayload.model_validate(resp["data"])
        assert 1 <= len(g.questions_for_user) <= 3

    # 5. profile_mode="ask": pide confirmación si faltan campos, no pregunta si son explícitos.
    save_user_profile(
        territorio="canarias",
        carburante="diésel",
        consumo_l_100km="5,4",
        litros_repostaje=45,
        potencia_p1_kw="3,45",
        potencia_p2_kw="3,45",
        mcp_profile_policy="ask",
    )
    r_ask = simulate_electricity_20td(kwh_p1=100, kwh_p2=100, kwh_p3=120, offline=True)
    assert r_ask["status"] == "needs_confirmation"
    assert r_ask["data"]["action_required"] == "choose_profile_mode"

    r_no_loop = simulate_electricity_20td(
        kwh_p1=100,
        kwh_p2=100,
        kwh_p3=120,
        power_p1_kw="4,6",
        power_p2_kw="4,6",
        territory="peninsula",
        offline=True,
    )
    assert r_no_loop["status"] in ("ok", "degraded")
    assert r_no_loop["data"]["territory"] == "PENINSULA_BALEARES"

    # 6. MITECO degradado en optimize_fuel_route y error con details.cause en find_nearby_fuel.
    from peseta_cli.services.fuel import FuelOptimizationBundle

    degraded_result = FuelRouteOptimizationResult(
        origin=GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid"),
        destination=GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia"),
        fuel_type="G95E5",
        base_distance_km=Decimal("355.0"),
        base_duration_min=Decimal("212.0"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        estimated_trip_liters=Decimal("23.1"),
        min_stops_estimate=1,
        avoid_tolls=True,
        has_toll=False,
        candidate_count=0,
        source="valhalla_only_degraded",
        degraded_mode=True,
        degraded_reason="MITECO no disponible (HTTP 403) y sin caché local",
        total_trip_fuel_cost_eur=None,
        total_trip_net_cost_eur=None,
        total_estimated_savings_eur=None,
        warnings=["MITECO HTTP 403: ruta calculada sin precios inventados."],
    )
    monkeypatch.setattr(
        "peseta_cli.services.fuel.run_fuel_optimization",
        lambda **_kw: FuelOptimizationBundle(
            scenario_label="test-degraded",
            result=degraded_result,
            all_candidates=[],
            qr_unicode=None,
        ),
    )
    r_deg = optimize_fuel_route(
        origin="Madrid",
        destination="Valencia",
        avoid_tolls=True,
        profile_mode="ignore_saved",
    )
    assert r_deg["status"] == "degraded"
    assert r_deg["degraded_mode"] is True
    assert "HTTP 403" in r_deg["data"]["degraded_reason"]
    assert r_deg["data"]["total_trip_fuel_cost_eur"] is None

    def _raise_miteco(**_kw: Any) -> Any:
        raise FuelError(
            "MITECO no disponible (timeout) y sin caché local.",
            details={"cause": "timeout", "http_status": None, "summary": "timeout"},
        )

    monkeypatch.setattr("peseta_cli.services.fuel.run_nearby_fuel", _raise_miteco)
    r_err = find_nearby_fuel(location="Palencia", profile_mode="ignore_saved")
    assert r_err["status"] == "error"
    assert r_err["error"]["details"]["cause"] == "timeout"


def test_mcp_stdio_chained_session_and_clean_eof(tmp_path: Path) -> None:
    """Ejecuta 13 mensajes JSON-RPC encadenados sobre stdio real con 0 basura en stdout."""
    exe = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "peseta"
    env = _clean_env(tmp_path)
    requests: list[dict[str, Any]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "v061-test", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "prompts/get",
            "params": {"name": "planificar_ruta", "arguments": {"tipo": "ev"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_user_profile", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "save_user_profile",
                "arguments": {"carburante": "gasolina 95", "consumo_l_100km": "6,2"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "simulate_electricity_20td", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "optimize_fuel_route", "arguments": {"demo": True}},
        },
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "simulate_electricity_20td", "arguments": {"demo": True}},
        },
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "optimize_telco_bundle", "arguments": {"demo": True}},
        },
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "analyze_mortgage_bonuses", "arguments": {"demo": True}},
        },
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "generate_executive_report", "arguments": {"demo": True}},
        },
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "reset_user_profile", "arguments": {}},
        },
    ]

    proc = subprocess.Popen(
        [str(exe), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    responses: list[dict[str, Any]] = []
    try:
        for req in requests:
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            if req.get("id") is None:
                continue
            line = proc.stdout.readline()
            assert line, f"EOF inesperado para id={req['id']}"
            assert_no_pii(line, context=f"stdio id={req['id']}")
            responses.append(json.loads(line))
        proc.stdin.close()
        rc = proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert rc == 0
    assert len(responses) == 13
    assert responses[0]["result"]["serverInfo"]["version"] == __version__
    assert len(responses[1]["result"]["tools"]) == 17
    assert len(responses[2]["result"]["prompts"]) == 5
    db_file = tmp_path / ".local" / "share" / "peseta" / "peseta.db"
    assert db_file.exists()
    assert db_file.stat().st_size < 1024 * 1024
    assert_no_pii(db_file.read_bytes().decode("latin-1", errors="ignore"), context="peseta.db")


@pytest.mark.parametrize(
    "args",
    [
        ["luz", "--demo"],
        ["gas", "--demo"],
        ["ruta", "--demo"],
        ["ruta", "cerca", "--demo"],
        ["telco", "--demo"],
        ["seguros", "--demo"],
        ["hipoteca", "bonificaciones", "--demo"],
        ["informe", "--demo"],
        ["perfil", "mostrar"],
    ],
)
def test_cli_no_color_term_dumb_and_80_columns_a11y(tmp_path: Path, args: list[str]) -> None:
    """Garantiza 0 escapes ANSI y 0 truncamientos '…' con NO_COLOR=1, TERM=dumb y --no-color."""
    exe = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "peseta"
    for extra_env, cmd_args in (
        ({"NO_COLOR": "1", "COLUMNS": "80"}, args),
        ({"TERM": "dumb", "COLUMNS": "80"}, args),
        ({"COLUMNS": "80"}, ["--no-color", *args]),
        ({"COLUMNS": "80"}, [*args, "--no-color"]),
    ):
        res = subprocess.run(
            [str(exe), *cmd_args],
            capture_output=True,
            text=True,
            env=_clean_env(tmp_path, **extra_env),
            check=False,
        )
        assert res.returncode == 0, f"{cmd_args} -> {res.stderr}"
        combined = res.stdout + res.stderr
        assert not _ANSI_RE.search(combined), f"ANSI leak en {cmd_args}: {extra_env}"
        assert "…" not in combined, f"Truncamiento '…' en {cmd_args}: {extra_env}"


def test_tui_keyboard_navigation_help_7_tabs_and_focus_multi_size() -> None:
    """Verifica foco inicial, Tab/Shift+Tab, 1..7, ayuda 7 pestañas y tamaños de terminal."""

    async def _check() -> None:
        for size in ((80, 24), (100, 30), (120, 36)):
            app_tui = PesetaApp(demo=True)
            async with app_tui.run_test(size=size) as pilot:
                await pilot.pause()
                assert app_tui.focused is not None
                await pilot.press("tab")
                await pilot.pause()
                await pilot.press("shift+tab")
                await pilot.pause()
                for key in ("1", "2", "3", "4", "5", "6", "7"):
                    await pilot.press(key)
                    await pilot.pause()
                    assert app_tui.focused is not None
                await pilot.press("question_mark")
                await pilot.pause()
                help_body = str(app_tui.screen.query_one("#help-modal-body").render())
                assert "7." in help_body and "Hipoteca" in help_body
                await pilot.press("escape")
                await pilot.pause()

    asyncio.run(_check())


def test_round1_p1_1_street_stripped_before_geocoder_and_httpx_silenced(tmp_path: Path) -> None:
    """P1-1: la calle jamás llega a Photon ni a los logs INFO de httpx/httpcore."""
    import logging

    import httpx

    from peseta_cli.mcp.server import _configure_stderr_logging
    from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.fuel import MapUrlParseError, extract_city_or_postal_from_address

    assert extract_city_or_postal_from_address("Calle Falsa 12, Palencia") == "Palencia"
    assert (
        extract_city_or_postal_from_address("C. Ejemplo 12, 28013 Madrid, España")
        == "28013 Madrid, España"
    )
    assert extract_city_or_postal_from_address("Calle Falsa 12") is None

    _configure_stderr_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    seen_queries: list[str] = []

    def _geo_handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params.get("q", "")
        seen_queries.append(q)
        coords = (-4.53, 42.01) if "Palencia" in q else (-4.42, 36.72)
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "geometry": {"coordinates": list(coords)},
                        "properties": {"name": q},
                    }
                ]
            },
        )

    def _val_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 500.0, "time": 18000.0, "has_toll": False},
                    "legs": [
                        {"shape": "u~{tFh}o_@??", "summary": {"length": 500.0, "time": 18000.0}}
                    ],
                }
            },
        )

    class _EmptyMiteco:
        def fetch_stations_for_corridor(self, *_a: Any, **_kw: Any) -> Any:
            from types import SimpleNamespace

            return SimpleNamespace(
                stations=[],
                warnings=[],
                error_detail=SimpleNamespace(summary="HTTP 503"),
            )

    db = LocalDatabase(tmp_path / "p1_1.db")
    with (
        httpx.Client(transport=httpx.MockTransport(_geo_handler)) as geo_c,
        httpx.Client(transport=httpx.MockTransport(_val_handler)) as val_c,
    ):
        bundle = run_fuel_optimization(
            maps_url="https://www.google.com/maps/dir/Calle+Falsa+12,+Palencia/Malaga?avoid=tolls",
            fuel_type="G95E5",
            tank_capacity_l=Decimal("40"),
            consumption_l_per_100km=Decimal("7"),
            initial_fuel_pct=Decimal("50"),
            db=db,
            use_profile=False,
            include_qr=False,
            miteco_client=_EmptyMiteco(),  # type: ignore[arg-type]
            geocoder_url="https://geo.invalid/api",
            geocoder_http_client=geo_c,
            valhalla_url="https://val.invalid",
            valhalla_http_client=val_c,
        )
    assert seen_queries
    assert all("Calle" not in q and "Falsa" not in q and "12" not in q for q in seen_queries)
    assert any("Palencia" in q for q in seen_queries)
    assert bundle.result.origin.label == "Origen (Maps)"
    assert "Calle Falsa" not in bundle.result.model_dump_json()

    with pytest.raises(MapUrlParseError):
        run_nearby_fuel(location_query="Calle Falsa 12", demo=False, db=db, use_profile=False)


def test_round1_p1_2_and_3_multistop_single_stop_preserves_toll_fields() -> None:
    """P1-2 & P1-3: la rama de 1 parada en optimize_fuel_multistop conserva peajes y avoid_tolls."""
    from datetime import UTC, datetime

    from peseta_core.fuel import StationCandidate, optimize_fuel_multistop

    origin = GeoPoint(lat=42.01, lon=-4.53, label="Palencia")
    dest = GeoPoint(lat=40.42, lon=-3.70, label="Madrid")
    cand = StationCandidate(
        station_id="st-1",
        rotulo="ESTACION TEST",
        municipality="Arevalo",
        province="Avila",
        lat=41.06,
        lon=-4.72,
        price_eur_l=Decimal("1.459"),
        distance_from_origin_km=Decimal("120"),
        route_progress=Decimal("0.5"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    res_no_toll = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("240"),
        base_duration_min=Decimal("150"),
        tank_capacity_l=Decimal("40"),
        consumption_l_per_100km=Decimal("7"),
        initial_fuel_pct=Decimal("40"),
        candidates=[cand],
        avoid_tolls=True,
        has_toll=False,
        toll_km=Decimal("0"),
        toll_roads=[],
        data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert res_no_toll.stops_required == 1
    assert res_no_toll.avoid_tolls is True
    assert res_no_toll.has_toll is False
    assert res_no_toll.toll_km == Decimal("0")

    res_toll = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("240"),
        base_duration_min=Decimal("150"),
        tank_capacity_l=Decimal("40"),
        consumption_l_per_100km=Decimal("7"),
        initial_fuel_pct=Decimal("40"),
        candidates=[cand],
        avoid_tolls=False,
        has_toll=True,
        toll_km=Decimal("71.4"),
        toll_roads=["AP-68", "E 804"],
        data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert res_toll.stops_required == 1
    assert res_toll.has_toll is True
    assert res_toll.toll_km == Decimal("71.4")
    assert res_toll.toll_roads == ["AP-68", "E 804"]


def test_round1_p1_4_gas_median_caveat_preserved_in_compact_and_summary() -> None:
    """P1-4: compact_gas y summarize_gas conservan el aviso de mediana de mercado libre."""
    from types import SimpleNamespace

    from peseta_cli.mcp.compact import compact_gas, summarize_gas

    best = SimpleNamespace(
        marketer="Comercializadora",
        tariff_name="TUR",
        annualized_eur=Decimal("848.26"),
        savings_annual_eur=Decimal("762.12"),
    )
    raw_assumptions = [
        "Catálogo TUR BOE.",
        "Otro supuesto secundario 1.",
        "Otro supuesto secundario 2.",
        "Filtro territorial (CP 28013 / PENINSULA).",
        "Sin importe actual (--importe-actual); referencia base tomada de la mediana de "
        "mercado libre.",
    ]

    class _FakeOut:
        def __init__(self) -> None:
            self.current_toll = "RL2"
            self.source = "cnmc_live"
            self.degraded_mode = False
            self.best_offer = best
            self.comparisons = [best]
            self.assumptions = list(raw_assumptions)
            self.warnings: list[str] = []

        def model_copy(self, *, update: dict[str, Any]) -> Any:
            copy = _FakeOut()
            copy.comparisons = update.get("comparisons", self.comparisons)
            copy.assumptions = update.get("assumptions", self.assumptions)
            copy.warnings = update.get("warnings", self.warnings)
            return copy

    out = _FakeOut()
    trimmed, trimmed_assump, _ = compact_gas(out, detail_level="compact")
    assert len(trimmed.assumptions) <= 4
    assert any("mediana" in a.lower() for a in trimmed_assump)
    assert any("28013" in a for a in trimmed_assump)
    summary = summarize_gas(out)
    assert "mediana mercado libre" in summary
    assert "current_eur" in summary


def test_round1_p1_5_spanish_thousands_separators_and_decimal_precision() -> None:
    """P1-5: '180.000 €', '1.200.000', '1.250' kWh, '180 000' y '150k' sin romper 3 decimales."""
    from peseta_cli.mcp.normalize import normalize_brand_discounts, normalize_decimal

    assert normalize_decimal("180.000 €", field="capital_eur") == Decimal("180000")
    assert normalize_decimal("10.000 €", field="importe_amortizar_eur") == Decimal("10000")
    assert normalize_decimal("1.200.000", field="capital_eur") == Decimal("1200000")
    assert normalize_decimal("1.250", field="kwh_p1", allow_thousands_dot=True) == Decimal("1250")
    assert normalize_decimal("180 000", field="capital_eur") == Decimal("180000")
    assert normalize_decimal("150k", field="capital_eur") == Decimal("150000")
    assert normalize_decimal("12,5k", field="capital_eur") == Decimal("12500")
    assert normalize_decimal("1.234,56 €", field="current_bill_eur") == Decimal("1234.56")
    # Campos con 3 decimales legítimos conservan precisión si allow_thousands_dot=False.
    assert normalize_decimal("4.600", field="power_p1_kw", allow_thousands_dot=False) == Decimal(
        "4.600"
    )
    assert normalize_brand_discounts("e.leclerc:0,05,cepsa:0,10") == [
        "e.leclerc:0.05",
        "moeve:0.10",
    ]
    # Las tools aceptan los importes españoles directamente.
    r_bonus = analyze_mortgage_bonuses(
        capital_eur="180.000 €",
        plazo_meses=240,
        tin_sin_bonificar_pct="3,20",
        productos=["hogar:350:220:0.20"],
    )
    assert r_bonus["status"] == "ok"
    r_pre = simulate_mortgage_prepayment(
        capital_pendiente_eur="180 000",
        tin_pct="3,0",
        plazo_meses=240,
        importe_amortizar_eur="10.000 €",
    )
    assert r_pre["status"] == "ok"


def test_round1_p1_6_insurer_lookup_rejects_partial_false_positives() -> None:
    """P1-6: 'Mutua Falsa' y 'Allianz Direct' no coinciden erróneamente con otra aseguradora."""
    from peseta_core.insurance import lookup_insurer

    assert lookup_insurer("Mutua Falsa") is None
    assert lookup_insurer("Allianz Direct") is None
    assert lookup_insurer("Seguros Inventados SL") is None
    assert lookup_insurer("Mapfre España S.A.") is not None
    assert lookup_insurer("Mapfre España S.A.").insurer_id == "mapfre"  # type: ignore[union-attr]
    assert lookup_insurer("Catalana Occidente Hogar") is not None
    assert lookup_insurer("Catalana Occidente Hogar").insurer_id == "occident"  # type: ignore[union-attr]
    assert lookup_insurer("MUTUA") is not None
    assert lookup_insurer("MUTUA").insurer_id == "mutua_madrilena"  # type: ignore[union-attr]


def test_round1_p1_7_honest_report_letter_persistence_and_compact_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-7: informe etiqueta Fallback/Referencia/Degradado, actualiza legal_draft y metadatos."""
    from datetime import UTC, date, datetime

    from peseta_cli.mcp.compact import compact_report_markdown
    from peseta_cli.services.insurance import run_insurance_cancellation_letter
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.reporting import render_recent_analyses_report

    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "r1_p17.db"))
    db = LocalDatabase(tmp_path / "r1_p17.db")
    run_insurance_cancellation_letter(
        insurer="[NOMBRE_ASEGURADORA]",
        ramo="auto",
        document_type="baja",
        expiry_date=date(2027, 6, 30),
        reference_date=date(2026, 12, 24),
        db=db,
    )
    run_insurance_cancellation_letter(
        insurer="Mapfre",
        ramo="hogar",
        document_type="oposicion-subida",
        expiry_date=date(2027, 6, 30),
        reference_date=date(2026, 12, 24),
        db=db,
    )
    assert "Hogar" in db.get_recent_analyses()["seguros"]["summary_label"]
    assert "Mapfre" in db.get_recent_analyses()["seguros"]["summary_label"]

    now = datetime(2026, 12, 24, tzinfo=UTC)
    analyses = {
        "luz": {
            "executed_at": now,
            "source": "cnmc_live",
            "degraded_mode": True,
            "estimated_annual_savings_eur": Decimal("100.00"),
            "summary_label": "Luz 2.0TD",
            "payload_json": "{}",
        },
        "gas": {
            "executed_at": now,
            "source": "cnmc_live",
            "degraded_mode": False,
            "estimated_annual_savings_eur": Decimal("200.00"),
            "summary_label": "Gas RL2 (60d) · ref. mediana mercado libre",
            "payload_json": "{}",
        },
        "telco": {
            "executed_at": now,
            "source": "curated_fallback",
            "degraded_mode": False,
            "estimated_annual_savings_eur": Decimal("300.00"),
            "summary_label": "Telco",
            "payload_json": "{}",
        },
    }
    md, _payload = render_recent_analyses_report(analyses, generated_at=now)
    assert "| Degradado |" in md
    assert "| Referencia |" in md
    assert "| Fallback |" in md
    assert "Nota de fiabilidad:" in md

    compact_md = compact_report_markdown(md)
    assert "## Metadatos de frescura y fuentes" in compact_md
    assert "curated_fallback" in compact_md
    assert "## Sección vacía" not in compact_report_markdown(
        "# Título\n\n## Sección vacía\n\nTexto descartado\n\n## Resumen\n\n| A | B |\n| - | - |\n"
    )


def test_round1_p2_quick_fixes_hint_validation_defaults_and_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre P2-1, P2-2, P2-3, P2-4, P2-6, P2-8, P2-13 y hint_v sin 'Origen (Maps)'."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "r1_p2.db"))

    # hint_v sin "Origen (Maps)" cuando hay maps_url
    r_partial = optimize_fuel_route(
        maps_url="https://www.google.com/maps/dir/Calle+Falsa+12,+Palencia/Malaga?avoid=tolls",
        tank_capacity_l=40,
        consumption_l_per_100km="7,0",
    )
    hint_args = r_partial["data"]["next_call_hint"]["arguments"]
    assert "origin" not in hint_args
    assert "destination" not in hint_args
    assert hint_args["maps_url"] == "<enlace_maps_recibido>"

    # P2-2: find_nearby_fuel ante URL maliciosa devuelve INVALID_MAPS_URL
    r_ssrf = find_nearby_fuel(maps_url="https://evil.example/dir/a/b")
    assert r_ssrf["status"] == "error"
    assert r_ssrf["error"]["code"] == "INVALID_MAPS_URL"
    assert r_ssrf["source"] == "maps_url_parser"

    # P2-3: oposicion_subida normalizado a oposicion-subida
    r_letter = generate_cancellation_letter(
        expiry_date="2027-06-30",
        reference_date="2026-12-24",
        document_type="oposicion_subida",
    )
    assert r_letter["status"] == "ok"
    assert r_letter["data"]["document_type"] == "oposicion-subida"

    # P2-1: billing_days="treinta" y power_margin_pct="10,5" sin error crudo de Pydantic
    r_bad_days = simulate_electricity_20td(billing_days="treinta")
    assert r_bad_days["status"] == "error"
    assert r_bad_days["error"]["code"] == "INVALID_INPUT"
    r_margin = simulate_electricity_20td(
        kwh_p1=100,
        kwh_p2=100,
        kwh_p3=120,
        power_margin_pct="10,5",
        surplus_kwh="12,5",
        offline=True,
    )
    assert r_margin["status"] in ("ok", "degraded")

    # P2-4: defaults no solicitados no se reflejan en already_known
    r_gas_need = simulate_gas_tur()
    assert "days" not in r_gas_need["data"]["already_known"]
    r_telco_need = optimize_telco_bundle(
        cancellation_penalty_eur=120,
        remaining_commitment_months=5,
    )
    assert "min_fiber_mbps" not in r_telco_need["data"]["already_known"]
    assert "mobile_lines" not in r_telco_need["data"]["already_known"]
    r_mort_need = analyze_mortgage_bonuses()
    assert "estado_actual" not in r_mort_need["data"]["already_known"]

    # P2-6: needs_confirmation omite saved_profile_summary duplicado y sources
    save_user_profile(territorio="canarias", mcp_profile_policy="ask")
    r_conf = simulate_electricity_20td(kwh_p1=100, kwh_p2=100, kwh_p3=120, offline=True)
    assert r_conf["status"] == "needs_confirmation"
    assert "saved_profile_summary" not in r_conf["data"]["already_known"]
    assert "sources" not in r_conf["data"]["saved_profile"]
    assert "potencia P1-P2" in r_conf["data"]["questions_for_user"][0]

    # P2-13: prompt planificar_ruta menciona ambas tools cuando tipo está vacío
    async def _check_prompt() -> None:
        srv = create_mcp_server()
        res = await srv.render_prompt("planificar_ruta", {})
        txt = str(res)
        assert "optimize_fuel_route" in txt and "optimize_ev_route" in txt

    asyncio.run(_check_prompt())
