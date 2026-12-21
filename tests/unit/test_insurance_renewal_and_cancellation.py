"""Tests unitarios de renovación interanual y carta de baja art. 22 LCS."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.services.insurance import (
    _build_demo_renewal_pair,
    validate_safe_output_path,
)
from peseta_core.insurance import (
    CancellationLetterInput,
    CancellationLetterResult,
    InsuranceError,
    InsuranceRenewalComparisonResult,
    compare_insurance_renewals,
    generate_cancellation_letter,
)
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


def test_renewal_comparison_diffs_and_deadlines() -> None:
    """Detecta subida de prima, franquicia, recorte de cobertura, sublímite y exclusión."""
    prev, curr = _build_demo_renewal_pair()
    res = compare_insurance_renewals(prev, curr, reference_date=date(2026, 12, 15))
    assert res.premium_delta.previous_eur == Decimal("492.00")
    assert res.premium_delta.current_eur == Decimal("568.50")
    assert res.premium_delta.delta_eur == Decimal("76.50")
    assert res.premium_delta.delta_pct == Decimal("15.55")
    assert res.general_deductible_delta_eur == Decimal("120.00")
    assert res.legal_deadlines.expiry_date == date(2027, 2, 1)
    assert res.legal_deadlines.policyholder_cancel_deadline == date(2027, 1, 1)

    cov_by_key = {c.coverage_key: c for c in res.coverage_changes}
    assert cov_by_key["vehiculo_sustitucion"].change_kind == "removed"
    assert cov_by_key["lunas"].change_kind == "deductible_changed"
    assert len(res.sublimit_changes) == 1
    assert res.sublimit_changes[0].delta_eur == Decimal("-1500.00")
    assert len(res.exclusion_changes) == 1
    assert res.exclusion_changes[0].change_kind == "added"
    assert res.action_recommendation == "negociar"

    # Fuera de plazo ordinario
    late = compare_insurance_renewals(prev, curr, reference_date=date(2027, 1, 10))
    assert late.action_recommendation == "fuera_de_plazo"
    assert late.warnings

    # Urgente con subida >5%
    urgent = compare_insurance_renewals(prev, curr, reference_date=date(2026, 12, 25))
    assert urgent.action_recommendation == "cancelar_urgente"


def test_cancellation_letter_leap_year_month_end_and_fuera_de_plazo() -> None:
    """Valida art. 22 LCS en bisiesto (2028-03-31 -> 2028-02-29), no bisiesto y vencido."""
    leap = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="Aseguradora Demo S.A.",
            ramo="HOME",
            expiry_date=date(2028, 3, 31),
            reference_date=date(2028, 1, 15),
        )
    )
    assert leap.window_status == "en_plazo"
    assert leap.legal_deadlines.policyholder_cancel_deadline == date(2028, 2, 29)
    assert leap.legal_deadlines.insurer_notice_deadline == date(2028, 1, 31)
    assert_no_pii(leap.model_dump_json(), context="cancellation leap")

    non_leap = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="Aseguradora Demo S.A.",
            ramo="AUTO",
            expiry_date=date(2027, 3, 31),
            reference_date=date(2027, 2, 20),
        )
    )
    assert non_leap.window_status == "urgente"
    assert non_leap.legal_deadlines.policyholder_cancel_deadline == date(2027, 2, 28)

    closed = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="Aseguradora Demo S.A.",
            ramo="HEALTH",
            expiry_date=date(2027, 3, 31),
            reference_date=date(2027, 3, 10),
        )
    )
    assert closed.window_status == "fuera_de_plazo"
    assert "art. 22.3 LCS" in closed.warnings[0]
    assert "fuera del plazo ordinario" in closed.letter_markdown


def test_validate_safe_output_path_blocks_traversal_and_system_dirs(tmp_path: Path) -> None:
    """Rechaza traversal, rutas de sistema, bytes nulos y extensiones no permitidas."""
    assert validate_safe_output_path(tmp_path / "baja.md") == (tmp_path / "baja.md").resolve()
    for bad in (
        Path("../evil.md"),
        Path("/etc/passwd.md"),
        Path("script.sh"),
        Path("carta\x00.md"),
    ):
        with pytest.raises(InsuranceError):
            validate_safe_output_path(bad)


def test_cli_seguros_comparar_baja_and_legacy_demo(tmp_path: Path) -> None:
    """Verifica `seguros --demo`, `seguros comparar --demo` y `seguros baja --guardar`."""
    runner = CliRunner(env={"COLUMNS": "140"})

    # 1. Legacy positional / --demo sigue intacto
    res_legacy = runner.invoke(app, ["seguros", "--demo", "--json"])
    assert res_legacy.exit_code == 0, res_legacy.stderr
    assert json.loads(res_legacy.stdout)["line_of_business"] == "AUTO"

    # 2. Subcomando comparar --demo (humano + JSON)
    res_cmp_h = runner.invoke(app, ["seguros", "comparar", "--demo"])
    assert res_cmp_h.exit_code == 0, res_cmp_h.output
    assert "Comparativa de Renovación Interanual" in res_cmp_h.stdout

    res_cmp_j = runner.invoke(app, ["seguros", "comparar", "--demo", "--json"])
    assert res_cmp_j.exit_code == 0, res_cmp_j.stderr
    assert_no_pii(res_cmp_j.stdout, context="seguros comparar json")
    InsuranceRenewalComparisonResult.model_validate_json(res_cmp_j.stdout)

    # 3. Subcomando baja con --guardar seguro y bloqueo path traversal exit 2
    out_file = tmp_path / "carta_baja.md"
    res_baja = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--aseguradora",
            "Aseguradora Demo S.A.",
            "--ramo",
            "auto",
            "--vencimiento",
            "2027-06-30",
            "--fecha-referencia",
            "2027-04-15",
            "--guardar",
            str(out_file),
            "--json",
        ],
    )
    assert res_baja.exit_code == 0, res_baja.stderr
    assert_no_pii(res_baja.stdout, context="seguros baja json")
    CancellationLetterResult.model_validate_json(res_baja.stdout)
    assert out_file.is_file()
    assert "Ley 50/1980" in out_file.read_text(encoding="utf-8")

    # Bloqueos exit code 2
    assert (
        runner.invoke(
            app,
            [
                "seguros",
                "baja",
                "--vencimiento",
                "2027-06-30",
                "--guardar",
                "../escape.md",
                "--json",
            ],
        ).exit_code
        == 2
    )
    assert (
        runner.invoke(
            app,
            [
                "seguros",
                "baja",
                "--vencimiento",
                "2027-06-30",
                "--guardar",
                "/etc/passwd.md",
                "--json",
            ],
        ).exit_code
        == 2
    )
    assert (
        runner.invoke(
            app,
            [
                "seguros",
                "baja",
                "--vencimiento",
                "2027-06-30",
                "--guardar",
                str(tmp_path / "evil.sh"),
                "--json",
            ],
        ).exit_code
        == 2
    )


@given(
    prev_cents=st.integers(min_value=10000, max_value=300000),
    curr_cents=st.integers(min_value=10000, max_value=300000),
)
@settings(max_examples=30, deadline=None)
def test_property_renewal_delta_sign_matches_premium_order(
    prev_cents: int,
    curr_cents: int,
) -> None:
    """Propiedad Hypothesis: delta_eur == current - previous con signo exacto en Decimal."""
    prev, curr = _build_demo_renewal_pair()
    prev_p = prev.model_copy(
        update={
            "particular_conditions": prev.particular_conditions.model_copy(
                update={
                    "annual_premium_eur": prev.particular_conditions.annual_premium_eur.model_copy(
                        update={"value": Decimal(prev_cents) / Decimal("100")}
                    )
                }
            )
        }
    )
    curr_p = curr.model_copy(
        update={
            "particular_conditions": curr.particular_conditions.model_copy(
                update={
                    "annual_premium_eur": curr.particular_conditions.annual_premium_eur.model_copy(
                        update={"value": Decimal(curr_cents) / Decimal("100")}
                    )
                }
            )
        }
    )
    res = compare_insurance_renewals(prev_p, curr_p, reference_date=date(2027, 11, 1))
    expected = (Decimal(curr_cents) - Decimal(prev_cents)) / Decimal("100")
    assert res.premium_delta.delta_eur == expected.quantize(Decimal("0.01"))
    assert res.premium_delta.delta_pct is not None


def test_renewal_all_coverage_exclusion_branches_and_pdf_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cubre altas, bajas, reincorporaciones, límites, exclusiones eliminadas y flujo PDF."""
    from peseta_cli.services.insurance import run_insurance_renewal_comparison
    from peseta_core.insurance import CoverageItem, ExclusionClause, GroundedField

    prev, curr = _build_demo_renewal_pair()
    prev_covs = [
        *prev.particular_conditions.coverages,
        CoverageItem(
            coverage_key="asistencia_hogar",
            name="Bricolaje",
            included=True,
            insured_capital_eur=GroundedField(
                value=Decimal("500.00"), source_quote="500 EUR", page_number=1
            ),
            source_quote="Bricolaje 500 EUR",
            page_number=1,
        ),
        CoverageItem(
            coverage_key="mascotas",
            name="Mascotas",
            included=False,
            source_quote="No incluida",
            page_number=1,
        ),
    ]
    curr_covs = [
        CoverageItem(
            coverage_key="rc_obligatoria",
            name="Responsabilidad civil obligatoria",
            included=True,
            insured_capital_eur=GroundedField(
                value=Decimal("10000.00"), source_quote="10000 EUR", page_number=1
            ),
            source_quote="RC",
            page_number=1,
        ),
        CoverageItem(
            coverage_key="mascotas",
            name="Mascotas",
            included=True,
            source_quote="Mascotas incluida",
            page_number=1,
        ),
        CoverageItem(
            coverage_key="ciber",
            name="Ciberseguro",
            included=True,
            source_quote="Ciber incluido",
            page_number=2,
        ),
    ]
    prev_ext = prev.model_copy(
        update={
            "particular_conditions": prev.particular_conditions.model_copy(
                update={"coverages": prev_covs}
            ),
            "general_conditions": prev.general_conditions.model_copy(
                update={
                    "exclusions": [
                        ExclusionClause(
                            category="vieja",
                            summary="Cláusula retirada",
                            severity="low",
                            source_quote="Retirada",
                            page_number=3,
                        )
                    ]
                }
            ),
        }
    )
    curr_ext = curr.model_copy(
        update={
            "particular_conditions": curr.particular_conditions.model_copy(
                update={
                    "annual_premium_eur": GroundedField(
                        value=Decimal("480.00"), source_quote="480 EUR", page_number=1
                    ),
                    "coverages": curr_covs,
                }
            ),
            "general_conditions": curr.general_conditions.model_copy(update={"exclusions": []}),
        }
    )
    res = compare_insurance_renewals(prev_ext, curr_ext, reference_date=date(2026, 11, 1))
    kinds = {c.coverage_key: c.change_kind for c in res.coverage_changes}
    assert kinds["ciber"] == "added"
    assert kinds["mascotas"] == "added"
    assert kinds["asistencia_hogar"] == "removed"
    assert any(e.change_kind == "removed" for e in res.exclusion_changes)

    # Flujo renovar limpio
    same = compare_insurance_renewals(prev, prev, reference_date=date(2026, 11, 1))
    assert same.action_recommendation == "renovar"

    # Error por PDFs faltantes y flujo PDF mockeado en service
    with pytest.raises(InsuranceError):
        run_insurance_renewal_comparison(demo=False)

    fake_pdf = tmp_path / "p.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n")

    class _FakeLlm:
        provider_name = "mock"

    monkeypatch.setattr(
        "peseta_cli.ai.extractors.extract_policy_from_pdf",
        lambda *_a, **_kw: (prev, None, []),
    )
    pdf_res = run_insurance_renewal_comparison(
        previous_pdf=fake_pdf,
        current_pdf=fake_pdf,
        reference_date=date(2026, 11, 1),
        llm_client=_FakeLlm(),  # type: ignore[arg-type]
    )
    assert pdf_res.source == "pdf_ai:mock"
    assert pdf_res.action_recommendation == "renovar"
