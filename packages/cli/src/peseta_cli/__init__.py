"""Cliente local-first de peseta (TUI, CLI y servidor MCP stdio)."""

from __future__ import annotations

import sys

__version__ = "0.7.0"

__all__ = ["__version__", "main"]


def main() -> None:
    """Punto de entrada ligero del ejecutable `peseta` manteniendo cold-start rápido."""
    argv = sys.argv[1:]
    if argv == ["--version"]:
        sys.stdout.write(f"peseta {__version__}\n")
        return
    if argv and all(a in {"--help", "-h", "--no-color"} for a in argv):
        from peseta_cli._root_help import is_fast_root_help_argv, render_root_help

        if is_fast_root_help_argv(argv):
            sys.stdout.write(render_root_help())
            return
    from peseta_cli.cli import app

    app()
