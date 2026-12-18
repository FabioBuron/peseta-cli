"""Generación de deep links con parada inyectada y re-export del parser seguro de Maps."""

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
    "build_google_maps_dir_url",
    "parse_maps_url",
]


def _format_coords(point: GeoPoint) -> str:
    return f"{point.lat:.6f},{point.lon:.6f}"


def build_google_maps_dir_url(origin: GeoPoint, destination: GeoPoint, stop: GeoPoint) -> str:
    """Construye un deep link oficial de Google Maps con la gasolinera como waypoint."""
    query = urlencode(
        {
            "api": "1",
            "origin": _format_coords(origin),
            "destination": _format_coords(destination),
            "waypoints": _format_coords(stop),
            "travelmode": "driving",
        }
    )
    return f"https://www.google.com/maps/dir/?{query}"


def build_apple_maps_dir_url(
    origin: GeoPoint,
    destination: GeoPoint,
    stop: GeoPoint,
) -> tuple[str, str]:
    """Construye enlace Apple Maps con +to: y devuelve siempre su aviso de limitación web."""
    saddr = quote_plus(_format_coords(origin))
    daddr = f"{quote_plus(_format_coords(stop))}+to:{quote_plus(_format_coords(destination))}"
    return (
        f"https://maps.apple.com/?saddr={saddr}&daddr={daddr}&dirflg=d",
        APPLE_MAPS_MULTISTOP_WARNING,
    )


def parse_maps_url(url: str) -> ParsedMapRoute:
    """Extrae origen, destino y paradas desde URLs oficiales de Google/Apple Maps."""
    return parse_maps_route_url(url)
