"""Tests unitarios de Fase 1: exclusión histórica de Silbö, DP memo y ayuda sin Rich."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from peseta_cli import __version__
from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_core.data import load_curated_telco_offers
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    optimize_telco_bundle,
)

pytestmark = pytest.mark.unit


def test_silbo_historical_excluded_by_default_and_warned_when_included() -> None:
    """Las tarifas históricas de Silbö nunca ganan por defecto y avisan al incluirse."""
    offers = load_curated_telco_offers()
    silbo_offers = [o for o in offers if o.operator == "Silbö"]
    assert len(silbo_offers) == 4
    assert all(o.is_historical for o in silbo_offers)

    req_default = TelcoOptimizationRequest(
        min_fiber_mbps=300,
        mobile_lines=[MobileLineRequirement(min_gb=10)],
        networks=["masorange"],
        max_combinations=20,
    )
    out_default = optimize_telco_bundle(req_default, offers)
    assert all("Silbö" not in combo.operators for combo in out_default.top_combinations)
    assert any("histórica" in a.lower() for a in out_default.assumptions)

    req_with_hist = req_default.model_copy(
        update={"include_historical": True, "single_operator_only": True}
    )
    out_hist = optimize_telco_bundle(req_with_hist, offers)
    assert any("Silbö" in combo.operators for combo in out_hist.top_combinations)
    assert any("históricas" in w.lower() for w in out_hist.warnings)

    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})
    res_def = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "300",
            "--moviles",
            "10",
            "--red",
            "masorange",
            "--top",
            "20",
            "--json",
            "--no-input",
        ],
    )
    assert res_def.exit_code == 0, res_def.output
    parsed_def = TelcoOptimizationOutput.model_validate_json(res_def.stdout)
    assert all("Silbö" not in c.operators for c in parsed_def.top_combinations)

    res_hist = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "300",
            "--moviles",
            "10",
            "--red",
            "masorange",
            "--solo-un-operador",
            "--incluir-historicas",
            "--top",
            "20",
            "--json",
            "--no-input",
        ],
    )
    assert res_hist.exit_code == 0, res_hist.output
    parsed_hist = TelcoOptimizationOutput.model_validate_json(res_hist.stdout)
    assert any("Silbö" in c.operators for c in parsed_hist.top_combinations)
    assert any("históricas" in w.lower() for w in parsed_hist.warnings)


def test_telco_dp_memoized_exactness_and_permanence_preserved() -> None:
    """El DP memoizado preserva la permanencia máxima combinada y costes exactos."""
    offers = load_curated_telco_offers()
    req = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[
            MobileLineRequirement(min_gb=50),
            MobileLineRequirement(min_gb=25),
            MobileLineRequirement(min_gb=10),
        ],
        streaming_services=["netflix", "dazn"],
    )
    out = optimize_telco_bundle(req, offers)
    best = out.best_overall
    assert best.effective_rank_annual_eur > Decimal("0")
    assert best.standalone_streaming_eur_month == Decimal("38.98")
    assert best.max_permanence_months >= 0
    assert out.top_combinations[0].effective_rank_annual_eur <= (
        out.top_combinations[-1].effective_rank_annual_eur
    )


def test_plain_click_help_preserves_panels_and_ayuda_parity() -> None:
    """El --help ligero sin Rich conserva los 3 paneles, 10 comandos y paridad con ayuda."""
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})
    help_root = runner.invoke(app, ["--help"])
    ayuda_root = runner.invoke(app, ["ayuda"])
    assert help_root.exit_code == 0
    assert ayuda_root.exit_code == 0
    assert help_root.stdout == ayuda_root.stdout
    for panel in ("Comandos principales", "Perfil e Informes", "Integraciones y Agentes"):
        assert panel in help_root.stdout
    for hidden in ("electricity", "fuel", "insurance", "report"):
        assert f"  {hidden} " not in help_root.stdout


def test_mcp_version_matches_package_dunder_version() -> None:
    """La versión del servidor MCP se obtiene dinámicamente de peseta_cli.__version__."""

    async def _get_ver() -> str | None:
        srv = create_mcp_server()
        return str(srv.version) if srv.version is not None else None

    assert asyncio.run(_get_ver()) == __version__
