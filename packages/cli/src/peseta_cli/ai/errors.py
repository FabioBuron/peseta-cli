"""Excepciones tipadas del pipeline opcional peseta[ai]."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from peseta_core.insurance.models import GroundingReport


class AiPipelineError(RuntimeError):
    """Error base para extracción PDF, redacción NER y llamadas LLM."""


class AiExtraMissingError(AiPipelineError):
    """Se lanza cuando falta alguna dependencia del extra opcional peseta[ai]."""

    def __init__(self, detail: str = "") -> None:
        base = (
            "Esta función requiere el extra opcional peseta[ai]. "
            'Instálalo con: uv tool install "peseta[ai]" '
            'o uv pip install "peseta[ai]".'
        )
        message = f"{base} Detalle: {detail}" if detail else base
        super().__init__(message)


class NerUnavailableError(AiPipelineError):
    """Se lanza en modo fail-closed si falta NER local antes de llamar a un LLM externo."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            "Bloqueo de privacidad fail-closed: se requiere NER local español operativo para "
            "ofuscar nombres y direcciones antes de enviar texto a un LLM externo. "
            f"Motivo: {reason}. Instala peseta[ai] + modelo spaCy español "
            "('python -m spacy download es_core_news_md') o usa '--provider ollama' en local."
        )


class GroundingValidationError(AiPipelineError):
    """Se lanza cuando el verificador determinista rechaza citas inventadas o de otra página."""

    def __init__(self, report: GroundingReport) -> None:
        self.report = report
        failed_summary = ", ".join(
            f"{item.field_path} (pág. {item.page_number})" for item in report.failed_items[:5]
        )
        super().__init__(
            f"Verificación determinista de grounding fallida en {report.failed_count} campo(s): "
            f"{failed_summary}."
        )


class LlmProviderError(AiPipelineError):
    """Error de configuración, transporte o respuesta inválida del proveedor LLM."""
