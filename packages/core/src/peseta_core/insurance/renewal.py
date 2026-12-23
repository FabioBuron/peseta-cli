"""Comparador puro interanual de renovaciones de pólizas (art. 22 LCS)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import (
    CoverageItem,
    ExclusionClause,
    InsurancePolicyExtracted,
    LegalNoticeDeadlines,
    PolicyLineOfBusiness,
)

RenewalActionRecommendation = Literal[
    "renovar",
    "negociar",
    "cancelar_urgente",
    "fuera_de_plazo",
]

_EUR_QUANT = Decimal("0.01")
_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")


def _round_eur(value: Decimal) -> Decimal:
    return value.quantize(_EUR_QUANT, rounding=ROUND_HALF_UP)


class PremiumDelta(BaseModel):
    """Variación económica interanual de prima."""

    previous_eur: Decimal
    current_eur: Decimal
    delta_eur: Decimal
    delta_pct: Decimal | None = None


class CoverageChange(BaseModel):
    """Diferencia detectada en una cobertura concreta entre póliza previa y renovación."""

    coverage_key: str
    name: str
    change_kind: Literal[
        "added",
        "removed",
        "limit_increased",
        "limit_decreased",
        "deductible_changed",
    ]
    previous_capital_eur: Decimal | None = None
    current_capital_eur: Decimal | None = None
    previous_deductible_eur: Decimal | None = None
    current_deductible_eur: Decimal | None = None
    details: str


class SublimitChange(BaseModel):
    """Diferencia en capitales asegurados / sublímites."""

    key: str
    previous_eur: Decimal | None = None
    current_eur: Decimal | None = None
    delta_eur: Decimal | None = None


class ExclusionChange(BaseModel):
    """Exclusión añadida o eliminada respecto al periodo anterior."""

    change_kind: Literal["added", "removed"]
    category: str
    summary: str
    severity: str


class InsuranceRenewalComparisonResult(BaseModel):
    """Resultado estructurado de comparar una renovación frente a la póliza del año anterior."""

    schema_version: str = "1.0"
    line_of_business: PolicyLineOfBusiness
    insurer: str
    previous_product: str
    current_product: str
    previous_expiry_date: date
    current_expiry_date: date
    premium_delta: PremiumDelta
    general_deductible_previous_eur: Decimal | None = None
    general_deductible_current_eur: Decimal | None = None
    general_deductible_delta_eur: Decimal | None = None
    coverage_changes: list[CoverageChange] = Field(default_factory=list)
    sublimit_changes: list[SublimitChange] = Field(default_factory=list)
    exclusion_changes: list[ExclusionChange] = Field(default_factory=list)
    legal_deadlines: LegalNoticeDeadlines
    notice_date: date | None = None
    insurer_notice_violation: bool = False
    insurer_notice_alert: str | None = None
    branch_trap_alerts: list[str] = Field(default_factory=list)
    action_recommendation: RenewalActionRecommendation
    recommendation_reason: str
    source: str = "manual"
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _field_val(field: object) -> Decimal | None:
    if field is None:
        return None
    val = getattr(field, "value", field)
    return val if isinstance(val, Decimal) else None


def _diff_coverages(
    prev_items: list[CoverageItem],
    curr_items: list[CoverageItem],
) -> list[CoverageChange]:
    prev_map = {c.coverage_key.lower().strip(): c for c in prev_items}
    curr_map = {c.coverage_key.lower().strip(): c for c in curr_items}
    all_keys = sorted(set(prev_map) | set(curr_map))
    changes: list[CoverageChange] = []

    for key in all_keys:
        prev = prev_map.get(key)
        curr = curr_map.get(key)
        if prev is None and curr is not None and curr.included:
            changes.append(
                CoverageChange(
                    coverage_key=curr.coverage_key,
                    name=curr.name,
                    change_kind="added",
                    current_capital_eur=_field_val(curr.insured_capital_eur),
                    current_deductible_eur=_field_val(curr.deductible_eur),
                    details=f"Cobertura añadida en renovación ({curr.name}).",
                )
            )
        elif curr is None and prev is not None and prev.included:
            changes.append(
                CoverageChange(
                    coverage_key=prev.coverage_key,
                    name=prev.name,
                    change_kind="removed",
                    previous_capital_eur=_field_val(prev.insured_capital_eur),
                    previous_deductible_eur=_field_val(prev.deductible_eur),
                    details=f"Cobertura eliminada en renovación ({prev.name}).",
                )
            )
        elif prev is not None and curr is not None:
            p_cap = _field_val(prev.insured_capital_eur)
            c_cap = _field_val(curr.insured_capital_eur)
            p_ded = _field_val(prev.deductible_eur)
            c_ded = _field_val(curr.deductible_eur)
            if prev.included and not curr.included:
                changes.append(
                    CoverageChange(
                        coverage_key=curr.coverage_key,
                        name=curr.name,
                        change_kind="removed",
                        previous_capital_eur=p_cap,
                        previous_deductible_eur=p_ded,
                        details=f"Cobertura excluida en renovación ({curr.name}).",
                    )
                )
                continue
            if not prev.included and curr.included:
                changes.append(
                    CoverageChange(
                        coverage_key=curr.coverage_key,
                        name=curr.name,
                        change_kind="added",
                        current_capital_eur=c_cap,
                        current_deductible_eur=c_ded,
                        details=f"Cobertura incorporada en renovación ({curr.name}).",
                    )
                )
                continue

            if p_cap is not None and c_cap is not None and p_cap != c_cap:
                increased = c_cap > p_cap
                changes.append(
                    CoverageChange(
                        coverage_key=curr.coverage_key,
                        name=curr.name,
                        change_kind="limit_increased" if increased else "limit_decreased",
                        previous_capital_eur=p_cap,
                        current_capital_eur=c_cap,
                        details=(f"Capital {curr.name}: {p_cap:.2f} € -> {c_cap:.2f} €."),
                    )
                )
            if p_ded is not None and c_ded is not None and p_ded != c_ded:
                changes.append(
                    CoverageChange(
                        coverage_key=curr.coverage_key,
                        name=curr.name,
                        change_kind="deductible_changed",
                        previous_deductible_eur=p_ded,
                        current_deductible_eur=c_ded,
                        details=(f"Franquicia {curr.name}: {p_ded:.2f} € -> {c_ded:.2f} €."),
                    )
                )
    return changes


def _diff_sublimits(
    prev_caps: dict[str, Decimal],
    curr_caps: dict[str, Decimal],
) -> list[SublimitChange]:
    prev_norm = {k.strip().lower(): (k, v) for k, v in prev_caps.items()}
    curr_norm = {k.strip().lower(): (k, v) for k, v in curr_caps.items()}
    changes: list[SublimitChange] = []
    for norm_key in sorted(set(prev_norm) | set(curr_norm)):
        prev_pair = prev_norm.get(norm_key)
        curr_pair = curr_norm.get(norm_key)
        label = curr_pair[0] if curr_pair is not None else prev_pair[0]  # type: ignore[index]
        p_val = prev_pair[1] if prev_pair is not None else None
        c_val = curr_pair[1] if curr_pair is not None else None
        if p_val != c_val:
            delta = _round_eur(c_val - p_val) if (p_val is not None and c_val is not None) else None
            changes.append(
                SublimitChange(
                    key=label,
                    previous_eur=_round_eur(p_val) if p_val is not None else None,
                    current_eur=_round_eur(c_val) if c_val is not None else None,
                    delta_eur=delta,
                )
            )
    return changes


def _diff_exclusions(
    prev_excl: list[ExclusionClause],
    curr_excl: list[ExclusionClause],
) -> list[ExclusionChange]:
    def _key(item: ExclusionClause) -> tuple[str, str]:
        return (item.category.strip().lower(), item.summary.strip().lower())

    prev_map = {_key(e): e for e in prev_excl}
    curr_map = {_key(e): e for e in curr_excl}
    changes: list[ExclusionChange] = []

    for k in sorted(set(curr_map) - set(prev_map)):
        item = curr_map[k]
        changes.append(
            ExclusionChange(
                change_kind="added",
                category=item.category,
                summary=item.summary,
                severity=item.severity,
            )
        )
    for k in sorted(set(prev_map) - set(curr_map)):
        item = prev_map[k]
        changes.append(
            ExclusionChange(
                change_kind="removed",
                category=item.category,
                summary=item.summary,
                severity=item.severity,
            )
        )
    return changes


def _detect_branch_specific_traps(
    line_of_business: PolicyLineOfBusiness,
    cov_changes: list[CoverageChange],
    sub_changes: list[SublimitChange],
    excl_changes: list[ExclusionChange],
    ded_delta: Decimal | None,
) -> list[str]:
    """Detecta recortes y trampas típicas según ramo (`AUTO`, `HOME`, `HEALTH`, `LIFE`)."""
    alerts: list[str] = []
    if line_of_business == "AUTO":
        if ded_delta is not None and ded_delta > _ZERO:
            alerts.append(f"Trampa AUTO: la franquicia general sube +{ded_delta:.2f} EUR.")
        for cov in cov_changes:
            hay = f"{cov.coverage_key} {cov.name}".lower()
            if cov.change_kind in {"removed", "limit_decreased"} and any(
                k in hay for k in ("asistencia", "luna", "sustituc", "defensa", "robo", "incend")
            ):
                alerts.append(f"Trampa AUTO: {cov.details}")
    elif line_of_business == "HOME":
        for sub in sub_changes:
            sub_k = sub.key.lower()
            if (
                sub.delta_eur is not None
                and sub.delta_eur < _ZERO
                and any(k in sub_k for k in ("continente", "contenido"))
            ):
                alerts.append(
                    f"Trampa HOME (riesgo de infraseguro, art. 30 LCS): baja capital de "
                    f"'{sub.key}' en {sub.delta_eur:.2f} EUR."
                )
        for cov in cov_changes:
            hay = f"{cov.coverage_key} {cov.name}".lower()
            if cov.change_kind in {"removed", "limit_decreased"} and any(
                k in hay for k in ("agua", "tuberia", "tubería", "robo", "responsabilidad", "rc")
            ):
                alerts.append(f"Trampa HOME: {cov.details}")
    elif line_of_business == "HEALTH":
        if ded_delta is not None and ded_delta > _ZERO:
            alerts.append(
                f"Trampa HEALTH: sube el copago/franquicia general en +{ded_delta:.2f} EUR."
            )
        for cov in cov_changes:
            hay = f"{cov.coverage_key} {cov.name}".lower()
            if cov.change_kind in {"removed", "limit_decreased", "deductible_changed"} and any(
                k in hay for k in ("hospital", "cirug", "urgenc", "copago", "oncolog", "parto")
            ):
                alerts.append(f"Trampa HEALTH: {cov.details}")
        for exc in excl_changes:
            hay = f"{exc.category} {exc.summary}".lower()
            if exc.change_kind == "added" and any(
                k in hay for k in ("carencia", "preexist", "copago")
            ):
                alerts.append(f"Trampa HEALTH (nueva exclusión): {exc.summary}")
    elif line_of_business == "LIFE":
        for sub in sub_changes:
            sub_k = sub.key.lower()
            if (
                sub.delta_eur is not None
                and sub.delta_eur < _ZERO
                and any(k in sub_k for k in ("fallec", "muerte", "invalidez", "ipa", "vida"))
            ):
                alerts.append(
                    f"Trampa LIFE: se reduce el capital de '{sub.key}' en {sub.delta_eur:.2f} EUR."
                )
        for cov in cov_changes:
            hay = f"{cov.coverage_key} {cov.name}".lower()
            if cov.change_kind in {"removed", "limit_decreased"} and any(
                k in hay for k in ("fallec", "muerte", "invalidez", "ipa", "enfermedad")
            ):
                alerts.append(f"Trampa LIFE: {cov.details}")
        for exc in excl_changes:
            if exc.change_kind == "added":
                alerts.append(f"Trampa LIFE (nueva exclusión): {exc.summary}")
    return alerts


def compare_insurance_renewals(
    previous: InsurancePolicyExtracted,
    current: InsurancePolicyExtracted,
    *,
    reference_date: date | None = None,
    notice_date: date | None = None,
    source: str = "manual",
    warnings: list[str] | None = None,
) -> InsuranceRenewalComparisonResult:
    """Compara una póliza de renovación frente al año previo con cálculo estricto Decimal."""
    prev_pc = previous.particular_conditions
    curr_pc = current.particular_conditions

    prev_prem = _round_eur(prev_pc.annual_premium_eur.value)
    curr_prem = _round_eur(curr_pc.annual_premium_eur.value)
    delta_eur = _round_eur(curr_prem - prev_prem)
    delta_pct = _round_eur((delta_eur * _HUNDRED) / prev_prem) if prev_prem > _ZERO else None

    prev_ded = (
        _round_eur(prev_pc.general_deductible_eur.value)
        if prev_pc.general_deductible_eur is not None
        else None
    )
    curr_ded = (
        _round_eur(curr_pc.general_deductible_eur.value)
        if curr_pc.general_deductible_eur is not None
        else None
    )
    ded_delta = (
        _round_eur(curr_ded - prev_ded) if (prev_ded is not None and curr_ded is not None) else None
    )

    cov_changes = _diff_coverages(prev_pc.coverages, curr_pc.coverages)
    sub_changes = _diff_sublimits(
        {k: v.value for k, v in prev_pc.insured_capitals.items()},
        {k: v.value for k, v in curr_pc.insured_capitals.items()},
    )
    excl_changes = _diff_exclusions(
        previous.general_conditions.exclusions,
        current.general_conditions.exclusions,
    )

    target_expiry = (
        prev_pc.expiry_date.value
        if getattr(prev_pc, "expiry_date", None) is not None
        else curr_pc.expiry_date.value
    )
    deadlines = calculate_legal_deadlines(
        target_expiry,
        reference_date=reference_date,
    )

    has_regression = (
        any(c.change_kind in {"removed", "limit_decreased"} for c in cov_changes)
        or any(e.change_kind == "added" for e in excl_changes)
        or (ded_delta is not None and ded_delta > _ZERO)
        or any(
            c.change_kind == "deductible_changed"
            and c.current_deductible_eur is not None
            and c.previous_deductible_eur is not None
            and c.current_deductible_eur > c.previous_deductible_eur
            for c in cov_changes
        )
    )

    has_worsening = (delta_eur > _ZERO) or has_regression
    insurer_notice_violation = False
    insurer_notice_alert: str | None = None
    merged_warnings = list(
        dict.fromkeys([*(warnings or []), *previous.warnings, *current.warnings])
    )
    if (
        notice_date is not None
        and has_worsening
        and notice_date > deadlines.insurer_notice_deadline
    ):
        insurer_notice_violation = True
        insurer_notice_alert = (
            f"Posible incumplimiento del art. 22.3 LCS: la aseguradora notificó cambios "
            f"el {notice_date.isoformat()}, después del plazo legal de 2 meses "
            f"({deadlines.insurer_notice_deadline.isoformat()}) previo al vencimiento "
            f"({target_expiry.isoformat()}). Puedes exigir el mantenimiento de condiciones "
            "del año anterior o impugnar la prórroga."
        )
        merged_warnings.append(insurer_notice_alert)
    if deadlines.status == "WINDOW_CLOSED":
        action: RenewalActionRecommendation = "fuera_de_plazo"
        reason = (
            "El plazo ordinario de 1 mes del tomador (art. 22 LCS) ha vencido; verifica si la "
            f"aseguradora notificó la subida antes del {deadlines.insurer_notice_deadline}."
        )
        merged_warnings.append(
            "Ventana ordinaria de preaviso vencida (art. 22 Ley 50/1980). No obstante, si la "
            "aseguradora modificó condiciones sin 2 meses de preaviso, puedes impugnar la subida."
        )
    elif deadlines.status == "URGENT" and (
        (delta_pct is not None and delta_pct > Decimal("5.00")) or has_regression
    ):
        action = "cancelar_urgente"
        reason = (
            f"Quedan {deadlines.days_until_cancel_deadline} días para el límite de baja "
            f"({deadlines.policyholder_cancel_deadline}) y la renovación empeora precio "
            "o coberturas."
        )
    elif delta_eur > _ZERO or has_regression:
        action = "negociar"
        reason = (
            f"La renovación sube {delta_eur:+.2f} €"
            + (f" ({delta_pct:+.2f}%)" if delta_pct is not None else "")
            + (" y recorta coberturas/franquicias." if has_regression else ".")
            + f" Tienes hasta el {deadlines.policyholder_cancel_deadline} para oponerte."
        )
    else:
        action = "renovar"
        reason = "La prima se mantiene o baja sin recortes detectados en coberturas ni exclusiones."

    branch_traps = _detect_branch_specific_traps(
        curr_pc.line_of_business,
        cov_changes,
        sub_changes,
        excl_changes,
        ded_delta,
    )
    merged_warnings.extend(branch_traps)
    return InsuranceRenewalComparisonResult(
        line_of_business=curr_pc.line_of_business,
        insurer=curr_pc.insurer,
        previous_product=prev_pc.product_name,
        current_product=curr_pc.product_name,
        previous_expiry_date=prev_pc.expiry_date.value,
        current_expiry_date=curr_pc.expiry_date.value,
        premium_delta=PremiumDelta(
            previous_eur=prev_prem,
            current_eur=curr_prem,
            delta_eur=delta_eur,
            delta_pct=delta_pct,
        ),
        general_deductible_previous_eur=prev_ded,
        general_deductible_current_eur=curr_ded,
        general_deductible_delta_eur=ded_delta,
        coverage_changes=cov_changes,
        sublimit_changes=sub_changes,
        exclusion_changes=excl_changes,
        legal_deadlines=deadlines,
        notice_date=notice_date,
        insurer_notice_violation=insurer_notice_violation,
        insurer_notice_alert=insurer_notice_alert,
        branch_trap_alerts=branch_traps,
        action_recommendation=action,
        recommendation_reason=reason,
        source=source,
        assumptions=[
            "Preaviso legal calculado por meses naturales (art. 22 Ley 50/1980, LCS).",
            "Comparación estricta en Decimal (ROUND_HALF_UP).",
        ],
        warnings=list(dict.fromkeys(merged_warnings)),
    )
