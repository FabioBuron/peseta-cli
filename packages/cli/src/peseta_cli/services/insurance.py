"""Orquestación de auditoría de pólizas de seguros para CLI, TUI y MCP."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from peseta_core.data import load_demo_profile
from peseta_core.insurance import (
    InsuranceAuditResult,
    InsuranceError,
    InsurancePolicyExtracted,
    PolicyLineOfBusiness,
    compare_insurance_policies,
    normalize_line_of_business,
    verify_policy_grounding,
)
from peseta_core.privacy import assert_no_pii

if TYPE_CHECKING:
    from peseta_cli.ai.privacy import LocalNerRedactor
    from peseta_cli.ai.providers import StructuredLlmClient
    from peseta_cli.storage.db import LocalDatabase


class InsuranceAuditBundle(BaseModel):
    """Paquete completo de auditoría de seguros con etiqueta para CLI y TUI."""

    result: InsuranceAuditResult
    scenario_label: str


def _run_demo_insurance_audit() -> InsuranceAuditBundle:
    """Ejecuta la auditoría de seguros 100% offline sobre demo.json."""
    demo = load_demo_profile()
    scenario = demo.insurance_demo
    if scenario is None:
        raise InsuranceError("demo.json no contiene el bloque insurance_demo.")

    current_report = verify_policy_grounding(scenario.current_policy, scenario.current_pages)
    quote_reports = [
        verify_policy_grounding(quote, pages)
        for quote, pages in zip(scenario.quotes, scenario.quote_pages, strict=True)
    ]
    all_verified = current_report.all_verified and all(rep.all_verified for rep in quote_reports)
    if not all_verified:
        raise InsuranceError("El escenario insurance_demo no supera la verificación de grounding.")

    assumptions = [
        f"Modo --demo 100% offline sobre escenario '{scenario.scenario_name}'.",
        f"Fecha de referencia demo: {scenario.reference_date.isoformat()} (ventana urgente).",
        "Preaviso legal calculado por meses naturales (art. 22 Ley 50/1980).",
        "Primas, franquicias, capitales y exclusiones con cita literal por página.",
    ]
    result = compare_insurance_policies(
        scenario.current_policy,
        scenario.quotes,
        reference_date=scenario.reference_date,
        source="demo.json",
        degraded_mode=False,
        data_freshness=datetime(
            scenario.reference_date.year,
            scenario.reference_date.month,
            scenario.reference_date.day,
            tzinfo=UTC,
        ),
        grounding_verified=all_verified,
        assumptions=assumptions,
    )
    assert_no_pii(result.model_dump_json(), context="insurance --demo output")
    return InsuranceAuditBundle(result=result, scenario_label=scenario.scenario_name)


def run_insurance_audit(
    *,
    demo: bool = False,
    current_pdf: Path | None = None,
    quote_pdfs: Sequence[Path] | None = None,
    line_of_business: str = "AUTO",
    provider: str | None = None,
    model: str | None = None,
    reference_date: date | None = None,
    db: LocalDatabase | None = None,
    llm_client: StructuredLlmClient | None = None,
    ner_redactor: LocalNerRedactor | None = None,
) -> InsuranceAuditBundle:
    """Audita póliza actual vs 1-3 presupuestos PDF con privacidad 2 capas y grounding."""
    if demo:
        return _run_demo_insurance_audit()

    if current_pdf is None:
        raise InsuranceError(
            "Debes indicar --demo o --current <poliza.pdf> junto con 1-3 --quote <presupuesto.pdf>."
        )
    quotes_list = list(quote_pdfs or ())
    if not quotes_list:
        raise InsuranceError("Debes indicar al menos 1 presupuesto mediante --quote <pdf>.")
    if len(quotes_list) > 3:
        raise InsuranceError("Se admiten como máximo 3 presupuestos (--quote) por auditoría.")

    from peseta_cli.ai.extractors import extract_policy_from_pdf
    from peseta_cli.ai.providers import resolve_llm_client
    from peseta_cli.storage.db import LocalDatabase

    normalized_line: PolicyLineOfBusiness = normalize_line_of_business(line_of_business)
    active_llm: StructuredLlmClient = llm_client or resolve_llm_client(
        provider=provider,
        model=model,
    )

    warnings: list[str] = []
    current_policy, _, curr_warnings = extract_policy_from_pdf(
        current_pdf,
        line_of_business=normalized_line,
        llm_client=active_llm,
        ner_redactor=ner_redactor,
    )
    warnings.extend(curr_warnings)

    extracted_quotes: list[InsurancePolicyExtracted] = []
    for quote_path in quotes_list:
        quote_policy, _, quote_warnings = extract_policy_from_pdf(
            quote_path,
            line_of_business=normalized_line,
            llm_client=active_llm,
            ner_redactor=ner_redactor,
        )
        extracted_quotes.append(quote_policy)
        warnings.extend(quote_warnings)

    assumptions = [
        f"Extracción PDF vía pypdfium2 + {active_llm.provider_name} tras redacción 2 capas.",
        "Preaviso legal calculado por meses naturales (art. 22 Ley 50/1980).",
        "Grounding literal verificado por página antes de comparar coberturas.",
    ]

    result = compare_insurance_policies(
        current_policy,
        extracted_quotes,
        reference_date=reference_date,
        source=f"pdf_ai:{active_llm.provider_name}",
        degraded_mode=False,
        data_freshness=datetime.now(UTC),
        grounding_verified=True,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )

    serialized = result.model_dump_json()
    assert_no_pii(serialized, context="insurance audit output")

    database = db or LocalDatabase()
    curr_pc = result.current_policy.particular_conditions
    database.save_policy_audit(
        line_of_business=result.line_of_business,
        insurer=curr_pc.insurer,
        annual_premium_eur=Decimal(curr_pc.annual_premium_eur.value),
        expiry_date=curr_pc.expiry_date.value,
        cancellation_deadline=result.legal_deadlines.policyholder_cancel_deadline,
        audit_json=serialized,
    )

    label = f"Auditoría {result.line_of_business} · {curr_pc.insurer}"
    return InsuranceAuditBundle(result=result, scenario_label=label)
