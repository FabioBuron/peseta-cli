"""Suite pytest -m evals parametrizada sobre los 6 documentos PDF del Golden Dataset."""

import os

import pytest

from evals.runner import discover_golden_cases, evaluate_golden_case
from evals.schema import GoldenCaseSpec
from peseta_cli.ai.observability import build_eval_tracer
from peseta_cli.ai.providers import resolve_llm_client

pytestmark = pytest.mark.evals

_GOLDEN_CASES = discover_golden_cases()


@pytest.mark.parametrize("case", _GOLDEN_CASES, ids=lambda item: item.case_id)
def test_golden_dataset_case(case: GoldenCaseSpec) -> None:
    """Verifica las 4 puertas duras sobre cada PDF del Golden Dataset con trazas Langfuse."""
    provider = os.environ.get("PESETA_EVAL_PROVIDER") or None
    model = os.environ.get("PESETA_EVAL_MODEL") or None
    llm_client = resolve_llm_client(provider=provider, model=model)
    tracer = build_eval_tracer()

    result = evaluate_golden_case(case, llm_client=llm_client, tracer=tracer)
    tracer.flush()

    assert result.scores.all_passed, (
        f"Eval fallida en '{case.case_id}' ({result.provider}:{result.model}): "
        + "; ".join(result.failures)
    )
