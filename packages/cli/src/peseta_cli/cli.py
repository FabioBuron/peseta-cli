"""Punto de entrada CLI de peseta."""

import contextlib
import contextvars
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NoReturn, cast

import typer
from typer._click.exceptions import ClickException, NoArgsIsHelpError, NoSuchOption
from typer.core import TyperCommand, TyperGroup

from peseta_cli import __version__

_NO_COLOR_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "peseta_no_color", default=False
)
_NO_INPUT_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "peseta_no_input", default=False
)
_JSON_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "peseta_json_output", default=False
)


def _json_enabled(local_flag: bool = False) -> bool:
    """Devuelve True si --json se indicó en cualquier posición de la invocación."""
    return local_flag or _JSON_CTX.get()


_LARGE_UNIT_NUMERIC_TOKENS: tuple[str, ...] = (
    "capital",
    "importe",
    "coste",
    "valor",
    "prima",
    "franquicia",
    "kwh",
    "penalizacion",
    "tasacion",
    "otros_gastos",
    "m2",
    "superficie",
    "demanda",
    "ingresos",
    "deposito",
    "litros",
    "autonomia",
    "km",
)


def _normalize_spanish_numeric_str(raw: str, *, param_name: str, is_int: bool) -> str:
    """Normaliza decimales/miles españoles ('50,25', '180.000', '1.234,56', '3,2%') en CLI."""
    import re

    text = raw.strip()
    if not text:
        return text
    has_currency = bool(re.search(r"(?:€|eur\b)", text, re.IGNORECASE))
    text = re.sub(r"\s*(?:€|eur|%)\s*$", "", text, flags=re.IGNORECASE).strip()
    compact = text.replace(" ", "").replace("\u00a0", "")
    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            compact = compact.replace(".", "").replace(",", ".")
        else:
            compact = compact.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(?:\.\d{3}){2,}", compact) or (
        re.fullmatch(r"-?\d{1,3}\.\d{3}", compact)
        and (
            is_int
            or has_currency
            or any(tok in param_name.lower() for tok in _LARGE_UNIT_NUMERIC_TOKENS)
        )
    ):
        compact = compact.replace(".", "")
    elif "," in compact and "." not in compact:
        compact = compact.replace(",", ".")
    return compact


def _unwrap_numeric_annotation(annotation: Any) -> tuple[bool, bool]:
    """Devuelve (es_numerico, es_entero) para anotaciones Decimal/float/int (sin bool)."""
    import types
    from typing import Union, get_args, get_origin

    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        for arg in get_args(annotation):
            if arg is type(None):
                continue
            is_num, is_int = _unwrap_numeric_annotation(arg)
            if is_num:
                return True, is_int
        return False, False
    if annotation is bool:
        return False, False
    if annotation is int:
        return True, True
    if annotation is Decimal or annotation is float:
        return True, False
    return False, False


def _install_cli_ergonomics(root_group: TyperGroup) -> None:
    """Instala normalización numérica española e inyección global --json (lazy, 1 sola vez)."""
    import functools

    if getattr(root_group, "_peseta_ergonomics_installed", False):
        return

    def _visit(cmd: Any) -> None:
        for param in getattr(cmd, "params", ()):
            td = getattr(param, "type_descriptor", None)
            if td is None:
                continue
            is_num, is_int = _unwrap_numeric_annotation(getattr(td, "annotation", None))
            if not is_num or getattr(param, "_peseta_es_num_wrapped", False):
                continue
            orig_process = param.process_value
            p_name = param.name or ""

            def _make_wrapper(orig: Any, pname: str, is_integer: bool) -> Any:
                def _wrapped_process(ctx: Any, value: Any) -> Any:
                    if isinstance(value, str):
                        value = _normalize_spanish_numeric_str(
                            value, param_name=pname, is_int=is_integer
                        )
                    elif isinstance(value, (list, tuple)):
                        items = [
                            _normalize_spanish_numeric_str(v, param_name=pname, is_int=is_integer)
                            if isinstance(v, str)
                            else v
                            for v in value
                        ]
                        value = tuple(items) if isinstance(value, tuple) else items
                    return orig(ctx, value)

                return _wrapped_process

            param.process_value = _make_wrapper(orig_process, p_name, is_int)
            param._peseta_es_num_wrapped = True

        cb = getattr(cmd, "callback", None)
        has_json_param = any(getattr(p, "name", None) == "json_output" for p in cmd.params)
        if cb is not None and has_json_param and not getattr(cb, "_peseta_json_wrapped", False):

            @functools.wraps(cb)
            def _wrapped_cb(*args: Any, _orig_cb: Any = cb, **kwargs: Any) -> Any:
                if _JSON_CTX.get():
                    kwargs["json_output"] = True
                return _orig_cb(*args, **kwargs)

            _wrapped_cb._peseta_json_wrapped = True  # type: ignore[attr-defined]
            cmd.callback = _wrapped_cb

        subcmds = getattr(cmd, "commands", None)
        if isinstance(subcmds, dict):
            for sub in subcmds.values():
                _visit(sub)

    _visit(root_group)
    cast("Any", root_group)._peseta_ergonomics_installed = True


def no_color_enabled() -> bool:
    """Devuelve True cuando se solicita salida sin color (--no-color, NO_COLOR o TERM=dumb)."""
    if _NO_COLOR_CTX.get():
        return True
    if os.environ.get("NO_COLOR", ""):
        return True
    return os.environ.get("TERM", "").strip().lower() == "dumb"


def make_console(*, stderr: bool = False) -> Any:
    """Crea una Rich Console respetando --no-color, NO_COLOR y TERM=dumb (import lazy)."""
    from rich.console import Console

    disable_color = no_color_enabled()
    return Console(stderr=stderr, no_color=disable_color, highlight=not disable_color)


if TYPE_CHECKING:
    from datetime import date

    from typer._click.core import Context as ClickContext
    from typer._click.core import Parameter as ClickParameter

    from peseta_cli.clients.errors import VpsRateLimitedError
    from peseta_cli.services.electricity import ElectricitySimulationBundle
    from peseta_cli.services.ev_route import EvRouteOptimizationBundle
    from peseta_cli.services.fuel import FuelOptimizationBundle
    from peseta_cli.services.gas import GasSimulationBundle
    from peseta_cli.services.insurance import InsuranceAuditBundle
    from peseta_core.profile import ProfileSnapshot

McpTargetArg = Literal["claude", "cursor", "vscode", "opencode"]

_PANEL_MAIN = "Comandos principales"
_PANEL_PROFILE = "Perfil e Informes"
_PANEL_AGENTS = "Integraciones y Agentes"


_PANEL_ORDER: tuple[str, ...] = (_PANEL_MAIN, _PANEL_PROFILE, _PANEL_AGENTS)


def _write_raw_epilog(epilog: str | None, formatter: Any) -> None:
    """Escribe el epílogo preservando saltos de línea sin importar Rich."""
    if not epilog:
        return
    formatter.write("\n")
    for line in epilog.splitlines():
        formatter.write(f"{line}\n")


_EN_OPTION_HELP_MAP: dict[str, str] = {
    "Install completion for the current shell.": "Instala el autocompletado para la shell actual.",
    "Show completion for the current shell, to copy it or customize the installation.": (
        "Muestra el script de autocompletado de la shell actual para copiarlo o personalizarlo."
    ),
    "Show this message and exit.": "Muestra este mensaje de ayuda y sale.",
}

_DETAIL_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (
        "Input should be a valid integer, unable to parse string as an integer",
        "no es un número entero válido.",
    ),
    (
        "Input should be a valid decimal, unable to parse string as a decimal",
        "no es un número decimal válido.",
    ),
    (
        "Input should be a valid number, unable to parse string as a number",
        "no es un número válido.",
    ),
    ("Input should be a valid decimal", "Debe ser un número decimal válido."),
    ("Input should be a valid integer", "Debe ser un número entero válido."),
    ("Input should be a valid number", "Debe ser un número válido."),
    ("is not a valid integer.", "no es un número entero válido."),
    ("is not a valid integer", "no es un número entero válido"),
    ("is not a valid float.", "no es un número decimal válido."),
    ("is not a valid float", "no es un número decimal válido"),
    ("is not a valid boolean.", "no es un valor booleano válido."),
    ("is not a valid boolean", "no es un valor booleano válido"),
    ("is not a valid choice", "no es una opción válida"),
    ("is not one of ", "no es uno de los valores permitidos: "),
    ("does not match the formats", "no coincide con los formatos"),
)


def _translate_detail_es(detail: str) -> str:
    import re

    text = detail.strip()
    m_range = re.match(
        r"^(.+?) is not in the range (.+)\.$",
        text,
    )
    if m_range:
        return f"{m_range.group(1)} está fuera del rango permitido ({m_range.group(2)})."
    m_small = re.match(
        r"^(.+?) is smaller than the minimum valid value (.+)\.$",
        text,
    )
    if m_small:
        return f"{m_small.group(1)} es menor que el mínimo permitido ({m_small.group(2)})."
    m_big = re.match(
        r"^(.+?) is bigger than the maximum valid value (.+)\.$",
        text,
    )
    if m_big:
        return f"{m_big.group(1)} es mayor que el máximo permitido ({m_big.group(2)})."
    m_path = re.match(r"^(Path|File|Directory) '(.+)' does not exist\.$", text)
    if m_path:
        kind = {"Path": "La ruta", "File": "El archivo", "Directory": "El directorio"}[
            m_path.group(1)
        ]
        return f"{kind} '{m_path.group(2)}' no existe."
    m_isdir = re.match(r"^File '(.+)' is a directory\.$", text)
    if m_isdir:
        return f"La ruta '{m_isdir.group(1)}' es un directorio."
    m_isfile = re.match(r"^Directory '(.+)' is a file\.$", text)
    if m_isfile:
        return f"La ruta '{m_isfile.group(1)}' es un archivo."
    for en, es in _DETAIL_REPLACEMENTS:
        if en in text:
            text = text.replace(en, es)
    return text


def _collect_visible_commands(ctx: Any, fallback_group: TyperGroup) -> list[str]:
    cmd_obj: Any = getattr(ctx, "command", None) if ctx is not None else fallback_group
    if (
        cmd_obj is None
        or not hasattr(cmd_obj, "list_commands")
        or not hasattr(cmd_obj, "get_command")
    ):
        cmd_obj = fallback_group
        ctx = None
    visible: list[str] = []
    for name in cmd_obj.list_commands(ctx):
        sub = cmd_obj.get_command(ctx, name)
        if sub is not None and not getattr(sub, "hidden", False):
            visible.append(name)
    return visible


def _collect_visible_options(ctx: Any, *, exclude_bool_flags: bool = False) -> list[str]:
    if ctx is None or not hasattr(ctx, "command"):
        return []
    opts: list[str] = []
    try:
        params = ctx.command.get_params(ctx)
    except Exception:
        return []
    for param in params:
        if getattr(param, "hidden", False):
            continue
        if exclude_bool_flags:
            td = getattr(param, "type_descriptor", None)
            if getattr(param, "is_flag", False) or getattr(td, "annotation", None) is bool:
                continue
        for flag in getattr(param, "opts", ()):
            if isinstance(flag, str) and flag.startswith("-"):
                opts.append(flag)
        for flag in getattr(param, "secondary_opts", ()):
            if isinstance(flag, str) and flag.startswith("-"):
                opts.append(flag)
    return list(dict.fromkeys(opts))


_SEMANTIC_FLAG_SUGGESTIONS: dict[str, tuple[str, ...]] = {
    "--anos": ("--plazo-meses",),
    "--años": ("--plazo-meses",),
    "--plazo": ("--plazo-meses",),
    "--plazo-anos": ("--plazo-meses",),
    "--p1": ("--potencia-p1",),
    "--p2": ("--potencia-p2",),
    "--consumo-mensual": ("--kwh",),
    "--combustible": ("--carburante",),
    "--fuel": ("--carburante",),
    "--deposito": ("--deposito-litros", "--litros"),
    "--tanque": ("--deposito-litros", "--litros"),
    "--sin-peaje": ("--sin-peajes",),
    "--evitar-peajes": ("--sin-peajes",),
    "--ev-kwh": ("--kwh-ev-mes",),
    "--ev-mes": ("--kwh-ev-mes",),
    "--solar": ("--placas-kwp",),
    "--kwp": ("--placas-kwp",),
    "--precio-actual": ("--importe-actual",),
    "--cuota-actual": ("--importe-actual",),
    "--gasto-actual": ("--importe-actual",),
    "--permanencia": ("--meses-permanencia",),
    "--permanencia-meses": ("--meses-permanencia",),
    "--multa": ("--penalizacion-baja",),
    "--penalizacion": ("--penalizacion-baja",),
    "--con-franquicia": ("--prima-franquicia",),
}

_SEMANTIC_SUBCOMMAND_SUGGESTIONS: dict[str, tuple[str, ...]] = {
    "amortizacion": ("amortizar",),
    "cambio": ("cambiar",),
    "subrogacion": ("cambiar",),
    "gasolineras": ("cerca",),
    "calefacción": ("calefaccion",),
    "descuento": ("franquicia",),
    "deducible": ("franquicia",),
}


def _build_suggested_command(
    raw_argv: list[str] | None,
    *,
    bad_token: str,
    replacement: str,
) -> str | None:
    if not raw_argv:
        return None
    from peseta_core.privacy import redact_pii

    convert_years_to_months = (
        bad_token.lower() in {"--anos", "--años", "--plazo-anos"} and replacement == "--plazo-meses"
    )
    import re

    maps_url_re = re.compile(
        r"(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.|maps\.)?google\.(?:com|es)/maps|"
        r"maps\.apple\.com|consent\.google\.com)",
        re.IGNORECASE,
    )
    replaced = False
    convert_next_year = False
    out_tokens: list[str] = []
    for tok in raw_argv:
        if maps_url_re.search(tok):
            out_tokens.append('"<MAPS_URL>"')
            convert_next_year = False
            continue
        if convert_next_year:
            convert_next_year = False
            if tok.isdigit() and 1 <= int(tok) <= 60:
                out_tokens.append(str(int(tok) * 12))
                continue
        if not replaced and tok == bad_token:
            out_tokens.append(replacement)
            replaced = True
            convert_next_year = convert_years_to_months
        elif not replaced and tok.startswith(f"{bad_token}="):
            val_part = tok.split("=", 1)[1]
            if convert_years_to_months and val_part.isdigit() and 1 <= int(val_part) <= 60:
                val_part = str(int(val_part) * 12)
            out_tokens.append(f"{replacement}={val_part}")
            replaced = True
        else:
            out_tokens.append(tok)
    if not replaced:
        return None
    cmd = "peseta " + " ".join(out_tokens)
    return redact_pii(cmd).redacted_text[:240]


def _localize_click_error(
    exc: ClickException,
    *,
    root_group: TyperGroup,
    raw_argv: list[str] | None = None,
) -> tuple[str, str, str | None]:
    """Traduce errores Click/Typer al español con sugerencias semánticas y comando listo."""
    import difflib
    import re

    default_hint = "Usa 'peseta --help', 'peseta ayuda COMANDO' o 'peseta describe COMANDO --json'."
    raw = exc.format_message().strip()
    ctx = getattr(exc, "ctx", None)

    def _takes_value_in_argv(bad_opt: str) -> bool:
        if not raw_argv:
            return False
        for i, tok in enumerate(raw_argv):
            if tok.startswith(f"{bad_opt}="):
                return True
            if tok == bad_opt and i + 1 < len(raw_argv) and not raw_argv[i + 1].startswith("-"):
                return True
        return False

    def _suggest_option(bad_opt: str) -> str | None:
        all_visible = _collect_visible_options(ctx)
        for candidate in _SEMANTIC_FLAG_SUGGESTIONS.get(bad_opt.lower(), ()):
            if candidate in all_visible:
                return candidate
        low_bad = bad_opt.lower()
        prefix_hits = sorted(
            (c for c in all_visible if c.lower().startswith(f"{low_bad}-")),
            key=len,
        )
        if prefix_hits:
            return prefix_hits[0]
        if len(bad_opt) >= 5:
            candidates = (
                _collect_visible_options(ctx, exclude_bool_flags=True)
                if _takes_value_in_argv(bad_opt)
                else all_visible
            )
            matches = difflib.get_close_matches(bad_opt, candidates, n=1, cutoff=0.65)
            if matches:
                return matches[0]
        return None

    def _suggest_command(bad_cmd: str) -> str | None:
        visible = _collect_visible_commands(ctx, root_group)
        for candidate in _SEMANTIC_SUBCOMMAND_SUGGESTIONS.get(bad_cmd.lower(), ()):
            if candidate in visible:
                return candidate
        if len(bad_cmd) >= 4:
            matches = difflib.get_close_matches(bad_cmd, visible, n=1, cutoff=0.65)
            if matches:
                return matches[0]
        return None

    if isinstance(exc, NoSuchOption):
        bad_opt = exc.option_name
        sug_opt = _suggest_option(bad_opt)
        msg = f"Opción desconocida: {bad_opt}."
        if sug_opt:
            suggested_cmd = _build_suggested_command(
                raw_argv, bad_token=bad_opt, replacement=sug_opt
            )
            hint = f"¿Quisiste decir '{sug_opt}'?"
            if (
                bad_opt.lower() in {"--anos", "--años", "--plazo-anos"}
                and sug_opt == "--plazo-meses"
            ):
                hint = f"{hint} (en meses: años x 12)"
            if suggested_cmd:
                hint = f"{hint} Reintenta: {suggested_cmd}"
            return msg, hint, suggested_cmd
        return msg, default_hint, None

    m_cmd = re.match(
        r"^No such command ['\"]([^'\"]+)['\"]\.?(?:\s+Did you mean ['\"]([^'\"]+)['\"]\?)?",
        raw,
    )
    if m_cmd:
        bad_cmd = m_cmd.group(1)
        sug_cmd = _suggest_command(bad_cmd) or m_cmd.group(2)
        msg = f"Comando desconocido: '{bad_cmd}'."
        if sug_cmd:
            suggested_cmd = _build_suggested_command(
                raw_argv, bad_token=bad_cmd, replacement=sug_cmd
            )
            hint = f"¿Quisiste decir '{sug_cmd}'?"
            if suggested_cmd:
                hint = f"{hint} Reintenta: {suggested_cmd}"
            return msg, hint, suggested_cmd
        return msg, default_hint, None

    m_miss_arg = re.match(r"^Missing argument ['\"]([^'\"]+)['\"]\.?$", raw)
    if m_miss_arg:
        return f"Falta el argumento obligatorio '{m_miss_arg.group(1)}'.", default_hint, None

    m_miss_opt = re.match(r"^Missing option (.+?)\.?$", raw)
    if m_miss_opt:
        return f"Falta la opción obligatoria {m_miss_opt.group(1)}.", default_hint, None

    m_req_n = re.match(r"^Option '([^']+)' requires (\d+) arguments?\.?$", raw)
    if m_req_n:
        count = int(m_req_n.group(2))
        noun = "argumento" if count == 1 else "argumentos"
        return f"La opción '{m_req_n.group(1)}' requiere {count} {noun}.", default_hint, None

    m_req_1 = re.match(r"^Option '([^']+)' requires an argument\.?$", raw)
    if m_req_1:
        return f"La opción '{m_req_1.group(1)}' requiere un argumento.", default_hint, None

    m_notake = re.match(r"^Option '([^']+)' does not take a value\.?$", raw)
    if m_notake:
        return f"La opción '{m_notake.group(1)}' no admite ningún valor.", default_hint, None

    m_inv_for = re.match(r"^Invalid value for ([^:]+):\s*(.+)$", raw)
    if m_inv_for:
        param_lbl = m_inv_for.group(1).strip()
        detail_es = _translate_detail_es(m_inv_for.group(2))
        return f"Valor no válido para {param_lbl}: {detail_es}", default_hint, None

    m_inv = re.match(r"^Invalid value:\s*(.+)$", raw)
    if m_inv:
        detail_es = _translate_detail_es(m_inv.group(1))
        return f"Valor no válido: {detail_es}", default_hint, None

    m_extra = re.match(r"^Got unexpected extra argument(?:\(s\)|s?) \((.+)\)$", raw)
    if m_extra:
        extra_args = m_extra.group(1).strip()
        label = (
            "Argumentos extra inesperados" if " " in extra_args else "Argumento extra inesperado"
        )
        return f"{label}: {extra_args}.", default_hint, None

    m_opt_ctx = re.match(r"^No such option:\s*(\S+)(?:\s+Did you mean\s+(.+)\?)?$", raw)
    if m_opt_ctx:
        bad_opt = m_opt_ctx.group(1)
        sug = _suggest_option(bad_opt) or (
            m_opt_ctx.group(2).strip() if m_opt_ctx.group(2) else None
        )
        msg = f"Opción desconocida: {bad_opt}."
        if sug:
            suggested_cmd = _build_suggested_command(raw_argv, bad_token=bad_opt, replacement=sug)
            hint = f"¿Quisiste decir '{sug}'?"
            if suggested_cmd:
                hint = f"{hint} Reintenta: {suggested_cmd}"
            return msg, hint, suggested_cmd
        return msg, default_hint, None

    return _translate_detail_es(raw), default_hint, None


class _PesetaRootGroup(TyperGroup):
    """Grupo raíz ligero (sin Rich) con paneles ordenados e interceptación JSON."""

    def get_params(self, ctx: "ClickContext") -> list["ClickParameter"]:
        params = super().get_params(ctx)
        for param in params:
            current_help = getattr(param, "help", None)
            if isinstance(current_help, str) and current_help in _EN_OPTION_HELP_MAP:
                cast("Any", param).help = _EN_OPTION_HELP_MAP[current_help]
        return params

    def get_help(self, ctx: "ClickContext") -> str:
        from peseta_cli._root_help import ROOT_HELP_EPILOG

        self.epilog = ROOT_HELP_EPILOG
        return super().get_help(ctx)

    def format_commands(self, ctx: "ClickContext", formatter: Any) -> None:
        grouped: dict[str, list[tuple[str, str]]] = {p: [] for p in _PANEL_ORDER}
        other: list[tuple[str, str]] = []
        for subcommand in self.list_commands(ctx):
            cmd = self.get_command(ctx, subcommand)
            if cmd is None or cmd.hidden:
                continue
            help_text = cmd.get_short_help_str(limit=max(formatter.width, 120))
            panel = getattr(cmd, "rich_help_panel", None)
            if panel in grouped:
                grouped[panel].append((subcommand, help_text))
            else:
                other.append((subcommand, help_text))

        for panel_name in _PANEL_ORDER:
            rows = grouped[panel_name]
            if rows:
                with formatter.section(panel_name):
                    formatter.write_dl(rows)
        if other:
            with formatter.section("Commands"):
                formatter.write_dl(other)

    def format_epilog(self, ctx: "ClickContext", formatter: Any) -> None:
        _write_raw_epilog(self.epilog, formatter)

    def main(
        self,
        args: Any = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        _install_cli_ergonomics(self)
        argv = list(args) if args is not None else sys.argv[1:]
        original_argv = list(argv)
        sep_idx = argv.index("--") if "--" in argv else len(argv)
        head_argv = argv[:sep_idx]
        tail_argv = argv[sep_idx:]
        no_color_flag = "--no-color" in head_argv
        no_input_flag = "--no-input" in head_argv
        has_json = "--json" in head_argv
        has_command_token = any(not tok.startswith("-") for tok in head_argv)
        strip_flags = {"--no-color", "--no-input"}
        if has_json and has_command_token:
            strip_flags.add("--json")
        if any(flag in head_argv for flag in strip_flags):
            head_argv = [item for item in head_argv if item not in strip_flags]
            argv = [*head_argv, *tail_argv]
            args = argv
        color_token = _NO_COLOR_CTX.set(True) if no_color_flag else None
        input_token = _NO_INPUT_CTX.set(True) if no_input_flag else None
        json_token = _JSON_CTX.set(True) if has_json else None
        try:
            if standalone_mode:
                try:
                    rv = super().main(
                        args=args,
                        prog_name=prog_name,
                        complete_var=complete_var,
                        standalone_mode=False,
                        windows_expand_args=windows_expand_args,
                        **extra,
                    )
                    sys.exit(rv if isinstance(rv, int) else 0)
                except typer.Exit as exc:
                    sys.exit(exc.exit_code)
                except typer.Abort:
                    if has_json:
                        import json

                        err_payload = {
                            "error": {
                                "code": "ABORTED",
                                "message": "Ejecución cancelada antes de completar el comando.",
                                "hint": "Proporciona los argumentos necesarios o usa '--no-input'.",
                            }
                        }
                        sys.stderr.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
                    else:
                        sys.stderr.write("Error: Ejecución cancelada.\n")
                    sys.exit(1)
                except NoArgsIsHelpError as exc:
                    exc.show()
                    sys.exit(exc.exit_code)
                except ClickException as exc:
                    msg_es, hint_es, suggested_cmd = _localize_click_error(
                        exc, root_group=self, raw_argv=original_argv
                    )
                    if has_json:
                        import json

                        err_obj: dict[str, Any] = {
                            "code": "VALIDATION_ERROR",
                            "message": msg_es,
                            "hint": hint_es,
                        }
                        if suggested_cmd:
                            err_obj["suggested_command"] = suggested_cmd
                        err_payload = {"error": err_obj}
                        sys.stderr.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
                    else:
                        sys.stderr.write(f"Error: {msg_es}\n")
                        if hint_es:
                            sys.stderr.write(f"Sugerencia: {hint_es}\n")
                    sys.exit(exc.exit_code)
            return super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=standalone_mode,
                windows_expand_args=windows_expand_args,
                **extra,
            )
        finally:
            if color_token is not None:
                _NO_COLOR_CTX.reset(color_token)
            if input_token is not None:
                _NO_INPUT_CTX.reset(input_token)
            if json_token is not None:
                _JSON_CTX.reset(json_token)


class _PesetaHelpCommand(TyperCommand):
    """Carga el epílogo extendido del comando bajo demanda únicamente al renderizar `--help`."""

    def get_help(self, ctx: "ClickContext") -> str:
        from peseta_cli.help_catalog import format_command_epilog

        self.epilog = format_command_epilog(self.name or "")
        return super().get_help(ctx)

    def format_epilog(self, ctx: "ClickContext", formatter: Any) -> None:
        _write_raw_epilog(self.epilog, formatter)


class _PesetaHelpGroup(TyperGroup):
    """Carga el epílogo extendido de un grupo únicamente al renderizar `--help`."""

    def get_help(self, ctx: "ClickContext") -> str:
        from peseta_cli.help_catalog import format_command_epilog

        self.epilog = format_command_epilog(self.name or "")
        return super().get_help(ctx)

    def format_epilog(self, ctx: "ClickContext", formatter: Any) -> None:
        _write_raw_epilog(self.epilog, formatter)


class _GasDualGroup(_PesetaHelpGroup):
    """Permite `peseta gas [ENTRADA]` plano y conserva `peseta gas simulate` oculto."""

    def get_params(self, ctx: "ClickContext") -> list["ClickParameter"]:
        params = super().get_params(ctx)
        if ctx.command is not self:
            return [p for p in params if p.name != "entrada"]
        return params

    def collect_usage_pieces(self, ctx: "ClickContext") -> list[str]:
        return TyperCommand.collect_usage_pieces(cast("TyperCommand", self), ctx)

    def parse_args(self, ctx: "ClickContext", args: list[str]) -> list[str]:
        if args and args[0] in self.commands:
            saved = self.params
            self.params = [p for p in saved if p.name != "entrada"]
            try:
                return super().parse_args(ctx, args)
            finally:
                self.params = saved
        saved_interspersed = ctx.allow_interspersed_args
        ctx.allow_interspersed_args = True
        try:
            return TyperCommand.parse_args(cast("TyperCommand", self), ctx, args)
        finally:
            ctx.allow_interspersed_args = saved_interspersed


class _SegurosDualGroup(_PesetaHelpGroup):
    """Permite `peseta seguros [PDF]` plano y los subcomandos `comparar` y `baja`."""

    def get_params(self, ctx: "ClickContext") -> list["ClickParameter"]:
        params = super().get_params(ctx)
        if ctx.command is not self:
            return [p for p in params if p.name != "pdf_actual"]
        return params

    def collect_usage_pieces(self, ctx: "ClickContext") -> list[str]:
        return TyperCommand.collect_usage_pieces(cast("TyperCommand", self), ctx)

    def parse_args(self, ctx: "ClickContext", args: list[str]) -> list[str]:
        if args and args[0] in self.commands:
            saved = self.params
            self.params = [p for p in saved if p.name != "pdf_actual"]
            try:
                return super().parse_args(ctx, args)
            finally:
                self.params = saved
        saved_interspersed = ctx.allow_interspersed_args
        ctx.allow_interspersed_args = True
        try:
            return TyperCommand.parse_args(cast("TyperCommand", self), ctx, args)
        finally:
            ctx.allow_interspersed_args = saved_interspersed


class _RutaDualGroup(_PesetaHelpGroup):
    """Permite `peseta ruta [ORIGEN] [DESTINO]` plano y el subcomando `peseta ruta cerca`."""

    def get_params(self, ctx: "ClickContext") -> list["ClickParameter"]:
        params = super().get_params(ctx)
        if ctx.command is not self:
            return [p for p in params if p.name not in {"origen", "destino"}]
        return params

    def collect_usage_pieces(self, ctx: "ClickContext") -> list[str]:
        return TyperCommand.collect_usage_pieces(cast("TyperCommand", self), ctx)

    def parse_args(self, ctx: "ClickContext", args: list[str]) -> list[str]:
        if args and args[0] in self.commands:
            saved = self.params
            self.params = [p for p in saved if p.name not in {"origen", "destino"}]
            try:
                return super().parse_args(ctx, args)
            finally:
                self.params = saved
        saved_interspersed = ctx.allow_interspersed_args
        ctx.allow_interspersed_args = True
        try:
            return TyperCommand.parse_args(cast("TyperCommand", self), ctx, args)
        finally:
            ctx.allow_interspersed_args = saved_interspersed


app = typer.Typer(
    cls=_PesetaRootGroup,
    name="peseta",
    help="Auditor y optimizador local-first de gastos fijos, suministros y rutas en España.",
    no_args_is_help=False,
    rich_markup_mode=None,
)
electricity_app = typer.Typer(
    name="electricity",
    help="Alias legacy de 'peseta luz'.",
    no_args_is_help=True,
    hidden=True,
    rich_markup_mode=None,
)
fuel_app = typer.Typer(
    name="fuel",
    help="Alias legacy de 'peseta ruta'.",
    no_args_is_help=True,
    hidden=True,
    rich_markup_mode=None,
)
insurance_app = typer.Typer(
    name="insurance",
    help="Alias legacy de 'peseta seguros'.",
    no_args_is_help=True,
    hidden=True,
    rich_markup_mode=None,
)
gas_app = typer.Typer(
    cls=_GasDualGroup,
    name="gas",
    help="Simula tarifas de Gas Natural (RL.1/RL.2/RL.3, TUR BOE e IEH).",
    no_args_is_help=False,
    rich_markup_mode=None,
)
seguros_app = typer.Typer(
    cls=_SegurosDualGroup,
    name="seguros",
    help="Audita pólizas PDF, compara renovaciones y genera cartas de baja art. 22 LCS.",
    no_args_is_help=False,
    rich_markup_mode=None,
)
perfil_app = typer.Typer(
    cls=_PesetaHelpGroup,
    name="perfil",
    help="Gestiona tus preferencias locales (territorio, bono social, vehículo y potencia).",
    no_args_is_help=False,
    rich_markup_mode=None,
)
mcp_app = typer.Typer(
    cls=_PesetaHelpGroup,
    name="mcp",
    help="Servidor MCP stdio e instalador seguro de configuración.",
    no_args_is_help=True,
    rich_markup_mode=None,
)
skill_app = typer.Typer(
    cls=_PesetaHelpGroup,
    name="skill",
    help="Skill portable (SKILL.md) e instalador para agentes.",
    no_args_is_help=True,
    rich_markup_mode=None,
)
models_app = typer.Typer(
    cls=_PesetaHelpGroup,
    name="models",
    help="Descarga y verifica modelos locales opcionales (SHA-256).",
    no_args_is_help=True,
    rich_markup_mode=None,
)
hipoteca_app = typer.Typer(
    cls=_PesetaHelpGroup,
    name="hipoteca",
    help="Analiza bonificaciones, amortización parcial y cambio hipotecario (BdE).",
    no_args_is_help=True,
    rich_markup_mode=None,
)

ruta_app = typer.Typer(
    cls=_RutaDualGroup,
    name="ruta",
    help="Optimiza repostaje en ruta, búsqueda local (`cerca`) o recarga EV.",
    no_args_is_help=False,
    rich_markup_mode=None,
)
app.add_typer(gas_app, name="gas", rich_help_panel=_PANEL_MAIN)
app.add_typer(ruta_app, name="ruta", rich_help_panel=_PANEL_MAIN)
app.add_typer(seguros_app, name="seguros", rich_help_panel=_PANEL_MAIN)
app.add_typer(hipoteca_app, name="hipoteca", rich_help_panel=_PANEL_MAIN)
app.add_typer(perfil_app, name="perfil", rich_help_panel=_PANEL_PROFILE)
app.add_typer(mcp_app, name="mcp", rich_help_panel=_PANEL_AGENTS)
app.add_typer(skill_app, name="skill", rich_help_panel=_PANEL_AGENTS)
app.add_typer(models_app, name="models", rich_help_panel=_PANEL_AGENTS)

# Alias legacy ocultos (100% compatibles con v0.2.0)
app.add_typer(electricity_app, name="electricity", hidden=True)
app.add_typer(fuel_app, name="fuel", hidden=True)
app.add_typer(insurance_app, name="insurance", hidden=True)


def _stdin_is_tty() -> bool:
    """Comprueba si la entrada estándar actual está conectada a una terminal TTY."""
    return bool(sys.stdin.isatty())


def _is_non_interactive(no_input: bool) -> bool:
    """Devuelve True cuando --no-input está activo o stdin no es una terminal TTY."""
    return no_input or _NO_INPUT_CTX.get() or not _stdin_is_tty()


def _fail(
    message: str,
    *,
    code: int,
    error_code: str,
    hint: str,
    json_output: bool = False,
    details: dict[str, Any] | None = None,
    cause: Exception | None = None,
) -> NoReturn:
    """Emite error estructurado en stderr (JSON si --json) garantizando stdout vacío."""
    json_output = _json_enabled(json_output)
    if json_output:
        import json

        err_obj: dict[str, Any] = {"code": error_code, "message": message, "hint": hint}
        if details is not None:
            err_obj["details"] = details
        payload = {"error": err_obj}
        sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        suffix = ""
        if details and details.get("summary") and str(details["summary"]) not in message:
            suffix = f" [{details['summary']}]"
        typer.echo(f"Error: {message}{suffix} {hint}", err=True)
    if cause is not None:
        raise typer.Exit(code=code) from cause
    raise typer.Exit(code=code)


def _fail_rate_limited(
    exc: "VpsRateLimitedError",
    *,
    service_label: str,
    json_output: bool,
) -> NoReturn:
    """Emite error HTTP 429 estructurado con Retry-After sin duplicar redacción."""
    message = f"Límite de peticiones alcanzado en {service_label} (HTTP 429)."
    hint = (
        f"Reintenta en {exc.retry_after_seconds} segundos."
        if exc.retry_after_seconds is not None
        else "Espera unos segundos antes de reintentar."
    )
    _fail(
        message,
        code=1,
        error_code="rate_limited",
        hint=hint,
        json_output=json_output,
        cause=exc,
    )


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option("--version", help="Muestra la versión instalada y sale.", is_eager=True),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Abre la TUI interactiva en modo --demo 100% offline."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option(
            "--no-input",
            help="Fuerza modo no interactivo (evita abrir la TUI o esperar entrada).",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Formatea errores de nivel raíz en JSON sobre stderr."),
    ] = False,
    no_color: Annotated[
        bool,
        typer.Option("--no-color", help="Desactiva colores ANSI en la salida de terminal."),
    ] = False,
) -> None:
    """Callback principal de la CLI de peseta."""
    if no_color:
        _NO_COLOR_CTX.set(True)
    if version:
        typer.echo(f"peseta {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is not None:
        return
    if demo:
        if _is_non_interactive(no_input):
            _fail(
                "La interfaz interactiva TUI (--demo) requiere una terminal TTY.",
                code=2,
                error_code="NON_INTERACTIVE_TTY_REQUIRED",
                hint=(
                    "Usa 'peseta luz --demo --json', 'peseta ruta --demo --json' "
                    "o retira '--no-input'."
                ),
                json_output=json_output,
            )
        if json_output:
            _fail(
                "No puedes combinar --demo y --json en el comando raíz.",
                code=2,
                error_code="CONFLICTING_OPTIONS",
                hint=(
                    "Usa 'peseta luz --demo --json', 'peseta gas --demo --json', "
                    "'peseta ruta --demo --json', 'peseta telco --demo --json', "
                    "'peseta seguros comparar --demo --json', "
                    "'peseta hipoteca bonificaciones --demo --json' "
                    "o 'peseta informe --demo --json'."
                ),
                json_output=True,
            )
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=True).run()
        raise typer.Exit()
    if _is_non_interactive(no_input):
        _fail(
            "Se invocó 'peseta' sin comando en entorno no interactivo.",
            code=2,
            error_code="MISSING_COMMAND",
            hint=(
                "Usa 'peseta --help', 'peseta describe --json' o un subcomando "
                "(ej. 'peseta luz --demo --json')."
            ),
            json_output=json_output,
        )
    typer.echo(ctx.get_help())
    raise typer.Exit()


def _write_markdown_report(path: Path, markdown: str) -> None:
    """Guarda un informe Markdown UTF-8 creando el directorio padre si hace falta."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")


def _parse_optional_iso_date(raw: str | None) -> "date | None":
    if raw is None:
        return None
    from datetime import date

    from peseta_core.gas import GasError

    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise GasError(f"Fecha inválida {raw!r}; usa formato ISO YYYY-MM-DD.") from exc


def _sniff_csv_role(path: Path) -> Literal["hourly", "maximeter"]:
    """Distingue CSV horario de Datadis frente a CSV cuartohorario de maxímetro."""
    header = path.read_bytes()[:512].decode("utf-8", errors="ignore").lower()
    if "potencia" in header and "consumo" not in header and "kwh" not in header:
        return "maximeter"
    return "hourly"


def _resolve_luz_entrada(
    entrada: str | None,
    *,
    qr: str | None,
    pdf: Path | None,
    datadis_hourly: Path | None,
    datadis_maximeter: Path | None,
    json_output: bool = False,
) -> tuple[str | None, Path | None, Path | None, Path | None]:
    """Autodetecta el tipo de entrada posicional para `peseta luz`."""
    if entrada is None:
        return qr, pdf, datadis_hourly, datadis_maximeter

    cleaned = entrada.strip()
    if cleaned.startswith(("http://", "https://")):
        if qr is not None and qr != cleaned:
            _fail(
                "Entrada posicional y --qr especifican URLs distintas.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Pasa solo el argumento posicional o solo '--qr'.",
                json_output=json_output,
            )
        return cleaned, pdf, datadis_hourly, datadis_maximeter

    candidate = Path(cleaned)
    suffix = candidate.suffix.lower()
    if suffix == ".pdf":
        if not candidate.is_file():
            _fail(
                f"No se encontró el PDF '{entrada}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta al archivo PDF o usa '--demo'.",
                json_output=json_output,
            )
        if pdf is not None and pdf != candidate:
            _fail(
                "Entrada posicional y --pdf especifican archivos distintos.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Pasa la ruta del PDF una única vez.",
                json_output=json_output,
            )
        return qr, candidate, datadis_hourly, datadis_maximeter

    if suffix == ".txt":
        if not candidate.is_file():
            _fail(
                f"No se encontró el archivo QR '{entrada}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta al archivo .txt o pasa la URL directa.",
                json_output=json_output,
            )
        if qr is not None and qr != cleaned:
            _fail(
                "Entrada posicional y --qr especifican archivos distintos.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Pasa la ruta .txt una única vez.",
                json_output=json_output,
            )
        return cleaned, pdf, datadis_hourly, datadis_maximeter

    if suffix == ".csv":
        if not candidate.is_file():
            _fail(
                f"No se encontró el CSV Datadis '{entrada}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta del CSV exportado de Datadis.",
                json_output=json_output,
            )
        if _sniff_csv_role(candidate) == "maximeter":
            if datadis_maximeter is not None and datadis_maximeter != candidate:
                _fail(
                    "Entrada CSV duplica --maximetro.",
                    code=2,
                    error_code="CONFLICTING_INPUTS",
                    hint="Indica el CSV de maxímetro una única vez.",
                    json_output=json_output,
                )
            return qr, pdf, datadis_hourly, candidate
        if datadis_hourly is not None and datadis_hourly != candidate:
            _fail(
                "Entrada CSV duplica --csv/--datadis-hourly.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Indica el CSV horario una única vez.",
                json_output=json_output,
            )
        return qr, pdf, candidate, datadis_maximeter

    if candidate.is_file():
        head_bytes = candidate.read_bytes()[:64]
        if head_bytes.startswith(b"%PDF"):
            return qr, candidate, datadis_hourly, datadis_maximeter
        head_text = head_bytes.decode("utf-8", errors="ignore").lstrip()
        if head_text.startswith(("http://", "https://")):
            return cleaned, pdf, datadis_hourly, datadis_maximeter

    _fail(
        f"No se reconoce el formato de '{entrada}'.",
        code=2,
        error_code="UNSUPPORTED_INPUT_FORMAT",
        hint="Usa una URL QR CNMC, un archivo .pdf, .csv (Datadis) o .txt.",
        json_output=json_output,
    )


def _print_rich_summary(bundle: "ElectricitySimulationBundle") -> None:
    """Renderiza el resumen legible de electricidad en terminal sin --json."""
    from rich.table import Table

    console = make_console()
    out = bundle.output
    report = out.report

    proj = " (proyección anual)" if out.is_annual_projection else ""
    console.print(f"[bold cyan]{bundle.profile_label}[/bold cyan]")
    fresh = out.catalog_updated_at.strftime("%Y-%m-%d") if out.catalog_updated_at else "N/D"
    geo_txt = f" · REE geo_id={out.ree_geo_id}" if out.ree_geo_id is not None else ""
    _terr_labels = {
        "PENINSULA_BALEARES": "Baleares" if out.ree_geo_id == 8743 else "Península/Baleares",
        "CANARIAS": "Canarias",
        "CEUTA": "Ceuta",
        "MELILLA": "Melilla",
    }
    terr_txt = _terr_labels.get(out.territory, out.territory)
    console.print(
        f"Periodo: {out.start_date} .. {out.end_date} ({out.billing_days} días · {terr_txt}"
        f"{geo_txt}) · Catálogo: [bold]{out.catalog_source}[/bold] ({fresh})"
    )
    console.print(
        f"Gasto base: [bold]{report.baseline_total_eur:.2f} EUR[/bold] · "
        f"Anualizado{proj}: [bold]{report.baseline_annualized_eur:.2f} EUR/año[/bold]"
    )

    table = Table(title="Comparativa 2.0TD (catálogo CNMC + PVPC)", padding=(0, 1))
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Comerc.", overflow="fold")
    table.add_column("Tarifa", overflow="fold")
    table.add_column("Modo", overflow="fold")
    table.add_column("Perm", justify="right", no_wrap=True)
    table.add_column("Per.€", justify="right", no_wrap=True)
    table.add_column("Año €", justify="right", no_wrap=True)
    table.add_column("Ahorro", justify="right", no_wrap=True)

    mode_labels = {
        "fixed_24h": "Fija 24h",
        "three_periods": "3 tramos",
        "indexed": "Indexada",
        "pvpc": "PVPC",
    }
    for item in report.comparisons:
        perm_txt = f"{item.permanence_months}m" if item.permanence_months > 0 else "No"
        table.add_row(
            str(item.rank),
            item.marketer,
            item.tariff_name,
            mode_labels.get(item.mode, item.mode),
            perm_txt,
            f"{item.simulated_total_eur:.2f}",
            f"{item.annualized_eur:.2f}",
            f"{item.savings_annual_eur:+.2f}",
        )
    console.print(table)

    power = report.power_recommendation
    tariff_sav = (
        max(Decimal("0.00"), report.best_offer.savings_annual_eur)
        if report.best_offer is not None
        else Decimal("0.00")
    )
    power_sav = max(Decimal("0.00"), power.estimated_annual_savings_eur)
    combined_sav = tariff_sav + power_sav
    console.print(
        f"Potencia: {power.current_p1_kw}/{power.current_p2_kw} kW → "
        f"[bold]{power.recommended_p1_kw}/{power.recommended_p2_kw} kW[/bold] "
        f"(confianza: [bold]{power.confidence}[/bold], "
        f"ahorro estimado: {power.estimated_annual_savings_eur:.2f} EUR/año)"
    )
    console.print(
        f"[bold green]Ahorro anual combinado:[/bold green] Tarifa {tariff_sav:.2f} EUR + "
        f"Potencia ({power.confidence}) {power_sav:.2f} EUR = "
        f"[bold]{combined_sav:.2f} EUR/año[/bold]"
    )
    if out.power_optimization is not None:
        popt = out.power_optimization
        action_labels = {
            "downsize": "Bajar potencia",
            "upsize": "Subir potencia",
            "adjust": "Ajustar P1/P2",
            "optimal": "Óptima (sin cambio)",
        }
        gran_lbl = "cuartohorario 15m" if popt.granularity == "quarter_hourly" else "horario 60m"
        pb_line = (
            f"Amortización: {popt.payback_months:.1f} meses"
            if popt.payback_months is not None
            else "Amortización: N/A"
        )
        console.print("[bold cyan]Optimización de Potencia P1/P2[/bold cyan]")
        console.print(
            f"  Origen: {popt.distributor} ({gran_lbl}, margen {popt.safety_margin_pct:.1f}%) · "
            f"Acción: [bold]{action_labels.get(popt.action, popt.action)}[/bold]"
        )
        console.print(
            f"  Picos: P1 {popt.observed_max_p1_kw:.2f} kW · P2 {popt.observed_max_p2_kw:.2f} kW · "
            f"Rec.: {popt.recommended_p1_kw:.1f}/{popt.recommended_p2_kw:.1f} kW"
        )
        console.print(
            f"  Coste cambio (RD 1955/2000): {popt.change_cost_eur:.2f} EUR · "
            f"Impacto: {popt.annual_savings_eur:+.2f} EUR/año · {pb_line}"
        )
        if popt.reference_tariff_name:
            reg_txt = (
                f" (en tarifa regulada PVPC: {popt.regulated_annual_savings_eur:+.2f} EUR/año)"
                if popt.regulated_annual_savings_eur is not None
                else ""
            )
            console.print(
                f"  Base potencia: {popt.reference_tariff_name} "
                f"({popt.power_p1_eur_kw_year:.2f}/{popt.power_p2_eur_kw_year:.2f} €/kW·año)"
                f"{reg_txt}"
            )
    if out.best_simulation is not None and out.best_simulation.surplus_kwh > Decimal("0"):
        sim_best = out.best_simulation
        vb_extra = ""
        if out.virtual_battery_enabled and sim_best.mode != "pvpc":
            vb_extra = (
                f" · Batería virtual: -{sim_best.virtual_battery_applied_eur:.2f} EUR "
                f"(cuota {sim_best.virtual_battery_fee_eur:.2f} EUR, "
                f"hucha {sim_best.virtual_battery_wallet_credit_eur:.2f} EUR)"
            )
        console.print(
            f"Excedentes solares (RD 244/2019): {sim_best.surplus_kwh:.2f} kWh · "
            f"Compensación aplicada: [bold green]-{sim_best.surplus_compensation_eur:.2f} EUR"
            f"[/bold green]{vb_extra}"
        )
    if out.ev_home_charging_kwh > Decimal("0"):
        console.print(
            f"Recarga EV doméstica añadida en P3 valle: "
            f"[bold]+{out.ev_home_charging_kwh:.2f} kWh[/bold]"
        )
    if out.ev_charging_simulation is not None:
        ev_s = out.ev_charging_simulation
        console.print(
            f"EV valle P3 ({ev_s.charger_power_kw:.1f} kW): "
            f"pico P2 {ev_s.baseline_max_p2_kw:.2f} -> {ev_s.projected_max_p2_kw:.2f} kW "
            f"({ev_s.p2_advice})"
        )
        console.print(
            f"Coste por 100 km: casa P3 {ev_s.home_p3_eur_per_100km:.2f} EUR · "
            f"rápida pública {ev_s.public_fast_eur_per_100km:.2f} EUR · "
            f"gasolina {ev_s.gasoline_eur_per_100km:.2f} EUR"
        )
    if out.solar_simulation is not None:
        sol = out.solar_simulation
        pb_txt = f" · Payback: {sol.payback_years:.1f} años" if sol.payback_years else ""
        console.print(
            f"Solar CTE zona {sol.solar_zone} ({sol.installed_kwp:.2f} kWp): "
            f"autoconsumo {sol.kwh_direct_self_consumption:.0f} kWh "
            f"({sol.self_consumption_pct:.1f}%), cobertura {sol.solar_coverage_pct:.1f}%, "
            f"excedentes {sol.kwh_surplus_exported:.0f} kWh"
        )
        console.print(
            f"Ahorro solar est.: [bold green]{sol.annual_savings_eur:.2f} EUR/año[/bold green]"
            f"{pb_txt}"
        )
    if out.catalog_source == "cnmc_live":
        console.print("[dim]Fuente ofertas: Comparador de Ofertas CNMC (CC BY-SA 4.0).[/dim]")

    if out.projection_note:
        console.print(f"[yellow]Nota: {out.projection_note}[/yellow]")
    for warning in out.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


def _execute_electricity(
    *,
    entrada: str | None = None,
    qr: str | None = None,
    pdf: Path | None = None,
    datadis_hourly: Path | None = None,
    datadis_maximeter: Path | None = None,
    kwh_p1: Decimal | None = None,
    kwh_p2: Decimal | None = None,
    kwh_p3: Decimal | None = None,
    dias: int = 30,
    importe_actual: Decimal | None = None,
    power_p1: Decimal | None = None,
    power_p2: Decimal | None = None,
    margen_potencia_pct: Decimal | None = None,
    postal_code: str | None = None,
    territorio: str | None = None,
    bono_social: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    top_n: int = 10,
    sin_permanencia: bool = False,
    solo_regulada: bool = False,
    incluir_locales: bool = False,
    excedentes_kwh: Decimal = Decimal("0"),
    bateria_virtual: bool = False,
    cuota_bateria_virtual: Decimal = Decimal("0.00"),
    km_mensuales_ev: Decimal = Decimal("0"),
    consumo_ev: Decimal | None = None,
    kwh_ev_mes: Decimal = Decimal("0"),
    potencia_cargador_kw: Decimal = Decimal("3.7"),
    placas_kwp: Decimal = Decimal("0"),
    zona_solar: str | None = None,
    precio_excedente: Decimal | None = None,
    coste_instalacion_eur: Decimal | None = None,
    bateria_kwh: Decimal = Decimal("0"),
    demo: bool = False,
    json_output: bool = False,
    offline: bool = False,
    verify_detour: bool = False,
    report_md: Path | None = None,
    open_tui: bool = False,
    no_input: bool = False,
) -> None:
    if json_output and open_tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if open_tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    qr, pdf, datadis_hourly, datadis_maximeter = _resolve_luz_entrada(
        entrada,
        qr=qr,
        pdf=pdf,
        datadis_hourly=datadis_hourly,
        datadis_maximeter=datadis_maximeter,
        json_output=json_output,
    )
    has_manual = (
        kwh_p1 is not None
        or kwh_p2 is not None
        or kwh_p3 is not None
        or km_mensuales_ev > Decimal("0")
    )
    if not demo and qr is None and pdf is None and datadis_hourly is None and not has_manual:
        _fail(
            "Debes indicar entrada (QR CNMC, PDF, CSV Datadis), --kwh-p1/--kwh-p2/--kwh-p3 "
            "o --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint="Ejemplo rápido: 'peseta luz --demo --json' o 'peseta ayuda luz'.",
            json_output=json_output,
        )
    if (power_p1 is not None and power_p1 <= Decimal("0")) or (
        power_p2 is not None and power_p2 <= Decimal("0")
    ):
        _fail(
            "Las potencias contratadas P1 y P2 deben ser mayores que 0 kW.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Indica valores positivos en kW (ej. --potencia-p1 4.6).",
            json_output=json_output,
        )
    if margen_potencia_pct is not None and (
        margen_potencia_pct < Decimal("0") or margen_potencia_pct > Decimal("50")
    ):
        _fail(
            "El margen de seguridad de potencia debe estar entre 0% y 50%.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--margen-potencia-pct 15'.",
            json_output=json_output,
        )
    if dias < 1 or top_n < 1:
        _fail(
            "--dias y --top deben ser mayores o iguales que 1.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Indica enteros positivos (ej. --dias 30 --top 10).",
            json_output=json_output,
        )
    for val in (
        kwh_p1,
        kwh_p2,
        kwh_p3,
        importe_actual,
        excedentes_kwh,
        cuota_bateria_virtual,
        km_mensuales_ev,
    ):
        if val is not None and val < Decimal("0"):
            _fail(
                "Los consumos en kWh, excedentes solares, cuota de batería virtual, km EV y el "
                "importe actual no pueden ser negativos.",
                code=2,
                error_code="INVALID_PARAMETER",
                hint=(
                    "Revisa --kwh-p1/--kwh-p2/--kwh-p3, --excedentes-kwh, "
                    "--cuota-bateria-virtual, --km-mensuales-ev y --importe-actual."
                ),
                json_output=json_output,
            )
    if consumo_ev is not None and consumo_ev <= Decimal("0"):
        _fail(
            "El consumo EV (--consumo-ev) debe ser mayor que 0 kWh/100km.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--consumo-ev 17.0'.",
            json_output=json_output,
        )
    for _val in (
        power_p1,
        power_p2,
        margen_potencia_pct,
        kwh_p1,
        kwh_p2,
        kwh_p3,
        importe_actual,
        excedentes_kwh,
        cuota_bateria_virtual,
        km_mensuales_ev,
        consumo_ev,
        kwh_ev_mes,
        potencia_cargador_kw,
        placas_kwp,
        precio_excedente,
        coste_instalacion_eur,
        bateria_kwh,
    ):
        if _val is not None and (not _val.is_finite() or abs(_val) > Decimal("10000000")):
            _fail(
                "Hay un parámetro numérico fuera de rango o no finito.",
                code=2,
                error_code="INVALID_PARAMETER",
                hint="Revisa los valores numéricos introducidos e inténtalo de nuevo.",
                json_output=json_output,
            )
    if placas_kwp > Decimal("0") and datadis_hourly is None:
        _fail(
            "La simulación solar (--placas-kwp) requiere una curva horaria (--csv).",
            code=2,
            error_code="MISSING_CSV_FOR_SOLAR",
            hint="Añade '--csv curva.csv' junto a '--placas-kwp'.",
            json_output=json_output,
        )
    if placas_kwp < Decimal("0") or placas_kwp > Decimal("100"):
        _fail(
            "La potencia solar (--placas-kwp) debe estar entre 0 y 100 kWp.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--placas-kwp 4.0'.",
            json_output=json_output,
        )
    if bateria_kwh < Decimal("0") or bateria_kwh > Decimal("200"):
        _fail(
            "La batería solar (--bateria-kwh) debe estar entre 0 y 200 kWh.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--bateria-kwh 5.0'.",
            json_output=json_output,
        )
    if kwh_ev_mes < Decimal("0"):
        _fail(
            "Los kWh mensuales de EV (--kwh-ev-mes) no pueden ser negativos.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--kwh-ev-mes 250'.",
            json_output=json_output,
        )
    if potencia_cargador_kw < Decimal("0.5") or potencia_cargador_kw > Decimal("22"):
        _fail(
            "La potencia del cargador EV (--potencia-cargador-kw) debe estar entre 0,5 y 22 kW.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--potencia-cargador-kw 3.7'.",
            json_output=json_output,
        )
    if (precio_excedente is not None and precio_excedente < Decimal("0")) or (
        coste_instalacion_eur is not None and coste_instalacion_eur < Decimal("0")
    ):
        _fail(
            "El precio de excedente y el coste de instalación solar no pueden ser negativos.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Revisa --precio-excedente y --coste-instalacion-eur.",
            json_output=json_output,
        )
    if zona_solar is not None:
        from peseta_core.electricity import ElectricityError as _ElecErr
        from peseta_core.energy.solar_ev_sim import normalize_solar_zone

        try:
            normalize_solar_zone(zona_solar)
        except _ElecErr as exc:
            _fail(
                str(exc),
                code=2,
                error_code="INVALID_PARAMETER",
                hint="Valores permitidos para --zona-solar: I, II, III, IV o V.",
                json_output=json_output,
                cause=exc,
            )

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.clients.errors import VpsRateLimitedError
    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_core.electricity import ElectricityError
    from peseta_core.privacy import PiiLeakError
    from peseta_core.profile import ProfileValidationError

    try:
        bundle = run_electricity_simulation(
            demo=demo,
            qr_input=qr,
            pdf_invoice_path=pdf,
            datadis_hourly_path=datadis_hourly,
            datadis_maximeter_path=datadis_maximeter,
            kwh_p1=kwh_p1,
            kwh_p2=kwh_p2,
            kwh_p3=kwh_p3,
            billing_days=dias,
            current_bill_eur=importe_actual,
            power_p1_kw=power_p1,
            power_p2_kw=power_p2,
            power_margin_pct=margen_potencia_pct,
            postal_code=postal_code,
            territorio=territorio,
            bono_social=bono_social,
            offline=offline,
            top_n=top_n,
            sin_permanencia=sin_permanencia,
            solo_regulada=solo_regulada,
            incluir_locales=incluir_locales,
            excedentes_kwh=excedentes_kwh,
            bateria_virtual=bateria_virtual,
            cuota_bateria_virtual_eur_mes=cuota_bateria_virtual,
            km_mensuales_ev=km_mensuales_ev,
            consumo_ev_kwh_100km=consumo_ev,
            kwh_ev_mes=kwh_ev_mes,
            potencia_cargador_kw=potencia_cargador_kw,
            placas_kwp=placas_kwp,
            zona_solar=zona_solar,
            precio_excedente=precio_excedente,
            coste_instalacion_solar_eur=coste_instalacion_eur,
            bateria_solar_kwh=bateria_kwh,
            ai_provider=provider,
            ai_model=model,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(report_md, render_markdown_report(electricity=bundle.output))
    except VpsRateLimitedError as exc:
        _fail_rate_limited(
            exc,
            service_label="el servidor eléctrico",
            json_output=json_output,
        )
    except InvalidOperation as exc:
        _fail(
            "Valor numérico inválido o fuera de rango.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Revisa los valores numéricos introducidos.",
            json_output=json_output,
            cause=exc,
        )
    except (
        ElectricityError,
        AiPipelineError,
        PiiLeakError,
        ProfileValidationError,
        ValueError,
        OSError,
    ) as exc:
        _fail(
            f"Error en simulación eléctrica: {exc}",
            code=1,
            error_code="ELECTRICITY_SIMULATION_FAILED",
            hint="Verifica la entrada, la conexión de red o usa '--offline' / '--demo'.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(bundle.output.model_dump_json(indent=2) + "\n")
        return

    if open_tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, bundle=bundle, initial_tab="tab-electricity").run()
        return

    _print_rich_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


@app.command("luz", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_MAIN)
def luz_command(
    entrada: Annotated[
        str | None,
        typer.Argument(
            help="URL QR CNMC, PDF sin QR, CSV Datadis (.csv) o archivo .txt del QR.",
        ),
    ] = None,
    qr: Annotated[
        str | None,
        typer.Option("--qr", help="URL del QR oficial CNMC o ruta a archivo .txt."),
    ] = None,
    pdf: Annotated[
        Path | None,
        typer.Option(
            "--pdf",
            exists=True,
            dir_okay=False,
            help="Factura eléctrica PDF sin QR (requiere peseta[ai]).",
        ),
    ] = None,
    csv_horario: Annotated[
        Path | None,
        typer.Option(
            "--csv",
            "--datadis-hourly",
            exists=True,
            dir_okay=False,
            help=(
                "CSV horario/cuartohorario (Datadis, i-DE, e-distribución, UFD, E-REDES; "
                "sin almacenar CUPS)."
            ),
        ),
    ] = None,
    maximetro: Annotated[
        Path | None,
        typer.Option(
            "--maximetro",
            "--datadis-maximeter",
            exists=True,
            dir_okay=False,
            help="CSV cuartohorario de maxímetro (kW) de Datadis.",
        ),
    ] = None,
    kwh_p1: Annotated[
        Decimal | None,
        typer.Option("--kwh-p1", help="Consumo manual en periodo punta P1 (kWh)."),
    ] = None,
    kwh_p2: Annotated[
        Decimal | None,
        typer.Option("--kwh-p2", help="Consumo manual en periodo llano P2 (kWh)."),
    ] = None,
    kwh_p3: Annotated[
        Decimal | None,
        typer.Option("--kwh-p3", help="Consumo manual en periodo valle P3 (kWh)."),
    ] = None,
    dias: Annotated[
        int,
        typer.Option("--dias", "--days", help="Días del periodo para simulación manual."),
    ] = 30,
    importe_actual: Annotated[
        Decimal | None,
        typer.Option("--importe-actual", help="Importe actual de factura para comparar (EUR)."),
    ] = None,
    potencia_p1: Annotated[
        Decimal | None,
        typer.Option("--potencia-p1", "--power-p1", "--p1", help="Potencia contratada P1 (kW)."),
    ] = None,
    potencia_p2: Annotated[
        Decimal | None,
        typer.Option("--potencia-p2", "--power-p2", "--p2", help="Potencia contratada P2 (kW)."),
    ] = None,
    margen_potencia_pct: Annotated[
        Decimal | None,
        typer.Option(
            "--margen-potencia-pct",
            help="Margen de seguridad P1/P2 en % (defecto: 15% horario, 5% cuartohorario).",
        ),
    ] = None,
    cp: Annotated[
        str | None,
        typer.Option("--cp", "--postal-code", help="Código postal del suministro."),
    ] = None,
    territorio: Annotated[
        str | None,
        typer.Option(
            "--territorio",
            help="Territorio fiscal: peninsula, baleares, canarias, ceuta o melilla.",
        ),
    ] = None,
    bono_social: Annotated[
        str | None,
        typer.Option(
            "--bono-social",
            help="Nivel de bono social: ninguno, vulnerable o vulnerable_severo.",
        ),
    ] = None,
    proveedor: Annotated[
        str | None,
        typer.Option(
            "--proveedor",
            "--provider",
            help="Proveedor LLM para PDF sin QR (openai, anthropic, gemini, ollama).",
        ),
    ] = None,
    modelo: Annotated[
        str | None,
        typer.Option("--modelo", "--model", help="Modelo LLM concreto para PDF."),
    ] = None,
    top: Annotated[
        int,
        typer.Option("--top", help="Número máximo de ofertas en el ranking (defecto 10)."),
    ] = 10,
    sin_permanencia: Annotated[
        bool,
        typer.Option("--sin-permanencia", help="Incluye únicamente tarifas sin permanencia."),
    ] = False,
    solo_regulada: Annotated[
        bool,
        typer.Option("--solo-regulada", help="Muestra únicamente la tarifa regulada PVPC."),
    ] = False,
    incluir_locales: Annotated[
        bool,
        typer.Option(
            "--incluir-locales",
            help="Incluye tarifas CNMC restringidas a otras provincias o territorios.",
        ),
    ] = False,
    excedentes_kwh: Annotated[
        Decimal,
        typer.Option(
            "--excedentes-kwh",
            help="Excedentes solares vertidos en el periodo (kWh, RD 244/2019).",
        ),
    ] = Decimal("0"),
    bateria_virtual: Annotated[
        bool,
        typer.Option(
            "--bateria-virtual",
            help="Modela batería virtual comercial para excedentes solares (solo mercado libre).",
        ),
    ] = False,
    cuota_bateria_virtual: Annotated[
        Decimal,
        typer.Option(
            "--cuota-bateria-virtual",
            help="Cuota mensual sin IVA de la batería virtual en EUR/mes.",
        ),
    ] = Decimal("0.00"),
    km_mensuales_ev: Annotated[
        Decimal,
        typer.Option(
            "--km-mensuales-ev",
            help="Km/mes estimados de recarga doméstica EV en horario valle P3.",
        ),
    ] = Decimal("0"),
    consumo_ev: Annotated[
        Decimal | None,
        typer.Option(
            "--consumo-ev",
            help="Consumo EV en kWh/100km para recarga doméstica (defecto perfil o 17.0).",
        ),
    ] = None,
    kwh_ev_mes: Annotated[
        Decimal,
        typer.Option(
            "--kwh-ev-mes",
            help="Energía EV mensual en valle P3 (kWh/mes, alt. a --km-mensuales-ev).",
        ),
    ] = Decimal("0"),
    potencia_cargador_kw: Annotated[
        Decimal,
        typer.Option(
            "--potencia-cargador-kw",
            help="Potencia del cargador doméstico EV en kW (defecto 3,7 kW).",
        ),
    ] = Decimal("3.7"),
    placas_kwp: Annotated[
        Decimal,
        typer.Option(
            "--placas-kwp",
            help="Potencia solar instalada en kWp para simular sobre el CSV horario.",
        ),
    ] = Decimal("0"),
    zona_solar: Annotated[
        str | None,
        typer.Option(
            "--zona-solar",
            help="Zona solar CTE España (I, II, III, IV o V); defecto según CP.",
        ),
    ] = None,
    precio_excedente: Annotated[
        Decimal | None,
        typer.Option(
            "--precio-excedente",
            help="Precio de compensación de excedentes solares en EUR/kWh.",
        ),
    ] = None,
    coste_instalacion_eur: Annotated[
        Decimal | None,
        typer.Option(
            "--coste-instalacion-eur",
            help="Coste total de la instalación solar en EUR para calcular payback.",
        ),
    ] = None,
    bateria_kwh: Annotated[
        Decimal,
        typer.Option(
            "--bateria-kwh",
            help="Capacidad opcional de batería física solar en kWh.",
        ),
    ] = Decimal("0"),
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el escenario demo 2.0TD 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON estricto validada por Pydantic."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red (usa caché local)."),
    ] = False,
    informe_md: Annotated[
        Path | None,
        typer.Option(
            "--informe-md",
            "--report-md",
            dir_okay=False,
            help="Exporta informe Markdown a esta ruta.",
        ),
    ] = None,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre el resultado en la interfaz TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Simula tarifas 2.0TD y potencia óptima autodetectando QR CNMC, PDF o CSV Datadis."""
    _execute_electricity(
        entrada=entrada,
        qr=qr,
        pdf=pdf,
        datadis_hourly=csv_horario,
        datadis_maximeter=maximetro,
        kwh_p1=kwh_p1,
        kwh_p2=kwh_p2,
        kwh_p3=kwh_p3,
        dias=dias,
        importe_actual=importe_actual,
        power_p1=potencia_p1,
        power_p2=potencia_p2,
        margen_potencia_pct=margen_potencia_pct,
        postal_code=cp,
        territorio=territorio,
        bono_social=bono_social,
        provider=proveedor,
        model=modelo,
        top_n=top,
        sin_permanencia=sin_permanencia,
        solo_regulada=solo_regulada,
        incluir_locales=incluir_locales,
        excedentes_kwh=excedentes_kwh,
        bateria_virtual=bateria_virtual,
        cuota_bateria_virtual=cuota_bateria_virtual,
        km_mensuales_ev=km_mensuales_ev,
        consumo_ev=consumo_ev,
        kwh_ev_mes=kwh_ev_mes,
        potencia_cargador_kw=potencia_cargador_kw,
        placas_kwp=placas_kwp,
        zona_solar=zona_solar,
        precio_excedente=precio_excedente,
        coste_instalacion_eur=coste_instalacion_eur,
        bateria_kwh=bateria_kwh,
        demo=demo,
        json_output=json_output,
        offline=offline,
        report_md=informe_md,
        open_tui=tui,
        no_input=no_input,
    )


@electricity_app.command("simulate")
def simulate_electricity_command(
    qr: Annotated[
        str | None,
        typer.Option("--qr", help="URL del QR oficial CNMC o ruta a archivo .txt."),
    ] = None,
    pdf: Annotated[
        Path | None,
        typer.Option(
            "--pdf",
            exists=True,
            dir_okay=False,
            help="Factura eléctrica PDF sin QR (requiere peseta[ai]).",
        ),
    ] = None,
    datadis_hourly: Annotated[
        Path | None,
        typer.Option(
            "--datadis-hourly",
            exists=True,
            dir_okay=False,
            help="Ruta al CSV horario de consumo (kWh) exportado de Datadis.",
        ),
    ] = None,
    datadis_maximeter: Annotated[
        Path | None,
        typer.Option(
            "--datadis-maximeter",
            exists=True,
            dir_okay=False,
            help="Ruta al CSV cuartohorario de maxímetro (kW) de Datadis.",
        ),
    ] = None,
    power_p1: Annotated[
        Decimal | None,
        typer.Option("--power-p1", help="Potencia contratada P1 (kW)."),
    ] = None,
    power_p2: Annotated[
        Decimal | None,
        typer.Option("--power-p2", help="Potencia contratada P2 (kW)."),
    ] = None,
    postal_code: Annotated[
        str | None,
        typer.Option("--postal-code", help="Código postal del suministro si no hay QR."),
    ] = None,
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Proveedor LLM para --pdf (openai, anthropic, gemini, ollama).",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Modelo LLM concreto para --pdf."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el perfil ficticio incluido 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red (usa solo caché local)."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Simula ofertas 2.0TD y potencia óptima a partir de QR CNMC, PDF, Datadis o --demo."""
    _execute_electricity(
        qr=qr,
        pdf=pdf,
        datadis_hourly=datadis_hourly,
        datadis_maximeter=datadis_maximeter,
        power_p1=power_p1,
        power_p2=power_p2,
        postal_code=postal_code,
        provider=provider,
        model=model,
        demo=demo,
        json_output=json_output,
        offline=offline,
        report_md=report_md,
    )


def _print_fuel_summary(bundle: "FuelOptimizationBundle") -> None:
    """Renderiza el resumen legible de carburantes (0, 1 o N paradas) a 80 cols sin '…'."""
    from rich.table import Table

    console = make_console()
    res = bundle.result

    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    avg_txt = (
        f" · Media corredor: {res.corridor_avg_price_eur_l:.3f} EUR/L"
        if res.corridor_avg_price_eur_l is not None
        else ""
    )
    if res.tank_capacity_l is not None:
        console.print(
            f"Combustible: {res.fuel_type} · Depósito: {res.tank_capacity_l:.0f} L "
            f"(inicio {res.initial_fuel_pct:.0f}%, res. {res.reserve_margin_pct}%, "
            f"lleg. >={res.arrival_fuel_pct}%)"
        )
        console.print(
            f"Ruta base: {res.base_distance_km} km ({res.base_duration_min} min){avg_txt}"
        )
    else:
        console.print(
            f"Combustible: {res.fuel_type} · Litros: {res.liters_to_refuel} L · "
            f"Ruta base: {res.base_distance_km} km ({res.base_duration_min} min){avg_txt}"
        )
    if res.brand_filter_applied:
        console.print(
            f"[dim]Filtro marcas: {res.brand_filter_applied} "
            f"({res.stations_excluded_by_brand} estación(es) descartada(s))[/dim]"
        )
    if res.brand_discounts_applied:
        disc_txt = ", ".join(f"{k}:{v}" for k, v in sorted(res.brand_discounts_applied.items()))
        console.print(f"[dim]Descuentos fidelización: {disc_txt}[/dim]")
    if res.avoid_tolls and res.has_toll is False:
        console.print(
            "[dim]Peajes: evitados (use_tolls=0) · Enlaces Maps incluyen avoid=tolls.[/dim]"
        )
    elif res.avoid_tolls and res.has_toll is True:
        console.print(
            "[yellow]Peajes: --sin-peajes solicitado pero quedan tramos de peaje.[/yellow]"
        )
    elif res.has_toll is True:
        toll_km_txt = f" (~{res.toll_km:.1f} km)" if res.toll_km else ""
        roads_txt = f" ({', '.join(res.toll_roads)})" if res.toll_roads else ""
        console.print(f"[yellow]Peajes detectados{toll_km_txt}{roads_txt}.[/yellow]")
    if res.via_points:
        via_lbls = ", ".join(p.label or f"{p.lat:.3f},{p.lon:.3f}" for p in res.via_points)
        console.print(f"[dim]Pasando por: {via_lbls}[/dim]")

    if (
        res.degraded_mode
        and res.best_stop is None
        and not res.stops
        and res.corridor_avg_price_eur_l is None
    ):
        reason_txt = res.degraded_reason or "MITECO no disponible sin caché local"
        console.print(f"[bold yellow]Modo degradado:[/bold yellow] {reason_txt}")
        if res.estimated_trip_liters is not None:
            console.print(f"Consumo estimado trayecto: {res.estimated_trip_liters:.2f} L")
        if res.min_stops_estimate is not None:
            console.print(f"Paradas mínimas estimadas: {res.min_stops_estimate}")
        console.print("Precios de gasolineras no disponibles (sin costes inventados).")
        if res.google_maps_itinerary_url:
            console.print(f"Google Maps: {res.google_maps_itinerary_url}")
        if res.apple_maps_itinerary_url:
            console.print(f"Apple Maps:  {res.apple_maps_itinerary_url}")
    elif res.stops_required == 0 and res.tank_capacity_l is not None:
        console.print(
            f"[bold green]0 paradas necesarias:[/bold green] llegas con "
            f"~{res.final_fuel_pct:.1f}% de depósito "
            f"(>= {res.arrival_fuel_pct}% requerido)."
        )
        if res.stops:
            table = Table(title="Paradas opcionales si deseas repostar")
            table.add_column("#", justify="right", no_wrap=True)
            table.add_column("Estación", overflow="fold")
            table.add_column("Loc.", overflow="fold")
            table.add_column("€/L", justify="right", no_wrap=True)
            table.add_column("+km", justify="right", no_wrap=True)
            table.add_column("Neto", justify="right", no_wrap=True)
            for stop in res.stops:
                table.add_row(
                    str(stop.rank),
                    stop.rotulo,
                    stop.municipality,
                    f"{stop.price_eur_l:.3f}",
                    f"+{stop.extra_km:.1f}",
                    f"{stop.net_cost_eur:.2f}€",
                )
            console.print(table)
    elif res.is_multistop:
        table = Table(
            title=f"Itinerario óptimo ({res.stops_required} paradas)",
        )
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column("Km", justify="right", no_wrap=True)
        table.add_column("Estación / Loc.", overflow="fold")
        table.add_column("€/L", justify="right", no_wrap=True)
        table.add_column("L", justify="right", no_wrap=True)
        table.add_column("Dep.", justify="right", no_wrap=True)
        table.add_column("+km", justify="right", no_wrap=True)
        table.add_column("Coste", justify="right", no_wrap=True)
        for stop in res.stops:
            arr_s = f"{stop.arrival_fuel_pct:.0f}" if stop.arrival_fuel_pct is not None else "?"
            dep_s = f"{stop.departure_fuel_pct:.0f}" if stop.departure_fuel_pct is not None else "?"
            lit_s = f"{stop.liters_filled:.1f}" if stop.liters_filled is not None else "—"
            loc_str = f" ({stop.municipality})" if stop.municipality else ""
            leg_tag = (
                "[Ida] "
                if stop.leg_direction == "outbound"
                else ("[Vuelta] " if stop.leg_direction == "return" else "")
            )
            table.add_row(
                str(stop.rank),
                f"{stop.distance_from_origin_km:.0f}",
                f"{leg_tag}{stop.rotulo}{loc_str}",
                f"{stop.price_eur_l:.3f}",
                lit_s,
                f"{arr_s}->{dep_s}%",
                f"+{stop.extra_km:.1f}",
                f"{stop.net_cost_eur:.2f}€",
            )
        console.print(table)
        fuel_cost_txt = (
            f"{res.total_trip_fuel_cost_eur:.2f} EUR"
            if res.total_trip_fuel_cost_eur is not None
            else "—"
        )
        net_cost_txt = (
            f"{res.total_trip_net_cost_eur:.2f} EUR"
            if res.total_trip_net_cost_eur is not None
            else "—"
        )
        savings_txt = (
            f"{res.total_estimated_savings_eur:+.2f} EUR"
            if res.total_estimated_savings_eur is not None
            else "—"
        )
        console.print(
            f"[bold green]Totales ({res.stops_required} paradas):[/bold green] "
            f"{res.total_liters_filled:.1f} L · "
            f"combustible {fuel_cost_txt} · "
            f"neto {net_cost_txt} · "
            f"ahorro vs media {savings_txt} · "
            f"llegada ~{res.final_fuel_pct:.1f}%"
        )
        if res.google_maps_itinerary_url:
            console.print(f"Google Maps: {res.google_maps_itinerary_url}")
        if res.apple_maps_itinerary_url:
            console.print(f"Apple Maps:  {res.apple_maps_itinerary_url}")
    else:
        table = Table(title="Paradas recomendadas por coste neto real")
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column("Estación", overflow="fold")
        table.add_column("Loc.", overflow="fold")
        table.add_column("€/L", justify="right", no_wrap=True)
        table.add_column("+km/m", justify="right", no_wrap=True)
        table.add_column("Neto", justify="right", no_wrap=True)
        table.add_column("Ahorro", justify="right", no_wrap=True)

        for stop in res.stops:
            leg_tag = (
                "[Ida] "
                if stop.leg_direction == "outbound"
                else ("[Vuelta] " if stop.leg_direction == "return" else "")
            )
            table.add_row(
                str(stop.rank),
                f"{leg_tag}{stop.rotulo}",
                stop.municipality,
                f"{stop.price_eur_l:.3f}",
                f"+{stop.extra_km:.1f}/{stop.extra_min:.0f}m",
                f"{stop.net_cost_eur:.2f}€",
                f"{stop.estimated_savings_eur:+.2f}€",
            )
        console.print(table)

        if res.best_stop is not None:
            best = res.best_stop
            best_leg = (
                "[Ida] "
                if best.leg_direction == "outbound"
                else ("[Vuelta] " if best.leg_direction == "return" else "")
            )
            lit_note = f" · {best.liters_filled:.1f} L" if best.liters_filled is not None else ""
            dep_note = (
                f" ({best.arrival_fuel_pct:.0f}%->{best.departure_fuel_pct:.0f}%)"
                if best.arrival_fuel_pct is not None and best.departure_fuel_pct is not None
                else ""
            )
            console.print(
                f"[bold green]Parada óptima:[/bold green] {best_leg}{best.rotulo} "
                f"({best.municipality}){lit_note}{dep_note} · "
                f"Coste neto {best.net_cost_eur:.2f} EUR · "
                f"Ahorro {best.estimated_savings_eur:+.2f} EUR"
            )
            console.print(f"Google Maps: {res.google_maps_itinerary_url or best.google_maps_url}")
            console.print(f"Apple Maps:  {res.apple_maps_itinerary_url or best.apple_maps_url}")

    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")

    if bundle.qr_unicode:
        typer.echo("\nEscanea en tu móvil (Google Maps con parada(s) inyectada(s)):")
        typer.echo(bundle.qr_unicode)


def _resolve_ruta_inputs(
    origen: str | None,
    destino: str | None,
    *,
    from_location: str | None,
    to_location: str | None,
    maps_url: str | None,
    json_output: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """Resuelve posicionales `ORIGEN [DESTINO]` vs URL Maps autodetectada."""
    if origen is not None and destino is None:
        from peseta_core.maps_url import looks_like_maps_url

        if looks_like_maps_url(origen):
            if maps_url is not None and maps_url != origen:
                _fail(
                    "URL posicional y --url no pueden diferir.",
                    code=2,
                    error_code="CONFLICTING_INPUTS",
                    hint="Indica una sola URL de Maps.",
                    json_output=json_output,
                )
            return from_location, to_location, origen.strip()
        _fail(
            "Falta DESTINO.",
            code=2,
            error_code="MISSING_DESTINATION",
            hint="Usa 'peseta ruta ORIGEN DESTINO' o pasa una URL de Google/Apple Maps "
            "como único argumento.",
            json_output=json_output,
        )

    if origen is not None and destino is not None:
        if (from_location and from_location != origen) or (to_location and to_location != destino):
            _fail(
                "Argumentos posicionales en conflicto con --desde/--hasta.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Usa posicionales ORIGEN DESTINO o flags --desde/--hasta, no ambos distintos.",
                json_output=json_output,
            )
        return origen, destino, maps_url

    return from_location, to_location, maps_url


def _execute_fuel(
    *,
    origen: str | None = None,
    destino: str | None = None,
    from_location: str | None = None,
    to_location: str | None = None,
    via: list[str] | None = None,
    maps_url: str | None = None,
    fuel: str | None = None,
    liters: Decimal | None = None,
    consumption: Decimal | None = None,
    range_km: Decimal | None = None,
    tank_liters: Decimal | None = None,
    initial_fuel_pct: Decimal | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: list[str] | None = None,
    exclude_brands: list[str] | None = None,
    brand_discounts: list[str] | None = None,
    ignore_discounts: bool = False,
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    time_value: Decimal = Decimal("0.00"),
    max_stops: int | None = None,
    stop_penalty_eur: Decimal = Decimal("2.00"),
    demo: bool = False,
    json_output: bool = False,
    no_qr: bool = False,
    offline: bool = False,
    sin_espejo: bool = False,
    verify_detour: bool = False,
    report_md: Path | None = None,
    open_tui: bool = False,
    no_input: bool = False,
) -> None:
    if json_output and open_tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if open_tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    from_location, to_location, maps_url = _resolve_ruta_inputs(
        origen,
        destino,
        from_location=from_location,
        to_location=to_location,
        maps_url=maps_url,
        json_output=json_output,
    )

    if not demo and not maps_url and not (from_location and to_location):
        _fail(
            "Debes indicar 'ORIGEN DESTINO', una URL de Google/Apple Maps o --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint="Ejemplo: 'peseta ruta \"Palencia\" \"Madrid\" --json' o 'peseta ayuda ruta'.",
            json_output=json_output,
        )
    if initial_fuel_pct is not None and tank_liters is None and liters is not None:
        tank_liters = liters
    if (liters is not None and liters <= Decimal("0")) or (
        consumption is not None and consumption <= Decimal("0")
    ):
        _fail(
            "Los litros (--litros) y consumo (--consumo) deben ser mayores que 0.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--litros 45 --consumo 6.2'.",
            json_output=json_output,
        )
    if range_km is not None and range_km <= Decimal("0"):
        _fail(
            "La autonomía restante (--autonomia) debe ser mayor que 0.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Indica los kilómetros restantes de depósito (ej. '--autonomia 180').",
            json_output=json_output,
        )
    if time_value < Decimal("0"):
        _fail(
            "La valoración del tiempo (--valor-tiempo) no puede ser negativa.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa un valor en EUR/hora >= 0.",
            json_output=json_output,
        )
    if tank_liters is not None and (tank_liters <= Decimal("0") or tank_liters > Decimal("250")):
        _fail(
            "El depósito (--deposito-litros) debe estar entre > 0 y 250 L.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--deposito-litros 45'.",
            json_output=json_output,
        )
    if initial_fuel_pct is not None and (
        initial_fuel_pct <= Decimal("0") or initial_fuel_pct > Decimal("100")
    ):
        _fail(
            "El combustible inicial (--combustible-inicial-pct) debe estar entre > 0 y 100 %.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--combustible-inicial-pct 40'.",
            json_output=json_output,
        )
    if reserve_margin_pct is not None and not (5 <= reserve_margin_pct <= 40):
        _fail(
            "El margen de reserva (--margen-reserva-pct) debe estar entre 5 y 40 %.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--margen-reserva-pct 15'.",
            json_output=json_output,
        )
    if arrival_fuel_pct is not None and not (5 <= arrival_fuel_pct <= 50):
        _fail(
            "El nivel de llegada (--nivel-llegada-pct) debe estar entre 5 y 50 %.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--nivel-llegada-pct 15'.",
            json_output=json_output,
        )
    if max_stops is not None and not (1 <= max_stops <= 20):
        _fail(
            "El máximo de paradas (--max-paradas) debe estar entre 1 y 20.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--max-paradas 3' o omítelo para cálculo automático.",
            json_output=json_output,
        )
    if stop_penalty_eur < Decimal("0"):
        _fail(
            "La penalización por parada (--penalizacion-parada) no puede ser negativa.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa un valor en EUR/parada >= 0 (defecto 2.00; 0 = óptimo puro).",
            json_output=json_output,
        )

    from peseta_cli.clients.errors import VpsRateLimitedError
    from peseta_cli.services.fuel import run_fuel_optimization
    from peseta_core.fuel import FuelBrandConflictError, FuelError, MapUrlParseError
    from peseta_core.privacy import PiiLeakError

    try:
        if open_tui and not demo and not offline:
            spinner_ctx: Any = (
                make_console(stderr=True).status(
                    "Calculando ruta y consultando gasolineras MITECO..."
                )
                if sys.stderr.isatty() and not no_color_enabled()
                else contextlib.nullcontext()
            )
            with spinner_ctx:
                bundle = run_fuel_optimization(
                    demo=demo,
                    origin=from_location,
                    destination=to_location,
                    waypoints=via,
                    maps_url=maps_url,
                    fuel_type=fuel,
                    liters_to_refuel=liters,
                    consumption_l_per_100km=consumption,
                    remaining_range_km=range_km,
                    tank_capacity_l=tank_liters,
                    initial_fuel_pct=initial_fuel_pct,
                    reserve_margin_pct=reserve_margin_pct,
                    arrival_fuel_pct=arrival_fuel_pct,
                    exclude_low_cost=exclude_low_cost,
                    major_brands_only=major_brands_only,
                    include_brands=include_brands,
                    exclude_brands=exclude_brands,
                    brand_discounts=brand_discounts,
                    ignore_discounts=ignore_discounts,
                    round_trip=round_trip,
                    avoid_tolls=avoid_tolls,
                    time_value_eur_h=time_value,
                    max_stops=max_stops,
                    stop_penalty_eur=stop_penalty_eur,
                    include_qr=not no_qr and not json_output,
                    offline=offline,
                    disable_mirror=sin_espejo,
                    verify_detour=verify_detour,
                )
        else:
            bundle = run_fuel_optimization(
                demo=demo,
                origin=from_location,
                destination=to_location,
                waypoints=via,
                maps_url=maps_url,
                fuel_type=fuel,
                liters_to_refuel=liters,
                consumption_l_per_100km=consumption,
                remaining_range_km=range_km,
                tank_capacity_l=tank_liters,
                initial_fuel_pct=initial_fuel_pct,
                reserve_margin_pct=reserve_margin_pct,
                arrival_fuel_pct=arrival_fuel_pct,
                exclude_low_cost=exclude_low_cost,
                major_brands_only=major_brands_only,
                include_brands=include_brands,
                exclude_brands=exclude_brands,
                brand_discounts=brand_discounts,
                ignore_discounts=ignore_discounts,
                round_trip=round_trip,
                avoid_tolls=avoid_tolls,
                time_value_eur_h=time_value,
                max_stops=max_stops,
                stop_penalty_eur=stop_penalty_eur,
                include_qr=not no_qr and not json_output,
                offline=offline,
                disable_mirror=sin_espejo,
                verify_detour=verify_detour,
            )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(report_md, render_markdown_report(fuel=bundle.result))
    except MapUrlParseError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="INVALID_MAPS_URL",
            hint=(
                "Usa un enlace oficial https:// de Google Maps o Apple Maps, "
                "o indica 'ORIGEN DESTINO'."
            ),
            json_output=json_output,
            cause=exc,
        )
    except FuelBrandConflictError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="CONFLICTING_BRAND_FILTERS",
            hint="Revisa --sin-low-cost / --incluir-low-cost, --solo-primeras-marcas / "
            "--todas-las-marcas, --marca y --excluir-marca (o tu perfil guardado).",
            json_output=json_output,
            cause=exc,
        )
    except VpsRateLimitedError as exc:
        _fail_rate_limited(
            exc,
            service_label="el servidor de rutas",
            json_output=json_output,
        )
    except (FuelError, PiiLeakError, ValueError, OSError) as exc:
        err_text = str(exc)
        is_bad_fuel = "Tipo de combustible no soportado" in err_text
        is_ferry = "ferry" in err_text.lower() or "alcanzable por carretera" in err_text.lower()
        if is_bad_fuel:
            err_hint = "Usa --carburante G95E5 (gasolina 95), G98E5, GOA (diésel), GOA_PLUS o GLP."
        elif is_ferry:
            err_hint = (
                "Solo se admiten trayectos continuos por carretera (sin ferry entre "
                "islas/península); para precios locales usa 'peseta ruta cerca \"CIUDAD\"'."
            )
        else:
            err_hint = "Comprueba la URL, PESETA_VALHALLA_URL o ORS_API_KEY, o prueba con '--demo'."
        _fail(
            f"Error optimizando carburante en ruta: {err_text}",
            code=2 if is_bad_fuel else 1,
            error_code="VALIDATION_ERROR" if is_bad_fuel else "FUEL_OPTIMIZATION_FAILED",
            hint=err_hint,
            json_output=json_output,
            details=getattr(exc, "details", None),
            cause=exc,
        )

    if json_output:
        sys.stdout.write(bundle.result.model_dump_json(indent=2) + "\n")
        return

    if open_tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, fuel_bundle=bundle, initial_tab="tab-fuel").run()
        return

    _print_fuel_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


def _format_ev_station_label(
    operator: str,
    name: str,
    municipality: str,
    leg_direction: str | None,
) -> str:
    """Formatea etiqueta de cargador EV evitando duplicar el operador y marcando Ida/Vuelta."""
    loc_str = f" ({municipality})" if municipality else ""
    op_clean = operator.strip()
    op_head = op_clean.lower().split()[0] if op_clean else ""
    name_low = name.lower()
    leg_tag = (
        "[Ida] "
        if leg_direction == "outbound"
        else ("[Vuelta] " if leg_direction == "return" else "")
    )
    if op_clean and (op_clean.lower() in name_low or (op_head and op_head in name_low)):
        return f"{leg_tag}{name}{loc_str}"
    return f"{leg_tag}{op_clean}: {name}{loc_str}" if op_clean else f"{leg_tag}{name}{loc_str}"


def _short_ev_source(price_source: str) -> str:
    if price_source == "reve_live":
        return "reve"
    if price_source == "cpo_curated":
        return "cpo"
    return price_source


def _print_ev_summary(
    bundle: "EvRouteOptimizationBundle",
    *,
    highlight_combustion: bool = False,
) -> None:
    """Renderiza el resumen legible de optimización EV (0, 1 o N paradas) y comparativa."""
    from rich.table import Table

    console = make_console()
    res = bundle.result
    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Distancia: [bold]{res.base_distance_km:.1f} km[/bold] · "
        f"Tiempo base: {res.base_duration_min:.0f} min · "
        f"Batería: {res.bateria_kwh:.1f} kWh · "
        f"Consumo EV: {res.consumo_ev_kwh_100km:.1f} kWh/100km · "
        f"Máx DC coche: {res.potencia_max_dc_kw:.0f} kW"
    )
    console.print(
        f"SoC inicial: {res.soc_inicial_pct:.0f}% · "
        f"Margen llegada: {res.margen_llegada_pct:.0f}% · "
        f"Fuente: {res.source}"
    )
    if res.avoid_tolls and res.has_toll is False:
        console.print(
            "[dim]Peajes: evitados (use_tolls=0) · Enlaces Maps incluyen avoid=tolls.[/dim]"
        )
    elif res.avoid_tolls and res.has_toll is True:
        console.print(
            "[yellow]Peajes: --sin-peajes solicitado pero quedan tramos de peaje.[/yellow]"
        )
    if res.via_points:
        via_lbls = ", ".join(p.label or f"{p.lat:.3f},{p.lon:.3f}" for p in res.via_points)
        console.print(f"[dim]Pasando por: {via_lbls}[/dim]")

    if res.stops_required == 0:
        console.print(
            f"[bold green]0 paradas necesarias:[/bold green] llegas al destino con "
            f"[bold]{res.arrival_soc_without_stop_pct:.1f}% SoC[/bold] "
            f"(tiempo total {res.total_trip_duration_min:.0f} min)."
        )
    elif res.stops_required >= 2:
        table = Table(
            title=f"Itinerario EV óptimo ({res.stops_required} paradas DC)",
            padding=(0, 1),
        )
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column("km", justify="right", no_wrap=True)
        table.add_column("Estación", overflow="fold")
        table.add_column("kW", justify="right", no_wrap=True)
        table.add_column("SoC", justify="right", no_wrap=True)
        table.add_column("kWh", justify="right", no_wrap=True)
        table.add_column("Min", justify="right", no_wrap=True)
        table.add_column("€/kWh", justify="right", no_wrap=True)
        table.add_column("Neto", justify="right", no_wrap=True)
        table.add_column("Fuente", overflow="fold")

        for stop in res.planned_stops:
            station_label = _format_ev_station_label(
                stop.operator, stop.name, stop.municipality, stop.leg_direction
            )
            table.add_row(
                str(stop.rank),
                f"{stop.distance_from_origin_km:.0f}",
                station_label,
                f"{stop.max_power_kw:.0f}({stop.effective_power_kw:.0f})",
                f"{stop.arrival_soc_pct:.0f}→{stop.target_soc_pct:.0f}%",
                f"{stop.energy_added_kwh:.1f}",
                f"{stop.charging_min:.0f}+{stop.extra_min:.0f}",
                f"{stop.price_eur_kwh:.2f}",
                f"{stop.net_cost_eur:.2f}€",
                _short_ev_source(stop.price_source),
            )
        console.print(table)
        console.print(
            f"[bold green]Totales itinerario ({res.stops_required} paradas):[/bold green] "
            f"+{res.total_energy_added_kwh:.1f} kWh · "
            f"carga {res.total_charging_min:.0f} min · "
            f"desvío +{res.total_detour_km:.1f} km / +{res.total_detour_min:.0f} min · "
            f"llegada {res.final_destination_soc_pct:.1f}% SoC · "
            f"coste neto {res.total_net_cost_eur:.2f} EUR · "
            f"duración total {res.total_trip_duration_min:.0f} min"
        )
        if res.google_maps_itinerary_url:
            console.print(f"Google Maps: {res.google_maps_itinerary_url}")
        if res.apple_maps_itinerary_url:
            console.print(f"Apple Maps:  {res.apple_maps_itinerary_url}")
    else:
        table = Table(
            title="Top cargadores rápidos DC (1 parada, coste neto)",
            padding=(0, 1),
        )
        table.add_column("#", justify="right", no_wrap=True)
        table.add_column("Estación", overflow="fold")
        table.add_column("kW", justify="right", no_wrap=True)
        table.add_column("€/kWh", justify="right", no_wrap=True)
        table.add_column("kWh", justify="right", no_wrap=True)
        table.add_column("Min", justify="right", no_wrap=True)
        table.add_column("Neto", justify="right", no_wrap=True)
        table.add_column("Fuente", overflow="fold")

        for stop in res.stops:
            station_label = _format_ev_station_label(
                stop.operator, stop.name, stop.municipality, stop.leg_direction
            )
            table.add_row(
                str(stop.rank),
                station_label,
                f"{stop.max_power_kw:.0f}({stop.effective_power_kw:.0f})",
                f"{stop.price_eur_kwh:.2f}",
                f"{stop.energy_added_kwh:.1f}",
                f"{stop.charging_min:.0f}+{stop.extra_min:.0f}",
                f"{stop.net_cost_eur:.2f}€",
                _short_ev_source(stop.price_source),
            )
        console.print(table)

        if res.best_stop is not None:
            best = res.best_stop
            best_label = _format_ev_station_label(best.operator, best.name, "", best.leg_direction)
            console.print(
                f"[bold green]Parada EV óptima:[/bold green] {best_label} · "
                f"Llega {best.arrival_soc_pct:.0f}% -> carga hasta {best.target_soc_pct:.0f}% "
                f"(+{best.energy_added_kwh:.1f} kWh en {best.charging_min:.0f} min, "
                f"desvío +{best.extra_km:.1f} km / +{best.extra_min:.0f} min) · "
                f"Coste neto {best.net_cost_eur:.2f} EUR · "
                f"Duración total {res.total_trip_duration_min:.0f} min"
            )
            console.print(f"Google Maps: {res.google_maps_itinerary_url or best.google_maps_url}")
            console.print(f"Apple Maps:  {res.apple_maps_itinerary_url or best.apple_maps_url}")

    comp = res.combustion_comparison
    comp_title = (
        "[bold magenta]Comparativa EV vs Combustión (destacada)[/bold magenta]"
        if highlight_combustion
        else "[bold]Comparativa EV vs Combustión[/bold]"
    )
    console.print(
        f"{comp_title}: EV total [bold]{comp.ev_total_trip_cost_eur:.2f} EUR[/bold] "
        f"(casa {comp.ev_home_cost_eur:.2f} EUR + rápida {comp.ev_fast_charge_cost_eur:.2f} EUR; "
        f"{comp.ev_cost_per_100km_eur:.2f} EUR/100km) vs {comp.combustion_fuel_type} "
        f"[bold]{comp.combustion_total_trip_cost_eur:.2f} EUR[/bold] "
        f"({comp.combustion_cost_per_100km_eur:.2f} EUR/100km) -> "
        f"[bold green]ahorro EV {comp.ev_savings_eur:+.2f} EUR "
        f"({comp.ev_savings_pct:+.1f}%)[/bold green]"
    )

    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")

    if bundle.qr_unicode:
        typer.echo("\nEscanea en tu móvil (Google Maps con parada EV inyectada):")
        typer.echo(bundle.qr_unicode)


def _execute_ev_route(
    *,
    origen: str | None = None,
    destino: str | None = None,
    from_location: str | None = None,
    to_location: str | None = None,
    via: list[str] | None = None,
    maps_url: str | None = None,
    bateria_kwh: Decimal | None = None,
    consumo_ev: Decimal | None = None,
    potencia_dc: Decimal | None = None,
    soc_inicial: Decimal = Decimal("80"),
    margen_llegada: int | None = None,
    valor_tiempo: Decimal = Decimal("0.00"),
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    comparar_combustion: bool = False,
    demo: bool = False,
    json_output: bool = False,
    no_qr: bool = False,
    offline: bool = False,
    sin_espejo: bool = False,
    verify_detour: bool = False,
) -> None:
    from_location, to_location, maps_url = _resolve_ruta_inputs(
        origen,
        destino,
        from_location=from_location,
        to_location=to_location,
        maps_url=maps_url,
        json_output=json_output,
    )
    if not demo and not maps_url and not (from_location and to_location):
        _fail(
            "Debes indicar 'ORIGEN DESTINO', una URL de Google/Apple Maps o --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint='Ejemplo: \'peseta ruta --ev "Madrid" "Valencia" --bateria-kwh 60 --json\' '
            "o 'peseta ruta --ev --demo'.",
            json_output=json_output,
        )
    if bateria_kwh is not None and (bateria_kwh <= Decimal("0") or bateria_kwh > Decimal("250")):
        _fail(
            "La batería (--bateria-kwh) debe estar entre > 0 y 250 kWh.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--bateria-kwh 60'.",
            json_output=json_output,
        )
    if consumo_ev is not None and (consumo_ev <= Decimal("0") or consumo_ev > Decimal("60")):
        _fail(
            "El consumo EV (--consumo-ev) debe estar entre > 0 y 60 kWh/100km.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--consumo-ev 17.5'.",
            json_output=json_output,
        )
    if potencia_dc is not None and (potencia_dc <= Decimal("0") or potencia_dc > Decimal("500")):
        _fail(
            "La potencia DC (--potencia-dc) debe estar entre > 0 y 500 kW.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--potencia-dc 150'.",
            json_output=json_output,
        )
    if soc_inicial <= Decimal("0") or soc_inicial > Decimal("100"):
        _fail(
            "El SoC inicial (--soc-inicial) debe estar entre 1 y 100 %.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--soc-inicial 80'.",
            json_output=json_output,
        )
    if margen_llegada is not None and not (5 <= margen_llegada <= 50):
        _fail(
            "El margen de llegada (--margen-llegada) debe estar entre 5 y 50 %.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--margen-llegada 15'.",
            json_output=json_output,
        )
    if valor_tiempo < Decimal("0"):
        _fail(
            "La valoración del tiempo (--valor-tiempo) no puede ser negativa.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa un valor en EUR/hora >= 0.",
            json_output=json_output,
        )

    from peseta_cli.services.ev_route import run_ev_route_optimization
    from peseta_core.ev import EvRouteError
    from peseta_core.fuel import FuelError, MapUrlParseError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_ev_route_optimization(
            demo=demo,
            origin=from_location,
            destination=to_location,
            waypoints=via,
            maps_url=maps_url,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev,
            potencia_max_dc_kw=potencia_dc,
            soc_inicial_pct=soc_inicial,
            margen_llegada_pct=margen_llegada,
            valor_tiempo_eur_h=valor_tiempo,
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            include_qr=not no_qr and not json_output,
            offline=offline,
            verify_detour=verify_detour,
        )
    except MapUrlParseError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="INVALID_MAPS_URL",
            hint=(
                "Usa un enlace oficial https:// de Google Maps o Apple Maps, "
                "o indica 'ORIGEN DESTINO'."
            ),
            json_output=json_output,
            cause=exc,
        )
    except EvRouteError as exc:
        err_code = exc.code
        exit_code = 2 if err_code in {"MISSING_EV_BATTERY", "INVALID_EV_PARAMS"} else 1
        _fail(
            f"Error optimizando ruta EV: {exc}",
            code=exit_code,
            error_code=err_code,
            hint=exc.hint,
            json_output=json_output,
            cause=exc,
        )
    except (FuelError, PiiLeakError, ValueError, OSError) as exc:
        _fail(
            f"Error optimizando ruta EV: {exc}",
            code=1,
            error_code="EV_ROUTE_FAILED",
            hint="Comprueba la ruta, tu conexión o prueba con 'peseta ruta --ev --demo'.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(bundle.result.model_dump_json(indent=2) + "\n")
        return

    _print_ev_summary(bundle, highlight_combustion=comparar_combustion)


def _print_nearby_fuel_summary(bundle: Any) -> None:
    """Renderiza el resumen local de `peseta ruta cerca` en 80 cols sin '…'."""
    from rich.table import Table

    console = make_console()
    res = bundle.result
    mode_lbl = "solo ida (1x)" if res.one_way_detour else "ida y vuelta (2x)"
    console.print(
        f"[bold cyan]Gasolineras cerca de {res.location.label or 'ubicación'}[/bold cyan] "
        f"(radio {res.radius_km:.1f} km · {res.fuel_type} · {res.liters_to_refuel} L · {mode_lbl})"
    )
    if res.brand_filter_applied:
        console.print(
            f"[dim]Filtro marcas: {res.brand_filter_applied} "
            f"({res.stations_excluded_by_brand} descartada(s))[/dim]"
        )
    has_disc = bool(res.brand_discounts_applied)
    if has_disc:
        disc_txt = ", ".join(f"{k}:{v}" for k, v in sorted(res.brand_discounts_applied.items()))
        console.print(f"[dim]Descuentos fidelización: {disc_txt}[/dim]")
    table = Table(title=f"Top gasolineras ({res.candidate_count} en radio)")
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Estación / Loc.", overflow="fold")
    table.add_column("Poste", justify="right", no_wrap=True)
    if has_disc:
        table.add_column("Efec.", justify="right", no_wrap=True)
    table.add_column("+km", justify="right", no_wrap=True)
    table.add_column("Neto", justify="right", no_wrap=True)
    table.add_column("Ahorro", justify="right", no_wrap=True)
    for stop in res.stops:
        pump_p = stop.pump_price_eur_l if stop.pump_price_eur_l is not None else stop.price_eur_l
        eff_p = (
            stop.effective_price_eur_l
            if stop.effective_price_eur_l is not None
            else stop.price_eur_l
        )
        loc_s = f" ({stop.municipality})" if stop.municipality else ""
        row: list[str] = [str(stop.rank), f"{stop.rotulo}{loc_s}", f"{pump_p:.3f}"]
        if has_disc:
            row.append(f"{eff_p:.3f}")
        row.extend(
            [
                f"+{stop.extra_km:.1f}",
                f"{stop.net_cost_eur:.2f}€",
                f"{stop.estimated_savings_eur:+.2f}€",
            ]
        )
        table.add_row(*row)
    console.print(table)
    if res.best_stop is not None:
        best = res.best_stop
        pump_b = best.pump_price_eur_l or best.price_eur_l
        eff_b = best.effective_price_eur_l or best.price_eur_l
        disc_note = (
            f" (poste {pump_b:.3f}, dto. -{best.discount_applied_eur_l:.3f} -> {eff_b:.3f} €/L)"
            if best.discount_applied_eur_l > Decimal("0")
            else f" ({eff_b:.3f} €/L)"
        )
        console.print(
            f"[bold green]Mejor opción:[/bold green] {best.rotulo}{disc_note} · "
            f"Neto {best.net_cost_eur:.2f} EUR · Ahorro {best.estimated_savings_eur:+.2f} EUR"
        )
        trend_lines = [
            (
                f"#{s.rank} {s.rotulo}: {s.price_trend.label} "
                f"({s.price_trend.delta_vs_avg_eur_l:+.3f} vs media 30d "
                f"{s.price_trend.avg_30d:.3f}, 7d {s.price_trend.avg_7d:.3f}, "
                f"{s.price_trend.days_observed}d)"
            )
            for s in res.stops
            if s.price_trend is not None
        ]
        if trend_lines:
            console.print("[dim]Tendencia local:[/dim]")
            for tl in trend_lines:
                console.print(f"  {tl}")
        console.print(f"Google Maps: {best.google_maps_url}")
    for warn in res.warnings:
        console.print(f"[yellow]Aviso: {warn}[/yellow]")
    if bundle.qr_unicode:
        typer.echo("\nEscanea en tu móvil (Google Maps):")
        typer.echo(bundle.qr_unicode)


@ruta_app.callback(invoke_without_command=True)
def ruta_command(
    ctx: typer.Context,
    origen: Annotated[
        str | None,
        typer.Argument(
            help="Origen de la ruta (ciudad/dirección/lat,lon) o URL de Google/Apple Maps.",
        ),
    ] = None,
    destino: Annotated[
        str | None,
        typer.Argument(
            help="Destino de la ruta (omitir si pasas una URL de Maps como primer argumento).",
        ),
    ] = None,
    desde: Annotated[
        str | None,
        typer.Option("--desde", "--from", help="Origen explícito de la ruta."),
    ] = None,
    hasta: Annotated[
        str | None,
        typer.Option("--hasta", "--to", help="Destino explícito de la ruta."),
    ] = None,
    parada: Annotated[
        list[str] | None,
        typer.Option(
            "--pasando-por",
            "--parada",
            "--via",
            help="Parada intermedia obligatoria (máx. 3, repetible; ciudad o URL Maps).",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option("--url", "--maps-url", help="URL oficial de ruta Google Maps o Apple Maps."),
    ] = None,
    carburante: Annotated[
        str | None,
        typer.Option(
            "--carburante",
            "--fuel",
            help="Combustible: G95E5, G98E5, GOA, GOA+ o GLP (por defecto desde perfil).",
        ),
    ] = None,
    litros: Annotated[
        Decimal | None,
        typer.Option("--litros", "--liters", help="Litros a repostar (defecto desde perfil)."),
    ] = None,
    consumo: Annotated[
        Decimal | None,
        typer.Option(
            "--consumo",
            "--consumption",
            help="Consumo medio L/100km (defecto desde perfil).",
        ),
    ] = None,
    autonomia: Annotated[
        Decimal | None,
        typer.Option("--autonomia", "--range-km", help="Autonomía restante opcional (km)."),
    ] = None,
    deposito_litros: Annotated[
        Decimal | None,
        typer.Option(
            "--deposito-litros",
            help="Capacidad del depósito (L) para planificar multi-parada (defecto desde perfil).",
        ),
    ] = None,
    combustible_inicial_pct: Annotated[
        Decimal | None,
        typer.Option(
            "--combustible-inicial-pct",
            help="Nivel inicial de depósito (%, >0-100; activa alcance en modo depósito).",
        ),
    ] = None,
    margen_reserva_pct: Annotated[
        int | None,
        typer.Option(
            "--margen-reserva-pct",
            help="Margen de reserva en paradas intermedias (5-40%, defecto perfil o 15%).",
        ),
    ] = None,
    nivel_llegada_pct: Annotated[
        int | None,
        typer.Option(
            "--nivel-llegada-pct",
            help="Nivel mínimo de combustible al llegar a destino (5-50%, defecto 15%).",
        ),
    ] = None,
    sin_low_cost: Annotated[
        bool | None,
        typer.Option(
            "--sin-low-cost/--incluir-low-cost",
            help="Excluye gasolineras low-cost/hipermercados (o anula perfil guardado).",
        ),
    ] = None,
    solo_primeras_marcas: Annotated[
        bool | None,
        typer.Option(
            "--solo-primeras-marcas/--todas-las-marcas",
            help="Permite solo primeras marcas (o anula perfil guardado).",
        ),
    ] = None,
    marca: Annotated[
        list[str] | None,
        typer.Option(
            "--marca",
            help="Filtrar por marca (repetible o comas, ej. --marca repsol,moeve).",
        ),
    ] = None,
    excluir_marca: Annotated[
        list[str] | None,
        typer.Option(
            "--excluir-marca",
            help="Excluir marca (repetible o comas, ej. --excluir-marca petroprix,plenergy).",
        ),
    ] = None,
    descuento: Annotated[
        list[str] | None,
        typer.Option(
            "--descuento",
            help="Descuento fidelización clave:valor (ej. waylet:0.10, carrefour:8%).",
        ),
    ] = None,
    sin_descuentos: Annotated[
        bool,
        typer.Option("--sin-descuentos", help="Ignora descuentos guardados en el perfil."),
    ] = False,
    ida_y_vuelta: Annotated[
        bool,
        typer.Option(
            "--ida-y-vuelta",
            help="Planifica trayecto completo A->B->A (combustión y --ev).",
        ),
    ] = False,
    sin_peajes: Annotated[
        bool,
        typer.Option(
            "--sin-peajes",
            "--evitar-peajes",
            help="Evita autopistas de peaje (Valhalla use_tolls=0) en combustión y --ev.",
        ),
    ] = False,
    con_peajes: Annotated[
        bool,
        typer.Option(
            "--con-peajes",
            help="Permite peajes anulando puntualmente un perfil guardado con evitar_peajes=True.",
        ),
    ] = False,
    valor_tiempo: Annotated[
        Decimal,
        typer.Option("--valor-tiempo", "--time-value", help="Valor del tiempo en EUR/hora."),
    ] = Decimal("0.00"),
    max_paradas: Annotated[
        int | None,
        typer.Option(
            "--max-paradas",
            help="Máximo de paradas permitidas en modo depósito (1-20; sin tope por defecto).",
        ),
    ] = None,
    penalizacion_parada: Annotated[
        Decimal,
        typer.Option(
            "--penalizacion-parada",
            help="Fricción anti-microparadas en EUR/parada para el DP (defecto 2.00; 0 = puro).",
        ),
    ] = Decimal("2.00"),
    ev: Annotated[
        bool,
        typer.Option(
            "--ev",
            help="Modo vehículo eléctrico (0, 1 o múltiples paradas DC + comparativa).",
        ),
    ] = False,
    bateria_kwh: Annotated[
        Decimal | None,
        typer.Option(
            "--bateria-kwh",
            help="Capacidad útil de batería EV en kWh (solo --ev; defecto desde perfil).",
        ),
    ] = None,
    consumo_ev: Annotated[
        Decimal | None,
        typer.Option(
            "--consumo-ev",
            help="Consumo medio EV en kWh/100km (solo --ev; defecto desde perfil o 17.0).",
        ),
    ] = None,
    potencia_dc: Annotated[
        Decimal | None,
        typer.Option(
            "--potencia-dc",
            help="Potencia máxima carga rápida DC del vehículo en kW (defecto perfil o 150).",
        ),
    ] = None,
    soc_inicial: Annotated[
        Decimal,
        typer.Option(
            "--soc-inicial",
            help="Porcentaje inicial de batería al salir (1-100%, defecto 80%).",
        ),
    ] = Decimal("80"),
    margen_llegada: Annotated[
        int | None,
        typer.Option(
            "--margen-llegada",
            help="Porcentaje mínimo de batería al llegar a destino (5-50%, defecto perfil/15%).",
        ),
    ] = None,
    comparar_combustion: Annotated[
        bool,
        typer.Option(
            "--comparar-combustion",
            help="Destaca la comparativa económica EV vs combustión en el resumen.",
        ),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario demo Madrid->Valencia offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON estricto validada por Pydantic."),
    ] = False,
    sin_qr: Annotated[
        bool,
        typer.Option("--sin-qr", "--no-qr", help="No renderiza el código QR en la terminal."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red externas."),
    ] = False,
    sin_espejo: Annotated[
        bool,
        typer.Option(
            "--sin-espejo",
            "--no-mirror",
            help="Desactiva el fallback al snapshot diario de MITECO en GitHub Releases.",
        ),
    ] = False,
    verificar_desvio: Annotated[
        bool,
        typer.Option(
            "--verificar-desvio",
            "--verify-detour",
            help=(
                "Verifica desvío real y sentido de calzada en Valhalla "
                "(Branch-and-Bound, máx. 5, caché SQLite)."
            ),
        ),
    ] = False,
    informe_md: Annotated[
        Path | None,
        typer.Option(
            "--informe-md",
            "--report-md",
            dir_okay=False,
            help="Exporta informe Markdown a esta ruta.",
        ),
    ] = None,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la vista de Ruta en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Encuentra la parada más rentable en ruta (combustión o --ev, ORIGEN DESTINO o Maps URL)."""
    if ctx.invoked_subcommand is not None:
        return
    if parada and len(parada) > 3:
        _fail(
            "Máximo 3 paradas intermedias (--pasando-por).",
            code=2,
            error_code="TOO_MANY_WAYPOINTS",
            hint="Pasa como máximo 3 opciones '--pasando-por'.",
            json_output=json_output,
        )
    if parada:
        import re as _re

        _coord_re = _re.compile(r"^-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?$")
        for _wp_item in parada:
            _stripped = _wp_item.strip()
            if _stripped.lower().startswith(("http://", "https://")) or _coord_re.fullmatch(
                _stripped
            ):
                continue
            _parts = [p.strip() for p in _stripped.split(",") if p.strip()]
            if len(_parts) > 3:
                _fail(
                    f"Máximo 3 paradas intermedias (--pasando-por); recibidas {len(_parts)} "
                    "separadas por comas.",
                    code=2,
                    error_code="TOO_MANY_WAYPOINTS",
                    hint="Pasa un '--pasando-por' por cada parada intermedia (máximo 3).",
                    json_output=json_output,
                )
    if sin_peajes and con_peajes:
        _fail(
            "No puedes combinar --sin-peajes y --con-peajes a la vez.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa solo '--sin-peajes' o '--con-peajes'.",
            json_output=json_output,
        )
    avoid_tolls_override: bool | None = True if sin_peajes else (False if con_peajes else None)
    if ev:
        _execute_ev_route(
            origen=origen,
            destino=destino,
            from_location=desde,
            to_location=hasta,
            via=parada,
            maps_url=url,
            bateria_kwh=bateria_kwh,
            consumo_ev=consumo_ev,
            potencia_dc=potencia_dc,
            soc_inicial=soc_inicial,
            margen_llegada=margen_llegada,
            valor_tiempo=valor_tiempo,
            round_trip=ida_y_vuelta,
            avoid_tolls=avoid_tolls_override,
            comparar_combustion=comparar_combustion,
            demo=demo,
            json_output=json_output,
            no_qr=sin_qr,
            offline=offline,
            verify_detour=verificar_desvio,
        )
        return
    _execute_fuel(
        origen=origen,
        destino=destino,
        from_location=desde,
        to_location=hasta,
        via=parada,
        maps_url=url,
        fuel=carburante,
        liters=litros,
        consumption=consumo,
        range_km=autonomia,
        tank_liters=deposito_litros,
        initial_fuel_pct=combustible_inicial_pct,
        reserve_margin_pct=margen_reserva_pct,
        arrival_fuel_pct=nivel_llegada_pct,
        exclude_low_cost=sin_low_cost,
        major_brands_only=solo_primeras_marcas,
        include_brands=marca,
        exclude_brands=excluir_marca,
        brand_discounts=descuento,
        ignore_discounts=sin_descuentos,
        round_trip=ida_y_vuelta,
        avoid_tolls=avoid_tolls_override,
        time_value=valor_tiempo,
        max_stops=max_paradas,
        stop_penalty_eur=penalizacion_parada,
        demo=demo,
        json_output=json_output,
        no_qr=sin_qr,
        offline=offline,
        sin_espejo=sin_espejo,
        verify_detour=verificar_desvio,
        report_md=informe_md,
        open_tui=tui,
        no_input=no_input,
    )


@ruta_app.command("cerca", cls=_PesetaHelpCommand)
def ruta_cerca_command(
    ubicacion: Annotated[
        str | None,
        typer.Argument(
            help=(
                "Ciudad, dirección, 'lat,lon' o URL de lugar/pin de Google Maps (corta o larga)."
            ),
        ),
    ] = None,
    carburante: Annotated[
        str | None,
        typer.Option("--carburante", "--fuel", help="Combustible (G95E5, G98E5, GOA, GOA+, GLP)."),
    ] = None,
    litros: Annotated[
        Decimal | None,
        typer.Option("--litros", "--liters", help="Litros a repostar (defecto perfil o 45 L)."),
    ] = None,
    radio_km: Annotated[
        Decimal,
        typer.Option("--radio-km", help="Radio de búsqueda en km (defecto 10 km)."),
    ] = Decimal("10"),
    consumo: Annotated[
        Decimal | None,
        typer.Option("--consumo", "--consumption", help="Consumo medio L/100km."),
    ] = None,
    valor_tiempo: Annotated[
        Decimal,
        typer.Option("--valor-tiempo", "--time-value", help="Valor del tiempo en EUR/hora."),
    ] = Decimal("0.00"),
    solo_ida: Annotated[
        bool,
        typer.Option(
            "--solo-ida",
            help="Computa solo desvío de ida (1x) en lugar de ida y vuelta (2x).",
        ),
    ] = False,
    sin_low_cost: Annotated[
        bool | None,
        typer.Option("--sin-low-cost/--incluir-low-cost", help="Excluye low-cost/hipermercados."),
    ] = None,
    solo_primeras_marcas: Annotated[
        bool | None,
        typer.Option("--solo-primeras-marcas/--todas-las-marcas", help="Solo primeras marcas."),
    ] = None,
    marca: Annotated[
        list[str] | None,
        typer.Option("--marca", help="Filtrar por marca (repetible o comas)."),
    ] = None,
    excluir_marca: Annotated[
        list[str] | None,
        typer.Option("--excluir-marca", help="Excluir marca (repetible o comas)."),
    ] = None,
    descuento: Annotated[
        list[str] | None,
        typer.Option("--descuento", help="Descuento fidelización clave:valor (ej. waylet:0.10)."),
    ] = None,
    sin_descuentos: Annotated[
        bool,
        typer.Option("--sin-descuentos", help="Ignora descuentos guardados en el perfil."),
    ] = False,
    verificar_desvio: Annotated[
        bool,
        typer.Option(
            "--verificar-desvio", help="Verifica distancia real por carretera (Valhalla)."
        ),
    ] = False,
    top: Annotated[
        int,
        typer.Option("--top", help="Máximo de estaciones mostradas (defecto 5)."),
    ] = 5,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Escenario local Madrid 100% offline."),
    ] = False,
    sin_qr: Annotated[
        bool,
        typer.Option("--sin-qr", "--no-qr", help="No renderiza código QR en terminal."),
    ] = False,
    sin_espejo: Annotated[
        bool,
        typer.Option(
            "--sin-espejo",
            "--no-mirror",
            help="Desactiva el fallback al snapshot diario de MITECO en GitHub Releases.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve NearbyFuelResult en JSON estricto."),
    ] = False,
) -> None:
    """Busca la gasolinera más barata cerca considerando desvío real y descuentos."""
    if not demo and (not ubicacion or not ubicacion.strip()):
        _fail(
            "Debes indicar una ubicación para 'peseta ruta cerca' o usar --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint="Ejemplo: 'peseta ruta cerca \"Palencia\" --descuento waylet:0.10'.",
            json_output=json_output,
        )
    if radio_km <= Decimal("0") or (litros is not None and litros <= Decimal("0")):
        _fail(
            "El radio (--radio-km) y litros (--litros) deben ser mayores que 0.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--radio-km 10 --litros 45'.",
            json_output=json_output,
        )
    if valor_tiempo < Decimal("0") or top < 1:
        _fail(
            "El valor del tiempo debe ser >= 0 y --top >= 1.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa '--valor-tiempo 0 --top 5'.",
            json_output=json_output,
        )

    from peseta_cli.services.fuel import run_nearby_fuel
    from peseta_core.fuel import FuelBrandConflictError, FuelError, MapUrlParseError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_nearby_fuel(
            location_query=ubicacion,
            demo=demo,
            fuel_type=carburante,
            liters_to_refuel=litros,
            radius_km=radio_km,
            consumption_l_per_100km=consumo,
            one_way_detour=solo_ida,
            time_value_eur_h=valor_tiempo,
            exclude_low_cost=sin_low_cost,
            major_brands_only=solo_primeras_marcas,
            include_brands=marca,
            exclude_brands=excluir_marca,
            brand_discounts=descuento,
            ignore_discounts=sin_descuentos,
            verify_detour=verificar_desvio,
            top_n=top,
            disable_mirror=sin_espejo,
            include_qr=not sin_qr and not json_output,
        )
    except MapUrlParseError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="INVALID_MAPS_URL",
            hint=(
                "Usa un enlace oficial https:// de lugar/pin de Google Maps o indica "
                "una ciudad/coordenadas."
            ),
            json_output=json_output,
            cause=exc,
        )
    except FuelBrandConflictError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="CONFLICTING_BRAND_FILTERS",
            hint="Revisa --sin-low-cost, --marca, --excluir-marca y --descuento.",
            json_output=json_output,
            cause=exc,
        )
    except (FuelError, PiiLeakError, ValueError, OSError) as exc:
        is_bad_fuel = "Tipo de combustible no soportado" in str(exc)
        err_hint = (
            "Usa --carburante G95E5 (gasolina 95), G98E5, GOA (diésel), GOA_PLUS o GLP."
            if is_bad_fuel
            else "Prueba a ampliar --radio-km, relajar filtros o usar --demo."
        )
        _fail(
            f"Error buscando gasolineras cercanas: {exc}",
            code=2 if is_bad_fuel else 1,
            error_code="VALIDATION_ERROR" if is_bad_fuel else "FUEL_OPTIMIZATION_FAILED",
            hint=err_hint,
            json_output=json_output,
            details=getattr(exc, "details", None),
            cause=exc,
        )
    if json_output:
        typer.echo(bundle.result.model_dump_json(indent=2))
    else:
        _print_nearby_fuel_summary(bundle)


@fuel_app.command("optimize")
def optimize_fuel_command(
    from_location: Annotated[
        str | None,
        typer.Option("--from", help="Origen de la ruta (dirección, ciudad o lat,lon)."),
    ] = None,
    to_location: Annotated[
        str | None,
        typer.Option("--to", help="Destino de la ruta (dirección, ciudad o lat,lon)."),
    ] = None,
    via: Annotated[
        list[str] | None,
        typer.Option("--via", help="Parada intermedia opcional (repetible)."),
    ] = None,
    maps_url: Annotated[
        str | None,
        typer.Option("--url", help="URL de ruta de Google Maps o Apple Maps."),
    ] = None,
    fuel: Annotated[
        str | None,
        typer.Option("--fuel", help="Combustible: G95E5, G98E5, GOA, GOA+ o GLP."),
    ] = None,
    liters: Annotated[
        Decimal | None,
        typer.Option("--liters", help="Litros a repostar."),
    ] = None,
    consumption: Annotated[
        Decimal | None,
        typer.Option("--consumption", help="Consumo medio del vehículo (L/100km)."),
    ] = None,
    range_km: Annotated[
        Decimal | None,
        typer.Option("--range-km", help="Autonomía restante opcional (km)."),
    ] = None,
    time_value: Annotated[
        Decimal,
        typer.Option("--time-value", help="Valoración opcional del tiempo en EUR/hora."),
    ] = Decimal("0.00"),
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario demo Madrid->Valencia offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    no_qr: Annotated[
        bool,
        typer.Option("--no-qr", help="No renderiza el código QR en la terminal."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red externas."),
    ] = False,
    verify_detour: Annotated[
        bool,
        typer.Option(
            "--verify-detour",
            help=(
                "Verifica desvío real y sentido de calzada en Valhalla "
                "(Branch-and-Bound, máx. 5, caché SQLite)."
            ),
        ),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Encuentra la gasolinera más rentable en ruta considerando desvíos reales."""
    _execute_fuel(
        from_location=from_location,
        to_location=to_location,
        via=via,
        maps_url=maps_url,
        fuel=fuel,
        liters=liters,
        consumption=consumption,
        range_km=range_km,
        time_value=time_value,
        demo=demo,
        json_output=json_output,
        no_qr=no_qr,
        offline=offline,
        verify_detour=verify_detour,
        report_md=report_md,
    )


def _print_insurance_summary(bundle: "InsuranceAuditBundle") -> None:
    """Renderiza el resumen legible de auditoría de pólizas y preaviso legal."""
    from rich.table import Table

    console = make_console()
    res = bundle.result
    curr = res.current_policy.particular_conditions
    deadlines = res.legal_deadlines

    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Póliza actual: [bold]{curr.insurer} ({curr.product_name})[/bold] · "
        f"Prima anual: [bold]{curr.annual_premium_eur.value:.2f} EUR[/bold] "
        f"(pág. {curr.annual_premium_eur.page_number}) · Ramo: {res.line_of_business}"
    )
    console.print(
        f"Vencimiento: {deadlines.expiry_date.isoformat()} · "
        f"Preaviso baja tomador (1m): "
        f"[bold]{deadlines.policyholder_cancel_deadline.isoformat()}[/bold] "
        f"[{deadlines.status}, {deadlines.days_until_cancel_deadline} d] · "
        f"Preaviso aseguradora (2m): {deadlines.insurer_notice_deadline.isoformat()}"
    )

    table = Table(
        title="Comparativa de presupuestos frente a póliza actual",
        padding=(0, 1),
    )
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Aseg.", overflow="fold")
    table.add_column("Producto", overflow="fold")
    table.add_column("Prima", justify="right", no_wrap=True)
    table.add_column("Ahorro", justify="right", no_wrap=True)
    table.add_column("Franq.", justify="right", no_wrap=True)
    table.add_column("Riesgo", overflow="fold")

    for item in res.comparisons:
        ded_text = (
            f"{item.general_deductible_eur:.0f}€"
            if item.general_deductible_eur is not None
            else "—"
        )
        risk_label = "TRAMPA COBERTURA" if item.has_coverage_trap else "EQUIVALENTE"
        table.add_row(
            str(item.rank),
            item.insurer,
            item.product_name,
            f"{item.annual_premium_eur:.2f}€",
            f"{item.annual_savings_eur:+.2f}€",
            ded_text,
            risk_label,
        )
    console.print(table)

    for item in res.comparisons:
        if item.coverage_alerts:
            console.print(f"[bold yellow]Alertas en {item.insurer}:[/bold yellow]")
            for alert in item.coverage_alerts:
                console.print(f"  • {alert}")
        for exc in item.high_severity_exclusions:
            console.print(
                f'  • [red]Exclusión alta (pág. {exc.page_number}):[/red] "{exc.source_quote}"'
            )

    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


def _print_gas_summary(bundle: "GasSimulationBundle") -> None:
    """Renderiza el resumen legible de Gas Natural en terminal sin --json."""
    from rich.table import Table

    console = make_console()
    out = bundle.output

    proj = " (proyección anual)" if out.is_annual_projection else ""
    fresh = out.catalog_updated_at.strftime("%Y-%m-%d") if out.catalog_updated_at else "N/D"
    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Periodo: {out.start_date} .. {out.end_date} ({out.billing_days} días · {out.territory})"
        f" · Consumo: {out.total_kwh:.2f} kWh (~{out.annualized_kwh:.0f} kWh/año)"
        f" · Catálogo: [bold]{out.catalog_source}[/bold] ({fresh})"
    )
    console.print(
        f"Peaje evaluado: [bold]{out.current_toll}[/bold] "
        f"(inferido: {out.inferred_toll}) · "
        f"Gasto base: [bold]{out.baseline_total_eur:.2f} EUR[/bold] · "
        f"Anualizado{proj}: [bold]{out.baseline_annualized_eur:.2f} EUR/año[/bold]"
    )
    console.print(
        "[dim]TUR (Tarifa de Último Recurso): tarifa regulada trimestral en el BOE "
        "sin permanencia ni servicios añadidos, frente al mercado libre.[/dim]"
    )

    table = Table(
        title=f"Comparativa Gas Natural {out.current_toll} (TUR BOE vs Libre)",
        padding=(0, 1),
    )
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Comerc.", overflow="fold")
    table.add_column("Tarifa", overflow="fold")
    table.add_column("Tipo", overflow="fold")
    table.add_column("Perm.", justify="right", no_wrap=True)
    table.add_column("Periodo", justify="right", no_wrap=True)
    table.add_column("Anual", justify="right", no_wrap=True)
    table.add_column("Ahorro/año", justify="right", no_wrap=True)

    for item in out.comparisons:
        tipo = "TUR BOE" if item.tariff_type == "TUR" else "Libre"
        perm_txt = f"{item.permanence_months}m" if item.permanence_months > 0 else "No"
        table.add_row(
            str(item.rank),
            item.marketer,
            item.tariff_name,
            tipo,
            perm_txt,
            f"{item.simulated_total_eur:.2f}",
            f"{item.annualized_eur:.2f}",
            f"{item.savings_annual_eur:+.2f}",
        )
    console.print(table)

    if out.best_simulation is not None:
        sim = out.best_simulation
        console.print(
            f"Desglose mejor tarifa ({sim.marketer} - {sim.tariff_name}): "
            f"Fijo={sim.fixed_eur:.2f} EUR, Energía={sim.variable_eur:.2f} EUR, "
            f"IEH={sim.ieh_eur:.2f} EUR, Contador={sim.meter_rental_eur:.2f} EUR, "
            f"IVA/Imp={sim.vat_eur:.2f} EUR → [bold]{sim.total_eur:.2f} EUR[/bold]"
        )
    if out.best_offer is not None:
        console.print(
            f"[bold green]Ahorro anual mejor tarifa ({out.best_offer.tariff_name}):[/bold green] "
            f"[bold]{out.best_offer.savings_annual_eur:+.2f} EUR/año[/bold]"
        )
    if out.catalog_source == "cnmc_live":
        console.print("[dim]Fuente ofertas: Comparador de Ofertas CNMC (CC BY-SA 4.0).[/dim]")

    if out.projection_note:
        console.print(f"[yellow]Nota: {out.projection_note}[/yellow]")
    for warning in out.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


def _resolve_gas_entrada(
    entrada: str | None,
    *,
    json_output: bool = False,
) -> tuple[str | None, Path | None]:
    """Autodetecta URL QR CNMC de gas, archivo .txt de QR o factura .pdf sin QR."""
    if entrada is None:
        return None, None

    cleaned = entrada.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned, None

    candidate = Path(cleaned)
    suffix = candidate.suffix.lower()
    if suffix == ".pdf":
        if not candidate.is_file():
            _fail(
                f"No se encontró el PDF '{entrada}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta al archivo PDF o usa '--demo'.",
                json_output=json_output,
            )
        return None, candidate

    if suffix == ".txt":
        if not candidate.is_file():
            _fail(
                f"No se encontró el archivo QR '{entrada}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta al archivo .txt o pasa la URL directa.",
                json_output=json_output,
            )
        return cleaned, None

    if candidate.is_file():
        head_bytes = candidate.read_bytes()[:64]
        if head_bytes.startswith(b"%PDF"):
            return None, candidate
        head_text = head_bytes.decode("utf-8", errors="ignore").lstrip()
        if head_text.startswith(("http://", "https://")):
            return cleaned, None

    _fail(
        f"Entrada posicional '{entrada}' no reconocida en gas.",
        code=2,
        error_code="UNSUPPORTED_INPUT_FORMAT",
        hint="Pasa una URL QR CNMC de gas, archivo .txt/.pdf, o usa '--kwh'/'--m3'/'--demo'.",
        json_output=json_output,
    )


def _execute_gas(
    *,
    entrada: str | None = None,
    kwh: Decimal | None = None,
    m3: Decimal | None = None,
    pcs: Decimal = Decimal("11.70"),
    days: int = 60,
    start_date: str | None = None,
    end_date: str | None = None,
    toll: str | None = None,
    current_eur: Decimal | None = None,
    cp: str | None = None,
    territorio: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    top_n: int = 10,
    sin_permanencia: bool = False,
    solo_regulada: bool = False,
    incluir_locales: bool = False,
    offline: bool = False,
    demo: bool = False,
    json_output: bool = False,
    report_md: Path | None = None,
    open_tui: bool = False,
    no_input: bool = False,
) -> None:
    if json_output and open_tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if open_tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    qr_input, pdf_path = _resolve_gas_entrada(entrada, json_output=json_output)

    if not demo and qr_input is None and pdf_path is None and kwh is None and m3 is None:
        _fail(
            "Debes indicar una URL QR CNMC, archivo .txt/.pdf, --kwh, --m3 o --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint="Ejemplo: 'peseta gas --demo --json' o 'peseta gas --kwh 450 --dias 60 --json'.",
            json_output=json_output,
        )
    if (kwh is not None and kwh < Decimal("0")) or (m3 is not None and m3 < Decimal("0")):
        _fail(
            "--kwh y --m3 no pueden ser negativos.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Indica un consumo >= 0 en kWh o m3.",
            json_output=json_output,
        )
    if pcs <= Decimal("0") or days <= 0 or top_n < 1:
        _fail(
            "--pcs debe ser > 0, --dias/--days >= 1 y --top >= 1.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Valores típicos: --pcs 11.70 --dias 60 --top 10.",
            json_output=json_output,
        )
    if current_eur is not None and current_eur < Decimal("0"):
        _fail(
            "El importe actual no puede ser negativo.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Indica un importe en EUR >= 0.",
            json_output=json_output,
        )

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.clients.errors import VpsRateLimitedError
    from peseta_cli.services.gas import run_gas_simulation
    from peseta_core.gas import GasError
    from peseta_core.privacy import PiiLeakError
    from peseta_core.profile import ProfileValidationError

    try:
        bundle = run_gas_simulation(
            demo=demo,
            qr_input=qr_input,
            pdf_invoice_path=pdf_path,
            kwh=kwh,
            m3=m3,
            pcs=pcs,
            days=days,
            start_date=_parse_optional_iso_date(start_date),
            end_date=_parse_optional_iso_date(end_date),
            toll=toll,
            current_eur=current_eur,
            postal_code=cp,
            territorio=territorio,
            offline=offline,
            top_n=top_n,
            sin_permanencia=sin_permanencia,
            solo_regulada=solo_regulada,
            incluir_locales=incluir_locales,
            ai_provider=provider,
            ai_model=model,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(report_md, render_markdown_report(gas=bundle.output))
    except VpsRateLimitedError as exc:
        _fail_rate_limited(
            exc,
            service_label="el servidor de gas",
            json_output=json_output,
        )
    except (
        GasError,
        AiPipelineError,
        PiiLeakError,
        ProfileValidationError,
        ValueError,
        OSError,
    ) as exc:
        _fail(
            f"Error en simulación de gas: {exc}",
            code=1,
            error_code="GAS_SIMULATION_FAILED",
            hint="Verifica QR CNMC, peaje (RL1/RL2/RL3), fechas ISO o 'peseta ayuda gas'.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(bundle.output.model_dump_json(indent=2) + "\n")
        return

    if open_tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, gas_bundle=bundle, initial_tab="tab-gas").run()
        return

    _print_gas_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


def _print_heating_summary(out: Any) -> None:
    """Renderiza comparativa anual y payback de calefacción en <= 80 columnas."""
    from rich.table import Table

    console = make_console()
    ins_txt = f" · Aislamiento: {out.insulation}" if out.insulation else ""
    m2_txt = f" ({out.surface_m2:.0f} m²)" if out.surface_m2 is not None else ""
    _terr_labels = {
        "PENINSULA_BALEARES": "Península/Baleares",
        "CANARIAS": "Canarias",
        "CEUTA": "Ceuta",
        "MELILLA": "Melilla",
    }
    terr_txt = _terr_labels.get(out.territory, out.territory)
    console.print("[bold cyan]Comparativa de calefacción (coste anual real)[/bold cyan]")
    console.print(
        f"Demanda: {out.thermal_demand_kwh:.0f} kWh/año{m2_txt} · "
        f"Zona CTE: {out.climate_zone}{ins_txt} · Territorio: {terr_txt}"
    )
    console.print(
        f"Catálogos: gas={out.gas_catalog_source}, luz={out.electricity_catalog_source} · "
        f"Peaje gas: {out.inferred_gas_toll}"
    )
    table = Table(title="Sistemas comparados (EUR/año)", padding=(0, 1))
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Sistema", overflow="fold")
    table.add_column("Rend.", justify="right", no_wrap=True)
    table.add_column("Energía", justify="right", no_wrap=True)
    table.add_column("Fijo", justify="right", no_wrap=True)
    table.add_column("Imp.", justify="right", no_wrap=True)
    table.add_column("Total", justify="right", no_wrap=True)
    if out.payback is not None:
        table.add_column("Ahorro", justify="right", no_wrap=True)
    for row in out.systems:
        cells = [
            str(row.rank),
            row.system_name,
            f"{row.efficiency_or_cop:.2f}",
            f"{row.energy_annual_eur:.0f}",
            f"{row.fixed_annual_eur:.0f}",
            f"{row.taxes_annual_eur:.0f}",
            f"{row.total_annual_eur:.2f}",
        ]
        if out.payback is not None:
            sav = row.annual_savings_vs_current_eur
            cells.append(f"{sav:+.0f}" if sav is not None else "-")
        table.add_row(*cells)
    console.print(table)
    best = out.cheapest_system
    console.print(
        f"[bold green]Más barata:[/bold green] {best.system_name} "
        f"({best.total_annual_eur:.2f} EUR/año · "
        f"{best.cost_per_kwh_thermal_eur:.4f} EUR/kWh térmico)"
    )
    if out.payback is not None:
        console.print(f"[bold]Payback:[/bold] {out.payback.verdict}")
    for note in out.assumptions[:3]:
        console.print(f"[dim]Nota: {note}[/dim]")
    for warning in out.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@gas_app.command("calefaccion", cls=_PesetaHelpCommand)
def gas_calefaccion_command(
    demanda_kwh_termicos: Annotated[
        Decimal | None,
        typer.Option(
            "--demanda-kwh-termicos",
            "--demanda-kwh",
            help="Demanda térmica útil anual en kWh/año.",
        ),
    ] = None,
    m2: Annotated[
        Decimal | None,
        typer.Option("--m2", help="Superficie calefactada en m² para estimar demanda CTE."),
    ] = None,
    zona_climatica: Annotated[
        str,
        typer.Option(
            "--zona-climatica",
            "--zona",
            help="Zona climática invernal CTE: A, B, C, D o E.",
        ),
    ] = "D",
    aislamiento: Annotated[
        str,
        typer.Option("--aislamiento", help="Nivel de aislamiento: malo, medio o bueno."),
    ] = "medio",
    sistema_actual: Annotated[
        str | None,
        typer.Option(
            "--sistema-actual",
            "--actual",
            help="Sistema actual: gas, gasoleo, electrico, aerotermia o aire_aire.",
        ),
    ] = None,
    coste_cambio_eur: Annotated[
        Decimal | None,
        typer.Option(
            "--coste-cambio-eur",
            "--coste-cambio",
            help="Inversión estimada para cambiar de sistema (EUR).",
        ),
    ] = None,
    rendimiento_gas: Annotated[
        Decimal,
        typer.Option("--rendimiento-gas", help="Rendimiento caldera gas (defecto 0,92)."),
    ] = Decimal("0.92"),
    scop: Annotated[
        Decimal | None,
        typer.Option("--scop", help="SCOP estacional de aerotermia (override por zona)."),
    ] = None,
    scop_aire_aire: Annotated[
        Decimal | None,
        typer.Option(
            "--scop-aire-aire",
            help="SCOP estacional de bomba aire-aire / splits (override por zona).",
        ),
    ] = None,
    rendimiento_gasoleo: Annotated[
        Decimal,
        typer.Option(
            "--rendimiento-gasoleo",
            help="Rendimiento caldera de gasóleo C (defecto 0,85).",
        ),
    ] = Decimal("0.85"),
    precio_gasoleo_c: Annotated[
        Decimal | None,
        typer.Option("--precio-gasoleo-c", help="Precio gasóleo C en EUR/L (imp. incl.)."),
    ] = None,
    acumuladores_valle: Annotated[
        bool,
        typer.Option(
            "--acumuladores-valle",
            help="Modela calefacción eléctrica como acumuladores en valle P3.",
        ),
    ] = False,
    cp: Annotated[
        str | None,
        typer.Option("--cp", "--postal-code", help="Código postal (territorio fiscal)."),
    ] = None,
    territorio: Annotated[
        str | None,
        typer.Option(
            "--territorio",
            help="Territorio fiscal: peninsula, baleares, canarias, ceuta o melilla.",
        ),
    ] = None,
    incluir_locales: Annotated[
        bool,
        typer.Option(
            "--incluir-locales",
            help="Incluye tarifas CNMC locales o restringidas por provincia.",
        ),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No usa red; lee caché SQLite o catálogo curado."),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Compara vivienda tipo 90 m² zona D 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve JSON estricto validado en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Compara coste anual y amortización: gas TUR, aerotermia, aire-aire, eléctrico y gasóleo."""
    _ = no_input
    use_json = _json_enabled(json_output)
    from peseta_cli.services.gas import run_heating_comparison
    from peseta_core.gas import GasError
    from peseta_core.privacy import PiiLeakError

    try:
        out = run_heating_comparison(
            demo=demo,
            thermal_demand_kwh=demanda_kwh_termicos,
            surface_m2=m2,
            climate_zone=zona_climatica,
            insulation=aislamiento,
            current_system=sistema_actual,
            switch_cost_eur=coste_cambio_eur,
            gas_efficiency=rendimiento_gas,
            scop=scop,
            scop_aire_aire=scop_aire_aire,
            oil_efficiency=rendimiento_gasoleo,
            heating_oil_price_eur_l=precio_gasoleo_c,
            electric_offpeak_storage=acumuladores_valle,
            postal_code=cp,
            territorio=territorio,
            incluir_locales=incluir_locales,
            offline=offline,
        )
    except (GasError, InvalidOperation) as exc:
        msg = str(exc) if isinstance(exc, GasError) else "Valor numérico inválido o fuera de rango."
        msg_low = msg.lower()
        if "zona climática" in msg_low or "zona climatica" in msg_low:
            hint = "Valores permitidos: A, B, C, D o E."
        elif "aislamiento" in msg_low:
            hint = "Valores permitidos: bajo, medio o alto (también malo o bueno)."
        elif "sistema" in msg_low:
            hint = "Valores permitidos: gas, gasoleo, electrico o aerotermia."
        elif "territorio" in msg_low:
            hint = "Valores permitidos: peninsula, baleares, canarias, ceuta o melilla."
        elif "código postal" in msg_low or "codigo postal" in msg_low:
            hint = "Indica un código postal español de 5 dígitos (ej. 28013)."
        else:
            hint = "Indica '--demanda-kwh-termicos', '--m2' o '--demo'."
        _fail(
            msg,
            code=2,
            error_code="INVALID_HEATING_INPUT",
            hint=hint,
            json_output=use_json,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Salida bloqueada por seguridad.",
            json_output=use_json,
            cause=exc,
        )

    if use_json:
        sys.stdout.write(out.model_dump_json(indent=2) + "\n")
        return
    _print_heating_summary(out)


@gas_app.callback(invoke_without_command=True)
def gas_main_command(
    ctx: typer.Context,
    entrada: Annotated[
        str | None,
        typer.Argument(
            help="URL QR CNMC de gas, archivo .txt o factura PDF sin QR (requiere peseta[ai]).",
        ),
    ] = None,
    kwh: Annotated[
        Decimal | None,
        typer.Option("--kwh", help="Consumo de gas en kWh durante el periodo."),
    ] = None,
    m3: Annotated[
        Decimal | None,
        typer.Option("--m3", help="Consumo de gas en metros cúbicos (m3)."),
    ] = None,
    pcs: Annotated[
        Decimal,
        typer.Option("--pcs", help="Factor de conversión PCS en kWh/m3 (defecto 11,70)."),
    ] = Decimal("11.70"),
    dias: Annotated[
        int,
        typer.Option("--dias", "--days", help="Duración del periodo en días si no hay fechas."),
    ] = 60,
    inicio: Annotated[
        str | None,
        typer.Option("--inicio", "--start-date", help="Fecha de inicio (YYYY-MM-DD)."),
    ] = None,
    fin: Annotated[
        str | None,
        typer.Option("--fin", "--end-date", help="Fecha de fin (YYYY-MM-DD)."),
    ] = None,
    peaje: Annotated[
        str | None,
        typer.Option("--peaje", "--toll", help="Peaje contratado: RL1, RL2 o RL3."),
    ] = None,
    importe_actual: Annotated[
        Decimal | None,
        typer.Option(
            "--importe-actual",
            "--current-eur",
            help="Importe actual de la factura del periodo (EUR).",
        ),
    ] = None,
    cp: Annotated[
        str | None,
        typer.Option("--cp", "--postal-code", help="Código postal (territorio fiscal)."),
    ] = None,
    territorio: Annotated[
        str | None,
        typer.Option(
            "--territorio",
            help="Territorio fiscal: peninsula, baleares, canarias, ceuta o melilla.",
        ),
    ] = None,
    proveedor: Annotated[
        str | None,
        typer.Option(
            "--proveedor",
            "--provider",
            help="Proveedor LLM para factura PDF sin QR (openai, anthropic, gemini, ollama).",
        ),
    ] = None,
    modelo: Annotated[
        str | None,
        typer.Option("--modelo", "--model", help="Modelo LLM concreto para factura PDF sin QR."),
    ] = None,
    top: Annotated[
        int,
        typer.Option("--top", help="Número máximo de tarifas mostradas (defecto 10)."),
    ] = 10,
    sin_permanencia: Annotated[
        bool,
        typer.Option("--sin-permanencia", help="Incluye únicamente tarifas sin permanencia."),
    ] = False,
    solo_regulada: Annotated[
        bool,
        typer.Option("--solo-regulada", help="Muestra únicamente la tarifa regulada TUR (BOE)."),
    ] = False,
    incluir_locales: Annotated[
        bool,
        typer.Option(
            "--incluir-locales",
            help="Incluye tarifas CNMC restringidas a otras provincias o territorios.",
        ),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="No realiza llamadas de red; usa caché SQLite local o catálogo curado.",
        ),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el escenario demo RL.2 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON estricto validada por Pydantic."),
    ] = False,
    informe_md: Annotated[
        Path | None,
        typer.Option(
            "--informe-md",
            "--report-md",
            dir_okay=False,
            help="Exporta informe Markdown a esta ruta.",
        ),
    ] = None,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la vista de Gas en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Simula Gas Natural (QR CNMC, PDF, kWh/m3, RL.1/RL.2/RL.3, TUR BOE e IEH)."""
    if ctx.invoked_subcommand is not None:
        return
    _execute_gas(
        entrada=entrada,
        kwh=kwh,
        m3=m3,
        pcs=pcs,
        days=dias,
        start_date=inicio,
        end_date=fin,
        toll=peaje,
        current_eur=importe_actual,
        cp=cp,
        territorio=territorio,
        provider=proveedor,
        model=modelo,
        top_n=top,
        sin_permanencia=sin_permanencia,
        solo_regulada=solo_regulada,
        incluir_locales=incluir_locales,
        offline=offline,
        demo=demo,
        json_output=json_output,
        report_md=informe_md,
        open_tui=tui,
        no_input=no_input,
    )


@gas_app.command("simulate", hidden=True)
def simulate_gas_command(
    kwh: Annotated[
        Decimal | None,
        typer.Option("--kwh", help="Consumo de gas en kWh durante el periodo."),
    ] = None,
    m3: Annotated[
        Decimal | None,
        typer.Option("--m3", help="Consumo de gas en metros cúbicos (m3)."),
    ] = None,
    pcs: Annotated[
        Decimal,
        typer.Option("--pcs", help="Factor de conversión PCS en kWh/m3 (defecto 11,70)."),
    ] = Decimal("11.70"),
    days: Annotated[
        int,
        typer.Option("--days", help="Duración del periodo en días si no indicas fechas."),
    ] = 60,
    start_date: Annotated[
        str | None,
        typer.Option("--start-date", help="Fecha de inicio (YYYY-MM-DD)."),
    ] = None,
    end_date: Annotated[
        str | None,
        typer.Option("--end-date", help="Fecha de fin (YYYY-MM-DD)."),
    ] = None,
    toll: Annotated[
        str | None,
        typer.Option("--toll", help="Peaje contratado: RL1, RL2 o RL3."),
    ] = None,
    current_eur: Annotated[
        Decimal | None,
        typer.Option("--current-eur", help="Importe actual de la factura del periodo (EUR)."),
    ] = None,
    cp: Annotated[
        str | None,
        typer.Option("--cp", "--postal-code", help="Código postal (territorio fiscal)."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el escenario demo RL.2 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Simula Gas Natural (RL.1/RL.2/RL.3, TUR BOE, IEH y ofertas de mercado libre)."""
    _execute_gas(
        kwh=kwh,
        m3=m3,
        pcs=pcs,
        days=days,
        start_date=start_date,
        end_date=end_date,
        toll=toll,
        current_eur=current_eur,
        cp=cp,
        demo=demo,
        json_output=json_output,
        report_md=report_md,
    )


def _execute_insurance(
    *,
    poliza_actual: Path | None = None,
    current: Path | None = None,
    quote: list[Path] | None = None,
    line: str = "auto",
    provider: str | None = None,
    model: str | None = None,
    fecha_referencia: str | None = None,
    demo: bool = False,
    json_output: bool = False,
    report_md: Path | None = None,
    open_tui: bool = False,
    no_input: bool = False,
) -> None:
    if json_output and open_tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if open_tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    resolved_current = current
    if poliza_actual is not None:
        if not poliza_actual.is_file():
            _fail(
                f"No se encontró el PDF '{poliza_actual}'.",
                code=2,
                error_code="INPUT_NOT_FOUND",
                hint="Comprueba la ruta del PDF de tu póliza o usa '--demo'.",
                json_output=json_output,
            )
        if resolved_current is not None and resolved_current != poliza_actual:
            _fail(
                "PDF posicional y --current apuntan a archivos distintos.",
                code=2,
                error_code="CONFLICTING_INPUTS",
                hint="Indica el PDF actual una sola vez.",
                json_output=json_output,
            )
        resolved_current = poliza_actual

    if not demo and (resolved_current is None or not quote):
        _fail(
            "Debes indicar el PDF de póliza actual junto con 1-3 --presupuesto, o --demo.",
            code=2,
            error_code="MISSING_INPUT",
            hint="Ejemplo: 'peseta seguros --demo --json' o 'peseta ayuda seguros'.",
            json_output=json_output,
        )

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.services.insurance import run_insurance_audit
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError

    try:
        from datetime import date

        ref_date: date | None = None
        if fecha_referencia is not None:
            ref_date = date.fromisoformat(fecha_referencia.strip())

        bundle = run_insurance_audit(
            demo=demo,
            current_pdf=resolved_current,
            quote_pdfs=quote,
            line_of_business=line,
            provider=provider,
            model=model,
            reference_date=ref_date,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(report_md, render_markdown_report(insurance=bundle.result))
    except (InsuranceError, AiPipelineError, PiiLeakError, ValueError, OSError) as exc:
        _fail(
            f"Error en auditoría de seguros: {exc}",
            code=1,
            error_code="INSURANCE_AUDIT_FAILED",
            hint="Verifica peseta[ai], clave LLM, citas PDF o prueba con '--demo'.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(bundle.result.model_dump_json(indent=2) + "\n")
        return

    if open_tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, insurance_bundle=bundle, initial_tab="tab-insurance").run()
        return

    _print_insurance_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


def _print_telco_summary(out: Any) -> None:
    """Renderiza en consola la comparativa de combinaciones fibra + móvil + fijo."""
    from rich.panel import Panel
    from rich.table import Table

    console = make_console()
    best = out.best_overall
    req = out.request
    lines_txt = (
        ", ".join(f"{ln.min_gb} GB" if ln.min_gb < 1000 else "Ilimitada" for ln in req.mobile_lines)
        if req.mobile_lines
        else "sin líneas móviles"
    )
    fijo_txt = "sí" if req.needs_landline else "no"
    req_parts = [f"fibra >= {req.min_fiber_mbps} Mbps", f"líneas: {lines_txt}", f"fijo: {fijo_txt}"]
    if req.networks:
        req_parts.append(f"red: {', '.join(req.networks)}")
    if req.excluded_networks:
        req_parts.append(f"sin red: {', '.join(req.excluded_networks)}")
    if req.requires_5g:
        req_parts.append("5G")
    if req.no_permanence_only:
        req_parts.append("sin permanencia")
    if req.include_promos:
        req_parts.append("con promos (1er año)")
    if req.single_operator_only:
        req_parts.append("solo un operador")
    if req.streaming_services:
        req_parts.append(f"streaming: {', '.join(req.streaming_services)}")
    summary_lines = [
        f"Requisitos: {' | '.join(req_parts)}",
        f"Mejor combinación (#1): {best.strategy_label} ({', '.join(best.operators)})",
        (
            f"Coste definitivo: {best.definitive_monthly_eur:.2f} €/mes "
            f"({best.definitive_annual_eur:.2f} €/año) | "
            f"1er año (con promos): {best.first_year_total_eur:.2f} €/año | "
            f"Permanencia máx.: {best.max_permanence_months} meses"
        ),
    ]
    if out.best_single_operator is not None and out.best_split is not None:
        delta = out.split_vs_single_annual_delta_eur or 0
        if delta > 0:
            summary_lines.append(
                f"Operador único ({out.best_single_operator.primary_operator}): "
                f"{out.best_single_operator.effective_rank_annual_eur:.2f} €/año vs "
                f"Multioperador ({', '.join(out.best_split.operators)}): "
                f"{out.best_split.effective_rank_annual_eur:.2f} €/año "
                f"(ahorro combinando: {delta:.2f} €/año)"
            )
        else:
            summary_lines.append(
                f"Operador único ({out.best_single_operator.primary_operator}): "
                f"{out.best_single_operator.effective_rank_annual_eur:.2f} €/año "
                f"(iguala o mejora al multioperador por {abs(delta):.2f} €/año)"
            )
    if req.current_monthly_eur is not None:
        summary_lines.append(
            f"Ahorro frente a tu cuota actual ({req.current_monthly_eur:.2f} €/mes): "
            f"{out.annual_savings_eur:.2f} €/año"
        )
    if req.streaming_services:
        inc_txt = ", ".join(best.included_streaming) or "ninguno"
        std_txt = ", ".join(best.standalone_streaming_services) or "ninguno"
        summary_lines.append(
            f"Streaming en #1 — incluido: {inc_txt} | aparte: {std_txt} "
            f"(+{best.standalone_streaming_eur_month:.2f} €/mes)"
        )
    summary_lines.append(
        f"Fuente: {out.catalog_source} | degradado: {'sí' if out.degraded_mode else 'no'} | "
        f"candidatos evaluados: {out.candidate_count_evaluated}"
    )
    console.print(Panel("\n".join(summary_lines), title="Resumen Telco — peseta"))

    table = Table(
        title=f"Top {len(out.top_combinations)} combinaciones (IVA incl.)", padding=(0, 1)
    )
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Tipo", overflow="fold")
    table.add_column("Oper.", overflow="fold")
    table.add_column("Fibra / Base", overflow="fold")
    table.add_column("1º año", justify="right", no_wrap=True)
    table.add_column("€/mes", justify="right", no_wrap=True)
    table.add_column("€/año", justify="right", no_wrap=True)
    table.add_column("Perm", justify="right", no_wrap=True)

    compact_strategies = {
        "convergent_single": "Convergente",
        "unbundled_single": "1 oper.",
        "multi_operator_split": "Multioper.",
    }
    for idx, combo in enumerate(out.top_combinations, start=1):
        base_txt = (
            f"{combo.fiber_offer.operator} {combo.fiber_offer.tariff_name}"
            if combo.fiber_offer is not None
            else "Solo móvil"
        )
        if combo.landline_addon_eur_month > 0:
            base_txt += f" (+fijo {combo.landline_addon_eur_month:.2f}€)"
        table.add_row(
            str(idx),
            compact_strategies.get(combo.strategy, combo.strategy_label),
            ", ".join(combo.operators),
            base_txt,
            f"{combo.first_year_total_eur:.2f}",
            f"{combo.definitive_monthly_eur:.2f}",
            f"{combo.definitive_annual_eur:.2f}",
            f"{combo.max_permanence_months}m",
        )
    console.print(table)

    if best.line_assignments:
        lines_table = Table(title="Desglose de líneas móviles en la opción #1", padding=(0, 1))
        lines_table.add_column("L", justify="right", no_wrap=True)
        lines_table.add_column("GB", justify="right", no_wrap=True)
        lines_table.add_column("Operador / Oferta", overflow="fold")
        lines_table.add_column("Tipo", overflow="fold")
        lines_table.add_column("€/mes", justify="right", no_wrap=True)
        allocation_labels = {
            "included_in_bundle": "Incluida en pack",
            "convergent_extra_line": "Adicional pack",
            "standalone_mobile": "Móvil independiente",
        }
        for item in best.line_assignments:
            gb_txt = "Ilim." if item.required_gb >= 1000 else str(item.required_gb)
            lines_table.add_row(
                str(item.line_index + 1),
                gb_txt,
                f"{item.operator} — {item.tariff_name}",
                allocation_labels.get(item.allocation_kind, item.allocation_kind),
                f"{item.monthly_eur:.2f}",
            )
        console.print(lines_table)

    if out.commitment_analysis is not None:
        ca = out.commitment_analysis
        verdict_labels = {
            "switch_now": "Cambiar hoy",
            "wait_end_of_commitment": "Esperar fin permanencia",
            "stay_current": "Mantener tarifa actual",
        }
        cm_lines = [
            f"Veredicto: {verdict_labels.get(ca.recommendation, ca.recommendation)}",
            (
                f"Ahorro: {ca.monthly_savings_eur:+.2f} EUR/mes | "
                f"Penalización: {ca.cancellation_penalty_eur:.2f} EUR"
                + (
                    f" | Amort.: {ca.break_even_months:.1f} m"
                    if ca.break_even_months is not None
                    else ""
                )
            ),
            (
                f"Cambiar hoy — 12m: {ca.switch_now_net_12m_eur:+.2f} EUR | "
                f"24m: {ca.switch_now_net_24m_eur:+.2f} EUR"
            ),
        ]
        if (
            ca.remaining_commitment_months is not None
            and ca.wait_net_12m_eur is not None
            and ca.wait_net_24m_eur is not None
            and ca.net_advantage_switch_now_vs_wait_eur is not None
        ):
            cm_lines.append(
                f"Esperar {ca.remaining_commitment_months}m — "
                f"12m: {ca.wait_net_12m_eur:+.2f} EUR | "
                f"24m: {ca.wait_net_24m_eur:+.2f} EUR"
            )
            adv = ca.net_advantage_switch_now_vs_wait_eur
            cm_lines.append(f"Ventaja cambiar hoy vs esperar: {adv:+.2f} EUR")
        cm_lines.append(ca.proration_note)
        console.print(Panel("\n".join(cm_lines), title="Simulador de Permanencia"))

    for warn in out.warnings:
        console.print(f"[yellow]Aviso:[/yellow] {warn}")


@app.command("telco", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_MAIN)
def telco_command(
    fibra: Annotated[
        int,
        typer.Option("--fibra", help="Velocidad mínima de fibra en Mbps (0 = solo móvil)."),
    ] = 600,
    moviles: Annotated[
        str | None,
        typer.Option(
            "--moviles",
            help="GB mínimos por línea móvil separados por comas (ej. '50,100' o 'ilimitado,30').",
        ),
    ] = None,
    movil: Annotated[
        list[str] | None,
        typer.Option(
            "--movil",
            help="GB mínimos de una línea móvil (repetible, ej. --movil 50 --movil 25).",
        ),
    ] = None,
    fijo: Annotated[
        bool,
        typer.Option("--fijo/--sin-fijo", help="Exigir teléfono fijo incluido o complemento."),
    ] = False,
    red: Annotated[
        list[str] | None,
        typer.Option(
            "--red",
            help=(
                "Filtrar por red física preferida: movistar, orange, vodafone, masorange, digi, "
                "adamo o avatel (repetible o separado por comas)."
            ),
        ),
    ] = None,
    excluir_red: Annotated[
        list[str] | None,
        typer.Option(
            "--excluir-red",
            help=(
                "Excluir redes físicas (fibra o móvil): movistar, orange, vodafone, masorange, "
                "digi, adamo o avatel (repetible o separado por comas)."
            ),
        ),
    ] = None,
    solo_un_operador: Annotated[
        bool,
        typer.Option(
            "--solo-un-operador",
            help="Desactiva combinaciones multioperador (solo un único operador).",
        ),
    ] = False,
    streaming: Annotated[
        str | None,
        typer.Option(
            "--streaming",
            help=(
                "Servicios de streaming/TV separados por comas: "
                "netflix, dazn, prime, max, disney, movistar_plus."
            ),
        ),
    ] = None,
    red_5g: Annotated[
        bool,
        typer.Option("--5g", help="Exigir cobertura 5G en todas las líneas."),
    ] = False,
    actual: Annotated[
        str | None,
        typer.Option(
            "--actual",
            "--gasto-actual",
            "--importe-actual",
            help="Cuota mensual actual en EUR (IVA incl.) para ahorro.",
        ),
    ] = None,
    penalizacion_baja: Annotated[
        str | None,
        typer.Option(
            "--penalizacion-baja",
            "--penalizacion",
            help="Penalización por baja anticipada en EUR (requiere --importe-actual).",
        ),
    ] = None,
    meses_permanencia: Annotated[
        int | None,
        typer.Option(
            "--meses-permanencia",
            "--permanencia-meses",
            "--permanencia",
            help="Meses restantes de permanencia (0..60, art. 67 LGTel).",
        ),
    ] = None,
    penalizacion_fija: Annotated[
        bool,
        typer.Option(
            "--penalizacion-fija",
            help="Tratar la penalización como fija en lugar de prorrateable.",
        ),
    ] = False,
    sin_permanencia: Annotated[
        bool,
        typer.Option("--sin-permanencia", help="Excluir ofertas con permanencia (>0 meses)."),
    ] = False,
    incluir_promos: Annotated[
        bool,
        typer.Option(
            "--incluir-promos",
            help="Ordenar por coste del 1er año con promociones temporales.",
        ),
    ] = False,
    incluir_historicas: Annotated[
        bool,
        typer.Option(
            "--incluir-historicas",
            help="Incluye ofertas históricas/descatalogadas (ej. Silbö) excluidas por defecto.",
        ),
    ] = False,
    top: Annotated[
        int,
        typer.Option("--top", help="Número máximo de combinaciones mostradas (1..20)."),
    ] = 5,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Escenario de demostración offline (600 Mbps + 2 líneas)."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Usa únicamente caché SQLite local o catálogo curado sin red.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emitir TelcoOptimizationOutput en JSON estricto."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la comparativa Telco en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Modo no interactivo explícito."),
    ] = False,
) -> None:
    """Optimiza combinaciones de fibra, fijo, móvil y streaming entre 17 operadores/OMVs."""
    from decimal import Decimal, InvalidOperation

    from pydantic import ValidationError

    from peseta_cli.clients.errors import VpsRateLimitedError
    from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
    from peseta_core.privacy import PiiLeakError
    from peseta_core.telco import (
        TelcoError,
        normalize_streaming_services,
        normalize_telco_networks,
    )

    if json_output and tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    if moviles is not None and movil is not None:
        _fail(
            "No puedes combinar --moviles y --movil en la misma llamada.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--moviles 50,25,10' o repite '--movil 50 --movil 25 --movil 10'.",
            json_output=json_output,
        )
    effective_moviles = (
        ",".join(movil) if movil is not None else (moviles if moviles is not None else "50")
    )

    parsed_actual: Decimal | None = None
    if actual is not None:
        try:
            parsed_actual = Decimal(actual.strip().replace(",", "."))
        except InvalidOperation as exc:
            _fail(
                f"Importe inválido para --actual/--gasto-actual: '{actual}'.",
                code=2,
                error_code="INVALID_AMOUNT",
                hint="Usa un importe numérico positivo en euros, ej. --actual 59.90",
                json_output=json_output,
                cause=exc,
            )
        if parsed_actual <= 0:
            _fail(
                "El importe --actual/--gasto-actual debe ser estrictamente positivo.",
                code=2,
                error_code="INVALID_AMOUNT",
                hint="Indica tu cuota mensual actual (> 0), ej. --actual 68",
                json_output=json_output,
            )

    parsed_penalty: Decimal | None = None
    if penalizacion_baja is not None:
        try:
            parsed_penalty = Decimal(penalizacion_baja.strip().replace(",", "."))
        except InvalidOperation as exc:
            _fail(
                f"Importe inválido para --penalizacion-baja: '{penalizacion_baja}'.",
                code=2,
                error_code="INVALID_AMOUNT",
                hint="Usa un importe numérico >= 0 en euros, ej. --penalizacion-baja 120",
                json_output=json_output,
                cause=exc,
            )
        if parsed_penalty < 0:
            _fail(
                "La penalización (--penalizacion-baja) no puede ser negativa.",
                code=2,
                error_code="INVALID_AMOUNT",
                hint="Indica un importe >= 0 en euros, ej. --penalizacion-baja 120",
                json_output=json_output,
            )

    if meses_permanencia is not None and not (0 <= meses_permanencia <= 60):
        _fail(
            "Los meses de permanencia (--meses-permanencia) deben estar entre 0 y 60.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Ejemplo: '--meses-permanencia 5'.",
            json_output=json_output,
        )
    if parsed_penalty is not None and parsed_penalty > 0 and parsed_actual is None and not demo:
        _fail(
            "Para simular permanencia (--penalizacion-baja) indica tu cuota actual.",
            code=2,
            error_code="MISSING_CURRENT_AMOUNT",
            hint="Añade '--importe-actual 78' (o '--actual 78').",
            json_output=json_output,
        )
    if meses_permanencia is not None and (parsed_penalty is None or parsed_penalty <= 0):
        _fail(
            "Indica --penalizacion-baja (> 0) junto con --meses-permanencia.",
            code=2,
            error_code="MISSING_PENALTY_AMOUNT",
            hint="Ejemplo: '--penalizacion-baja 120 --meses-permanencia 5'.",
            json_output=json_output,
        )

    try:
        parsed_networks = normalize_telco_networks(red) if red else None
        parsed_excluded_networks = normalize_telco_networks(excluir_red) if excluir_red else None
        parsed_streaming = normalize_streaming_services(streaming) if streaming else None
        line_reqs = parse_mobile_lines_spec(effective_moviles) if not demo else None
        result = run_telco_optimization(
            demo=demo,
            min_fiber_mbps=fibra,
            mobile_lines=line_reqs,
            needs_landline=fijo,
            requires_5g=red_5g,
            no_permanence_only=sin_permanencia,
            include_promos=incluir_promos,
            include_historical=incluir_historicas,
            networks=parsed_networks,
            excluded_networks=parsed_excluded_networks,
            single_operator_only=solo_un_operador,
            streaming_services=parsed_streaming,
            current_monthly_eur=parsed_actual,
            cancellation_penalty_eur=parsed_penalty,
            remaining_commitment_months=meses_permanencia,
            fixed_penalty=penalizacion_fija,
            top_n=top,
            offline=offline,
        )
    except VpsRateLimitedError as exc:
        _fail_rate_limited(
            exc,
            service_label="el servidor de telecomunicaciones",
            json_output=json_output,
        )
    except (TelcoError, ValidationError, ValueError) as exc:
        if isinstance(exc, ValidationError) and exc.errors():
            clean_msg = str(exc.errors()[0].get("msg", exc)).removeprefix("Value error, ")
        else:
            clean_msg = str(exc)
        _fail(
            f"Error de validación en optimización telco: {clean_msg}",
            code=2,
            error_code="TELCO_VALIDATION_ERROR",
            hint="Prueba con 'peseta telco --demo' o revisa --fibra, --moviles, --red y --top.",
            json_output=json_output,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            f"Bloqueo de privacidad PII en telco: {exc}",
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Revisa que no haya identificadores personales en los parámetros o notas.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(result.model_dump_json(indent=2) + "\n")
        return

    if tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, telco_output=result, initial_tab="tab-telco").run()
        return

    _print_telco_summary(result)


@seguros_app.callback(invoke_without_command=True)
def seguros_command(
    ctx: typer.Context,
    pdf_actual: Annotated[
        Path | None,
        typer.Argument(
            help="PDF de tu póliza actual (requiere peseta[ai] para extracción).",
        ),
    ] = None,
    presupuesto: Annotated[
        list[Path] | None,
        typer.Option(
            "--presupuesto",
            "--quote",
            exists=True,
            dir_okay=False,
            help="PDF de presupuesto alternativo (repetible de 1 a 3 veces).",
        ),
    ] = None,
    poliza_actual: Annotated[
        Path | None,
        typer.Option(
            "--poliza-actual",
            "--current",
            exists=True,
            dir_okay=False,
            help="PDF de la póliza actual (equivalente al argumento posicional).",
        ),
    ] = None,
    ramo: Annotated[
        str,
        typer.Option("--ramo", "--line", help="Ramo: auto, hogar, salud o vida."),
    ] = "auto",
    proveedor: Annotated[
        str | None,
        typer.Option(
            "--proveedor",
            "--provider",
            help="Proveedor LLM: openai, anthropic, gemini u ollama.",
        ),
    ] = None,
    modelo: Annotated[
        str | None,
        typer.Option("--modelo", "--model", help="Nombre de modelo LLM opcional."),
    ] = None,
    fecha_referencia: Annotated[
        str | None,
        typer.Option(
            "--fecha-referencia",
            help="Fecha de referencia ISO YYYY-MM-DD (art. 22 LCS).",
        ),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Audita el escenario demo de seguros 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON estricto validada por Pydantic."),
    ] = False,
    informe_md: Annotated[
        Path | None,
        typer.Option(
            "--informe-md",
            "--report-md",
            dir_okay=False,
            help="Exporta informe Markdown a esta ruta.",
        ),
    ] = None,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la vista de Seguros en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Audita pólizas PDF, compara renovaciones o genera cartas de baja art. 22 LCS."""
    if ctx.invoked_subcommand is not None:
        return
    _execute_insurance(
        poliza_actual=pdf_actual,
        current=poliza_actual,
        quote=presupuesto,
        line=ramo,
        provider=proveedor,
        model=modelo,
        fecha_referencia=fecha_referencia,
        demo=demo,
        json_output=json_output,
        report_md=informe_md,
        open_tui=tui,
        no_input=no_input,
    )


def _print_deductible_summary(res: Any) -> None:
    """Renderiza el análisis de franquicia y todo riesgo vs terceros en <= 80 cols."""
    from rich.table import Table

    console = make_console()
    console.print("[bold cyan]Seguros - Franquicia y todo riesgo vs terceros[/bold cyan]")
    tp_txt = (
        f" · Terceros: {res.third_party_premium_eur:.2f} EUR/año"
        if res.third_party_premium_eur is not None
        else ""
    )
    console.print(
        f"Todo riesgo: {res.comprehensive_premium_eur:.2f} EUR · "
        f"Franquicia: {res.deductible_premium_eur:.2f} EUR (+{res.deductible_amount_eur:.0f}/parte)"
        f"{tp_txt}"
    )
    be_txt = (
        f"{res.break_even_years_no_claim:.2f} años (~{res.break_even_months_no_claim} meses)"
        if res.break_even_years_no_claim is not None
        else "sin ahorro"
    )
    console.print(
        f"Ahorro franquicia vs TR: "
        f"[bold]{res.annual_savings_deductible_vs_comprehensive_eur:+.2f} EUR/año[/bold] · "
        f"Equilibrio: {be_txt}"
    )
    if res.vehicle_market_value_eur is not None and res.comprehensive_pct_of_value is not None:
        console.print(
            f"Valor venal: {res.vehicle_market_value_eur:.0f} EUR · "
            f"TR={res.comprehensive_pct_of_value:.1f}% / "
            f"Franq={res.deductible_pct_of_value:.1f}%"
        )

    table = Table(title="Coste acumulado (EUR)", padding=(0, 1))
    table.add_column("Horiz.", justify="right", no_wrap=True)
    table.add_column("Partes", justify="right", no_wrap=True)
    table.add_column("TR", justify="right", no_wrap=True)
    table.add_column("Franq.", justify="right", no_wrap=True)
    if res.third_party_premium_eur is not None:
        table.add_column("Terc.*", justify="right", no_wrap=True)
    table.add_column("Dif.", justify="right", no_wrap=True)
    for row in res.scenarios:
        cells = [
            f"{row.horizon_years}a",
            str(row.at_fault_claims),
            f"{row.comprehensive_total_eur:.0f}",
            f"{row.deductible_total_eur:.0f}",
        ]
        if res.third_party_premium_eur is not None and row.third_party_premium_only_eur is not None:
            cells.append(f"{row.third_party_premium_only_eur:.0f}")
        cells.append(f"{row.deductible_savings_vs_comprehensive_eur:+.0f}")
        table.add_row(*cells)
    console.print(table)
    console.print(f"[bold green]Conclusión:[/bold green] {res.recommendation}")
    if res.third_party_premium_eur is not None:
        console.print("[dim]* Terceros no incluye reparación de daños propios culpables.[/dim]")
    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@seguros_app.command("franquicia", cls=_PesetaHelpCommand)
def seguros_franquicia_command(
    prima_todo_riesgo: Annotated[
        Decimal | None,
        typer.Option(
            "--prima-todo-riesgo",
            "--todo-riesgo",
            help="Prima anual todo riesgo sin franquicia (EUR).",
        ),
    ] = None,
    prima_franquicia: Annotated[
        Decimal | None,
        typer.Option(
            "--prima-franquicia",
            "--con-franquicia",
            help="Prima anual todo riesgo con franquicia (EUR).",
        ),
    ] = None,
    franquicia: Annotated[
        Decimal | None,
        typer.Option("--franquicia", help="Importe de la franquicia por parte culpable (EUR)."),
    ] = None,
    prima_terceros: Annotated[
        Decimal | None,
        typer.Option(
            "--prima-terceros",
            "--terceros",
            help="Prima anual terceros ampliado opcional (EUR).",
        ),
    ] = None,
    valor_venal: Annotated[
        Decimal | None,
        typer.Option("--valor-venal", help="Valor venal estimado del vehículo opcional (EUR)."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el ejemplo demo offline (820 vs 490+300 vs 260 EUR)."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto validado en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Calcula punto de equilibrio entre todo riesgo, franquicia y terceros ampliado."""
    _ = no_input
    use_json = _json_enabled(json_output)
    from peseta_cli.services.insurance import run_insurance_deductible_analysis
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError

    try:
        res = run_insurance_deductible_analysis(
            demo=demo,
            comprehensive_premium_eur=prima_todo_riesgo,
            deductible_premium_eur=prima_franquicia,
            deductible_amount_eur=franquicia,
            third_party_premium_eur=prima_terceros,
            vehicle_market_value_eur=valor_venal,
        )
    except (InsuranceError, InvalidOperation) as exc:
        _fail(
            str(exc)
            if isinstance(exc, InsuranceError)
            else "Valor numérico inválido o fuera de rango.",
            code=2,
            error_code="INVALID_DEDUCTIBLE_INPUT",
            hint="Indica --prima-todo-riesgo, --prima-franquicia y --franquicia (o --demo).",
            json_output=use_json,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Salida bloqueada por seguridad.",
            json_output=use_json,
            cause=exc,
        )

    if use_json:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return
    _print_deductible_summary(res)


@seguros_app.command("comparar")
def seguros_comparar_command(
    anterior_pos: Annotated[
        Path | None,
        typer.Argument(
            help="Póliza anterior (.pdf o .json).",
        ),
    ] = None,
    actual_pos: Annotated[
        Path | None,
        typer.Argument(
            help="Póliza de renovación (.pdf o .json).",
        ),
    ] = None,
    anterior: Annotated[
        Path | None,
        typer.Option(
            "--anterior",
            dir_okay=False,
            help="Póliza anterior (.pdf o .json).",
        ),
    ] = None,
    renovacion: Annotated[
        Path | None,
        typer.Option(
            "--renovacion",
            "--actual",
            dir_okay=False,
            help="Oferta de renovación (.pdf o .json).",
        ),
    ] = None,
    ramo: Annotated[
        str,
        typer.Option("--ramo", help="Ramo: auto, hogar, salud o vida."),
    ] = "auto",
    tipo: Annotated[
        str,
        typer.Option(
            "--tipo",
            help="Tipo de documento: baja, oposicion-subida o reclamacion-dgsfp.",
        ),
    ] = "baja",
    fecha_referencia: Annotated[
        str | None,
        typer.Option("--fecha-referencia", help="Fecha de referencia ISO YYYY-MM-DD."),
    ] = None,
    fecha_aviso: Annotated[
        str | None,
        typer.Option(
            "--fecha-aviso",
            help=(
                "Fecha en que la aseguradora notificó la renovación "
                "(ISO YYYY-MM-DD, art. 22.3 LCS)."
            ),
        ),
    ] = None,
    proveedor: Annotated[
        str | None,
        typer.Option("--proveedor", help="Proveedor LLM opcional."),
    ] = None,
    modelo: Annotated[
        str | None,
        typer.Option("--modelo", help="Modelo LLM opcional."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Compara renovación demo interanual 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emitir InsuranceRenewalComparisonResult en JSON."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la comparativa de renovación en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Compara tu renovación frente a la póliza del año anterior (PDF o JSON, art. 22 LCS)."""
    from datetime import date as _date

    from rich.panel import Panel
    from rich.table import Table

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.services.insurance import run_insurance_renewal_comparison
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError

    if json_output and tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    if anterior_pos is not None and anterior is not None and anterior_pos != anterior:
        _fail(
            "Argumento posicional y --anterior apuntan a archivos distintos.",
            code=2,
            error_code="CONFLICTING_INPUTS",
            hint="Indica la póliza anterior una sola vez.",
            json_output=json_output,
        )
    if actual_pos is not None and renovacion is not None and actual_pos != renovacion:
        _fail(
            "Argumento posicional y --renovacion apuntan a archivos distintos.",
            code=2,
            error_code="CONFLICTING_INPUTS",
            hint="Indica la renovación una sola vez.",
            json_output=json_output,
        )
    resolved_prev = anterior or anterior_pos
    resolved_curr = renovacion or actual_pos

    ref_date: _date | None = None
    if fecha_referencia is not None:
        try:
            ref_date = _date.fromisoformat(fecha_referencia.strip())
        except ValueError as exc:
            _fail(
                f"Fecha de referencia inválida: '{fecha_referencia}'.",
                code=2,
                error_code="INVALID_DATE",
                hint="Usa formato ISO YYYY-MM-DD.",
                json_output=json_output,
                cause=exc,
            )

    notice_dt: _date | None = None
    if fecha_aviso is not None:
        try:
            notice_dt = _date.fromisoformat(fecha_aviso.strip())
        except ValueError as exc:
            _fail(
                f"Fecha de aviso inválida: '{fecha_aviso}'.",
                code=2,
                error_code="INVALID_DATE",
                hint="Usa formato ISO YYYY-MM-DD.",
                json_output=json_output,
                cause=exc,
            )

    try:
        res = run_insurance_renewal_comparison(
            demo=demo,
            previous_pdf=resolved_prev,
            current_pdf=resolved_curr,
            line=ramo,
            reference_date=ref_date,
            notice_date=notice_dt,
            provider=proveedor,
            model=modelo,
        )
    except (InsuranceError, ValueError) as exc:
        _fail(
            f"Error al comparar renovación: {exc}",
            code=2,
            error_code="INSURANCE_RENEWAL_INVALID",
            hint="Indica ANTERIOR ACTUAL (.pdf/.json) o 'peseta seguros comparar --demo'.",
            json_output=json_output,
            cause=exc,
        )
    except (AiPipelineError, PiiLeakError) as exc:
        _fail(
            f"Error operativo en comparación de renovación: {exc}",
            code=1,
            error_code="INSURANCE_RENEWAL_FAILED",
            hint="Verifica peseta[ai], clave LLM o privacidad PII.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return

    if tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=demo, renewal_result=res, initial_tab="tab-insurance").run()
        return

    console = make_console()
    pd = res.premium_delta
    pct_txt = f" ({pd.delta_pct:+.2f}%)" if pd.delta_pct is not None else ""
    summary_lines = [
        f"Aseguradora: {res.insurer} ({res.line_of_business})",
        f"Prima anual: {pd.previous_eur:.2f} € -> {pd.current_eur:.2f} € "
        f"(Δ {pd.delta_eur:+.2f} €{pct_txt})",
        f"Plazo baja (art. 22 LCS): {res.legal_deadlines.policyholder_cancel_deadline} "
        f"[{res.legal_deadlines.status}] | Preaviso aseguradora (2m): "
        f"{res.legal_deadlines.insurer_notice_deadline}",
        f"Recomendación: {res.action_recommendation} — {res.recommendation_reason}",
    ]
    if res.insurer_notice_alert:
        summary_lines.append(f"ALERTA ART. 22.3 LCS: {res.insurer_notice_alert}")
    console.print(Panel("\n".join(summary_lines), title="Comparativa de Renovación Interanual"))
    if res.coverage_changes or res.exclusion_changes:
        tbl = Table(title="Cambios detectados en coberturas y exclusiones")
        tbl.add_column("Tipo")
        tbl.add_column("Elemento")
        tbl.add_column("Detalle")
        for ch in res.coverage_changes:
            tbl.add_row(ch.change_kind, ch.name, ch.details)
        for ex in res.exclusion_changes:
            tbl.add_row(f"exclusion_{ex.change_kind}", ex.category, ex.summary)
        console.print(tbl)
    for w in res.warnings:
        if res.insurer_notice_alert is not None and w == res.insurer_notice_alert:
            continue
        console.print(f"[yellow]Aviso:[/yellow] {w}")


@seguros_app.command("directorio", cls=_PesetaHelpCommand)
def seguros_directorio_command(
    buscar: Annotated[
        str | None,
        typer.Option("--buscar", help="Filtra aseguradoras por nombre o alias."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite el directorio verificado y DGSFP en JSON estricto."),
    ] = False,
) -> None:
    """Lista las 14 aseguradoras verificadas y los datos oficiales de la DGSFP."""
    import json

    from peseta_core.insurance.directory import load_insurers_directory
    from peseta_core.privacy import assert_no_pii

    directory = load_insurers_directory()
    entries = list(directory.insurers)
    if buscar and buscar.strip():
        q = buscar.strip().lower()
        entries = [
            item
            for item in entries
            if q in item.display_name.lower()
            or q in item.legal_name.lower()
            or q in item.insurer_id.lower()
            or any(q in alias.lower() for alias in item.aliases)
        ]

    payload = {
        "version": directory.version,
        "updated_at": directory.updated_at.isoformat(),
        "count": len(entries),
        "dgsfp": directory.dgsfp.model_dump(mode="json"),
        "insurers": [item.model_dump(mode="json") for item in entries],
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    assert_no_pii(serialized, context="seguros directorio")

    if json_output:
        sys.stdout.write(serialized + "\n")
        return

    from rich.table import Table

    console = make_console()
    dgsfp = directory.dgsfp
    if (buscar and buscar.strip()) or len(entries) <= 3:
        console.print(
            f"[bold cyan]Directorio verificado de aseguradoras ({len(entries)}/"
            f"{len(directory.insurers)})[/bold cyan]"
        )
        if not entries:
            console.print("[yellow]No hay aseguradoras que coincidan con la búsqueda.[/yellow]")
        for item in entries:
            console.print(f"\n[bold]{item.display_name}[/bold] ({item.legal_name})")
            console.print(f"  SAC email:      {item.sac_email}")
            console.print(f"  Email baja:     {item.cancellation_email}")
            console.print(f"  Formulario web: {item.web_form_url}")
            console.print(f"  Dir. postal:    {item.postal_address}")
            console.print(f"  Verificado:     {item.verified_at.isoformat()}")
            if item.notes:
                console.print(f"  Notas:          {item.notes}")
    else:
        table = Table(
            title=(
                f"Directorio verificado de aseguradoras en España "
                f"({len(entries)}/{len(directory.insurers)})"
            )
        )
        table.add_column("Aseguradora", no_wrap=True)
        table.add_column("SAC / Baja", overflow="fold")
        table.add_column("Formulario web", overflow="fold")
        table.add_column("Verif.", no_wrap=True)
        for item in entries:
            canal = (
                item.cancellation_email
                if item.cancellation_email != "[CANAL_NO_VERIFICADO]"
                else item.sac_email
            )
            table.add_row(
                item.display_name,
                canal,
                item.web_form_url,
                item.verified_at.isoformat(),
            )
        console.print(table)
        console.print(
            "[dim]Usa '--buscar <aseguradora>' para ver dirección postal completa y notas.[/dim]"
        )
    console.print(
        f"[bold cyan]DGSFP:[/bold cyan] {dgsfp.name} · {dgsfp.postal_address} · "
        f"Sede: {dgsfp.electronic_office_url} · Base: {dgsfp.legal_basis}"
    )


@seguros_app.command("baja")
def seguros_baja_command(
    vencimiento: Annotated[
        str,
        typer.Option("--vencimiento", help="Fecha de vencimiento ISO YYYY-MM-DD."),
    ],
    aseguradora: Annotated[
        str,
        typer.Option("--aseguradora", help="Nombre de la aseguradora."),
    ] = "[NOMBRE_ASEGURADORA]",
    ramo: Annotated[
        str,
        typer.Option("--ramo", help="Ramo: auto, hogar, salud o vida."),
    ] = "auto",
    tipo: Annotated[
        str,
        typer.Option(
            "--tipo",
            help="Tipo de documento: baja, oposicion-subida o reclamacion-dgsfp.",
        ),
    ] = "baja",
    fecha_referencia: Annotated[
        str | None,
        typer.Option("--fecha-referencia", help="Fecha de envío/referencia ISO YYYY-MM-DD."),
    ] = None,
    fecha_aviso: Annotated[
        str | None,
        typer.Option(
            "--fecha-aviso",
            help=(
                "Fecha en que la aseguradora notificó subida o cambios "
                "(ISO YYYY-MM-DD, art. 22.3 LCS)."
            ),
        ),
    ] = None,
    motivo: Annotated[
        str | None,
        typer.Option("--motivo", help="Motivo de no renovación (sin datos personales)."),
    ] = None,
    canal: Annotated[
        str,
        typer.Option(
            "--canal",
            help="Canal: burofax, correo_electronico_certificado o ambos.",
        ),
    ] = "burofax",
    guardar: Annotated[
        Path | None,
        typer.Option("--guardar", dir_okay=False, help="Ruta segura (.md/.txt) para guardar."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emitir CancellationLetterResult en JSON estricto."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la carta de baja art. 22 LCS en la TUI interactiva."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo bloqueando TUI."),
    ] = False,
) -> None:
    """Genera una carta formal de no renovación conforme al art. 22 Ley 50/1980 (LCS)."""
    from datetime import date as _date

    from peseta_cli.services.insurance import run_insurance_cancellation_letter
    from peseta_core.insurance import (
        VALID_CANCELLATION_DOCUMENT_TYPES,
        DeliveryChannel,
        InsuranceError,
    )
    from peseta_core.privacy import PiiLeakError

    if json_output and tui:
        _fail(
            "No puedes combinar --json y --tui.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa '--json' para automatización o '--tui' en terminal interactiva.",
            json_output=json_output,
        )
    if tui and _is_non_interactive(no_input):
        _fail(
            "La interfaz --tui requiere una terminal TTY interactiva.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Retira '--tui' o ejecuta con '--json'.",
            json_output=json_output,
        )

    try:
        exp_date = _date.fromisoformat(vencimiento.strip())
        ref_date = (
            _date.fromisoformat(fecha_referencia.strip()) if fecha_referencia is not None else None
        )
        notice_dt = _date.fromisoformat(fecha_aviso.strip()) if fecha_aviso is not None else None
    except ValueError as exc:
        _fail(
            "Fecha inválida. Usa formato ISO YYYY-MM-DD en "
            "--vencimiento/--fecha-referencia/--fecha-aviso.",
            code=2,
            error_code="INVALID_DATE",
            hint="Ejemplo: --vencimiento 2027-06-30",
            json_output=json_output,
            cause=exc,
        )

    valid_channels = {"burofax", "correo_electronico_certificado", "ambos"}
    if canal not in valid_channels:
        _fail(
            f"Canal no válido: '{canal}'.",
            code=2,
            error_code="INVALID_CHANNEL",
            hint="Usa: burofax, correo_electronico_certificado o ambos.",
            json_output=json_output,
        )

    normalized_tipo = tipo.strip().lower()
    if normalized_tipo not in VALID_CANCELLATION_DOCUMENT_TYPES:
        _fail(
            f"Tipo de escrito no válido: '{tipo}'.",
            code=2,
            error_code="INVALID_DOCUMENT_TYPE",
            hint="Usa: baja, oposicion-subida o reclamacion-dgsfp.",
            json_output=json_output,
        )

    try:
        res, saved_path = run_insurance_cancellation_letter(
            insurer=aseguradora,
            ramo=ramo,
            document_type=normalized_tipo,
            expiry_date=exp_date,
            reference_date=ref_date,
            notice_date=notice_dt,
            reason=motivo,
            delivery_channel=cast("DeliveryChannel", canal),
            save_to=guardar,
        )
    except PiiLeakError as exc:
        _fail(
            f"Bloqueo de privacidad PII en carta de baja: {exc}",
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="No incluyas DNI, correo ni número de póliza real; usa los corchetes.",
            json_output=json_output,
            cause=exc,
        )
    except (InsuranceError, ValueError) as exc:
        _fail(
            f"Error al generar carta de baja: {exc}",
            code=2,
            error_code="INVALID_CANCELLATION_REQUEST",
            hint="Revisa --ramo, --guardar (.md/.txt sin '..') y evita datos personales reales.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return

    if tui:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(cancellation_result=res, initial_tab="tab-insurance").run()
        return

    for warn in res.warnings:
        typer.echo(f"AVISO: {warn}", err=True)
    typer.echo(res.letter_markdown)
    if saved_path is not None:
        typer.echo(f"Carta guardada en: {saved_path}")


@insurance_app.command("audit")
def audit_insurance_command(
    current: Annotated[
        Path | None,
        typer.Option(
            "--current",
            exists=True,
            dir_okay=False,
            help="PDF de la póliza actual.",
        ),
    ] = None,
    quote: Annotated[
        list[Path] | None,
        typer.Option(
            "--quote",
            exists=True,
            dir_okay=False,
            help="PDF de presupuesto alternativo (repetible de 1 a 3 veces).",
        ),
    ] = None,
    line: Annotated[
        str,
        typer.Option("--line", help="Ramo de seguro: auto, home/hogar o health/salud."),
    ] = "auto",
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Proveedor LLM: openai, anthropic, gemini u ollama.",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Nombre de modelo LLM opcional."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Audita el escenario demo de seguros 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Audita pólizas de seguro PDF con grounding obligatorio y plazos art. 22 LCS."""
    _execute_insurance(
        current=current,
        quote=quote,
        line=line,
        provider=provider,
        model=model,
        demo=demo,
        json_output=json_output,
        report_md=report_md,
    )


def _wrap_markdown_for_terminal(markdown: str, *, width: int) -> str:
    """Ajusta líneas largas de Markdown al ancho del terminal sin ANSI ni truncado '…'."""
    import textwrap

    eff_width = max(40, width)
    out_lines: list[str] = []
    for raw_line in markdown.splitlines():
        if len(raw_line) <= eff_width:
            out_lines.append(raw_line)
            continue
        stripped = raw_line.lstrip()
        indent_len = len(raw_line) - len(stripped)
        base_indent = " " * min(indent_len, 8)
        sub_indent = base_indent + ("  " if stripped.startswith(("- ", "* ", "> ")) else "")
        wrapped = textwrap.wrap(
            raw_line,
            width=eff_width,
            subsequent_indent=sub_indent,
            break_long_words=True,
            break_on_hyphens=False,
        )
        out_lines.extend(wrapped or [raw_line])
    return "\n".join(out_lines) + ("\n" if markdown.endswith("\n") else "")


def _execute_report(*, demo: bool, output: Path | None, json_output: bool) -> None:
    import shutil

    from peseta_cli.services.report import EmptyReportError, generate_executive_report
    from peseta_core.electricity import ElectricityError
    from peseta_core.fuel import FuelError
    from peseta_core.gas import GasError
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError
    from peseta_core.telco import TelcoError

    try:
        payload = generate_executive_report(demo=demo, output=output)
        if output is not None:
            _write_markdown_report(output, payload.markdown)
            if not json_output:
                typer.echo(f"Informe Markdown guardado en: {output}")
                return
        if json_output:
            sys.stdout.write(payload.model_dump_json(indent=2) + "\n")
        else:
            env_cols = os.environ.get("COLUMNS", "").strip()
            if env_cols.isdigit() and int(env_cols) > 0:
                sys.stdout.write(_wrap_markdown_for_terminal(payload.markdown, width=int(env_cols)))
            elif sys.stdout.isatty():
                width = shutil.get_terminal_size(fallback=(80, 24)).columns
                sys.stdout.write(_wrap_markdown_for_terminal(payload.markdown, width=width))
            else:
                sys.stdout.write(payload.markdown)
    except EmptyReportError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="EMPTY_REPORT_HISTORY",
            hint=(
                "Ejecuta primero una vertical (`peseta luz`, `gas`, `ruta`, `telco` o "
                "`seguros`) o usa 'peseta informe --demo'."
            ),
            json_output=json_output,
        )
    except InvalidOperation as exc:
        _fail(
            "Valor numérico inválido o fuera de rango.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Revisa los valores numéricos introducidos.",
            json_output=json_output,
            cause=exc,
        )
    except (
        ElectricityError,
        GasError,
        FuelError,
        InsuranceError,
        TelcoError,
        PiiLeakError,
        ValueError,
        OSError,
    ) as exc:
        _fail(
            f"Error generando informe Markdown: {exc}",
            code=1,
            error_code="REPORT_GENERATION_FAILED",
            hint="Comprueba permisos de escritura o la ruta --salida.",
            json_output=json_output,
            cause=exc,
        )


@app.command("informe", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_PROFILE)
def informe_command(
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Consolida las 6 verticales del perfil demo en Markdown."),
    ] = False,
    salida: Annotated[
        Path | None,
        typer.Option(
            "--salida",
            "--output",
            "-o",
            dir_okay=False,
            help="Ruta del archivo Markdown de salida (si se omite, imprime en stdout).",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el informe y totales envueltos en JSON estricto."),
    ] = False,
) -> None:
    """Genera un informe ejecutivo consolidando Luz, Gas, Ruta, Telco, Seguros e Hipoteca."""
    _execute_report(demo=demo, output=salida, json_output=json_output)


@app.command("report", hidden=True)
def report_command(
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Consolida las 6 verticales del perfil demo en Markdown."),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            dir_okay=False,
            help="Ruta del archivo Markdown de salida (si se omite, imprime en stdout).",
        ),
    ] = None,
) -> None:
    """Alias legacy de 'peseta informe'."""
    _execute_report(demo=demo, output=output, json_output=False)


@mcp_app.command("serve")
def serve_mcp_command() -> None:
    """Arranca el servidor MCP de peseta sobre transporte stdio."""
    from peseta_cli.mcp.server import run_mcp_stdio_server

    run_mcp_stdio_server()


@mcp_app.command("config")
def config_mcp_command(
    target: Annotated[
        McpTargetArg,
        typer.Option("--target", help="Cliente destino: claude, cursor, vscode u opencode."),
    ] = "cursor",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Muestra el merge/diff sin modificar archivos en disco."),
    ] = False,
    config_path: Annotated[
        Path | None,
        typer.Option("--config-path", help="Ruta JSON personalizada (útil para pruebas)."),
    ] = None,
) -> None:
    """Instala el servidor MCP de peseta haciendo merge JSON seguro y copia .bak."""
    from peseta_cli.mcp.configurator import configure_mcp_client

    try:
        res = configure_mcp_client(target, dry_run=dry_run, config_path=config_path)
    except (ValueError, OSError) as exc:
        _fail(
            f"Error configurando cliente MCP: {exc}",
            code=1,
            error_code="MCP_CONFIG_FAILED",
            hint="Comprueba --target (claude/cursor/vscode/opencode) o permisos de --config-path.",
            json_output=False,
            cause=exc,
        )

    if dry_run:
        typer.echo(f"[dry-run] Config destino ({res.target}): {res.config_path}")
        typer.echo(res.diff or res.merged_json)
        return

    typer.echo(f"Configuración MCP actualizada para {res.target}: {res.config_path}")
    if res.backup_path is not None:
        typer.echo(f"Copia de seguridad creada en: {res.backup_path}")


@skill_app.command("show")
def show_skill_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite el contenido y metadatos de la skill en JSON."),
    ] = False,
) -> None:
    """Muestra la Agent Skill oficial (SKILL.md) empaquetada con peseta."""
    from peseta_cli.skill_cmd import load_skill_bundle

    use_json = _json_enabled(json_output)
    bundle = load_skill_bundle()
    if use_json:
        import json

        typer.echo(json.dumps(bundle, ensure_ascii=False, indent=2))
        return
    typer.echo(bundle["skill_md"].rstrip())


@skill_app.command("path")
def path_skill_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite la ruta y lista de archivos en JSON."),
    ] = False,
) -> None:
    """Muestra la ruta local de la Agent Skill empaquetada."""
    from peseta_cli.skill_cmd import SKILL_FILES, get_skill_dir

    use_json = _json_enabled(json_output)
    skill_dir = get_skill_dir()
    if use_json:
        import json

        typer.echo(
            json.dumps(
                {"name": "peseta", "skill_dir": str(skill_dir), "files": list(SKILL_FILES)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    typer.echo(str(skill_dir))


@skill_app.command("install")
def install_skill_command(
    target: Annotated[
        str,
        typer.Option(
            "--target",
            help="Destino: agents, claude, codex, opencode, gemini o una ruta personalizada.",
        ),
    ] = "agents",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Muestra qué archivos se crearían sin escribir en disco."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Sobrescribe archivos existentes de la skill en destino."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite el resultado estructurado en JSON."),
    ] = False,
) -> None:
    """Instala SKILL.md y references/cheatsheet.md de forma segura (anti path-traversal)."""
    from peseta_cli.skill_cmd import install_skill

    use_json = _json_enabled(json_output)
    try:
        res = install_skill(target=target, dry_run=dry_run, force=force)
    except FileExistsError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="SKILL_ALREADY_EXISTS",
            hint="Añade --force si deseas sobrescribir la instalación existente.",
            json_output=use_json,
            cause=exc,
        )
    except (ValueError, OSError) as exc:
        _fail(
            f"Destino inválido para instalar la skill: {exc}",
            code=2,
            error_code="INVALID_SKILL_TARGET",
            hint="Usa agents, claude, codex, opencode, gemini o una ruta segura sin '..'.",
            json_output=use_json,
            cause=exc,
        )

    if use_json:
        import json

        typer.echo(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if dry_run:
        typer.echo(f"[dry-run] Destino skill ({res['target']}): {res['install_dir']}")
        for path_str in res["files"]:
            typer.echo(f"  - {path_str}")
        if res["conflicts"]:
            typer.echo("  Conflictos detectados (requiere --force):")
            for path_str in res["conflicts"]:
                typer.echo(f"    * {path_str}")
        return
    typer.echo(f"Skill peseta instalada en: {res['install_dir']}")
    for path_str in res["written"]:
        typer.echo(f"  - {path_str}")


@models_app.command("status")
def models_status_command(
    models_dir: Annotated[
        Path | None,
        typer.Option("--dir", help="Directorio raíz de modelos (override de PESETA_MODELS_DIR)."),
    ] = None,
    check_runtime: Annotated[
        bool,
        typer.Option(
            "--check-runtime",
            help="Comprueba Ollama y llama-server en loopback (timeout <= 1 s).",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Muestra estado local (installed/partial/missing) y disponibilidad de runtimes."""
    _ = no_input
    import json as _json

    from peseta_cli.ai.model_registry import (
        ModelPathError,
        get_models_status,
        resolve_models_root_dir,
    )
    from peseta_cli.models_cmd import render_models_status_human
    from peseta_core.privacy import assert_no_pii

    use_json = _json_enabled(json_output)
    try:
        root_dir = resolve_models_root_dir(models_dir)
        payload = get_models_status(root_dir=root_dir, check_runtime=check_runtime)
    except ModelPathError as exc:
        _fail(
            str(exc),
            code=2,
            error_code=exc.code,
            hint="Usa una ruta segura sin '..', bytes nulos ni enlaces simbólicos.",
            json_output=use_json,
            cause=exc,
        )
    text_json = _json.dumps(payload, ensure_ascii=False, indent=2)
    assert_no_pii(text_json, context="peseta models status")
    if use_json:
        sys.stdout.write(text_json + "\n")
        return
    render_models_status_human(payload)


@models_app.command("download")
def models_download_command(
    model: Annotated[
        str,
        typer.Argument(help="Modelo a descargar: pii-ner, extract, extract-1.5b o all."),
    ] = "all",
    models_dir: Annotated[
        Path | None,
        typer.Option("--dir", help="Directorio raíz de modelos (override de PESETA_MODELS_DIR)."),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="Re-descarga aunque el SHA-256 ya coincida en disco."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Muestra el plan sin escribir en disco ni usar red."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Descarga modelos oficiales desde Hugging Face verificando SHA-256 exacto."""
    _ = no_input
    import json as _json

    from peseta_cli.ai.model_registry import (
        ModelChecksumMismatchError,
        ModelDownloadBlockedError,
        ModelDownloadFailedError,
        ModelPathError,
    )
    from peseta_cli.models_cmd import render_models_download_human, run_models_download
    from peseta_core.privacy import assert_no_pii

    use_json = _json_enabled(json_output)
    try:
        payload = run_models_download(
            model,
            explicit_dir=models_dir,
            force=force,
            dry_run=dry_run,
            json_output=use_json,
        )
    except (ValueError, ModelPathError) as exc:
        err_code = exc.code if isinstance(exc, ModelPathError) else "INVALID_MODEL_TARGET"
        _fail(
            str(exc),
            code=2,
            error_code=err_code,
            hint="Usa pii-ner, extract, extract-1.5b o all y una ruta segura sin '..'.",
            json_output=use_json,
            cause=exc,
        )
    except (ModelDownloadBlockedError, ModelChecksumMismatchError, ModelDownloadFailedError) as exc:
        hint = (
            "Solo se permiten descargas HTTPS desde huggingface.co / *.hf.co."
            if isinstance(exc, ModelDownloadBlockedError)
            else "Se ha eliminado el fichero temporal .part; reintenta la descarga."
        )
        _fail(
            str(exc),
            code=1,
            error_code=exc.code,
            hint=hint,
            json_output=use_json,
            cause=exc,
        )
    text_json = _json.dumps(payload, ensure_ascii=False, indent=2)
    assert_no_pii(text_json, context="peseta models download")
    if use_json:
        sys.stdout.write(text_json + "\n")
        return
    render_models_download_human(payload)


@models_app.command("verify")
def models_verify_command(
    model: Annotated[
        str,
        typer.Argument(help="Modelo a verificar: pii-ner, extract, extract-1.5b o all."),
    ] = "all",
    models_dir: Annotated[
        Path | None,
        typer.Option("--dir", help="Directorio raíz de modelos (override de PESETA_MODELS_DIR)."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Recalcula el SHA-256 real en disco de los modelos solicitados."""
    _ = no_input
    import json as _json

    from peseta_cli.ai.model_registry import (
        ModelPathError,
        resolve_models_root_dir,
        verify_models,
    )
    from peseta_cli.models_cmd import render_models_verify_human
    from peseta_core.privacy import assert_no_pii

    use_json = _json_enabled(json_output)
    try:
        root_dir = resolve_models_root_dir(models_dir)
        payload = verify_models(model, root_dir=root_dir)
    except (ValueError, ModelPathError) as exc:
        err_code = exc.code if isinstance(exc, ModelPathError) else "INVALID_MODEL_TARGET"
        _fail(
            str(exc),
            code=2,
            error_code=err_code,
            hint="Usa pii-ner, extract, extract-1.5b o all y una ruta segura sin '..'.",
            json_output=use_json,
            cause=exc,
        )
    text_json = _json.dumps(payload, ensure_ascii=False, indent=2)
    assert_no_pii(text_json, context="peseta models verify")
    if use_json:
        sys.stdout.write(text_json + "\n")
    else:
        render_models_verify_human(payload)
    if not payload["ok"]:
        raise typer.Exit(code=1)


@models_app.command("remove")
def models_remove_command(
    model: Annotated[
        str,
        typer.Argument(help="Modelo a eliminar: pii-ner, extract, extract-1.5b o all."),
    ],
    models_dir: Annotated[
        Path | None,
        typer.Option("--dir", help="Directorio raíz de modelos (override de PESETA_MODELS_DIR)."),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Confirma el borrado sin preguntar."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo (permite borrado)."),
    ] = False,
) -> None:
    """Elimina exclusivamente los ficheros oficiales conocidos del registro."""
    import json as _json

    from peseta_cli.ai.model_registry import (
        ModelPathError,
        remove_models,
        resolve_model_specs,
        resolve_models_root_dir,
    )
    from peseta_cli.models_cmd import render_models_remove_human
    from peseta_core.privacy import assert_no_pii

    use_json = _json_enabled(json_output)
    try:
        resolve_model_specs(model)
        root_dir = resolve_models_root_dir(models_dir)
    except (ValueError, ModelPathError) as exc:
        err_code = exc.code if isinstance(exc, ModelPathError) else "INVALID_MODEL_TARGET"
        _fail(
            str(exc),
            code=2,
            error_code=err_code,
            hint="Usa pii-ner, extract, extract-1.5b o all y una ruta segura sin '..'.",
            json_output=use_json,
            cause=exc,
        )

    if not yes and not no_input:
        if use_json or not _stdin_is_tty():
            _fail(
                "Se requiere confirmación explícita para eliminar modelos en modo no interactivo.",
                code=2,
                error_code="CONFIRMATION_REQUIRED",
                hint="Añade --yes o --no-input para confirmar el borrado.",
                json_output=use_json,
            )
        if not typer.confirm(f"¿Eliminar los archivos registrados de '{model}' en {root_dir}?"):
            typer.echo("Operación cancelada.")
            return

    try:
        payload = remove_models(model, root_dir=root_dir)
    except ModelPathError as exc:
        _fail(
            str(exc),
            code=2,
            error_code=exc.code,
            hint="No se eliminan symlinks ni rutas fuera del directorio de modelos.",
            json_output=use_json,
            cause=exc,
        )
    text_json = _json.dumps(payload, ensure_ascii=False, indent=2)
    assert_no_pii(text_json, context="peseta models remove")
    if use_json:
        sys.stdout.write(text_json + "\n")
        return
    render_models_remove_human(payload)


def _print_profile_summary(snapshot: "ProfileSnapshot") -> None:
    """Renderiza el perfil local en una tabla Rich limpia."""
    from rich.table import Table

    console = make_console()
    prof = snapshot.profile
    state_label = "Guardado en SQLite local" if snapshot.persisted else "Valores de fábrica"
    table = Table(title=f"Perfil local peseta ({state_label})")
    table.add_column("Campo")
    table.add_column("Valor efectivo")
    table.add_column("Origen")

    rows = (
        ("territorio", prof.territorio),
        ("bono_social", prof.bono_social),
        ("carburante", prof.carburante),
        ("consumo_l_100km", f"{prof.consumo_l_100km} L/100km"),
        ("litros_repostaje", f"{prof.litros_repostaje} L"),
        ("potencia_p1_kw", f"{prof.potencia_p1_kw} kW"),
        ("potencia_p2_kw", f"{prof.potencia_p2_kw} kW"),
        (
            "bateria_kwh",
            f"{prof.bateria_kwh} kWh" if prof.bateria_kwh is not None else "— (sin configurar)",
        ),
        (
            "consumo_ev_kwh_100km",
            f"{prof.consumo_ev_kwh_100km} kWh/100km"
            if prof.consumo_ev_kwh_100km is not None
            else "— (defecto 17.0 kWh/100km)",
        ),
        (
            "potencia_max_dc_kw",
            f"{prof.potencia_max_dc_kw} kW"
            if prof.potencia_max_dc_kw is not None
            else "— (defecto 150 kW)",
        ),
        ("margen_llegada_pct", f"{prof.margen_llegada_pct} %"),
        (
            "deposito_litros",
            f"{prof.deposito_litros} L"
            if prof.deposito_litros is not None
            else "— (sin configurar)",
        ),
        (
            "margen_reserva_pct",
            f"{prof.margen_reserva_pct} %"
            if prof.margen_reserva_pct is not None
            else "— (defecto 15 %)",
        ),
        ("excluir_low_cost", "sí" if prof.excluir_low_cost else "no"),
        ("solo_primeras_marcas", "sí" if prof.solo_primeras_marcas else "no"),
        (
            "marcas_preferidas",
            ", ".join(prof.marcas_preferidas) if prof.marcas_preferidas else "— (todas)",
        ),
        (
            "marcas_excluidas",
            ", ".join(prof.marcas_excluidas) if prof.marcas_excluidas else "— (ninguna)",
        ),
        (
            "descuentos_marca",
            ", ".join(f"{k}:{v}" for k, v in sorted(prof.descuentos_marca.items()))
            if prof.descuentos_marca
            else "— (ninguno)",
        ),
        ("evitar_peajes", "sí" if prof.evitar_peajes else "no"),
    )
    for field_name, formatted in rows:
        src = snapshot.sources.get(field_name, "fabrica")
        src_badge = "[bold green]perfil[/bold green]" if src == "perfil" else "[dim]fabrica[/dim]"
        table.add_row(field_name, formatted, src_badge)
    policy_labels = {
        "ask": "ask (preguntar antes)",
        "always": "always (usar siempre)",
        "never": "never (ignorar/nuevo)",
    }
    policy_val = policy_labels.get(snapshot.mcp_profile_policy, snapshot.mcp_profile_policy)
    table.add_row("mcp_profile_policy", policy_val, "[cyan]mcp[/cyan]")
    console.print(table)


@perfil_app.callback(invoke_without_command=True)
def perfil_root_callback(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actual en JSON estricto."),
    ] = False,
    open_tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la pestaña interactiva Perfil en la TUI."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Muestra o gestiona la configuración local de preferencias de peseta."""
    if ctx.invoked_subcommand is not None:
        return
    if open_tui:
        if json_output:
            _fail(
                "No puedes combinar --json y --tui.",
                code=2,
                error_code="CONFLICTING_OPTIONS",
                hint="Usa 'peseta perfil --json' o 'peseta perfil --tui' por separado.",
                json_output=True,
            )
        if _is_non_interactive(no_input):
            _fail(
                "La interfaz interactiva TUI (--tui) requiere una terminal TTY.",
                code=2,
                error_code="NON_INTERACTIVE_TTY_REQUIRED",
                hint="Usa 'peseta perfil --json' o retira '--no-input'.",
                json_output=json_output,
            )
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(initial_tab="tab-profile").run()
        raise typer.Exit()
    from peseta_cli.services.profile import show_profile

    snap = show_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("mostrar")
def mostrar_perfil_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actual en JSON estricto."),
    ] = False,
    open_tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre la pestaña interactiva Perfil en la TUI."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Muestra los valores activos del perfil local y si proceden de SQLite o fábrica."""
    if open_tui:
        if json_output:
            _fail(
                "No puedes combinar --json y --tui.",
                code=2,
                error_code="CONFLICTING_OPTIONS",
                hint="Usa 'peseta perfil mostrar --json' o 'peseta perfil mostrar --tui'.",
                json_output=True,
            )
        if _is_non_interactive(no_input):
            _fail(
                "La interfaz interactiva TUI (--tui) requiere una terminal TTY.",
                code=2,
                error_code="NON_INTERACTIVE_TTY_REQUIRED",
                hint="Usa 'peseta perfil mostrar --json' o retira '--no-input'.",
                json_output=json_output,
            )
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(initial_tab="tab-profile").run()
        raise typer.Exit()
    from peseta_cli.services.profile import show_profile

    snap = show_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("configurar")
def configurar_perfil_command(
    territorio: Annotated[
        str | None,
        typer.Option(
            "--territorio",
            help="Régimen fiscal: peninsula, baleares, canarias, ceuta o melilla.",
        ),
    ] = None,
    bono_social: Annotated[
        str | None,
        typer.Option(
            "--bono-social",
            help="Nivel bono social: ninguno, vulnerable o vulnerable_severo.",
        ),
    ] = None,
    carburante: Annotated[
        str | None,
        typer.Option(
            "--carburante",
            help="Combustible habitual: G95E5, G98E5, GOA, GOA+ o GLP.",
        ),
    ] = None,
    consumo: Annotated[
        Decimal | None,
        typer.Option("--consumo", help="Consumo medio del vehículo (L/100km, > 0 y <= 40)."),
    ] = None,
    litros: Annotated[
        Decimal | None,
        typer.Option("--litros", help="Litros habituales por repostaje (> 0 y <= 200)."),
    ] = None,
    potencia_p1: Annotated[
        Decimal | None,
        typer.Option("--potencia-p1", help="Potencia contratada P1 (kW, > 0 y <= 15)."),
    ] = None,
    potencia_p2: Annotated[
        Decimal | None,
        typer.Option("--potencia-p2", help="Potencia contratada P2 (kW, > 0 y <= 15)."),
    ] = None,
    bateria_kwh: Annotated[
        Decimal | None,
        typer.Option("--bateria-kwh", help="Capacidad útil batería EV (kWh, > 0 y <= 250)."),
    ] = None,
    consumo_ev: Annotated[
        Decimal | None,
        typer.Option("--consumo-ev", help="Consumo medio EV (kWh/100km, > 0 y <= 60)."),
    ] = None,
    potencia_dc: Annotated[
        Decimal | None,
        typer.Option("--potencia-dc", help="Potencia máxima DC EV (kW, > 0 y <= 500)."),
    ] = None,
    margen_llegada: Annotated[
        int | None,
        typer.Option("--margen-llegada", help="Margen mínimo SoC en destino (5-50 %)."),
    ] = None,
    deposito_litros: Annotated[
        Decimal | None,
        typer.Option("--deposito-litros", help="Capacidad del depósito (L, > 0 y <= 250)."),
    ] = None,
    margen_reserva_pct: Annotated[
        int | None,
        typer.Option("--margen-reserva-pct", help="Margen de reserva en ruta (5-40 %)."),
    ] = None,
    sin_low_cost: Annotated[
        bool | None,
        typer.Option(
            "--sin-low-cost/--incluir-low-cost",
            help="Excluir low-cost/hipermercados por defecto en peseta ruta.",
        ),
    ] = None,
    solo_primeras_marcas: Annotated[
        bool | None,
        typer.Option(
            "--solo-primeras-marcas/--todas-las-marcas",
            help="Permitir solo primeras marcas por defecto en peseta ruta.",
        ),
    ] = None,
    marca: Annotated[
        list[str] | None,
        typer.Option("--marca", help="Marcas preferidas (repetible o comas)."),
    ] = None,
    excluir_marca: Annotated[
        list[str] | None,
        typer.Option("--excluir-marca", help="Marcas excluidas (repetible o comas)."),
    ] = None,
    limpiar_marcas: Annotated[
        bool,
        typer.Option("--limpiar-marcas", help="Borra todos los filtros de marca del perfil."),
    ] = False,
    descuento: Annotated[
        list[str] | None,
        typer.Option(
            "--descuento",
            help="Descuento fidelización clave:valor (ej. waylet:0.10,carrefour:8%).",
        ),
    ] = None,
    limpiar_descuentos: Annotated[
        bool,
        typer.Option(
            "--limpiar-descuentos",
            help="Borra todos los descuentos de fidelización del perfil.",
        ),
    ] = False,
    sin_peajes: Annotated[
        bool,
        typer.Option(
            "--sin-peajes",
            "--evitar-peajes",
            help="Evita peajes por defecto en peseta ruta (combustión y --ev).",
        ),
    ] = False,
    con_peajes: Annotated[
        bool,
        typer.Option(
            "--con-peajes",
            help="Permite peajes por defecto en peseta ruta (combustión y --ev).",
        ),
    ] = False,
    politica_mcp: Annotated[
        str | None,
        typer.Option(
            "--politica-mcp",
            help="Política MCP ante perfil guardado: ask (preguntar), always o never.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actualizado en JSON estricto."),
    ] = False,
) -> None:
    """Guarda preferencias personales en SQLite local (actualización parcial segura)."""
    if sin_peajes and con_peajes:
        _fail(
            "No puedes combinar --sin-peajes y --con-peajes a la vez.",
            code=2,
            error_code="CONFLICTING_OPTIONS",
            hint="Usa solo '--sin-peajes' o '--con-peajes'.",
            json_output=json_output,
        )
    evitar_peajes_opt: bool | None = True if sin_peajes else (False if con_peajes else None)
    from peseta_cli.services.profile import configure_profile
    from peseta_core.fuel import FuelDiscountValidationError, parse_brand_discounts
    from peseta_core.privacy import PiiLeakError
    from peseta_core.profile import ProfileValidationError

    try:
        parsed_disc = parse_brand_discounts(descuento) if descuento is not None else None
        snap = configure_profile(
            territorio=territorio,
            bono_social=bono_social,
            carburante=carburante,
            consumo_l_100km=consumo,
            litros_repostaje=litros,
            potencia_p1_kw=potencia_p1,
            potencia_p2_kw=potencia_p2,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev,
            potencia_max_dc_kw=potencia_dc,
            margen_llegada_pct=margen_llegada,
            deposito_litros=deposito_litros,
            margen_reserva_pct=margen_reserva_pct,
            excluir_low_cost=sin_low_cost,
            solo_primeras_marcas=solo_primeras_marcas,
            marcas_preferidas=marca,
            marcas_excluidas=excluir_marca,
            limpiar_marcas=limpiar_marcas,
            descuentos_marca=parsed_disc,
            limpiar_descuentos=limpiar_descuentos,
            evitar_peajes=evitar_peajes_opt,
            mcp_profile_policy=politica_mcp,
        )
    except (ProfileValidationError, FuelDiscountValidationError) as exc:
        _fail(
            f"Error de validación en perfil: {exc}",
            code=2,
            error_code="PROFILE_VALIDATION_ERROR",
            hint="Consulta valores válidos con 'peseta ayuda perfil' o "
            "'peseta describe perfil --json'.",
            json_output=json_output,
            cause=exc,
        )
    except (PiiLeakError, ValueError, OSError) as exc:
        _fail(
            f"Error guardando perfil: {exc}",
            code=1,
            error_code="PROFILE_STORAGE_ERROR",
            hint="Verifica permisos sobre PESETA_DB_PATH.",
            json_output=json_output,
            cause=exc,
        )

    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("reset")
def reset_perfil_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve los valores de fábrica restaurados en JSON."),
    ] = False,
) -> None:
    """Elimina el perfil personalizado de SQLite y restaura los valores de fábrica."""
    from peseta_cli.services.profile import reset_profile

    snap = reset_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    typer.echo("Perfil restablecido a valores de fábrica.")
    _print_profile_summary(snap)


@app.command("describe", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_AGENTS)
def describe_command(
    comando: Annotated[
        list[str] | None,
        typer.Argument(
            help="Comando o subcomando a inspeccionar en detalle (omitir para índice compacto)."
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite el contrato estructurado en JSON para agentes de IA."),
    ] = False,
    compact: Annotated[
        bool,
        typer.Option(
            "--compact",
            help="Reduce esquemas embebidos y formato JSON para ahorrar contexto.",
        ),
    ] = False,
) -> None:
    """Inspecciona comandos, flags, defaults de perfil y JSON Schemas embebidos."""
    from peseta_cli.describe_cmd import (
        build_describe_command,
        build_describe_index,
        render_describe_human,
    )
    from peseta_core.describe import DescribeCommandResponse, DescribeIndexResponse
    from peseta_core.privacy import PiiLeakError

    joined_cmd = " ".join(tok.strip() for tok in (comando or ()) if tok.strip()) or None
    doc: DescribeIndexResponse | DescribeCommandResponse
    if joined_cmd is None:
        try:
            doc = build_describe_index(__version__)
        except PiiLeakError as exc:
            _fail(
                str(exc),
                code=1,
                error_code="PII_LEAK_BLOCKED",
                hint="No se permite exponer información personal en salida estructurada.",
                json_output=json_output,
                cause=exc,
            )
    else:
        try:
            doc = build_describe_command(joined_cmd, version=__version__, compact=compact)
        except PiiLeakError as exc:
            _fail(
                str(exc),
                code=1,
                error_code="PII_LEAK_BLOCKED",
                hint="No se permite exponer información personal en salida estructurada.",
                json_output=json_output,
                cause=exc,
            )
        except ValueError as exc:
            _fail(
                str(exc),
                code=2,
                error_code="UNKNOWN_COMMAND",
                hint="Usa 'peseta describe --json' para listar los comandos válidos.",
                json_output=json_output,
                cause=exc,
            )

    if json_output:
        if compact:
            sys.stdout.write(doc.model_dump_json(exclude_none=True) + "\n")
        else:
            sys.stdout.write(doc.model_dump_json(indent=2) + "\n")
        return
    render_describe_human(doc)


def _launch_mortgage_tui(
    *,
    result: object,
    demo: bool,
    json_output: bool,
) -> None:
    if _is_non_interactive(False):
        _fail(
            "La interfaz interactiva TUI (--tui) requiere una terminal TTY.",
            code=2,
            error_code="NON_INTERACTIVE_TTY_REQUIRED",
            hint="Usa '--json' o ejecuta en una terminal interactiva.",
            json_output=json_output,
        )
    from peseta_cli.tui.app import PesetaApp

    PesetaApp(demo=demo, mortgage_result=result, initial_tab="tab-mortgage").run()  # type: ignore[arg-type]


@hipoteca_app.command("bonificaciones", cls=_PesetaHelpCommand)
def hipoteca_bonificaciones_command(
    capital: Annotated[
        Decimal | None,
        typer.Option("--capital", help="Capital pendiente de la hipoteca en EUR."),
    ] = None,
    plazo_meses: Annotated[
        int | None,
        typer.Option(
            "--plazo-meses",
            "--meses",
            help="Plazo restante en meses (ej. 300 = 25 años).",
        ),
    ] = None,
    tin_sin_bonificar: Annotated[
        Decimal | None,
        typer.Option("--tin-sin-bonificar", help="TIN base anual sin bonificaciones (%)."),
    ] = None,
    producto: Annotated[
        list[str] | None,
        typer.Option(
            "--producto",
            help="Producto vinculado 'nombre:coste_banco:coste_mercado:dto_tin' (repetible).",
        ),
    ] = None,
    estado_actual: Annotated[
        str,
        typer.Option("--estado-actual", help="Situación actual: 'bonificada' o 'sin_bonificar'."),
    ] = "bonificada",
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario de demostración 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre el resultado en la pestaña Hipoteca de Textual."),
    ] = False,
) -> None:
    """Evalúa todos los subconjuntos (2^k) de productos vinculados bancarios."""
    if tui and json_output:
        _fail(
            "No se puede combinar --tui con --json.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Elige '--json' o '--tui'.",
            json_output=json_output,
        )
    if estado_actual not in {"bonificada", "sin_bonificar"}:
        _fail(
            "El parámetro --estado-actual debe ser 'bonificada' o 'sin_bonificar'.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa '--estado-actual bonificada' o '--estado-actual sin_bonificar'.",
            json_output=json_output,
        )
    from peseta_cli.services.mortgage import run_mortgage_bonuses
    from peseta_core.mortgage import MortgageError
    from peseta_core.privacy import PiiLeakError

    try:
        res = run_mortgage_bonuses(
            demo=demo,
            capital_eur=capital,
            plazo_meses=plazo_meses,
            tin_sin_bonificar_pct=tin_sin_bonificar,
            product_specs=producto or [],
            current_status="bonificada" if estado_actual == "bonificada" else "sin_bonificar",
        )
    except MortgageError as exc:
        code = (
            2
            if exc.code
            in {
                "MISSING_MORTGAGE_PARAMS",
                "INVALID_MORTGAGE_PARAMS",
                "INVALID_PRODUCT_SPEC",
                "TOO_MANY_PRODUCTS",
                "MISSING_BONUS_PRODUCTS",
            }
            else 1
        )
        _fail(
            str(exc),
            code=code,
            error_code=exc.code,
            hint=exc.hint,
            json_output=json_output,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Salida bloqueada.",
            json_output=json_output,
            cause=exc,
        )

    if tui:
        _launch_mortgage_tui(result=res, demo=demo, json_output=json_output)
        return
    if json_output:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return

    from rich.table import Table

    console = make_console()
    console.print("[bold cyan]Hipoteca — Análisis de bonificaciones[/bold cyan]")
    console.print(
        f"Capital: {res.capital_eur:.2f} EUR · Plazo: {res.plazo_meses} meses · "
        f"TIN actual: {res.tin_current_pct:.2f}% -> óptimo: {res.tin_optimal_pct:.2f}% · "
        f"TAE orient.: {res.tae_current_pct:.2f}% -> {res.tae_optimal_pct:.2f}%"
    )
    table = Table(title="Evaluación por producto vinculado")
    table.add_column("Producto", overflow="fold")
    table.add_column("Banco/Merc.", justify="right", no_wrap=True)
    table.add_column("Extra", justify="right", no_wrap=True)
    table.add_column("Dto.", justify="right", no_wrap=True)
    table.add_column("Neto vida", justify="right", no_wrap=True)
    table.add_column("Cambio", justify="right", no_wrap=True)
    table.add_column("Veredicto", overflow="fold")
    for item in res.products:
        sw = f"Año {item.switch_off_after_year}" if item.switch_off_after_year else "—"
        action = "MANTENER" if item.recommended_keep else "QUITAR"
        table.add_row(
            item.name,
            f"{item.bank_annual_cost_eur:.0f}/{item.external_annual_cost_eur:.0f}€",
            f"{item.annual_overcost_eur:+.0f}€",
            f"-{item.tin_discount_pct:.2f}%",
            f"{item.lifetime_net_benefit_eur:+.2f}€",
            sw,
            f"{item.verdict} / {action}",
        )
    console.print(table)
    console.print(f"[bold green]{res.recommendation}[/bold green]")
    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@hipoteca_app.command("amortizar", cls=_PesetaHelpCommand)
def hipoteca_amortizar_command(
    capital: Annotated[
        Decimal | None,
        typer.Option("--capital", help="Capital pendiente de la hipoteca en EUR."),
    ] = None,
    tin: Annotated[
        Decimal | None,
        typer.Option("--tin", help="TIN anual actual (%)."),
    ] = None,
    diferencial: Annotated[
        Decimal | None,
        typer.Option(
            "--diferencial",
            help="Diferencial sobre Euríbor 12M (%) para hipoteca variable (si no pasas --tin).",
        ),
    ] = None,
    euribor: Annotated[
        Decimal | None,
        typer.Option(
            "--euribor",
            help="Override manual de Euríbor 12M (%) al usar --diferencial.",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="No consulta bde.es al usar --diferencial; usa caché o referencia verificada.",
        ),
    ] = False,
    plazo_meses: Annotated[
        int | None,
        typer.Option("--plazo-meses", "--meses", help="Plazo restante en meses."),
    ] = None,
    importe: Annotated[
        Decimal | None,
        typer.Option("--importe", help="Importe a amortizar anticipadamente en EUR."),
    ] = None,
    tipo: Annotated[
        str,
        typer.Option("--tipo", help="Tipo de hipoteca: 'variable' o 'fija'."),
    ] = "variable",
    anios_transcurridos: Annotated[
        int,
        typer.Option("--anios-transcurridos", help="Años transcurridos desde la firma (LCCI)."),
    ] = 3,
    comision_pct: Annotated[
        Decimal | None,
        typer.Option("--comision-pct", help="Comisión contractual aplicada (%)."),
    ] = None,
    rendimiento_alternativo: Annotated[
        Decimal | None,
        typer.Option("--rendimiento-alternativo", help="Rentabilidad bruta alternativa anual (%)."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario de demostración 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre el resultado en la pestaña Hipoteca de Textual."),
    ] = False,
) -> None:
    """Compara amortización parcial (reducir cuota vs plazo) con Ley 5/2019 e IRPF ahorro."""
    if tui and json_output:
        _fail(
            "No se puede combinar --tui con --json.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Elige '--json' o '--tui'.",
            json_output=json_output,
        )
    if tipo not in {"variable", "fija"}:
        _fail(
            "El parámetro --tipo debe ser 'variable' o 'fija'.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa '--tipo variable' o '--tipo fija'.",
            json_output=json_output,
        )
    from peseta_cli.services.mortgage import run_mortgage_prepayment
    from peseta_core.mortgage import MortgageError
    from peseta_core.privacy import PiiLeakError

    try:
        res = run_mortgage_prepayment(
            demo=demo,
            capital_pendiente_eur=capital,
            tin_pct=tin,
            diferencial_pct=diferencial,
            euribor_override_pct=euribor,
            plazo_meses=plazo_meses,
            importe_amortizar_eur=importe,
            tipo_hipoteca="variable" if tipo == "variable" else "fija",
            anios_transcurridos=anios_transcurridos,
            comision_pct=comision_pct,
            rendimiento_alternativo_pct=rendimiento_alternativo,
            offline=offline,
        )
    except MortgageError as exc:
        code = 2 if exc.code in {"MISSING_MORTGAGE_PARAMS", "INVALID_MORTGAGE_PARAMS"} else 1
        _fail(
            str(exc),
            code=code,
            error_code=exc.code,
            hint=exc.hint,
            json_output=json_output,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Salida bloqueada.",
            json_output=json_output,
            cause=exc,
        )

    if tui:
        _launch_mortgage_tui(result=res, demo=demo, json_output=json_output)
        return
    if json_output:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return

    from rich.table import Table

    console = make_console()
    console.print("[bold cyan]Hipoteca — Amortización parcial (Ley 5/2019 LCCI)[/bold cyan]")
    console.print(
        f"Capital: {res.capital_pendiente_eur:.2f} EUR · "
        f"Amortiza: {res.importe_amortizar_eur:.2f} EUR · "
        f"TIN: {res.tin_pct:.2f}% · Comisión aplicada: {res.applied_fee_pct:.2f}% "
        f"(tope legal: {res.legal_fee_cap_pct:.2f}%, {res.fee_eur:.2f} EUR)"
    )
    table = Table(title="Comparativa reducir cuota vs reducir plazo")
    table.add_column("Estrategia")
    table.add_column("Nueva cuota", justify="right")
    table.add_column("Alivio/mes", justify="right")
    table.add_column("Meses ahorrados", justify="right")
    table.add_column("Interés ahorrado", justify="right")
    table.add_column("Ahorro neto", justify="right")
    for s in (res.reduce_payment, res.reduce_term):
        table.add_row(
            "Reducir cuota" if s.strategy == "cuota" else "Reducir plazo",
            f"{s.new_monthly_payment_eur:.2f} EUR",
            f"{s.monthly_relief_eur:.2f} EUR",
            str(s.months_saved),
            f"{s.gross_interest_saved_eur:.2f} EUR",
            f"{s.net_savings_eur:.2f} EUR",
        )
    console.print(table)
    if res.alternative_investment is not None:
        alt = res.alternative_investment
        console.print(
            f"Alternativa {alt.gross_yield_pct:.2f}% bruto -> "
            f"{alt.net_yield_pct:.2f}% neto (IRPF ahorro {alt.effective_irpf_pct:.2f}%): "
            f"{alt.horizon_net_return_eur:.2f} EUR netos en horizonte."
        )
    console.print(f"[bold green]{res.recommendation}[/bold green]")
    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@hipoteca_app.command("cambiar", cls=_PesetaHelpCommand)
def hipoteca_cambiar_command(
    capital: Annotated[
        Decimal | None,
        typer.Option("--capital", help="Capital pendiente en EUR."),
    ] = None,
    plazo_meses: Annotated[
        int | None,
        typer.Option("--plazo-meses", "--meses", help="Plazo restante en meses."),
    ] = None,
    modalidad_actual: Annotated[
        str,
        typer.Option("--modalidad-actual", help="Actual: 'variable' o 'fija'."),
    ] = "variable",
    tin_actual: Annotated[
        Decimal | None,
        typer.Option("--tin-actual", help="TIN actual (%) si es fija o quieres fijarlo."),
    ] = None,
    diferencial_actual: Annotated[
        Decimal | None,
        typer.Option("--diferencial-actual", help="Diferencial actual sobre Euríbor 12M (%)."),
    ] = None,
    nueva_modalidad: Annotated[
        str,
        typer.Option("--nueva-modalidad", help="Nueva: 'fija', 'mixta' o 'variable'."),
    ] = "fija",
    nuevo_tin: Annotated[
        Decimal | None,
        typer.Option("--nuevo-tin", help="TIN inicial de la nueva hipoteca (%)."),
    ] = None,
    anios_fijos: Annotated[
        int,
        typer.Option("--anios-fijos", help="Años fijos iniciales si --nueva-modalidad=mixta."),
    ] = 0,
    nuevo_diferencial: Annotated[
        Decimal | None,
        typer.Option("--nuevo-diferencial", help="Diferencial post-fijo / variable (%)."),
    ] = None,
    euribor: Annotated[
        Decimal | None,
        typer.Option("--euribor", help="Override manual de Euríbor 12M (%) sin red."),
    ] = None,
    anios_transcurridos: Annotated[
        int,
        typer.Option("--anios-transcurridos", help="Años transcurridos desde la firma (LCCI)."),
    ] = 3,
    tasacion: Annotated[
        Decimal,
        typer.Option("--tasacion", help="Coste estimado de tasación en EUR."),
    ] = Decimal("350.00"),
    comision_cambio_pct: Annotated[
        Decimal | None,
        typer.Option("--comision-cambio-pct", help="Comisión contractual de cambio (%)."),
    ] = None,
    otros_gastos: Annotated[
        Decimal,
        typer.Option("--otros-gastos", help="Otros gastos (registro/gestoría/notaría) en EUR."),
    ] = Decimal("0.00"),
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Evita consultar Banco de España; usa caché o referencia."),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario de demostración 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    tui: Annotated[
        bool,
        typer.Option("--tui", help="Abre el resultado en la pestaña Hipoteca de Textual."),
    ] = False,
) -> None:
    """Evalúa subrogación o novación con Euríbor 12M oficial del Banco de España."""
    if tui and json_output:
        _fail(
            "No se puede combinar --tui con --json.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Elige '--json' o '--tui'.",
            json_output=json_output,
        )
    if modalidad_actual not in {"variable", "fija"}:
        _fail(
            "--modalidad-actual debe ser 'variable' o 'fija'.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa 'variable' o 'fija'.",
            json_output=json_output,
        )
    if nueva_modalidad not in {"fija", "mixta", "variable"}:
        _fail(
            "--nueva-modalidad debe ser 'fija', 'mixta' o 'variable'.",
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa 'fija', 'mixta' o 'variable'.",
            json_output=json_output,
        )
    from peseta_cli.services.mortgage import run_mortgage_switch
    from peseta_core.mortgage import MortgageError
    from peseta_core.privacy import PiiLeakError

    try:
        res = run_mortgage_switch(
            demo=demo,
            capital_pendiente_eur=capital,
            plazo_meses=plazo_meses,
            current_modality="variable" if modalidad_actual == "variable" else "fija",
            current_tin_pct=tin_actual,
            current_spread_pct=diferencial_actual,
            new_modality=(
                "mixta"
                if nueva_modalidad == "mixta"
                else ("variable" if nueva_modalidad == "variable" else "fija")
            ),
            new_tin_pct=nuevo_tin,
            new_fixed_years=anios_fijos,
            new_post_fixed_spread_pct=nuevo_diferencial,
            euribor_override_pct=euribor,
            anios_transcurridos=anios_transcurridos,
            appraisal_cost_eur=tasacion,
            switch_fee_pct=comision_cambio_pct,
            other_costs_eur=otros_gastos,
            offline=offline,
        )
    except MortgageError as exc:
        code = 2 if exc.code in {"MISSING_MORTGAGE_PARAMS", "INVALID_MORTGAGE_PARAMS"} else 1
        _fail(
            str(exc),
            code=code,
            error_code=exc.code,
            hint=exc.hint,
            json_output=json_output,
            cause=exc,
        )
    except PiiLeakError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_LEAK_BLOCKED",
            hint="Salida bloqueada.",
            json_output=json_output,
            cause=exc,
        )

    if tui:
        _launch_mortgage_tui(result=res, demo=demo, json_output=json_output)
        return
    if json_output:
        sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        return

    from rich.table import Table

    console = make_console()
    console.print("[bold cyan]Hipoteca — Subrogación / Novación[/bold cyan]")
    eu_txt = (
        f"Euríbor 12M: {res.euribor.rate_pct:.3f}% "
        f"({res.euribor.reference_period}, {res.euribor.source}) · "
        if res.euribor is not None
        else ""
    )
    console.print(
        f"{eu_txt}Actual ({res.current_modality}): {res.current_tin_pct:.2f}% "
        f"({res.current_monthly_payment_eur:.2f} EUR/mes) -> "
        f"Nueva ({res.new_modality}): {res.new_initial_tin_pct:.2f}% "
        f"({res.new_initial_monthly_payment_eur:.2f} EUR/mes)"
    )
    console.print(
        f"Gastos cambio: {res.total_switch_costs_eur:.2f} EUR "
        f"(tasación {res.appraisal_cost_eur:.2f} + comisión {res.switch_fee_eur:.2f} "
        f"+ otros {res.other_costs_eur:.2f}) · "
        f"Ahorro neto vida: {res.net_lifetime_savings_eur:+.2f} EUR · "
        f"Break-even: {res.break_even_months if res.break_even_months is not None else 'n/d'} meses"
    )
    if res.sensitivity:
        table = Table(title="Sensibilidad Euríbor 12M (±1 pp)")
        table.add_column("Euríbor", justify="right")
        table.add_column("Cuota actual", justify="right")
        table.add_column("Cuota nueva", justify="right")
        table.add_column("Ahorro neto vida", justify="right")
        for row in res.sensitivity:
            table.add_row(
                f"{row.euribor_pct:.2f}%",
                f"{row.current_monthly_payment_eur:.2f} EUR",
                f"{row.new_monthly_payment_eur:.2f} EUR",
                f"{row.net_lifetime_savings_eur:+.2f} EUR",
            )
        console.print(table)
    console.print(f"[bold green]{res.recommendation}[/bold green]")
    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@app.command("redactar", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_PROFILE)
def redactar_command(
    archivo: Annotated[
        Path,
        typer.Argument(help="Ruta al archivo de factura (.txt, .pdf o imagen)."),
    ],
    tipo: Annotated[
        str,
        typer.Option("--tipo", help="Vertical: auto, luz, gas, telco o seguros."),
    ] = "auto",
    extraer_local: Annotated[
        bool,
        typer.Option(
            "--extraer-local/--no-extraer-local",
            help="Intenta extraer campos en local antes de enmascarar.",
        ),
    ] = True,
    solo_local: Annotated[
        bool,
        typer.Option("--solo-local", help="Garantiza 0 llamadas a cualquier LLM externo."),
    ] = True,
    salida: Annotated[
        Path | None,
        typer.Option("--salida", help="Guarda el texto saneado o PNG redactado (0600)."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emite JSON estricto en stdout."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Fuerza modo no interactivo."),
    ] = False,
) -> None:
    """Enmascara PII en facturas (fail-closed) y extrae campos en local."""
    _ = no_input
    import json as _json

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.redact_cmd import run_redact_file
    from peseta_core.privacy import PiiLeakError
    from peseta_core.privacy.shield import PiiRedactionFailedError

    effective_json = _json_enabled(json_output)
    try:
        payload = run_redact_file(
            archivo,
            tipo=tipo,
            extraer_local=extraer_local,
            solo_local=solo_local,
            salida=salida,
        )
    except FileNotFoundError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="FILE_NOT_FOUND",
            hint="Verifica la ruta del archivo e inténtalo de nuevo.",
            json_output=effective_json,
            cause=exc,
        )
    except (PiiRedactionFailedError, PiiLeakError) as exc:
        _fail(
            str(exc),
            code=1,
            error_code="PII_REDACTION_FAILED",
            hint="Escudo PII fail-closed activado: no se ha enviado nada al exterior.",
            json_output=effective_json,
            cause=exc,
        )
    except ValueError as exc:
        _fail(
            str(exc),
            code=2,
            error_code="INVALID_PARAMETER",
            hint="Usa --tipo auto, luz, gas, telco o seguros.",
            json_output=effective_json,
            cause=exc,
        )
    except AiPipelineError as exc:
        _fail(
            str(exc),
            code=1,
            error_code="AI_PIPELINE_ERROR",
            hint=(
                "Verifica el endpoint local, los requisitos opcionales de peseta[ai] "
                "o ejecuta 'peseta models download pii-ner'."
            ),
            json_output=effective_json,
            cause=exc,
        )

    if effective_json:
        sys.stdout.write(_json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return

    console = make_console()
    if payload.get("source_kind") == "image":
        console.print(
            f"[bold green]Imagen redactada[/bold green] · "
            f"Regiones ocultadas: {payload['regions_masked']} · "
            f"Verificada limpia: {payload['pii_verified_clean']}"
        )
        if payload.get("output_file"):
            console.print(f"Guardado en: {payload['output_file']}")
        return

    console.print(
        f"[bold cyan]Escudo PII fail-closed[/bold cyan] · "
        f"Vertical: {payload['vertical']} · Estado: {payload['status']}"
    )
    console.print(
        f"PII enmascarada: {payload['pii_masked_count']} · "
        f"Verificada limpia: {payload['pii_verified_clean']} · "
        f"Confianza local: {payload['confidence']:.2f}"
    )
    extracted = payload.get("extracted_local") or {}
    if extracted:
        console.print(f"Extraido local: {', '.join(sorted(extracted.keys()))}")
    missing = payload.get("missing_fields") or []
    if missing:
        console.print(f"Campos faltantes: {', '.join(missing)}")
    if payload.get("output_file"):
        console.print(f"Texto saneado guardado en: {payload['output_file']}")
    else:
        console.print("--- Texto saneado ---")
        typer.echo(str(payload.get("redacted_text") or ""))
    for warn in payload.get("warnings") or ():
        console.print(f"[yellow]Aviso: {warn}[/yellow]")
    if "layer2_ner" not in (payload.get("layers_applied") or ()):
        console.print(
            "[dim]Tip Capa 2 neural: ejecuta 'peseta models download pii-ner' con peseta[ai].[/dim]"
        )


@app.command("privacizar", hidden=True)
def privacizar_alias_command(
    archivo: Annotated[
        Path,
        typer.Argument(help="Alias de 'peseta redactar'."),
    ],
    tipo: Annotated[str, typer.Option("--tipo")] = "auto",
    extraer_local: Annotated[bool, typer.Option("--extraer-local/--no-extraer-local")] = True,
    solo_local: Annotated[bool, typer.Option("--solo-local")] = True,
    salida: Annotated[Path | None, typer.Option("--salida")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    no_input: Annotated[bool, typer.Option("--no-input")] = False,
) -> None:
    """Alias oculto de 'peseta redactar'."""
    redactar_command(
        archivo=archivo,
        tipo=tipo,
        extraer_local=extraer_local,
        solo_local=solo_local,
        salida=salida,
        json_output=json_output,
        no_input=no_input,
    )


@app.command("ayuda", cls=_PesetaHelpCommand, rich_help_panel=_PANEL_AGENTS)
def ayuda_command(
    ctx: typer.Context,
    comando: Annotated[
        list[str] | None,
        typer.Argument(help="Comando o subcomando sobre el que mostrar ayuda extendida."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Si el comando no existe, emite el error en JSON por stderr."),
    ] = False,
) -> None:
    """Muestra ayuda progresiva de peseta o detalle extendido de un comando concreto."""
    joined_cmd = " ".join(tok.strip() for tok in (comando or ()) if tok.strip())
    if not joined_cmd:
        if ctx.parent is not None:
            typer.echo(ctx.parent.get_help())
        return

    from peseta_cli.help_catalog import VALID_COMMAND_NAMES, resolve_canonical_command

    parts = joined_cmd.lower().split()
    canonical = resolve_canonical_command(joined_cmd)
    if canonical is None:
        valid = ", ".join(VALID_COMMAND_NAMES)
        _fail(
            f"Comando desconocido {joined_cmd!r}.",
            code=2,
            error_code="UNKNOWN_COMMAND",
            hint=f"Comandos válidos: {valid}.",
            json_output=json_output,
        )

    if ctx.parent is not None and isinstance(ctx.parent.command, TyperGroup):
        if len(parts) == 2:
            parent_cmd = ctx.parent.command.get_command(ctx.parent, parts[0])
            if isinstance(parent_cmd, TyperGroup):
                with parent_cmd.make_context(
                    parts[0],
                    [],
                    parent=ctx.parent,
                    resilient_parsing=True,
                ) as p_ctx:
                    leaf_cmd = parent_cmd.get_command(p_ctx, parts[1])
                    if leaf_cmd is not None:
                        with leaf_cmd.make_context(
                            parts[1],
                            [],
                            parent=p_ctx,
                            resilient_parsing=True,
                        ) as l_ctx:
                            typer.echo(leaf_cmd.get_help(l_ctx))
                        return
        root_target = canonical.split()[0]
        sub_cmd = ctx.parent.command.get_command(ctx.parent, root_target)
        if sub_cmd is not None:
            with sub_cmd.make_context(
                root_target,
                [],
                parent=ctx.parent,
                resilient_parsing=True,
            ) as s_ctx:
                typer.echo(sub_cmd.get_help(s_ctx))
            return

    _fail(
        f"No se pudo resolver el comando {joined_cmd!r}.",
        code=2,
        error_code="UNKNOWN_COMMAND",
        hint="Usa 'peseta --help' para ver los comandos disponibles.",
        json_output=json_output,
    )
