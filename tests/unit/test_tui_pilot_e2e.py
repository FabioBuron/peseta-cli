"""Suite E2E de TUI con Textual Pilot: navegación, modal, responsividad y degradación."""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import DataTable, Static, TabbedContent

from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.tui.app import HelpModalScreen, PesetaApp

pytestmark = pytest.mark.unit


def test_tui_pilot_full_navigation_detail_toggle_help_modal_and_quit() -> None:
    """Recorre pestañas 1..4, cursores, tecla 'r' (subperiodos), modal '?'/'Escape' y salida 'q'."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True, initial_tab="tab-electricity")
        async with tui.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-electricity"

            summary_text = str(tui.query_one("#global-summary-bar", Static).render())
            assert "1659.50" in summary_text or "1.659" in summary_text or "Ahorro" in summary_text

            # 1. Alternar desglose detallado ('r') en Electricidad
            compact_elec = str(tui.query_one("#fiscal-breakdown", Static).render())
            assert "Pulsa 'r'" in compact_elec
            await pilot.press("r")
            await pilot.pause()
            detailed_elec = str(tui.query_one("#fiscal-breakdown", Static).render())
            assert "Subperiodos" in detailed_elec or "IEE=" in detailed_elec

            # Mover cursor en tabla eléctrica
            await pilot.press("down")
            await pilot.pause()
            elec_table = tui.query_one("#tariffs-table", DataTable)
            assert elec_table.row_count >= 8

            # 2. Pestaña Carburantes + cursor
            await pilot.press("2")
            await pilot.pause()
            assert tabs.active == "tab-fuel"
            await pilot.press("down")
            await pilot.pause()
            fuel_detail = str(tui.query_one("#fuel-stop-detail", Static).render())
            assert "EUR" in fuel_detail

            # 6. Pestaña Seguros + cursor
            await pilot.press("6")
            await pilot.pause()
            assert tabs.active == "tab-insurance"
            await pilot.press("down")
            await pilot.pause()
            assert tui.query_one("#insurance-table", DataTable).row_count == 3

            # 4. Pestaña Gas Natural + desglose ya en modo detallado
            await pilot.press("4")
            await pilot.pause()
            assert tabs.active == "tab-gas"
            gas_detail = str(tui.query_one("#gas-fiscal-breakdown", Static).render())
            assert "Subperiodos fiscales de gas" in gas_detail
            await pilot.press("down")
            await pilot.pause()

            # 5. Pestaña Telco + cursor
            await pilot.press("5")
            await pilot.pause()
            assert tabs.active == "tab-telco"
            assert tui.query_one("#telco-table", DataTable).row_count >= 1
            telco_detail = str(tui.query_one("#telco-detail-panel", Static).render())
            assert "EUR" in telco_detail
            await pilot.press("down")
            await pilot.pause()

            # Modal de ayuda '?' y cierre con 'Escape'
            await pilot.press("question_mark")
            await pilot.pause()
            assert any(isinstance(scr, HelpModalScreen) for scr in tui.screen_stack)
            await pilot.press("escape")
            await pilot.pause()
            assert not any(isinstance(scr, HelpModalScreen) for scr in tui.screen_stack)

            # Salida limpia con 'q'
            await pilot.press("q")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize("size", [(80, 24), (120, 36), (180, 50)])
def test_tui_pilot_responsive_terminal_sizes(size: tuple[int, int]) -> None:
    """Renderiza todas las pestañas sin errores ni widgets colapsados en 80x24, 120x36 y 180x50."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=size) as pilot:
            await pilot.pause()
            assert tui.size.width == size[0]
            assert tui.size.height == size[1]

            tabs = tui.query_one("#main-tabs", TabbedContent)
            for key, expected_tab, card_id in (
                ("1", "tab-report", "#report-kpi-annual"),
                ("2", "tab-fuel", "#fuel-kpi-route"),
                ("3", "tab-electricity", "#kpi-annual-spend"),
                ("4", "tab-gas", "#gas-kpi-spend"),
                ("5", "tab-telco", "#telco-kpi-best"),
                ("6", "tab-insurance", "#ins-kpi-current"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == expected_tab
                card = tui.query_one(card_id, Static)
                assert card.size.width > 0
                assert card.size.height > 0
                rendered = str(card.render())
                assert "Traceback" not in rendered and len(rendered.strip()) > 0

            await pilot.press("q")

    asyncio.run(_exercise())


def test_tui_pilot_empty_and_degraded_offline_states_without_tracebacks() -> None:
    """Estados vacíos (sin datos) y modo degradado/offline muestran avisos limpios sin crash."""

    async def _exercise_empty() -> None:
        empty_app = PesetaApp(demo=False)
        async with empty_app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            tabs = empty_app.query_one("#main-tabs", TabbedContent)
            for key, expected_tab in (
                ("1", "tab-report"),
                ("2", "tab-fuel"),
                ("3", "tab-electricity"),
                ("4", "tab-gas"),
                ("5", "tab-telco"),
                ("6", "tab-insurance"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == expected_tab

            elec_warn = str(empty_app.query_one("#warnings-panel", Static).render())
            fuel_qr = str(empty_app.query_one("#fuel-qr-panel", Static).render())
            gas_warn = str(empty_app.query_one("#gas-warnings-panel", Static).render())
            assert "--demo" in elec_warn and "--demo" in fuel_qr and "--demo" in gas_warn
            assert "Traceback" not in elec_warn
            await pilot.press("r")
            await pilot.press("q")

    async def _exercise_degraded() -> None:
        elec = run_electricity_simulation(demo=True)
        elec_deg = elec.model_copy(
            update={
                "output": elec.output.model_copy(
                    update={
                        "degraded_mode": True,
                        "warnings": [*elec.output.warnings, "Fallback offline activo (REE/cache)."],
                    }
                )
            }
        )
        fuel = run_fuel_optimization(demo=True, include_qr=False)
        fuel_deg = fuel.model_copy(
            update={
                "result": fuel.result.model_copy(
                    update={
                        "degraded_mode": True,
                        "warnings": [
                            *fuel.result.warnings,
                            "VPS no accesible; cálculo ORS degradado.",
                        ],
                    }
                )
            }
        )
        gas = run_gas_simulation(demo=True)
        gas_deg = gas.model_copy(
            update={"output": gas.output.model_copy(update={"degraded_mode": True})}
        )

        deg_app = PesetaApp(
            demo=False,
            bundle=elec_deg,
            fuel_bundle=fuel_deg,
            gas_bundle=gas_deg,
        )
        async with deg_app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            warn_panel = str(deg_app.query_one("#warnings-panel", Static).render())
            assert "Fallback offline activo" in warn_panel
            assert "Traceback" not in warn_panel

            await pilot.press("question_mark")
            await pilot.pause()
            assert any(isinstance(scr, HelpModalScreen) for scr in deg_app.screen_stack)
            await pilot.press("escape")
            await pilot.press("q")

    asyncio.run(_exercise_empty())
    asyncio.run(_exercise_degraded())
