"""Rutas HTTP FastAPI de solo lectura y optimización de carburantes."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel.models import FuelError, FuelRouteOptimizationResult, FuelRouteRequest
from peseta_core.privacy import redact_pii
from peseta_server import __version__
from peseta_server.db.repository import CnmcOfferRecord, PvpcRow, ServerRepository
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import ValhallaClient


class HealthResponse(BaseModel):
    """Estado de disponibilidad y frescura de datos del backend."""

    status: Literal["ok", "degraded"]
    version: str
    db_ok: bool
    valhalla_ok: bool
    last_pvpc_at: datetime | None = None
    last_miteco_at: datetime | None = None
    cnmc_lkg_at: datetime | None = None
    cnmc_lkg_available: bool = False
    cnmc_last_status: Literal["valid", "rejected"] | None = None
    source: str = "peseta-server"
    data_freshness: datetime
    warnings: list[str] = Field(default_factory=list)


class PvpcSeriesResponse(BaseModel):
    """Serie horaria PVPC servida desde PostgreSQL con metadatos de frescura."""

    geo_id: int
    start_date: date
    end_date: date
    count: int
    rows: list[PvpcRow]
    data_freshness: datetime | None = None
    source: str = "postgresql:pvpc_hourly"
    warnings: list[str] = Field(default_factory=list)


class CnmcTariffsResponse(BaseModel):
    """Snapshot activo Last-Known-Good (LKG) del catálogo comercial CNMC."""

    snapshot_id: int
    fetched_at: datetime
    is_lkg: bool = True
    offer_count: int
    offers: list[CnmcOfferRecord]
    last_attempt_status: Literal["valid", "rejected"]
    data_freshness: datetime
    source: str = "postgresql:cnmc_lkg"
    warnings: list[str] = Field(default_factory=list)


class GeocodeApiResponse(BaseModel):
    """Respuesta de geocodificación cacheada en geocode_cache."""

    query: str
    lat: float
    lon: float
    display_name: str
    cached: bool
    data_freshness: datetime
    source: str
    warnings: list[str] = Field(default_factory=list)


def _get_repo(request: Request) -> ServerRepository:
    return request.app.state.repo  # type: ignore[no-any-return]


def _get_valhalla(request: Request) -> ValhallaClient:
    return request.app.state.valhalla  # type: ignore[no-any-return]


def _get_geocoder(request: Request) -> GeocoderService:
    return request.app.state.geocoder  # type: ignore[no-any-return]


def build_v1_router() -> APIRouter:
    """Construye el router /v1 de FastAPI."""
    router = APIRouter(prefix="/v1", tags=["v1"])

    @router.get(
        "/health",
        response_model=HealthResponse,
        summary="Estado de salud y frescura de snapshots públicos",
        description=(
            "Verifica PostgreSQL/PostGIS, motor Valhalla y fechas del último snapshot LKG "
            "sin exponer credenciales, DSNs ni URLs internas."
        ),
        responses={200: {"description": "Salud y metadatos de frescura actuales."}},
    )
    async def health(request: Request) -> HealthResponse:
        repo = _get_repo(request)
        valhalla = _get_valhalla(request)
        db_snap = await repo.get_health()
        valhalla_ok = await valhalla.health()
        warnings: list[str] = []
        if not valhalla_ok:
            warnings.append("Motor Valhalla no disponible; rutas degradadas temporalmente.")
        if db_snap.cnmc_last_status == "rejected":
            safe_err = redact_pii(db_snap.cnmc_last_error or "").redacted_text
            warnings.append(
                f"Última ingesta CNMC rechazada ({safe_err}); se mantiene el snapshot LKG anterior."
            )
        return HealthResponse(
            status="ok" if (db_snap.db_ok and valhalla_ok) else "degraded",
            version=__version__,
            db_ok=db_snap.db_ok,
            valhalla_ok=valhalla_ok,
            last_pvpc_at=db_snap.last_pvpc_at,
            last_miteco_at=db_snap.last_miteco_at,
            cnmc_lkg_at=db_snap.cnmc_lkg_at,
            cnmc_lkg_available=db_snap.cnmc_lkg_at is not None,
            cnmc_last_status=db_snap.cnmc_last_status,
            data_freshness=datetime.now(UTC),
            warnings=warnings,
        )

    @router.get(
        "/pvpc",
        response_model=PvpcSeriesResponse,
        summary="Serie horaria PVPC almacenada",
        description="Devuelve precios horarios PVPC almacenados en PostgreSQL entre fechas.",
        responses={422: {"description": "Rango de fechas inválido."}},
    )
    async def get_pvpc(
        request: Request,
        start_date: Annotated[date, Query(description="Fecha inicio inclusiva (YYYY-MM-DD).")],
        end_date: Annotated[date, Query(description="Fecha fin inclusiva (YYYY-MM-DD).")],
        geo_id: Annotated[int, Query(description="ID geográfico REE (8741 peninsular).")] = 8741,
    ) -> PvpcSeriesResponse:
        if start_date > end_date:
            raise HTTPException(
                status_code=422,
                detail="start_date no puede ser posterior a end_date.",
            )
        repo = _get_repo(request)
        start_utc = hours_in_local_day(start_date, MADRID_TZ)[0].astimezone(UTC)
        end_utc = hours_in_local_day(end_date, MADRID_TZ)[-1].astimezone(UTC)
        rows = await repo.get_pvpc_rows(geo_id, start_utc, end_utc)
        freshness = max((r.ts_utc for r in rows), default=None)
        warnings = (
            []
            if rows
            else ["No existen precios PVPC almacenados para el rango y geo_id solicitados."]
        )
        return PvpcSeriesResponse(
            geo_id=geo_id,
            start_date=start_date,
            end_date=end_date,
            count=len(rows),
            rows=rows,
            data_freshness=freshness,
            warnings=warnings,
        )

    @router.get(
        "/tariffs/cnmc",
        response_model=CnmcTariffsResponse,
        summary="Snapshot Last-Known-Good (LKG) CNMC",
        description="Sirve las ofertas comerciales eléctricas validadas del último snapshot LKG.",
        responses={503: {"description": "Todavía no existe ningún snapshot LKG válido."}},
    )
    async def get_cnmc_tariffs(request: Request) -> CnmcTariffsResponse:
        repo = _get_repo(request)
        snapshot = await repo.get_active_cnmc_lkg()
        if snapshot is None:
            raise HTTPException(
                status_code=503,
                detail="No hay ningún snapshot LKG de CNMC disponible todavía.",
            )
        warnings: list[str] = []
        if snapshot.last_attempt_status == "rejected":
            warnings.append(
                f"Última ingesta CNMC rechazada ({snapshot.last_attempt_error}); "
                "sirviendo catálogo Last-Known-Good previo."
            )
        return CnmcTariffsResponse(
            snapshot_id=snapshot.snapshot_id,
            fetched_at=snapshot.fetched_at,
            offer_count=snapshot.offer_count,
            offers=snapshot.offers,
            last_attempt_status=snapshot.last_attempt_status,
            data_freshness=snapshot.fetched_at,
            warnings=warnings,
        )

    @router.post(
        "/fuel/optimize-route",
        response_model=FuelRouteOptimizationResult,
        summary="Optimización de repostaje con doble pasada PostGIS+Valhalla",
        description=(
            "Filtra corredor MITECO en PostGIS, calcula matriz /sources_to_targets "
            "y evalúa desvíos reales /route evitando sentido contrario en autovía."
        ),
        responses={422: {"description": "Petición, URL de mapas o geocodificación inválida."}},
    )
    async def optimize_fuel_route(
        request: Request,
        body: FuelRouteRequest,
    ) -> FuelRouteOptimizationResult:
        orchestrator = FuelRouteOrchestrator(
            repo=_get_repo(request),
            valhalla=_get_valhalla(request),
            geocoder=_get_geocoder(request),
        )
        try:
            return await orchestrator.optimize(body)
        except FuelError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get(
        "/geocode",
        response_model=GeocodeApiResponse,
        summary="Geocodificación cacheada en PostGIS",
        description="Resuelve direcciones o coordenadas con caché TTL en geocode_cache.",
        responses={422: {"description": "Ubicación no encontrada o inválida."}},
    )
    async def geocode_query(
        request: Request,
        q: Annotated[str, Query(min_length=1, description="Ubicación o coordenadas lat,lon.")],
    ) -> GeocodeApiResponse:
        geocoder = _get_geocoder(request)
        try:
            res = await geocoder.geocode(q)
        except FuelError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return GeocodeApiResponse(
            query=q,
            lat=res.point.lat,
            lon=res.point.lon,
            display_name=res.display_name,
            cached=res.cached,
            data_freshness=res.freshness,
            source=f"geocode_cache+{res.provider}" if res.cached else res.provider,
        )

    return router
