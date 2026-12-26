"""Cliente local-first de peseta (TUI, CLI y servidor MCP stdio)."""

from __future__ import annotations

import sys

__version__ = "0.7.2"

__all__ = ["__version__", "main"]


def _is_fast_describe_index_argv(argv: list[str]) -> tuple[bool, bool]:
    """Devuelve (es_fast_path, compact) para `peseta [--json] describe [--json] [--compact]`."""
    if not argv:
        return False, False
    allowed_flags = {"--json", "--compact", "--no-color", "--no-input"}
    non_flags = [arg for arg in argv if arg not in allowed_flags]
    if non_flags != ["describe"]:
        return False, False
    if "--json" not in argv:
        return False, False
    return True, "--compact" in argv


def main() -> None:
    """Punto de entrada ligero del ejecutable `peseta` manteniendo cold-start rápido."""
    argv = sys.argv[1:]
    if argv == ["--version"]:
        sys.stdout.write(f"peseta {__version__}\n")
        return
    if argv and all(a in {"--help", "-h", "--no-color", "--no-input"} for a in argv):
        from peseta_cli._root_help import is_fast_root_help_argv, render_root_help

        if is_fast_root_help_argv(argv):
            sys.stdout.write(render_root_help())
            return
    is_fast_describe, is_compact = _is_fast_describe_index_argv(argv)
    if is_fast_describe:
        from peseta_cli.describe_cmd import build_describe_index_json_fast

        try:
            rendered = build_describe_index_json_fast(__version__, compact=is_compact)
        except Exception as exc:
            if type(exc).__name__ == "PiiLeakError":
                import json

                payload = {
                    "error": {
                        "code": "PII_LEAK_BLOCKED",
                        "message": str(exc),
                        "hint": (
                            "No se permite exponer información personal en salida estructurada."
                        ),
                    }
                }
                sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
                sys.exit(1)
            raise
        sys.stdout.write(rendered + "\n")
        return
    from peseta_cli.cli import app

    app()
