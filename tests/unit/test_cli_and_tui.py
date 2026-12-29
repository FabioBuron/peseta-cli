"""Tests unitarios de CLI (--demo/--json, QR/Datadis) y TUI Textual."""

import asyncio
from pathlib import Path

import pytest
from textual.widgets import DataTable, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.tui import PesetaApp
from peseta_core.electricity import ElectricitySimulationOutput
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
QR_STANDARD_PATH = ROOT_DIR / "tests" / "fixtures" / "qr" / "01_standard_20td.qr.txt"
DATADIS_MAXIMETER_PATH = ROOT_DIR / "tests" / "fixtures" / "datadis" / "sample_maximeter.csv"


def test_cli_simulate_demo_json_contract_and_no_pii() -> None:
    """peseta electricity simulate --demo --json cumple Pydantic, sin PII y con proyección."""
    runner = CliRunner()
    result = runner.invoke(app, ["electricity", "simulate", "--demo", "--json"])
    assert result.exit_code == 0, result.output

    assert_no_pii(result.stdout, context="CLI --demo --json")
    parsed = ElectricitySimulationOutput.model_validate_json(result.stdout)
    assert parsed.input_mode == "demo"
    assert parsed.is_annual_projection is True
    assert parsed.projection_note is not None
    assert "7 días" in parsed.projection_note
    assert parsed.report.power_recommendation.confidence == "exact"
    assert len(parsed.report.comparisons) == 9  # PVPC + 8 tarifas curadas
    assert parsed.report.best_offer is not None
    assert parsed.report.best_offer.savings_annual_eur > 0


def test_cli_simulate_qr_offline_and_with_maximeter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QR sin maxímetro marca potencia orientativa; con maxímetro marca exacta."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_qr.db"))
    runner = CliRunner()

    res_qr = runner.invoke(
        app,
        ["electricity", "simulate", "--qr", str(QR_STANDARD_PATH), "--offline", "--json"],
    )
    assert res_qr.exit_code == 0, res_qr.output
    out_qr = ElectricitySimulationOutput.model_validate_json(res_qr.stdout)
    assert_no_pii(res_qr.stdout)
    assert out_qr.degraded_mode is True
    assert out_qr.report.power_recommendation.confidence == "orientativo"
    assert any("ICP" in w for w in out_qr.report.power_recommendation.warnings)
    assert len(out_qr.report.comparisons) == 8

    res_max = runner.invoke(
        app,
        [
            "electricity",
            "simulate",
            "--qr",
            str(QR_STANDARD_PATH),
            "--datadis-maximeter",
            str(DATADIS_MAXIMETER_PATH),
            "--offline",
            "--json",
        ],
    )
    assert res_max.exit_code == 0, res_max.output
    out_max = ElectricitySimulationOutput.model_validate_json(res_max.stdout)
    assert out_max.report.power_recommendation.confidence == "exact"


def test_cli_simulate_requires_input_mode() -> None:
    """Devuelve código 2 si no se pasa --demo, --qr ni --datadis-hourly."""
    runner = CliRunner()
    result = runner.invoke(app, ["electricity", "simulate"])
    assert result.exit_code == 2


def test_tui_demo_renders_kpis_table_and_handles_navigation() -> None:
    """La TUI Textual arranca en --demo, puebla KPIs + 9 filas y responde a atajos."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True, initial_tab="tab-electricity")
        async with tui.run_test(size=(120, 40)) as pilot:
            await pilot.pause()

            kpi_spend = str(tui.query_one("#kpi-annual-spend", Static).render())
            kpi_power = str(tui.query_one("#kpi-power", Static).render())
            assert "EUR/año" in kpi_spend
            assert "EXACTA" in kpi_power

            table = tui.query_one("#tariffs-table", DataTable)
            assert table.row_count == 9

            breakdown_compact = str(tui.query_one("#fiscal-breakdown", Static).render())
            assert "Desglose fiscal" in breakdown_compact

            await pilot.press("down")
            await pilot.press("r")
            breakdown_detailed = str(tui.query_one("#fiscal-breakdown", Static).render())
            assert "Subperiodos fiscales:" in breakdown_detailed

            await pilot.press("2")
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-fuel"

            await pilot.press("3")
            assert tabs.active == "tab-electricity"

            await pilot.press("q")

    asyncio.run(_exercise())
