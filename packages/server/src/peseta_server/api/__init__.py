"""Rutas HTTP FastAPI de solo lectura."""

from peseta_server.api.routes import (
    CnmcTariffsResponse,
    GeocodeApiResponse,
    HealthResponse,
    PvpcSeriesResponse,
    build_v1_router,
)

__all__ = [
    "CnmcTariffsResponse",
    "GeocodeApiResponse",
    "HealthResponse",
    "PvpcSeriesResponse",
    "build_v1_router",
]
