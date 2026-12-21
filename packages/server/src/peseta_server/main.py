"""Aplicación FastAPI principal para el backend de peseta."""

import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import asyncpg
import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from peseta_core.privacy import redact_pii
from peseta_server import __version__
from peseta_server.api.routes import build_v1_router
from peseta_server.cache import TtlResponseCache
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import HttpValhallaClient, ValhallaClient
from peseta_server.security import (
    DEFAULT_FORWARDED_ALLOW_IPS,
    DEFAULT_FUEL_RATE_LIMIT_PER_MIN,
    DEFAULT_GEOCODE_RATE_LIMIT_PER_MIN,
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_READ_RATE_LIMIT_PER_MIN,
    DEFAULT_ROUTE_TIMEOUT_SEC,
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
    parse_csv_env,
)

logger = logging.getLogger("peseta_server.api")
_REQUEST_ID_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def sanitize_log_text(message: str) -> str:
    """Redacta cualquier PII española potencial antes de emitir trazas al logger."""
    return redact_pii(message).redacted_text


def _resolve_request_id(raw_header: str | None) -> str:
    cleaned = (raw_header or "").strip()
    if cleaned and _REQUEST_ID_SAFE_RE.fullmatch(cleaned) is not None:
        return cleaned
    return uuid.uuid4().hex


def create_app(
    *,
    repo: ServerRepository | None = None,
    valhalla: ValhallaClient | None = None,
    geocoder: GeocoderService | None = None,
    cache_ttl_seconds: float | None = None,
    rate_limit_enabled: bool | None = None,
    fuel_rate_limit_per_min: int | None = None,
    geocode_rate_limit_per_min: int | None = None,
    read_rate_limit_per_min: int | None = None,
    rate_limit_window_seconds: float = 60.0,
    rate_limiter: SlidingWindowRateLimiter | None = None,
    max_body_bytes: int | None = None,
    cors_origins: list[str] | None = None,
    allowed_hosts: list[str] | None = None,
    forwarded_allow_ips: str | None = None,
    route_timeout_sec: float | None = None,
    miteco_stale_minutes: int | None = None,
) -> FastAPI:
    """Construye y configura la instancia de FastAPI con dependencias inyectables."""
    effective_cache_ttl = (
        cache_ttl_seconds if cache_ttl_seconds is not None else (0.0 if repo is not None else 30.0)
    )
    effective_rate_limit = rate_limit_enabled if rate_limit_enabled is not None else True
    effective_fuel_rpm = (
        fuel_rate_limit_per_min
        if fuel_rate_limit_per_min is not None
        else int(os.getenv("PESETA_RATE_LIMIT_FUEL_PER_MIN", str(DEFAULT_FUEL_RATE_LIMIT_PER_MIN)))
    )
    effective_geocode_rpm = (
        geocode_rate_limit_per_min
        if geocode_rate_limit_per_min is not None
        else int(
            os.getenv(
                "PESETA_RATE_LIMIT_GEOCODE_PER_MIN",
                str(DEFAULT_GEOCODE_RATE_LIMIT_PER_MIN),
            )
        )
    )
    effective_read_rpm = (
        read_rate_limit_per_min
        if read_rate_limit_per_min is not None
        else int(os.getenv("PESETA_RATE_LIMIT_READ_PER_MIN", str(DEFAULT_READ_RATE_LIMIT_PER_MIN)))
    )
    effective_max_body = (
        max_body_bytes
        if max_body_bytes is not None
        else int(os.getenv("PESETA_MAX_BODY_BYTES", str(DEFAULT_MAX_BODY_BYTES)))
    )
    effective_cors_origins = (
        cors_origins
        if cors_origins is not None
        else parse_csv_env(os.getenv("PESETA_CORS_ORIGINS"))
    )
    effective_allowed_hosts = (
        allowed_hosts
        if allowed_hosts is not None
        else parse_csv_env(os.getenv("PESETA_ALLOWED_HOSTS"))
    )
    effective_forwarded_allow = (
        forwarded_allow_ips
        if forwarded_allow_ips is not None
        else os.getenv("PESETA_FORWARDED_ALLOW_IPS", DEFAULT_FORWARDED_ALLOW_IPS)
    )
    effective_route_timeout = (
        route_timeout_sec
        if route_timeout_sec is not None
        else float(os.getenv("PESETA_ROUTE_TIMEOUT_SEC", str(DEFAULT_ROUTE_TIMEOUT_SEC)))
    )
    effective_miteco_stale_minutes = (
        miteco_stale_minutes
        if miteco_stale_minutes is not None
        else int(os.getenv("PESETA_MITECO_STALE_MINUTES", "120"))
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        pool: asyncpg.Pool | None = None
        shared_http_client = httpx.AsyncClient(
            timeout=DEFAULT_HTTP_TIMEOUT,
            limits=httpx.Limits(max_connections=60, max_keepalive_connections=20),
        )
        active_repo = repo
        if active_repo is None:
            dsn = os.environ.get("PESETA_DATABASE_URL")
            if dsn:
                pool = await asyncpg.create_pool(
                    dsn=dsn,
                    min_size=2,
                    max_size=12,
                    timeout=5.0,
                    command_timeout=15.0,
                    server_settings={"plan_cache_mode": "force_custom_plan"},
                )
                active_repo = PostgresServerRepository(pool)
                await active_repo.ensure_schema()
            else:
                active_repo = InMemoryServerRepository()

        active_valhalla = valhalla or HttpValhallaClient(
            os.environ.get("PESETA_VALHALLA_URL", "http://valhalla:8002"),
            http_client=shared_http_client,
        )
        active_geocoder = geocoder or GeocoderService(
            active_repo,
            http_client=shared_http_client,
            base_url=os.environ.get("PESETA_GEOCODER_URL", "https://photon.komoot.io/api"),
        )

        application.state.repo = active_repo
        application.state.valhalla = active_valhalla
        application.state.geocoder = active_geocoder
        application.state.http_client = shared_http_client
        application.state.response_cache = TtlResponseCache(max_entries=256)
        application.state.cache_ttl_seconds = effective_cache_ttl
        application.state.route_timeout_sec = effective_route_timeout
        application.state.miteco_stale_minutes = effective_miteco_stale_minutes
        try:
            yield
        finally:
            await shared_http_client.aclose()
            if pool is not None:
                await pool.close()

    application = FastAPI(
        title="peseta-server",
        description=(
            "API FastAPI de solo lectura, históricos regulatorios (PVPC/CNMC LKG/MITECO) "
            "y optimización geoespacial PostGIS + Valhalla."
        ),
        version=__version__,
        lifespan=lifespan,
    )
    application.state.route_timeout_sec = effective_route_timeout
    application.state.miteco_stale_minutes = effective_miteco_stale_minutes
    application.add_middleware(GZipMiddleware, minimum_size=512)

    @application.middleware("http")
    async def request_id_and_pii_safe_logging(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = _resolve_request_id(request.headers.get("x-request-id"))
        request.state.request_id = req_id
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        response.headers["X-Request-ID"] = req_id
        logger.info(
            sanitize_log_text(
                f"request_id={req_id} method={request.method} path={request.url.path} "
                f"status={response.status_code} duration_ms={elapsed_ms:.1f}"
            )
        )
        return response

    if effective_rate_limit:
        application.add_middleware(
            RateLimitMiddleware,
            limiter=rate_limiter or SlidingWindowRateLimiter(),
            forwarded_allow_ips=effective_forwarded_allow,
            fuel_limit_per_min=effective_fuel_rpm,
            geocode_limit_per_min=effective_geocode_rpm,
            read_limit_per_min=effective_read_rpm,
            window_seconds=rate_limit_window_seconds,
        )
    application.add_middleware(BodySizeLimitMiddleware, max_bytes=effective_max_body)
    if effective_cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=effective_cors_origins,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", "If-None-Match", "X-Request-ID"],
            allow_credentials=False,
        )
    if effective_allowed_hosts:
        application.add_middleware(TrustedHostMiddleware, allowed_hosts=effective_allowed_hosts)
    application.add_middleware(SecurityHeadersMiddleware)

    application.include_router(build_v1_router())
    return application


app = create_app()


def main() -> None:
    """Punto de entrada CLI para arrancar el servidor FastAPI."""
    host = os.getenv("PESETA_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("PESETA_PORT", "8000"))
    forwarded_allow_ips = os.getenv("PESETA_FORWARDED_ALLOW_IPS", DEFAULT_FORWARDED_ALLOW_IPS)
    uvicorn.run(
        "peseta_server.main:app",
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=forwarded_allow_ips,
    )
