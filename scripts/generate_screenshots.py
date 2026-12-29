"""Script reproducible para generar las 8 capturas SVG de la TUI (--demo, 120x36)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from peseta_cli.tui import PesetaApp
from peseta_core.privacy import assert_no_pii

SCREENSHOTS_DIR = Path(__file__).resolve().parents[1] / "docs" / "screenshots"

_TAB_CAPTURES: tuple[tuple[str, str], ...] = (
    ("1", "report.svg"),
    ("2", "fuel.svg"),
    ("3", "electricity.svg"),
    ("4", "gas.svg"),
    ("5", "telco.svg"),
    ("6", "insurance.svg"),
    ("7", "mortgage.svg"),
    ("8", "profile.svg"),
)
_RICH_TERMINAL_ID_RE = re.compile(r"terminal-\d+-")


def _save_and_verify_svg(app: PesetaApp, filename: str, output_dir: Path) -> Path:
    dest = Path(app.save_screenshot(filename=filename, path=str(output_dir)))
    slug = Path(filename).stem.replace("_", "-")
    svg_text = _RICH_TERMINAL_ID_RE.sub(f"terminal-{slug}-", dest.read_text(encoding="utf-8"))
    if "<svg" not in svg_text:
        raise RuntimeError(f"La captura {dest} no contiene un SVG válido.")
    assert_no_pii(svg_text, context=f"TUI screenshot {filename}")
    dest.write_text(svg_text, encoding="utf-8")
    return dest


async def capture_all_tabs(output_dir: Path = SCREENSHOTS_DIR) -> list[Path]:
    """Arranca PesetaApp(demo=True) en 120x36 y exporta los 8 SVG sin PII."""
    output_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: list[Path] = []

    app = PesetaApp(demo=True)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        for key, filename in _TAB_CAPTURES:
            await pilot.press(key)
            await pilot.pause()
            saved_paths.append(_save_and_verify_svg(app, filename, output_dir))

        await pilot.press("1")
        await pilot.pause()
        await pilot.press("question_mark")
        await pilot.pause()
        saved_paths.append(_save_and_verify_svg(app, "help_modal.svg", output_dir))
        await pilot.press("escape")
        await pilot.pause()

        await pilot.press("q")

    return saved_paths


def main() -> None:
    """Genera las 8 capturas SVG de la TUI en docs/screenshots/."""
    paths = asyncio.run(capture_all_tabs())
    for path in paths:
        print(f"Captura generada: {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
