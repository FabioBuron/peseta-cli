"""Generación de deep links con parada inyectada y parser best-effort de URLs de Maps."""

import re
from typing import Literal
from urllib.parse import parse_qs, quote_plus, unquote_plus, urlencode, urlparse

from pydantic import BaseModel, Field

from peseta_core.fuel.models import GeoPoint, MapUrlParseError

APPLE_MAPS_MULTISTOP_WARNING = (
    "Apple Maps tiene soporte limitado e inconsistente de múltiples paradas (+to:) por URL web "
    "en navegador; utiliza el enlace de Google Maps si necesitas la parada inyectada."
)

_CURRENT_LOCATION_TOKENS = frozenset(
    {
        "mi ubicacion",
        "mi ubicación",
        "my location",
        "current location",
        "ubicacion actual",
        "ubicación actual",
        "tu ubicacion",
        "tu ubicación",
        "your location",
    }
)


class ParsedMapRoute(BaseModel):
    """Ruta extraída en modo best-effort desde una URL de Google Maps o Apple Maps."""

    provider: Literal["google_maps", "apple_maps"]
    origin: str
    destination: str
    waypoints: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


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


def _ensure_valid_location(raw: str | None, *, role: str) -> str:
    """Valida que un extremo de ruta exista y no sea un placeholder dinámico."""
    cleaned = unquote_plus((raw or "").strip())
    if not cleaned:
        raise MapUrlParseError(
            f"Falta '{role}' en la URL de mapas. Especifica la ruta manualmente con --from y --to."
        )
    if cleaned.lower() in _CURRENT_LOCATION_TOKENS:
        raise MapUrlParseError(
            f"La URL usa '{cleaned}' como {role} y no incluye coordenadas explícitas; "
            "indica la ruta manualmente con --from y --to."
        )
    return cleaned


def _split_apple_daddr(raw_daddr: str) -> list[str]:
    """Divide destinos múltiples separados por '+to:' o ' to:' tras parse_qs."""
    parts = re.split(r"(?:\+| )to:", raw_daddr, flags=re.IGNORECASE)
    return [unquote_plus(part).strip() for part in parts if part.strip()]


def parse_maps_url(url: str) -> ParsedMapRoute:
    """Extrae origen, destino y paradas desde URLs de Google/Apple Maps sin scraping HTML."""
    cleaned = url.strip()
    if not cleaned:
        raise MapUrlParseError("La URL de ruta está vacía.")

    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise MapUrlParseError(f"URL de ruta inválida: {url!r}.")

    if "consent.google." in host:
        raise MapUrlParseError(
            "Google Maps devolvió pantalla de consentimiento (consent.google.com) sin ruta "
            "legible; indica la ruta manualmente con --from y --to."
        )

    if host in {"maps.app.goo.gl", "goo.gl"}:
        raise MapUrlParseError(
            f"La URL acortada ({host}) debe resolverse antes de parsear o indicar --from y --to."
        )

    params = parse_qs(parsed.query, keep_blank_values=True)

    if host.endswith("maps.apple.com"):
        origin = _ensure_valid_location((params.get("saddr") or [""])[0], role="origen")
        daddr_raw = (params.get("daddr") or [""])[0]
        stops = _split_apple_daddr(daddr_raw)
        if not stops:
            raise MapUrlParseError(
                "La URL de Apple Maps no contiene destino ('daddr'); usa --from y --to."
            )
        destination = _ensure_valid_location(stops[-1], role="destino")
        waypoints = stops[:-1]
        warnings = [APPLE_MAPS_MULTISTOP_WARNING] if waypoints else []
        return ParsedMapRoute(
            provider="apple_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
            warnings=warnings,
        )

    if "google." in host and ("/maps" in parsed.path or host.startswith("maps.google.")):
        if "origin" in params or "destination" in params:
            origin = _ensure_valid_location((params.get("origin") or [""])[0], role="origen")
            destination = _ensure_valid_location(
                (params.get("destination") or [""])[0], role="destino"
            )
            wp_raw = (params.get("waypoints") or [""])[0]
            waypoints = [unquote_plus(w).strip() for w in wp_raw.split("|") if w.strip()]
            return ParsedMapRoute(
                provider="google_maps",
                origin=origin,
                destination=destination,
                waypoints=waypoints,
            )

        if "saddr" in params or "daddr" in params:
            origin = _ensure_valid_location((params.get("saddr") or [""])[0], role="origen")
            stops = _split_apple_daddr((params.get("daddr") or [""])[0])
            if not stops:
                raise MapUrlParseError("Falta destino ('daddr') en la URL de Google Maps.")
            return ParsedMapRoute(
                provider="google_maps",
                origin=origin,
                destination=_ensure_valid_location(stops[-1], role="destino"),
                waypoints=stops[:-1],
            )

        if "/maps/dir/" in parsed.path:
            after_dir = parsed.path.split("/maps/dir/", maxsplit=1)[1]
            raw_segments = after_dir.split("/")
            # Si el primer segmento está vacío (/maps/dir//Destino), el origen fue omitido.
            if raw_segments and raw_segments[0] == "":
                raise MapUrlParseError(
                    "La URL de Google Maps omite el origen (/maps/dir//...); "
                    "indica la ruta manualmente con --from y --to."
                )
            place_segments = [
                seg
                for seg in raw_segments
                if seg and not seg.startswith("@") and not seg.startswith("data=")
            ]
            if len(place_segments) < 2:
                raise MapUrlParseError(
                    "No se pudieron extraer origen y destino de la ruta de Google Maps; "
                    "usa --from y --to."
                )
            origin = _ensure_valid_location(place_segments[0], role="origen")
            destination = _ensure_valid_location(place_segments[-1], role="destino")
            waypoints = [unquote_plus(seg).strip() for seg in place_segments[1:-1]]
            return ParsedMapRoute(
                provider="google_maps",
                origin=origin,
                destination=destination,
                waypoints=waypoints,
            )

        raise MapUrlParseError(
            "La URL de Google Maps no contiene una ruta reconocible "
            "(/maps/dir/ o origin/destination)."
        )

    raise MapUrlParseError(f"Proveedor de mapas no soportado para --url: {host!r}.")
