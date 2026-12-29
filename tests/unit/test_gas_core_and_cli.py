"""Tests unitarios deterministas (0 EUR) para Gas Natural (RL1/RL2/RL3, TUR, CLI, TUI, MCP)."""

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from textual.widgets import DataTable, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_cli.tui import PesetaApp
from peseta_core.data import load_curated_gas_tariffs
from peseta_core.fiscal import round_eur
from peseta_core.gas import (
    GasConsumptionInput,
    GasError,
    GasSimulationOutput,
    GasTariff,
    compare_gas_tariffs,
    infer_gas_toll,
    normalize_gas_toll,
    simulate_gas_bill,
)
from peseta_core.models import McpToolResponse
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("toll", "kwh", "start_d", "end_d"),
    [
        ("RL1", Decimal("240.00"), date(2025, 1, 1), date(2025, 1, 31)),
        ("RL2", Decimal("1850.00"), date(2025, 2, 1), date(2025, 3, 2)),
        ("RL3", Decimal("4200.00"), date(2025, 4, 1), date(2025, 5, 31)),
    ],
)
def test_gas_bill_exact_cent_rl1_rl2_rl3(
    toll: str,
    kwh: Decimal,
    start_d: date,
    end_d: date,
) -> None:
    """Cuadre exacto al céntimo en peajes RL.1, RL.2 y RL.3 con orden legal de facturación."""
    tariffs = load_curated_gas_tariffs()
    tur = next(t for t in tariffs if t.toll == toll and t.tariff_type == "TUR")
    assert tur.fixed_eur_month is not None

    sim = simulate_gas_bill(
        tariff=tur,
        start_date=start_d,
        end_date=end_d,
        consumption_kwh=kwh,
        territory="PENINSULA_BALEARES",
    )

    days = (end_d - start_d).days + 1
    expected_fixed = round_eur(tur.fixed_eur_month * Decimal("12") * Decimal(days) / Decimal("365"))
    expected_var = round_eur(kwh * tur.variable_eur_kwh)
    expected_ieh = round_eur(kwh * Decimal("0.00234"))
    expected_rental = round_eur(Decimal(days) * Decimal("0.025000"))
    expected_vat = round_eur(
        (expected_fixed + expected_var + expected_ieh) * Decimal("0.21")
        + expected_rental * Decimal("0.21")
    )
    expected_total = expected_fixed + expected_var + expected_ieh + expected_rental + expected_vat

    assert sim.fixed_eur == expected_fixed
    assert sim.variable_eur == expected_var
    assert sim.ieh_eur == expected_ieh
    assert sim.meter_rental_eur == expected_rental
    assert sim.vat_eur == expected_vat
    assert sim.total_eur == expected_total


def test_gas_m3_conversion_with_default_and_custom_pcs() -> None:
    """Convierte m3 a kWh usando PCS por defecto (11,70) o PCS personalizado."""
    default_in = GasConsumptionInput(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        consumption_m3=Decimal("100"),
    )
    assert default_in.resolved_kwh == Decimal("1170.00")

    custom_in = GasConsumptionInput(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        consumption_m3=Decimal("100"),
        pcs_kwh_per_m3=Decimal("11.85"),
    )
    assert custom_in.resolved_kwh == Decimal("1185.00")

    with pytest.raises(ValueError, match="no ambos"):
        GasConsumptionInput(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 31),
            consumption_kwh=Decimal("100"),
            consumption_m3=Decimal("10"),
        )

    with pytest.raises(GasError):
        normalize_gas_toll("RL9")


def test_gas_vat_transitions_and_leap_year_2024() -> None:
    """Una factura continua Dic 2023 -> Abr 2024 divide IVA 5% -> 10% -> 21% con 366d en 2024."""
    tariff = GasTariff(
        offer_id="test-tur-rl2",
        marketer="Test COR",
        tariff_name="TUR.2 Test",
        tariff_type="TUR",
        toll="RL2",
        fixed_eur_month=Decimal("9.52"),
        variable_eur_kwh=Decimal("0.0500"),
    )
    sim = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2023, 12, 20),
        end_date=date(2024, 4, 10),
        consumption_kwh=Decimal("2240.00"),
        territory="PENINSULA_BALEARES",
    )
    assert len(sim.subperiods) == 3
    sub1, sub2, sub3 = sim.subperiods

    assert (sub1.start_date, sub1.end_date, sub1.days_in_year, sub1.vat_rate) == (
        date(2023, 12, 20),
        date(2023, 12, 31),
        365,
        Decimal("0.05"),
    )
    assert (sub2.start_date, sub2.end_date, sub2.days_in_year, sub2.vat_rate) == (
        date(2024, 1, 1),
        date(2024, 3, 31),
        366,
        Decimal("0.10"),
    )
    assert (sub3.start_date, sub3.end_date, sub3.days_in_year, sub3.vat_rate) == (
        date(2024, 4, 1),
        date(2024, 4, 10),
        366,
        Decimal("0.21"),
    )
    assert sum((s.subtotal_eur for s in sim.subperiods), Decimal("0")) == sim.total_eur


def test_gas_ieh_peninsula_vs_canarias_and_ceuta() -> None:
    """IEH aplica en Península/Baleares y es 0,00 EUR en Canarias/Ceuta/Melilla."""
    tariff = GasTariff(
        offer_id="test-rl1",
        marketer="Test",
        tariff_name="Test RL.1",
        tariff_type="TUR",
        toll="RL1",
        fixed_eur_day=Decimal("0.20"),
        variable_eur_kwh=Decimal("0.0500"),
    )
    pen = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 30),
        consumption_kwh=Decimal("500.00"),
        territory="PENINSULA_BALEARES",
    )
    can = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 30),
        consumption_kwh=Decimal("500.00"),
        territory="CANARIAS",
    )
    ceu = simulate_gas_bill(
        tariff=tariff,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 30),
        consumption_kwh=Decimal("500.00"),
        territory="CEUTA",
    )

    assert pen.ieh_eur == Decimal("1.17")
    assert can.ieh_eur == Decimal("0.00")
    assert can.vat_eur == Decimal("0.05")  # 7% IGIC solo sobre alquiler (0.75 EUR)
    assert ceu.ieh_eur == Decimal("0.00")
    assert ceu.vat_eur > Decimal("0.00")


def test_gas_toll_inference_and_mismatch_warning() -> None:
    """Detecta peaje mal asignado y avisa explícitamente al comparar."""
    assert normalize_gas_toll("rl.2") == "RL2"
    assert infer_gas_toll(Decimal("3500")) == ("RL1", None)
    assert infer_gas_toll(Decimal("11000")) == ("RL2", None)
    assert infer_gas_toll(Decimal("25000")) == ("RL3", None)
    toll_over, warn_over = infer_gas_toll(Decimal("60000"))
    assert toll_over == "RL3"
    assert warn_over is not None

    tariffs = load_curated_gas_tariffs()
    consumption = GasConsumptionInput(
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        consumption_kwh=Decimal("11000.00"),
        current_toll="RL1",
    )
    output, _ = compare_gas_tariffs(
        consumption=consumption,
        tariffs=tariffs,
        input_mode="kwh",
        source="unit-test",
    )
    assert output.current_toll == "RL1"
    assert output.inferred_toll == "RL2"
    assert output.toll_mismatch is True
    assert any("peaje RL mal asignado" in w for w in output.warnings)


def test_cli_gas_simulate_demo_and_m3() -> None:
    """peseta gas simulate --demo --json, salida humana y modo --m3 funcionan sin errores."""
    runner = CliRunner()

    res_json = runner.invoke(app, ["gas", "simulate", "--demo", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert_no_pii(res_json.stdout, context="CLI gas --demo --json")

    parsed = GasSimulationOutput.model_validate_json(res_json.stdout)
    assert parsed.input_mode == "demo"
    assert parsed.current_toll == "RL2"
    assert parsed.best_offer is not None
    assert parsed.best_offer.offer_id == "tur-rl2"
    assert parsed.best_offer.savings_annual_eur > Decimal("0")

    res_human = runner.invoke(app, ["gas", "simulate", "--demo"])
    assert res_human.exit_code == 0, res_human.output
    assert "TUR.2 Gas Natural" in res_human.stdout
    assert "IEH=" in res_human.stdout

    res_m3 = runner.invoke(
        app,
        ["gas", "simulate", "--m3", "120", "--days", "60", "--cp", "28013", "--json"],
    )
    assert res_m3.exit_code == 0, res_m3.output
    parsed_m3 = GasSimulationOutput.model_validate_json(res_m3.stdout)
    assert parsed_m3.input_mode == "m3"
    assert parsed_m3.total_kwh == Decimal("1404.00")
    assert parsed_m3.current_toll == "RL2"


def test_tui_demo_navigates_four_tabs_including_gas() -> None:
    """Textual app.run_test() navega 1 -> 2 -> 3 -> 4 y renderiza Gas Natural con IEH."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True, initial_tab="tab-electricity")
        async with tui.run_test(size=(135, 45)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-electricity"

            await pilot.press("2")
            await pilot.pause()
            assert tabs.active == "tab-fuel"

            await pilot.press("6")
            await pilot.pause()
            assert tabs.active == "tab-insurance"

            await pilot.press("4")
            await pilot.pause()
            assert tabs.active == "tab-gas"

            gas_table = tui.query_one("#gas-table", DataTable)
            assert gas_table.row_count == 7

            kpi_toll = str(tui.query_one("#gas-kpi-toll", Static).render())
            assert "RL2" in kpi_toll

            breakdown = str(tui.query_one("#gas-fiscal-breakdown", Static).render())
            assert "IEH" in breakdown

            await pilot.press("r")
            await pilot.pause()
            breakdown_det = str(tui.query_one("#gas-fiscal-breakdown", Static).render())
            assert "Subperiodos fiscales de gas" in breakdown_det

            await pilot.press("q")

    asyncio.run(_exercise())


def test_mcp_simulate_gas_tur_contract_and_no_pii() -> None:
    """El servidor MCP registra las 4 tools y simulate_gas_tur cumple McpToolResponse sin PII."""

    async def _exercise() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert {
            "simulate_electricity_20td",
            "optimize_fuel_route",
            "audit_insurance_policies",
            "simulate_gas_tur",
        }.issubset(names)

        res = await server.call_tool("simulate_gas_tur", {"demo": True})
        assert not res.is_error
        payload = res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(payload, context="MCP gas tool")

        env = McpToolResponse[GasSimulationOutput].model_validate_json(payload)
        assert env.taxes_included is True
        assert env.degraded_mode is False
        assert env.data.current_toll == "RL2"
        assert env.data.best_offer is not None
        assert env.data.best_offer.offer_id == "tur-rl2"

    asyncio.run(_exercise())
