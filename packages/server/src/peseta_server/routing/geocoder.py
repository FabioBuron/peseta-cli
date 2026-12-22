"""Servicio de geocodificación Photon/Nominatim con caché persistente en PostGIS."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel

from peseta_core.fuel.models import FuelError, GeoPoint
from peseta_server import __version__
from peseta_server.db.repository import GeocodeCacheEntry, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT, request_with_retry

_COORDS_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


_DEFAULT_USER_AGENT = f"peseta-server/{__version__} (+https://github.com/FabioBuron/peseta-cli)"
_NOMINATIM_FALLBACK_URL = "https://nominatim.openstreetmap.org/search"


def _feature_priority(feat: dict[str, Any]) -> tuple[int, int]:
    """Puntúa resultados de Photon priorizando ciudades españolas frente a homónimos extranjeros."""
    props = feat.get("properties")
    if not isinstance(props, dict):
        return (0, 0)
    code = str(props.get("countrycode") or "").strip().upper()
    country = str(props.get("country") or "").strip().lower()
    in_spain = 1 if (code == "ES" or country in {"españa", "spain"}) else 0

    ftype = str(props.get("type") or "").strip().lower()
    osm_value = str(props.get("osm_value") or "").strip().lower()
    if osm_value == "city":
        place_score = 4
    elif ftype == "city" and osm_value == "administrative":
        place_score = 3
    elif ftype == "city":
        place_score = 2
    elif ftype in {"county", "state", "district", "locality"}:
        place_score = 1
    else:
        place_score = 0
    return (in_spain, place_score)


def _select_spanish_feature(features: list[dict[str, Any]]) -> dict[str, Any]:
    """Selecciona la mejor coincidencia dentro de España preservando orden de relevancia."""
    return max(features, key=_feature_priority)


class GeocodeResult(BaseModel):
    """Resultado de geocodificación con trazabilidad de caché y frescura."""

    point: GeoPoint
    display_name: str
    provider: str
    cached: bool
    freshness: datetime


class GeocoderService:
    """Geocodificador cacheado en geocode_cache con cliente HTTP inyectable."""

    def __init__(
        self,
        repo: ServerRepository,
        *,
        http_client: httpx.AsyncClient | None = None,
        base_url: str = "https://photon.komoot.io/api",
        ttl_days: int = 30,
        max_retries: int = 2,
        retry_delay: float = 0.2,
        enable_nominatim_fallback: bool = True,
    ) -> None:
        self.repo = repo
        self._http_client = http_client
        self.base_url = base_url.rstrip("/")
        self.ttl_days = ttl_days
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.enable_nominatim_fallback = enable_nominatim_fallback

    async def geocode(
        self,
        query: str,
        *,
        now_utc: datetime | None = None,
    ) -> GeocodeResult:
        """Resuelve coordenadas desde texto o par 'lat,lon' usando geocode_cache."""
        cleaned = query.strip()
        if not cleaned:
            raise FuelError("La ubicación a geocodificar está vacía.")

        now = (now_utc or datetime.now(UTC)).astimezone(UTC)

        coord_match = _COORDS_RE.fullmatch(cleaned)
        if coord_match is not None:
            lat = float(coord_match.group(1))
            lon = float(coord_match.group(2))
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise FuelError(f"Coordenadas fuera de rango WGS84: {cleaned!r}.")
            return GeocodeResult(
                point=GeoPoint(lat=lat, lon=lon, label=cleaned),
                display_name=cleaned,
                provider="direct_coords",
                cached=False,
                freshness=now,
            )

        query_norm = " ".join(cleaned.lower().split())
        cached = await self.repo.get_geocode_cache(query_norm, now_utc=now)
        if cached is not None:
            return GeocodeResult(
                point=GeoPoint(lat=cached.lat, lon=cached.lon, label=cached.display_name),
                display_name=cached.display_name,
                provider=cached.provider,
                cached=True,
                freshness=now,
            )

        lat, lon, display_name, provider = await self._fetch_remote(cleaned)
        expires_at = now + timedelta(days=self.ttl_days)
        await self.repo.put_geocode_cache(
            GeocodeCacheEntry(
                query_norm=query_norm,
                lat=lat,
                lon=lon,
                display_name=display_name,
                provider=provider,
                expires_at=expires_at,
            )
        )
        return GeocodeResult(
            point=GeoPoint(lat=lat, lon=lon, label=display_name),
            display_name=display_name,
            provider=provider,
            cached=False,
            freshness=now,
        )

    async def _fetch_nominatim(
        self, client: httpx.AsyncClient, url: str, query: str
    ) -> tuple[float, float, str, str]:
        data: Any = []
        for countrycodes in ("es", "es,pt,ad,fr"):
            resp = await request_with_retry(
                client,
                "GET",
                url,
                params={"q": query, "format": "json", "limit": 1, "countrycodes": countrycodes},
                headers={"User-Agent": _DEFAULT_USER_AGENT},
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list) and data:
                break
        if not isinstance(data, list) or not data:
            raise FuelError(f"No se encontraron coordenadas para {query!r}.")
        first = data[0]
        return (
            float(first["lat"]),
            float(first["lon"]),
            str(first.get("display_name") or query),
            "nominatim",
        )

    async def _fetch_photon(
        self, client: httpx.AsyncClient, url: str, query: str
    ) -> tuple[float, float, str, str]:
        # Photon en producción da 403 sin User-Agent y 400 con lang=es (solo default/de/en/fr).
        # BBox español (Península, Baleares, Canarias, Ceuta/Melilla) evita homónimos LatAm/EEUU.
        resp = await request_with_retry(
            client,
            "GET",
            url,
            params={"q": query, "limit": 10, "bbox": "-18.5,27.5,4.5,43.8"},
            headers={"User-Agent": _DEFAULT_USER_AGENT},
            max_retries=self.max_retries,
            retry_delay=self.retry_delay,
        )
        resp.raise_for_status()
        payload = resp.json()
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            raise FuelError(f"No se encontraron coordenadas para {query!r}.")
        feat = _select_spanish_feature(features)
        coords = feat["geometry"]["coordinates"]
        props = feat.get("properties") or {}
        parts = [str(props[k]) for k in ("name", "city", "state", "country") if props.get(k)]
        label = ", ".join(dict.fromkeys(parts)) or query
        return float(coords[1]), float(coords[0]), label, "photon"

    async def _fetch_remote(self, query: str) -> tuple[float, float, str, str]:
        """Consulta Photon (por defecto, con respaldo Nominatim) o Nominatim directo."""
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
        try:
            is_nominatim = "nominatim" in self.base_url.lower()
            if is_nominatim:
                return await self._fetch_nominatim(client, self.base_url, query)

            try:
                return await self._fetch_photon(client, self.base_url, query)
            except (httpx.HTTPError, FuelError):
                if self.enable_nominatim_fallback and self.base_url.startswith(
                    "https://photon.komoot.io"
                ):
                    return await self._fetch_nominatim(client, _NOMINATIM_FALLBACK_URL, query)
                raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            if isinstance(exc, FuelError):
                raise
            raise FuelError(f"Error geocodificando {query!r}: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()
