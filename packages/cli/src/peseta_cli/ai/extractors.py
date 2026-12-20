"""Extractores PDF -> Pydantic con redacción fail-closed y grounding obligatorio."""

import json
import unicodedata
from collections.abc import Mapping
from pathlib import Path

from peseta_cli.ai.errors import AiPipelineError, GroundingValidationError
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import LocalNerRedactor, redact_pages_two_layer
from peseta_cli.ai.providers import StructuredLlmClient
from peseta_core.insurance.grounding import (
    verify_gas_invoice_pdf_grounding,
    verify_invoice_pdf_grounding,
    verify_policy_grounding,
)
from peseta_core.insurance.models import (
    CoverageItem,
    GasInvoicePdfExtracted,
    GroundingReport,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    PolicyLineOfBusiness,
)
from peseta_core.privacy import assert_no_pii

_LINE_TAXONOMY_GUIDANCE: dict[PolicyLineOfBusiness, str] = {
    "AUTO": (
        "Claves canónicas (snake_case ASCII español, sin tildes ni 'ñ'):\n"
        "- insured_capitals: 'responsabilidad_civil_voluntaria', 'accidentes_conductor'.\n"
        "- coverages (coverage_key): 'danos_propios', 'lunas', 'asistencia_carretera' "
        "(puedes añadir otras coberturas adicionales con clave descriptiva ASCII)."
    ),
    "HOME": (
        "Claves canónicas (snake_case ASCII español, sin tildes ni 'ñ'):\n"
        "- insured_capitals: 'continente', 'contenido', 'responsabilidad_civil_familiar'.\n"
        "- coverages (coverage_key): 'danos_agua' "
        "(puedes añadir otras coberturas adicionales con clave descriptiva ASCII)."
    ),
    "HEALTH": (
        "Claves canónicas (snake_case ASCII español, sin tildes ni 'ñ'):\n"
        "- insured_capitals: 'urgencias_extranjero'.\n"
        "- coverages (coverage_key): 'consultas_copago', 'hospitalizacion' "
        "(puedes añadir otras coberturas adicionales con clave descriptiva ASCII)."
    ),
}


def normalize_insurance_key(raw: str) -> str:
    """Normaliza una clave de cobertura/capital a snake_case ASCII sin diacríticos."""
    decomposed = unicodedata.normalize("NFKD", raw.strip().lower())
    ascii_chars = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    tokens = "".join(ch if ch.isalnum() else " " for ch in ascii_chars).split()
    return "_".join(tokens)


def normalize_extracted_policy_keys(
    policy: InsurancePolicyExtracted,
) -> InsurancePolicyExtracted:
    """Normaliza claves de capitales y coberturas a snake_case ASCII sin alterar citas."""
    pc = policy.particular_conditions
    norm_capitals = {(normalize_insurance_key(k) or k): v for k, v in pc.insured_capitals.items()}
    norm_coverages = [
        CoverageItem(
            coverage_key=normalize_insurance_key(cov.coverage_key) or cov.coverage_key,
            name=cov.name,
            included=cov.included,
            insured_capital_eur=cov.insured_capital_eur,
            deductible_eur=cov.deductible_eur,
            limit_notes=cov.limit_notes,
            source_quote=cov.source_quote,
            page_number=cov.page_number,
        )
        for cov in pc.coverages
    ]
    new_pc = pc.model_copy(
        update={
            "insured_capitals": norm_capitals,
            "coverages": norm_coverages,
        }
    )
    return policy.model_copy(update={"particular_conditions": new_pc})


def _format_pages_prompt(pages: Mapping[int, str], header: str) -> str:
    """Construye un prompt con numeración explícita de página para anclar citas literales."""
    blocks = [header]
    for page_num in sorted(pages):
        blocks.append(f"--- PÁGINA {page_num} ---\n{pages[page_num]}")
    return "\n\n".join(blocks)


def build_policy_extraction_prompts(
    redacted_pages: Mapping[int, str],
    *,
    line_of_business: PolicyLineOfBusiness,
) -> tuple[str, str]:
    """Construye prompts canónicos de extracción de pólizas compartidos entre CLI y Evals."""
    schema_json = json.dumps(InsurancePolicyExtracted.model_json_schema(), ensure_ascii=False)
    taxonomy = _LINE_TAXONOMY_GUIDANCE[line_of_business]
    system_prompt = (
        "Eres un auditor experto de pólizas de seguros en España. "
        "Debes extraer Condiciones Particulares y Condiciones Generales para el ramo "
        f"{line_of_business}.\n"
        f"{taxonomy}\n"
        "REGLAS ESTRICTAS:\n"
        "1. Usa exactamente las claves canónicas indicadas arriba cuando la garantía exista "
        "en la póliza (nunca traduzcas las claves al inglés ni añadas tildes o 'ñ').\n"
        "2. Incluye en 'coverages' TODAS las coberturas declaradas en Condiciones Particulares: "
        "si una cobertura indica explícitamente un capital o límite económico propio, rellena "
        "su 'insured_capital_eur'; si menciona una franquicia numérica explícita (incluido "
        "'0,00 €' o 'sin franquicia (0,00 €)'), rellena 'deductible_eur' con ese importe "
        "(usa null únicamente cuando el documento no mencione ninguna cifra).\n"
        "3. GROUNDING OBLIGATORIO: todo importe, fecha, capital, franquicia, cobertura y "
        "exclusión debe incluir 'source_quote' COPIADO LITERALMENTE de la página 'page_number' "
        "indicada (los campos de texto simple como insurer, product_name o policy_label son str "
        "planos, no objetos con value/source_quote). Usa punto decimal JSON estándar en 'value' "
        "(ej. '612.40') manteniendo el texto exacto original en 'source_quote'.\n"
        f"Respeta exactamente este JSON Schema:\n{schema_json}"
    )
    user_prompt = _format_pages_prompt(
        redacted_pages,
        f"Extrae los datos estructurados de la siguiente póliza (ramo={line_of_business}):",
    )
    return system_prompt, user_prompt


def build_invoice_extraction_prompts(
    redacted_pages: Mapping[int, str],
) -> tuple[str, str]:
    """Construye prompts canónicos de facturas 2.0TD compartidos entre CLI y Evals."""
    schema_json = json.dumps(InvoicePdfExtracted.model_json_schema(), ensure_ascii=False)
    system_prompt = (
        "Eres un auditor de facturas eléctricas 2.0TD en España. "
        "Extrae fechas de facturación, potencias P1/P2 (kW), consumos P1/P2/P3 (kWh), importe "
        "total y alquiler de contador si consta.\n"
        "REGLAS ESTRICTAS:\n"
        "1. 'bono_social_active' es true ÚNICAMENTE si el cliente recibe descuento de consumidor "
        "vulnerable/severo; la línea obligatoria de 'financiación del bono social' sin descuento "
        "al titular implica 'bono_social_active: false'.\n"
        "2. Cada campo con cita exige 'source_quote' COPIADO LITERALMENTE de 'page_number'.\n"
        "3. Usa punto decimal JSON estándar en los campos 'value' (ej. '4.60'), manteniendo el "
        "texto original exacto en 'source_quote'.\n"
        f"JSON Schema obligatorio:\n{schema_json}"
    )
    user_prompt = _format_pages_prompt(
        redacted_pages,
        "Extrae la estructura 2.0TD de la siguiente factura eléctrica PDF:",
    )
    return system_prompt, user_prompt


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

    system_prompt, user_prompt = build_policy_extraction_prompts(
        redacted_pages,
        line_of_business=line_of_business,
    )
    assert_no_pii(user_prompt, context="prompt saliente de póliza PDF")

    raw_extracted = llm_client.extract_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=InsurancePolicyExtracted,
    )
    extracted = normalize_extracted_policy_keys(raw_extracted)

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

    system_prompt, user_prompt = build_invoice_extraction_prompts(redacted_pages)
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


def build_gas_invoice_extraction_prompts(
    redacted_pages: Mapping[int, str],
) -> tuple[str, str]:
    """Construye prompts de facturas de Gas Natural PDF sin QR para extracción con grounding."""
    schema_json = json.dumps(GasInvoicePdfExtracted.model_json_schema(), ensure_ascii=False)
    system_prompt = (
        "Eres un auditor de facturas de gas natural en España. "
        "Extrae fechas de facturación, consumo facturado en kWh, peaje (RL1/RL2/RL3), "
        "código postal, alquiler de contador e importe total si constan.\n"
        "REGLAS ESTRICTAS:\n"
        "1. Cada campo con cita exige 'source_quote' COPIADO LITERALMENTE de 'page_number'.\n"
        "2. Usa punto decimal JSON estándar en 'value' manteniendo el texto original en "
        "'source_quote'.\n"
        f"JSON Schema obligatorio:\n{schema_json}"
    )
    user_prompt = _format_pages_prompt(
        redacted_pages,
        "Extrae los datos de facturación de la siguiente factura PDF de gas natural:",
    )
    return system_prompt, user_prompt


def extract_gas_invoice_from_pages(
    pages: Mapping[int, str],
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[GasInvoicePdfExtracted, GroundingReport, list[str]]:
    """Extrae datos de factura de gas natural sin QR con redacción PII 2 capas y grounding."""
    redacted_pages, redaction_warnings = redact_pages_two_layer(
        pages,
        allow_external_llm=not llm_client.is_local,
        ner_redactor=ner_redactor,
    )

    system_prompt, user_prompt = build_gas_invoice_extraction_prompts(redacted_pages)
    assert_no_pii(user_prompt, context="prompt saliente de factura gas PDF")

    extracted = llm_client.extract_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_model=GasInvoicePdfExtracted,
    )

    report = verify_gas_invoice_pdf_grounding(extracted, redacted_pages)
    if not report.all_verified:
        raise GroundingValidationError(report)

    assert_no_pii(extracted.model_dump_json(), context="salida estructurada de factura gas PDF")
    return extracted, report, redaction_warnings


def extract_gas_invoice_from_pdf(
    pdf_path: Path,
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[GasInvoicePdfExtracted, GroundingReport, list[str]]:
    """Extrae una factura de gas natural desde PDF con pipeline peseta[ai] fail-closed."""
    pages = extract_pdf_pages(pdf_path)
    return extract_gas_invoice_from_pages(
        pages,
        llm_client=llm_client,
        ner_redactor=ner_redactor,
    )
