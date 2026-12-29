"""Tests unitarios de hardening UX TUI, informes Markdown y casos borde."""

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from textual.widgets import Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.tui.app import HelpModalScreen, PesetaApp
from peseta_core.data import load_curated_gas_tariffs, load_curated_tariffs
from peseta_core.electricity import ElectricityTariff, HourlyConsumptionPoint, simulate_bill
from peseta_core.gas import GasConsumptionInput, compare_gas_tariffs, simulate_gas_bill
from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    redact_pii,
)
from peseta_core.reporting import render_markdown_report

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("term_size", [(100, 30), (120, 36)])
def test_tui_responsive_layout_help_modal_and_global_summary(
    term_size: tuple[int, int],
) -> None:
    """La TUI se adapta a 100x30 y 120x36, muestra barra global y abre/cierra modal '?'."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=term_size) as pilot:
            await pilot.pause()
            summary = str(tui.query_one("#global-summary-bar", Static).render())
            assert "Ahorro anual:" in summary
            assert "DEMO OFFLINE" in summary
            assert "? Ayuda" in summary

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(tui.screen, HelpModalScreen)
            help_body = str(tui.screen.query_one("#help-modal-body", Static).render())
            assert "Atajos de teclado" in help_body
            assert "peseta[ai]" in help_body

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(tui.screen, HelpModalScreen)

            tabs = tui.query_one("#main-tabs", TabbedContent)
            for key, expected_tab in (
                ("1", "tab-report"),
                ("2", "tab-fuel"),
                ("3", "tab-electricity"),
                ("4", "tab-gas"),
                ("6", "tab-insurance"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == expected_tab

            await pilot.press("q")

    asyncio.run(_exercise())


def test_cli_report_demo_stdout_file_and_single_vertical_exports(tmp_path: Path) -> None:
    """peseta report --demo y --report-md generan Markdown consolidado sin PII."""
    runner = CliRunner()

    res_stdout = runner.invoke(app, ["report", "--demo"])
    assert res_stdout.exit_code == 0, res_stdout.output
    md = res_stdout.stdout
    assert_no_pii(md, context="CLI report --demo stdout")
    for heading in (
        "## Resumen global de ahorro estimado",
        "## 1. Electricidad 2.0TD",
        "## 2. Gas Natural",
        "## 3. Carburantes en Ruta",
        "## 4. Seguros y Preaviso Legal",
        "## Metadatos de frescura, fuentes y supuestos",
    ):
        assert heading in md

    summary_block = md.split("## 1. Electricidad 2.0TD", maxsplit=1)[0]
    for expected_piece in ("724.79", "72.53", "745.51", "125.00", "516.00", "319.68", "2503.51"):
        assert expected_piece in summary_block

    out_file = tmp_path / "reports" / "completo.md"
    res_file = runner.invoke(app, ["report", "--demo", "--output", str(out_file)])
    assert res_file.exit_code == 0, res_file.output
    assert out_file.is_file()
    assert out_file.read_text(encoding="utf-8") == md

    for subcmd, extra_args in (
        ("electricity", ["electricity", "simulate", "--demo"]),
        ("gas", ["gas", "simulate", "--demo"]),
        ("fuel", ["fuel", "optimize", "--demo", "--no-qr"]),
        ("insurance", ["insurance", "audit", "--demo"]),
    ):
        single_md = tmp_path / f"{subcmd}.md"
        res_single = runner.invoke(app, [*extra_args, "--report-md", str(single_md)])
        assert res_single.exit_code == 0, res_single.output
        assert single_md.is_file()
        assert_no_pii(single_md.read_text(encoding="utf-8"), context=f"single report {subcmd}")

    with pytest.raises(ValueError, match="al menos una vertical"):
        render_markdown_report()


def test_electricity_and_gas_leap_year_cross_and_zero_extreme_consumption() -> None:
    """Cero divisiones por cero con 0 kWh, consumo extremo y cruces de año bisiesto."""
    elec_tariff = ElectricityTariff(
        offer_id="test-elec",
        marketer="Test",
        tariff_name="Test 24h",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("30.00"),
        power_p2_eur_kw_year=Decimal("10.00"),
        energy_p1_eur_kwh=Decimal("0.12"),
        energy_p2_eur_kwh=Decimal("0.12"),
        energy_p3_eur_kwh=Decimal("0.12"),
    )

    # 1. Consumo 0 kWh en Electricidad (solo potencia, bono social, IEE mínimo/cero, alquiler, IVA)
    zero_elec = simulate_bill(
        tariff=elec_tariff,
        start_date=date(2024, 2, 28),
        end_date=date(2024, 3, 1),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("0"),
        consumption_p2_kwh=Decimal("0"),
        consumption_p3_kwh=Decimal("0"),
    )
    assert zero_elec.total_kwh == Decimal("0")
    assert zero_elec.energy_eur == Decimal("0.00")
    assert zero_elec.total_eur > Decimal("0.00")
    assert zero_elec.subperiods[0].days_in_year == 366

    # 2. Cruce de año normal -> bisiesto (2023-12-20 .. 2024-01-15) con consumo alto
    cross_elec = simulate_bill(
        tariff=elec_tariff,
        start_date=date(2023, 12, 20),
        end_date=date(2024, 1, 15),
        contracted_power_p1_kw=Decimal("5.75"),
        contracted_power_p2_kw=Decimal("5.75"),
        hourly_consumption=[
            HourlyConsumptionPoint(
                ts_utc=datetime(2023, 12, 25, 10, tzinfo=UTC),
                kwh=Decimal("50000.00"),
            ),
            HourlyConsumptionPoint(
                ts_utc=datetime(2024, 1, 5, 10, tzinfo=UTC),
                kwh=Decimal("50000.00"),
            ),
        ],
    )
    assert len(cross_elec.subperiods) == 2
    assert cross_elec.subperiods[0].days_in_year == 365
    assert cross_elec.subperiods[1].days_in_year == 366
    assert cross_elec.total_kwh == Decimal("100000.00")

    # 3. Gas Natural: 0 kWh y 100.000 kWh cruzando 2023 -> 2024
    gas_tariffs = load_curated_gas_tariffs()
    tur_rl1 = next(t for t in gas_tariffs if t.offer_id == "tur-rl1")
    zero_gas = simulate_gas_bill(
        tariff=tur_rl1,
        start_date=date(2024, 2, 28),
        end_date=date(2024, 3, 1),
        consumption_kwh=Decimal("0"),
    )
    assert zero_gas.total_kwh == Decimal("0.00")
    assert zero_gas.variable_eur == Decimal("0.00")
    assert zero_gas.ieh_eur == Decimal("0.00")
    assert zero_gas.total_eur > Decimal("0.00")

    extreme_input = GasConsumptionInput(
        start_date=date(2023, 12, 20),
        end_date=date(2024, 1, 15),
        consumption_kwh=Decimal("100000.00"),
    )
    extreme_out, _ = compare_gas_tariffs(
        consumption=extreme_input,
        tariffs=gas_tariffs,
        input_mode="kwh",
        source="stress-test",
    )
    assert extreme_out.inferred_toll == "RL3"
    assert any("50.000 kWh/año" in w for w in extreme_out.warnings)
    assert len(load_curated_tariffs()) >= 8


def test_pii_redactor_unicode_stress_with_packed_entities() -> None:
    """El redactor PII limpia entidades densas en texto Unicode largo sin dejar rastros."""
    dni = f"41235879{DNI_LETTERS[41235879 % 23]}"
    nie = f"Y3481920{DNI_LETTERS[13481920 % 23]}"
    iban = "ES9121000418450200051332"
    rem_cups = int("0021000000012345") % 529
    cups = f"ES0021000000012345{DNI_LETTERS[rem_cups // 23]}{DNI_LETTERS[rem_cups % 23]}0F"
    plate = "4821 KLP"
    phone = "+34 612 345 678"
    email = "auditor.español@ejemplo.es"

    block = (
        f"Párrafo técnico español (áéíóúñ€—·«»): DNI={dni};NIE={nie};"
        f"IBAN:{iban}|CUPS:{cups}|Matrícula:{plate}|Tel:{phone}|Email:{email}.\n"
    )
    long_text = block * 25
    result = redact_pii(long_text)
    assert result.has_pii is True
    for secret in (dni, nie, iban, cups, plate, "612 345 678", email):
        assert secret not in result.redacted_text
    assert "áéíóúñ€—·«»" in result.redacted_text
    assert_no_pii(result.redacted_text, context="unicode stress")

    with pytest.raises(PiiLeakError):
        assert_no_pii(long_text, context="raw stress")
