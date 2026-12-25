"""Tests de contratos MCP (cero PII), peseta mcp config y pestaña Carburantes en TUI."""

import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from textual.widgets import DataTable, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp import configure_mcp_client, create_mcp_server
from peseta_cli.tui import PesetaApp
from peseta_core.electricity import ElectricitySimulationOutput
from peseta_core.fuel import FuelRouteOptimizationResult
from peseta_core.models import McpToolResponse
from peseta_core.privacy import DNI_LETTERS, PiiLeakError, assert_no_pii

pytestmark = pytest.mark.unit


def test_mcp_tools_contract_and_metadata() -> None:
    """Ambas tools MCP exponen McpToolResponse válido con metadatos y cero PII."""

    async def _exercise() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert {"simulate_electricity_20td", "optimize_fuel_route"}.issubset(names)

        elec_res = await server.call_tool("simulate_electricity_20td", {"demo": True})
        assert not elec_res.is_error
        elec_payload = elec_res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(elec_payload, context="MCP electricity tool")
        elec_env = McpToolResponse[ElectricitySimulationOutput].model_validate_json(elec_payload)
        assert elec_env.taxes_included is True
        assert elec_env.degraded_mode is False
        assert elec_env.data_freshness is not None
        assert elec_env.source
        assert elec_env.assumptions
        assert elec_env.data.cups_masked == "ES00...EZ0F"

        fuel_res = await server.call_tool("optimize_fuel_route", {"demo": True})
        assert not fuel_res.is_error
        fuel_payload = fuel_res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(fuel_payload, context="MCP fuel tool")
        fuel_env = McpToolResponse[FuelRouteOptimizationResult].model_validate_json(fuel_payload)
        assert fuel_env.taxes_included is True
        assert fuel_env.data.best_stop is not None
        assert fuel_env.data.best_stop.station_id == "MITECO-16001"
        assert fuel_env.warnings

    asyncio.run(_exercise())


def test_mcp_response_fail_closed_blocks_raw_pii() -> None:
    """McpToolResponse rechaza serializar DNI, IBAN o CUPS completo en claro."""
    valid_dni = f"12345678{DNI_LETTERS[12345678 % 23]}"
    rem = int("0021000000000101") % 529
    valid_cups = f"ES0021000000000101{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"

    for sensitive in (valid_dni, "ES9121000418450200051332", valid_cups):
        envelope = McpToolResponse[dict[str, str]](
            data={"leak": sensitive},
            data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
            source="test",
        )
        with pytest.raises(PiiLeakError):
            envelope.to_safe_json()


def test_mcp_config_dry_run_merge_and_backup_bak(tmp_path: Path) -> None:
    """--dry-run no toca disco; ejecución real hace merge seguro y crea .bak."""
    cursor_cfg = tmp_path / "cursor_mcp.json"
    original_obj = {
        "mcpServers": {
            "other-tool": {"command": "npx", "args": ["some-mcp"]},
        },
        "customSetting": True,
    }
    original_text = json.dumps(original_obj, indent=2) + "\n"
    cursor_cfg.write_text(original_text, encoding="utf-8")

    # 1. --dry-run no debe modificar el fichero ni crear .bak
    runner = CliRunner()
    dry = runner.invoke(
        app,
        ["mcp", "config", "--target", "cursor", "--dry-run", "--config-path", str(cursor_cfg)],
    )
    assert dry.exit_code == 0, dry.output
    assert cursor_cfg.read_text(encoding="utf-8") == original_text
    assert not (tmp_path / "cursor_mcp.json.bak").exists()

    # 2. Ejecución real crea .bak con original intacto y preserva other-tool + customSetting
    real = runner.invoke(
        app,
        ["mcp", "config", "--target", "cursor", "--config-path", str(cursor_cfg)],
    )
    assert real.exit_code == 0, real.output
    bak = tmp_path / "cursor_mcp.json.bak"
    assert bak.exists()
    assert bak.read_text(encoding="utf-8") == original_text

    merged = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert merged["customSetting"] is True
    assert merged["mcpServers"]["other-tool"] == {"command": "npx", "args": ["some-mcp"]}
    assert merged["mcpServers"]["peseta"] == {"command": "uvx", "args": ["peseta", "mcp", "serve"]}

    # 3. Validar formatos específicos de vscode y opencode
    vscode_cfg = tmp_path / "vscode_mcp.json"
    res_vs = configure_mcp_client("vscode", config_path=vscode_cfg)
    assert json.loads(res_vs.merged_json)["servers"]["peseta"]["type"] == "stdio"

    oc_cfg = tmp_path / "opencode.json"
    res_oc = configure_mcp_client("opencode", config_path=oc_cfg)
    assert json.loads(res_oc.merged_json)["mcp"]["peseta"]["type"] == "local"


def test_tui_demo_fuel_tab_renders_route_candidates_and_qr() -> None:
    """En --demo, la pestaña Carburantes muestra KPIs, las 5 candidatas, detalle y QR."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=(130, 45)) as pilot:
            await pilot.pause()

            await pilot.press("2")
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-fuel"

            kpi_cost = str(tui.query_one("#fuel-kpi-cost", Static).render())
            kpi_detour = str(tui.query_one("#fuel-kpi-detour", Static).render())
            assert "EUR" in kpi_cost
            assert "km" in kpi_detour

            fuel_table = tui.query_one("#fuel-table", DataTable)
            assert fuel_table.row_count == 5  # 4 válidas/penalizadas + 1 descartada por autonomía

            qr_text = str(tui.query_one("#fuel-qr-panel", Static).render())
            assert any(ch in qr_text for ch in ("█", "▄", "▀"))

            # Bajar por filas (hasta la descartada por autonomía) actualiza el detalle sin error
            for _ in range(4):
                await pilot.press("down")
            detail_text = str(tui.query_one("#fuel-stop-detail", Static).render())
            assert "DESCARTADA" in detail_text

            await pilot.press("q")

    asyncio.run(_exercise())


def test_mcp_stdio_subprocess_jsonrpc_smoke_no_stdout_leak() -> None:
    """Subproceso MCP stdio emite solo JSON-RPC válido, McpToolResponse completo y cero PII."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "from peseta_cli.cli import app; app()", "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    def send(payload: dict[str, object]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()

    def recv(expected_id: int) -> dict[str, object]:
        assert proc.stdout is not None and proc.stderr is not None
        while True:
            raw = proc.stdout.readline()
            if not raw:
                stderr_out = proc.stderr.read()
                raise AssertionError(f"EOF esperando respuesta id={expected_id}: {stderr_out}")
            stripped = raw.strip()
            if not stripped:
                continue
            msg = json.loads(stripped)
            assert isinstance(msg, dict)
            assert msg.get("jsonrpc") == "2.0", f"Frame inválido en stdout: {msg}"
            assert "error" not in msg, f"Error JSON-RPC en stdout: {msg}"
            if msg.get("id") == expected_id:
                return msg

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-stdio-smoke", "version": "0.7.1"},
                },
            }
        )
        init_msg = recv(1)
        init_result = init_msg["result"]
        assert isinstance(init_result, dict)
        assert init_result["serverInfo"]["name"] == "peseta"
        from peseta_cli import __version__

        assert init_result["serverInfo"]["version"] == __version__

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        list_msg = recv(2)
        list_result = list_msg["result"]
        assert isinstance(list_result, dict)
        tool_names = {tool["name"] for tool in list_result["tools"]}
        assert tool_names == {
            "simulate_electricity_20td",
            "analyze_electricity_csv",
            "optimize_fuel_route",
            "find_nearby_fuel",
            "optimize_ev_route",
            "audit_insurance_policies",
            "simulate_gas_tur",
            "compare_heating_systems",
            "optimize_telco_bundle",
            "compare_insurance_renewals",
            "analyze_insurance_deductible",
            "generate_cancellation_letter",
            "analyze_mortgage_bonuses",
            "simulate_mortgage_prepayment",
            "compare_mortgage_switch",
            "generate_executive_report",
            "get_user_profile",
            "save_user_profile",
            "reset_user_profile",
        }

        expected_envelope_keys = {
            "data",
            "data_freshness",
            "source",
            "degraded_mode",
            "taxes_included",
            "assumptions",
            "warnings",
        }
        calls = (
            (3, "simulate_electricity_20td"),
            (4, "simulate_gas_tur"),
            (5, "optimize_fuel_route"),
            (6, "audit_insurance_policies"),
            (7, "optimize_telco_bundle"),
            (8, "compare_insurance_renewals"),
            (9, "generate_cancellation_letter"),
        )
        for req_id, tool_name in calls:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": {"demo": True}},
                }
            )
            call_msg = recv(req_id)
            res = call_msg["result"]
            assert isinstance(res, dict)
            assert not res.get("isError", False), f"Fallo en tool {tool_name}: {res}"
            if isinstance(res.get("structuredContent"), dict):
                envelope = res["structuredContent"]
            else:
                envelope = json.loads(res["content"][0]["text"])
            assert expected_envelope_keys.issubset(envelope.keys())
            assert_no_pii(
                json.dumps(envelope, ensure_ascii=False),
                context=f"MCP stdio {tool_name}",
            )

        proc.stdin.close()
        trailing = proc.stdout.read()
        assert not trailing.strip(), f"Salida no JSON-RPC en stdout: {trailing!r}"
        rc = proc.wait(timeout=15)
        assert rc == 0, f"Salida inesperada ({rc}): {proc.stderr.read()}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
