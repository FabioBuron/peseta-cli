"""Parser puro (sin red) de URLs de Google Maps y Apple Maps con validación anti-SSRF."""

from __future__ import annotations

import ipaddress
import re
from typing import Literal
from urllib.parse import ParseResult, parse_qs, unquote_plus, urlparse

from pydantic import BaseModel, Field

from peseta_core.fuel_errors import MapUrlParseError

APPLE_MAPS_MULTISTOP_WARNING = (
    "Apple Maps tiene soporte limitado e inconsistente de múltiples paradas (+to:) por URL web "
    "en navegador; utiliza el enlace de Google Maps si necesitas la parada inyectada."
)

_MAX_URL_LEN = 4096

_ALLOWED_GOOGLE_HOSTS = frozenset(
    {
        "google.com",
        "www.google.com",
        "google.es",
        "www.google.es",
        "maps.google.com",
        "maps.google.es",
    }
)
_ALLOWED_APPLE_HOSTS = frozenset({"maps.apple.com"})
_CONSENT_HOSTS = frozenset({"consent.google.com", "consent.google.es"})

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

_MULTI_STOP_SPLIT_RE = re.compile(r"(?:\+| )to:", flags=re.IGNORECASE)
_URL_HINT_HOSTS = (
    "maps.app.goo.gl",
    "goo.gl/maps",
    "maps.apple.com",
    "maps.google.",
    "google.com/maps",
    "google.es/maps",
)


class ParsedMapsRoute(BaseModel):
    """Ruta extraída desde una URL oficial de Google Maps o Apple Maps."""

    provider: Literal["google_maps", "apple_maps"]
    origin: str
    destination: str
    waypoints: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _normalize_host(host: str | None) -> str:
    return (host or "").strip().lower().rstrip(".")


def _is_obfuscated_ipv4(candidate: str) -> bool:
    """Detecta representaciones IPv4 hex, octales o abreviadas (0x7f000001, 0177.0.0.1, 127.1)."""
    parts = candidate.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for part in parts:
        if not part:
            return False
        low = part.lower()
        if low.startswith("0x"):
            hex_digits = low[2:]
            if not hex_digits or not all(ch in "0123456789abcdef" for ch in hex_digits):
                return False
        elif not part.isdigit():
            return False
    return True


def _is_ip_literal(host: str) -> bool:
    candidate = host.strip("[]")
    if "%" in candidate:
        candidate = candidate.split("%", maxsplit=1)[0]
    if not candidate:
        return False
    if candidate.isdigit() or _is_obfuscated_ipv4(candidate):
        return True
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def _is_forbidden_local_host(host: str) -> bool:
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    return _is_ip_literal(host)


def is_allowed_maps_host(host: str) -> bool:
    """Valida estrictamente si el host pertenece a la allowlist oficial de Google/Apple Maps."""
    norm = _normalize_host(host)
    if not norm or any(ch.isspace() or ord(ch) < 32 for ch in norm):
        return False
    if _is_forbidden_local_host(norm):
        return False
    return norm in _ALLOWED_GOOGLE_HOSTS or norm in _ALLOWED_APPLE_HOSTS


def is_allowed_short_maps_host(host: str, path: str = "") -> bool:
    """Valida estrictamente hosts acortadores oficiales de Google Maps."""
    norm = _normalize_host(host)
    if not norm or _is_forbidden_local_host(norm):
        return False
    if norm == "maps.app.goo.gl":
        return True
    if norm == "goo.gl":
        return path == "/maps" or path.startswith("/maps/")
    return False


def is_consent_maps_host(host: str) -> bool:
    """Indica si el host corresponde a la pantalla de consentimiento de Google."""
    return _normalize_host(host) in _CONSENT_HOSTS


def looks_like_maps_url(raw: str) -> bool:
    """Detecta de forma segura si un argumento posicional intenta ser una URL de ruta."""
    cleaned = raw.strip().lower()
    if "://" in cleaned:
        return True
    return any(hint in cleaned for hint in _URL_HINT_HOSTS)


def validate_maps_url_security(
    url: str,
    *,
    allow_shorteners: bool = False,
    allow_consent: bool = False,
) -> ParseResult:
    """Valida esquema HTTPS estricto, ausencia de SSRF/IPs/userinfo y host allowlist."""
    cleaned = url.strip()
    if not cleaned:
        raise MapUrlParseError("La URL de ruta está vacía.")
    if len(cleaned) > _MAX_URL_LEN:
        raise MapUrlParseError(
            f"La URL de mapas supera el tamaño máximo seguro ({_MAX_URL_LEN} caracteres)."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise MapUrlParseError("La URL de mapas contiene caracteres de control no permitidos.")

    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise MapUrlParseError(f"URL de ruta inválida: {url!r}.") from exc

    scheme = parsed.scheme.lower()
    if scheme != "https":
        raise MapUrlParseError(
            f"Esquema no permitido en URL de mapas ({scheme or 'vacío'!r}): "
            "solo se admite 'https://' por seguridad."
        )

    if "\\" in parsed.netloc:
        raise MapUrlParseError("La URL de mapas contiene caracteres inválidos en la autoridad.")
    if parsed.username is not None or parsed.password is not None:
        raise MapUrlParseError(
            "La URL de mapas contiene credenciales embebidas no permitidas por seguridad."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise MapUrlParseError(f"Puerto inválido en URL de mapas: {url!r}.") from exc
    if port not in (None, 443):
        raise MapUrlParseError(
            f"Puerto no permitido en URL de mapas ({port}): solo se admite HTTPS (443)."
        )

    host = _normalize_host(parsed.hostname)
    if not host:
        raise MapUrlParseError(f"URL de ruta inválida sin host: {url!r}.")
    if _is_forbidden_local_host(host):
        raise MapUrlParseError(
            f"Host bloqueado por política anti-SSRF ({host!r}): "
            "no se admiten direcciones IP ni destinos locales/internos."
        )

    if is_consent_maps_host(host):
        if allow_consent:
            return parsed
        raise MapUrlParseError(
            "Google Maps devolvió pantalla de consentimiento (consent.google.com) sin ruta "
            "legible; indica la ruta manualmente con --from y --to."
        )

    if is_allowed_maps_host(host):
        return parsed

    if is_allowed_short_maps_host(host, parsed.path):
        if allow_shorteners:
            return parsed
        raise MapUrlParseError(
            f"La URL acortada ({host}) debe resolverse antes de parsear o indicar --from y --to."
        )

    raise MapUrlParseError(
        f"Host de mapas no permitido por allowlist ({host!r}). "
        "Usa dominios oficiales de Google Maps o Apple Maps, o indica origen y destino."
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


def _split_multi_stop_daddr(raw_daddr: str) -> list[str]:
    """Divide destinos múltiples separados por '+to:' o ' to:' tras parse_qs."""
    parts = _MULTI_STOP_SPLIT_RE.split(raw_daddr)
    return [unquote_plus(part).strip() for part in parts if part.strip()]


def parse_maps_route_url(url: str) -> ParsedMapsRoute:
    """Extrae origen, destino y paradas desde URLs oficiales de Google Maps y Apple Maps."""
    parsed = validate_maps_url_security(url, allow_shorteners=False, allow_consent=False)
    host = _normalize_host(parsed.hostname)
    params = parse_qs(parsed.query, keep_blank_values=True)

    if host in _ALLOWED_APPLE_HOSTS:
        origin = _ensure_valid_location((params.get("saddr") or [""])[0], role="origen")
        daddr_raw = (params.get("daddr") or [""])[0]
        stops = _split_multi_stop_daddr(daddr_raw)
        if not stops:
            raise MapUrlParseError(
                "La URL de Apple Maps no contiene destino ('daddr'); usa --from y --to."
            )
        destination = _ensure_valid_location(stops[-1], role="destino")
        waypoints = [_ensure_valid_location(stop, role="parada") for stop in stops[:-1]]
        warnings = [APPLE_MAPS_MULTISTOP_WARNING] if waypoints else []
        return ParsedMapsRoute(
            provider="apple_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
            warnings=warnings,
        )

    if not ("/maps" in parsed.path or host.startswith("maps.google.")):
        raise MapUrlParseError(
            "La URL de Google no apunta a una ruta de Maps (/maps/dir/ o maps.google.*)."
        )

    if "origin" in params or "destination" in params:
        origin = _ensure_valid_location((params.get("origin") or [""])[0], role="origen")
        destination = _ensure_valid_location((params.get("destination") or [""])[0], role="destino")
        wp_raw = (params.get("waypoints") or [""])[0]
        waypoints = [
            _ensure_valid_location(w, role="parada") for w in wp_raw.split("|") if w.strip()
        ]
        return ParsedMapsRoute(
            provider="google_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
        )

    if "saddr" in params or "daddr" in params:
        origin = _ensure_valid_location((params.get("saddr") or [""])[0], role="origen")
        stops = _split_multi_stop_daddr((params.get("daddr") or [""])[0])
        if not stops:
            raise MapUrlParseError("Falta destino ('daddr') en la URL de Google Maps.")
        return ParsedMapsRoute(
            provider="google_maps",
            origin=origin,
            destination=_ensure_valid_location(stops[-1], role="destino"),
            waypoints=[_ensure_valid_location(stop, role="parada") for stop in stops[:-1]],
        )

    if "/maps/dir/" in parsed.path:
        after_dir = parsed.path.split("/maps/dir/", maxsplit=1)[1]
        raw_segments = after_dir.split("/")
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
        waypoints = [_ensure_valid_location(seg, role="parada") for seg in place_segments[1:-1]]
        return ParsedMapsRoute(
            provider="google_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
        )

    raise MapUrlParseError(
        "La URL de Google Maps no contiene una ruta reconocible (/maps/dir/ o origin/destination)."
    )
