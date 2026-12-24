"""Tests unitarios de Fase 4 v0.7.2: calculadora de franquicia y todo riesgo vs terceros."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.server import (
    analyze_insurance_deductible as mcp_deductible,
)
from peseta_cli.mcp.server import (
    create_mcp_server,
)
from peseta_core.insurance import (
    InsuranceDeductibleAnalysisResult,
    InsuranceError,
    analyze_insurance_deductible,
)
from peseta_core.privacy import assert_no_pii


def test_deductible_demo_break_even_scenarios_and_value_alert() -> None:
    res = analyze_insurance_deductible(
        comprehensive_premium_eur=Decimal("820"),
        deductible_premium_eur=Decimal("490"),
        deductible_amount_eur=Decimal("300"),
        third_party_premium_eur=Decimal("260"),
        vehicle_market_value_eur=Decimal("5500"),
        input_mode="demo",
    )
    assert res.annual_savings_deductible_vs_comprehensive_eur == Decimal("330.00")
    assert res.annual_savings_third_party_vs_comprehensive_eur == Decimal("560.00")
    assert res.annual_savings_third_party_vs_deductible_eur == Decimal("230.00")
    assert res.break_even_years_no_claim == Decimal("0.91")
    assert res.break_even_months_no_claim == 11
    assert res.max_claims_5y_before_loss == Decimal("5.50")
    assert res.comprehensive_pct_of_value == Decimal("14.9")
    assert res.high_premium_to_value_alert is True
    assert len(res.scenarios) == 9

    y1_c0 = next(s for s in res.scenarios if s.horizon_years == 1 and s.at_fault_claims == 0)
    assert y1_c0.deductible_savings_vs_comprehensive_eur == Decimal("330.00")
    assert y1_c0.cheaper_comprehensive_option == "franquicia"

    y1_c2 = next(s for s in res.scenarios if s.horizon_years == 1 and s.at_fault_claims == 2)
    assert y1_c2.deductible_total_eur == Decimal("1090.00")
    assert y1_c2.cheaper_comprehensive_option == "todo_riesgo"

    y5_c2 = next(s for s in res.scenarios if s.horizon_years == 5 and s.at_fault_claims == 2)
    assert y5_c2.deductible_savings_vs_comprehensive_eur == Decimal("1050.00")
    assert y5_c2.cheaper_comprehensive_option == "franquicia"


def test_deductible_edge_cases_and_validation() -> None:
    # Prima con franquicia >= todo riesgo -> sin break-even + aviso.
    no_sav = analyze_insurance_deductible(
        comprehensive_premium_eur=Decimal("500"),
        deductible_premium_eur=Decimal("520"),
        deductible_amount_eur=Decimal("300"),
        vehicle_market_value_eur=Decimal("18000"),
    )
    assert no_sav.break_even_years_no_claim is None
    assert no_sav.high_premium_to_value_alert is False
    assert any("no ofrece ahorro" in w for w in no_sav.warnings)

    for bad_kwargs in (
        {
            "comprehensive_premium_eur": Decimal("0"),
            "deductible_premium_eur": Decimal("400"),
            "deductible_amount_eur": Decimal("300"),
        },
        {
            "comprehensive_premium_eur": Decimal("700"),
            "deductible_premium_eur": Decimal("-1"),
            "deductible_amount_eur": Decimal("300"),
        },
        {
            "comprehensive_premium_eur": Decimal("700"),
            "deductible_premium_eur": Decimal("400"),
            "deductible_amount_eur": Decimal("0"),
        },
        {
            "comprehensive_premium_eur": Decimal("700"),
            "deductible_premium_eur": Decimal("400"),
            "deductible_amount_eur": Decimal("300"),
            "vehicle_market_value_eur": Decimal("-100"),
        },
    ):
        with pytest.raises(InsuranceError):
            analyze_insurance_deductible(**bad_kwargs)


def test_deductible_cli_and_mcp_19_tools_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    runner = CliRunner()

    r_json = runner.invoke(app, ["seguros", "franquicia", "--demo", "--json"])
    assert r_json.exit_code == 0, r_json.output
    parsed = InsuranceDeductibleAnalysisResult.model_validate_json(r_json.output)
    assert parsed.high_premium_to_value_alert is True
    assert_no_pii(r_json.output, context="seguros franquicia demo json")

    r_hum = runner.invoke(app, ["seguros", "franquicia", "--demo"])
    assert r_hum.exit_code == 0, r_hum.output
    assert "\x1b[" not in r_hum.output
    assert "…" not in r_hum.output
    assert max(len(line) for line in r_hum.output.splitlines()) <= 80
    assert "Equilibrio:" in r_hum.output

    # Faltan argumentos -> exit 2
    assert runner.invoke(app, ["seguros", "franquicia", "--json"]).exit_code == 2
    # No regresión de seguros --demo y seguros --help
    assert runner.invoke(app, ["seguros", "--demo", "--json"]).exit_code == 0
    assert "franquicia" in runner.invoke(app, ["seguros", "--help"]).output

    # MCP needs_input / compact / full / anotaciones y presupuesto tools/list.
    ni = mcp_deductible()
    assert ni["status"] == "needs_input"
    assert ni["data"]["next_call_hint"]["tool"] == "analyze_insurance_deductible"

    comp = mcp_deductible(demo=True, detail_level="compact")
    full = mcp_deductible(demo=True, detail_level="full")
    assert comp["status"] == "ok"
    assert len(json.dumps(comp)) <= len(json.dumps(full))
    assert "Franquicia 300 EUR" in comp["agent_summary"]

    async def _check_mcp() -> tuple[int, int, bool]:
        srv = create_mcp_server()
        tools = await srv.list_tools()
        payload = json.dumps(
            [t.to_mcp_tool().model_dump(mode="json", exclude_none=True) for t in tools],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        ded_tool = next(t for t in tools if t.name == "analyze_insurance_deductible")
        ann = ded_tool.annotations
        ok_ann = bool(ann and ann.read_only_hint is True and ann.open_world_hint is False)
        return len(tools), len(payload.encode("utf-8")), ok_ann

    count, n_bytes, ok_ann = asyncio.run(_check_mcp())
    assert count == 19
    assert n_bytes <= 19_500
    assert ok_ann is True
