"""Ejecutor periódico de workers para el contenedor VPS."""

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta

import asyncpg

from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.workers.miteco import ingest_miteco
from peseta_server.workers.pvpc import ingest_pvpc_range

logger = logging.getLogger("peseta_server.worker")


async def run_worker_cycle(repo: ServerRepository) -> None:
    """Ejecuta un ciclo único de ingesta MITECO + PVPC."""
    today = datetime.now(UTC).date()
    try:
        miteco_res = await ingest_miteco(repo)
        logger.info(
            "MITECO ingesta OK: persisted=%s skipped=%s",
            miteco_res.persisted_count,
            miteco_res.skipped_count,
        )
    except Exception:
        logger.exception("Error en ciclo MITECO")

    try:
        pvpc_count = await ingest_pvpc_range(repo, today - timedelta(days=2), today)
        logger.info("PVPC ingesta OK: rows=%s", pvpc_count)
    except Exception:
        logger.exception("Error en ciclo PVPC")


async def _worker_loop() -> None:
    dsn = os.environ.get("PESETA_DATABASE_URL")
    if not dsn:
        raise RuntimeError("Falta PESETA_DATABASE_URL para arrancar peseta-worker.")
    interval = int(os.environ.get("PESETA_MITECO_INTERVAL_SEC", "2700"))
    pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=4)
    try:
        repo = PostgresServerRepository(pool)
        await repo.ensure_schema()
        while True:
            await run_worker_cycle(repo)
            await asyncio.sleep(interval)
    finally:
        await pool.close()


def main() -> None:
    """Punto de entrada CLI del proceso worker en Docker."""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_worker_loop())
