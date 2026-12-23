"""Tests anti-drift de JSON Schemas en docs/schemas/ y contratos CLI --json / MCP / UX."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from scripts.export_schemas import SCHEMA_SPECS, SCHEMAS_DIR, build_schema_document
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


def test_exported_json_schemas_have_zero_drift() -> None:
    """Los esquemas en docs/schemas/ coinciden byte a byte con los modelos Pydantic actuales."""
    for filename, model in SCHEMA_SPECS:
        schema_path = SCHEMAS_DIR / filename
        assert schema_path.is_file(), f"Falta esquema versionado: {schema_path}"
        expected = json.dumps(
            build_schema_document(model), indent=2, ensure_ascii=False, sort_keys=True
        )
        assert schema_path.read_text(encoding="utf-8") == f"{expected}\n", filename


def _load_schema(filename: str) -> dict[str, Any]:
    return json.loads((SCHEMAS_DIR / filename).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("args", "schema_name"),
    [
        (["electricity", "simulate", "--demo", "--json"], "electricity.schema.json"),
        (["gas", "simulate", "--demo", "--json"], "gas.schema.json"),
        (["fuel", "optimize", "--demo", "--json"], "fuel.schema.json"),
        (["ruta", "--ev", "--demo", "--json"], "ev_route.schema.json"),
        (["telco", "--demo", "--json"], "telco.schema.json"),
        (["insurance", "audit", "--demo", "--json"], "insurance.schema.json"),
        (["seguros", "comparar", "--demo", "--json"], "insurance_renewal.schema.json"),
        (["seguros", "baja", "--vencimiento", "2027-06-30", "--json"], "cancellation.schema.json"),
        (["informe", "--demo", "--json"], "report.schema.json"),
    ],
)
def test_cli_demo_json_outputs_validate_against_versioned_schemas(
    args: list[str], schema_name: str
) -> None:
    """Todas las salidas --demo --json del CLI validan contra docs/schemas/*.json sin PII."""
    runner = CliRunner()
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    assert_no_pii(res.output, context=f"cli:{' '.join(args)}")

    payload = json.loads(res.output)
    schema = _load_schema(schema_name)
    jsonschema.validate(instance=payload, schema=schema)


def test_mcp_tool_responses_validate_against_mcp_and_vertical_schemas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Las tools MCP validan frente a mcp.schema.json y su esquema vertical correspondiente."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "schemas_mcp.db"))
    mcp_schema = _load_schema("mcp.schema.json")
    tool_vertical_schemas = (
        ("simulate_electricity_20td", "electricity.schema.json"),
        ("simulate_gas_tur", "gas.schema.json"),
        ("optimize_fuel_route", "fuel.schema.json"),
        ("optimize_ev_route", "ev_route.schema.json"),
        ("optimize_telco_bundle", "telco.schema.json"),
        ("audit_insurance_policies", "insurance.schema.json"),
        ("compare_insurance_renewals", "insurance_renewal.schema.json"),
        ("generate_cancellation_letter", "cancellation.schema.json"),
        ("generate_executive_report", "report.schema.json"),
    )

    async def _exercise() -> None:
        server = create_mcp_server()
        for tool_name, vertical_schema_file in tool_vertical_schemas:
            result = await server.call_tool(tool_name, {"demo": True})
            assert not result.is_error
            raw_json = result.content[0].text  # type: ignore[union-attr]
            assert_no_pii(raw_json, context=f"schema-check:{tool_name}")
            envelope = json.loads(raw_json)
            jsonschema.validate(instance=envelope, schema=mcp_schema)
            jsonschema.validate(
                instance=envelope["data"], schema=_load_schema(vertical_schema_file)
            )

        prof_res = await server.call_tool("get_user_profile", {})
        assert not prof_res.is_error
        prof_raw = prof_res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(prof_raw, context="schema-check:get_user_profile")
        prof_env = json.loads(prof_raw)
        jsonschema.validate(instance=prof_env, schema=mcp_schema)
        jsonschema.validate(instance=prof_env["data"], schema=_load_schema("profile.schema.json"))

    asyncio.run(_exercise())


def test_cli_spanish_help_preserves_extra_tag_and_consistent_exit_codes(tmp_path: Path) -> None:
    """--help conserva literalmente 'peseta[ai]' y códigos de salida 0/1/2 son coherentes."""
    runner = CliRunner()

    help_root = runner.invoke(app, ["--help"])
    assert help_root.exit_code == 0
    expected_cmds = (
        "luz",
        "gas",
        "ruta",
        "seguros",
        "perfil",
        "informe",
        "mcp",
        "describe",
        "ayuda",
    )
    for cmd_name in expected_cmds:
        assert cmd_name in help_root.output
    for hidden_legacy in ("electricity", "fuel", "insurance", "report"):
        assert f" {hidden_legacy} " not in help_root.output

    help_elec = runner.invoke(app, ["electricity", "simulate", "--help"])
    assert help_elec.exit_code == 0
    assert "peseta[ai]" in help_elec.output

    bad_arg = runner.invoke(app, ["electricity", "simulate", "--unknown-flag"])
    assert bad_arg.exit_code == 2

    missing_file = runner.invoke(
        app,
        ["electricity", "simulate", "--datadis-hourly", str(tmp_path / "nope.csv")],
    )
    assert missing_file.exit_code != 0
    assert "Traceback" not in missing_file.output

    domain_err = runner.invoke(app, ["gas", "simulate", "--kwh", "-10"])
    assert domain_err.exit_code in (1, 2)
    assert "Traceback" not in domain_err.output
