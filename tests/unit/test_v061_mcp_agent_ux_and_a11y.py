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
