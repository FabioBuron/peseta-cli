"""Exporta capturas SVG nítidas y deterministas de marca peseta en docs/assets/."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path

from peseta_cli.tui import PesetaApp
from peseta_cli.tui.theme import DARK_THEME_NAME, LIGHT_THEME_NAME
from peseta_core.privacy import assert_no_pii

ASSETS_DIR = Path(__file__).resolve().parents[1] / "docs" / "assets"
_RICH_TERMINAL_ID_RE = re.compile(r"terminal-\d+-")


def _export_and_verify(
    app: PesetaApp,
    filename: str,
    *,
    title: str,
    output_dir: Path,
    expected_colors: tuple[str, ...],
) -> Path:
    svg_text = app.export_screenshot(title=title)
    slug = Path(filename).stem.replace("_", "-")
    svg_text = _RICH_TERMINAL_ID_RE.sub(f"terminal-{slug}-", svg_text)
    if "<svg" not in svg_text:
        raise RuntimeError(f"La captura {filename} no contiene un SVG válido.")
    lower = svg_text.lower()
    missing = [color for color in expected_colors if color.lower() not in lower]
    if missing:
        raise RuntimeError(f"Faltan colores de marca {missing} en {filename}.")
    assert_no_pii(svg_text, context=f"TUI asset {filename}")
    dest = output_dir / filename
    dest.write_text(svg_text, encoding="utf-8")
    return dest


async def render_brand_screenshots(output_dir: Path = ASSETS_DIR) -> list[Path]:
    """Renderiza las 4 capturas SVG de marca en 120x36 (--demo, 0 PII, BD aislada)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    prev_db = os.environ.get("PESETA_DB_PATH")
    with tempfile.TemporaryDirectory(prefix="peseta-svg-") as tmp_dir:
        os.environ["PESETA_DB_PATH"] = str(Path(tmp_dir) / "demo.db")
        try:
            # 1 & 2: Informe (oscuro y claro)
            app_dash = PesetaApp(demo=True, initial_tab="tab-report", initial_theme=DARK_THEME_NAME)
            async with app_dash.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.15)
                saved.append(
                    _export_and_verify(
                        app_dash,
                        "tui_dashboard_dark.svg",
                        title="peseta — Informe (Tema Oscuro)",
                        output_dir=output_dir,
                        expected_colors=("#0f141e", "#e5a93c"),
                    )
                )
                await pilot.press("t")
                await pilot.pause(0.15)
                saved.append(
                    _export_and_verify(
                        app_dash,
                        "tui_dashboard_light.svg",
                        title="peseta — Informe (Tema Claro)",
                        output_dir=output_dir,
                        expected_colors=("#f8fafc", "#b45309"),
                    )
                )
                await pilot.press("q")

            # 3: Gas > Calefacción (oscuro)
            app_heat = PesetaApp(
                demo=True,
                initial_tab="tab-gas",
                initial_gas_mode="heating",
                initial_theme=DARK_THEME_NAME,
            )
            async with app_heat.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.15)
                saved.append(
                    _export_and_verify(
                        app_heat,
                        "tui_calefaccion_dark.svg",
                        title="peseta — Gas · Calefacción",
                        output_dir=output_dir,
                        expected_colors=("#0f141e", "#e5a93c"),
                    )
                )
                await pilot.press("q")

            # 4: Ruta (oscuro)
            app_ruta = PesetaApp(
                demo=True,
                initial_tab="tab-fuel",
                initial_theme=DARK_THEME_NAME,
            )
            async with app_ruta.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.15)
                saved.append(
                    _export_and_verify(
                        app_ruta,
                        "tui_ruta_dark.svg",
                        title="peseta — Ruta y Paradas Óptimas",
                        output_dir=output_dir,
                        expected_colors=("#0f141e", "#e5a93c"),
                    )
                )
                await pilot.press("q")
        finally:
            if prev_db is None:
                os.environ.pop("PESETA_DB_PATH", None)
            else:
                os.environ["PESETA_DB_PATH"] = prev_db
    return saved


def main() -> None:
    """Genera las 4 capturas SVG de marca en docs/assets/."""
    assert LIGHT_THEME_NAME == "peseta-light"
    for path in asyncio.run(render_brand_screenshots()):
        print(f"SVG generado: {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
