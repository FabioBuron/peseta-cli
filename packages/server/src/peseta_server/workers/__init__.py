"""Workers programados de ingesta (ESIOS, MITECO y CNMC LKG)."""

from peseta_server.workers.cnmc import CnmcIngestResult, CnmcRawOffer, ingest_cnmc_payload
from peseta_server.workers.miteco import (
    MITECO_STATIONS_URL,
    MITECO_STATIONS_URLS,
    MitecoIngestResult,
    ingest_miteco,
    parse_miteco_payload,
)
from peseta_server.workers.pvpc import (
    chunk_date_range_monthly,
    ingest_pvpc_range,
    parse_ree_pvpc_rows,
)

__all__ = [
    "MITECO_STATIONS_URL",
    "MITECO_STATIONS_URLS",
    "CnmcIngestResult",
    "CnmcRawOffer",
    "MitecoIngestResult",
    "chunk_date_range_monthly",
    "ingest_cnmc_payload",
    "ingest_miteco",
    "ingest_pvpc_range",
    "parse_miteco_payload",
    "parse_ree_pvpc_rows",
]
