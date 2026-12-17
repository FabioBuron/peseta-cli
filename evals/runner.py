"""Runner de evaluación para el Golden Dataset con las 4 puertas duras y trazas Langfuse."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from evals.schema import GoldenCaseSpec, GoldenDocumentType
from peseta_cli.ai.observability import EvalTracer, EvalTraceRecord, build_eval_tracer
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import LocalNerRedactor, redact_pages_two_layer
from peseta_cli.ai.providers import StructuredLlmClient, resolve_llm_client
from peseta_core.insurance.grounding import verify_invoice_pdf_grounding, verify_policy_grounding
from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import (
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
)
from peseta_core.privacy import PiiLeakError, assert_no_pii

DEFAULT_DATASET_DIR = Path(__file__).resolve().parent / "golden_dataset"

# Costes orientativos USD por millón de tokens (input, output) para reportes de Evals.
_PRICE_PER_1M_USD: tuple[tuple[str, tuple[float, float]], ...] = (
    ("ollama", (0.0, 0.0)),
    ("gpt-4o-mini", (0.15, 0.60)),
    ("gpt-4o", (2.50, 10.00)),
    ("claude-3-5-haiku", (0.80, 4.00)),
    ("claude-3-5-sonnet", (3.00, 15.00)),
    ("gemini-2.5-flash", (0.15, 0.60)),
    ("gemini-2.5-pro", (1.25, 10.00)),
)


class GateScores(BaseModel):
    """Puntuaciones de las 4 puertas obligatorias por documento evaluado."""

    numeric_exactness: float = Field(ge=0.0, le=1.0)
    date_exactness: float = Field(ge=0.0, le=1.0)
    grounding_rate: float = Field(ge=0.0, le=1.0)
    pii_zero_leak: float = Field(ge=0.0, le=1.0)

    @property
    def all_passed(self) -> bool:
        """True únicamente cuando las cuatro puertas duras alcanzan 1.0."""
        return (
            self.numeric_exactness == 1.0
            and self.date_exactness == 1.0
            and self.grounding_rate == 1.0
            and self.pii_zero_leak == 1.0
        )

    def as_dict(self) -> dict[str, float]:
        """Devuelve el diccionario de métricas esperado por Langfuse."""
        return {
            "numeric_exactness": self.numeric_exactness,
            "date_exactness": self.date_exactness,
            "grounding_rate": self.grounding_rate,
            "pii_zero_leak": self.pii_zero_leak,
        }


class EvalCaseResult(BaseModel):
    """Resultado completo de evaluar un documento del Golden Dataset."""

    case_id: str
    document_type: GoldenDocumentType
    provider: str
    model: str
    latency_ms: float
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float
    scores: GateScores
    failures: list[str] = Field(default_factory=list)


class EvalSuiteReport(BaseModel):
    """Informe agregado de ejecución sobre toda la suite Golden Dataset."""

    cases: list[EvalCaseResult]
    total_cases: int
    passed_cases: int
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
    total_estimated_cost_usd: float
    all_passed: bool
    pass_rates: dict[str, float]


def discover_golden_cases(dataset_dir: Path = DEFAULT_DATASET_DIR) -> list[GoldenCaseSpec]:
    """Descubre y valida todos los *.expected.json del Golden Dataset ordenados por ID."""
    expected_files = sorted(dataset_dir.glob("*.expected.json"))
    cases = [
        GoldenCaseSpec.model_validate_json(path.read_text(encoding="utf-8"))
        for path in expected_files
    ]
    return sorted(cases, key=lambda item: item.case_id)


def _split_provider_model(provider_name: str) -> tuple[str, str]:
    if ":" in provider_name:
        prov, mod = provider_name.split(":", maxsplit=1)
        return prov, mod
    return provider_name, "unknown"


def _estimate_cost_usd(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    if "ollama" in provider.lower():
        return 0.0
    lowered = model.lower()
    in_rate, out_rate = 0.25, 1.00
    for key, rates in _PRICE_PER_1M_USD:
        if key in lowered:
            in_rate, out_rate = rates
            break
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return round(cost, 6)


def _format_pages_prompt(pages: Mapping[int, str], header: str) -> str:
    blocks = [header]
    for page_num in sorted(pages):
        blocks.append(f"--- PÁGINA {page_num} ---\n{pages[page_num]}")
    return "\n\n".join(blocks)


def _build_prompts(case: GoldenCaseSpec, redacted_pages: Mapping[int, str]) -> tuple[str, str]:
    if case.document_type == "INSURANCE_POLICY":
        assert case.line_of_business is not None
        schema_json = json.dumps(InsurancePolicyExtracted.model_json_schema(), ensure_ascii=False)
        system_prompt = (
            "Eres un auditor experto de pólizas de seguros en España. "
            "Debes extraer Condiciones Particulares y Condiciones Generales para el ramo "
            f"{case.line_of_business}. "
            "REGLA ESTRICTA DE GROUNDING: todo importe, fecha, capital, franquicia, cobertura y "
            "exclusión debe incluir 'source_quote' COPIADO LITERALMENTE de la página "
            "'page_number' indicada. No inventes datos ni reconstruyas cifras omitidas. "
            f"Respeta exactamente este JSON Schema:\n{schema_json}"
        )
        user_prompt = _format_pages_prompt(
            redacted_pages,
            "Extrae los datos estructurados de la siguiente póliza "
            f"(ramo={case.line_of_business}):",
        )
        return system_prompt, user_prompt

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
    return system_prompt, user_prompt


def _find_pii_leaks(text: str, injected_pii: Mapping[str, list[str]], stage: str) -> list[str]:
    """Comprueba cero fugas de PII sin exponer jamás los valores secretos en errores."""
    leaks: list[str] = []
    try:
        assert_no_pii(text, context=stage)
    except PiiLeakError as exc:
        leaks.append(f"{stage}: {exc}")

    lowered_text = text.lower()
    for category, values in injected_pii.items():
        if any(val.strip() and val.strip().lower() in lowered_text for val in values):
            leaks.append(
                f"{stage}: entidad sembrada de categoría '{category}' presente en texto claro."
            )
    return leaks


def _check_policy_numeric(
    actual: InsurancePolicyExtracted,
    expected: InsurancePolicyExtracted,
) -> list[str]:
    failures: list[str] = []
    act_pc = actual.particular_conditions
    exp_pc = expected.particular_conditions

    if act_pc.annual_premium_eur.value != exp_pc.annual_premium_eur.value:
        failures.append(
            f"annual_premium_eur: esperado {exp_pc.annual_premium_eur.value}, "
            f"obtenido {act_pc.annual_premium_eur.value}"
        )

    exp_ded = exp_pc.general_deductible_eur.value if exp_pc.general_deductible_eur else None
    act_ded = act_pc.general_deductible_eur.value if act_pc.general_deductible_eur else None
    if act_ded != exp_ded:
        failures.append(f"general_deductible_eur: esperado {exp_ded}, obtenido {act_ded}")

    for key, exp_cap in exp_pc.insured_capitals.items():
        act_cap = act_pc.insured_capitals.get(key)
        if act_cap is None:
            failures.append(f"insured_capitals.{key}: ausente")
        elif act_cap.value != exp_cap.value:
            failures.append(
                f"insured_capitals.{key}: esperado {exp_cap.value}, obtenido {act_cap.value}"
            )

    act_covs = {cov.coverage_key: cov for cov in act_pc.coverages}
    for exp_cov in exp_pc.coverages:
        act_cov = act_covs.get(exp_cov.coverage_key)
        if act_cov is None:
            failures.append(f"coverage '{exp_cov.coverage_key}': ausente")
            continue
        if act_cov.included != exp_cov.included:
            failures.append(
                f"coverage '{exp_cov.coverage_key}.included': "
                f"esperado {exp_cov.included}, obtenido {act_cov.included}"
            )
        if exp_cov.insured_capital_eur is not None:
            act_cov_cap = act_cov.insured_capital_eur.value if act_cov.insured_capital_eur else None
            if act_cov_cap != exp_cov.insured_capital_eur.value:
                failures.append(
                    f"coverage '{exp_cov.coverage_key}.insured_capital_eur': "
                    f"esperado {exp_cov.insured_capital_eur.value}, obtenido {act_cov_cap}"
                )
        if exp_cov.deductible_eur is not None:
            act_cov_ded = act_cov.deductible_eur.value if act_cov.deductible_eur else None
            if act_cov_ded != exp_cov.deductible_eur.value:
                failures.append(
                    f"coverage '{exp_cov.coverage_key}.deductible_eur': "
                    f"esperado {exp_cov.deductible_eur.value}, obtenido {act_cov_ded}"
                )

    return failures


def _check_policy_dates(
    actual: InsurancePolicyExtracted,
    case: GoldenCaseSpec,
) -> list[str]:
    assert case.expected_policy is not None
    assert case.expected_legal_deadlines is not None
    failures: list[str] = []
    act_pc = actual.particular_conditions
    exp_pc = case.expected_policy.particular_conditions

    if act_pc.expiry_date.value != exp_pc.expiry_date.value:
        failures.append(
            f"expiry_date: esperado {exp_pc.expiry_date.value}, obtenido {act_pc.expiry_date.value}"
        )
    if exp_pc.start_date is not None:
        act_start = act_pc.start_date.value if act_pc.start_date else None
        if act_start != exp_pc.start_date.value:
            failures.append(f"start_date: esperado {exp_pc.start_date.value}, obtenido {act_start}")

    computed_deadlines = calculate_legal_deadlines(
        act_pc.expiry_date.value,
        reference_date=case.reference_date,
    )
    exp_dl = case.expected_legal_deadlines
    if computed_deadlines.policyholder_cancel_deadline != exp_dl.policyholder_cancel_deadline:
        failures.append(
            f"policyholder_cancel_deadline: esperado {exp_dl.policyholder_cancel_deadline}, "
            f"obtenido {computed_deadlines.policyholder_cancel_deadline}"
        )
    if computed_deadlines.insurer_notice_deadline != exp_dl.insurer_notice_deadline:
        failures.append(
            f"insurer_notice_deadline: esperado {exp_dl.insurer_notice_deadline}, "
            f"obtenido {computed_deadlines.insurer_notice_deadline}"
        )
    if computed_deadlines.status != exp_dl.status:
        failures.append(
            f"legal_deadlines.status: esperado {exp_dl.status}, "
            f"obtenido {computed_deadlines.status}"
        )

    return failures


def _check_invoice_numeric(
    actual: InvoicePdfExtracted,
    expected: InvoicePdfExtracted,
) -> list[str]:
    failures: list[str] = []
    numeric_fields: tuple[tuple[str, Decimal, Decimal], ...] = (
        (
            "contracted_power_p1_kw",
            actual.contracted_power_p1_kw.value,
            expected.contracted_power_p1_kw.value,
        ),
        (
            "contracted_power_p2_kw",
            actual.contracted_power_p2_kw.value,
            expected.contracted_power_p2_kw.value,
        ),
        (
            "consumption_p1_kwh",
            actual.consumption_p1_kwh.value,
            expected.consumption_p1_kwh.value,
        ),
        (
            "consumption_p2_kwh",
            actual.consumption_p2_kwh.value,
            expected.consumption_p2_kwh.value,
        ),
        (
            "consumption_p3_kwh",
            actual.consumption_p3_kwh.value,
            expected.consumption_p3_kwh.value,
        ),
        ("billed_total_eur", actual.billed_total_eur.value, expected.billed_total_eur.value),
    )
    for field_name, act_val, exp_val in numeric_fields:
        if act_val != exp_val:
            failures.append(f"{field_name}: esperado {exp_val}, obtenido {act_val}")

    exp_rental = expected.meter_rental_eur.value if expected.meter_rental_eur else None
    act_rental = actual.meter_rental_eur.value if actual.meter_rental_eur else None
    if act_rental != exp_rental:
        failures.append(f"meter_rental_eur: esperado {exp_rental}, obtenido {act_rental}")

    if actual.bono_social_active != expected.bono_social_active:
        failures.append(
            f"bono_social_active: esperado {expected.bono_social_active}, "
            f"obtenido {actual.bono_social_active}"
        )

    return failures


def _check_invoice_dates(
    actual: InvoicePdfExtracted,
    expected: InvoicePdfExtracted,
) -> list[str]:
    failures: list[str] = []
    if actual.start_date.value != expected.start_date.value:
        failures.append(
            f"start_date: esperado {expected.start_date.value}, obtenido {actual.start_date.value}"
        )
    if actual.end_date.value != expected.end_date.value:
        failures.append(
            f"end_date: esperado {expected.end_date.value}, obtenido {actual.end_date.value}"
        )
    return failures


def evaluate_golden_case(
    case: GoldenCaseSpec,
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
    tracer: EvalTracer | None = None,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
) -> EvalCaseResult:
    """Evalúa un PDF del Golden Dataset contra las 4 puertas duras y registra traza."""
    provider, model = _split_provider_model(llm_client.provider_name)
    pages = extract_pdf_pages(dataset_dir / case.pdf_filename)
    redacted_pages, _ = redact_pages_two_layer(
        pages,
        allow_external_llm=not llm_client.is_local,
        ner_redactor=ner_redactor,
    )
    system_prompt, user_prompt = _build_prompts(case, redacted_pages)

    failures: list[str] = []
    outbound_leaks = _find_pii_leaks(user_prompt, case.injected_pii, "outbound_payload")
    failures.extend(outbound_leaks)

    # Si hubo fuga en el payload saliente hacia LLM externo, nunca transmitimos el prompt.
    if outbound_leaks and not llm_client.is_local:
        scores = GateScores(
            numeric_exactness=0.0,
            date_exactness=0.0,
            grounding_rate=0.0,
            pii_zero_leak=0.0,
        )
        res = EvalCaseResult(
            case_id=case.case_id,
            document_type=case.document_type,
            provider=provider,
            model=model,
            latency_ms=0.0,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=0.0,
            scores=scores,
            failures=failures,
        )
        if tracer is not None:
            tracer.record_trace(
                EvalTraceRecord(
                    document_id=case.case_id,
                    provider=provider,
                    model=model,
                    latency_ms=0.0,
                    estimated_cost_usd=0.0,
                    input_tokens=0,
                    output_tokens=0,
                    scores=scores.as_dict(),
                    metadata={"document_type": case.document_type, "blocked_outbound": True},
                )
            )
        return res

    t0 = time.perf_counter()
    if case.document_type == "INSURANCE_POLICY":
        assert case.expected_policy is not None
        extracted: InsurancePolicyExtracted | InvoicePdfExtracted = llm_client.extract_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=InsurancePolicyExtracted,
        )
    else:
        assert case.expected_invoice is not None
        extracted = llm_client.extract_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=InvoicePdfExtracted,
        )
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    output_json = extracted.model_dump_json()
    usage: Any = getattr(llm_client, "last_usage", None)
    if usage is not None and (usage.input_tokens > 0 or usage.output_tokens > 0):
        input_tokens = int(usage.input_tokens)
        output_tokens = int(usage.output_tokens)
    else:
        input_tokens = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        output_tokens = max(1, len(output_json) // 4)
    cost_usd = _estimate_cost_usd(provider, model, input_tokens, output_tokens)

    output_leaks = _find_pii_leaks(output_json, case.injected_pii, "structured_output")
    failures.extend(output_leaks)
    pii_score = 1.0 if not outbound_leaks and not output_leaks else 0.0

    if isinstance(extracted, InsurancePolicyExtracted):
        assert case.expected_policy is not None
        numeric_failures = _check_policy_numeric(extracted, case.expected_policy)
        date_failures = _check_policy_dates(extracted, case)
        grounding_report = verify_policy_grounding(extracted, redacted_pages)
    else:
        assert case.expected_invoice is not None
        numeric_failures = _check_invoice_numeric(extracted, case.expected_invoice)
        date_failures = _check_invoice_dates(extracted, case.expected_invoice)
        grounding_report = verify_invoice_pdf_grounding(extracted, redacted_pages)

    failures.extend(numeric_failures)
    failures.extend(date_failures)
    if not grounding_report.all_verified:
        for item in grounding_report.failed_items:
            failures.append(f"grounding {item.field_path} (pág. {item.page_number}): {item.reason}")

    numeric_score = 1.0 if not numeric_failures else 0.0
    date_score = 1.0 if not date_failures else 0.0
    grounding_score = (
        1.0
        if grounding_report.total_checked > 0 and grounding_report.all_verified
        else (
            round(grounding_report.verified_count / grounding_report.total_checked, 4)
            if grounding_report.total_checked > 0
            else 0.0
        )
    )

    scores = GateScores(
        numeric_exactness=numeric_score,
        date_exactness=date_score,
        grounding_rate=grounding_score,
        pii_zero_leak=pii_score,
    )

    if tracer is not None:
        tracer.record_trace(
            EvalTraceRecord(
                document_id=case.case_id,
                provider=provider,
                model=model,
                latency_ms=latency_ms,
                estimated_cost_usd=cost_usd,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                scores=scores.as_dict(),
                metadata={
                    "document_type": case.document_type,
                    "all_passed": scores.all_passed,
                },
            )
        )

    return EvalCaseResult(
        case_id=case.case_id,
        document_type=case.document_type,
        provider=provider,
        model=model,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=cost_usd,
        scores=scores,
        failures=failures,
    )


def evaluate_golden_suite(
    *,
    llm_client: StructuredLlmClient,
    ner_redactor: LocalNerRedactor | None = None,
    tracer: EvalTracer | None = None,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
) -> EvalSuiteReport:
    """Ejecuta todos los casos del Golden Dataset y calcula métricas agregadas."""
    cases = discover_golden_cases(dataset_dir)
    results = [
        evaluate_golden_case(
            case,
            llm_client=llm_client,
            ner_redactor=ner_redactor,
            tracer=tracer,
            dataset_dir=dataset_dir,
        )
        for case in cases
    ]
    if tracer is not None:
        tracer.flush()

    total = len(results)
    passed = sum(1 for item in results if item.scores.all_passed)
    pass_rates = {
        "numeric_exactness": (
            sum(item.scores.numeric_exactness for item in results) / total if total else 0.0
        ),
        "date_exactness": (
            sum(item.scores.date_exactness for item in results) / total if total else 0.0
        ),
        "grounding_rate": (
            sum(1.0 if item.scores.grounding_rate == 1.0 else 0.0 for item in results) / total
            if total
            else 0.0
        ),
        "pii_zero_leak": (
            sum(item.scores.pii_zero_leak for item in results) / total if total else 0.0
        ),
    }

    return EvalSuiteReport(
        cases=results,
        total_cases=total,
        passed_cases=passed,
        total_latency_ms=round(sum(item.latency_ms for item in results), 2),
        total_input_tokens=sum(item.input_tokens for item in results),
        total_output_tokens=sum(item.output_tokens for item in results),
        total_estimated_cost_usd=round(sum(item.estimated_cost_usd for item in results), 6),
        all_passed=(total > 0 and passed == total),
        pass_rates=pass_rates,
    )


def format_eval_report(report: EvalSuiteReport) -> str:
    """Formatea un resumen legible de pass-rates, latencia y coste estimado."""
    lines = [
        f"Evals Golden Dataset: {report.passed_cases}/{report.total_cases} aprobados",
        f"Latencia total: {report.total_latency_ms:.1f} ms · "
        f"Tokens (in/out): {report.total_input_tokens}/{report.total_output_tokens} · "
        f"Coste estimado: ${report.total_estimated_cost_usd:.6f}",
        "Pass rates por puerta:",
        *(f"  - {gate}: {rate * 100:.1f}%" for gate, rate in report.pass_rates.items()),
    ]
    for item in report.cases:
        status = "PASS" if item.scores.all_passed else "FAIL"
        lines.append(
            f"  [{status}] {item.case_id} ({item.latency_ms:.1f} ms, "
            f"num={item.scores.numeric_exactness:.2f}, date={item.scores.date_exactness:.2f}, "
            f"ground={item.scores.grounding_rate:.2f}, pii={item.scores.pii_zero_leak:.2f})"
        )
        for failure in item.failures:
            lines.append(f"      * {failure}")
    return "\n".join(lines)


def main() -> None:
    """Ejecuta la suite real configurada por PESETA_EVAL_PROVIDER / PESETA_EVAL_MODEL."""
    provider = os.environ.get("PESETA_EVAL_PROVIDER") or None
    model = os.environ.get("PESETA_EVAL_MODEL") or None
    llm_client = resolve_llm_client(provider=provider, model=model)
    tracer = build_eval_tracer()
    report = evaluate_golden_suite(llm_client=llm_client, tracer=tracer)
    print(format_eval_report(report))
    if not report.all_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
