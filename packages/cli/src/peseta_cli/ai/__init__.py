"""Capacidades opcionales peseta[ai]: PDF, privacidad de 2 capas, LLM BYOK/Ollama y grounding."""

from peseta_cli.ai.errors import (
    AiExtraMissingError,
    AiPipelineError,
    GroundingValidationError,
    LlmProviderError,
    NerUnavailableError,
)
from peseta_cli.ai.extractors import (
    extract_invoice_from_pages,
    extract_invoice_from_pdf,
    extract_policy_from_pages,
    extract_policy_from_pdf,
)
from peseta_cli.ai.observability import (
    EvalTracer,
    EvalTraceRecord,
    LangfuseEvalTracer,
    NoOpEvalTracer,
    build_eval_tracer,
)
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import (
    LocalNerRedactor,
    NerEntitySpan,
    NerEntityType,
    PresidioSpacyNerRedactor,
    TwoLayerRedactionResult,
    redact_document_two_layer,
    redact_pages_two_layer,
)
from peseta_cli.ai.providers import (
    HttpStructuredLlmClient,
    LlmCallUsage,
    LlmProviderName,
    StructuredLlmClient,
    normalize_provider_name,
    resolve_llm_client,
)

__all__ = [
    "AiExtraMissingError",
    "AiPipelineError",
    "EvalTraceRecord",
    "EvalTracer",
    "GroundingValidationError",
    "HttpStructuredLlmClient",
    "LangfuseEvalTracer",
    "LlmCallUsage",
    "LlmProviderError",
    "LlmProviderName",
    "LocalNerRedactor",
    "NerEntitySpan",
    "NerEntityType",
    "NerUnavailableError",
    "NoOpEvalTracer",
    "PresidioSpacyNerRedactor",
    "StructuredLlmClient",
    "TwoLayerRedactionResult",
    "build_eval_tracer",
    "extract_invoice_from_pages",
    "extract_invoice_from_pdf",
    "extract_pdf_pages",
    "extract_policy_from_pages",
    "extract_policy_from_pdf",
    "normalize_provider_name",
    "redact_document_two_layer",
    "redact_pages_two_layer",
    "resolve_llm_client",
]
