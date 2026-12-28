"""Contratos Pydantic v2 y excepciones para el optimizador hipotecario local-first."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, RootModel

EuriborSource = Literal[
    "bde_live",
    "bde_live:cache",
    "bde_live:stale_cache",
    "bde_mirror",
    "bde_curated",
    "user_override",
]
MortgageModality = Literal["variable", "fija"]
NewMortgageModality = Literal["fija", "mixta", "variable"]


class MortgageError(ValueError):
    """Error estructurado y accionable del módulo hipotecario (sin tracebacks)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MORTGAGE_ERROR",
        hint: str = "Revisa capital, TIN, plazo y comisiones o prueba con '--demo'.",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


class EuriborSnapshot(BaseModel):
    """Referencia de Euríbor a 12 meses (media mensual oficial BdE + último dato diario)."""

    rate_pct: Decimal = Field(ge=Decimal("0"), le=Decimal("25"))
    reference_period: str
    latest_daily_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("25"))
    latest_daily_date: date | None = None
    source: EuriborSource
    verified_at: date
    source_url: str


class BonusProductInput(BaseModel):
    """Producto vinculado bancario que bonifica el TIN de una hipoteca."""

    name: str = Field(min_length=1, max_length=80)
    bank_annual_cost_eur: Decimal = Field(ge=Decimal("0"))
    external_annual_cost_eur: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    tin_discount_pct: Decimal = Field(gt=Decimal("0"), le=Decimal("5.0"))


class BonusProductEvaluation(BaseModel):
    """Evaluación marginal y de ciclo de vida de un producto vinculado."""

    name: str
    bank_annual_cost_eur: Decimal
    external_annual_cost_eur: Decimal
    annual_overcost_eur: Decimal
    tin_discount_pct: Decimal
    year1_interest_saved_eur: Decimal
    year1_net_benefit_eur: Decimal
    lifetime_interest_saved_eur: Decimal
    lifetime_net_benefit_eur: Decimal
    switch_off_after_year: int | None = None
    verdict: Literal["COMPENSA", "NO_COMPENSA", "NEUTRO"]
    recommended_keep: bool


class MortgageBonusAnalysisResult(BaseModel):
    """Resultado de `peseta hipoteca bonificaciones` (combinación óptima exacta)."""

    analysis_type: Literal["bonificaciones"] = "bonificaciones"
    capital_eur: Decimal
    plazo_meses: int
    base_tin_unbonused_pct: Decimal
    current_status: Literal["bonificada", "sin_bonificar"]
    tin_current_pct: Decimal
    tin_optimal_pct: Decimal
    tae_current_pct: Decimal
    tae_optimal_pct: Decimal
    monthly_payment_current_eur: Decimal
    monthly_payment_optimal_eur: Decimal
    annual_total_cost_all_bonuses_eur: Decimal
    annual_total_cost_no_bonuses_eur: Decimal
    annual_total_cost_optimal_eur: Decimal
    lifetime_total_cost_all_bonuses_eur: Decimal
    lifetime_total_cost_no_bonuses_eur: Decimal
    lifetime_total_cost_optimal_eur: Decimal
    estimated_annual_savings_eur: Decimal
    total_lifetime_savings_eur: Decimal
    recommended_products: list[str] = Field(default_factory=list)
    drop_products: list[str] = Field(default_factory=list)
    products: list[BonusProductEvaluation] = Field(default_factory=list)
    recommendation: str
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PrepaymentStrategySummary(BaseModel):
    """Resumen de amortización parcial anticipada (reducir cuota o reducir plazo)."""

    strategy: Literal["cuota", "plazo"]
    new_monthly_payment_eur: Decimal
    monthly_relief_eur: Decimal
    new_remaining_months: int
    months_saved: int
    total_interest_before_eur: Decimal
    total_interest_after_eur: Decimal
    gross_interest_saved_eur: Decimal
    fee_eur: Decimal
    net_savings_eur: Decimal
    annualized_savings_eur: Decimal


class AlternativeInvestmentComparison(BaseModel):
    """Comparativa frente a invertir el importe en alternativa tras IRPF del ahorro."""

    gross_yield_pct: Decimal
    effective_irpf_pct: Decimal
    net_yield_pct: Decimal
    year1_net_return_eur: Decimal
    horizon_net_return_eur: Decimal
    prefer_investment: bool
    summary: str


class MortgagePrepaymentResult(BaseModel):
    """Resultado de `peseta hipoteca amortizar` (LCCI Ley 5/2019 + IRPF del ahorro)."""

    analysis_type: Literal["amortizar"] = "amortizar"
    capital_pendiente_eur: Decimal
    tin_pct: Decimal
    plazo_meses: int
    importe_amortizar_eur: Decimal
    tipo_hipoteca: MortgageModality
    anios_transcurridos: int
    applied_fee_pct: Decimal
    legal_fee_cap_pct: Decimal
    fee_eur: Decimal
    current_monthly_payment_eur: Decimal
    reduce_payment: PrepaymentStrategySummary
    reduce_term: PrepaymentStrategySummary
    term_vs_payment_extra_savings_eur: Decimal
    alternative_investment: AlternativeInvestmentComparison | None = None
    recommended_action: Literal["AMORTIZAR_PLAZO", "AMORTIZAR_CUOTA", "INVERTIR_ALTERNATIVA"]
    estimated_annual_savings_eur: Decimal
    recommendation: str
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class EuriborSensitivityRow(BaseModel):
    """Escenario de sensibilidad ante movimientos de +/-1 punto porcentual del Euríbor."""

    euribor_pct: Decimal
    current_monthly_payment_eur: Decimal
    new_monthly_payment_eur: Decimal
    net_lifetime_savings_eur: Decimal


class MortgageSwitchResult(BaseModel):
    """Resultado de `peseta hipoteca cambiar` (subrogación / novación)."""

    analysis_type: Literal["cambiar"] = "cambiar"
    capital_pendiente_eur: Decimal
    plazo_meses: int
    current_modality: MortgageModality
    current_tin_pct: Decimal
    current_spread_pct: Decimal | None = None
    new_modality: NewMortgageModality
    new_initial_tin_pct: Decimal
    new_fixed_years: int = 0
    new_post_fixed_spread_pct: Decimal | None = None
    euribor: EuriborSnapshot | None = None
    current_monthly_payment_eur: Decimal
    new_initial_monthly_payment_eur: Decimal
    new_post_fixed_monthly_payment_eur: Decimal | None = None
    monthly_savings_year1_eur: Decimal
    estimated_annual_savings_eur: Decimal
    current_total_interest_eur: Decimal
    new_total_interest_eur: Decimal
    gross_interest_savings_eur: Decimal
    appraisal_cost_eur: Decimal
    switch_fee_eur: Decimal
    other_costs_eur: Decimal
    total_switch_costs_eur: Decimal
    legal_switch_fee_cap_pct: Decimal
    net_lifetime_savings_eur: Decimal
    break_even_months: int | None = None
    verdict: Literal["COMPENSA_CAMBIAR", "NO_COMPENSA", "NEUTRO"]
    recommendation: str
    sensitivity: list[EuriborSensitivityRow] = Field(default_factory=list)
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


MortgageOutputPayload = (
    MortgageBonusAnalysisResult | MortgagePrepaymentResult | MortgageSwitchResult
)


class MortgageOutputDocument(RootModel[MortgageOutputPayload]):
    """Envoltorio polimórfico para JSON Schema y `peseta describe hipoteca --json`."""


__all__ = [
    "AlternativeInvestmentComparison",
    "BonusProductEvaluation",
    "BonusProductInput",
    "EuriborSensitivityRow",
    "EuriborSnapshot",
    "EuriborSource",
    "MortgageBonusAnalysisResult",
    "MortgageError",
    "MortgageModality",
    "MortgageOutputDocument",
    "MortgageOutputPayload",
    "MortgagePrepaymentResult",
    "MortgageSwitchResult",
    "NewMortgageModality",
    "PrepaymentStrategySummary",
]
