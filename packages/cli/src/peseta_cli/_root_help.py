"""Ayuda raíz ligera (solo stdlib) para cold-start instantáneo de `peseta --help`."""

from __future__ import annotations

import os
import shutil
import textwrap

ROOT_HELP_DESCRIPTION = (
    "Auditor y optimizador local-first de gastos fijos, suministros y rutas en España."
)

ROOT_HELP_EPILOG = (
    "\b\n"
    "Contrato --json y modo agente:\n"
    "  • --json      JSON estricto en stdout; diagnósticos y errores en stderr.\n"
    "  • --no-input  Automático fuera de TTY; jamás monta la TUI ni bloquea.\n"
    "\n"
    "Códigos de salida:\n"
    "  • 0           Operación completada correctamente.\n"
    "  • 1           Error operativo, de red/APIs públicas o fuga de PII.\n"
    "  • 2           Error de validación, uso incorrecto o modo no-TTY.\n"
    "\n"
    "Para detalle completo de un comando usa 'peseta COMANDO --help',\n"
    "'peseta ayuda COMANDO' o 'peseta describe COMANDO --json'."
)

ROOT_HELP_OPTIONS: tuple[tuple[str, str], ...] = (
    ("--version", "Muestra la versión instalada y sale."),
    ("--demo", "Abre la TUI interactiva en modo --demo 100% offline."),
    ("--no-input", "Fuerza modo no interactivo (evita abrir la TUI o esperar entrada)."),
    ("--json", "Formatea errores de nivel raíz en JSON sobre stderr."),
    ("--no-color", "Desactiva colores ANSI en la salida de terminal."),
    ("--install-completion", "Instala el autocompletado para la shell actual."),
    (
        "--show-completion",
        "Muestra el script de autocompletado de la shell actual para copiarlo o personalizarlo.",
    ),
    ("--help", "Muestra este mensaje de ayuda y sale."),
)

ROOT_HELP_PANELS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Comandos principales",
        (
            (
                "luz",
                "Simula tarifas 2.0TD y potencia óptima autodetectando QR CNMC, PDF o CSV Datadis.",
            ),
            (
                "telco",
                "Optimiza combinaciones de fibra, fijo, móvil y streaming entre 17 "
                "operadores/OMVs.",
            ),
            ("gas", "Simula tarifas de Gas Natural (RL.1/RL.2/RL.3, TUR BOE e IEH)."),
            (
                "ruta",
                "Optimiza repostaje en ruta, búsqueda local (`cerca`) o recarga EV.",
            ),
            (
                "seguros",
                "Audita pólizas PDF, compara renovaciones y genera cartas de baja art. 22.",
            ),
            (
                "hipoteca",
                "Analiza bonificaciones, amortización parcial y cambio hipotecario (BdE).",
            ),
        ),
    ),
    (
        "Perfil e Informes",
        (
            (
                "informe",
                "Genera un informe ejecutivo consolidando Luz, Gas, Ruta, Telco, Seguros "
                "e Hipoteca.",
            ),
            (
                "perfil",
                "Gestiona tus preferencias locales (territorio, bono social, vehículo y potencia).",
            ),
            (
                "redactar",
                "Enmascara PII en facturas (fail-closed) y extrae campos en local.",
            ),
        ),
    ),
    (
        "Integraciones y Agentes",
        (
            (
                "describe",
                "Inspecciona comandos, flags, defaults de perfil y JSON Schemas embebidos.",
            ),
            (
                "ayuda",
                "Muestra ayuda progresiva de peseta o detalle extendido de un comando concreto.",
            ),
            ("mcp", "Servidor MCP stdio e instalador seguro de configuración."),
            ("skill", "Skill portable (SKILL.md) e instalador para agentes."),
            ("models", "Descarga y verifica modelos locales opcionales (SHA-256)."),
        ),
    ),
)

_FAST_HELP_FLAGS = frozenset({"--help", "-h"})


def is_fast_root_help_argv(argv: list[str]) -> bool:
    """Devuelve True solo para invocaciones puras de ayuda raíz sin subcomandos."""
    if not argv:
        return False
    remaining = [arg for arg in argv if arg not in {"--no-color", "--no-input"}]
    return len(remaining) == 1 and remaining[0] in _FAST_HELP_FLAGS


def _resolve_help_width(width: int | None) -> int:
    if width is not None:
        return max(40, width)
    env_cols = os.environ.get("COLUMNS", "").strip()
    if env_cols.isdigit():
        return max(40, int(env_cols))
    return max(40, min(80, shutil.get_terminal_size((80, 24)).columns))


def _format_dl_section(title: str, rows: tuple[tuple[str, str], ...], width: int) -> list[str]:
    col_width = max(len(name) for name, _ in rows) + 2
    desc_width = max(20, width - col_width - 2)
    lines = [f"{title}:"]
    for name, desc in rows:
        wrapped = textwrap.wrap(desc, width=desc_width) or [""]
        lines.append(f"  {name.ljust(col_width)}{wrapped[0]}")
        indent = " " * (col_width + 2)
        for cont in wrapped[1:]:
            lines.append(f"{indent}{cont}")
    lines.append("")
    return lines


def render_root_help(width: int | None = None) -> str:
    """Renderiza `peseta --help` con solo stdlib para mantener cold-start instantáneo."""
    eff_width = _resolve_help_width(width)
    lines: list[str] = ["Usage: peseta [OPTIONS] COMMAND [ARGS]...", ""]
    lines.extend(
        textwrap.wrap(
            ROOT_HELP_DESCRIPTION,
            width=eff_width,
            initial_indent="  ",
            subsequent_indent="  ",
        )
    )
    lines.append("")
    lines.extend(_format_dl_section("Options", ROOT_HELP_OPTIONS, eff_width))
    for panel_title, rows in ROOT_HELP_PANELS:
        lines.extend(_format_dl_section(panel_title, rows, eff_width))
    for raw_line in ROOT_HELP_EPILOG.splitlines():
        if raw_line == "\b":
            continue
        lines.append(raw_line)
    return "\n".join(lines).rstrip() + "\n"
