"""Servidor MCP stdio e instalador de configuración para clientes externos."""

from peseta_cli.mcp.configurator import (
    McpConfigResult,
    McpTarget,
    configure_mcp_client,
    resolve_target_config_path,
)
from peseta_cli.mcp.server import (
    create_mcp_server,
    optimize_fuel_route,
    run_mcp_stdio_server,
    simulate_electricity_20td,
)

__all__ = [
    "McpConfigResult",
    "McpTarget",
    "configure_mcp_client",
    "create_mcp_server",
    "optimize_fuel_route",
    "resolve_target_config_path",
    "run_mcp_stdio_server",
    "simulate_electricity_20td",
]
