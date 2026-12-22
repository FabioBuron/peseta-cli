"""Servidor MCP stdio e instalador de configuración para clientes externos."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from peseta_cli.mcp.configurator import (
        McpConfigResult,
        McpTarget,
        configure_mcp_client,
        resolve_target_config_path,
    )
    from peseta_cli.mcp.server import (
        audit_insurance_policies,
        compare_insurance_renewals,
        create_mcp_server,
        generate_cancellation_letter,
        get_user_profile,
        optimize_fuel_route,
        optimize_telco_bundle,
        reset_user_profile,
        run_mcp_stdio_server,
        save_user_profile,
        simulate_electricity_20td,
        simulate_gas_tur,
    )

_EXPORTS: dict[str, str] = {
    "McpConfigResult": "peseta_cli.mcp.configurator",
    "McpTarget": "peseta_cli.mcp.configurator",
    "audit_insurance_policies": "peseta_cli.mcp.server",
    "compare_insurance_renewals": "peseta_cli.mcp.server",
    "configure_mcp_client": "peseta_cli.mcp.configurator",
    "create_mcp_server": "peseta_cli.mcp.server",
    "generate_cancellation_letter": "peseta_cli.mcp.server",
    "get_user_profile": "peseta_cli.mcp.server",
    "optimize_fuel_route": "peseta_cli.mcp.server",
    "optimize_telco_bundle": "peseta_cli.mcp.server",
    "reset_user_profile": "peseta_cli.mcp.server",
    "resolve_target_config_path": "peseta_cli.mcp.configurator",
    "run_mcp_stdio_server": "peseta_cli.mcp.server",
    "save_user_profile": "peseta_cli.mcp.server",
    "simulate_electricity_20td": "peseta_cli.mcp.server",
    "simulate_gas_tur": "peseta_cli.mcp.server",
}

__all__ = [
    "McpConfigResult",
    "McpTarget",
    "audit_insurance_policies",
    "compare_insurance_renewals",
    "configure_mcp_client",
    "create_mcp_server",
    "generate_cancellation_letter",
    "get_user_profile",
    "optimize_fuel_route",
    "optimize_telco_bundle",
    "reset_user_profile",
    "resolve_target_config_path",
    "run_mcp_stdio_server",
    "save_user_profile",
    "simulate_electricity_20td",
    "simulate_gas_tur",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted([*globals().keys(), *__all__])
