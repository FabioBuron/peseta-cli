"""Clientes HTTP del VPS y adaptadores de fallback directo."""

from peseta_cli.clients.miteco import (
    MITECO_STATIONS_URL,
    MITECO_STATIONS_URLS,
    MitecoClient,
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
from peseta_cli.clients.vps import VpsClient, VpsUnavailableError

__all__ = [
    "MITECO_STATIONS_URL",
    "MITECO_STATIONS_URLS",
    "REE_PVPC_ENDPOINT",
    "MitecoClient",
    "MitecoFetchResult",
    "MitecoStation",
    "PvpcFetchResult",
    "ReePvpcClient",
    "VpsClient",
    "VpsUnavailableError",
    "chunk_date_range_monthly",
    "parse_miteco_stations",
    "resolve_ree_geo",
]
