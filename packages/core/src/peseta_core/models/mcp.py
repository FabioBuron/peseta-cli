"""Contratos compartidos Pydantic v2 para el servidor MCP de peseta."""

import json
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from peseta_core.privacy.redactor import assert_no_pii

T = TypeVar("T")

McpResponseStatus = Literal["ok", "degraded", "needs_input", "needs_confirmation", "error"]
McpDetailLevel = Literal["compact", "full"]


class McpToolResponse(BaseModel, Generic[T]):
    """Envelope homogéneo y cero-PII devuelto por todas las tools MCP."""

    data: T
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    taxes_included: bool = True
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: McpResponseStatus = "ok"
    agent_summary: str | None = None
    facts: dict[str, Any] | None = None
    detail_level: McpDetailLevel | None = None
    error: dict[str, Any] | None = None

    def to_safe_json(self, *, indent: int | None = None, compact: bool = False) -> str:
        """Serializa a JSON y aplica la puerta fail-closed contra fugas de PII."""
        if compact:
            serialized = self.model_dump_json(exclude_none=True)
        else:
            serialized = self.model_dump_json(indent=indent)
        assert_no_pii(serialized, context="MCP tool response")
        return serialized

    def to_safe_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Devuelve un dict JSON-serializable verificado contra PII."""
        serialized = self.to_safe_json()
        parsed = json.loads(serialized)
        assert isinstance(parsed, dict)
        if exclude_none:
            for key in ("agent_summary", "facts", "detail_level", "error", "data_freshness"):
                if parsed.get(key) is None:
                    parsed.pop(key, None)
        return parsed


def serialize_mcp_response(
    response: McpToolResponse[Any],
    *,
    indent: int | None = None,
    compact: bool = False,
) -> str:
    """Serializa cualquier McpToolResponse garantizando cero PII en la salida."""
    return response.to_safe_json(indent=indent, compact=compact)
