"""Generador lazy de respuestas `peseta describe [COMANDO] --json` y vista legible."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from peseta_cli.help_catalog import (
    COMMAND_SPECS,
    GLOBAL_EXIT_CODES,
    VALID_COMMAND_NAMES,
    resolve_canonical_command,
)

if TYPE_CHECKING:
    from pydantic import BaseModel

    from peseta_core.describe import (
        DescribeCommandResponse,
        DescribeIndexResponse,
    )


def _json_schema_for(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(mode="serialization")
    schema.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
    return schema


def _output_schema_for_command(canonical: str) -> dict[str, Any]:
    model: type[BaseModel] | None = None
    if canonical == "luz":
        from peseta_core.electricity.simulator import ElectricitySimulationOutput

        model = ElectricitySimulationOutput
    elif canonical == "gas":
        from peseta_core.gas.models import GasSimulationOutput

        model = GasSimulationOutput
    elif canonical == "gas calefaccion":
        from peseta_core.gas.heating import HeatingComparisonOutput

        model = HeatingComparisonOutput
    elif canonical == "ruta":
        from peseta_core.fuel.models import FuelRouteOptimizationResult

        model = FuelRouteOptimizationResult
    elif canonical == "ruta cerca":
        from peseta_core.fuel.models import NearbyFuelResult

        model = NearbyFuelResult
    elif canonical == "telco":
        from peseta_core.telco import TelcoOptimizationOutput

        model = TelcoOptimizationOutput
    elif canonical == "seguros":
        from peseta_core.insurance.models import InsuranceAuditResult

        model = InsuranceAuditResult
    elif canonical == "seguros franquicia":
        from peseta_core.insurance import InsuranceDeductibleAnalysisResult

        model = InsuranceDeductibleAnalysisResult
    elif canonical == "hipoteca":
        from peseta_core.mortgage.models import MortgageOutputDocument

        model = MortgageOutputDocument
    elif canonical == "perfil":
        from peseta_core.profile import ProfileSnapshot

        model = ProfileSnapshot
    elif canonical == "informe":
        from peseta_core.reporting import ReportJsonOutput

        model = ReportJsonOutput
    elif canonical == "mcp":
        from peseta_core.models.mcp import McpToolResponse

        model = McpToolResponse[dict[str, Any]]
    elif canonical == "describe":
        from peseta_core.describe import DescribeDocument

        model = DescribeDocument
    elif canonical == "skill":
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "SkillCommandOutput",
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "skill_dir": {"type": "string"},
                "install_dir": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "dry_run": {"type": "boolean"},
            },
        }
    elif canonical == "redactar":
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "RedactCommandOutput",
            "type": "object",
            "properties": {
                "source_kind": {"type": "string"},
                "vertical": {"type": "string"},
                "status": {"type": "string"},
                "extractor_stage": {"type": "string"},
                "llm_fallback_used": {"type": "boolean"},
                "extracted_local": {"type": "object"},
                "missing_fields": {"type": "array", "items": {"type": "string"}},
                "coherence_issues": {"type": "array", "items": {"type": "string"}},
                "confidence": {"type": "number"},
                "redacted_text": {"type": ["string", "null"]},
                "pii_masked_count": {"type": "integer"},
                "pii_verified_clean": {"type": "boolean"},
                "preserved_postal_codes": {"type": "array", "items": {"type": "string"}},
                "layers_applied": {"type": "array", "items": {"type": "string"}},
                "warnings": {"type": "array", "items": {"type": "string"}},
                "output_file": {"type": ["string", "null"]},
            },
            "required": ["source_kind", "status", "pii_verified_clean"],
        }
    elif canonical == "models":
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "ModelsCommandOutput",
            "type": "object",
            "properties": {
                "models_dir": {"type": "string"},
                "target": {"type": "string"},
                "ok": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "models": {"type": "array", "items": {"type": "object"}},
                "files": {"type": "array", "items": {"type": "object"}},
                "removed": {"type": "array", "items": {"type": "string"}},
                "slm_runtime": {"type": ["object", "null"]},
            },
            "required": ["models_dir"],
        }

    if model is not None:
        return _json_schema_for(model)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "AyudaTextOutput",
        "type": "object",
        "description": "Ayuda progresiva en texto legible (errores con --json en stderr).",
    }


def _error_schema() -> dict[str, Any]:
    from peseta_core.describe import CliErrorEnvelope

    return _json_schema_for(CliErrorEnvelope)


_FACTORY_PROFILE_JSON: dict[str, Any] = {
    "territorio": "peninsula",
    "bono_social": "ninguno",
    "carburante": "G95E5",
    "consumo_l_100km": "6.5",
    "litros_repostaje": "40",
    "potencia_p1_kw": "4.6",
    "potencia_p2_kw": "4.6",
    "bateria_kwh": None,
    "consumo_ev_kwh_100km": None,
    "potencia_max_dc_kw": None,
    "margen_llegada_pct": 15,
    "deposito_litros": None,
    "margen_reserva_pct": None,
    "excluir_low_cost": False,
    "solo_primeras_marcas": False,
    "marcas_preferidas": [],
    "marcas_excluidas": [],
    "descuentos_marca": {},
    "evitar_peajes": False,
}


def _has_persisted_profile_readonly() -> bool:
    """Comprueba con stdlib si existe un perfil persistido en SQLite sin importar pydantic."""
    import os
    import sqlite3
    from pathlib import Path

    if env_path := os.environ.get("PESETA_DB_PATH"):
        target = Path(env_path)
    else:
        xdg_base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
        target = xdg_base / "peseta" / "peseta.db"
    if not target.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute("SELECT 1 FROM user_profile LIMIT 1").fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return True


_COMMAND_SUBCOMMANDS: dict[str, tuple[str, ...]] = {
    "gas": ("calefaccion",),
    "ruta": ("cerca",),
    "seguros": ("franquicia", "comparar", "baja"),
    "hipoteca": ("bonificaciones", "amortizar", "cambiar"),
    "perfil": ("mostrar", "configurar", "reset"),
    "mcp": ("serve", "config"),
    "skill": ("show", "path", "install"),
    "models": ("status", "download", "verify", "remove"),
}


def build_describe_index_json_fast(version: str, *, compact: bool = False) -> str:
    """Genera el JSON de `peseta describe --json` en stdlib cuando no hay perfil personalizado."""
    import json

    if _has_persisted_profile_readonly():
        doc = build_describe_index(version)
        return doc.model_dump_json(exclude_none=True) if compact else doc.model_dump_json(indent=2)

    entries = [
        {
            "name": spec.name,
            "panel": spec.panel,
            "summary": spec.summary,
            "subcommands": list(_COMMAND_SUBCOMMANDS.get(spec.name, ())),
            "legacy_aliases": list(spec.legacy_aliases),
            "supports_json": spec.name != "ayuda",
        }
        for name in VALID_COMMAND_NAMES
        if (spec := COMMAND_SPECS.get(name)) is not None
    ]
    exit_specs = [{"code": c, "meaning": m} for c, m in GLOBAL_EXIT_CODES]
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "mode": "index",
        "version": version,
        "commands": entries,
        "exit_codes": exit_specs,
        "active_profile": dict(_FACTORY_PROFILE_JSON),
        "profile_persisted": False,
        "recommended_inspect_command": "peseta describe COMANDO --json",
    }
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_describe_index(version: str) -> DescribeIndexResponse:
    """Construye el índice compacto para `peseta describe --json` (baja densidad de tokens)."""
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_core.describe import (
        CommandIndexEntry,
        DescribeIndexResponse,
        ExitCodeSpec,
    )
    from peseta_core.privacy import assert_no_pii

    snap = load_profile_readonly()
    entries = [
        CommandIndexEntry(
            name=spec.name,
            panel=spec.panel,
            summary=spec.summary,
            subcommands=list(_COMMAND_SUBCOMMANDS.get(spec.name, ())),
            legacy_aliases=list(spec.legacy_aliases),
            supports_json=spec.name != "ayuda",
        )
        for name in VALID_COMMAND_NAMES
        if (spec := COMMAND_SPECS.get(name)) is not None
    ]
    exit_specs = [ExitCodeSpec(code=c, meaning=m) for c, m in GLOBAL_EXIT_CODES]
    doc = DescribeIndexResponse(
        version=version,
        commands=entries,
        exit_codes=exit_specs,
        active_profile=snap.profile.model_dump(mode="json"),
        profile_persisted=snap.persisted,
        recommended_inspect_command="peseta describe COMANDO --json",
    )
    assert_no_pii(doc.model_dump_json(), context="peseta describe index")
    return doc


def _compact_schema(schema: dict[str, Any], *, full_hint: str) -> dict[str, Any]:
    """Resume un JSON Schema conservando $schema, título, required y propiedades raíz."""
    props = schema.get("properties")
    compact_props: dict[str, Any] = {}
    if isinstance(props, dict):
        for key, prop in props.items():
            if not isinstance(prop, dict):
                continue
            if "type" in prop:
                compact_props[key] = {"type": prop["type"]}
            elif "anyOf" in prop:
                types: list[str] = []
                for item in prop["anyOf"]:
                    if not isinstance(item, dict):
                        continue
                    t = item.get("type")
                    if not t and "$ref" in item:
                        t = "object"
                    if isinstance(t, str) and t not in types:
                        types.append(t)
                compact_props[key] = {"type": types}
            else:
                compact_props[key] = {}
    out: dict[str, Any] = {
        "$schema": schema.get("$schema", "https://json-schema.org/draft/2020-12/schema"),
        "title": schema.get("title", "CompactSchema"),
        "type": schema.get("type", "object"),
        "full_schema_hint": full_hint,
    }
    if "required" in schema:
        out["required"] = schema["required"]
    if compact_props:
        out["properties"] = compact_props
    return out


def build_describe_command(
    command: str,
    *,
    version: str,
    compact: bool = False,
) -> DescribeCommandResponse:
    """Construye la especificación exhaustiva + esquemas embebidos de un comando concreto."""
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_core.describe import (
        CommandExample,
        CommandParameterSpec,
        DescribeCommandResponse,
        ExitCodeSpec,
    )
    from peseta_core.privacy import assert_no_pii

    canonical = resolve_canonical_command(command)
    if canonical is None or canonical not in COMMAND_SPECS:
        valid = ", ".join(VALID_COMMAND_NAMES)
        raise ValueError(f"Comando desconocido {command!r}. Comandos válidos: {valid}.")

    spec = COMMAND_SPECS[canonical]
    snap = load_profile_readonly()
    profile_dump = snap.profile.model_dump(mode="json")

    params: list[CommandParameterSpec] = []
    for p in spec.params:
        default_source: Literal["perfil", "fabrica", "ninguno"]
        if p.profile_field is not None:
            effective_default = profile_dump[p.profile_field]
            src_val = snap.sources.get(p.profile_field, "fabrica")
            default_source = "perfil" if src_val == "perfil" else "fabrica"
        elif p.factory_default is not None:
            effective_default = p.factory_default
            default_source = "fabrica"
        else:
            effective_default = None
            default_source = "ninguno"

        kind: Literal["argument", "option"] = "argument" if p.kind == "argument" else "option"
        params.append(
            CommandParameterSpec(
                name=p.name,
                kind=kind,
                flags=list(p.flags),
                type=p.type,
                required=p.required,
                allowed_values=list(p.allowed_values) if p.allowed_values is not None else None,
                default=effective_default,
                default_source=default_source,
                description=p.description,
            )
        )

    out_schema = _output_schema_for_command(canonical)
    err_schema = _error_schema()
    if compact:
        full_hint = f"peseta describe {canonical} --json"
        out_schema = _compact_schema(out_schema, full_hint=full_hint)
        err_schema = _compact_schema(err_schema, full_hint=full_hint)

    doc = DescribeCommandResponse(
        version=version,
        command=spec.name,
        panel=spec.panel,
        subcommands=list(_COMMAND_SUBCOMMANDS.get(spec.name, ())),
        legacy_aliases=list(spec.legacy_aliases),
        summary=spec.summary,
        description=spec.description,
        autodetected_formats=list(spec.autodetected_formats),
        profile_integration=spec.profile_integration,
        privacy_and_fallback=list(spec.privacy_and_fallback),
        parameters=params,
        examples=[CommandExample(description=d, command=c) for d, c in spec.examples],
        exit_codes=[ExitCodeSpec(code=c, meaning=m) for c, m in spec.exit_codes],
        output_schema=out_schema,
        error_schema=err_schema,
    )
    assert_no_pii(doc.model_dump_json(), context=f"peseta describe {canonical}")
    return doc


def render_describe_human(doc: DescribeIndexResponse | DescribeCommandResponse) -> None:
    """Renderiza una vista legible con Rich para humanos cuando no se pasa `--json`."""
    from rich.table import Table

    from peseta_cli.cli import make_console
    from peseta_core.describe import DescribeIndexResponse

    console = make_console()
    if isinstance(doc, DescribeIndexResponse):
        console.print(f"[bold cyan]peseta {doc.version} — Índice de comandos[/bold cyan]")
        table = Table(title="Comandos disponibles (usa 'peseta describe COMANDO --json')")
        table.add_column("Comando")
        table.add_column("Panel")
        table.add_column("Resumen")
        table.add_column("Alias legacy")
        for entry in doc.commands:
            table.add_row(
                entry.name,
                entry.panel,
                entry.summary,
                ", ".join(entry.legacy_aliases) or "—",
            )
        console.print(table)
        console.print(
            f"[dim]Perfil SQLite persistido: {doc.profile_persisted} · "
            f"Detalle: {doc.recommended_inspect_command}[/dim]"
        )
        return

    console.print(f"[bold cyan]peseta {doc.command}[/bold cyan] — {doc.summary}")
    console.print(doc.description)
    table = Table(title=f"Parámetros de '{doc.command}'")
    table.add_column("Flags / Arg")
    table.add_column("Tipo")
    table.add_column("Defecto (origen)")
    table.add_column("Descripción")
    for param in doc.parameters:
        def_str = (
            f"{param.default!r} ({param.default_source})"
            if param.default is not None
            else param.default_source
        )
        table.add_row(
            ", ".join(param.flags),
            param.type,
            def_str,
            param.description,
        )
    console.print(table)
    console.print("[bold]Ejemplos:[/bold]")
    for ex in doc.examples:
        console.print(f"  • {ex.description}: [cyan]{ex.command}[/cyan]")
