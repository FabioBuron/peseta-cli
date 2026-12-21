"""Cliente Valhalla (HTTP) y decodificador polyline6 para cálculo de rutas y desvíos."""

import logging
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from peseta_core.fuel.models import FuelError, GeoPoint
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT, request_with_retry

logger = logging.getLogger("peseta_server.routing.valhalla")


def decode_polyline6(encoded: str) -> list[tuple[float, float]]:
    """Decodifica una polilínea de Valhalla (precisión 1e-6) a pares (lat, lon)."""
    coords: list[tuple[float, float]] = []
    index = 0
    lat = 0
    lon = 0
    length = len(encoded)

    while index < length:
        for is_lon in (False, True):
            shift = 0
            result = 0
            while True:
                if index >= length:
                    raise FuelError("Polilínea6 de Valhalla truncada o corrupta.")
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lon:
                lon += delta
            else:
                lat += delta
        coords.append((lat / 1_000_000.0, lon / 1_000_000.0))
    return coords


def coords_to_linestring_wkt(coords: Sequence[tuple[float, float]]) -> str:
    """Convierte pares (lat, lon) a WKT 'LINESTRING(lon lat, ...)' para PostGIS."""
    if len(coords) < 2:
        raise FuelError("Se requieren al menos dos puntos para construir un LineString.")
    pairs = ", ".join(f"{lon:.6f} {lat:.6f}" for lat, lon in coords)
    return f"LINESTRING({pairs})"


class ValhallaRouteSummary(BaseModel):
    """Resumen geométrico y métrico devuelto por /route de Valhalla."""

    distance_km: Decimal
    duration_min: Decimal
    linestring_wkt: str
    coordinates: list[tuple[float, float]]
    uses_ferry: bool = False


class ValhallaMatrixEntry(BaseModel):
    """Resultado individual de la matriz rápida /sources_to_targets."""

    target_index: int
    distance_km: Decimal
    duration_min: Decimal


class ValhallaClient(Protocol):
    """Puerto del motor de rutas Valhalla para permitir inyección en tests."""

    async def health(self) -> bool: ...

    async def base_route(self, points: Sequence[GeoPoint]) -> ValhallaRouteSummary: ...

    async def sources_to_targets(
        self,
        sources: Sequence[GeoPoint],
        targets: Sequence[GeoPoint],
    ) -> list[ValhallaMatrixEntry]: ...

    async def route_with_fuel_stop(
        self,
        origin: GeoPoint,
        stop: GeoPoint,
        destination: GeoPoint,
    ) -> ValhallaRouteSummary: ...


def _parse_valhalla_route_response(payload: dict[str, Any]) -> ValhallaRouteSummary:
    trip = payload.get("trip")
    if not isinstance(trip, dict):
        raise FuelError("Respuesta de Valhalla sin objeto 'trip'.")
    summary = trip.get("summary")
    legs = trip.get("legs")
    if not isinstance(summary, dict) or not isinstance(legs, list) or not legs:
        raise FuelError("Respuesta de Valhalla incompleta.")

    distance_km = Decimal(str(summary["length"])).quantize(Decimal("0.01"))
    duration_min = (Decimal(str(summary["time"])) / Decimal("60")).quantize(Decimal("0.1"))

    all_coords: list[tuple[float, float]] = []
    uses_ferry = bool(summary.get("has_ferry"))
    for leg in legs:
        leg_summary = leg.get("summary")
        if isinstance(leg_summary, dict) and leg_summary.get("has_ferry"):
            uses_ferry = True
        maneuvers = leg.get("maneuvers")
        if isinstance(maneuvers, list):
            for man in maneuvers:
                if not isinstance(man, dict):
                    continue
                travel_type = str(man.get("travel_type") or "").lower()
                man_type = man.get("type")
                instruction = str(man.get("instruction") or "").lower()
                if travel_type == "ferry" or man_type in {28, 29} or "ferry" in instruction:
                    uses_ferry = True
                    break
        shape = leg.get("shape")
        if isinstance(shape, str) and shape:
            leg_coords = decode_polyline6(shape)
            if all_coords and leg_coords and all_coords[-1] == leg_coords[0]:
                all_coords.extend(leg_coords[1:])
            else:
                all_coords.extend(leg_coords)

    wkt = coords_to_linestring_wkt(all_coords)
    return ValhallaRouteSummary(
        distance_km=distance_km,
        duration_min=duration_min,
        linestring_wkt=wkt,
        coordinates=all_coords,
        uses_ferry=uses_ferry,
    )


class HttpValhallaClient:
    """Cliente HTTP asíncrono contra un servicio Valhalla Docker."""

    def __init__(
        self,
        base_url: str = "http://valhalla:8002",
        *,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 2,
        retry_delay: float = 0.2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http_client = http_client
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    async def health(self) -> bool:
        """Comprueba si Valhalla responde en /status."""
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=5.0)
        try:
            resp = await client.get(f"{self.base_url}/status")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False
        finally:
            if owns_client:
                await client.aclose()

    async def base_route(self, points: Sequence[GeoPoint]) -> ValhallaRouteSummary:
        """Calcula la ruta base (/route) entre origen, waypoints y destino."""
        if len(points) < 2:
            raise FuelError("Se necesitan al menos origen y destino para calcular la ruta.")
        payload = {
            "locations": [{"lat": p.lat, "lon": p.lon, "type": "break"} for p in points],
            "costing": "auto",
            "directions_options": {"units": "kilometers"},
        }
        return await self._post_route(payload)

    async def sources_to_targets(
        self,
        sources: Sequence[GeoPoint],
        targets: Sequence[GeoPoint],
    ) -> list[ValhallaMatrixEntry]:
        """Ejecuta Pasada 1 (/sources_to_targets) para descartar accesos lejanos."""
        if not sources or not targets:
            return []
        payload = {
            "sources": [{"lat": s.lat, "lon": s.lon} for s in sources],
            "targets": [{"lat": t.lat, "lon": t.lon} for t in targets],
            "costing": "auto",
            "units": "kilometers",
        }
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
        try:
            resp = await request_with_retry(
                client,
                "POST",
                f"{self.base_url}/sources_to_targets",
                json=payload,
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
            )
            resp.raise_for_status()
            data = resp.json()
            matrix = data.get("sources_to_targets")
            if not isinstance(matrix, list) or not matrix or not isinstance(matrix[0], list):
                raise FuelError("Respuesta inválida de Valhalla /sources_to_targets.")

            entries: list[ValhallaMatrixEntry] = []
            for cell in matrix[0]:
                dist_raw = cell.get("distance")
                time_raw = cell.get("time")
                if dist_raw is None or time_raw is None:
                    continue
                entries.append(
                    ValhallaMatrixEntry(
                        target_index=int(cell["to_index"]),
                        distance_km=Decimal(str(dist_raw)).quantize(Decimal("0.01")),
                        duration_min=(Decimal(str(time_raw)) / Decimal("60")).quantize(
                            Decimal("0.1")
                        ),
                    )
                )
            return entries
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, FuelError):
                raise
            logger.warning("Fallo en Valhalla /sources_to_targets: %s", exc)
            raise FuelError(
                "El motor de rutas no pudo estimar los desvíos en la matriz de estaciones."
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

    async def route_with_fuel_stop(
        self,
        origin: GeoPoint,
        stop: GeoPoint,
        destination: GeoPoint,
    ) -> ValhallaRouteSummary:
        """Ejecuta Pasada 2 (/route) usando type='break' sin heading rígido sobre el surtidor."""
        payload = {
            "locations": [
                {"lat": origin.lat, "lon": origin.lon, "type": "break"},
                {
                    "lat": stop.lat,
                    "lon": stop.lon,
                    "type": "break",
                    "preferred_side": "same",
                },
                {"lat": destination.lat, "lon": destination.lon, "type": "break"},
            ],
            "costing": "auto",
            "directions_options": {"units": "kilometers"},
        }
        return await self._post_route(payload)

    async def _post_route(self, payload: dict[str, Any]) -> ValhallaRouteSummary:
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
        try:
            resp = await request_with_retry(
                client,
                "POST",
                f"{self.base_url}/route",
                json=payload,
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise FuelError("Respuesta inválida de Valhalla /route.")
            return _parse_valhalla_route_response(data)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, FuelError):
                raise
            logger.warning("Fallo en Valhalla /route: %s", exc)
            raise FuelError(
                "El motor de rutas no pudo calcular un trayecto por carretera válido "
                "para esta ruta."
            ) from exc
        finally:
            if owns_client:
                await client.aclose()
