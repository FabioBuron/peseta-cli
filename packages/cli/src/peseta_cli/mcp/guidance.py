"""Capa unificada de guía conversacional y elicitación inteligente para MCP."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from peseta_cli.mcp.compact import rewrite_cli_flags_for_mcp
from peseta_core.models.mcp import McpResponseStatus, McpToolResponse
from peseta_core.privacy import assert_no_pii


class MissingFieldSpec(BaseModel):
    """Especificación de un dato ausente requerido u opcional para completar la consulta."""

    field: str
    label: str
    required: bool = True
    suggested_default: Any = None
    choices: list[str] | None = None


class NextCallHint(BaseModel):
    """Plantilla mínima para la siguiente llamada MCP tras responder el usuario."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class GuidancePayload(BaseModel):
    """Contrato homogéneo de guía conversacional devuelto en `data` para MCP."""

    status: McpResponseStatus
    already_known: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[MissingFieldSpec] = Field(default_factory=list)
    questions_for_user: list[str] = Field(default_factory=list)
    never_ask_for: list[str] = Field(default_factory=list)
    next_call_hint: NextCallHint | None = None

    @model_validator(mode="after")
    def _validate_questions_count(self) -> GuidancePayload:
        if self.status in ("needs_input", "needs_confirmation") and not (
            1 <= len(self.questions_for_user) <= 3
        ):
            raise ValueError(
                "questions_for_user debe contener entre 1 y 3 preguntas en "
                f"status='{self.status}' (recibidas {len(self.questions_for_user)})."
            )
        return self


def build_guidance_response(
    *,
    status: Literal["needs_input", "needs_confirmation", "error"],
    agent_summary: str,
    already_known: dict[str, Any],
    missing_fields: list[MissingFieldSpec],
    questions_for_user: list[str],
    never_ask_for: list[str],
    next_call_hint: NextCallHint | None = None,
    source: str = "mcp_guidance",
    assumptions: list[str] | None = None,
    warnings: list[str] | None = None,
    extra_data: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    data_freshness: datetime | None = None,
) -> dict[str, Any]:
    """Construye un envelope McpToolResponse con GuidancePayload verificado sin PII."""
    guidance = GuidancePayload(
        status=status,
        already_known=already_known,
        missing_fields=missing_fields,
        questions_for_user=questions_for_user[:3],
        never_ask_for=never_ask_for,
        next_call_hint=next_call_hint,
    )
    data: dict[str, Any] = guidance.model_dump(mode="json", exclude_none=True)
    if extra_data:
        for key, value in extra_data.items():
            data.setdefault(key, value)
    env = McpToolResponse[dict[str, Any]](
        data=data,
        data_freshness=data_freshness or datetime.now(UTC),
        source=source,
        degraded_mode=False,
        taxes_included=True,
        status=status,
        agent_summary=rewrite_cli_flags_for_mcp(agent_summary),
        assumptions=[rewrite_cli_flags_for_mcp(a) for a in (assumptions or [])],
        warnings=[rewrite_cli_flags_for_mcp(w) for w in (warnings or [])],
        error=error,
    )
    out = env.to_safe_dict(exclude_none=True)
    assert_no_pii(str(out), context=f"mcp_guidance:{source}")
    return out


def build_error_response(
    *,
    code: str,
    message: str,
    hint: str,
    source: str,
    details: dict[str, Any] | None = None,
    allowed_values: list[str] | None = None,
    agent_summary: str | None = None,
) -> dict[str, Any]:
    """Construye un envelope estructurado status='error' sin tracebacks ni PII."""
    clean_msg = rewrite_cli_flags_for_mcp(message)
    clean_hint = rewrite_cli_flags_for_mcp(hint)
    err_obj: dict[str, Any] = {"code": code, "message": clean_msg, "hint": clean_hint}
    if details is not None:
        err_obj["details"] = details
    if allowed_values is not None:
        err_obj["allowed_values"] = allowed_values
    env = McpToolResponse[dict[str, Any]](
        data=err_obj,
        data_freshness=datetime.now(UTC),
        source=source,
        degraded_mode=False,
        taxes_included=True,
        status="error",
        agent_summary=(
            rewrite_cli_flags_for_mcp(agent_summary)
            if agent_summary
            else f"{clean_msg} {clean_hint}".strip()
        ),
        error=err_obj,
    )
    out = env.to_safe_dict(exclude_none=True)
    assert_no_pii(str(out), context=f"mcp_error:{code}")
    return out
