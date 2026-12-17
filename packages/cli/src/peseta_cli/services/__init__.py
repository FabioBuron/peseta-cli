"""Servicios de aplicación del cliente peseta."""

from peseta_cli.services.electricity import ElectricitySimulationBundle, run_electricity_simulation
from peseta_cli.services.fuel import (
    FuelOptimizationBundle,
    expand_maps_short_url,
    render_qr_unicode,
    run_fuel_optimization,
)
from peseta_cli.services.gas import GasSimulationBundle, run_gas_simulation
from peseta_cli.services.insurance import InsuranceAuditBundle, run_insurance_audit

__all__ = [
    "ElectricitySimulationBundle",
    "FuelOptimizationBundle",
    "GasSimulationBundle",
    "InsuranceAuditBundle",
    "expand_maps_short_url",
    "render_qr_unicode",
    "run_electricity_simulation",
    "run_fuel_optimization",
    "run_gas_simulation",
    "run_insurance_audit",
]
