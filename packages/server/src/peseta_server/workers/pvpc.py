"""Worker de ingesta horaria PVPC desde apidatos.ree.es hacia pvpc_hourly."""

import calendar
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from peseta_core.electricity.calendar import MADRID_TZ, classify_energy_period, hours_in_local_day
from peseta_server.db.repository import PvpcRow, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT, request_with_retry

REE_PVPC_ENDPOINT = "https://apidatos.ree.es/es/datos/mercados/precios-mercados-tiempo-real"


def chunk_date_range_monthly(start_date: date, end_date: date) -> list[tuple[date, date]]:
    """Trocea un intervalo de fechas en ventanas mensuales para apidatos.ree.es."""
    if start_date > end_date:
        raise ValueError(f"Rango de fechas inválido: {start_date} > {end_date}.")
    chunks: list[tuple[date, date]] = []
    cursor = start_date
    while cursor <= end_date:
        last_dom = calendar.monthrange(cursor.year, cursor.month)[1]
        chunk_end = min(date(cursor.year, cursor.month, last_dom), end_date)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def parse_ree_pvpc_rows(payload: dict[str, Any], *, geo_id: int = 8741) -> list[PvpcRow]:
    """Extrae filas PVPC del JSON de REE clasificando P1/P2/P3 en Europe/Madrid."""
    included = payload.get("included")
    if not isinstance(included, list) or not included:
        raise ValueError("Respuesta REE sin series en 'included'.")

    selected: dict[str, Any] | None = None
    for item in included:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes")
        title = str(attrs.get("title") or "").upper() if isinstance(attrs, dict) else ""
        if str(item.get("id") or "") == "1001" or "PVPC" in title:
            selected = item
            break
    if selected is None:
        first = included[0]
        if not isinstance(first, dict):
            raise ValueError("Formato inesperado en 'included' de REE.")
        selected = first

    attrs = selected.get("attributes")
    if not isinstance(attrs, dict) or not isinstance(attrs.get("values"), list):
        raise ValueError("Serie REE sin lista 'attributes.values'.")

    rows: list[PvpcRow] = []
    for entry in attrs["values"]:
        if not isinstance(entry, dict):
            continue
        raw_dt = entry.get("datetime")
        raw_val = entry.get("value")
        if raw_dt is None or raw_val is None:
            continue
        ts_utc = datetime.fromisoformat(str(raw_dt)).astimezone(UTC)
        price_kwh = (Decimal(str(raw_val)) / Decimal("1000")).quantize(Decimal("0.000001"))
        period = classify_energy_period(ts_utc)
        rows.append(PvpcRow(ts_utc=ts_utc, geo_id=geo_id, price_eur_kwh=price_kwh, period=period))

    if not rows:
        raise ValueError("No se encontraron puntos horarios PVPC válidos en respuesta REE.")
    return rows


async def ingest_pvpc_range(
    repo: ServerRepository,
    start_date: date,
    end_date: date,
    *,
    geo_id: int = 8741,
    geo_limit: str = "peninsular",
    http_client: httpx.AsyncClient | None = None,
    max_retries: int = 2,
    retry_delay: float = 0.2,
) -> int:
    """Descarga e inserta precios horarios PVPC por bloques mensuales."""
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
    total_persisted = 0
    try:
        for chunk_start, chunk_end in chunk_date_range_monthly(start_date, end_date):
            start_local = hours_in_local_day(chunk_start, MADRID_TZ)[0]
            end_local = hours_in_local_day(chunk_end, MADRID_TZ)[-1]
            resp = await request_with_retry(
                client,
                "GET",
                REE_PVPC_ENDPOINT,
                params={
                    "start_date": start_local.strftime("%Y-%m-%dT%H:%M"),
                    "end_date": end_local.strftime("%Y-%m-%dT%H:%M"),
                    "time_trunc": "hour",
                    "geo_limit": geo_limit,
                    "geo_ids": str(geo_id),
                },
                max_retries=max_retries,
                retry_delay=retry_delay,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError("Respuesta REE inválida: raíz no es objeto.")
            rows = parse_ree_pvpc_rows(payload, geo_id=geo_id)
            total_persisted += await repo.upsert_pvpc_rows(rows)
    finally:
        if owns_client:
            await client.aclose()

    return total_persisted
