"""Extractores PDF -> Pydantic con redacción fail-closed y grounding obligatorio."""

import json
from collections.abc import Mapping
from pathlib import Path

from peseta_cli.ai.errors import AiPipelineError, GroundingValidationError
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import LocalNerRedactor, redact_pages_two_layer
from peseta_cli.ai.providers import StructuredLlmClient
from peseta_core.insurance.grounding import verify_invoice_pdf_grounding, verify_policy_grounding
from peseta_core.insurance.models import (
    GroundingReport,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    PolicyLineOfBusiness,
)
from peseta_core.privacy import assert_no_pii


def _format_pages_prompt(pages: Mapping[int, str], header: str) -> str:
    """Construye un prompt con numeración explícita de página para anclar citas literales."""
    blocks = [header]
    for page_num in sorted(pages):
        blocks.append(f"--- PÁGINA {page_num} ---\n{pages[page_num]}")
    return "\n\n".join(blocks)


def extract_policy_from_pages(
    pages: Mapping[int, str],
    *,
    line_of_business: PolicyLineOfBusiness,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[InsurancePolicyExtracted, GroundingReport, list[str]]:
    """Extrae una póliza estructurada desde páginas PDF ya extraídas con puerta fail-closed."""
    redacted_pages, redaction_warnings = redact_pages_two_layer(
        pages,
        allow_external_llm=not llm_client.is_local,
        ner_redactor=ner_redactor,
    )

    schema_json = json.dumps(InsurancePolicyExtracted.model_json_schema(), ensure_ascii=False)
    system_prompt = (
        "Eres un auditor experto de pólizas de seguros en España. "
        "Debes extraer Condiciones Particulares y Condiciones Generales para el ramo "
        f"{line_of_business}. "
        "REGLA ESTRICTA DE GROUNDING: todo importe, fecha, capital, franquicia, cobertura y "
        "exclusión debe incluir 'source_quote' COPIADO LITERALMENTE de la página 'page_number' "
        "indicada. No inventes datos ni reconstruyas cifras omitidas. "
        f"Respeta exactamente este JSON Schema:\n{schema_json}"
    )
    user_prompt = _format_pages_prompt(
        redacted_pages,
        f"Extrae los datos estructurados de la siguiente póliza (ramo={line_of_business}):",
    )
    assert_no_pii(user_prompt, context="prompt saliente de póliza PDF")

    extracted = llm_client.extract_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=InsurancePolicyExtracted,
    )

    if extracted.particular_conditions.line_of_business != line_of_business:
        raise AiPipelineError(
            f"La póliza extraída indica ramo '{extracted.particular_conditions.line_of_business}', "
            f"pero se solicitó '--line {line_of_business.lower()}'."
        )

    report = verify_policy_grounding(extracted, redacted_pages)
    if not report.all_verified:
        raise GroundingValidationError(report)

    assert_no_pii(extracted.model_dump_json(), context="salida estructurada de póliza")
    return extracted, report, redaction_warnings


def extract_policy_from_pdf(
    pdf_path: Path,
    *,
    line_of_business: PolicyLineOfBusiness,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[InsurancePolicyExtracted, GroundingReport, list[str]]:
    """Extrae texto de un PDF de póliza y ejecuta extracción + grounding fail-closed."""
    pages = extract_pdf_pages(pdf_path)
    return extract_policy_from_pages(
        pages,
        line_of_business=line_of_business,
        llm_client=llm_client,
        ner_redactor=ner_redactor,
    )


def extract_invoice_from_pages(
    pages: Mapping[int, str],
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[InvoicePdfExtracted, GroundingReport, list[str]]:
    """Extrae los campos 2.0TD de una factura eléctrica sin QR con grounding obligatorio."""
    redacted_pages, redaction_warnings = redact_pages_two_layer(
        pages,
        allow_external_llm=not llm_client.is_local,
        ner_redactor=ner_redactor,
    )

    schema_json = json.dumps(InvoicePdfExtracted.model_json_schema(), ensure_ascii=False)
    system_prompt = (
        "Eres un auditor de facturas eléctricas 2.0TD en España. "
        "Extrae fechas de facturación, potencias P1/P2 (kW), consumos P1/P2/P3 (kWh), importe "
        "total y alquiler de contador si consta. Cada campo exige 'source_quote' literal y "
        f"'page_number'. JSON Schema obligatorio:\n{schema_json}"
    )
    user_prompt = _format_pages_prompt(
        redacted_pages,
        "Extrae la estructura 2.0TD de la siguiente factura eléctrica PDF:",
    )
    assert_no_pii(user_prompt, context="prompt saliente de factura PDF")

    extracted = llm_client.extract_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=InvoicePdfExtracted,
    )

    report = verify_invoice_pdf_grounding(extracted, redacted_pages)
    if not report.all_verified:
        raise GroundingValidationError(report)

    assert_no_pii(extracted.model_dump_json(), context="salida estructurada de factura PDF")
    return extracted, report, redaction_warnings


def extract_invoice_from_pdf(
    pdf_path: Path,
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[InvoicePdfExtracted, GroundingReport, list[str]]:
    """Extrae una factura eléctrica 2.0TD desde PDF cuando no se dispone de QR CNMC."""
    pages = extract_pdf_pages(pdf_path)
    return extract_invoice_from_pages(
        pages,
        llm_client=llm_client,
        ner_redactor=ner_redactor,
    )
