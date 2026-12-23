"""Cliente local-first de peseta (TUI, CLI y servidor MCP stdio)."""

from __future__ import annotations

import sys

__version__ = "0.5.0"

__all__ = ["__version__", "main"]


def main() -> None:
    """Punto de entrada ligero del ejecutable `peseta` manteniendo cold-start rápido."""
    if sys.argv[1:] == ["--version"]:
        sys.stdout.write(f"peseta {__version__}\n")
        return
    from peseta_cli.cli import app

    app()
