"""Motor determinista de Gas Natural (peajes RL.1/RL.2/RL.3, TUR BOE e IEH)."""

from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.gas.models import (
    DEFAULT_PCS_KWH_PER_M3,
    DemoGasScenario,
    GasBillSimulationResult,
    GasConsumptionInput,
    GasError,
    GasSimulationOutput,
    GasSubperiodBreakdown,
    GasTariff,
    GasTariffComparisonItem,
    GasTariffType,
    infer_gas_toll,
    normalize_gas_toll,
)
from peseta_core.gas.simulator import compare_gas_tariffs, simulate_gas_bill

__all__ = [
    "DEFAULT_PCS_KWH_PER_M3",
    "DemoGasScenario",
    "GasBillSimulationResult",
    "GasConsumptionInput",
    "GasError",
    "GasSimulationOutput",
    "GasSubperiodBreakdown",
    "GasTariff",
    "GasTariffComparisonItem",
    "GasTariffType",
    "GasToll",
    "compare_gas_tariffs",
    "infer_gas_toll",
    "normalize_gas_toll",
    "simulate_gas_bill",
]
