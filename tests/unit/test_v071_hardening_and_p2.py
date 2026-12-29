"""Tests de regresión para los 12 hallazgos P2 de docs/MCP_AGENT_UX_REPORT_v0.6.1.md."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.compact import (
    compact_ev_route,
    compact_fuel_route,
    compact_nearby_fuel,
    compact_report_markdown,
    compact_telco,
    rewrite_cli_flags_for_mcp,
    summarize_electricity,
    summarize_telco,
)
from peseta_cli.mcp.guidance import build_error_response
from peseta_cli.mcp.server import (
    create_mcp_server,
    find_nearby_fuel,
    generate_cancellation_letter,
    optimize_ev_route,
    optimize_fuel_route,
    optimize_telco_bundle,
    save_user_profile,
    simulate_electricity_20td,
    simulate_gas_tur,
)
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.services.telco import run_telco_optimization
from peseta_core.privacy import assert_no_pii


def test_p2_01_rewrite_cli_flags_for_mcp() -> None:
    """P2-1: Flags CLI residuales se reescriben a parámetros MCP sin tocar core."""
    cases = {
        "usa --verificar-desvio para comprobar": "usa verify_detour=True para comprobar",
        "Usa --sin-peajes para evitarlos.": "Usa avoid_tolls=True para evitarlos.",
        "usa --incluir-locales para verlas": "usa include_local_offers=True para verlas",
        "Sin importe actual (--importe-actual); referencia": (
            "Sin importe actual (current_eur); referencia"
        ),
        "(--importe-actual / --actual)": "(current_monthly_eur)",
        "Streaming/TV incluido en comparación (--streaming):": (
            "Streaming/TV incluido en comparación (streaming):"
        ),
        "usa --incluir-historicas para consultarlas": (
            "usa include_historical=True para consultarlas"
        ),
        "usa `--tipo reclamacion-dgsfp`.": 'usa `document_type="reclamacion-dgsfp"`.',
        "Prueba sin --offline o 'peseta ruta --ev --demo'.": (
            "Prueba sin offline=True o 'optimize_ev_route(demo=True)'."
        ),
        "Ejemplo: --producto 'hogar:350:220:0.20'.": "Ejemplo: productos=['hogar:350:220:0.20'].",
    }
    for raw, expected in cases.items():
        assert rewrite_cli_flags_for_mcp(raw) == expected

    err = build_error_response(
        code="TEST",
        message="Usa --sin-peajes y --verificar-desvio.",
        hint="Prueba --demo o --offline.",
        source="test",
    )
    assert "--sin-peajes" not in err["error"]["message"]
    assert "--verificar-desvio" not in err["error"]["message"]
    assert "--demo" not in err["error"]["hint"]
    assert "--offline" not in err["error"]["hint"]


def test_p2_02_omit_cosmetic_origin_maps_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-2: Omite 'Origen (Maps)' cosmético cuando ya se aporta maps_url."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "p2_02.db"))
    fuel_res = optimize_fuel_route(
        maps_url="https://www.google.com/maps/dir/Calle+Mayor+1,+Madrid/Valencia",
        tank_capacity_l=45,
        consumption_l_per_100km=6.5,
    )
    assert fuel_res["status"] == "needs_input"
    assert fuel_res["data"]["already_known"].get("origin") != "Origen (Maps)"
    assert fuel_res["data"]["already_known"].get("origin") == "Madrid"
    assert "Calle" not in str(fuel_res["data"]["already_known"])

    ev_res = optimize_ev_route(
        maps_url="https://www.google.com/maps/dir/Calle+Mayor+1,+Madrid/Valencia",
        bateria_kwh=60,
    )
    assert ev_res["status"] in ("needs_input", "ok", "degraded")
    if ev_res["status"] == "needs_input":
        assert ev_res["data"]["already_known"].get("origin") != "Origen (Maps)"
        assert ev_res["data"]["already_known"].get("origin") == "Madrid"
        assert "Calle" not in str(ev_res["data"]["already_known"])


def test_p2_03_compact_report_markdown_never_longer_than_full() -> None:
    """P2-3: El modo compact del informe nunca añade pie si alarga el Markdown."""
    short_md = (
        "# Informe peseta\n\n"
        "## Resumen\n\n"
        "- Ahorro total: **120.00 EUR/año**\n\n"
        "## Metadatos de frescura y fuentes\n\n"
        "| Vertical | Fuente | Estado |\n| --- | --- | --- |\n| Gas | cnmc | OK |\n"
    )
    compact = compact_report_markdown(short_md)
    assert len(compact.encode("utf-8")) <= len(short_md.strip().encode("utf-8"))
    assert "detail_level='full'" not in compact


def test_p2_04_telco_compact_dedupes_best_and_clarifies_curated_source() -> None:
    """P2-4: Telco compact no duplica best_overall y aclara catálogo local no degradado."""
    out = run_telco_optimization(demo=True)
    summary = summarize_telco(out)
    assert "catálogo local de referencia" in summary or out.catalog_source != "curated_fallback"

    comp, assumptions, _warnings = compact_telco(out, detail_level="compact")
    best_id = comp.best_overall.combo_id
    assert all(c.combo_id != best_id for c in comp.top_combinations)
    if comp.best_single_operator is not None:
        assert comp.best_single_operator.combo_id != best_id
    if comp.best_split is not None:
        assert comp.best_split.combo_id != best_id
    assert all("--streaming" not in a and "--incluir-historicas" not in a for a in assumptions)

    # Verifica tamaño estricto vía tool MCP
    full_env = optimize_telco_bundle(demo=True, detail_level="full")
    comp_env = optimize_telco_bundle(demo=True, detail_level="compact")
    assert len(json.dumps(comp_env)) < len(json.dumps(full_env))


def test_p2_05_cancellation_letter_warns_unmatched_insurer() -> None:
    """P2-5: Avisa explícitamente cuando la aseguradora no consta en el directorio SAC."""
    res = generate_cancellation_letter(
        expiry_date="2027-06-30",
        reference_date="2026-12-24",
        insurer="Aseguradora Inexistente SA",
    )
    assert res["status"] == "ok"
    assert res["data"]["insurer_directory_matched"] is False
    assert any("no coincide con el directorio SAC" in w for w in res["warnings"])
    assert_no_pii(json.dumps(res, ensure_ascii=False), context="p2_05")


def test_p2_06_mortgage_bonuses_invalid_productos_hint() -> None:
    """P2-6: DOMAIN_ERROR de productos incluye ejemplo concreto de formato."""

    async def _run() -> dict[str, object]:
        srv = create_mcp_server()
        tool_res = await srv.call_tool(
            "analyze_mortgage_bonuses",
            {
                "capital_eur": 150000,
                "tin_sin_bonificar_pct": 3.5,
                "plazo_meses": 240,
                "productos": ["formato_malo"],
            },
        )
        content_block = tool_res.content[0]
        return json.loads(content_block.text)  # type: ignore[union-attr]

    res = asyncio.run(_run())
    assert res["status"] == "error"
    err = res["error"]
    assert isinstance(err, dict)
    assert err["code"] == "DOMAIN_ERROR"
    assert "productos=['hogar:350:220:0.20'" in err["hint"]


def test_p2_07_profile_confirmation_unifies_new_and_filters_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-7: Unifica 'new' entre choices y options, y filtra campos irrelevantes del perfil."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "p2_07.db"))
    save_user_profile(territorio="canarias", carburante="GLP", mcp_profile_policy="ask")

    r_elec = simulate_electricity_20td(kwh_p1=100, kwh_p2=100, kwh_p3=120, offline=True)
    assert r_elec["status"] == "needs_confirmation"
    choices = r_elec["data"]["missing_fields"][0]["choices"]
    option_modes = [opt["profile_mode"] for opt in r_elec["data"]["options"]]
    assert choices == option_modes == ["use_saved", "always", "new"]
    elec_profile = r_elec["data"]["saved_profile"]["profile"]
    assert "territorio" in elec_profile and "potencia_p1_kw" in elec_profile
    assert "carburante" not in elec_profile and "evitar_peajes" not in elec_profile

    r_gas = simulate_gas_tur(kwh=500, offline=True)
    assert r_gas["status"] == "needs_confirmation"
    gas_profile = r_gas["data"]["saved_profile"]["profile"]
    assert list(gas_profile.keys()) == ["territorio"]

    r_fuel = optimize_fuel_route(demo=False, origin="Madrid", destination="Toledo")
    assert r_fuel["status"] == "needs_confirmation"
    fuel_profile = r_fuel["data"]["saved_profile"]["profile"]
    assert "carburante" in fuel_profile
    assert "potencia_p1_kw" not in fuel_profile and "territorio" not in fuel_profile


def test_p2_08_prompt_planificar_ruta_combustible_only_mentions_fuel_tool() -> None:
    """P2-8: planificar_ruta(tipo='combustible') solo sugiere optimize_fuel_route."""

    async def _check() -> None:
        srv = create_mcp_server()
        for kind in ("combustible", "carburante", "coche"):
            prompt = await srv.render_prompt("planificar_ruta", {"tipo": kind})
            txt = str(prompt)
            assert "optimize_fuel_route" in txt
            assert "optimize_ev_route" not in txt

    asyncio.run(_check())


def test_p2_09_gas_default_cp_assumption_and_no_prefilled_days(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-9: Gas explica CP 28013 por defecto y needs_input no pre-rellena days=60."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "p2_09.db"))
    bundle = run_gas_simulation(kwh=500, days=60, offline=True)
    assert any("CP 28013" in a and "por defecto" in a for a in bundle.output.assumptions)

    need = simulate_gas_tur()
    assert need["status"] == "needs_input"
    assert need["data"]["next_call_hint"]["arguments"]["days"] == "<dias_factura>"


def test_p2_10_summarize_electricity_includes_contracted_and_recommended_power() -> None:
    """P2-10: agent_summary de luz muestra potencia contratada junto a la recomendada."""
    env = simulate_electricity_20td(demo=True)
    assert "contratada" in env["agent_summary"]
    assert "recomendada" in env["agent_summary"]
    assert "->" in env["agent_summary"]

    from peseta_cli.services.electricity import run_electricity_simulation

    bundle = run_electricity_simulation(demo=True)
    p_rec = bundle.output.report.power_recommendation
    text = summarize_electricity(bundle.output)
    assert f"{p_rec.current_p1_kw}/{p_rec.current_p2_kw} kW" in text
    assert f"{p_rec.recommended_p1_kw}/{p_rec.recommended_p2_kw} kW" in text


def test_p2_11_informe_demo_respects_80_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-11: peseta informe --demo se ajusta a 80 columnas sin ANSI ni '…'."""
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()
    res = runner.invoke(app, ["informe", "--demo"])
    assert res.exit_code == 0
    assert "\x1b[" not in res.stdout
    assert "…" not in res.stdout
    max_col = max((len(line) for line in res.stdout.splitlines()), default=0)
    assert max_col <= 80


def test_p2_12_compact_routes_do_not_duplicate_best_stop() -> None:
    """P2-12: Rutas fuel/cerca/EV en modo compact no duplican best_stop en stops."""
    fuel_res = run_fuel_optimization(demo=True).result
    comp_fuel, _, _ = compact_fuel_route(fuel_res, detail_level="compact")
    assert comp_fuel.best_stop is not None
    assert all(s.station_id != comp_fuel.best_stop.station_id for s in comp_fuel.stops)

    nearby_res = run_nearby_fuel(demo=True).result
    comp_nearby, _, _ = compact_nearby_fuel(nearby_res, detail_level="compact")
    assert comp_nearby.best_stop is not None
    assert all(s.station_id != comp_nearby.best_stop.station_id for s in comp_nearby.stops)

    ev_res = run_ev_route_optimization(demo=True).result
    comp_ev, _, _ = compact_ev_route(ev_res, detail_level="compact")
    if comp_ev.best_stop is not None and len(comp_ev.planned_stops or []) <= 1:
        assert all(s.charger_id != comp_ev.best_stop.charger_id for s in comp_ev.stops)

    # Verifica también vía MCP
    assert find_nearby_fuel(demo=True)["data"]["best_stop"]["station_id"] not in {
        s["station_id"] for s in find_nearby_fuel(demo=True)["data"]["stops"]
    }
