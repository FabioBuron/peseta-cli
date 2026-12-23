"""Módulo puro de optimización de rutas en vehículo eléctrico (EV) y tarifas CPO."""

from peseta_core.ev.models import (
    EvChargerCandidate,
    EvCpoCatalog,
    EvCpoTariffEntry,
    EvPriceSource,
    EvRouteError,
    EvRouteOptimizationResult,
    EvRouteRequest,
    EvVsCombustionComparison,
    RankedEvStop,
)
from peseta_core.ev.optimizer import (
    DC_CURVE_FACTOR_80_TO_90,
    DC_CURVE_FACTOR_TO_80,
    DEFAULT_STOP_RESERVE_FLOOR_PCT,
    EXTENDED_TARGET_SOC_CAP_PCT,
    PRIMARY_TARGET_SOC_CAP_PCT,
    build_combustion_comparison,
    compute_dc_charging_metrics,
    optimize_ev_route,
)

__all__ = [
    "DC_CURVE_FACTOR_80_TO_90",
    "DC_CURVE_FACTOR_TO_80",
    "DEFAULT_STOP_RESERVE_FLOOR_PCT",
    "EXTENDED_TARGET_SOC_CAP_PCT",
    "PRIMARY_TARGET_SOC_CAP_PCT",
    "EvChargerCandidate",
    "EvCpoCatalog",
    "EvCpoTariffEntry",
    "EvPriceSource",
    "EvRouteError",
    "EvRouteOptimizationResult",
    "EvRouteRequest",
    "EvVsCombustionComparison",
    "RankedEvStop",
    "build_combustion_comparison",
    "compute_dc_charging_metrics",
    "optimize_ev_route",
]
