"""Contratos compartidos Pydantic v2 para el servidor MCP de peseta."""

import json
from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

from peseta_core.privacy.redactor import assert_no_pii

T = TypeVar("T")


class McpToolResponse(BaseModel, Generic[T]):
    """Envelope homogéneo y cero-PII devuelto por todas las tools MCP."""

    data: T
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    taxes_included: bool = True
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def to_safe_json(self, *, indent: int | None = None) -> str:
        """Serializa a JSON y aplica la puerta fail-closed contra fugas de PII."""
        serialized = self.model_dump_json(indent=indent)
        assert_no_pii(serialized, context="MCP tool response")
        return serialized

    def to_safe_dict(self) -> dict[str, Any]:
        """Devuelve un dict JSON-serializable verificado contra PII."""
        parsed = json.loads(self.to_safe_json())
        assert isinstance(parsed, dict)
        return parsed


def serialize_mcp_response(response: McpToolResponse[Any], *, indent: int | None = None) -> str:
    """Serializa cualquier McpToolResponse garantizando cero PII en la salida."""
    return response.to_safe_json(indent=indent)
