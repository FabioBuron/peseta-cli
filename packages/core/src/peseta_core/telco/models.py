"""Modelos Pydantic y errores para optimización combinatoria de telecomunicaciones en España."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

TelcoOfferKind = Literal["fiber_only", "mobile_only", "convergent"]
TelcoStrategyKind = Literal["convergent_single", "unbundled_single", "multi_operator_split"]
TelcoCommitmentRecommendation = Literal["switch_now", "wait_end_of_commitment", "stay_current"]
TelcoCatalogSource = Literal["cnmc_live", "vps_lkg", "curated_fallback", "demo"]
TelcoNetwork = Literal["movistar", "orange", "vodafone", "masorange", "digi", "adamo", "avatel"]
StreamingServiceId = Literal["netflix", "dazn", "prime", "max", "disney", "movistar_plus"]

VALID_TELCO_NETWORKS: tuple[TelcoNetwork, ...] = (
    "movistar",
    "orange",
    "vodafone",
    "masorange",
    "digi",
    "adamo",
    "avatel",
)

VALID_STREAMING_SERVICES: tuple[StreamingServiceId, ...] = (
    "netflix",
    "dazn",
    "prime",
    "max",
    "disney",
    "movistar_plus",
)

_TELCO_NETWORK_MAP: dict[str, TelcoNetwork] = {
    "movistar": "movistar",
    "telefonica": "movistar",
    "telefónica": "movistar",
    "orange": "orange",
    "vodafone": "vodafone",
    "masorange": "masorange",
    "másorange": "masorange",
    "masmovil": "masorange",
    "másmóvil": "masorange",
    "digi": "digi",
    "smart": "digi",
    "adamo": "adamo",
    "avatel": "avatel",
}

_STREAMING_SERVICE_MAP: dict[str, StreamingServiceId] = {
    "netflix": "netflix",
    "dazn": "dazn",
    "prime": "prime",
    "primevideo": "prime",
    "prime_video": "prime",
    "amazon": "prime",
    "amazon_prime": "prime",
    "max": "max",
    "hbo": "max",
    "hbomax": "max",
    "hbo_max": "max",
    "disney": "disney",
    "disney+": "disney",
    "disneyplus": "disney",
    "disney_plus": "disney",
    "movistar_plus": "movistar_plus",
    "movistar+": "movistar_plus",
    "movistarplus": "movistar_plus",
    "m+": "movistar_plus",
}


def normalize_streaming_services(raw: Sequence[str] | str | None) -> list[StreamingServiceId]:
    """Normaliza servicios de streaming aceptando texto separado por comas o lista."""
    if not raw:
        return []
    entries = [raw] if isinstance(raw, str) else list(raw)
    result: list[StreamingServiceId] = []
    for entry in entries:
        for token in entry.split(","):
            cleaned = token.strip().lower().replace("-", "_").replace(" ", "_")
            if not cleaned:
                continue
            mapped = _STREAMING_SERVICE_MAP.get(cleaned)
            if mapped is None:
                valid = ", ".join(VALID_STREAMING_SERVICES)
                raise TelcoError(
                    f"Servicio de streaming inválido '{token.strip()}'. Valores válidos: {valid}."
                )
            if mapped not in result:
                result.append(mapped)
    return result


def normalize_telco_networks(raw: Sequence[str] | None) -> list[TelcoNetwork]:
    """Normaliza filtros de red física aceptando valores repetidos o separados por comas."""
    if not raw:
        return []
    result: list[TelcoNetwork] = []
    for entry in raw:
        for token in entry.split(","):
            cleaned = token.strip().lower()
            if not cleaned:
                continue
            mapped = _TELCO_NETWORK_MAP.get(cleaned)
            if mapped is None:
                valid = ", ".join(VALID_TELCO_NETWORKS)
                raise TelcoError(
                    f"Red física inválida '{token.strip()}'. Valores válidos: {valid}."
                )
            if mapped not in result:
                result.append(mapped)
    return result


_MONEY_QUANT = Decimal("0.01")
_TWELVE = Decimal("12")

STRATEGY_LABELS: dict[TelcoStrategyKind, str] = {
    "convergent_single": "Convergente único operador",
    "unbundled_single": "Mismo operador sin paquete",
    "multi_operator_split": "Combinación multioperador",
}


class TelcoError(ValueError):
    """Error controlado de validación o factibilidad en optimización telco."""


def round_telco_eur(value: Decimal) -> Decimal:
    """Redondea importes monetarios a céntimos con ROUND_HALF_UP."""
    return value.quantize(_MONEY_QUANT, rounding=ROUND_HALF_UP)


class MobileLineRequirement(BaseModel):
    """Requisito mínimo de una línea móvil del hogar."""

    min_gb: int = Field(default=50, ge=0, le=2000)
    needs_5g: bool = False
    label: str = ""


class TelcoTariffOffer(BaseModel):
    """Oferta individual de fibra, móvil o paquete convergente (IVA incluido)."""

    offer_id: str = Field(min_length=1)
    operator: str = Field(min_length=1)
    tariff_name: str = Field(min_length=1)
    kind: TelcoOfferKind
    fiber_mbps: int = Field(default=0, ge=0, le=10000)
    included_mobile_lines: int = Field(default=0, ge=0, le=10)
    mobile_gb: int | None = Field(default=None, ge=0, le=5000)
    is_unlimited_gb: bool = False
    extra_mobile_line_eur_month: Decimal | None = Field(default=None, ge=Decimal("0"))
    extra_mobile_line_gb: int | None = Field(default=None, ge=0, le=5000)
    extra_mobile_line_unlimited: bool = False
    max_extra_lines: int = Field(default=0, ge=0, le=10)
    includes_landline: bool = False
    landline_addon_eur_month: Decimal | None = Field(default=None, ge=Decimal("0"))
    monthly_eur: Decimal = Field(ge=Decimal("0"))
    promo_monthly_eur: Decimal | None = Field(default=None, ge=Decimal("0"))
    promo_months: int = Field(default=0, ge=0, le=24)
    permanence_months: int = Field(default=0, ge=0, le=36)
    has_5g: bool = True
    network: TelcoNetwork | None = None
    fiber_network: TelcoNetwork | None = None
    mobile_network: TelcoNetwork | None = None
    notes: str = ""
    valid_from: date | None = None
    verified_at: date | None = None
    is_historical: bool = False
    included_streaming: list[str] = Field(default_factory=list)
    streaming_discount_eur_month: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))

    @model_validator(mode="after")
    def _validate_consistency(self) -> TelcoTariffOffer:
        if self.promo_monthly_eur is not None and self.promo_monthly_eur > self.monthly_eur:
            raise ValueError(
                f"promo_monthly_eur ({self.promo_monthly_eur}) no puede superar "
                f"monthly_eur ({self.monthly_eur}) en '{self.offer_id}'."
            )
        if self.promo_months > 0 and self.promo_monthly_eur is None:
            raise ValueError(f"promo_months > 0 requiere promo_monthly_eur en '{self.offer_id}'.")
        if self.kind == "mobile_only" and self.included_mobile_lines == 0:
            self.included_mobile_lines = 1
        if self.network is None and (
            self.fiber_network is not None or self.mobile_network is not None
        ):
            self.network = self.fiber_network or self.mobile_network
        return self

    def effective_networks(self) -> set[TelcoNetwork]:
        """Devuelve todas las redes físicas implicadas (fibra y/o móvil)."""
        if self.kind == "fiber_only":
            net = self.fiber_network or self.network
            return {net} if net is not None else set()
        if self.kind == "mobile_only":
            net = self.mobile_network or self.network
            return {net} if net is not None else set()
        result: set[TelcoNetwork] = set()
        f_net = self.fiber_network or self.network
        m_net = self.mobile_network or self.network
        if f_net is not None:
            result.add(f_net)
        if m_net is not None:
            result.add(m_net)
        return result

    def year1_base_eur(self) -> Decimal:
        """Coste base de los primeros 12 meses aplicando promoción si existe."""
        if self.promo_monthly_eur is None or self.promo_months <= 0:
            return round_telco_eur(self.monthly_eur * _TWELVE)
        promo_m = min(self.promo_months, 12)
        regular_m = 12 - promo_m
        return round_telco_eur(self.promo_monthly_eur * promo_m + self.monthly_eur * regular_m)

    def definitive_annual_base_eur(self) -> Decimal:
        """Coste anualizado definitivo (mes 13+, sin promociones)."""
        return round_telco_eur(self.monthly_eur * _TWELVE)


class StreamingServiceOffer(BaseModel):
    """Suscripción mensual independiente de streaming/TV en España (IVA incluido)."""

    service_id: StreamingServiceId
    display_name: str = Field(min_length=1)
    tier_name: str = Field(min_length=1)
    monthly_eur: Decimal = Field(ge=Decimal("0"))
    verified_at: date
    source_url: str = Field(min_length=1)
    notes: str = ""


class StreamingCatalogData(BaseModel):
    """Catálogo público curado de suscripciones independientes de streaming/TV."""

    version: str = Field(min_length=1)
    updated_at: date
    source: str = Field(min_length=1)
    notes: str = ""
    services: list[StreamingServiceOffer] = Field(min_length=1)


class TelcoCatalogData(BaseModel):
    """Catálogo completo de tarifas de telecomunicaciones en España."""

    version: str = Field(min_length=1)
    updated_at: date
    source: str = Field(min_length=1)
    notes: str = ""
    offers: list[TelcoTariffOffer] = Field(min_length=1)


class TelcoOptimizationRequest(BaseModel):
    """Parámetros de entrada para el optimizador combinatorio de telecomunicaciones."""

    min_fiber_mbps: int = Field(default=600, ge=0, le=10000)
    mobile_lines: list[MobileLineRequirement] = Field(
        default_factory=lambda: [MobileLineRequirement(min_gb=50)]
    )
    needs_landline: bool = False
    requires_5g: bool = False
    no_permanence_only: bool = False
    include_promos: bool = False
    include_historical: bool = False
    networks: list[TelcoNetwork] = Field(default_factory=list)
    excluded_networks: list[TelcoNetwork] = Field(default_factory=list)
    single_operator_only: bool = False
    streaming_services: list[StreamingServiceId] = Field(default_factory=list)
    current_monthly_eur: Decimal | None = Field(default=None, gt=Decimal("0"))
    cancellation_penalty_eur: Decimal | None = Field(default=None, ge=Decimal("0"))
    remaining_commitment_months: int | None = Field(default=None, ge=0, le=60)
    fixed_penalty: bool = False
    max_combinations: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_line_count(self) -> TelcoOptimizationRequest:
        if len(self.mobile_lines) > 10:
            raise TelcoError("El optimizador exacto admite entre 0 y 10 líneas móviles.")
        if self.min_fiber_mbps == 0 and not self.mobile_lines:
            raise TelcoError("Indica velocidad de fibra (>0 Mbps) o al menos una línea móvil.")
        overlap = sorted(set(self.networks) & set(self.excluded_networks))
        if overlap:
            raise TelcoError(
                f"No puedes incluir y excluir la misma red física a la vez: {', '.join(overlap)}."
            )
        if (
            self.cancellation_penalty_eur is not None
            and self.cancellation_penalty_eur > Decimal("0")
            and self.current_monthly_eur is None
        ):
            raise TelcoError(
                "Para simular permanencia (--penalizacion-baja) debes indicar tu cuota actual "
                "(--importe-actual / --actual)."
            )
        if self.remaining_commitment_months is not None and (
            self.cancellation_penalty_eur is None or self.cancellation_penalty_eur == Decimal("0")
        ):
            raise TelcoError("Indica --penalizacion-baja (> 0) junto con --meses-permanencia.")
        return self


class TelcoLineAssignment(BaseModel):
    """Asignación óptima de una línea móvil del usuario a una oferta o línea adicional."""

    line_index: int = Field(ge=0)
    required_gb: int = Field(ge=0)
    offer_id: str
    operator: str
    tariff_name: str
    allocation_kind: Literal["included_in_bundle", "convergent_extra_line", "standalone_mobile"]
    monthly_eur: Decimal
    first_year_total_eur: Decimal
    definitive_annual_eur: Decimal
    offered_gb: int | None = None
    is_unlimited_gb: bool = False


class TelcoCombination(BaseModel):
    """Combinación completa evaluada de fibra, fijo y líneas móviles."""

    combo_id: str
    strategy: TelcoStrategyKind
    strategy_label: str
    primary_operator: str
    operators: list[str]
    operator_count: int = Field(ge=1)
    fiber_offer: TelcoTariffOffer | None = None
    landline_addon_eur_month: Decimal = Decimal("0.00")
    line_assignments: list[TelcoLineAssignment] = Field(default_factory=list)
    included_streaming: list[str] = Field(default_factory=list)
    standalone_streaming_services: list[str] = Field(default_factory=list)
    standalone_streaming_eur_month: Decimal = Decimal("0.00")
    streaming_discount_applied_eur_month: Decimal = Decimal("0.00")
    first_year_monthly_avg_eur: Decimal
    first_year_total_eur: Decimal
    definitive_monthly_eur: Decimal
    definitive_annual_eur: Decimal
    promo_savings_year1_eur: Decimal
    max_permanence_months: int = Field(ge=0)
    effective_rank_annual_eur: Decimal
    savings_vs_current_annual_eur: Decimal | None = None
    notes: list[str] = Field(default_factory=list)


class TelcoCommitmentAnalysis(BaseModel):
    """Análisis económico de penalización por permanencia: cambiar hoy vs esperar."""

    current_monthly_eur: Decimal
    best_offer_monthly_eur: Decimal
    monthly_savings_eur: Decimal
    cancellation_penalty_eur: Decimal
    remaining_commitment_months: int | None = None
    fixed_penalty: bool = False
    estimated_monthly_penalty_decay_eur: Decimal | None = None
    break_even_months: Decimal | None = None
    switch_now_net_12m_eur: Decimal
    switch_now_net_24m_eur: Decimal
    wait_net_12m_eur: Decimal | None = None
    wait_net_24m_eur: Decimal | None = None
    net_advantage_switch_now_vs_wait_eur: Decimal | None = None
    recommendation: TelcoCommitmentRecommendation
    proration_note: str
    summary: str


class TelcoOptimizationOutput(BaseModel):
    """Salida JSON estructurada y versionada del optimizador `peseta telco`."""

    schema_version: str = "1.0"
    input_mode: Literal["demo", "manual"] = "manual"
    catalog_source: TelcoCatalogSource = "curated_fallback"
    catalog_updated_at: datetime | None = None
    degraded_mode: bool = False
    source: str
    request: TelcoOptimizationRequest
    best_overall: TelcoCombination
    best_single_operator: TelcoCombination | None = None
    best_split: TelcoCombination | None = None
    split_vs_single_annual_delta_eur: Decimal | None = None
    annual_savings_eur: Decimal
    commitment_analysis: TelcoCommitmentAnalysis | None = None
    top_combinations: list[TelcoCombination]
    candidate_count_evaluated: int = Field(ge=1)
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
