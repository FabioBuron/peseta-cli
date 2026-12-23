"""Cálculo de coste neto real en ruta y generación de deep links de mapas."""

from peseta_core.fuel.maps import (
    APPLE_MAPS_MULTISTOP_WARNING,
    ParsedMapRoute,
    build_apple_maps_dir_url,
    build_apple_maps_multistop_url,
    build_google_maps_dir_url,
    build_google_maps_multistop_url,
    parse_maps_url,
)
from peseta_core.fuel.models import (
    DemoFuelScenario,
    FuelError,
    FuelRouteOptimizationResult,
    FuelRouteRequest,
    FuelType,
    GeoPoint,
    MapUrlParseError,
    RankedFuelStop,
    StationCandidate,
    normalize_fuel_type,
)
from peseta_core.fuel.optimizer import optimize_fuel_stops

__all__ = [
    "APPLE_MAPS_MULTISTOP_WARNING",
    "DemoFuelScenario",
    "FuelError",
    "FuelRouteOptimizationResult",
    "FuelRouteRequest",
    "FuelType",
    "GeoPoint",
    "MapUrlParseError",
    "ParsedMapRoute",
    "RankedFuelStop",
    "StationCandidate",
    "build_apple_maps_dir_url",
    "build_apple_maps_multistop_url",
    "build_google_maps_dir_url",
    "build_google_maps_multistop_url",
    "normalize_fuel_type",
    "optimize_fuel_stops",
    "parse_maps_url",
]
