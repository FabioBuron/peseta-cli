"""Generación de deep links con parada inyectada y re-export del parser seguro de Maps."""

from collections.abc import Sequence
from urllib.parse import quote_plus, urlencode

from peseta_core.fuel.models import GeoPoint
from peseta_core.maps_url import (
    APPLE_MAPS_MULTISTOP_WARNING,
    ParsedMapsRoute,
    parse_maps_route_url,
)

ParsedMapRoute = ParsedMapsRoute

__all__ = [
    "APPLE_MAPS_MULTISTOP_WARNING",
    "ParsedMapRoute",
    "ParsedMapsRoute",
    "build_apple_maps_dir_url",
    "build_apple_maps_multistop_url",
    "build_google_maps_dir_url",
    "build_google_maps_multistop_url",
    "parse_maps_url",
]


def _format_coords(point: GeoPoint) -> str:
    return f"{point.lat:.6f},{point.lon:.6f}"


def build_google_maps_multistop_url(
    origin: GeoPoint,
    destination: GeoPoint,
    stops: Sequence[GeoPoint],
    *,
    avoid_tolls: bool = False,
) -> str:
    """Construye un deep link oficial de Google Maps con 0, 1 o múltiples waypoints."""
    params: dict[str, str] = {
        "api": "1",
        "origin": _format_coords(origin),
        "destination": _format_coords(destination),
        "travelmode": "driving",
    }
    if stops:
        params["waypoints"] = "|".join(_format_coords(stop) for stop in stops)
    if avoid_tolls:
        params["avoid"] = "tolls"
    query = urlencode(params)
    return f"https://www.google.com/maps/dir/?{query}"


def build_google_maps_dir_url(
    origin: GeoPoint,
    destination: GeoPoint,
    stop: GeoPoint,
    *,
    avoid_tolls: bool = False,
) -> str:
    """Construye un deep link oficial de Google Maps con una parada como waypoint."""
    return build_google_maps_multistop_url(origin, destination, (stop,), avoid_tolls=avoid_tolls)


def build_apple_maps_multistop_url(
    origin: GeoPoint,
    destination: GeoPoint,
    stops: Sequence[GeoPoint],
    *,
    avoid_tolls: bool = False,
) -> tuple[str, str]:
    """Construye enlace Apple Maps con +to: encadenado y devuelve su aviso de limitación web."""
    saddr = quote_plus(_format_coords(origin))
    chain = [*stops, destination]
    daddr = "+to:".join(quote_plus(_format_coords(pt)) for pt in chain)
    avoid_suffix = "&avoid=tolls" if avoid_tolls else ""
    return (
        f"https://maps.apple.com/?saddr={saddr}&daddr={daddr}&dirflg=d{avoid_suffix}",
        APPLE_MAPS_MULTISTOP_WARNING,
    )


def build_apple_maps_dir_url(
    origin: GeoPoint,
    destination: GeoPoint,
    stop: GeoPoint,
    *,
    avoid_tolls: bool = False,
) -> tuple[str, str]:
    """Construye enlace Apple Maps con +to: y devuelve siempre su aviso de limitación web."""
    return build_apple_maps_multistop_url(origin, destination, (stop,), avoid_tolls=avoid_tolls)


def parse_maps_url(url: str) -> ParsedMapRoute:
    """Extrae origen, destino y paradas desde URLs oficiales de Google/Apple Maps."""
    return parse_maps_route_url(url)
