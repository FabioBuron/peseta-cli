"""Calculadora determinista de franquicia y todo riesgo vs terceros en Decimal (sin red)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.fiscal.rules import round_eur
from peseta_core.insurance.models import InsuranceError

HIGH_PREMIUM_VALUE_RATIO_PCT = Decimal("12.0")
SCENARIO_HORIZONS_YEARS: tuple[int, ...] = (1, 3, 5)
SCENARIO_CLAIMS_COUNTS: tuple[int, ...] = (0, 1, 2)

_ZERO = Decimal("0")
_ONE_DP = Decimal("0.1")
_TWO_DP = Decimal("0.01")
_HUNDRED = Decimal("100")


class DeductibleScenarioRow(BaseModel):
    """Comparativa de coste acumulado en un horizonte (años) y número de partes culpables."""

    horizon_years: int
    at_fault_claims: int
    comprehensive_total_eur: Decimal
    deductible_total_eur: Decimal
    third_party_premium_only_eur: Decimal | None = None
    deductible_savings_vs_comprehensive_eur: Decimal
    cheaper_comprehensive_option: Literal["franquicia", "todo_riesgo", "empate"]


class InsuranceDeductibleAnalysisResult(BaseModel):
    """Contrato validado CLI --json y MCP para peseta seguros franquicia."""

    schema_version: str = "1.0"
    input_mode: Literal["demo", "manual"]
    source: str = "local:deductible_analyzer"
    comprehensive_premium_eur: Decimal
    deductible_premium_eur: Decimal
    deductible_amount_eur: Decimal
    third_party_premium_eur: Decimal | None = None
    vehicle_market_value_eur: Decimal | None = None
    annual_savings_deductible_vs_comprehensive_eur: Decimal
    annual_savings_third_party_vs_comprehensive_eur: Decimal | None = None
    annual_savings_third_party_vs_deductible_eur: Decimal | None = None
    break_even_years_no_claim: Decimal | None = None
    break_even_months_no_claim: int | None = None
    max_claims_5y_before_loss: Decimal | None = None
    comprehensive_pct_of_value: Decimal | None = None
    deductible_pct_of_value: Decimal | None = None
    high_premium_to_value_alert: bool = False
    scenarios: list[DeductibleScenarioRow]
    recommendation: str
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


_MAX_DECIMAL_INPUT = Decimal("10000000")


def _validate_positive_bounded(value: Decimal, label: str) -> None:
    if not value.is_finite() or value > _MAX_DECIMAL_INPUT:
        raise InsuranceError(f"{label} debe ser un importe finito y realista (<= 10.000.000 EUR).")
    if value <= _ZERO:
        raise InsuranceError(f"{label} debe ser mayor que 0 EUR.")


def analyze_insurance_deductible(
    *,
    comprehensive_premium_eur: Decimal,
    deductible_premium_eur: Decimal,
    deductible_amount_eur: Decimal,
    third_party_premium_eur: Decimal | None = None,
    vehicle_market_value_eur: Decimal | None = None,
    input_mode: Literal["demo", "manual"] = "manual",
) -> InsuranceDeductibleAnalysisResult:
    """Evalúa punto de equilibrio y escenarios 1/3/5 años con 0/1/2 partes culpables."""
    _validate_positive_bounded(comprehensive_premium_eur, "La prima a todo riesgo sin franquicia")
    _validate_positive_bounded(deductible_premium_eur, "La prima a todo riesgo con franquicia")
    _validate_positive_bounded(deductible_amount_eur, "El importe de la franquicia")
    if third_party_premium_eur is not None:
        _validate_positive_bounded(third_party_premium_eur, "La prima a terceros")
    if vehicle_market_value_eur is not None:
        _validate_positive_bounded(vehicle_market_value_eur, "El valor venal del vehículo")

    comp_p = round_eur(comprehensive_premium_eur)
    ded_p = round_eur(deductible_premium_eur)
    ded_amt = round_eur(deductible_amount_eur)
    tp_p = round_eur(third_party_premium_eur) if third_party_premium_eur is not None else None
    val_m = round_eur(vehicle_market_value_eur) if vehicle_market_value_eur is not None else None

    annual_diff = round_eur(comp_p - ded_p)
    tp_vs_comp = round_eur(comp_p - tp_p) if tp_p is not None else None
    tp_vs_ded = round_eur(ded_p - tp_p) if tp_p is not None else None

    assumptions: list[str] = [
        "Cálculo determinista sin probabilidades de siniestro inventadas ni recargos bonus-malus.",
        "La franquicia se aplica por cada parte culpable en daños propios.",
    ]
    warnings: list[str] = []

    if tp_p is not None:
        assumptions.append(
            "La modalidad a terceros ampliado no cubre la reparación de daños propios "
            "en siniestros culpables."
        )

    if annual_diff > _ZERO:
        be_years: Decimal | None = (ded_amt / annual_diff).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        be_months: int | None = int(
            (ded_amt * Decimal("12") / annual_diff).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        max_claims_5y: Decimal | None = ((annual_diff * Decimal("5")) / ded_amt).quantize(
            _TWO_DP, rounding=ROUND_HALF_UP
        )
    else:
        be_years = None
        be_months = None
        max_claims_5y = None
        warnings.append(
            "La prima con franquicia es igual o superior a la de todo riesgo sin franquicia; "
            "la opción con franquicia no ofrece ahorro anual."
        )

    comp_pct: Decimal | None = None
    ded_pct: Decimal | None = None
    high_ratio_alert = False
    if val_m is not None:
        comp_pct = ((comp_p * _HUNDRED) / val_m).quantize(_ONE_DP, rounding=ROUND_HALF_UP)
        ded_pct = ((ded_p * _HUNDRED) / val_m).quantize(_ONE_DP, rounding=ROUND_HALF_UP)
        if comp_pct >= HIGH_PREMIUM_VALUE_RATIO_PCT:
            high_ratio_alert = True
            warnings.append(
                f"La prima a todo riesgo sin franquicia supone el {comp_pct:.1f}% del valor "
                f"venal ({val_m:.0f} EUR, umbral {HIGH_PREMIUM_VALUE_RATIO_PCT:.0f}%). "
                "Valora franquicia o terceros ampliado."
            )

    scenarios: list[DeductibleScenarioRow] = []
    for years in SCENARIO_HORIZONS_YEARS:
        y_dec = Decimal(years)
        for claims in SCENARIO_CLAIMS_COUNTS:
            c_dec = Decimal(claims)
            comp_tot = round_eur(comp_p * y_dec)
            ded_tot = round_eur(ded_p * y_dec + ded_amt * c_dec)
            tp_tot = round_eur(tp_p * y_dec) if tp_p is not None else None
            diff_row = round_eur(comp_tot - ded_tot)
            winner: Literal["franquicia", "todo_riesgo", "empate"] = (
                "franquicia"
                if diff_row > _ZERO
                else ("todo_riesgo" if diff_row < _ZERO else "empate")
            )
            scenarios.append(
                DeductibleScenarioRow(
                    horizon_years=years,
                    at_fault_claims=claims,
                    comprehensive_total_eur=comp_tot,
                    deductible_total_eur=ded_tot,
                    third_party_premium_only_eur=tp_tot,
                    deductible_savings_vs_comprehensive_eur=diff_row,
                    cheaper_comprehensive_option=winner,
                )
            )

    if annual_diff <= _ZERO:
        recommendation = (
            "Con estas primas no compensa contratar franquicia: el todo riesgo sin franquicia "
            "es igual o más barato desde el primer día."
        )
    elif high_ratio_alert and tp_p is not None and tp_vs_comp is not None:
        recommendation = (
            f"Con prima TR igual al {comp_pct:.1f}% del valor venal, terceros ampliado ahorra "
            f"{tp_vs_comp:.2f} EUR/año frente a todo riesgo (asumiendo daños propios); si "
            f"prefieres cobertura total, la franquicia ahorra {annual_diff:.2f} EUR/año "
            f"(equilibrio: {be_years:.2f} años / ~{be_months} meses sin parte culpable)."
        )
    else:
        assert be_years is not None and be_months is not None
        recommendation = (
            f"La franquicia ahorra {annual_diff:.2f} EUR/año: compensa si das menos de "
            f"1 parte culpable cada {be_years:.2f} años (~{be_months} meses)."
        )

    return InsuranceDeductibleAnalysisResult(
        input_mode=input_mode,
        comprehensive_premium_eur=comp_p,
        deductible_premium_eur=ded_p,
        deductible_amount_eur=ded_amt,
        third_party_premium_eur=tp_p,
        vehicle_market_value_eur=val_m,
        annual_savings_deductible_vs_comprehensive_eur=annual_diff,
        annual_savings_third_party_vs_comprehensive_eur=tp_vs_comp,
        annual_savings_third_party_vs_deductible_eur=tp_vs_ded,
        break_even_years_no_claim=be_years,
        break_even_months_no_claim=be_months,
        max_claims_5y_before_loss=max_claims_5y,
        comprehensive_pct_of_value=comp_pct,
        deductible_pct_of_value=ded_pct,
        high_premium_to_value_alert=high_ratio_alert,
        scenarios=scenarios,
        recommendation=recommendation,
        assumptions=assumptions,
        warnings=warnings,
    )
