"""Capacidades opcionales peseta[ai]: PDF, privacidad de 2 capas, LLM BYOK/Ollama y grounding."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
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
    from peseta_cli.ai.hybrid_extractor import (
        ExternalFallbackClient,
        HybridExtractionResult,
        HybridInvoiceExtractor,
        LocalSlmClient,
        OllamaLocalSlmClient,
        audit_local_extraction,
        detect_invoice_vertical,
        extract_deterministic_local,
        resolve_local_slm_config,
        validate_local_slm_url,
    )
    from peseta_cli.ai.image_shield import (
        DetectedCodeBox,
        ImageBoxDrawer,
        LocalCodeDetector,
        LocalOcrBackend,
        OcrWordBox,
        PillowBoxDrawer,
        PytesseractOcrBackend,
        VisualRegion,
        VisualShieldResult,
        detect_pii_visual_regions,
        is_cnmc_qr_payload,
        is_image_path,
        redact_image_fail_closed,
        sanitized_image_context,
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

_EXPORTS: dict[str, str] = {
    "AiExtraMissingError": "peseta_cli.ai.errors",
    "AiPipelineError": "peseta_cli.ai.errors",
    "GroundingValidationError": "peseta_cli.ai.errors",
    "LlmProviderError": "peseta_cli.ai.errors",
    "NerUnavailableError": "peseta_cli.ai.errors",
    "extract_invoice_from_pages": "peseta_cli.ai.extractors",
    "extract_invoice_from_pdf": "peseta_cli.ai.extractors",
    "extract_policy_from_pages": "peseta_cli.ai.extractors",
    "extract_policy_from_pdf": "peseta_cli.ai.extractors",
    "ExternalFallbackClient": "peseta_cli.ai.hybrid_extractor",
    "HybridExtractionResult": "peseta_cli.ai.hybrid_extractor",
    "HybridInvoiceExtractor": "peseta_cli.ai.hybrid_extractor",
    "LocalSlmClient": "peseta_cli.ai.hybrid_extractor",
    "OllamaLocalSlmClient": "peseta_cli.ai.hybrid_extractor",
    "audit_local_extraction": "peseta_cli.ai.hybrid_extractor",
    "detect_invoice_vertical": "peseta_cli.ai.hybrid_extractor",
    "extract_deterministic_local": "peseta_cli.ai.hybrid_extractor",
    "resolve_local_slm_config": "peseta_cli.ai.hybrid_extractor",
    "validate_local_slm_url": "peseta_cli.ai.hybrid_extractor",
    "DetectedCodeBox": "peseta_cli.ai.image_shield",
    "ImageBoxDrawer": "peseta_cli.ai.image_shield",
    "LocalCodeDetector": "peseta_cli.ai.image_shield",
    "LocalOcrBackend": "peseta_cli.ai.image_shield",
    "OcrWordBox": "peseta_cli.ai.image_shield",
    "PillowBoxDrawer": "peseta_cli.ai.image_shield",
    "PytesseractOcrBackend": "peseta_cli.ai.image_shield",
    "VisualRegion": "peseta_cli.ai.image_shield",
    "VisualShieldResult": "peseta_cli.ai.image_shield",
    "detect_pii_visual_regions": "peseta_cli.ai.image_shield",
    "is_cnmc_qr_payload": "peseta_cli.ai.image_shield",
    "is_image_path": "peseta_cli.ai.image_shield",
    "redact_image_fail_closed": "peseta_cli.ai.image_shield",
    "sanitized_image_context": "peseta_cli.ai.image_shield",
    "EvalTraceRecord": "peseta_cli.ai.observability",
    "EvalTracer": "peseta_cli.ai.observability",
    "LangfuseEvalTracer": "peseta_cli.ai.observability",
    "NoOpEvalTracer": "peseta_cli.ai.observability",
    "build_eval_tracer": "peseta_cli.ai.observability",
    "extract_pdf_pages": "peseta_cli.ai.pdf",
    "LocalNerRedactor": "peseta_cli.ai.privacy",
    "NerEntitySpan": "peseta_cli.ai.privacy",
    "NerEntityType": "peseta_cli.ai.privacy",
    "PresidioSpacyNerRedactor": "peseta_cli.ai.privacy",
    "TwoLayerRedactionResult": "peseta_cli.ai.privacy",
    "redact_document_two_layer": "peseta_cli.ai.privacy",
    "redact_pages_two_layer": "peseta_cli.ai.privacy",
    "HttpStructuredLlmClient": "peseta_cli.ai.providers",
    "LlmCallUsage": "peseta_cli.ai.providers",
    "LlmProviderName": "peseta_cli.ai.providers",
    "StructuredLlmClient": "peseta_cli.ai.providers",
    "normalize_provider_name": "peseta_cli.ai.providers",
    "resolve_llm_client": "peseta_cli.ai.providers",
}

__all__ = [
    "AiExtraMissingError",
    "AiPipelineError",
    "DetectedCodeBox",
    "EvalTraceRecord",
    "EvalTracer",
    "ExternalFallbackClient",
    "GroundingValidationError",
    "HttpStructuredLlmClient",
    "HybridExtractionResult",
    "HybridInvoiceExtractor",
    "ImageBoxDrawer",
    "LangfuseEvalTracer",
    "LlmCallUsage",
    "LlmProviderError",
    "LlmProviderName",
    "LocalCodeDetector",
    "LocalNerRedactor",
    "LocalOcrBackend",
    "LocalSlmClient",
    "NerEntitySpan",
    "NerEntityType",
    "NerUnavailableError",
    "NoOpEvalTracer",
    "OcrWordBox",
    "OllamaLocalSlmClient",
    "PillowBoxDrawer",
    "PresidioSpacyNerRedactor",
    "PytesseractOcrBackend",
    "StructuredLlmClient",
    "TwoLayerRedactionResult",
    "VisualRegion",
    "VisualShieldResult",
    "audit_local_extraction",
    "build_eval_tracer",
    "detect_invoice_vertical",
    "detect_pii_visual_regions",
    "extract_deterministic_local",
    "extract_invoice_from_pages",
    "extract_invoice_from_pdf",
    "extract_pdf_pages",
    "extract_policy_from_pages",
    "extract_policy_from_pdf",
    "is_cnmc_qr_payload",
    "is_image_path",
    "normalize_provider_name",
    "redact_document_two_layer",
    "redact_image_fail_closed",
    "redact_pages_two_layer",
    "resolve_llm_client",
    "resolve_local_slm_config",
    "sanitized_image_context",
    "validate_local_slm_url",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted([*globals().keys(), *__all__])
