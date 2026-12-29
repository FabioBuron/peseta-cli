"""Suite E2E TUI Fase 5: 7 pestañas (incl. Perfil e Hipoteca), modales y responsividad."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Button, DataTable, Input, Static, TabbedContent

from peseta_cli.services.mortgage import (
    run_mortgage_bonuses,
    run_mortgage_prepayment,
    run_mortgage_switch,
)
from peseta_cli.tui.app import HelpModalScreen, PesetaApp, QrModalScreen

pytestmark = pytest.mark.unit


def test_tui_pilot_all_7_tabs_modals_profile_actions_and_quit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recorre 1..7, cursores, 'r', modal '?', modal 'm' (con/sin QR), botones Perfil y 'q'."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "tui_p5.db"))

    async def _exercise() -> None:
        tui = PesetaApp(demo=True, initial_tab="tab-electricity")
        async with tui.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-electricity"

            # Alternar desglose fiscal ('r')
            await pilot.press("r")
            await pilot.pause()
            assert "IEE=" in str(tui.query_one("#fiscal-breakdown", Static).render())

            # Pestaña 2 (Ruta): abrir y cerrar modal QR ('m')
            await pilot.press("2")
            await pilot.pause()
            assert tabs.active == "tab-fuel"
            await pilot.press("down")
            await pilot.pause()
            await pilot.press("m")
            await pilot.pause()
            assert any(isinstance(scr, QrModalScreen) for scr in tui.screen_stack)
            await pilot.press("escape")
            await pilot.pause()
            assert not any(isinstance(scr, QrModalScreen) for scr in tui.screen_stack)

            # Pestañas 6, 4, 5
            for key, tab_id, tbl_id in (
                ("6", "tab-insurance", "#insurance-table"),
                ("4", "tab-gas", "#gas-table"),
                ("5", "tab-telco", "#telco-table"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == tab_id
                assert tui.query_one(tbl_id, DataTable).row_count >= 1
                await pilot.press("down")
                await pilot.pause()

            # Pestaña 8 (Perfil): guardar, recargar y restablecer + validación errónea
            await pilot.press("8")
            await pilot.pause()
            assert tabs.active == "tab-profile"
            tui.query_one("#profile-p1", Input).value = "4.6"
            tui.query_one("#profile-p2", Input).value = "3.45"
            tui.query_one("#profile-consumo", Input).value = "6.2"
            tui.query_one("#profile-litros", Input).value = "45"
            tui.query_one("#profile-ev-bateria", Input).value = "64"
            tui.query_one("#profile-ev-consumo", Input).value = "16.5"
            tui.query_one("#profile-ev-dc", Input).value = "150"
            tui.query_one("#profile-ev-margen", Input).value = "15"
            tui.query_one("#btn-profile-save", Button).press()
            await pilot.pause()
            assert "guardado localmente" in str(tui.query_one("#profile-feedback", Static).render())

            # Error de validación controlado en perfil
            tui.query_one("#profile-p1", Input).value = "no-es-numero"
            tui.query_one("#btn-profile-save", Button).press()
            await pilot.pause()
            assert "Error validando" in str(tui.query_one("#profile-feedback", Static).render())

            tui.query_one("#btn-profile-reload", Button).press()
            await pilot.pause()
            assert "recargado desde disco" in str(
                tui.query_one("#profile-feedback", Static).render()
            )

            tui.query_one("#btn-profile-reset", Button).press()
            await pilot.pause()
            assert "restablecido" in str(tui.query_one("#profile-feedback", Static).render())

            # Pestaña 7 (Hipoteca)
            await pilot.press("7")
            await pilot.pause()
            assert tabs.active == "tab-mortgage"
            m_table = tui.query_one("#mortgage-table", DataTable)
            assert m_table.row_count >= 1
            m_detail = str(tui.query_one("#mortgage-detail-panel", Static).render())
            assert "Traceback" not in m_detail and "Recomendación" in m_detail

            # Modal '?' y cierre con 'Escape'
            await pilot.press("question_mark")
            await pilot.pause()
            assert any(isinstance(scr, HelpModalScreen) for scr in tui.screen_stack)
            await pilot.press("escape")
            await pilot.pause()
            assert not any(isinstance(scr, HelpModalScreen) for scr in tui.screen_stack)

            await pilot.press("q")

    asyncio.run(_exercise())


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
def test_tui_pilot_all_7_tabs_responsive_sizes(size: tuple[int, int]) -> None:
    """Todas las 7 pestañas renderizan sin Traceback ni colapso en 80x24, 100x30 y 120x36."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=size) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            for key, tab_id, widget_id in (
                ("1", "tab-report", "#report-kpi-annual"),
                ("2", "tab-fuel", "#fuel-kpi-route"),
                ("3", "tab-electricity", "#kpi-annual-spend"),
                ("4", "tab-gas", "#gas-kpi-spend"),
                ("5", "tab-telco", "#telco-kpi-best"),
                ("6", "tab-insurance", "#ins-kpi-current"),
                ("7", "tab-mortgage", "#mortgage-kpi-type"),
                ("8", "tab-profile", "#profile-status-banner"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == tab_id
                w = tui.query_one(widget_id, Static)
                assert w.size.width > 0
                assert w.size.height > 0
                rendered = str(w.render())
                assert "Traceback" not in rendered and len(rendered.strip()) > 0
            await pilot.press("q")

    asyncio.run(_exercise())


def test_tui_pilot_mortgage_modes_and_no_qr_graceful() -> None:
    """Renderiza bonificaciones, amortizar y cambiar en pestaña Hipoteca + 'm' sin QR."""

    async def _exercise() -> None:
        for res, expected_label in (
            (run_mortgage_bonuses(demo=True), "Bonificaciones"),
            (run_mortgage_prepayment(demo=True), "Amortizar"),
            (run_mortgage_switch(demo=True), "Cambio"),
        ):
            tui = PesetaApp(
                demo=False,
                mortgage_result=res,
                initial_tab="tab-mortgage",
            )
            async with tui.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                kpi = str(tui.query_one("#mortgage-kpi-type", Static).render())
                assert expected_label in kpi
                assert tui.query_one("#mortgage-table", DataTable).row_count >= 1
                # Pulsar 'm' sin QR activo no debe fallar ni abrir modal
                await pilot.press("m")
                await pilot.pause()
                assert not any(isinstance(scr, QrModalScreen) for scr in tui.screen_stack)
                await pilot.press("q")

        # Initial tab = tab-profile también debe enfocar sin error
        tui_prof = PesetaApp(demo=False, initial_tab="tab-profile")
        async with tui_prof.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert tui_prof.query_one("#main-tabs", TabbedContent).active == "tab-profile"
            await pilot.press("q")

    asyncio.run(_exercise())
