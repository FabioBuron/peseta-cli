"""Módulo puro de optimización combinatoria de telecomunicaciones (fibra + móvil + fijo)."""

from peseta_core.telco.models import (
    STRATEGY_LABELS,
    VALID_TELCO_NETWORKS,
    MobileLineRequirement,
    TelcoCatalogData,
    TelcoCatalogSource,
    TelcoCombination,
    TelcoError,
    TelcoLineAssignment,
    TelcoNetwork,
    TelcoOfferKind,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    TelcoStrategyKind,
    TelcoTariffOffer,
    normalize_telco_networks,
    round_telco_eur,
)
from peseta_core.telco.optimizer import optimize_telco_bundle

__all__ = [
    "STRATEGY_LABELS",
    "VALID_TELCO_NETWORKS",
    "MobileLineRequirement",
    "TelcoCatalogData",
    "TelcoCatalogSource",
    "TelcoCombination",
    "TelcoError",
    "TelcoLineAssignment",
    "TelcoNetwork",
    "TelcoOfferKind",
    "TelcoOptimizationOutput",
    "TelcoOptimizationRequest",
    "TelcoStrategyKind",
    "TelcoTariffOffer",
    "normalize_telco_networks",
    "optimize_telco_bundle",
    "round_telco_eur",
]
