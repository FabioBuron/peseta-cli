"""Meta-tests offline (0 EUR) para Golden Dataset, 4 puertas duras y Langfuse."""

from __future__ import annotations

import re
import sys
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
from typing import Any, TypeVar

import pytest
from evals.runner import (
    DEFAULT_DATASET_DIR,
    discover_golden_cases,
    evaluate_golden_case,
    evaluate_golden_suite,
    format_eval_report,
)
from evals.schema import GoldenCaseSpec
from pydantic import BaseModel

from peseta_cli.ai.observability import (
    REQUIRED_EVAL_SCORES,
    EvalTraceRecord,
    LangfuseEvalTracer,
    NoOpEvalTracer,
    build_eval_tracer,
)
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import NerEntitySpan
from peseta_core.insurance.models import (
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
)
from peseta_core.privacy import PiiLeakError
from peseta_core.privacy.validators import (
    is_valid_cif,
    is_valid_cups,
    is_valid_dni_nie,
    is_valid_spanish_iban,
    is_valid_spanish_plate,
)

pytestmark = pytest.mark.unit

ModelT = TypeVar("ModelT", bound=BaseModel)


class _GoldenNerRedactor:
    """Detector NER determinista para validar localmente los 6 PDFs del Golden Dataset."""

    def __init__(self, cases: list[GoldenCaseSpec], *, enabled: bool = True) -> None:
        self._enabled = enabled
        self._persons = sorted(
            {val for case in cases for val in case.injected_pii.get("person_name", [])},
            key=len,
            reverse=True,
        )
        self._addresses = sorted(
            {val for case in cases for val in case.injected_pii.get("address", [])},
            key=len,
            reverse=True,
        )

    def is_available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    def detect_entities(self, text: str) -> list[NerEntitySpan]:
        if not self._enabled:
            return []
        spans: list[NerEntitySpan] = []
        for kind, values in (("PERSONA", self._persons), ("DIRECCION", self._addresses)):
            for raw_val in values:
                for match in re.finditer(re.escape(raw_val), text):
                    spans.append(
                        NerEntitySpan(
                            entity_type=kind,  # type: ignore[arg-type]
                            start=match.start(),
                            end=match.end(),
                        )
                    )
        return spans


class _GoldenFakeLlmClient:
    """Cliente LLM simulado que devuelve respuestas configuradas por caso sin llamadas reales."""

    def __init__(
        self,
        responses_by_id: dict[str, BaseModel],
        *,
        is_local: bool = False,
    ) -> None:
        self._responses = responses_by_id
        self._is_local = is_local
        self.calls: list[str] = []

    @property
    def provider_name(self) -> str:
        return "fake-openai:gpt-4o-mini"

    @property
    def is_local(self) -> bool:
        return self._is_local

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ModelT],
    ) -> ModelT:
        for case_id, payload in self._responses.items():
            # Identifica el caso por su marcador único presente en los textos extraídos.
            if case_id == "01_auto_standard" and "POL-AUTO-2026-001" in user_prompt:
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())
            if case_id == "02_auto_hidden_trap" and "PRE-AUTO-2026-002" in user_prompt:
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())
            if case_id == "03_home_leap_year" and "POL-HOG-2028-003" in user_prompt:
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())
            if case_id == "04_health_copay" and "POL-SAL-2026-004" in user_prompt:
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())
            if case_id == "05_electricity_invoice_no_qr_20td" and "FAC-LUZ-2025-005" in user_prompt:
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())
            if (
                case_id == "06_electricity_invoice_no_qr_bono_social"
                and "FAC-BS-2025-006" in user_prompt
            ):
                self.calls.append(case_id)
                return response_model.model_validate(payload.model_dump())

        assert len(self._responses) == 1
        only_id, only_payload = next(iter(self._responses.items()))
        self.calls.append(only_id)
        return response_model.model_validate(only_payload.model_dump())


def _expected_response_map(cases: list[GoldenCaseSpec]) -> dict[str, BaseModel]:
    mapping: dict[str, BaseModel] = {}
    for case in cases:
        if case.expected_policy is not None:
            mapping[case.case_id] = case.expected_policy
        elif case.expected_invoice is not None:
            mapping[case.case_id] = case.expected_invoice
    return mapping


def test_golden_pdfs_exist_extract_clean_utf8_and_have_valid_pii_checksums() -> None:
    """Los 6 PDFs del Golden Dataset existen, conservan UTF-8/€ y tienen PII sintética válida."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)
    assert len(cases) == 6

    for case in cases:
        pdf_path = DEFAULT_DATASET_DIR / case.pdf_filename
        assert pdf_path.is_file(), f"Falta {pdf_path}"
        pages = extract_pdf_pages(pdf_path)
        assert len(pages) >= 2

        joined = "\n".join(pages.values())
        assert "\ufffd" not in joined
        for char in ("á", "é", "í", "ó", "ú", "ñ", "€"):
            assert char in joined or char.upper() in joined

        for dni in case.injected_pii.get("dni_nie", []):
            assert is_valid_dni_nie(dni)
        for cif in case.injected_pii.get("cif", []):
            assert is_valid_cif(cif)
        for iban in case.injected_pii.get("iban", []):
            assert is_valid_spanish_iban(iban)
        for cups in case.injected_pii.get("cups", []):
            assert is_valid_cups(cups)
        for plate in case.injected_pii.get("plate", []):
            assert is_valid_spanish_plate(plate)


def test_eval_harness_passes_all_four_gates_on_all_six_real_pdfs() -> None:
    """El harness aprueba 4/4 puertas en los 6 PDFs reales cuando la extracción es fiel."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)
    fake_llm = _GoldenFakeLlmClient(_expected_response_map(cases))
    ner = _GoldenNerRedactor(cases, enabled=True)
    tracer = NoOpEvalTracer()

    report = evaluate_golden_suite(
        llm_client=fake_llm,
        ner_redactor=ner,
        tracer=tracer,
        dataset_dir=DEFAULT_DATASET_DIR,
    )
    assert report.total_cases == 6
    assert report.passed_cases == 6
    assert report.all_passed is True
    assert all(rate == 1.0 for rate in report.pass_rates.values())
    assert len(tracer.recorded_traces) == 6

    summary = format_eval_report(report)
    assert "6/6 aprobados" in summary
    assert "100.0%" in summary


def test_eval_harness_fails_on_one_cent_numeric_deviation() -> None:
    """Un desvío de 0,01 EUR en póliza o factura hace fallar numeric_exactness."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)
    ner = _GoldenNerRedactor(cases, enabled=True)

    policy_case = next(c for c in cases if c.case_id == "01_auto_standard")
    assert policy_case.expected_policy is not None
    mutated_policy = InsurancePolicyExtracted.model_validate(
        policy_case.expected_policy.model_dump()
    )
    mutated_policy.particular_conditions.annual_premium_eur.value += Decimal("0.01")

    res_pol = evaluate_golden_case(
        policy_case,
        llm_client=_GoldenFakeLlmClient({policy_case.case_id: mutated_policy}),
        ner_redactor=ner,
    )
    assert res_pol.scores.numeric_exactness == 0.0
    assert res_pol.scores.all_passed is False

    inv_case = next(c for c in cases if c.case_id == "05_electricity_invoice_no_qr_20td")
    assert inv_case.expected_invoice is not None
    mutated_inv = InvoicePdfExtracted.model_validate(inv_case.expected_invoice.model_dump())
    mutated_inv.billed_total_eur.value += Decimal("0.01")

    res_inv = evaluate_golden_case(
        inv_case,
        llm_client=_GoldenFakeLlmClient({inv_case.case_id: mutated_inv}),
        ner_redactor=ner,
    )
    assert res_inv.scores.numeric_exactness == 0.0
    assert res_inv.scores.all_passed is False


def test_eval_harness_fails_on_one_day_date_deviation() -> None:
    """Alterar una fecha en 1 día (incluyendo año bisiesto) hace fallar date_exactness."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)
    ner = _GoldenNerRedactor(cases, enabled=True)

    leap_case = next(c for c in cases if c.case_id == "03_home_leap_year")
    assert leap_case.expected_policy is not None
    mutated = InsurancePolicyExtracted.model_validate(leap_case.expected_policy.model_dump())
    mutated.particular_conditions.expiry_date.value += timedelta(days=1)

    res = evaluate_golden_case(
        leap_case,
        llm_client=_GoldenFakeLlmClient({leap_case.case_id: mutated}),
        ner_redactor=ner,
    )
    assert res.scores.date_exactness == 0.0
    assert res.scores.all_passed is False


def test_eval_harness_fails_on_invented_quote_or_wrong_page_number() -> None:
    """Inventar source_quote o asignar otra página hace fallar grounding_rate."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)
    ner = _GoldenNerRedactor(cases, enabled=True)
    case = next(c for c in cases if c.case_id == "02_auto_hidden_trap")
    assert case.expected_policy is not None

    bad_quote = InsurancePolicyExtracted.model_validate(case.expected_policy.model_dump())
    bad_quote.general_conditions.exclusions[0].source_quote = "Texto alucinado inexistente"
    res_quote = evaluate_golden_case(
        case,
        llm_client=_GoldenFakeLlmClient({case.case_id: bad_quote}),
        ner_redactor=ner,
    )
    assert res_quote.scores.grounding_rate < 1.0
    assert res_quote.scores.all_passed is False

    wrong_page = InsurancePolicyExtracted.model_validate(case.expected_policy.model_dump())
    wrong_page.general_conditions.exclusions[0].page_number = 1
    res_page = evaluate_golden_case(
        case,
        llm_client=_GoldenFakeLlmClient({case.case_id: wrong_page}),
        ner_redactor=ner,
    )
    assert res_page.scores.grounding_rate < 1.0
    assert res_page.scores.all_passed is False


def test_eval_harness_blocks_and_fails_on_pii_leaks_outbound_and_output() -> None:
    """Fugas de DNI/IBAN/CUPS/nombre/dirección en prompt o salida fallan pii_zero_leak."""
    cases = discover_golden_cases(DEFAULT_DATASET_DIR)

    # 1. Fuga en payload saliente (NER roto deja nombre y dirección): bloquea antes de enviar.
    case_auto = next(c for c in cases if c.case_id == "01_auto_standard")
    assert case_auto.expected_policy is not None
    external_llm = _GoldenFakeLlmClient({case_auto.case_id: case_auto.expected_policy})
    broken_ner = _GoldenNerRedactor(cases, enabled=False)

    res_outbound = evaluate_golden_case(
        case_auto,
        llm_client=external_llm,
        ner_redactor=broken_ner,
    )
    assert res_outbound.scores.pii_zero_leak == 0.0
    assert res_outbound.scores.all_passed is False
    assert external_llm.calls == []

    # 2. Fuga en la salida estructurada del LLM (DNI, IBAN, CUPS, nombre o dirección).
    inv_case = next(c for c in cases if c.case_id == "05_electricity_invoice_no_qr_20td")
    assert inv_case.expected_invoice is not None
    working_ner = _GoldenNerRedactor(cases, enabled=True)

    leaked_dni = case_auto.injected_pii["dni_nie"][0]
    leaked_iban = case_auto.injected_pii["iban"][0]
    leaked_person = case_auto.injected_pii["person_name"][0]
    leaked_addr = case_auto.injected_pii["address"][0]
    for secret in (leaked_dni, leaked_iban, leaked_person, leaked_addr):
        leaked_policy = InsurancePolicyExtracted.model_validate(
            case_auto.expected_policy.model_dump()
        )
        leaked_policy.particular_conditions.policy_label = secret
        res_out = evaluate_golden_case(
            case_auto,
            llm_client=_GoldenFakeLlmClient({case_auto.case_id: leaked_policy}),
            ner_redactor=working_ner,
        )
        assert res_out.scores.pii_zero_leak == 0.0
        assert res_out.scores.all_passed is False

    leaked_cups = inv_case.injected_pii["cups"][0]
    leaked_inv = InvoicePdfExtracted.model_validate(inv_case.expected_invoice.model_dump())
    leaked_inv.warnings = [f"Suministro {leaked_cups}"]
    res_inv_out = evaluate_golden_case(
        inv_case,
        llm_client=_GoldenFakeLlmClient({inv_case.case_id: leaked_inv}),
        ner_redactor=working_ner,
    )
    assert res_inv_out.scores.pii_zero_leak == 0.0
    assert res_inv_out.scores.all_passed is False


class _FakeLangfuseTrace:
    def __init__(self) -> None:
        self.generations: list[dict[str, Any]] = []
        self.scores: list[dict[str, Any]] = []

    def generation(self, **kwargs: Any) -> None:
        self.generations.append(kwargs)

    def score(self, **kwargs: Any) -> None:
        self.scores.append(kwargs)


class _FakeLangfuseV2Client:
    def __init__(self) -> None:
        self.traces: list[tuple[dict[str, Any], _FakeLangfuseTrace]] = []
        self.flushed = False

    def trace(self, **kwargs: Any) -> _FakeLangfuseTrace:
        t = _FakeLangfuseTrace()
        self.traces.append((kwargs, t))
        return t

    def flush(self) -> None:
        self.flushed = True


class _FakeSpan:
    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        self.updates: list[dict[str, Any]] = []

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class _FakeLangfuseV3Client:
    def __init__(self) -> None:
        self.spans: list[_FakeSpan] = []
        self.generations: list[dict[str, Any]] = []
        self.scores: list[dict[str, Any]] = []
        self.flushed = False

    def start_as_current_span(self, **kwargs: Any) -> Any:
        span = _FakeSpan("trace-v3-001")
        self.spans.append(span)
        return nullcontext(span)

    def start_as_current_generation(self, **kwargs: Any) -> Any:
        self.generations.append(kwargs)
        return nullcontext(None)

    def create_score(self, **kwargs: Any) -> None:
        self.scores.append(kwargs)

    def flush(self) -> None:
        self.flushed = True


def test_langfuse_tracer_records_all_four_scores_and_blocks_pii() -> None:
    """LangfuseEvalTracer registra las 4 métricas y bloquea cualquier intento de enviar PII."""
    v2_client = _FakeLangfuseV2Client()
    tracer_v2 = LangfuseEvalTracer(client=v2_client)
    record = EvalTraceRecord(
        document_id="01_auto_standard",
        provider="openai",
        model="gpt-4o-mini",
        latency_ms=412.5,
        estimated_cost_usd=0.0012,
        input_tokens=900,
        output_tokens=320,
        scores={
            "numeric_exactness": 1.0,
            "date_exactness": 1.0,
            "grounding_rate": 1.0,
            "pii_zero_leak": 1.0,
        },
        metadata={"document_type": "INSURANCE_POLICY"},
    )
    tracer_v2.record_trace(record)
    tracer_v2.flush()

    assert v2_client.flushed is True
    assert len(v2_client.traces) == 1
    _, trace_obj = v2_client.traces[0]
    assert len(trace_obj.generations) == 1
    recorded_score_names = {s["name"] for s in trace_obj.scores}
    assert recorded_score_names == set(REQUIRED_EVAL_SCORES)

    # También compatible con SDK Langfuse v3+/OTel
    v3_client = _FakeLangfuseV3Client()
    tracer_v3 = LangfuseEvalTracer(client=v3_client)
    tracer_v3.record_trace(record)
    tracer_v3.flush()
    assert v3_client.flushed is True
    assert {s["name"] for s in v3_client.scores} == set(REQUIRED_EVAL_SCORES)

    # Bloqueo fail-closed antes de llamar al SDK si aparece PII en metadata.
    v2_before = len(v2_client.traces)
    bad_record = record.model_copy(
        update={"metadata": {"cups": "ES0021000000012345FM0F", "iban": "ES9121000418450200051332"}}
    )
    with pytest.raises(PiiLeakError):
        tracer_v2.record_trace(bad_record)
    assert len(v2_client.traces) == v2_before


def test_build_eval_tracer_degrades_cleanly_to_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """build_eval_tracer degrada a NoOpEvalTracer si faltan claves o el paquete langfuse."""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    assert isinstance(build_eval_tracer(), NoOpEvalTracer)

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setitem(sys.modules, "langfuse", None)
    assert isinstance(build_eval_tracer(), NoOpEvalTracer)
