"""Contratos Pydantic v2 y excepciones para optimización de carburantes en ruta."""

import unicodedata
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from peseta_core.fuel_errors import FuelError, MapUrlParseError

FuelType = Literal["G95E5", "G98E5", "GOA", "GOA_PLUS", "GLP"]
PriceTrendLabel = Literal["barata hoy", "en media", "cara hoy"]

_FUEL_ALIASES: dict[str, FuelType] = {
    "g95": "G95E5",
    "g95e5": "G95E5",
    "95": "G95E5",
    "e5": "G95E5",
    "gasolina": "G95E5",
    "gasolina95": "G95E5",
    "gasolina95e5": "G95E5",
    "gasolina95e10": "G95E5",
    "sinplomo": "G95E5",
    "sinplomo95": "G95E5",
    "sp95": "G95E5",
    "g98": "G98E5",
    "g98e5": "G98E5",
    "98": "G98E5",
    "gasolina98": "G98E5",
    "gasolina98e5": "G98E5",
    "sinplomo98": "G98E5",
    "sp98": "G98E5",
    "goa": "GOA",
    "diesel": "GOA",
    "diesela": "GOA",
    "gasoil": "GOA",
    "gasoila": "GOA",
    "gasoleo": "GOA",
    "gasoleoa": "GOA",
    "goa_plus": "GOA_PLUS",
    "goaplus": "GOA_PLUS",
    "goa+": "GOA_PLUS",
    "diesel+": "GOA_PLUS",
    "dieselplus": "GOA_PLUS",
    "dieselpremium": "GOA_PLUS",
    "gasoil+": "GOA_PLUS",
    "gasoila+": "GOA_PLUS",
    "gasoleo+": "GOA_PLUS",
    "gasoleoa+": "GOA_PLUS",
    "glp": "GLP",
    "autogas": "GLP",
    "lpg": "GLP",
}


def normalize_fuel_type(raw: str) -> FuelType:
    """Normaliza alias habituales españoles al código estándar de combustible."""
    nfkd = unicodedata.normalize("NFKD", raw.strip().lower())
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    key = "".join(ch for ch in ascii_only if ch.isalnum() or ch in {"+", "_"})
    resolved = _FUEL_ALIASES.get(key)
    if resolved is None:
        raise FuelError(
            f"Tipo de combustible no soportado: {raw!r}. "
            "Valores válidos: G95E5, G98E5, GOA, GOA_PLUS, GLP."
        )
    return resolved


class GeoPoint(BaseModel):
    """Coordenada geográfica WGS84 opcionalmente etiquetada."""

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    label: str | None = None


class FuelRouteRequest(BaseModel):
    """Petición de optimización de repostaje sobre una ruta en España."""

    origin: str | None = Field(default=None, max_length=256)
    destination: str | None = Field(default=None, max_length=256)
    waypoints: list[str] = Field(default_factory=list, max_length=5)
    maps_url: str | None = Field(default=None, max_length=4096)
    fuel_type: FuelType = "G95E5"
    liters_to_refuel: Decimal = Field(default=Decimal("40"), gt=Decimal("0"))
    consumption_l_per_100km: Decimal = Field(default=Decimal("6.5"), gt=Decimal("0"))
    remaining_range_km: Decimal | None = Field(default=None, gt=Decimal("0"))
    tank_capacity_l: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("250"))
    initial_fuel_pct: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("100"))
    reserve_margin_pct: int | None = Field(default=None, ge=5, le=40)
    arrival_fuel_pct: int | None = Field(default=None, ge=5, le=50)
    exclude_low_cost: bool = False
    major_brands_only: bool = False
    include_brands: list[str] = Field(default_factory=list)
    exclude_brands: list[str] = Field(default_factory=list)
    brand_discounts: dict[str, str] = Field(default_factory=dict)
    round_trip: bool = False
    avoid_tolls: bool = False
    corridor_radius_m: int = Field(default=4000, ge=500, le=20000)
    time_value_eur_h: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    max_stops: int | None = Field(default=None, ge=1, le=20)
    stop_penalty_eur: Decimal = Field(default=Decimal("2.00"), ge=Decimal("0"))

    @model_validator(mode="after")
    def _validate_route_inputs(self) -> "FuelRouteRequest":
        has_endpoints = bool(
            self.origin and self.origin.strip() and self.destination and self.destination.strip()
        )
        has_url = bool(self.maps_url and self.maps_url.strip())
        if not has_endpoints and not has_url:
            raise ValueError("Debe especificarse 'origin' y 'destination', o bien 'maps_url'.")
        return self


class StationCandidate(BaseModel):
    """Estación candidata con métricas de desvío real calculadas por routing."""

    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str = ""
    schedule: str = "L-D: 24H"
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    price_eur_l: Decimal = Field(gt=Decimal("0"))
    pump_price_eur_l: Decimal | None = None
    discount_applied_eur_l: Decimal = Decimal("0.000")
    leg_direction: Literal["outbound", "return"] | None = None
    route_progress: Decimal = Field(ge=Decimal("0"), le=Decimal("1"))
    distance_from_origin_km: Decimal = Field(ge=Decimal("0"))
    extra_km: Decimal = Field(ge=Decimal("0"))
    extra_min: Decimal = Field(ge=Decimal("0"))


class StationPriceTrend(BaseModel):
    """Tendencia local de precios (7/30 días) calculada desde SQLite para una estación."""

    days_observed: int = Field(ge=3)
    avg_7d: Decimal
    avg_30d: Decimal
    delta_vs_avg_eur_l: Decimal
    label: PriceTrendLabel


def compute_station_price_trend(
    current_price_eur_l: Decimal,
    history_rows: Sequence[tuple[date, Decimal]],
    *,
    today: date,
) -> StationPriceTrend | None:
    """Calcula tendencia local 7/30d si existen >= 3 días distintos en los últimos 30 días."""
    min_30d = today - timedelta(days=29)
    min_7d = today - timedelta(days=6)
    by_day: dict[date, Decimal] = {}
    for row_day, row_price in history_rows:
        if min_30d <= row_day <= today and row_price > Decimal("0"):
            by_day[row_day] = row_price
    if current_price_eur_l > Decimal("0"):
        by_day[today] = current_price_eur_l
    if len(by_day) < 3:
        return None
    q3 = Decimal("0.001")
    vals_30 = list(by_day.values())
    avg_30 = (sum(vals_30, Decimal("0")) / Decimal(len(vals_30))).quantize(
        q3, rounding=ROUND_HALF_UP
    )
    vals_7 = [px for d, px in by_day.items() if d >= min_7d]
    avg_7 = (
        (sum(vals_7, Decimal("0")) / Decimal(len(vals_7))).quantize(q3, rounding=ROUND_HALF_UP)
        if vals_7
        else avg_30
    )
    delta = (current_price_eur_l - avg_30).quantize(q3, rounding=ROUND_HALF_UP)
    if delta <= Decimal("-0.015"):
        label: PriceTrendLabel = "barata hoy"
    elif delta >= Decimal("0.015"):
        label = "cara hoy"
    else:
        label = "en media"
    return StationPriceTrend(
        days_observed=len(by_day),
        avg_7d=avg_7,
        avg_30d=avg_30,
        delta_vs_avg_eur_l=delta,
        label=label,
    )


class RankedFuelStop(BaseModel):
    """Parada recomendada ordenada por coste neto real (repostaje + desvío)."""

    rank: int
    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str
    schedule: str
    lat: float
    lon: float
    price_eur_l: Decimal
    pump_price_eur_l: Decimal | None = None
    discount_applied_eur_l: Decimal = Decimal("0.000")
    effective_price_eur_l: Decimal | None = None
    leg_direction: Literal["outbound", "return"] | None = None
    distance_straight_km: Decimal | None = None
    route_progress: Decimal
    distance_from_origin_km: Decimal
    extra_km: Decimal
    extra_min: Decimal
    refuel_cost_eur: Decimal
    detour_fuel_l: Decimal
    detour_fuel_cost_eur: Decimal
    time_penalty_eur: Decimal
    net_cost_eur: Decimal
    estimated_savings_eur: Decimal
    liters_filled: Decimal | None = None
    arrival_fuel_pct: Decimal | None = None
    departure_fuel_pct: Decimal | None = None
    refuel_time_min: Decimal | None = None
    price_trend: StationPriceTrend | None = None
    google_maps_url: str
    apple_maps_url: str


class FuelRouteOptimizationResult(BaseModel):
    """Resultado completo de optimización de carburante en ruta con metadatos."""

    origin: GeoPoint
    destination: GeoPoint
    via_points: list[GeoPoint] = Field(default_factory=list)
    fuel_type: FuelType
    base_distance_km: Decimal
    base_duration_min: Decimal
    liters_to_refuel: Decimal
    consumption_l_per_100km: Decimal
    remaining_range_km: Decimal | None = None
    tank_capacity_l: Decimal | None = None
    initial_fuel_pct: Decimal | None = None
    reserve_margin_pct: int | None = None
    arrival_fuel_pct: int | None = None
    final_fuel_pct: Decimal | None = None
    is_multistop: bool = False
    stops_required: int = 1
    total_liters_filled: Decimal = Decimal("0.000")
    total_trip_fuel_cost_eur: Decimal | None = Decimal("0.00")
    total_trip_net_cost_eur: Decimal | None = Decimal("0.00")
    total_estimated_savings_eur: Decimal | None = Decimal("0.00")
    estimated_trip_liters: Decimal | None = None
    min_stops_estimate: int | None = None
    google_maps_itinerary_url: str | None = None
    apple_maps_itinerary_url: str | None = None
    brand_filter_applied: str | None = None
    stations_excluded_by_brand: int = 0
    brand_discounts_applied: dict[str, str] = Field(default_factory=dict)
    round_trip: bool = False
    avoid_tolls: bool = False
    has_toll: bool | None = None
    toll_km: Decimal | None = None
    toll_roads: list[str] = Field(default_factory=list)
    corridor_avg_price_eur_l: Decimal | None = None
    candidate_count: int
    best_stop: RankedFuelStop | None = None
    stops: list[RankedFuelStop] = Field(default_factory=list)
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    degraded_reason: str | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DemoFuelScenario(BaseModel):
    """Escenario realista de autovía para ejecutar carburantes en modo --demo offline."""

    scenario_name: str
    origin: GeoPoint
    destination: GeoPoint
    via_points: list[GeoPoint] = Field(default_factory=list)
    fuel_type: FuelType
    base_distance_km: Decimal
    base_duration_min: Decimal
    liters_to_refuel: Decimal
    consumption_l_per_100km: Decimal
    remaining_range_km: Decimal | None = None
    candidates: list[StationCandidate]


class NearbyFuelResult(BaseModel):
    """Resultado de búsqueda y optimización local (`peseta ruta cerca`)."""

    location: GeoPoint
    fuel_type: FuelType
    liters_to_refuel: Decimal
    consumption_l_per_100km: Decimal
    radius_km: Decimal
    one_way_detour: bool = False
    time_value_eur_h: Decimal = Decimal("0.00")
    brand_filter_applied: str | None = None
    stations_excluded_by_brand: int = 0
    brand_discounts_applied: dict[str, str] = Field(default_factory=dict)
    area_avg_price_eur_l: Decimal
    candidate_count: int
    best_stop: RankedFuelStop | None = None
    stops: list[RankedFuelStop] = Field(default_factory=list)
    data_freshness: datetime | None = None
    source: str
    degraded_mode: bool = False
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def build_toll_notices(
    *,
    avoid_tolls: bool,
    has_toll: bool | None,
    toll_km: Decimal | None,
    toll_roads: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Construye avisos y supuestos honestos sobre peajes para rutas de combustión y EV."""
    assumptions: list[str] = []
    warnings: list[str] = []
    km_str = (
        f"{toll_km:.1f}".replace(".", ",") if toll_km is not None and toll_km > Decimal("0") else ""
    )
    roads_part = f" ({', '.join(toll_roads)})" if toll_roads else ""

    if has_toll is True and not avoid_tolls:
        if km_str:
            warnings.append(
                f"La ruta incluye ~{km_str} km de peaje{roads_part}, no sumados al coste. "
                "Usa --sin-peajes para evitarlos."
            )
        else:
            warnings.append(
                f"La ruta incluye tramos de peaje{roads_part}, no sumados al coste. "
                "Usa --sin-peajes para evitarlos."
            )
    elif avoid_tolls and has_toll is False:
        assumptions.append(
            "Ruta calculada evitando peajes (Valhalla use_tolls=0); "
            "los enlaces de Google/Apple Maps incluyen avoid=tolls ('Evitar peajes')."
        )
    elif avoid_tolls and has_toll is True:
        assumptions.append(
            "Ruta calculada intentando evitar peajes (Valhalla use_tolls=0); "
            "los enlaces de Google/Apple Maps incluyen avoid=tolls ('Evitar peajes')."
        )
        if km_str:
            warnings.append(
                f"No se pudo evitar por completo el peaje con --sin-peajes: "
                f"quedan ~{km_str} km de peaje{roads_part}, no sumados al coste."
            )
        else:
            warnings.append(
                f"No se pudo evitar por completo el peaje con --sin-peajes: "
                f"quedan tramos de peaje{roads_part}, no sumados al coste."
            )
    elif avoid_tolls and has_toll is None:
        assumptions.append(
            "Modo --sin-peajes solicitado (los enlaces de Google/Apple Maps incluyen avoid=tolls); "
            "el proveedor actual no informó metadatos de peaje."
        )
    return assumptions, warnings


__all__ = [
    "DemoFuelScenario",
    "FuelError",
    "FuelRouteOptimizationResult",
    "FuelRouteRequest",
    "FuelType",
    "GeoPoint",
    "MapUrlParseError",
    "NearbyFuelResult",
    "PriceTrendLabel",
    "RankedFuelStop",
    "StationCandidate",
    "StationPriceTrend",
    "build_toll_notices",
    "compute_station_price_trend",
    "normalize_fuel_type",
]
