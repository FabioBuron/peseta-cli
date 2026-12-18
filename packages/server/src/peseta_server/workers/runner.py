"""Ejecutor periódico de workers para el contenedor VPS."""

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import asyncpg

from peseta_core.data import load_curated_tariffs
from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.workers.cnmc import ingest_cnmc_payload
from peseta_server.workers.miteco import ingest_miteco
from peseta_server.workers.pvpc import ingest_pvpc_range

logger = logging.getLogger("peseta_server.worker")
_DAYS_365 = Decimal("365")
_DAY_QUANT = Decimal("0.000001")


async def seed_cnmc_lkg_if_empty(repo: ServerRepository) -> bool:
    """Siembra el snapshot LKG inicial desde el catálogo curado si todavía no hay ninguno."""
    if await repo.get_active_cnmc_lkg() is not None:
        return False
    tariffs = load_curated_tariffs()
    offers = [
        {
            "offer_id": t.offer_id,
            "marketer": t.marketer,
            "tariff_name": t.tariff_name,
            "mode": t.mode,
            "energy_p1": t.energy_p1_eur_kwh,
            "energy_p2": t.energy_p2_eur_kwh,
            "energy_p3": t.energy_p3_eur_kwh,
            "power_p1_day": (t.power_p1_eur_kw_year / _DAYS_365).quantize(_DAY_QUANT),
            "power_p2_day": (t.power_p2_eur_kw_year / _DAYS_365).quantize(_DAY_QUANT),
            "indexed_fee_eur_month": t.indexed_fee_eur_month,
            "conditions_json": {"source": "curated_cnmc_seed", "notes": t.notes},
        }
        for t in tariffs
    ]
    res = await ingest_cnmc_payload(repo, {"offers": offers})
    logger.info("CNMC LKG seed status=%s offers=%s", res.status, res.offer_count)
    return res.status == "valid"


async def run_worker_cycle(repo: ServerRepository) -> None:
    """Ejecuta un ciclo único de ingesta CNMC seed + MITECO + PVPC."""
    try:
        await seed_cnmc_lkg_if_empty(repo)
    except Exception:
        logger.exception("Error sembrando CNMC LKG inicial")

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
