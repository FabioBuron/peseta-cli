"""Cliente directo del feed MITECO para fallback de carburantes con caché SQLite."""

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from peseta_cli.storage.db import LocalDatabase
from peseta_core.fuel.models import FuelType

MITECO_STATIONS_URLS: tuple[str, ...] = (
    "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
)
MITECO_STATIONS_URL = MITECO_STATIONS_URLS[0]
_MADRID_TZ = ZoneInfo("Europe/Madrid")

_MITECO_FUEL_FIELDS: tuple[tuple[str, FuelType], ...] = (
    ("Precio Gasolina 95 E5", "G95E5"),
    ("Precio Gasolina 98 E5", "G98E5"),
    ("Precio Gasoleo A", "GOA"),
    ("Precio Gasoleo Premium", "GOA_PLUS"),
    ("Precio Gases licuados del petróleo", "GLP"),
)


class MitecoStation(BaseModel):
    """Estación normalizada desde el feed oficial MITECO."""

    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str = ""
    schedule: str = "L-D: 24H"
    lat: float
    lon: float
    prices: dict[FuelType, Decimal]


class MitecoFetchResult(BaseModel):
    """Resultado de lectura MITECO con trazabilidad de caché y degradación."""

    stations: list[MitecoStation] = Field(default_factory=list)
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    warnings: list[str] = Field(default_factory=list)


def _parse_decimal(raw: Any) -> Decimal | None:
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
    return val if min_val <= val <= max_val else None


def _parse_miteco_fecha(raw: Any, fallback: datetime) -> datetime:
    """Convierte el campo 'Fecha' de MITECO ('dd/mm/YYYY H:M:S' Europe/Madrid) a UTC."""
    if not raw:
        return fallback
    text = str(raw).strip()
    try:
        naive = datetime.strptime(text, "%d/%m/%Y %H:%M:%S")
        return naive.replace(tzinfo=_MADRID_TZ).astimezone(UTC)
    except ValueError:
        return fallback


def parse_miteco_stations(payload: dict[str, Any]) -> list[MitecoStation]:
    """Convierte el JSON oficial de MITECO a lista tipada de estaciones."""
    raw_list = payload.get("ListaEESSPrecio")
    if not isinstance(raw_list, list):
        raise ValueError("Respuesta MITECO inválida: falta 'ListaEESSPrecio'.")

    stations: list[MitecoStation] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        station_id = str(item.get("IDEESS") or "").strip()
        lat = _parse_coord(item.get("Latitud"), min_val=-90.0, max_val=90.0)
        lon = _parse_coord(item.get("Longitud (WGS84)"), min_val=-180.0, max_val=180.0)
        if not station_id or lat is None or lon is None:
            continue

        prices: dict[FuelType, Decimal] = {}
        for field_name, fuel_type in _MITECO_FUEL_FIELDS:
            val = _parse_decimal(item.get(field_name))
            if val is not None:
                prices[fuel_type] = val
        if not prices:
            continue

        stations.append(
            MitecoStation(
                station_id=station_id,
                rotulo=str(item.get("Rótulo") or "SIN RÓTULO").strip(),
                municipality=str(item.get("Municipio") or "").strip(),
                province=str(item.get("Provincia") or "").strip(),
                address=str(item.get("Dirección") or "").strip(),
                schedule=str(item.get("Horario") or "L-D: 24H").strip(),
                lat=lat,
                lon=lon,
                prices=prices,
            )
        )
    if not stations:
        raise ValueError(
            "Respuesta MITECO sin estaciones válidas (ListaEESSPrecio vacío o corrupto)."
        )
    return stations


class MitecoClient:
    """Cliente directo MITECO con caché TTL de 60 minutos en SQLite local."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 20.0,
        urls: tuple[str, ...] = MITECO_STATIONS_URLS,
    ) -> None:
        self.db = db
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.urls = urls

    def fetch_stations(
        self,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> MitecoFetchResult:
        """Obtiene estaciones MITECO desde caché SQLite (TTL 60 min) o descarga directa."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)

        if self.db is not None:
            cached = self.db.get_cached_miteco(now_utc=current_now, ttl_minutes=60)
            if cached is not None:
                raw_json, fetched_at = cached
                payload = json.loads(raw_json)
                return MitecoFetchResult(
                    stations=parse_miteco_stations(payload),
                    source="sqlite_cache:miteco",
                    degraded_mode=False,
                    data_freshness=_parse_miteco_fecha(payload.get("Fecha"), fetched_at),
                )

        if offline:
            return self._fallback_stale("Modo offline activo: no se descarga el feed MITECO.")

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        errors: list[str] = []
        try:
            for idx, candidate_url in enumerate(self.urls):
                try:
                    resp = client.get(candidate_url, headers={"Accept": "application/json"})
                    resp.raise_for_status()
                    payload = resp.json()
                    if not isinstance(payload, dict):
                        raise ValueError("JSON MITECO inesperado: raíz no es objeto.")
                    stations = parse_miteco_stations(payload)
                    if self.db is not None:
                        self.db.save_miteco_cache(json.dumps(payload), fetched_at=current_now)
                    warnings = (
                        [
                            "Endpoint primario MITECO no disponible; resuelto vía espejo oficial "
                            f"({candidate_url})."
                        ]
                        if idx > 0
                        else []
                    )
                    return MitecoFetchResult(
                        stations=stations,
                        source="miteco_direct",
                        degraded_mode=False,
                        data_freshness=_parse_miteco_fecha(payload.get("Fecha"), current_now),
                        warnings=warnings,
                    )
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    errors.append(f"{candidate_url}: {exc}")
            return self._fallback_stale(
                f"Error al consultar feed directo MITECO ({'; '.join(errors)})."
            )
        finally:
            if owns_client:
                client.close()

    def _fallback_stale(self, reason: str) -> MitecoFetchResult:
        if self.db is not None:
            stale = self.db.get_stale_cached_miteco()
            if stale is not None:
                raw_json, fetched_at = stale
                payload = json.loads(raw_json)
                return MitecoFetchResult(
                    stations=parse_miteco_stations(payload),
                    source="sqlite_stale_cache:miteco",
                    degraded_mode=True,
                    data_freshness=fetched_at,
                    warnings=[f"{reason} Usando caché local de MITECO en modo degradado."],
                )
        return MitecoFetchResult(
            stations=[],
            source="unavailable",
            degraded_mode=True,
            data_freshness=None,
            warnings=[f"{reason} No hay estaciones MITECO cacheadas en SQLite."],
        )
