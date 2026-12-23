"""Contratos Pydantic v2 deterministas para auditoría de pólizas y facturas PDF."""

from datetime import date, datetime
from decimal import Decimal
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from peseta_core.fiscal.gas_rules import GasToll

PolicyLineOfBusiness = Literal["AUTO", "HOME", "HEALTH", "LIFE"]
NoticeWindowStatus = Literal["SAFE", "URGENT", "WINDOW_CLOSED"]
ExclusionSeverity = Literal["high", "medium", "low"]

T = TypeVar("T")


class InsuranceError(ValueError):
    """Error tipado de dominio para auditoría y comparación determinista de pólizas."""


_LINE_ALIASES: dict[str, PolicyLineOfBusiness] = {
    "auto": "AUTO",
    "coche": "AUTO",
    "vehiculo": "AUTO",
    "vehículo": "AUTO",
    "home": "HOME",
    "hogar": "HOME",
    "vivienda": "HOME",
    "health": "HEALTH",
    "salud": "HEALTH",
    "medico": "HEALTH",
    "médico": "HEALTH",
    "life": "LIFE",
    "vida": "LIFE",
    "fallecimiento": "LIFE",
}


def normalize_line_of_business(raw: str) -> PolicyLineOfBusiness:
    """Normaliza el ramo de seguro a AUTO, HOME, HEALTH o LIFE."""
    key = raw.strip().lower()
    if key in _LINE_ALIASES:
        return _LINE_ALIASES[key]
    raise InsuranceError(
        f"Ramo de seguro no soportado: {raw!r}. "
        "Usa 'auto', 'home'/'hogar', 'health'/'salud' o 'life'/'vida'."
    )


class GroundedField(BaseModel, Generic[T]):
    """Dato extraído de un documento PDF con cita literal y página obligatorias."""

    value: T
    source_quote: str = Field(min_length=1)
    page_number: int = Field(ge=1)


class CoverageItem(BaseModel):
    """Cobertura individual declarada en Condiciones Particulares."""

    coverage_key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    included: bool = True
    insured_capital_eur: GroundedField[Decimal] | None = None
    deductible_eur: GroundedField[Decimal] | None = None
    limit_notes: str = ""
    source_quote: str = Field(min_length=1)
    page_number: int = Field(ge=1)


class ExclusionClause(BaseModel):
    """Exclusión relevante o limitación detectada en Condiciones Generales."""

    category: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    severity: ExclusionSeverity = "medium"
    source_quote: str = Field(min_length=1)
    page_number: int = Field(ge=1)


class PolicyParticularConditions(BaseModel):
    """Bloque de Condiciones Particulares (prima, fechas, capitales y coberturas)."""

    insurer: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    line_of_business: PolicyLineOfBusiness
    policy_label: str = ""
    annual_premium_eur: GroundedField[Decimal]
    expiry_date: GroundedField[date]
    start_date: GroundedField[date] | None = None
    general_deductible_eur: GroundedField[Decimal] | None = None
    insured_capitals: dict[str, GroundedField[Decimal]] = Field(default_factory=dict)
    coverages: list[CoverageItem] = Field(default_factory=list)


class PolicyGeneralConditions(BaseModel):
    """Bloque de Condiciones Generales (exclusiones, carencias y sublímites)."""

    exclusions: list[ExclusionClause] = Field(default_factory=list)
    waiting_periods: list[GroundedField[str]] = Field(default_factory=list)
    special_limits: list[GroundedField[str]] = Field(default_factory=list)


class InsurancePolicyExtracted(BaseModel):
    """Póliza de seguro estructurada y anclada con citas por página (sin PII)."""

    particular_conditions: PolicyParticularConditions
    general_conditions: PolicyGeneralConditions = Field(default_factory=PolicyGeneralConditions)
    warnings: list[str] = Field(default_factory=list)


class LegalNoticeDeadlines(BaseModel):
    """Plazos legales deterministas de preaviso (art. 22 Ley 50/1980)."""

    expiry_date: date
    reference_date: date
    policyholder_cancel_deadline: date
    insurer_notice_deadline: date
    days_until_cancel_deadline: int
    days_until_insurer_notice_deadline: int
    status: NoticeWindowStatus
    legal_reference: str = "Art. 22 Ley 50/1980, de 8 de octubre, de Contrato de Seguro"


class GroundingCheckItem(BaseModel):
    """Resultado individual de verificación literal de cita en una página PDF."""

    field_path: str
    page_number: int
    source_quote: str
    verified: bool
    reason: str | None = None


class GroundingReport(BaseModel):
    """Informe completo de verificación determinista de citas sobre páginas del PDF."""

    total_checked: int
    verified_count: int
    failed_count: int
    all_verified: bool
    verified_items: list[GroundingCheckItem] = Field(default_factory=list)
    failed_items: list[GroundingCheckItem] = Field(default_factory=list)


class PolicyComparisonItem(BaseModel):
    """Resultado comparativo determinista de un presupuesto frente a la póliza actual."""

    rank: int
    quote_id: str
    insurer: str
    product_name: str
    annual_premium_eur: Decimal
    premium_diff_eur: Decimal
    annual_savings_eur: Decimal
    general_deductible_eur: Decimal | None = None
    deductible_diff_eur: Decimal | None = None
    dropped_coverages: list[str] = Field(default_factory=list)
    added_coverages: list[str] = Field(default_factory=list)
    reduced_capitals: list[str] = Field(default_factory=list)
    new_exclusions_count: int = 0
    high_severity_exclusions: list[ExclusionClause] = Field(default_factory=list)
    coverage_alerts: list[str] = Field(default_factory=list)
    has_coverage_trap: bool = False
    policy: InsurancePolicyExtracted


class InsuranceAuditResult(BaseModel):
    """Contrato completo validado para la auditoría y comparativa de pólizas."""

    schema_version: str = "1.0"
    line_of_business: PolicyLineOfBusiness
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    current_policy: InsurancePolicyExtracted
    legal_deadlines: LegalNoticeDeadlines
    comparisons: list[PolicyComparisonItem] = Field(default_factory=list)
    best_quote: PolicyComparisonItem | None = None
    best_annual_savings_eur: Decimal = Decimal("0.00")
    grounding_verified: bool = True
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DemoInsuranceScenario(BaseModel):
    """Escenario completo de demostración para auditoría de seguros offline."""

    scenario_name: str
    reference_date: date
    current_policy: InsurancePolicyExtracted
    current_pages: dict[int, str]
    quotes: list[InsurancePolicyExtracted]
    quote_pages: list[dict[int, str]]


class InvoicePdfExtracted(BaseModel):
    """Extracción estructurada de factura eléctrica 2.0TD sin QR (con grounding, sin PII)."""

    tariff_code: Literal["2.0TD"] = "2.0TD"
    postal_code: GroundedField[str] | None = None
    start_date: GroundedField[date]
    end_date: GroundedField[date]
    contracted_power_p1_kw: GroundedField[Decimal]
    contracted_power_p2_kw: GroundedField[Decimal]
    consumption_p1_kwh: GroundedField[Decimal]
    consumption_p2_kwh: GroundedField[Decimal]
    consumption_p3_kwh: GroundedField[Decimal]
    billed_total_eur: GroundedField[Decimal]
    meter_rental_eur: GroundedField[Decimal] | None = None
    bono_social_active: bool = False
    warnings: list[str] = Field(default_factory=list)


class GasInvoicePdfExtracted(BaseModel):
    """Extracción estructurada de factura de gas natural sin QR (con grounding, sin PII)."""

    postal_code: GroundedField[str] | None = None
    start_date: GroundedField[date]
    end_date: GroundedField[date]
    consumption_kwh: GroundedField[Decimal]
    billed_total_eur: GroundedField[Decimal] | None = None
    meter_rental_eur: GroundedField[Decimal] | None = None
    declared_toll: GasToll | None = None
    warnings: list[str] = Field(default_factory=list)
