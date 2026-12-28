"""Pruebas de eficiencia MCP compact, errores estructurados y ergonomía TUI (v0.8.0)."""

from __future__ import annotations

import asyncio
import json

import pytest
from textual.widgets import Static, TabbedContent

from peseta_cli.mcp.server import create_mcp_server
from peseta_cli.tui.app import HelpModalScreen, PesetaApp
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


def test_mcp_compact_payload_budgets_and_full_intact() -> None:
    """Compact recorta duplicados (telco < 7.5 KB, heating/report -25%+) sin romper full."""

    async def _run() -> None:
        server = create_mcp_server()

        # 1. Telco: < 7,500 B, sin duplicar best_overall/best_single_operator en top_combinations
        r_tc = await server.call_tool(
            "optimize_telco_bundle", {"demo": True, "detail_level": "compact"}
        )
        r_tf = await server.call_tool(
            "optimize_telco_bundle", {"demo": True, "detail_level": "full"}
        )
        tc_txt = r_tc.content[0].text  # type: ignore[union-attr]
        tf_txt = r_tf.content[0].text  # type: ignore[union-attr]
        assert_no_pii(tc_txt, context="v080:telco:compact")
        assert_no_pii(tf_txt, context="v080:telco:full")
        tc_bytes = len(tc_txt.encode("utf-8"))
        assert tc_bytes < 7500, f"telco compact demasiado grande: {tc_bytes} B"

        tc_env = json.loads(tc_txt)
        tf_env = json.loads(tf_txt)
        assert tc_env["status"] == "ok"
        assert tc_env["data"]["best_overall"]["definitive_monthly_eur"]
        assert tc_env["data"]["best_overall"]["definitive_annual_eur"]
        assert "max_permanence_months" in tc_env["data"]["best_overall"]
        assert tc_env["assumptions"]
        assert tc_env["data"]["assumptions"] == []

        seen_ids = {tc_env["data"]["best_overall"]["combo_id"]}
        if tc_env["data"].get("best_single_operator") is not None:
            seen_ids.add(tc_env["data"]["best_single_operator"]["combo_id"])
        if tc_env["data"].get("best_split") is not None:
            seen_ids.add(tc_env["data"]["best_split"]["combo_id"])
        for alt in tc_env["data"]["top_combinations"]:
            assert alt["combo_id"] not in seen_ids

        # Full conserva el listado completo y los supuestos
        assert len(tf_env["data"]["top_combinations"]) >= 3
        assert len(tf_env["data"]["assumptions"]) >= 1

        # 2. Calefacción: -25%+ vs baseline 3,839 B y conserva los 4 sistemas y payback
        r_hc = await server.call_tool(
            "compare_heating_systems", {"demo": True, "detail_level": "compact"}
        )
        r_hf = await server.call_tool(
            "compare_heating_systems", {"demo": True, "detail_level": "full"}
        )
        hc_txt = r_hc.content[0].text  # type: ignore[union-attr]
        hf_txt = r_hf.content[0].text  # type: ignore[union-attr]
        assert_no_pii(hc_txt, context="v080:heating:compact")
        hc_bytes = len(hc_txt.encode("utf-8"))
        hf_bytes = len(hf_txt.encode("utf-8"))
        assert hc_bytes <= int(3839 * 0.75), f"heating compact: {hc_bytes} B"
        assert hc_bytes < hf_bytes

        hc_env = json.loads(hc_txt)
        hf_env = json.loads(hf_txt)
        assert len(hc_env["data"]["systems"]) == 4
        assert hc_env["data"]["cheapest_system_id"]
        assert hc_env["data"]["cheapest_annual_eur"]
        assert hc_env["data"]["payback"]["annual_savings_eur"]
        assert "cheapest_system" in hf_env["data"]
        assert "energy_annual_eur" in hf_env["data"]["systems"][0]

        # 3. Informe ejecutivo: -25%+ vs baseline 8,848 B y conserva resumen + metadatos
        r_rc = await server.call_tool(
            "generate_executive_report", {"demo": True, "detail_level": "compact"}
        )
        r_rf = await server.call_tool(
            "generate_executive_report", {"demo": True, "detail_level": "full"}
        )
        rc_txt = r_rc.content[0].text  # type: ignore[union-attr]
        rf_txt = r_rf.content[0].text  # type: ignore[union-attr]
        assert_no_pii(rc_txt, context="v080:report:compact")
        rc_bytes = len(rc_txt.encode("utf-8"))
        rf_bytes = len(rf_txt.encode("utf-8"))
        assert rc_bytes <= int(8848 * 0.75), f"report compact: {rc_bytes} B"
        assert rc_bytes < rf_bytes

        rc_md = json.loads(rc_txt)["data"]["markdown"]
        assert "## Resumen" in rc_md
        assert "## Metadatos" in rc_md
        assert "**Supuestos aplicados:**" not in rc_md
        assert "curated_fallback" in rc_md

    asyncio.run(_run())


def test_mcp_structured_validation_errors_no_pydantic_urls() -> None:
    """Entradas inválidas en detail_level y enums devuelven sobre JSON español limpio."""

    async def _run() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        assert len(tools) == 19
        assert all(t.annotations is not None for t in tools)

        bad_detail = await server.call_tool(
            "optimize_telco_bundle", {"demo": True, "detail_level": "verbose"}
        )
        assert bad_detail.is_error
        raw_detail = bad_detail.content[0].text  # type: ignore[union-attr]
        assert "errors.pydantic.dev" not in raw_detail
        env = json.loads(raw_detail)
        assert env["status"] == "error"
        assert env["data"]["code"] == "INVALID_DETAIL_LEVEL"
        assert env["data"]["hint"] == "Usa 'compact' o 'full'."

        for tool_name, args, expected_field in (
            (
                "simulate_mortgage_prepayment",
                {"demo": True, "tipo_hipoteca": "mixta"},
                "tipo_hipoteca",
            ),
            (
                "analyze_mortgage_bonuses",
                {"demo": True, "estado_actual": "otro"},
                "estado_actual",
            ),
            (
                "compare_mortgage_switch",
                {"demo": True, "modalidad_actual": "mixta"},
                "modalidad_actual",
            ),
            (
                "compare_mortgage_switch",
                {"demo": True, "nueva_modalidad": "invalida"},
                "nueva_modalidad",
            ),
        ):
            res = await server.call_tool(tool_name, args)
            assert res.is_error
            raw = res.content[0].text  # type: ignore[union-attr]
            assert "errors.pydantic.dev" not in raw
            err_env = json.loads(raw)
            assert err_env["status"] == "error"
            assert err_env["data"]["code"] == "INVALID_INPUT"
            assert expected_field in err_env["data"]["message"]

    asyncio.run(_run())


def test_tui_tab_cycling_help_modal_and_friendly_territory() -> None:
    """Valida [ / ] entre pestañas, HelpModalScreen v0.7.x y etiqueta de territorio legible."""

    async def _run() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-report"

            # Etiqueta amigable en lugar de PENINSULA_BALEARES en desglose eléctrico y gas
            elec_bd = str(tui.query_one("#fiscal-breakdown", Static).render())
            assert "PENINSULA_BALEARES" not in elec_bd
            assert "Península/Baleares" in elec_bd

            gas_bd = str(tui.query_one("#gas-fiscal-breakdown", Static).render())
            assert "PENINSULA_BALEARES" not in gas_bd
            assert "Península/Baleares" in gas_bd

            # Ciclar hacia adelante con ']' y atrás con '[' (con wrap-around)
            await pilot.press("right_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-fuel"

            await pilot.press("left_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-report"

            await pilot.press("left_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-profile"

            await pilot.press("right_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-report"

            # HelpModalScreen actualizado con flujos v0.7.x y [ / ]
            await pilot.press("question_mark")
            await pilot.pause()
            assert any(isinstance(scr, HelpModalScreen) for scr in tui.screen_stack)
            help_body = str(tui.screen.query_one("#help-modal-body", Static).render())
            assert "peseta gas calefaccion" in help_body
            assert "peseta seguros franquicia" in help_body
            assert "peseta ruta --pasando-por" in help_body
            assert "--placas-kwp" in help_body
            assert "[ / ]" in help_body
            await pilot.press("escape")
            await pilot.pause()

            await pilot.press("q")

    asyncio.run(_run())


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
def test_tui_layout_clean_at_standard_sizes(size: tuple[int, int]) -> None:
    """Todas las pestañas (1..7) renderizan sin errores ni colapso en 80x24, 100x30 y 120x36."""

    async def _run() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=size) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            for key, expected_tab in (
                ("1", "tab-report"),
                ("2", "tab-fuel"),
                ("3", "tab-electricity"),
                ("4", "tab-gas"),
                ("5", "tab-telco"),
                ("6", "tab-insurance"),
                ("7", "tab-mortgage"),
                ("8", "tab-profile"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == expected_tab
            await pilot.press("q")

    asyncio.run(_run())


def test_mcp_validation_error_redacts_pii_and_truncates() -> None:
    """Los errores de validación MCP no deben reflejar PII ni payloads desmedidos."""
    from peseta_cli.mcp.normalize import McpInputValidationError
    from peseta_cli.mcp.server import _validation_error_dict

    leak_email = "cliente.prueba@ejemplo.es"
    exc = McpInputValidationError(
        field="detail_level",
        value=leak_email,
        message=f"Valor inválido para 'detail_level': {leak_email!r}. " + ("x" * 300),
        allowed_values=["compact", "full"],
        hint=f"No uses {leak_email}. Usa 'compact' o 'full'.",
    )
    envelope = _validation_error_dict(exc)
    raw_json = json.dumps(envelope, ensure_ascii=False)
    assert leak_email not in raw_json
    assert len(envelope["error"]["message"]) <= 240
    assert len(envelope["error"]["hint"]) <= 240
