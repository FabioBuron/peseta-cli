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
from starlette.middleware.gzip import GZipMiddleware

from peseta_core.privacy import redact_pii
from peseta_server import __version__
from peseta_server.api.routes import build_v1_router
from peseta_server.cache import TtlResponseCache
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import HttpValhallaClient, ValhallaClient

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
) -> FastAPI:
    """Construye y configura la instancia de FastAPI con dependencias inyectables."""
    effective_cache_ttl = (
        cache_ttl_seconds if cache_ttl_seconds is not None else (0.0 if repo is not None else 30.0)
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

    application.include_router(build_v1_router())
    return application


app = create_app()


def main() -> None:
    """Punto de entrada CLI para arrancar el servidor FastAPI."""
    host = os.getenv("PESETA_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("PESETA_PORT", "8000"))
    uvicorn.run("peseta_server.main:app", host=host, port=port)
