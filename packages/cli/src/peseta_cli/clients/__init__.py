"""Clientes HTTP del VPS y adaptadores de fallback directo."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from peseta_cli.clients.cnmc import (
        CnmcElectricityFetchResult,
        CnmcGasFetchResult,
        CnmcPublicClient,
    )
    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
    from peseta_cli.clients.maps_resolver import resolve_short_maps_url
    from peseta_cli.clients.miteco import (
        MITECO_STATIONS_URL,
        MITECO_STATIONS_URLS,
        MitecoClient,
        MitecoErrorDetail,
        MitecoFetchResult,
        MitecoStation,
        parse_miteco_stations,
    )
    from peseta_cli.clients.ree import (
        REE_PVPC_ENDPOINT,
        PvpcFetchResult,
        ReePvpcClient,
        chunk_date_range_monthly,
        resolve_ree_geo,
    )
    from peseta_cli.clients.vps import VpsClient

_EXPORTS: dict[str, str] = {
    "CnmcElectricityFetchResult": "peseta_cli.clients.cnmc",
    "CnmcGasFetchResult": "peseta_cli.clients.cnmc",
    "CnmcPublicClient": "peseta_cli.clients.cnmc",
    "resolve_short_maps_url": "peseta_cli.clients.maps_resolver",
    "MITECO_STATIONS_URL": "peseta_cli.clients.miteco",
    "MITECO_STATIONS_URLS": "peseta_cli.clients.miteco",
    "MitecoClient": "peseta_cli.clients.miteco",
    "MitecoErrorDetail": "peseta_cli.clients.miteco",
    "MitecoFetchResult": "peseta_cli.clients.miteco",
    "MitecoStation": "peseta_cli.clients.miteco",
    "parse_miteco_stations": "peseta_cli.clients.miteco",
    "REE_PVPC_ENDPOINT": "peseta_cli.clients.ree",
    "PvpcFetchResult": "peseta_cli.clients.ree",
    "ReePvpcClient": "peseta_cli.clients.ree",
    "chunk_date_range_monthly": "peseta_cli.clients.ree",
    "resolve_ree_geo": "peseta_cli.clients.ree",
    "VpsClient": "peseta_cli.clients.vps",
    "VpsRateLimitedError": "peseta_cli.clients.errors",
    "VpsUnavailableError": "peseta_cli.clients.errors",
}

__all__ = [
    "MITECO_STATIONS_URL",
    "MITECO_STATIONS_URLS",
    "REE_PVPC_ENDPOINT",
    "CnmcElectricityFetchResult",
    "CnmcGasFetchResult",
    "CnmcPublicClient",
    "MitecoClient",
    "MitecoErrorDetail",
    "MitecoFetchResult",
    "MitecoStation",
    "PvpcFetchResult",
    "ReePvpcClient",
    "VpsClient",
    "VpsRateLimitedError",
    "VpsUnavailableError",
    "chunk_date_range_monthly",
    "parse_miteco_stations",
    "resolve_ree_geo",
    "resolve_short_maps_url",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted([*globals().keys(), *__all__])
