"""Servicios de aplicación del cliente peseta."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from peseta_cli.services.electricity import (
        ElectricitySimulationBundle,
        run_electricity_simulation,
    )
    from peseta_cli.services.fuel import (
        FuelOptimizationBundle,
        expand_maps_short_url,
        render_qr_unicode,
        run_fuel_optimization,
    )
    from peseta_cli.services.gas import GasSimulationBundle, run_gas_simulation
    from peseta_cli.services.insurance import InsuranceAuditBundle, run_insurance_audit

_EXPORTS: dict[str, str] = {
    "ElectricitySimulationBundle": "peseta_cli.services.electricity",
    "run_electricity_simulation": "peseta_cli.services.electricity",
    "FuelOptimizationBundle": "peseta_cli.services.fuel",
    "expand_maps_short_url": "peseta_cli.services.fuel",
    "render_qr_unicode": "peseta_cli.services.fuel",
    "run_fuel_optimization": "peseta_cli.services.fuel",
    "GasSimulationBundle": "peseta_cli.services.gas",
    "run_gas_simulation": "peseta_cli.services.gas",
    "InsuranceAuditBundle": "peseta_cli.services.insurance",
    "run_insurance_audit": "peseta_cli.services.insurance",
}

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


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted([*globals().keys(), *__all__])
