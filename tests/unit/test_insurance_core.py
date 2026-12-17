"""Tests unitarios deterministas de seguros: art. 22 LCS, grounding y comparador."""

from datetime import date
from decimal import Decimal

import pytest

from peseta_core.data import load_demo_profile
from peseta_core.insurance import (
    CoverageItem,
    ExclusionClause,
    GroundedField,
    InsuranceError,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    PolicyGeneralConditions,
    PolicyParticularConditions,
    calculate_legal_deadlines,
    compare_insurance_policies,
    normalize_grounding_text,
    normalize_line_of_business,
    subtract_calendar_months,
    verify_grounding,
    verify_invoice_pdf_grounding,
    verify_policy_grounding,
)

pytestmark = pytest.mark.unit


def _make_sample_policy(
    *,
    insurer: str = "Aseguradora Base",
    product_name: str = "Auto Completo",
    line_of_business: str = "AUTO",
    premium: str = "600.00",
    expiry: date = date(2025, 6, 30),
    deductible: str | None = "150.00",
    capitals: dict[str, str] | None = None,
    coverages: list[tuple[str, str, str | None]] | None = None,
    exclusions: list[tuple[str, str, str, str, int]] | None = None,
) -> InsurancePolicyExtracted:
    cov_items = [
        CoverageItem(
            coverage_key=key,
            name=name,
            included=True,
            deductible_eur=(
                GroundedField(value=Decimal(ded), source_quote=f"Franquicia {ded}", page_number=2)
                if ded is not None
                else None
            ),
            source_quote=f"Cobertura {name}",
            page_number=2,
        )
        for key, name, ded in (
            coverages
            if coverages is not None
            else [
                ("danos_propios", "Daños propios", "150.00"),
                ("lunas", "Lunas", "0.00"),
                ("vehiculo_sustitucion", "Vehículo de sustitución", None),
            ]
        )
    ]
    cap_fields = {
        k: GroundedField(
            value=Decimal(v),
            source_quote=f"Capital {k} {v} EUR",
            page_number=2,
        )
        for k, v in (capitals or {"accidentes_conductor": "30000.00"}).items()
    }
    excl_items = [
        ExclusionClause(
            category=cat,
            summary=summary,
            severity=sev,  # type: ignore[arg-type]
            source_quote=quote,
            page_number=page,
        )
        for cat, summary, sev, quote, page in (exclusions or [])
    ]
    return InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer=insurer,
            product_name=product_name,
            line_of_business=line_of_business,  # type: ignore[arg-type]
            annual_premium_eur=GroundedField(
                value=Decimal(premium),
                source_quote=f"Prima anual {premium} EUR",
                page_number=1,
            ),
            expiry_date=GroundedField(
                value=expiry,
                source_quote=f"Vencimiento {expiry.isoformat()}",
                page_number=1,
            ),
            general_deductible_eur=(
                GroundedField(
                    value=Decimal(deductible),
                    source_quote=f"Franquicia general {deductible} EUR",
                    page_number=1,
                )
                if deductible is not None
                else None
            ),
            insured_capitals=cap_fields,
            coverages=cov_items,
        ),
        general_conditions=PolicyGeneralConditions(exclusions=excl_items),
    )


def test_legal_deadlines_art22_calendar_months_and_leap_years() -> None:
    """Art. 22 LCS: meses naturales exactos en fin de mes y años bisiestos."""
    # Año no bisiesto: 31/03/2025 -> 28/02/2025 (1m) y 31/01/2025 (2m)
    assert subtract_calendar_months(date(2025, 3, 31), 1) == date(2025, 2, 28)
    assert subtract_calendar_months(date(2025, 3, 31), 2) == date(2025, 1, 31)

    # Año bisiesto: 31/03/2024 -> 29/02/2024 (1m) y 31/01/2024 (2m)
    assert subtract_calendar_months(date(2024, 3, 31), 1) == date(2024, 2, 29)
    assert subtract_calendar_months(date(2024, 3, 31), 2) == date(2024, 1, 31)

    # Cambio de año y ajuste de días (31/01 -> 30/11)
    assert subtract_calendar_months(date(2025, 1, 15), 1) == date(2024, 12, 15)
    assert subtract_calendar_months(date(2025, 1, 31), 2) == date(2024, 11, 30)

    safe = calculate_legal_deadlines(date(2024, 3, 31), reference_date=date(2024, 2, 10))
    assert safe.policyholder_cancel_deadline == date(2024, 2, 29)
    assert safe.insurer_notice_deadline == date(2024, 1, 31)
    assert safe.days_until_cancel_deadline == 19
    assert safe.status == "SAFE"

    urgent = calculate_legal_deadlines(date(2025, 3, 31), reference_date=date(2025, 2, 13))
    assert urgent.policyholder_cancel_deadline == date(2025, 2, 28)
    assert urgent.days_until_cancel_deadline == 15
    assert urgent.status == "URGENT"

    closed = calculate_legal_deadlines(date(2025, 3, 31), reference_date=date(2025, 3, 1))
    assert closed.days_until_cancel_deadline == -1
    assert closed.status == "WINDOW_CLOSED"


def test_grounding_verifier_normalizes_whitespace_hyphens_and_rejects_hallucinations() -> None:
    """Verifica citas literales tras saltos/guiones de fin de línea y rechaza alucinaciones."""
    pages = {
        1: (
            "CONDICIONES   PARTICULARES\n"
            "Prima anual cerrada:   540,00 EUR\n"
            "Aplicable con franqui-\ncia   general\n"
            "de 300,00\u00a0EUR en todo siniestro."
        ),
        2: "COBERTURAS: Asistencia en viaje desde km 0.",
    }
    assert normalize_grounding_text("franqui-\n  cia   general") == "franquicia general"

    ok_report = verify_grounding(
        pages,
        [
            ("annual_premium_eur", "Prima anual cerrada: 540,00 EUR", 1),
            ("general_deductible_eur", "franquicia general de 300,00 EUR en todo siniestro.", 1),
            ("coverage", "Asistencia en viaje desde km 0.", 2),
        ],
    )
    assert ok_report.all_verified is True
    assert ok_report.verified_count == 3
    assert ok_report.failed_count == 0

    bad_report = verify_grounding(
        pages,
        [
            ("annual_premium_eur", "Prima anual cerrada: 540,00 EUR", 2),  # página incorrecta
            ("hallucinated_quote", "Prima anual cerrada: 499,00 EUR", 1),  # cifra inventada
            ("missing_page", "Texto inexistente", 9),
        ],
    )
    assert bad_report.all_verified is False
    assert bad_report.failed_count == 3
    assert [item.field_path for item in bad_report.failed_items] == [
        "annual_premium_eur",
        "hallucinated_quote",
        "missing_page",
    ]


def test_demo_insurance_scenario_grounding_passes_100_percent() -> None:
    """Todo el escenario insurance_demo incluido en demo.json supera verify_policy_grounding."""
    demo = load_demo_profile()
    assert demo.insurance_demo is not None
    scenario = demo.insurance_demo

    assert verify_policy_grounding(scenario.current_policy, scenario.current_pages).all_verified
    for quote, pages in zip(scenario.quotes, scenario.quote_pages, strict=True):
        assert verify_policy_grounding(quote, pages).all_verified


def test_invoice_pdf_grounding_verifier() -> None:
    """Valida grounding literal en facturas eléctricas PDF sin QR y rechaza citas falsas."""
    pages = {
        1: (
            "Periodo de facturación: 01/02/2025 al 28/02/2025\n"
            "Código Postal: 28013 · Potencia P1: 4,60 kW · Potencia P2: 4,60 kW\n"
            "Consumo P1: 95,00 kWh · P2: 110,00 kWh · P3: 155,00 kWh\n"
            "Alquiler equipo de medida: 0,81 EUR · TOTAL FACTURA: 74,25 EUR"
        )
    }
    invoice = InvoicePdfExtracted(
        postal_code=GroundedField(
            value="28013", source_quote="Código Postal: 28013", page_number=1
        ),
        start_date=GroundedField(
            value=date(2025, 2, 1),
            source_quote="01/02/2025",
            page_number=1,
        ),
        end_date=GroundedField(
            value=date(2025, 2, 28),
            source_quote="28/02/2025",
            page_number=1,
        ),
        contracted_power_p1_kw=GroundedField(
            value=Decimal("4.60"),
            source_quote="Potencia P1: 4,60 kW",
            page_number=1,
        ),
        contracted_power_p2_kw=GroundedField(
            value=Decimal("4.60"),
            source_quote="Potencia P2: 4,60 kW",
            page_number=1,
        ),
        consumption_p1_kwh=GroundedField(
            value=Decimal("95.00"),
            source_quote="Consumo P1: 95,00 kWh",
            page_number=1,
        ),
        consumption_p2_kwh=GroundedField(
            value=Decimal("110.00"),
            source_quote="P2: 110,00 kWh",
            page_number=1,
        ),
        consumption_p3_kwh=GroundedField(
            value=Decimal("155.00"),
            source_quote="P3: 155,00 kWh",
            page_number=1,
        ),
        billed_total_eur=GroundedField(
            value=Decimal("74.25"),
            source_quote="TOTAL FACTURA: 74,25 EUR",
            page_number=1,
        ),
        meter_rental_eur=GroundedField(
            value=Decimal("0.81"),
            source_quote="Alquiler equipo de medida: 0,81 EUR",
            page_number=1,
        ),
    )
    assert verify_invoice_pdf_grounding(invoice, pages).all_verified

    bad_invoice = invoice.model_copy(
        update={
            "billed_total_eur": GroundedField(
                value=Decimal("40.00"),
                source_quote="TOTAL FACTURA: 40,00 EUR",
                page_number=1,
            )
        }
    )
    bad_rep = verify_invoice_pdf_grounding(bad_invoice, pages)
    assert not bad_rep.all_verified
    assert bad_rep.failed_items[0].field_path == "billed_total_eur"


def test_comparator_detects_coverage_trap_and_computes_exact_savings() -> None:
    """Detecta subida de franquicia, caída de cobertura, reducción de capital y exclusión alta."""
    current = _make_sample_policy(insurer="Clásica", premium="645.00", deductible="150.00")
    trap_quote = _make_sample_policy(
        insurer="LowCost",
        product_name="Auto Mini",
        premium="520.00",
        deductible="450.00",
        capitals={"accidentes_conductor": "15000.00"},
        coverages=[
            ("danos_propios", "Daños propios", "450.00"),
            ("lunas", "Lunas", "0.00"),
        ],
        exclusions=[
            (
                "Asistencia",
                "Grúa limitada a 100 km y sin vías no asfaltadas.",
                "high",
                "Grúa limitada a 100 km",
                4,
            )
        ],
    )
    clean_quote = _make_sample_policy(
        insurer="Mutua Limpia",
        product_name="Equivalente 150",
        premium="590.00",
        deductible="150.00",
        capitals={"accidentes_conductor": "30000.00"},
    )

    result = compare_insurance_policies(
        current,
        [clean_quote, trap_quote],
        reference_date=date(2025, 5, 20),
    )
    assert result.legal_deadlines.status == "URGENT"
    assert result.best_quote is not None
    assert result.best_quote.insurer == "LowCost"
    assert result.best_annual_savings_eur == Decimal("125.00")
    assert result.best_quote.has_coverage_trap is True
    assert result.best_quote.deductible_diff_eur == Decimal("300.00")
    assert "Vehículo de sustitución" in result.best_quote.dropped_coverages
    assert any("franquicia general" in alert for alert in result.best_quote.coverage_alerts)
    assert any("elimina coberturas clave" in alert for alert in result.best_quote.coverage_alerts)
    assert any("reduce capitales" in alert for alert in result.best_quote.coverage_alerts)
    assert result.comparisons[1].insurer == "Mutua Limpia"
    assert result.comparisons[1].has_coverage_trap is False
    assert result.comparisons[1].annual_savings_eur == Decimal("55.00")


def test_comparator_and_line_validation_errors() -> None:
    """Rechaza ramos incompatibles, más de 3 presupuestos y cadenas inválidas de ramo."""
    assert normalize_line_of_business("coche") == "AUTO"
    assert normalize_line_of_business("hogar") == "HOME"
    assert normalize_line_of_business("salud") == "HEALTH"
    with pytest.raises(InsuranceError):
        normalize_line_of_business("decesos")

    current = _make_sample_policy(line_of_business="AUTO")
    wrong_line = _make_sample_policy(line_of_business="HOME")
    with pytest.raises(InsuranceError, match="incompatible"):
        compare_insurance_policies(current, [wrong_line])

    quotes = [_make_sample_policy(insurer=f"Q{i}") for i in range(4)]
    with pytest.raises(InsuranceError, match="máximo 3"):
        compare_insurance_policies(current, quotes)
