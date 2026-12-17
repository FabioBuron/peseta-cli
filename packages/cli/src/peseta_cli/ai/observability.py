"""Observabilidad opcional de Evals en Langfuse con bloqueo fail-closed de PII."""

from __future__ import annotations

import os
from typing import Any, Protocol

from pydantic import BaseModel, Field

from peseta_core.privacy import assert_no_pii

REQUIRED_EVAL_SCORES: tuple[str, ...] = (
    "numeric_exactness",
    "date_exactness",
    "grounding_rate",
    "pii_zero_leak",
)


class EvalTraceRecord(BaseModel):
    """Registro estructurado y libre de PII de la evaluación de un documento."""

    document_id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    latency_ms: float = Field(ge=0.0)
    estimated_cost_usd: float = Field(ge=0.0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    scores: dict[str, float]
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvalTracer(Protocol):
    """Interfaz común para registrar trazas y puntuaciones de evaluación."""

    def record_trace(self, record: EvalTraceRecord) -> None:
        """Valida cero PII y registra una traza completa de evaluación."""
        ...

    def flush(self) -> None:
        """Vacía el buffer de trazas pendientes."""
        ...


def _validate_trace_no_pii(record: EvalTraceRecord) -> None:
    """Aplica la puerta fail-closed sobre toda la traza antes de enviarla."""
    assert_no_pii(record.model_dump_json(), context="Langfuse eval trace")


class NoOpEvalTracer:
    """Tracer seguro sin red cuando faltan credenciales o el paquete langfuse."""

    def __init__(self) -> None:
        self.recorded_traces: list[EvalTraceRecord] = []

    def record_trace(self, record: EvalTraceRecord) -> None:
        """Verifica ausencia de PII y conserva el registro solo en memoria local."""
        _validate_trace_no_pii(record)
        self.recorded_traces.append(record)

    def flush(self) -> None:
        """No realiza llamadas de red al operar en modo NoOp."""


class LangfuseEvalTracer:
    """Tracer de Evals hacia Langfuse con import bajo demanda y cero PII."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        public_key: str | None = None,
        secret_key: str | None = None,
        host: str | None = None,
    ) -> None:
        if client is not None:
            self._client: Any = client
            return

        from langfuse import Langfuse

        resolved_pub = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
        resolved_sec = secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
        resolved_host = (
            host or os.environ.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_BASE_URL")
        )
        kwargs: dict[str, Any] = {}
        if resolved_pub:
            kwargs["public_key"] = resolved_pub
        if resolved_sec:
            kwargs["secret_key"] = resolved_sec
        if resolved_host:
            kwargs["host"] = resolved_host
        self._client = Langfuse(**kwargs)

    def record_trace(self, record: EvalTraceRecord) -> None:
        """Envía traza, generación y las 4 métricas a Langfuse tras validar cero PII."""
        _validate_trace_no_pii(record)

        trace_metadata: dict[str, Any] = {
            "document_id": record.document_id,
            "provider": record.provider,
            "model": record.model,
            "latency_ms": round(record.latency_ms, 2),
            "estimated_cost_usd": record.estimated_cost_usd,
            "input_tokens": record.input_tokens,
            "output_tokens": record.output_tokens,
            **record.metadata,
        }

        if hasattr(self._client, "trace"):
            trace = self._client.trace(
                name=f"peseta-eval:{record.document_id}",
                input={"document_id": record.document_id, "provider": record.provider},
                output={"scores": record.scores},
                metadata=trace_metadata,
            )
            if hasattr(trace, "generation"):
                trace.generation(
                    name=f"extract:{record.document_id}",
                    model=record.model,
                    usage={"input": record.input_tokens, "output": record.output_tokens},
                    metadata={
                        "latency_ms": round(record.latency_ms, 2),
                        "estimated_cost_usd": record.estimated_cost_usd,
                        "provider": record.provider,
                    },
                )
            for score_name, score_val in record.scores.items():
                trace.score(name=score_name, value=score_val)
            return

        if hasattr(self._client, "start_as_current_span"):
            with self._client.start_as_current_span(
                name=f"peseta-eval:{record.document_id}",
            ) as span:
                if hasattr(span, "update"):
                    span.update(
                        input={"document_id": record.document_id, "provider": record.provider},
                        output={"scores": record.scores},
                        metadata=trace_metadata,
                    )
                if hasattr(self._client, "start_as_current_generation"):
                    with self._client.start_as_current_generation(
                        name=f"extract:{record.document_id}",
                        model=record.model,
                        usage_details={
                            "input": record.input_tokens,
                            "output": record.output_tokens,
                        },
                        cost_details={"total": record.estimated_cost_usd},
                        metadata={
                            "latency_ms": round(record.latency_ms, 2),
                            "provider": record.provider,
                        },
                    ):
                        pass
                trace_id = getattr(span, "trace_id", None)
                for score_name, score_val in record.scores.items():
                    if hasattr(self._client, "create_score") and trace_id is not None:
                        self._client.create_score(
                            trace_id=trace_id,
                            name=score_name,
                            value=score_val,
                        )

    def flush(self) -> None:
        """Fuerza el volcado de trazas pendientes en el cliente Langfuse."""
        if hasattr(self._client, "flush"):
            self._client.flush()


def build_eval_tracer(
    *,
    public_key: str | None = None,
    secret_key: str | None = None,
    host: str | None = None,
) -> EvalTracer:
    """Devuelve LangfuseEvalTracer si hay credenciales y librería, o NoOpEvalTracer."""
    resolved_pub = (public_key or os.environ.get("LANGFUSE_PUBLIC_KEY") or "").strip()
    resolved_sec = (secret_key or os.environ.get("LANGFUSE_SECRET_KEY") or "").strip()
    if not resolved_pub or not resolved_sec:
        return NoOpEvalTracer()
    try:
        return LangfuseEvalTracer(
            public_key=resolved_pub,
            secret_key=resolved_sec,
            host=host,
        )
    except ImportError:
        return NoOpEvalTracer()
