"""Rutas HTTP FastAPI de solo lectura y optimización de carburantes."""

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel.models import FuelError, FuelRouteOptimizationResult, FuelRouteRequest
from peseta_core.privacy import redact_pii
from peseta_server import __version__
from peseta_server.cache import TtlResponseCache, compute_etag, etag_matches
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


def _get_cache_ttl(request: Request) -> float:
    return float(getattr(request.app.state, "cache_ttl_seconds", 0.0))


def _cache_headers(etag: str, ttl_seconds: float) -> dict[str, str]:
    max_age = max(0, int(ttl_seconds))
    cache_control = f"public, max-age={max_age}" if max_age > 0 else "no-cache"
    return {"ETag": etag, "Cache-Control": cache_control}


async def _serve_cached_json(
    request: Request,
    *,
    cache_key: str,
    ttl_seconds: float,
    build_model: Callable[[], Awaitable[BaseModel]],
) -> Response:
    cache: TtlResponseCache | None = getattr(request.app.state, "response_cache", None)
    if cache is not None and ttl_seconds > 0:
        cached = cache.get(cache_key)
        if cached is not None:
            headers = _cache_headers(cached.etag, ttl_seconds)
            if etag_matches(request.headers.get("if-none-match"), cached.etag):
                return Response(status_code=304, headers=headers)
            return Response(
                content=cached.body,
                media_type="application/json",
                headers=headers,
            )

    model = await build_model()
    body = model.model_dump_json().encode("utf-8")
    if cache is not None:
        entry = cache.set(cache_key, body, ttl_seconds)
        etag = entry.etag
    else:
        etag = compute_etag(body)

    headers = _cache_headers(etag, ttl_seconds)
    if etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(
        content=body,
        media_type="application/json",
        headers=headers,
    )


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
        responses={
            200: {"description": "Salud y metadatos de frescura actuales."},
            304: {"description": "Sin cambios desde el último ETag."},
        },
    )
    async def health(request: Request) -> Response:
        repo = _get_repo(request)
        valhalla = _get_valhalla(request)
        health_ttl = min(_get_cache_ttl(request), 5.0)

        async def _build() -> HealthResponse:
            db_snap = await repo.get_health()
            valhalla_ok = await valhalla.health()
            warnings: list[str] = []
            if not valhalla_ok:
                warnings.append("Motor Valhalla no disponible; rutas degradadas temporalmente.")
            if db_snap.cnmc_last_status == "rejected":
                safe_err = redact_pii(db_snap.cnmc_last_error or "").redacted_text
                warnings.append(
                    "Última ingesta CNMC rechazada "
                    f"({safe_err}); se mantiene el snapshot LKG anterior."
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

        return await _serve_cached_json(
            request,
            cache_key="v1:health",
            ttl_seconds=health_ttl,
            build_model=_build,
        )

    @router.get(
        "/pvpc",
        response_model=PvpcSeriesResponse,
        summary="Serie horaria PVPC almacenada",
        description="Devuelve precios horarios PVPC almacenados en PostgreSQL entre fechas.",
        responses={
            304: {"description": "Sin cambios desde el último ETag."},
            422: {"description": "Rango de fechas inválido."},
        },
    )
    async def get_pvpc(
        request: Request,
        start_date: Annotated[date, Query(description="Fecha inicio inclusiva (YYYY-MM-DD).")],
        end_date: Annotated[date, Query(description="Fecha fin inclusiva (YYYY-MM-DD).")],
        geo_id: Annotated[int, Query(description="ID geográfico REE (8741 peninsular).")] = 8741,
    ) -> Response:
        if start_date > end_date:
            raise HTTPException(
                status_code=422,
                detail="start_date no puede ser posterior a end_date.",
            )
        repo = _get_repo(request)
        ttl_seconds = _get_cache_ttl(request)

        async def _build() -> PvpcSeriesResponse:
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

        return await _serve_cached_json(
            request,
            cache_key=f"v1:pvpc:{geo_id}:{start_date.isoformat()}:{end_date.isoformat()}",
            ttl_seconds=ttl_seconds,
            build_model=_build,
        )

    @router.get(
        "/tariffs/cnmc",
        response_model=CnmcTariffsResponse,
        summary="Snapshot Last-Known-Good (LKG) CNMC",
        description="Sirve las ofertas comerciales eléctricas validadas del último snapshot LKG.",
        responses={
            304: {"description": "Sin cambios desde el último ETag."},
            503: {"description": "Todavía no existe ningún snapshot LKG válido."},
        },
    )
    async def get_cnmc_tariffs(request: Request) -> Response:
        repo = _get_repo(request)
        ttl_seconds = _get_cache_ttl(request)

        async def _build() -> CnmcTariffsResponse:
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

        return await _serve_cached_json(
            request,
            cache_key="v1:tariffs:cnmc",
            ttl_seconds=ttl_seconds,
            build_model=_build,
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
        http_client: httpx.AsyncClient | None = getattr(request.app.state, "http_client", None)
        orchestrator = FuelRouteOrchestrator(
            repo=_get_repo(request),
            valhalla=_get_valhalla(request),
            geocoder=_get_geocoder(request),
            http_client=http_client,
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
