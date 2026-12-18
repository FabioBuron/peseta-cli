"""Módulo puro de optimización combinatoria de telecomunicaciones (fibra + móvil + fijo)."""

from peseta_core.telco.models import (
    STRATEGY_LABELS,
    MobileLineRequirement,
    TelcoCatalogData,
    TelcoCatalogSource,
    TelcoCombination,
    TelcoError,
    TelcoLineAssignment,
    TelcoOfferKind,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    TelcoStrategyKind,
    TelcoTariffOffer,
    round_telco_eur,
)
from peseta_core.telco.optimizer import optimize_telco_bundle

__all__ = [
    "STRATEGY_LABELS",
    "MobileLineRequirement",
    "TelcoCatalogData",
    "TelcoCatalogSource",
    "TelcoCombination",
    "TelcoError",
    "TelcoLineAssignment",
    "TelcoOfferKind",
    "TelcoOptimizationOutput",
    "TelcoOptimizationRequest",
    "TelcoStrategyKind",
    "TelcoTariffOffer",
    "optimize_telco_bundle",
    "round_telco_eur",
]
