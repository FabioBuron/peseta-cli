"""Ejecutor periódico de workers para el contenedor VPS."""

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg

from peseta_server.db.repository import PostgresServerRepository, ServerRepository
from peseta_server.workers.cnmc import (
    CnmcCircuitBreaker,
    curated_electricity_offer_records,
    curated_gas_offer_records,
    fetch_and_ingest_cnmc_live,
    ingest_gas_tariffs_payload,
)
from peseta_server.workers.miteco import ingest_miteco
from peseta_server.workers.pvpc import ingest_pvpc_range

logger = logging.getLogger("peseta_server.worker")


def should_refresh_daily_tariffs(
    now_utc: datetime,
    last_lkg_at: datetime | None,
    *,
    target_hhmm: str = "07:00",
    tz_name: str = "Europe/Madrid",
    stale_hours: int = 24,
    current_source: str | None = None,
) -> bool:
    """Decide si corresponde refrescar CNMC respecto a la última ventana local HH:MM."""
    del stale_hours
    if last_lkg_at is None:
        return True
    if current_source is not None and current_source != "cnmc_live":
        return True

    now_u = now_utc.astimezone(UTC)
    last_u = last_lkg_at.astimezone(UTC)
    hour_str, min_str = target_hhmm.strip().split(":", 1)
    target_h, target_m = int(hour_str), int(min_str)
    tz = ZoneInfo(tz_name)
    now_local = now_u.astimezone(tz)
    today_slot = datetime(
        now_local.year,
        now_local.month,
        now_local.day,
        target_h,
        target_m,
        tzinfo=tz,
    )
    if now_local >= today_slot:
        latest_slot = today_slot
    else:
        prev_day = now_local.date() - timedelta(days=1)
        latest_slot = datetime(
            prev_day.year,
            prev_day.month,
            prev_day.day,
            target_h,
            target_m,
            tzinfo=tz,
        )
    return last_u < latest_slot.astimezone(UTC)


async def seed_cnmc_lkg_if_empty(repo: ServerRepository) -> bool:
    """Siembra el snapshot LKG inicial de luz y gas desde el catálogo curado si faltan."""
    seeded_any = False
    if await repo.get_active_cnmc_lkg() is None:
        offers = curated_electricity_offer_records()
        snap_id = await repo.record_cnmc_valid_snapshot(offers, source="curated_fallback")
        logger.info("CNMC electricity seed OK: snapshot=%s offers=%s", snap_id, len(offers))
        seeded_any = True

    if await repo.get_active_gas_lkg() is None:
        gas_offers = curated_gas_offer_records()
        gas_res = await ingest_gas_tariffs_payload(
            repo, gas_offers, min_valid_offers=3, source="curated_fallback"
        )
        logger.info("Gas seed OK: status=%s offers=%s", gas_res.status, gas_res.offer_count)
        seeded_any = seeded_any or gas_res.status == "valid"

    return seeded_any


async def run_worker_cycle(
    repo: ServerRepository,
    *,
    breaker: CnmcCircuitBreaker | None = None,
    now_utc: datetime | None = None,
) -> None:
    """Ejecuta un ciclo de ingesta diaria CNMC (luz + gas), seed fallback, MITECO y PVPC."""
    current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    target_hhmm = os.environ.get("PESETA_CNMC_DAILY_HHMM", "07:00")
    tz_name = os.environ.get("PESETA_CNMC_TZ", "Europe/Madrid")
    stale_hours = int(os.environ.get("PESETA_CNMC_STALE_HOURS", "24"))

    try:
        elec_lkg = await repo.get_active_cnmc_lkg()
        gas_lkg = await repo.get_active_gas_lkg()
        need_elec = should_refresh_daily_tariffs(
            current_now,
            elec_lkg.fetched_at if elec_lkg else None,
            target_hhmm=target_hhmm,
            tz_name=tz_name,
            stale_hours=stale_hours,
            current_source=elec_lkg.source if elec_lkg else None,
        )
        need_gas = should_refresh_daily_tariffs(
            current_now,
            gas_lkg.fetched_at if gas_lkg else None,
            target_hhmm=target_hhmm,
            tz_name=tz_name,
            stale_hours=stale_hours,
            current_source=gas_lkg.source if gas_lkg else None,
        )
        if need_elec or need_gas:
            live_res = await fetch_and_ingest_cnmc_live(
                repo, breaker=breaker, fetched_at=current_now
            )
            logger.info(
                "CNMC live cycle status=%s elec=%s gas=%s",
                live_res.status,
                live_res.electricity.offer_count if live_res.electricity else 0,
                live_res.gas.offer_count if live_res.gas else 0,
            )
    except Exception:
        logger.exception("Error en ciclo CNMC live")

    try:
        await seed_cnmc_lkg_if_empty(repo)
    except Exception:
        logger.exception("Error sembrando CNMC/Gas LKG inicial")

    today = current_now.date()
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
    breaker = CnmcCircuitBreaker(failure_threshold=3, cooldown_seconds=3600.0)
    pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=4)
    try:
        repo = PostgresServerRepository(pool)
        await repo.ensure_schema()
        while True:
            await run_worker_cycle(repo, breaker=breaker)
            await asyncio.sleep(interval)
    finally:
        await pool.close()


def main() -> None:
    """Punto de entrada CLI del proceso worker en Docker."""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_worker_loop())
