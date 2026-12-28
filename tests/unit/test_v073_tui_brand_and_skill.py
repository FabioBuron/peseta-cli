"""Suite E2E v0.7.3: diseño de marca TUI, temas oscuro/claro, Skill y capturas SVG."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

import pytest
from textual.widgets import Button, DataTable, Input, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.skill_cmd import (
    SKILL_FILES,
    install_skill,
    resolve_skill_install_dir,
)
from peseta_cli.tui.app import HelpModalScreen, PesetaApp
from peseta_cli.tui.palette import CommandPaletteScreen
from peseta_cli.tui.theme import DARK_THEME_NAME, LIGHT_THEME_NAME
from peseta_cli.tui.widgets import BarComparisonChart, BrandHeader, KpiCard, SparklineTrend
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
ASSETS_DIR = ROOT_DIR / "docs" / "assets"
TCSS_PATH = ROOT_DIR / "packages" / "cli" / "src" / "peseta_cli" / "tui" / "peseta.tcss"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def test_tcss_has_zero_brutalist_borders_and_brand_tokens() -> None:
    """peseta.tcss no usa border heavy/tall y sí bordes round + tokens de marca."""
    css = TCSS_PATH.read_text(encoding="utf-8")
    assert not re.search(r"border:\s*(heavy|tall)", css, flags=re.IGNORECASE)
    assert "border: round" in css
    assert "$brand-gold" in css
    assert "$border-subtle" in css
    assert "$border-focus" in css


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
def test_tui_brand_themes_navigation_palette_and_submodes(
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida temas, 1..8, [/], Ctrl+K, ?, sub-modos v0.7.2 y cero colapsos en 3 tamaños."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / f"tui_{size[0]}.db"))

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=size) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-report"
            assert tui.theme == DARK_THEME_NAME

            header_txt = str(tui.query_one(BrandHeader).render())
            assert "peseta" in header_txt
            assert "LOCAL" in header_txt and "0 PII" in header_txt
            assert "OSCURO" in header_txt
            assert "…" not in header_txt

            chart = tui.query_one("#report-savings-chart", BarComparisonChart)
            assert chart.size.width > 0 and chart.size.height > 0
            assert "…" not in str(chart.render())

            # Alternar tema claro/oscuro con 't'
            await pilot.press("t")
            await pilot.pause()
            assert tui.theme == LIGHT_THEME_NAME
            assert "CLARO" in str(tui.query_one(BrandHeader).render())
            await pilot.press("t")
            await pilot.pause()
            assert tui.theme == DARK_THEME_NAME

            # Navegar por las 8 pestañas y verificar KPIs no colapsados
            for key, expected_tab in (
                ("1", "tab-report"),
                ("2", "tab-fuel"),
                ("3", "tab-electricity"),
                ("4", "tab-gas"),
                ("5", "tab-telco"),
                ("6", "tab-insurance"),
                ("7", "tab-mortgage"),
                ("8", "tab-profile"),
            ):
                await pilot.press(key)
                await pilot.pause()
                assert tabs.active == expected_tab
                assert tui.focused is not None

            # Wrap-around con ']' y '['
            await pilot.press("right_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-report"
            await pilot.press("left_square_bracket")
            await pilot.pause()
            assert tabs.active == "tab-profile"

            # Paleta de comandos Ctrl+K -> Gas > Calefacción
            await pilot.press("ctrl+k")
            await pilot.pause()
            assert isinstance(tui.screen, CommandPaletteScreen)
            search = tui.screen.query_one("#palette-search", Input)
            search.value = "calefacción"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert tabs.active == "tab-gas"
            assert tui.query_one("#heat-table", DataTable).row_count == 4
            heat_chart = tui.query_one("#heat-chart", BarComparisonChart)
            assert heat_chart.size.width > 0 and heat_chart.size.height > 0
            assert "Aerotermia" in str(heat_chart.render())
            assert_no_pii(str(heat_chart.render()), context="tui:heat_chart")

            # Seguros > Franquicia (>12% valor venal banner)
            await pilot.press("6")
            await pilot.pause()
            tui.query_one("#btn-ins-mode-deductible", Button).press()
            await pilot.pause()
            assert tui.query_one("#ded-table", DataTable).row_count == 9
            ded_banner = str(tui.query_one("#ded-value-banner", Static).render())
            assert "12%" in ded_banner

            # Ruta: EV y Cerca + Sparkline
            await pilot.press("2")
            await pilot.pause()
            spark = tui.query_one("#fuel-trend-sparkline", SparklineTrend)
            assert spark.size.width > 0 and spark.size.height > 0
            tui.query_one("#btn-fuel-mode-ev", Button).press()
            await pilot.pause()
            assert tui.query_one("#fuel-table", DataTable).row_count >= 1
            tui.query_one("#btn-fuel-mode-nearby", Button).press()
            await pilot.pause()
            assert tui.query_one("#fuel-table", DataTable).row_count >= 1

            # Luz: sub-modo EV y Solar
            await pilot.press("3")
            await pilot.pause()
            tui.query_one("#btn-elec-mode-evsolar", Button).press()
            await pilot.pause()
            assert "EV" in str(tui.query_one("#elec-ev-solar-detail", Static).render())

            # Telco: KPI row outer height 5 (incl. rounded border) + banner
            await pilot.press("5")
            await pilot.pause()
            assert tui.query_one("#telco-kpi-best", KpiCard).outer_size.height == 5

            # Modal ayuda '?' y salida 'q'
            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(tui.screen, HelpModalScreen)
            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("q")

    asyncio.run(_exercise())


def test_tui_demo_reload_empty_state_and_d_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Arranca sin datos y carga todo en modo demo con 'd' sin tracebacks."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "empty_tui.db"))

    async def _exercise() -> None:
        tui = PesetaApp(demo=False)
        async with tui.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert "Sin análisis" in str(tui.query_one("#report-status-banner", Static).render())
            await pilot.press("d")
            await pilot.pause(0.5)
            await pilot.wait_for_scheduled_animations()
            assert "DEMO" in str(tui.query_one("#report-status-banner", Static).render())
            await pilot.press("q")

    asyncio.run(_exercise())


def test_skill_sync_budgets_and_no_pii() -> None:
    """SKILL.md y cheatsheet.md están sincronizados 1:1, bajo presupuesto y sin PII."""
    pkg_dir = ROOT_DIR / "packages" / "cli" / "src" / "peseta_cli" / "skills" / "peseta"
    root_dir = ROOT_DIR / "skills" / "peseta"
    for rel in SKILL_FILES:
        a = (root_dir / rel).read_bytes()
        b = (pkg_dir / rel).read_bytes()
        assert a == b, f"Drift entre skills/peseta/{rel} y paquete wheel"
        txt = a.decode("utf-8")
        assert_no_pii(txt, context=f"skill:{rel}")
        lines = len(txt.splitlines())
        if rel == "SKILL.md":
            assert lines <= 120
            assert (len(txt) + 3) // 4 < 1400
            assert txt.startswith("---\nname: peseta\n")
        else:
            assert lines < 100


def test_peseta_skill_cli_install_dry_run_force_and_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prueba show/path/install, protección anti sobrescritura, anti-traversal y NO_COLOR."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    runner = CliRunner()

    # path & show
    res_path = runner.invoke(app, ["skill", "path", "--json"])
    assert res_path.exit_code == 0, res_path.output
    assert json.loads(res_path.stdout)["name"] == "peseta"

    res_show = runner.invoke(app, ["skill", "show", "--json"])
    assert res_show.exit_code == 0, res_show.output
    payload = json.loads(res_show.stdout)
    assert payload["line_count"] <= 120
    assert payload["est_tokens"] < 1400

    res_show_txt = runner.invoke(app, ["skill", "show"], env={"NO_COLOR": "1"})
    assert res_show_txt.exit_code == 0
    assert not _ANSI_RE.search(res_show_txt.stdout)
    assert "…" not in res_show_txt.stdout

    # Named targets resolve cleanly
    for named in ("agents", "claude", "codex", "opencode", "gemini"):
        resolved = resolve_skill_install_dir(named)
        assert resolved.name == "peseta"
        assert str(tmp_path) in str(resolved)

    # Dry run writes nothing
    custom_target = tmp_path / "custom-skills"
    res_dry = runner.invoke(
        app,
        ["skill", "install", "--target", str(custom_target), "--dry-run", "--json"],
    )
    assert res_dry.exit_code == 0, res_dry.output
    assert not custom_target.exists()
    assert json.loads(res_dry.stdout)["dry_run"] is True

    # Real install writes both files
    res_inst = runner.invoke(
        app,
        ["skill", "install", "--target", str(custom_target), "--json"],
    )
    assert res_inst.exit_code == 0, res_inst.output
    assert (custom_target / "peseta" / "SKILL.md").is_file()
    assert (custom_target / "peseta" / "references" / "cheatsheet.md").is_file()

    # Re-install without --force fails cleanly (exit 2)
    res_dup = runner.invoke(
        app,
        ["skill", "install", "--target", str(custom_target), "--json"],
    )
    assert res_dup.exit_code == 2
    assert "SKILL_ALREADY_EXISTS" in res_dup.stderr

    # Re-install with --force succeeds
    res_force = runner.invoke(
        app,
        ["skill", "install", "--target", str(custom_target), "--force", "--json"],
    )
    assert res_force.exit_code == 0, res_force.output

    # Anti path-traversal and symlink rejection
    for bad in ("../escape", "a/../b", "bad\x00path", ""):
        with pytest.raises(ValueError):
            install_skill(target=bad)
        bad_cli = runner.invoke(app, ["skill", "install", "--target", bad, "--json"])
        assert bad_cli.exit_code == 2

    if hasattr(os, "symlink"):
        link_path = tmp_path / "link-skills"
        real_dir = tmp_path / "real-dir"
        real_dir.mkdir()
        link_path.symlink_to(real_dir)
        with pytest.raises(ValueError):
            resolve_skill_install_dir(str(link_path))


def test_brand_svgs_exist_valid_colors_and_no_pii() -> None:
    """Los 4 SVGs de marca existen en docs/assets/, son válidos y no filtran PII."""
    specs = (
        ("tui_dashboard_dark.svg", ("#0f141e", "#e5a93c")),
        ("tui_dashboard_light.svg", ("#f8fafc", "#b45309")),
        ("tui_calefaccion_dark.svg", ("#0f141e", "#e5a93c")),
        ("tui_ruta_dark.svg", ("#0f141e", "#e5a93c")),
    )
    for filename, colors in specs:
        path = ASSETS_DIR / filename
        assert path.is_file(), f"Falta captura SVG: {path}"
        text = path.read_text(encoding="utf-8")
        assert "<svg" in text
        for hex_color in colors:
            assert hex_color.lower() in text.lower(), f"{hex_color} ausente en {filename}"
        assert_no_pii(text, context=f"svg:{filename}")


def test_audit_b_cli_aliases_and_no_input_flag() -> None:
    """Regresión Auditoría B: alias --zona/--actual/--con-franquicia y --no-input."""
    runner = CliRunner()
    r_heat = runner.invoke(
        app,
        [
            "gas",
            "calefaccion",
            "--m2",
            "90",
            "--zona",
            "D",
            "--aislamiento",
            "medio",
            "--actual",
            "gasoleo",
            "--coste-cambio",
            "8500",
            "--offline",
            "--json",
            "--no-input",
        ],
    )
    assert r_heat.exit_code == 0, r_heat.output
    assert json.loads(r_heat.stdout)["climate_zone"] == "D"

    r_ded = runner.invoke(
        app,
        [
            "seguros",
            "franquicia",
            "--todo-riesgo",
            "820",
            "--con-franquicia",
            "490",
            "--franquicia",
            "300",
            "--terceros",
            "260",
            "--valor-venal",
            "6000",
            "--json",
            "--no-input",
        ],
    )
    assert r_ded.exit_code == 0, r_ded.output
    assert json.loads(r_ded.stdout)["high_premium_to_value_alert"] is True
