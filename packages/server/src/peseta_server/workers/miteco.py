"""Worker de ingesta del feed oficial de gasolineras del MITECO."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from peseta_server.db.repository import MitecoStationRecord, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT, request_with_retry

MITECO_STATIONS_URLS: tuple[str, ...] = (
    "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
)
MITECO_STATIONS_URL = MITECO_STATIONS_URLS[0]
DEFAULT_MIN_VALID_STATIONS = 1000
_MADRID_TZ = ZoneInfo("Europe/Madrid")

_MITECO_FUEL_FIELDS: tuple[tuple[str, str], ...] = (
    ("Precio Gasolina 95 E5", "G95E5"),
    ("Precio Gasolina 98 E5", "G98E5"),
    ("Precio Gasoleo A", "GOA"),
    ("Precio Gasoleo Premium", "GOA_PLUS"),
    ("Precio Gases licuados del petróleo", "GLP"),
)


class MitecoIngestResult(BaseModel):
    """Resultado de una ejecución de ingesta MITECO."""

    parsed_count: int
    skipped_count: int
    persisted_count: int
    fetched_at: datetime
    warnings: list[str] = Field(default_factory=list)


def _parse_decimal_comma(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        val = Decimal(text)
    except InvalidOperation:
        return None
    if val <= Decimal("0") or val >= Decimal("10"):
        return None
    return val.quantize(Decimal("0.001"))


def _parse_coord(raw: Any, *, min_val: float, max_val: float) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    if not (min_val <= val <= max_val):
        return None
    return val


def _parse_miteco_fecha(raw: Any, fallback: datetime) -> datetime:
    """Convierte 'Fecha' de MITECO ('dd/mm/YYYY H:M:S' Europe/Madrid) a UTC."""
    if not raw:
        return fallback
    text = str(raw).strip()
    try:
        naive = datetime.strptime(text, "%d/%m/%Y %H:%M:%S")
        return naive.replace(tzinfo=_MADRID_TZ).astimezone(UTC)
    except ValueError:
        return fallback


def parse_miteco_payload(
    payload: dict[str, Any],
    *,
    now_utc: datetime | None = None,
) -> tuple[list[MitecoStationRecord], int, list[str]]:
    """Normaliza coordenadas (comas decimales WGS84) y precios del JSON oficial MITECO."""
    raw_list = payload.get("ListaEESSPrecio")
    if not isinstance(raw_list, list):
        raise ValueError("Payload MITECO inválido: falta la lista 'ListaEESSPrecio'.")

    fetched_at = (now_utc or datetime.now(UTC)).astimezone(UTC)
    stations: list[MitecoStationRecord] = []
    skipped = 0

    for item in raw_list:
        if not isinstance(item, dict):
            skipped += 1
            continue
        station_id = str(item.get("IDEESS") or "").strip()
        lat = _parse_coord(item.get("Latitud"), min_val=-90.0, max_val=90.0)
        lon = _parse_coord(item.get("Longitud (WGS84)"), min_val=-180.0, max_val=180.0)
        if not station_id or lat is None or lon is None:
            skipped += 1
            continue

        prices: dict[str, str] = {}
        for field_name, fuel_code in _MITECO_FUEL_FIELDS:
            parsed_price = _parse_decimal_comma(item.get(field_name))
            if parsed_price is not None:
                prices[fuel_code] = str(parsed_price)

        if not prices:
            skipped += 1
            continue

        stations.append(
            MitecoStationRecord(
                station_id=station_id,
                rotulo=str(item.get("Rótulo") or "SIN RÓTULO").strip(),
                municipality=str(item.get("Municipio") or "").strip(),
                province=str(item.get("Provincia") or "").strip(),
                address=str(item.get("Dirección") or "").strip(),
                schedule=str(item.get("Horario") or "L-D: 24H").strip(),
                lat=lat,
                lon=lon,
                latest_prices=prices,
                updated_at=fetched_at,
            )
        )

    warnings: list[str] = []
    if skipped > 0:
        warnings.append(
            f"MITECO: {skipped} estaciones omitidas por coordenadas inválidas o sin precios."
        )
    return stations, skipped, warnings


async def ingest_miteco(
    repo: ServerRepository,
    *,
    http_client: httpx.AsyncClient | None = None,
    url: str | None = None,
    urls: Sequence[str] | None = None,
    now_utc: datetime | None = None,
    max_retries: int = 2,
    retry_delay: float = 0.2,
    min_stations: int = DEFAULT_MIN_VALID_STATIONS,
) -> MitecoIngestResult:
    """Descarga el feed oficial MITECO (con failover entre mirrors) y actualiza fuel_stations."""
    fetched_at = (now_utc or datetime.now(UTC)).astimezone(UTC)
    target_urls: tuple[str, ...]
    if url is not None:
        target_urls = (url,)
    elif urls is not None:
        target_urls = tuple(urls)
    else:
        target_urls = MITECO_STATIONS_URLS

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
    feed_ts: datetime | None = None
    stations: list[MitecoStationRecord] = []
    skipped = 0
    warnings: list[str] = []
    last_exc: Exception | None = None
    failover_warnings: list[str] = []
    try:
        for idx, candidate_url in enumerate(target_urls):
            mirror_retries = max_retries if idx == len(target_urls) - 1 else 0
            try:
                resp = await request_with_retry(
                    client,
                    "GET",
                    candidate_url,
                    headers={"Accept": "application/json"},
                    max_retries=mirror_retries,
                    retry_delay=retry_delay,
                )
                resp.raise_for_status()
                candidate_payload = resp.json()
                if not isinstance(candidate_payload, dict):
                    raise ValueError("Respuesta MITECO inválida: raíz JSON no es objeto.")
                raw_list = candidate_payload.get("ListaEESSPrecio")
                if not isinstance(raw_list, list):
                    raise ValueError("Payload MITECO inválido: falta la lista 'ListaEESSPrecio'.")
                if len(raw_list) < min_stations:
                    raise ValueError(
                        f"Snapshot MITECO insuficiente: {len(raw_list)} estaciones "
                        f"(mínimo requerido: {min_stations})."
                    )
                cand_ts = _parse_miteco_fecha(candidate_payload.get("Fecha"), fetched_at)
                cand_stations, cand_skipped, cand_warnings = parse_miteco_payload(
                    candidate_payload, now_utc=cand_ts
                )
                if len(cand_stations) < min_stations:
                    raise ValueError(
                        f"Estaciones MITECO válidas insuficientes: {len(cand_stations)} "
                        f"(mínimo requerido: {min_stations})."
                    )
                feed_ts = cand_ts
                stations = cand_stations
                skipped = cand_skipped
                warnings = cand_warnings
                if idx > 0:
                    failover_warnings.append(
                        f"MITECO: failover aplicado hacia espejo oficial ({candidate_url})."
                    )
                break
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                last_exc = exc
        if feed_ts is None:
            assert last_exc is not None
            raise last_exc
    finally:
        if owns_client:
            await client.aclose()

    persisted = await repo.upsert_miteco_stations(stations, feed_ts.date())
    return MitecoIngestResult(
        parsed_count=len(stations),
        skipped_count=skipped,
        persisted_count=persisted,
        fetched_at=feed_ts,
        warnings=[*failover_warnings, *warnings],
    )
