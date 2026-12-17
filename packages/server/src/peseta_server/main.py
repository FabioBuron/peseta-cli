"""Aplicación FastAPI principal para el backend de peseta."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import uvicorn
from fastapi import FastAPI

from peseta_server import __version__
from peseta_server.api.routes import build_v1_router
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import HttpValhallaClient, ValhallaClient


def create_app(
    *,
    repo: ServerRepository | None = None,
    valhalla: ValhallaClient | None = None,
    geocoder: GeocoderService | None = None,
) -> FastAPI:
    """Construye y configura la instancia de FastAPI con dependencias inyectables."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        pool: asyncpg.Pool | None = None
        active_repo = repo
        if active_repo is None:
            dsn = os.environ.get("PESETA_DATABASE_URL")
            if dsn:
                pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=8)
                active_repo = PostgresServerRepository(pool)
                await active_repo.ensure_schema()
            else:
                active_repo = InMemoryServerRepository()

        active_valhalla = valhalla or HttpValhallaClient(
            os.environ.get("PESETA_VALHALLA_URL", "http://valhalla:8002")
        )
        active_geocoder = geocoder or GeocoderService(
            active_repo,
            base_url=os.environ.get("PESETA_GEOCODER_URL", "https://photon.komoot.io/api"),
        )

        application.state.repo = active_repo
        application.state.valhalla = active_valhalla
        application.state.geocoder = active_geocoder
        try:
            yield
        finally:
            if pool is not None:
                await pool.close()

    application = FastAPI(title="peseta-server", version=__version__, lifespan=lifespan)
    application.include_router(build_v1_router())
    return application


app = create_app()


def main() -> None:
    """Punto de entrada CLI para arrancar el servidor FastAPI."""
    uvicorn.run("peseta_server.main:app", host="0.0.0.0", port=8000)
