"""Tests unitarios de Fase 1 v0.7.2: comparador anual de sistemas de calefacción."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.server import compare_heating_systems as mcp_compare_heating
from peseta_cli.services.gas import run_heating_comparison
from peseta_core.data import load_curated_catalog, load_curated_gas_catalog
from peseta_core.gas import (
    CTE_HEATING_INTENSITY_KWH_M2_YEAR,
    DEFAULT_SCOP_BY_ZONE,
    HeatingComparisonOutput,
    HeatingError,
    compare_heating_systems,
    estimate_cte_thermal_demand_kwh,
    normalize_climate_zone,
    normalize_heating_system,
    normalize_insulation_level,
)
from peseta_core.privacy import assert_no_pii


def test_heating_normalizers_and_cte_demand() -> None:
    assert normalize_climate_zone(" d ") == "D"
    assert normalize_insulation_level("Bajo") == "malo"
    assert normalize_insulation_level("Normal") == "medio"
    assert normalize_insulation_level("Eficiente") == "bueno"
    assert normalize_heating_system("Gasóleo C") == "gasoleo"
    assert normalize_heating_system("bomba de calor") == "aerotermia"
    assert normalize_heating_system("splits inverter") == "aire_aire"
    assert normalize_heating_system("aire-aire") == "aire_aire"
    assert normalize_heating_system("Radiadores") == "electrico"
    assert normalize_heating_system("gas natural") == "gas"

    for bad_fn, bad_val in (
        (normalize_climate_zone, "Z"),
        (normalize_insulation_level, "extremo"),
        (normalize_heating_system, "lena"),
    ):
        with pytest.raises(HeatingError):
            bad_fn(bad_val)

    for zone, table in CTE_HEATING_INTENSITY_KWH_M2_YEAR.items():
        assert table["malo"] > table["medio"] > table["bueno"]
        assert estimate_cte_thermal_demand_kwh(Decimal("100"), zone, "medio") == (
            table["medio"] * Decimal("100")
        ).quantize(Decimal("0.01"))
        assert Decimal("2.5") <= DEFAULT_SCOP_BY_ZONE[zone] <= Decimal("4.5")

    with pytest.raises(HeatingError):
        estimate_cte_thermal_demand_kwh(Decimal("0"), "D", "medio")


def test_compare_heating_four_systems_payback_and_offpeak_storage() -> None:
    gas_cat = load_curated_gas_catalog()
    elec_cat = load_curated_catalog()

    out = compare_heating_systems(
        gas_tariffs=gas_cat.tariffs,
        electricity_tariffs=elec_cat.tariffs,
        surface_m2=Decimal("90"),
        climate_zone="D",
        insulation="medio",
        postal_code="34001",
        current_system="gasoleo",
        switch_cost_eur=Decimal("8500"),
    )
    assert out.demand_source == "estimated_cte"
    assert out.thermal_demand_kwh == Decimal("7380.00")
    assert len(out.systems) == 5
    assert [s.rank for s in out.systems] == [1, 2, 3, 4, 5]
    assert {s.system_id for s in out.systems} == {
        "gas",
        "aerotermia",
        "aire_aire",
        "electrico",
        "gasoleo",
    }
    for row in out.systems:
        assert row.energy_annual_eur + row.fixed_annual_eur + row.taxes_annual_eur == (
            row.total_annual_eur
        )
    assert out.payback is not None
    assert out.payback.current_system == "gasoleo"
    assert out.payback.annual_savings_eur > Decimal("0")
    assert out.payback.payback_years is not None and out.payback.payback_years > Decimal("0")
    assert any("orientativo de gasóleo C" in a for a in out.assumptions)

    # Acumuladores valle P3 abaratan o igualan radiadores directos, y precio gasóleo editable.
    out_direct = compare_heating_systems(
        gas_tariffs=gas_cat.tariffs,
        electricity_tariffs=elec_cat.tariffs,
        thermal_demand_kwh=Decimal("8000"),
        climate_zone="C",
        heating_oil_price_eur_l=Decimal("1.50"),
        electric_offpeak_storage=False,
    )
    out_storage = compare_heating_systems(
        gas_tariffs=gas_cat.tariffs,
        electricity_tariffs=elec_cat.tariffs,
        thermal_demand_kwh=Decimal("8000"),
        climate_zone="C",
        heating_oil_price_eur_l=Decimal("1.50"),
        electric_offpeak_storage=True,
    )
    e_direct = next(s for s in out_direct.systems if s.system_id == "electrico")
    e_storage = next(s for s in out_storage.systems if s.system_id == "electrico")
    assert e_storage.total_annual_eur <= e_direct.total_annual_eur
    assert not any("orientativo de gasóleo C" in a for a in out_direct.assumptions)

    # Validaciones estrictas.
    with pytest.raises(HeatingError):
        compare_heating_systems(gas_tariffs=gas_cat.tariffs, electricity_tariffs=elec_cat.tariffs)
    with pytest.raises(HeatingError):
        compare_heating_systems(
            gas_tariffs=gas_cat.tariffs,
            electricity_tariffs=elec_cat.tariffs,
            thermal_demand_kwh=Decimal("5000"),
            scop=Decimal("9"),
        )


def test_heating_cli_json_human_a11y_and_gas_non_regression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    runner = CliRunner()

    # Subcomando calefaccion --demo --json
    r_json = runner.invoke(app, ["gas", "calefaccion", "--demo", "--json"])
    assert r_json.exit_code == 0, r_json.output
    parsed = HeatingComparisonOutput.model_validate_json(r_json.output)
    assert len(parsed.systems) == 5
    assert parsed.payback is not None
    assert_no_pii(r_json.output, context="gas calefaccion demo json")

    # Salida Rich 80 cols sin ANSI ni elipsis
    r_hum = runner.invoke(app, ["gas", "calefaccion", "--demo"])
    assert r_hum.exit_code == 0, r_hum.output
    assert "\x1b[" not in r_hum.output
    assert "…" not in r_hum.output
    assert max(len(line) for line in r_hum.output.splitlines()) <= 80
    assert "Payback:" in r_hum.output

    # Sin parámetros -> exit 2 limpio
    r_err = runner.invoke(app, ["gas", "calefaccion", "--offline", "--json"])
    assert r_err.exit_code == 2

    # No regresión de peseta gas --demo
    r_gas = runner.invoke(app, ["gas", "--demo", "--json"])
    assert r_gas.exit_code == 0, r_gas.output
    assert "TUR" in json.dumps(json.loads(r_gas.output))


def test_heating_service_offline_and_mcp_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    # MCP needs_input si faltan demanda y m2.
    ni = mcp_compare_heating()
    assert ni["status"] == "needs_input"
    assert ni["data"]["next_call_hint"]["tool"] == "compare_heating_systems"

    # MCP compact & full
    comp = mcp_compare_heating(demo=True, detail_level="compact")
    full = mcp_compare_heating(demo=True, detail_level="full")
    assert comp["status"] == "ok"
    assert len(comp["data"]["systems"]) == 5
    assert len(json.dumps(comp)) <= len(json.dumps(full))
    assert "Calefacción" in comp["agent_summary"]

    # Territorio Canarias (IGIC) vía servicio offline
    can_out = run_heating_comparison(
        surface_m2=Decimal("80"),
        climate_zone="A",
        postal_code="35001",
        offline=True,
    )
    assert can_out.territory == "CANARIAS"
    assert len(can_out.systems) == 5
