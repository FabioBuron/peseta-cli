"""Contratos Pydantic v2, excepciones y catálogo CPO para rutas en vehículo eléctrico (EV)."""

from __future__ import annotations

import unicodedata
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from peseta_core.fuel.models import GeoPoint

EvPriceSource = Literal["reve_live", "cpo_curated"]


class EvRouteError(ValueError):
    """Error estructurado y accionable del optimizador de rutas EV (sin tracebacks)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "EV_ROUTE_ERROR",
        hint: str = "Revisa la batería, el consumo, el SoC inicial o prueba con '--demo'.",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def _normalize_operator_key(raw: str) -> str:
    nfkd = unicodedata.normalize("NFKD", raw.strip().lower())
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in ascii_only).split())


class EvCpoTariffEntry(BaseModel):
    """Entrada curada de tarifa pública DC de un operador de recarga (CPO) en España."""

    cpo_id: str
    display_name: str
    aliases: list[str] = Field(default_factory=list)
    price_50kw_eur_kwh: Decimal = Field(gt=Decimal("0"))
    price_150kw_plus_eur_kwh: Decimal = Field(gt=Decimal("0"))
    price_source: EvPriceSource = "cpo_curated"
    requires_subscription: bool = False
    subscription_note: str = ""
    verified_at: date
    source_url: str

    def price_for_power(self, power_kw: Decimal) -> Decimal:
        """Devuelve el precio EUR/kWh según tramo de potencia DC (<150 kW vs >=150 kW)."""
        if power_kw >= Decimal("150"):
            return self.price_150kw_plus_eur_kwh
        return self.price_50kw_eur_kwh


class EvCpoCatalog(BaseModel):
    """Catálogo curado de tarifas públicas de recarga rápida DC en España."""

    version: str
    updated_at: date
    source: str
    default_home_electricity_eur_kwh: Decimal = Field(default=Decimal("0.15"), gt=Decimal("0"))
    default_combustion_fuel_type: str = "G95E5"
    default_combustion_price_eur_l: Decimal = Field(default=Decimal("1.55"), gt=Decimal("0"))
    operators: list[EvCpoTariffEntry]

    def match_operator(
        self,
        operator_name: str | None,
        power_kw: Decimal,
    ) -> tuple[EvCpoTariffEntry, Decimal]:
        """Resuelve el CPO y precio curado por potencia DC usando alias normalizados."""
        generic = next((op for op in self.operators if op.cpo_id == "generic_es"), None)
        if operator_name:
            norm_input = _normalize_operator_key(operator_name)
            if norm_input:
                # Preferir coincidencia más específica (alias más largo)
                best_entry: EvCpoTariffEntry | None = None
                best_len = -1
                for entry in self.operators:
                    if entry.cpo_id == "generic_es":
                        continue
                    candidates = [entry.display_name, *entry.aliases]
                    for alias in candidates:
                        norm_alias = _normalize_operator_key(alias)
                        if not norm_alias:
                            continue
                        is_match = norm_alias == norm_input or (
                            len(norm_alias) >= 3
                            and (
                                f" {norm_alias} " in f" {norm_input} "
                                or norm_input.startswith(f"{norm_alias} ")
                                or norm_input.endswith(f" {norm_alias}")
                                or norm_alias in norm_input
                            )
                        )
                        if is_match and len(norm_alias) > best_len:
                            best_len = len(norm_alias)
                            best_entry = entry
                if best_entry is not None:
                    return best_entry, best_entry.price_for_power(power_kw)
        if generic is not None:
            return generic, generic.price_for_power(power_kw)
        fallback = self.operators[-1]
        return fallback, fallback.price_for_power(power_kw)


class EvRouteRequest(BaseModel):
    """Petición de optimización de ruta con parada de recarga DC para vehículo eléctrico."""

    origin: str | None = Field(default=None, max_length=256)
    destination: str | None = Field(default=None, max_length=256)
    waypoints: list[str] = Field(default_factory=list, max_length=5)
    maps_url: str | None = Field(default=None, max_length=4096)
    bateria_kwh: Decimal = Field(gt=Decimal("0"), le=Decimal("250"))
    consumo_ev_kwh_100km: Decimal = Field(gt=Decimal("0"), le=Decimal("60"))
    potencia_max_dc_kw: Decimal = Field(gt=Decimal("0"), le=Decimal("500"))
    soc_inicial_pct: Decimal = Field(default=Decimal("80"), gt=Decimal("0"), le=Decimal("100"))
    margen_llegada_pct: Decimal = Field(default=Decimal("15"), ge=Decimal("5"), le=Decimal("50"))
    valor_tiempo_eur_h: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    round_trip: bool = False
    avoid_tolls: bool = False
    corridor_radius_m: int = Field(default=5000, ge=500, le=20000)

    @model_validator(mode="after")
    def _validate_route_inputs(self) -> EvRouteRequest:
        has_endpoints = bool(
            self.origin and self.origin.strip() and self.destination and self.destination.strip()
        )
        has_url = bool(self.maps_url and self.maps_url.strip())
        if not has_endpoints and not has_url:
            raise ValueError("Debe especificarse 'origin' y 'destination', o bien 'maps_url'.")
        return self


class EvChargerCandidate(BaseModel):
    """Punto de recarga rápida DC candidato proyectado sobre el corredor de la ruta."""

    charger_id: str
    name: str
    operator: str
    municipality: str = ""
    province: str = ""
    address: str = ""
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    max_power_kw: Decimal = Field(gt=Decimal("0"))
    connector_type: str = "CCS2"
    available_connectors: int | None = None
    total_connectors: int | None = None
    status: str | None = None
    price_eur_kwh: Decimal = Field(gt=Decimal("0"))
    price_source: EvPriceSource = "cpo_curated"
    leg_direction: Literal["outbound", "return"] | None = None
    route_progress: Decimal = Field(ge=Decimal("0"), le=Decimal("1"))
    distance_from_origin_km: Decimal = Field(ge=Decimal("0"))
    extra_km: Decimal = Field(ge=Decimal("0"))
    extra_min: Decimal = Field(ge=Decimal("0"))


class RankedEvStop(BaseModel):
    """Parada de recarga DC recomendada ordenada por coste neto real y tiempo total."""

    rank: int
    charger_id: str
    name: str
    operator: str
    municipality: str
    province: str
    address: str
    lat: float
    lon: float
    max_power_kw: Decimal
    effective_power_kw: Decimal
    curve_factor: Decimal
    connector_type: str
    price_eur_kwh: Decimal
    price_source: EvPriceSource
    leg_direction: Literal["outbound", "return"] | None = None
    route_progress: Decimal
    distance_from_origin_km: Decimal
    arrival_soc_pct: Decimal
    target_soc_pct: Decimal
    # SoC estimado al final del tramo que sale de esta parada (siguiente parada o destino final).
    destination_soc_pct: Decimal
    energy_added_kwh: Decimal
    charging_min: Decimal
    extra_km: Decimal
    extra_min: Decimal
    total_stop_min: Decimal
    charge_cost_eur: Decimal
    detour_energy_kwh: Decimal
    detour_energy_cost_eur: Decimal
    time_penalty_eur: Decimal
    net_cost_eur: Decimal
    estimated_savings_eur: Decimal
    google_maps_url: str
    apple_maps_url: str


class EvVsCombustionComparison(BaseModel):
    """Comparativa económica del mismo trayecto entre coche eléctrico y combustión."""

    ev_trip_energy_kwh: Decimal
    ev_home_energy_kwh: Decimal
    ev_home_price_eur_kwh: Decimal
    ev_home_cost_eur: Decimal
    ev_fast_charge_kwh: Decimal
    ev_fast_charge_cost_eur: Decimal
    ev_total_trip_cost_eur: Decimal
    ev_cost_per_100km_eur: Decimal
    combustion_fuel_type: str
    combustion_consumption_l_100km: Decimal
    combustion_price_eur_l: Decimal
    combustion_total_liters: Decimal
    combustion_total_trip_cost_eur: Decimal
    combustion_cost_per_100km_eur: Decimal
    ev_savings_eur: Decimal
    ev_savings_pct: Decimal


class EvRouteOptimizationResult(BaseModel):
    """Resultado completo y tipado de optimización de ruta EV (0, 1 o múltiples paradas DC)."""

    origin: GeoPoint
    destination: GeoPoint
    via_points: list[GeoPoint] = Field(default_factory=list)
    base_distance_km: Decimal
    base_duration_min: Decimal
    bateria_kwh: Decimal
    consumo_ev_kwh_100km: Decimal
    potencia_max_dc_kw: Decimal
    soc_inicial_pct: Decimal
    margen_llegada_pct: Decimal
    valor_tiempo_eur_h: Decimal
    round_trip: bool = False
    avoid_tolls: bool = False
    has_toll: bool | None = None
    toll_km: Decimal | None = None
    toll_roads: list[str] = Field(default_factory=list)
    stops_required: int = Field(ge=0)
    arrival_soc_without_stop_pct: Decimal
    total_trip_duration_min: Decimal
    candidate_count: int
    best_stop: RankedEvStop | None = None
    stops: list[RankedEvStop] = Field(default_factory=list)
    planned_stops: list[RankedEvStop] = Field(default_factory=list)
    final_destination_soc_pct: Decimal = Decimal("0.0")
    total_energy_added_kwh: Decimal = Decimal("0.00")
    total_charging_min: Decimal = Decimal("0.0")
    total_detour_km: Decimal = Decimal("0.00")
    total_detour_min: Decimal = Decimal("0.0")
    total_charge_cost_eur: Decimal = Decimal("0.00")
    total_net_cost_eur: Decimal = Decimal("0.00")
    google_maps_itinerary_url: str | None = None
    apple_maps_itinerary_url: str | None = None
    combustion_comparison: EvVsCombustionComparison
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


__all__ = [
    "EvChargerCandidate",
    "EvCpoCatalog",
    "EvCpoTariffEntry",
    "EvPriceSource",
    "EvRouteError",
    "EvRouteOptimizationResult",
    "EvRouteRequest",
    "EvVsCombustionComparison",
    "RankedEvStop",
]
