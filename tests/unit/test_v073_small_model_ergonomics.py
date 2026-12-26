"""Tests de regresión y ergonomía para modelos pequeños/abiertos (v0.7.3)."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from peseta_cli import _is_fast_describe_index_argv
from peseta_cli.cli import app
from peseta_cli.describe_cmd import build_describe_index_json_fast
from peseta_cli.mcp.compact import compact_json_schema
from peseta_cli.mcp.normalize import normalize_bool, normalize_brand_discounts, normalize_territory
from peseta_cli.mcp.server import (
    _sanitize_maps_place_label,
    create_mcp_server,
)
from peseta_core.fuel.models import normalize_fuel_type
from peseta_core.gas.heating import normalize_heating_system, normalize_insulation_level
from peseta_core.privacy import assert_no_pii

runner = CliRunner()


def test_open_weight_mcp_schema_compatibility() -> None:
    """19 tools MCP con esquemas planos, escalares, sin $defs/$ref/anyOf y <= 18.700 B."""

    async def _check() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        assert len(tools) == 19
        raw_tools: list[dict[str, object]] = []
        for tool in tools:
            wire = tool.to_mcp_tool().model_dump(by_alias=True, exclude_none=True)
            raw_tools.append(wire)
            sch = wire.get("inputSchema", {})
            assert isinstance(sch, dict)
            sch_txt = json.dumps(sch, ensure_ascii=False)
            for forbidden in ("$defs", "$ref", "anyOf", "oneOf", "allOf"):
                assert forbidden not in sch_txt, f"{tool.name} contiene {forbidden}"
            props = sch.get("properties", {})
            assert isinstance(props, dict)
            for p_name, p_spec in props.items():
                assert isinstance(p_spec, dict)
                if "type" in p_spec:
                    assert isinstance(p_spec["type"], str), f"{tool.name}.{p_name} usa type lista"
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": 2, "result": {"tools": raw_tools}},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        assert len(payload) <= 18_700, f"tools/list demasiado grande: {len(payload)} B"
        assert server.instructions
        assert_no_pii(server.instructions, context="mcp instructions v073")

    asyncio.run(_check())


def test_compact_json_schema_scalar_mode_preserves_default_compat() -> None:
    schema = {
        "$defs": {"Foo": {"type": "object"}},
        "type": "object",
        "properties": {
            "count": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
            "tags": {
                "anyOf": [
                    {"type": "array", "items": {"type": "string"}},
                    {"type": "null"},
                ]
            },
        },
    }
    compat = compact_json_schema(schema)
    assert compat["properties"]["count"]["type"] == ["integer", "null"]
    scalar = compact_json_schema(schema, open_weight_scalar_types=True)
    assert "$defs" not in scalar
    assert scalar["properties"]["count"]["type"] == "integer"
    assert scalar["properties"]["tags"]["type"] == "array"


@pytest.mark.parametrize(
    "args",
    [
        ["gas", "calefaccion", "--demo", "--json", "--no-input"],
        ["--json", "--no-input", "gas", "calefaccion", "--demo"],
        ["gas", "--json", "--no-input", "calefaccion", "--demo"],
        ["seguros", "franquicia", "--demo", "--json", "--no-input"],
        ["--json", "--no-input", "seguros", "franquicia", "--demo"],
        ["seguros", "--json", "--no-input", "franquicia", "--demo"],
        ["ruta", "cerca", "--demo", "--json", "--no-input"],
        ["--json", "--no-input", "ruta", "cerca", "--demo"],
        ["ruta", "--json", "--no-input", "cerca", "--demo"],
        ["hipoteca", "amortizar", "--demo", "--json", "--no-input"],
        ["--json", "--no-input", "hipoteca", "amortizar", "--demo"],
        ["hipoteca", "--json", "--no-input", "amortizar", "--demo"],
        ["perfil", "mostrar", "--json", "--no-input"],
        ["--json", "--no-input", "perfil", "mostrar"],
        ["perfil", "--json", "--no-input", "mostrar"],
    ],
)
def test_cli_global_json_and_no_input_all_positions(
    args: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    res = runner.invoke(app, args)
    assert res.exit_code == 0, f"args={args} stderr={res.stderr} stdout={res.stdout[:200]}"
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, dict)
    # Nunca debe interpretarse 'cerca' como una ciudad origen.
    if "cerca" in args:
        assert "stops" in parsed


def test_cli_spanish_decimals_thousands_and_fuel_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    assert normalize_fuel_type("sin plomo 95") == "G95E5"
    assert normalize_fuel_type("gasolina") == "G95E5"
    assert normalize_fuel_type("gasoil") == "GOA"
    assert normalize_fuel_type("sin plomo 98") == "G98E5"
    assert normalize_insulation_level("medium") == "medio"
    assert normalize_heating_system("heating_oil") == "gasoleo"
    assert normalize_heating_system("heat_pump") == "aerotermia"

    r_gas = runner.invoke(
        app,
        ["gas", "--kwh", "450", "--dias", "60", "--importe-actual", "50,25", "--offline", "--json"],
    )
    assert r_gas.exit_code == 0, r_gas.output
    gas_doc = json.loads(r_gas.stdout)
    assert Decimal(str(gas_doc["baseline_total_eur"])) == Decimal("50.25")

    r_hip = runner.invoke(
        app,
        [
            "hipoteca",
            "amortizar",
            "--capital",
            "180.000",
            "--plazo-meses",
            "240",
            "--tin",
            "3,2",
            "--importe",
            "15.000",
            "--json",
        ],
    )
    assert r_hip.exit_code == 0, r_hip.output
    hip_doc = json.loads(r_hip.stdout)
    assert Decimal(str(hip_doc["capital_pendiente_eur"])) == Decimal("180000")
    assert Decimal(str(hip_doc["importe_amortizar_eur"])) == Decimal("15000")
    assert Decimal(str(hip_doc["tin_pct"])) == Decimal("3.2")

    # El separador de líneas móviles "50,25" debe seguir tratándose como dos líneas distintas.
    r_telco = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25",
            "--sin-fijo",
            "--importe-actual",
            "78,5",
            "--offline",
            "--json",
        ],
    )
    assert r_telco.exit_code == 0, r_telco.output
    telco_doc = json.loads(r_telco.stdout)
    assert [line["min_gb"] for line in telco_doc["request"]["mobile_lines"]] == [50, 25]


def test_cli_error_suggestions_and_ready_retry_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    r_anos = runner.invoke(
        app,
        ["hipoteca", "amortizar", "--capital", "150000", "--anos", "20", "--json"],
    )
    assert r_anos.exit_code == 2
    err_anos = json.loads(r_anos.output)["error"]
    assert "--plazo-meses" in err_anos["hint"]
    assert "--tin" not in err_anos["hint"]
    assert "--plazo-meses" in err_anos["suggested_command"]

    r_p1 = runner.invoke(app, ["luz", "--pot-p1", "4,6", "--json"])
    assert r_p1.exit_code == 2
    err_p1 = json.loads(r_p1.output)["error"]
    assert "--potencia-p1" in err_p1["hint"] or "--power-p1" in err_p1["hint"]
    assert "--cp" not in err_p1["hint"]

    r_sub = runner.invoke(app, ["hipoteca", "amortizacion", "--json"])
    assert r_sub.exit_code == 2
    err_sub = json.loads(r_sub.output)["error"]
    assert "amortizar" in err_sub["hint"]
    assert err_sub["suggested_command"].startswith("peseta hipoteca amortizar")

    r_comb = runner.invoke(
        app,
        ["ruta", "cerca", "Palencia", "--combustible", "G95E5", "--json"],
    )
    assert r_comb.exit_code == 2
    err_comb = json.loads(r_comb.output)["error"]
    assert "--carburante" in err_comb["hint"]


def test_mcp_defensive_open_weight_coercion_and_zero_pydantic_tracebacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    assert normalize_bool("si", field="x") is True
    assert normalize_bool("sí", field="x") is True
    assert normalize_bool("no", field="x") is False
    assert normalize_bool("true", field="x") is True
    assert normalize_bool("", field="x") is None
    assert normalize_territory("PENINSULA_BALEARES") == "peninsula"
    assert normalize_brand_discounts({"Repsol": 0.1}) == ["repsol:0.1"]

    async def _run() -> None:
        server = create_mcp_server()

        r_bool = await server.call_tool(
            "find_nearby_fuel",
            {"demo": "si", "exclude_low_cost": "si", "brand_discounts": {"Repsol": 0.1}},
        )
        assert not r_bool.is_error
        body = json.loads(r_bool.content[0].text)
        assert body["status"] == "ok"
        assert "facts" in body

        r_heat = await server.call_tool(
            "compare_heating_systems",
            {
                "surface_m2": "90",
                "climate_zone": "D",
                "insulation": "medium",
                "current_system": "heating_oil",
                "switch_cost_eur": "8.500",
                "offline": "true",
            },
        )
        assert not r_heat.is_error
        heat_body = json.loads(r_heat.content[0].text)
        assert heat_body["facts"]["cheapest_system"] == "aerotermia"

        r_prof = await server.call_tool(
            "save_user_profile",
            {
                "territory": "PENINSULA_BALEARES",
                "carburante": "gasoil",
                "consumo_l_100km": "6,2",
                "deposito_litros": "50",
            },
        )
        assert not r_prof.is_error

        r_unknown = await server.call_tool(
            "optimize_fuel_route",
            {"demo": True, "param_inventado": 123},
        )
        assert r_unknown.is_error
        unk_txt = r_unknown.content[0].text
        assert "pydantic.dev" not in unk_txt
        unk_body = json.loads(unk_txt)
        assert unk_body["error"]["code"] == "INVALID_INPUT"
        assert "expected_fields" in unk_body["error"]["details"]

    asyncio.run(_run())


def test_mcp_zero_arithmetic_facts_and_sanitized_city(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    assert _sanitize_maps_place_label("Calle Mayor 12, Palencia", fallback="Origen") == "Palencia"
    assert _sanitize_maps_place_label("Calle Mayor 12", fallback="Origen (Maps)") == "Origen (Maps)"

    async def _run() -> None:
        server = create_mcp_server()
        r_telco = await server.call_tool(
            "optimize_telco_bundle",
            {
                "current_monthly_eur": "78",
                "min_fiber_mbps": "600",
                "mobile_lines": "50,25",
                "needs_landline": "no",
                "remaining_commitment_months": "5",
                "cancellation_penalty_eur": "120",
                "offline": True,
            },
        )
        assert not r_telco.is_error
        telco_body = json.loads(r_telco.content[0].text)
        assert telco_body["facts"]["recommendation"] in {"switch_now", "wait"}
        assert "Permanencia:" in telco_body["agent_summary"]
        assert "break-even" in telco_body["agent_summary"]

        r_mort = await server.call_tool(
            "simulate_mortgage_prepayment",
            {
                "demo": True,
                "capital_pendiente_eur": "180.000",
                "importe_amortizar_eur": "15.000",
            },
        )
        assert not r_mort.is_error
        mort_body = json.loads(r_mort.content[0].text)
        assert any("Modo demo activo" in w for w in mort_body["warnings"])
        assert mort_body["facts"]["recommended_action"]

        r_rep = await server.call_tool("generate_executive_report", {"demo": True})
        assert not r_rep.is_error
        rep_body = json.loads(r_rep.content[0].text)
        assert "annual_savings_eur" in rep_body["facts"]
        assert "per_trip_savings_eur" in rep_body["facts"]

    asyncio.run(_run())


def test_describe_index_surfaces_nested_subcommands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert _is_fast_describe_index_argv(["--json", "--no-input", "describe"]) == (True, False)
    assert _is_fast_describe_index_argv(["--json", "describe", "--compact"]) == (True, True)
    doc = json.loads(build_describe_index_json_fast("0.7.2", compact=True))
    by_name = {entry["name"]: entry for entry in doc["commands"]}
    assert "calefaccion" in by_name["gas"]["subcommands"]
    assert "cerca" in by_name["ruta"]["subcommands"]
    assert "franquicia" in by_name["seguros"]["subcommands"]
    assert "amortizar" in by_name["hipoteca"]["subcommands"]


def test_round2_describe_unquoted_subcommands_years_hint_and_fuel_exit2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    # describe sin comillas para subcomandos anidados y ayuda directa de subcomando.
    for args, expected_cmd in [
        (["describe", "gas", "calefaccion", "--json", "--compact"], "gas calefaccion"),
        (["describe", "seguros", "franquicia", "--json", "--compact"], "seguros franquicia"),
        (["describe", "ruta", "cerca", "--json", "--compact"], "ruta cerca"),
        (["describe", "hipoteca", "amortizar", "--json", "--compact"], "hipoteca"),
    ]:
        res = runner.invoke(app, args)
        assert res.exit_code == 0, f"args={args} out={res.output}"
        assert json.loads(res.stdout)["command"] == expected_cmd

    r_ayuda = runner.invoke(app, ["ayuda", "gas", "calefaccion"])
    assert r_ayuda.exit_code == 0, r_ayuda.output
    assert "--m2" in r_ayuda.stdout

    # --anos 20 se convierte a --plazo-meses 240 en suggested_command.
    r_anos = runner.invoke(
        app,
        ["hipoteca", "amortizar", "--capital", "150000", "--anos", "20", "--json"],
    )
    assert r_anos.exit_code == 2
    err_anos = json.loads(r_anos.output)["error"]
    assert "--plazo-meses 240" in err_anos["suggested_command"]

    # Carburante inválido devuelve exit 2 VALIDATION_ERROR.
    r_kero = runner.invoke(
        app,
        ["ruta", "cerca", "Palencia", "--carburante", "keroseno", "--json", "--no-input"],
    )
    assert r_kero.exit_code == 2
    err_kero = json.loads(r_kero.output)["error"]
    assert err_kero["code"] == "VALIDATION_ERROR"

    # Click 8.5 'Got unexpected extra argument(s)' traducido al español.
    r_extra = runner.invoke(app, ["informe", "extra_foo", "--json"])
    assert r_extra.exit_code == 2
    err_extra = json.loads(r_extra.output)["error"]
    assert "extra" in err_extra["message"].lower()
    assert "Got unexpected" not in err_extra["message"]

    # MCP demo warning en optimize_fuel_route y nunca "None" como string en facts.
    async def _run_mcp() -> None:
        server = create_mcp_server()
        r_demo = await server.call_tool(
            "optimize_fuel_route",
            {"demo": True, "fuel_type": "gasoil"},
        )
        assert not r_demo.is_error
        body = json.loads(r_demo.content[0].text)
        assert any("Modo demo activo" in w for w in body["warnings"])
        assert body["facts"].get("per_trip_savings_eur") != "None"

    asyncio.run(_run_mcp())


def test_round3_maps_url_scrubbed_in_stderr_aliases_and_tank_inference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    # URL Maps cruda con calle nunca debe rebotar en stderr / suggested_command.
    r_url_err = runner.invoke(
        app,
        [
            "ruta",
            "https://www.google.com/maps/dir/Calle+Mayor+12,+Palencia/M%C3%A1laga/",
            "--combustible",
            "G95E5",
            "--json",
        ],
    )
    assert r_url_err.exit_code == 2
    assert "Calle+Mayor+12" not in r_url_err.output
    assert "Calle Mayor 12" not in r_url_err.output
    err_url = json.loads(r_url_err.output)["error"]
    assert "<MAPS_URL>" in err_url["suggested_command"]
    assert "--carburante" in err_url["suggested_command"]

    # Alias naturales aceptados a la primera.
    r_seg = runner.invoke(
        app,
        [
            "seguros",
            "franquicia",
            "--todo-riesgo",
            "820",
            "--prima-franquicia",
            "490",
            "--franquicia",
            "300",
            "--terceros",
            "260",
            "--json",
        ],
    )
    assert r_seg.exit_code == 0, r_seg.output

    r_tel = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25",
            "--sin-fijo",
            "--importe-actual",
            "78",
            "--permanencia-meses",
            "5",
            "--penalizacion-baja",
            "120",
            "--offline",
            "--json",
        ],
    )
    assert r_tel.exit_code == 0, r_tel.output

    r_hip = runner.invoke(
        app,
        [
            "hipoteca",
            "amortizar",
            "--capital",
            "150000",
            "--meses",
            "240",
            "--tin",
            "3,2",
            "--importe",
            "15000",
            "--json",
        ],
    )
    assert r_hip.exit_code == 0, r_hip.output

    # Typo numérico en telco nunca sugiere un flag booleano (--sin-permanencia).
    r_fuzz = runner.invoke(
        app,
        ["telco", "--fibra", "600", "--permanencia-x", "5", "--json"],
    )
    assert r_fuzz.exit_code == 2
    err_fuzz = json.loads(r_fuzz.output)["error"]
    assert "--sin-permanencia" not in err_fuzz.get("hint", "")

    # MCP: needs_input limpio sin --deposito-litros cuando falta tank_capacity_l y liters.
    # MCP: find_nearby_fuel(demo=True) avisa override y no mete warning de Apple Maps.
    async def _run_mcp() -> None:
        server = create_mcp_server()
        r_need = await server.call_tool(
            "optimize_fuel_route",
            {
                "origin": "Palencia",
                "destination": "Madrid",
                "fuel_type": "G95E5",
                "initial_fuel_pct": 100,
                "consumption_l_per_100km": 7,
            },
        )
        assert not r_need.is_error
        need_txt = r_need.content[0].text
        assert "--deposito-litros" not in need_txt
        need_body = json.loads(need_txt)
        assert need_body["status"] == "needs_input"
        assert need_body["data"]["missing_fields"][0]["field"] == "tank_capacity_l"

        r_nb = await server.call_tool(
            "find_nearby_fuel",
            {"demo": True, "fuel_type": "gasoil"},
        )
        assert not r_nb.is_error
        nb_body = json.loads(r_nb.content[0].text)
        assert any("Modo demo activo" in w for w in nb_body["warnings"])
        assert not any("múltiples paradas" in w.lower() for w in nb_body["warnings"])

    asyncio.run(_run_mcp())


def test_round4_insulation_null_and_telco_penalizacion_alias() -> None:
    """Round 4 P2: insulation=null usa default 'medio' y --penalizacion es alias CLI."""
    from typer.testing import CliRunner

    from peseta_cli.cli import app
    from peseta_cli.mcp.server import create_mcp_server

    runner = CliRunner()
    r_tel = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--actual",
            "65",
            "--penalizacion",
            "120",
            "--permanencia-meses",
            "5",
            "--offline",
            "--json",
        ],
    )
    assert r_tel.exit_code == 0, r_tel.output

    async def _run_mcp() -> None:
        server = create_mcp_server()
        res = await server.call_tool(
            "compare_heating_systems",
            {
                "surface_m2": 90,
                "climate_zone": "D",
                "insulation": None,
                "offline": True,
            },
        )
        assert not res.is_error, res.content[0].text
        body = json.loads(res.content[0].text)
        assert body["status"] == "ok"

    asyncio.run(_run_mcp())
