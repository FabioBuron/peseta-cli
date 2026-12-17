"""Comparador determinista de pólizas y detector de trampas de cobertura."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal

from peseta_core.fiscal.rules import round_eur
from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import (
    CoverageItem,
    ExclusionClause,
    InsuranceAuditResult,
    InsuranceError,
    InsurancePolicyExtracted,
    PolicyComparisonItem,
)

_ZERO = Decimal("0.00")


def _coverage_map(policy: InsurancePolicyExtracted) -> dict[str, CoverageItem]:
    """Indexa coberturas incluidas por clave normalizada."""
    return {
        item.coverage_key.strip().lower(): item
        for item in policy.particular_conditions.coverages
        if item.included
    }


def _exclusion_signature(exclusion: ExclusionClause) -> tuple[str, str]:
    """Normaliza categoría y resumen para detectar exclusiones nuevas frente a la póliza actual."""
    return (
        exclusion.category.strip().lower(),
        exclusion.summary.strip().lower(),
    )


def _compare_single_quote(
    *,
    quote_id: str,
    current: InsurancePolicyExtracted,
    quote: InsurancePolicyExtracted,
) -> PolicyComparisonItem:
    """Calcula diferencias de prima, franquicias, capitales y coberturas de un presupuesto."""
    curr_pc = current.particular_conditions
    quote_pc = quote.particular_conditions

    curr_premium = round_eur(curr_pc.annual_premium_eur.value)
    quote_premium = round_eur(quote_pc.annual_premium_eur.value)
    premium_diff = round_eur(quote_premium - curr_premium)
    annual_savings = round_eur(curr_premium - quote_premium)

    curr_deductible = (
        round_eur(curr_pc.general_deductible_eur.value)
        if curr_pc.general_deductible_eur is not None
        else None
    )
    quote_deductible = (
        round_eur(quote_pc.general_deductible_eur.value)
        if quote_pc.general_deductible_eur is not None
        else None
    )
    deductible_diff = (
        round_eur(quote_deductible - curr_deductible)
        if curr_deductible is not None and quote_deductible is not None
        else None
    )

    curr_covs = _coverage_map(current)
    quote_covs = _coverage_map(quote)

    dropped_coverages = [cov.name for key, cov in curr_covs.items() if key not in quote_covs]
    added_coverages = [cov.name for key, cov in quote_covs.items() if key not in curr_covs]

    reduced_capitals: list[str] = []
    for cap_key, curr_cap in curr_pc.insured_capitals.items():
        quote_cap = quote_pc.insured_capitals.get(cap_key)
        if quote_cap is None:
            reduced_capitals.append(
                f"{cap_key}: capital {round_eur(curr_cap.value):.2f} EUR no declarado"
            )
            continue
        if round_eur(quote_cap.value) < round_eur(curr_cap.value):
            reduced_capitals.append(
                f"{cap_key}: {round_eur(curr_cap.value):.2f} -> "
                f"{round_eur(quote_cap.value):.2f} EUR (pág. {quote_cap.page_number})"
            )

    coverage_deductible_increases: list[str] = []
    for cov_key, curr_cov in curr_covs.items():
        quote_cov = quote_covs.get(cov_key)
        if quote_cov is None:
            continue
        if curr_cov.insured_capital_eur is not None and quote_cov.insured_capital_eur is not None:
            curr_val = round_eur(curr_cov.insured_capital_eur.value)
            quote_val = round_eur(quote_cov.insured_capital_eur.value)
            if quote_val < curr_val:
                reduced_capitals.append(
                    f"{curr_cov.name}: capital {curr_val:.2f} -> {quote_val:.2f} EUR "
                    f"(pág. {quote_cov.insured_capital_eur.page_number})"
                )
        if curr_cov.deductible_eur is not None and quote_cov.deductible_eur is not None:
            curr_sub_ded = round_eur(curr_cov.deductible_eur.value)
            quote_sub_ded = round_eur(quote_cov.deductible_eur.value)
            if quote_sub_ded > curr_sub_ded:
                coverage_deductible_increases.append(
                    f"{curr_cov.name}: {curr_sub_ded:.2f} -> {quote_sub_ded:.2f} EUR "
                    f"(pág. {quote_cov.deductible_eur.page_number})"
                )

    curr_excl_sigs = {_exclusion_signature(exc) for exc in current.general_conditions.exclusions}
    new_exclusions = [
        exc
        for exc in quote.general_conditions.exclusions
        if _exclusion_signature(exc) not in curr_excl_sigs
    ]
    high_severity_exclusions = [
        exc for exc in quote.general_conditions.exclusions if exc.severity == "high"
    ]
    new_high_exclusions = [exc for exc in new_exclusions if exc.severity == "high"]

    coverage_alerts: list[str] = []
    cheaper_prefix = (
        f"{quote_pc.insurer} ({quote_pc.product_name}) es {annual_savings:.2f} EUR/año más "
        "barato, pero "
        if annual_savings > _ZERO
        else f"{quote_pc.insurer} ({quote_pc.product_name}): "
    )

    if deductible_diff is not None and deductible_diff > _ZERO:
        assert curr_deductible is not None and quote_deductible is not None
        assert quote_pc.general_deductible_eur is not None
        coverage_alerts.append(
            f"{cheaper_prefix}sube la franquicia general de {curr_deductible:.2f} EUR a "
            f"{quote_deductible:.2f} EUR (pág. {quote_pc.general_deductible_eur.page_number})."
        )
    elif curr_deductible == _ZERO and quote_deductible is not None and quote_deductible > _ZERO:
        assert quote_pc.general_deductible_eur is not None
        coverage_alerts.append(
            f"{cheaper_prefix}introduce una franquicia general de {quote_deductible:.2f} EUR "
            f"(pág. {quote_pc.general_deductible_eur.page_number})."
        )

    if coverage_deductible_increases:
        coverage_alerts.append(
            f"{cheaper_prefix}sube franquicia en coberturas: "
            + "; ".join(coverage_deductible_increases)
            + "."
        )

    if dropped_coverages:
        coverage_alerts.append(
            f"{cheaper_prefix}elimina coberturas clave presentes en la póliza actual: "
            + ", ".join(dropped_coverages)
            + "."
        )

    if reduced_capitals:
        coverage_alerts.append(
            f"{cheaper_prefix}reduce capitales asegurados: " + "; ".join(reduced_capitals) + "."
        )

    for exc in new_high_exclusions:
        coverage_alerts.append(
            f"Exclusión crítica añadida ({exc.category}, pág. {exc.page_number}): {exc.summary}"
        )

    has_trap = bool(
        (deductible_diff is not None and deductible_diff > _ZERO)
        or coverage_deductible_increases
        or dropped_coverages
        or reduced_capitals
        or new_high_exclusions
    )

    return PolicyComparisonItem(
        rank=1,
        quote_id=quote_id,
        insurer=quote_pc.insurer,
        product_name=quote_pc.product_name,
        annual_premium_eur=quote_premium,
        premium_diff_eur=premium_diff,
        annual_savings_eur=annual_savings,
        general_deductible_eur=quote_deductible,
        deductible_diff_eur=deductible_diff,
        dropped_coverages=dropped_coverages,
        added_coverages=added_coverages,
        reduced_capitals=reduced_capitals,
        new_exclusions_count=len(new_exclusions),
        high_severity_exclusions=high_severity_exclusions,
        coverage_alerts=coverage_alerts,
        has_coverage_trap=has_trap,
        policy=quote,
    )


def compare_insurance_policies(
    current: InsurancePolicyExtracted,
    quotes: Sequence[InsurancePolicyExtracted],
    *,
    reference_date: date | None = None,
    source: str = "deterministic",
    degraded_mode: bool = False,
    data_freshness: datetime | None = None,
    grounding_verified: bool = True,
    assumptions: list[str] | None = None,
    warnings: list[str] | None = None,
) -> InsuranceAuditResult:
    """Compara la póliza actual contra 1-3 presupuestos alternativos y calcula preaviso legal."""
    if not quotes:
        raise InsuranceError("Se requiere al menos 1 presupuesto alternativo para comparar.")
    if len(quotes) > 3:
        raise InsuranceError("Se admiten como máximo 3 presupuestos alternativos por auditoría.")

    current_line = current.particular_conditions.line_of_business
    for idx, quote in enumerate(quotes, start=1):
        quote_line = quote.particular_conditions.line_of_business
        if quote_line != current_line:
            raise InsuranceError(
                f"El presupuesto {idx} pertenece al ramo {quote_line}, incompatible con "
                f"la póliza actual ({current_line})."
            )

    legal_deadlines = calculate_legal_deadlines(
        current.particular_conditions.expiry_date.value,
        reference_date=reference_date,
    )

    items = [
        _compare_single_quote(
            quote_id=f"quote-{idx}",
            current=current,
            quote=quote,
        )
        for idx, quote in enumerate(quotes, start=1)
    ]

    items.sort(
        key=lambda item: (
            item.annual_premium_eur,
            item.has_coverage_trap,
            item.insurer.lower(),
            item.product_name.lower(),
        )
    )
    ranked_items = [
        item.model_copy(update={"rank": idx}) for idx, item in enumerate(items, start=1)
    ]

    best_quote = ranked_items[0] if ranked_items else None
    best_savings = (
        best_quote.annual_savings_eur
        if best_quote is not None and best_quote.annual_savings_eur > _ZERO
        else _ZERO
    )

    all_warnings: list[str] = list(warnings or [])
    all_warnings.extend(current.warnings)
    for quote in quotes:
        all_warnings.extend(quote.warnings)

    if legal_deadlines.status == "URGENT":
        all_warnings.append(
            f"Preaviso legal URGENTE (art. 22 Ley 50/1980): el plazo para solicitar la baja "
            f"vence el {legal_deadlines.policyholder_cancel_deadline.isoformat()} "
            f"(quedan {legal_deadlines.days_until_cancel_deadline} días)."
        )
    elif legal_deadlines.status == "WINDOW_CLOSED":
        all_warnings.append(
            f"Ventana legal de preaviso vencida (art. 22 Ley 50/1980): la fecha límite era "
            f"el {legal_deadlines.policyholder_cancel_deadline.isoformat()}."
        )

    if best_quote is not None and best_quote.has_coverage_trap:
        all_warnings.append(
            f"Alerta en la oferta más barata ({best_quote.insurer}): presenta recortes de "
            "cobertura, subida de franquicia o exclusiones nuevas. "
            "Revisa las alertas antes de contratar."
        )

    dedup_warnings = list(dict.fromkeys(all_warnings))
    default_assumptions = list(
        assumptions
        or [
            "Preaviso legal calculado exactamente por meses naturales (art. 22 Ley 50/1980).",
            "Cifras críticas verificadas con grounding literal por página (sin matching difuso).",
            "Las primas se comparan en términos anuales impuestos incluidos según carátula.",
        ]
    )

    return InsuranceAuditResult(
        line_of_business=current_line,
        source=source,
        degraded_mode=degraded_mode,
        data_freshness=data_freshness,
        current_policy=current,
        legal_deadlines=legal_deadlines,
        comparisons=ranked_items,
        best_quote=best_quote,
        best_annual_savings_eur=best_savings,
        grounding_verified=grounding_verified,
        assumptions=default_assumptions,
        warnings=dedup_warnings,
    )
