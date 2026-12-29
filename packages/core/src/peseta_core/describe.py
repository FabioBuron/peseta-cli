"""Contratos Pydantic v2 para `peseta describe --json` y errores JSON estructurados."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, RootModel


class CliErrorDetail(BaseModel):
    """Detalle estructurado de error emitido por la CLI en `stderr` bajo `--json`."""

    code: str
    message: str
    hint: str
    details: dict[str, Any] | None = None


class CliErrorEnvelope(BaseModel):
    """Envoltorio estándar de errores en `stderr` cuando `--json` está activo."""

    error: CliErrorDetail


class ExitCodeSpec(BaseModel):
    """Definición de código de salida CLI y su significado operativo."""

    code: int
    meaning: str


class CommandIndexEntry(BaseModel):
    """Entrada ligera de un comando dentro del índice `peseta describe --json`."""

    name: str
    panel: str
    summary: str
    subcommands: list[str] = Field(default_factory=list)
    legacy_aliases: list[str] = Field(default_factory=list)
    supports_json: bool = True


class CommandParameterSpec(BaseModel):
    """Especificación completa de argumento posicional o flag de un comando."""

    name: str
    kind: Literal["argument", "option"]
    flags: list[str] = Field(default_factory=list)
    type: str
    required: bool = False
    allowed_values: list[str] | None = None
    default: Any = None
    default_source: Literal["perfil", "fabrica", "ninguno"] = "ninguno"
    description: str


class CommandExample(BaseModel):
    """Ejemplo ejecutable y listo para copiar de un comando."""

    description: str
    command: str


class DescribeIndexResponse(BaseModel):
    """Contrato ligero de índice (`peseta describe --json`) con baja densidad de tokens."""

    schema_version: str = "1.0"
    mode: Literal["index"] = "index"
    version: str
    commands: list[CommandIndexEntry]
    exit_codes: list[ExitCodeSpec]
    active_profile: dict[str, Any]
    profile_persisted: bool = False
    recommended_inspect_command: str = "peseta describe COMANDO --json"


class DescribeCommandResponse(BaseModel):
    """Especificación exhaustiva de un comando único (`peseta describe COMANDO --json`)."""

    schema_version: str = "1.0"
    mode: Literal["command"] = "command"
    version: str
    command: str
    panel: str
    subcommands: list[str] = Field(default_factory=list)
    legacy_aliases: list[str] = Field(default_factory=list)
    summary: str
    description: str
    autodetected_formats: list[str] = Field(default_factory=list)
    profile_integration: str
    privacy_and_fallback: list[str] = Field(default_factory=list)
    parameters: list[CommandParameterSpec] = Field(default_factory=list)
    examples: list[CommandExample] = Field(default_factory=list)
    exit_codes: list[ExitCodeSpec]
    output_schema: dict[str, Any]
    error_schema: dict[str, Any]


class DescribeDocument(
    RootModel[
        Annotated[
            DescribeIndexResponse | DescribeCommandResponse,
            Field(discriminator="mode"),
        ]
    ]
):
    """Esquema unificado (índice o detalle de comando) para `peseta describe --json`."""
