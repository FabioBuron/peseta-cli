"""Contratos Pydantic v2 y utilidades de dominio para Gas Natural (RL.1/RL.2/RL.3)."""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.fiscal.rules import Territory

GasTariffType = Literal["TUR", "FREE_MARKET"]
GasPricingMode = Literal["tur", "fija", "indexada"]
GasCatalogSource = Literal["cnmc_live", "cnmc_mirror", "vps_lkg", "curated_fallback", "demo"]

DEFAULT_PCS_KWH_PER_M3 = Decimal("11.70")
_DECIMAL_ZERO = Decimal("0")
_CENT = Decimal("0.01")


class GasError(ValueError):
    """Error tipado de dominio para simulación y peajes de Gas Natural."""


def normalize_gas_toll(raw: str) -> GasToll:
    """Normaliza variantes habituales (RL1, RL.1, rl-2, 3) a RL1/RL2/RL3."""
    cleaned = raw.strip().upper().replace(".", "").replace("-", "").replace(" ", "")
    alias_map: dict[str, GasToll] = {
        "RL1": "RL1",
        "1": "RL1",
        "RL2": "RL2",
        "2": "RL2",
        "RL3": "RL3",
        "3": "RL3",
    }
    if cleaned in alias_map:
        return alias_map[cleaned]
    raise GasError(
        f"Peaje de gas no soportado: {raw!r}. Valores domésticos válidos: RL1, RL2 o RL3."
    )


def infer_gas_toll(annual_kwh: Decimal) -> tuple[GasToll, str | None]:
    """Infiere el peaje doméstico RL.1/RL.2/RL.3 según consumo anual en kWh."""
    if annual_kwh < _DECIMAL_ZERO:
        raise GasError("El consumo anual de gas no puede ser negativo.")
    if annual_kwh <= Decimal("5000"):
        return "RL1", None
    if annual_kwh <= Decimal("15000"):
        return "RL2", None
    if annual_kwh <= Decimal("50000"):
        return "RL3", None
    return (
        "RL3",
        "El consumo anual proyectado supera 50.000 kWh/año (tramo RL.4+); "
        "la comparativa se realiza sobre el peaje doméstico máximo RL3.",
    )


class GasConsumptionInput(BaseModel):
    """Entrada normalizada de periodo, consumo (kWh o m3 + PCS) y peaje de gas."""

    start_date: date
    end_date: date
    consumption_kwh: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)
    consumption_m3: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)
    pcs_kwh_per_m3: Decimal = Field(default=DEFAULT_PCS_KWH_PER_M3, gt=_DECIMAL_ZERO)
    current_toll: GasToll | None = None
    current_bill_eur: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)
    postal_code: str = "28013"
    meter_rental_eur: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)

    @model_validator(mode="after")
    def _validate_inputs(self) -> "GasConsumptionInput":
        if self.start_date > self.end_date:
            raise GasError(
                f"Periodo inválido: {self.start_date.isoformat()} > {self.end_date.isoformat()}."
            )
        if self.consumption_kwh is None and self.consumption_m3 is None:
            raise GasError("Debes indicar el consumo en kWh o en m3.")
        if self.consumption_kwh is not None and self.consumption_m3 is not None:
            raise GasError("Indica el consumo en kWh o en m3, no ambos simultáneamente.")
        return self

    @property
    def resolved_kwh(self) -> Decimal:
        """Devuelve el consumo en kWh convirtiendo m3 * PCS si aplica."""
        if self.consumption_kwh is not None:
            return self.consumption_kwh.quantize(_CENT, rounding=ROUND_HALF_UP)
        assert self.consumption_m3 is not None
        return (self.consumption_m3 * self.pcs_kwh_per_m3).quantize(_CENT, rounding=ROUND_HALF_UP)


class GasTariff(BaseModel):
    """Definición de tarifa de Gas Natural (TUR regulada o mercado libre)."""

    offer_id: str
    marketer: str
    tariff_name: str
    tariff_type: GasTariffType
    pricing_mode: GasPricingMode = "fija"
    toll: GasToll
    fixed_eur_month: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)
    fixed_eur_day: Decimal | None = Field(default=None, ge=_DECIMAL_ZERO)
    variable_eur_kwh: Decimal = Field(ge=_DECIMAL_ZERO)
    permanence_months: int = Field(default=0, ge=0)
    valid_from: date | None = None
    notes: str = ""
    is_local_only: bool = False
    territorial_scope: str = "nacional"
    allowed_territories: list[str] = Field(default_factory=list)
    allowed_provinces: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_fixed_term(self) -> "GasTariff":
        if self.fixed_eur_month is None and self.fixed_eur_day is None:
            raise GasError(
                f"La tarifa {self.offer_id!r} debe declarar fixed_eur_month o fixed_eur_day."
            )
        if self.tariff_type == "TUR" and self.pricing_mode == "fija":
            self.pricing_mode = "tur"
        return self


class GasSubperiodBreakdown(BaseModel):
    """Desglose fiscal exacto de un subperiodo continuo de gas natural."""

    start_date: date
    end_date: date
    days: int
    days_in_year: int
    kwh: Decimal
    fixed_eur: Decimal
    variable_eur: Decimal
    ieh_eur: Decimal
    meter_rental_eur: Decimal
    vat_rate: Decimal
    meter_rental_tax_rate: Decimal
    vat_eur: Decimal
    subtotal_eur: Decimal


class GasBillSimulationResult(BaseModel):
    """Resultado completo de la simulación determinista de una factura de gas."""

    tariff_id: str
    marketer: str
    tariff_name: str
    tariff_type: GasTariffType
    toll: GasToll
    start_date: date
    end_date: date
    billing_days: int
    territory: Territory
    total_kwh: Decimal
    fixed_eur: Decimal
    variable_eur: Decimal
    ieh_eur: Decimal
    meter_rental_eur: Decimal
    vat_eur: Decimal
    total_eur: Decimal
    annualized_eur: Decimal
    permanence_months: int = 0
    subperiods: list[GasSubperiodBreakdown]
    warnings: list[str] = Field(default_factory=list)


class GasTariffComparisonItem(BaseModel):
    """Fila comparativa ordenada de una tarifa de gas frente al escenario base."""

    rank: int
    offer_id: str
    marketer: str
    tariff_name: str
    tariff_type: GasTariffType
    toll: GasToll
    simulated_total_eur: Decimal
    annualized_eur: Decimal
    savings_period_eur: Decimal
    savings_annual_eur: Decimal
    permanence_months: int = 0


class GasSimulationOutput(BaseModel):
    """Contrato completo validado para la salida CLI --json y MCP de Gas Natural."""

    schema_version: str = "1.0"
    input_mode: Literal["demo", "kwh", "m3", "qr", "pdf_ai"]
    source: str
    catalog_source: GasCatalogSource = "curated_fallback"
    catalog_updated_at: datetime | None = None
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    cups_masked: str | None = None
    territory: Territory
    start_date: date
    end_date: date
    billing_days: int
    total_kwh: Decimal
    annualized_kwh: Decimal
    current_toll: GasToll
    inferred_toll: GasToll
    toll_mismatch: bool = False
    is_annual_projection: bool
    projection_note: str | None = None
    baseline_total_eur: Decimal
    baseline_annualized_eur: Decimal
    best_offer: GasTariffComparisonItem | None = None
    tur_offer: GasTariffComparisonItem | None = None
    comparisons: list[GasTariffComparisonItem]
    best_simulation: GasBillSimulationResult | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DemoGasScenario(BaseModel):
    """Escenario realista de gas RL.2 para ejecutar peseta gas simulate --demo offline."""

    scenario_name: str
    postal_code: str
    start_date: date
    end_date: date
    consumption_kwh: Decimal | None = None
    consumption_m3: Decimal | None = None
    pcs_kwh_per_m3: Decimal = DEFAULT_PCS_KWH_PER_M3
    current_toll: GasToll
    current_tariff: GasTariff
