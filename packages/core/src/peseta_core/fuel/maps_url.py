"""Parser puro (sin red) de URLs cortas/largas de Google Maps y Apple Maps con anti-PII."""

from __future__ import annotations

import math
import re
from typing import Literal
from urllib.parse import parse_qs, unquote_plus, urlparse

from pydantic import BaseModel, Field

from peseta_core.fuel_errors import MapUrlParseError
from peseta_core.maps_url import (
    _CURRENT_LOCATION_TOKENS,
    _MULTI_STOP_SPLIT_RE,
    APPLE_MAPS_MULTISTOP_WARNING,
    _normalize_host,
    is_allowed_short_maps_host,
    is_consent_maps_host,
    validate_maps_url_security,
)
from peseta_core.privacy.redactor import contains_pii

_LATLON_RE = re.compile(r"^\s*([+-]?\d{1,2}(?:\.\d+)?)\s*,\s*([+-]?\d{1,3}(?:\.\d+)?)\s*$")
_AT_COORDS_RE = re.compile(r"/@([+-]?\d{1,2}(?:\.\d+)?),([+-]?\d{1,3}(?:\.\d+)?)(?:[,/]|$)")
_DATA_LATLON_3D4D_RE = re.compile(r"!3d([+-]?\d{1,2}(?:\.\d+)?)!4d([+-]?\d{1,3}(?:\.\d+)?)(?:!|$)")
_DATA_LONLAT_1D2D_RE = re.compile(r"!1d([+-]?\d{1,3}(?:\.\d+)?)!2d([+-]?\d{1,2}(?:\.\d+)?)(?:!|$)")
_DATA_1M_SPLIT_RE = re.compile(r"!1m\d+")
# En Google Maps protobuf (`!2m<N>...!3e<mode>`), `!2b1` activa evitar peajes.
# `!11b1` es eco/fuel-efficient routing por defecto en móvil y NO indica peajes.
_DATA_AVOID_TOLLS_RE = re.compile(r"!2m\d+(?:!(?!1m|2m|3m|4m|3e)[0-9]+[a-z][0-9.-]*)*!2b1(?:!|$)")
_STREET_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"c/|c\.\s+|calle\s+|cl\.?\s+|av\.?\s+|avda\.?\s+|avenida\s+|"
    r"paseo\s+|p\.º\s*|plaza\s+|pl\.\s+|ronda\s+|camino\s+|carrer\s+|"
    r"kalea\s+|rúa\s+|traves[ií]a\s+|ctra\.?\s+|carretera\s+|"
    r"pol[ií]gono\s+|urbanizaci[oó]n\s+|urb\.\s+"
    r")",
    flags=re.IGNORECASE,
)
_HOUSE_NUMBER_RE = re.compile(r",\s*(?:n[º°.]?\s*)?\d+[a-zA-Z]?(?:\s*,|\s*$)")
_BARE_NUMBER_SEG_RE = re.compile(
    r"^\s*(?:n[º°.]?\s*|piso\s+|puerta\s+|portal\s+)?\d+[a-zA-Z]?\s*$",
    re.IGNORECASE,
)
_COUNTRY_ONLY_RE = re.compile(r"^\s*(?:espa[ñn]a|spain)\s*$", re.IGNORECASE)
_TRAILING_STREET_NUM_RE = re.compile(r"\s+(?:n[º°.]?\s*)?\d+[a-zA-Z]?\s*$", re.IGNORECASE)


class ParsedMapsUrl(BaseModel):
    """Resultado estructurado (ruta o pin/lugar) extraído de una URL oficial de Maps."""

    kind: Literal["route", "place"]
    provider: Literal["google_maps", "apple_maps"]
    origin: str | None = None
    destination: str | None = None
    waypoints: list[str] = Field(default_factory=list)
    origin_coords: tuple[float, float] | None = None
    destination_coords: tuple[float, float] | None = None
    waypoint_coords: list[tuple[float, float] | None] = Field(default_factory=list)
    place: str | None = None
    place_coords: tuple[float, float] | None = None
    avoid_tolls: bool | None = None
    consent_unwrapped: bool = False
    warnings: list[str] = Field(default_factory=list)


def _valid_latlon(lat: float, lon: float) -> tuple[float, float] | None:
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return (lat, lon)
    return None


def _try_parse_latlon(raw: str | None) -> tuple[float, float] | None:
    if not raw:
        return None
    match = _LATLON_RE.match(raw)
    if not match:
        return None
    try:
        return _valid_latlon(float(match.group(1)), float(match.group(2)))
    except ValueError:
        return None


def _is_current_location_token(raw: str | None) -> bool:
    if raw is None:
        return True
    cleaned = unquote_plus(raw.strip())
    if not cleaned:
        return True
    return cleaned.lower() in _CURRENT_LOCATION_TOKENS


def _clean_segment(raw: str) -> str:
    return unquote_plus(raw).strip()


def _detect_avoid_tolls_query(params: dict[str, list[str]]) -> bool | None:
    avoid_vals = params.get("avoid") or []
    for raw in avoid_vals:
        tokens = [t.strip().lower() for t in re.split(r"[,|]", raw) if t.strip()]
        if "tolls" in tokens:
            return True
    dirflg_vals = params.get("dirflg") or []
    for raw in dirflg_vals:
        if "t" in raw.strip().lower():
            return True
    return None


def _detect_avoid_tolls_data(data_part: str) -> bool | None:
    if not data_part:
        return None
    decoded = unquote_plus(data_part)
    if _DATA_AVOID_TOLLS_RE.search(decoded):
        return True
    return None


def _extract_data_coords(data_part: str) -> list[tuple[float, float]]:
    """Extrae pares `(lat, lon)` desde `/data=` soportando `!3d!4d` (móvil) y `!1d!2d` (web)."""
    if not data_part:
        return []
    decoded = unquote_plus(data_part)
    blocks = _DATA_1M_SPLIT_RE.split(decoded)
    coords: list[tuple[float, float]] = []
    for block in blocks:
        m34 = _DATA_LATLON_3D4D_RE.search(block)
        if m34:
            pair = _valid_latlon(float(m34.group(1)), float(m34.group(2)))
            if pair is not None:
                coords.append(pair)
                continue
        m12 = _DATA_LONLAT_1D2D_RE.search(block)
        if m12:
            pair = _valid_latlon(float(m12.group(2)), float(m12.group(1)))
            if pair is not None:
                coords.append(pair)
    if coords:
        return coords

    for m34 in _DATA_LATLON_3D4D_RE.finditer(decoded):
        pair = _valid_latlon(float(m34.group(1)), float(m34.group(2)))
        if pair is not None:
            coords.append(pair)
    if coords:
        return coords
    for m12 in _DATA_LONLAT_1D2D_RE.finditer(decoded):
        pair = _valid_latlon(float(m12.group(2)), float(m12.group(1)))
        if pair is not None:
            coords.append(pair)
    return coords


def is_street_address_like(raw: str | None) -> bool:
    """Heurística conservadora para evitar guardar direcciones postales literales en disco/logs."""
    if not raw:
        return False
    cleaned = raw.strip()
    if not cleaned:
        return False
    if _STREET_PREFIX_RE.search(cleaned):
        return True
    return bool(_HOUSE_NUMBER_RE.search(cleaned))


def extract_city_or_postal_from_address(raw: str | None) -> str | None:
    """Extrae municipio/CP eliminando calle, número y PII antes de geocodificar."""
    if not raw:
        return None
    cleaned = " ".join(raw.split())
    if not cleaned:
        return None
    if not is_street_address_like(cleaned) and not contains_pii(cleaned):
        return cleaned
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    safe_parts: list[str] = []
    for part in parts:
        if _STREET_PREFIX_RE.search(part):
            continue
        if _BARE_NUMBER_SEG_RE.match(part):
            continue
        if contains_pii(part):
            continue
        safe_parts.append(part)
    # Si se han descartado solo calle/número y queda un municipio/CP real, devolverlo.
    meaningful = [p for p in safe_parts if not _COUNTRY_ONLY_RE.match(p)]
    if not meaningful:
        return None
    # Descarta un posible resto con número de portal al final si no parece CP español de 5 dígitos.
    result_parts: list[str] = []
    for part in safe_parts:
        if not re.match(r"^\d{5}(?:\s|$)", part) and _TRAILING_STREET_NUM_RE.search(part):
            continue
        result_parts.append(part)
    meaningful_after = [p for p in result_parts if not _COUNTRY_ONLY_RE.match(p)]
    if not meaningful_after:
        return None
    return ", ".join(result_parts)


def sanitize_maps_location_label(raw: str | None, *, fallback: str) -> str:
    """Devuelve una etiqueta segura sin URLs, coordenadas crudas, calles ni PII."""
    if not raw:
        return fallback
    cleaned = " ".join(raw.split())
    if not cleaned:
        return fallback
    low = cleaned.lower()
    if "://" in low or "maps.app.goo.gl" in low or "google." in low or "maps.apple." in low:
        return fallback
    if _try_parse_latlon(cleaned) is not None:
        return fallback
    if is_street_address_like(cleaned):
        return fallback
    if contains_pii(cleaned):
        return fallback
    return cleaned


def is_google_maps_url(url: str) -> bool:
    """Devuelve True solo si es una URL HTTPS válida de Google Maps (corta, larga o consent)."""
    cleaned = url.strip()
    if not cleaned:
        return False
    try:
        parsed = validate_maps_url_security(cleaned, allow_shorteners=True, allow_consent=True)
    except MapUrlParseError:
        return False
    host = _normalize_host(parsed.hostname)
    if host == "maps.apple.com":
        return False
    if is_consent_maps_host(host) or is_allowed_short_maps_host(host, parsed.path):
        return True
    if host.startswith("maps.google."):
        return True
    return "/maps" in parsed.path


def unwrap_google_consent_url(url: str, *, max_depth: int = 3) -> tuple[str, bool]:
    """Desenvuelve `consent.google.*` validando `continue=` contra la allowlist en cada nivel."""
    current = url.strip()
    parsed = validate_maps_url_security(current, allow_shorteners=True, allow_consent=True)
    was_unwrapped = False
    depth = 0
    while is_consent_maps_host(_normalize_host(parsed.hostname)):
        if depth >= max_depth:
            raise MapUrlParseError(
                "Google Maps devolvió redirecciones anidadas de consentimiento "
                f"(máximo {max_depth}); indica la ruta manualmente."
            )
        params = parse_qs(parsed.query, keep_blank_values=True)
        cont_raw = (params.get("continue") or [""])[0].strip()
        if not cont_raw:
            raise MapUrlParseError(
                "Google Maps devolvió pantalla de consentimiento (consent.google.com) "
                "sin parámetro 'continue' legible; indica la ruta manualmente."
            )
        parsed = validate_maps_url_security(
            cont_raw,
            allow_shorteners=True,
            allow_consent=True,
        )
        current = cont_raw
        was_unwrapped = True
        depth += 1
    return current, was_unwrapped


def _parse_apple_maps_url(
    params: dict[str, list[str]],
    *,
    consent_unwrapped: bool,
) -> ParsedMapsUrl:
    daddr_raw = (params.get("daddr") or [""])[0]
    saddr_raw = (params.get("saddr") or [""])[0]
    avoid_tolls = _detect_avoid_tolls_query(params)

    if daddr_raw.strip() or saddr_raw.strip():
        parts = _MULTI_STOP_SPLIT_RE.split(daddr_raw)
        stops = [_clean_segment(p) for p in parts if p.strip()]
        if not stops:
            raise MapUrlParseError(
                "La URL de Apple Maps no contiene destino ('daddr'); indica ORIGEN DESTINO."
            )
        origin = None if _is_current_location_token(saddr_raw) else _clean_segment(saddr_raw)
        destination = stops[-1]
        if _is_current_location_token(destination):
            raise MapUrlParseError(
                "La URL de Apple Maps usa ubicación actual como destino; indica el destino."
            )
        waypoints = [w for w in stops[:-1] if not _is_current_location_token(w)]
        warnings = [APPLE_MAPS_MULTISTOP_WARNING] if waypoints else []
        return ParsedMapsUrl(
            kind="route",
            provider="apple_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
            origin_coords=_try_parse_latlon(origin),
            destination_coords=_try_parse_latlon(destination),
            waypoint_coords=[_try_parse_latlon(w) for w in waypoints],
            avoid_tolls=avoid_tolls,
            consent_unwrapped=consent_unwrapped,
            warnings=warnings,
        )

    ll_raw = (params.get("ll") or [""])[0].strip()
    q_raw = _clean_segment((params.get("q") or [""])[0])
    place_coords = _try_parse_latlon(ll_raw) or _try_parse_latlon(q_raw)
    place = q_raw or (ll_raw if place_coords is not None else None)
    if not place and place_coords is None:
        raise MapUrlParseError("La URL de Apple Maps no contiene ruta ni lugar reconocible.")
    return ParsedMapsUrl(
        kind="place",
        provider="apple_maps",
        place=place or None,
        place_coords=place_coords,
        consent_unwrapped=consent_unwrapped,
    )


def _extract_data_part(path: str, raw_segments: list[str] | None = None) -> str:
    if raw_segments is not None:
        for seg in raw_segments:
            if seg.startswith("data="):
                return seg[5:]
    if "/data=" in path:
        return path.split("/data=", maxsplit=1)[1].split("/", maxsplit=1)[0]
    return ""


def _extract_at_coords(path: str) -> tuple[float, float] | None:
    match = _AT_COORDS_RE.search(path)
    if not match:
        return None
    try:
        return _valid_latlon(float(match.group(1)), float(match.group(2)))
    except ValueError:
        return None


def parse_google_maps_url(url: str) -> ParsedMapsUrl:
    """Parsea URLs largas de Google Maps o Apple Maps (rutas, pins, móvil sin origen, data=)."""
    unwrapped, consent_unwrapped = unwrap_google_consent_url(url, max_depth=3)
    parsed = validate_maps_url_security(
        unwrapped,
        allow_shorteners=False,
        allow_consent=False,
    )
    host = _normalize_host(parsed.hostname)
    params = parse_qs(parsed.query, keep_blank_values=True)

    if host == "maps.apple.com":
        return _parse_apple_maps_url(params, consent_unwrapped=consent_unwrapped)

    if not ("/maps" in parsed.path or host.startswith("maps.google.")):
        raise MapUrlParseError(
            "La URL de Google no apunta a Google Maps (/maps/dir/, /maps/place/ o maps.google.*)."
        )

    query_avoid_tolls = _detect_avoid_tolls_query(params)

    # 1. Formato oficial API (?api=1&origin=...&destination=...) o legacy saddr/daddr
    if "origin" in params or "destination" in params:
        origin_raw = (params.get("origin") or [""])[0]
        dest_raw = (params.get("destination") or [""])[0]
        wp_raw = (params.get("waypoints") or [""])[0]
        origin = None if _is_current_location_token(origin_raw) else _clean_segment(origin_raw)
        if _is_current_location_token(dest_raw):
            raise MapUrlParseError(
                "La URL de Google Maps no contiene un destino explícito ('destination')."
            )
        destination = _clean_segment(dest_raw)
        waypoints = [
            _clean_segment(w)
            for w in wp_raw.split("|")
            if w.strip() and not _is_current_location_token(w)
        ]
        return ParsedMapsUrl(
            kind="route",
            provider="google_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
            origin_coords=_try_parse_latlon(origin),
            destination_coords=_try_parse_latlon(destination),
            waypoint_coords=[_try_parse_latlon(w) for w in waypoints],
            avoid_tolls=query_avoid_tolls,
            consent_unwrapped=consent_unwrapped,
        )

    if "saddr" in params or "daddr" in params:
        saddr_raw = (params.get("saddr") or [""])[0]
        daddr_raw = (params.get("daddr") or [""])[0]
        stops = [_clean_segment(p) for p in _MULTI_STOP_SPLIT_RE.split(daddr_raw) if p.strip()]
        if not stops or _is_current_location_token(stops[-1]):
            raise MapUrlParseError("Falta un destino explícito ('daddr') en la URL de Google Maps.")
        origin = None if _is_current_location_token(saddr_raw) else _clean_segment(saddr_raw)
        waypoints = [w for w in stops[:-1] if not _is_current_location_token(w)]
        return ParsedMapsUrl(
            kind="route",
            provider="google_maps",
            origin=origin,
            destination=stops[-1],
            waypoints=waypoints,
            origin_coords=_try_parse_latlon(origin),
            destination_coords=_try_parse_latlon(stops[-1]),
            waypoint_coords=[_try_parse_latlon(w) for w in waypoints],
            avoid_tolls=query_avoid_tolls,
            consent_unwrapped=consent_unwrapped,
        )

    # 2. Formato app/web de rutas: /maps/dir/<origen>/[<parada>/...]<destino>[/@...][/data=...]
    if "/maps/dir/" in parsed.path:
        after_dir = parsed.path.split("/maps/dir/", maxsplit=1)[1]
        raw_segments = after_dir.split("/")
        place_segments: list[str] = []
        for idx, seg in enumerate(raw_segments):
            if seg.startswith("@") or seg.startswith("data="):
                break
            if idx == 0 and seg == "":
                place_segments.append("")
                continue
            if seg:
                place_segments.append(seg)

        if len(place_segments) < 2:
            raise MapUrlParseError(
                "No se pudieron extraer origen y destino de la ruta de Google Maps; "
                "indica 'ORIGEN DESTINO'."
            )
        origin_seg = place_segments[0]
        dest_seg = place_segments[-1]
        if _is_current_location_token(dest_seg):
            raise MapUrlParseError("La URL de Google Maps no contiene un destino explícito.")
        origin = None if _is_current_location_token(origin_seg) else _clean_segment(origin_seg)
        destination = _clean_segment(dest_seg)
        waypoints = [
            _clean_segment(seg)
            for seg in place_segments[1:-1]
            if seg and not _is_current_location_token(seg)
        ]

        data_part = _extract_data_part(parsed.path, raw_segments)
        data_coords = _extract_data_coords(data_part)
        origin_coords: tuple[float, float] | None = None
        dest_coords: tuple[float, float] | None = None
        waypoint_coords: list[tuple[float, float] | None] = [None] * len(waypoints)

        if len(data_coords) == 2 + len(waypoints):
            origin_coords = data_coords[0]
            waypoint_coords = list(data_coords[1:-1])
            dest_coords = data_coords[-1]
        elif origin is None and len(data_coords) == 1 + len(waypoints):
            origin_coords = None
            waypoint_coords = list(data_coords[:-1])
            dest_coords = data_coords[-1]

        if origin_coords is None and origin is not None:
            origin_coords = _try_parse_latlon(origin)
        if dest_coords is None:
            dest_coords = _try_parse_latlon(destination)
        for i, wp in enumerate(waypoints):
            if waypoint_coords[i] is None:
                waypoint_coords[i] = _try_parse_latlon(wp)

        avoid_tolls = query_avoid_tolls
        if avoid_tolls is None:
            avoid_tolls = _detect_avoid_tolls_data(data_part)

        return ParsedMapsUrl(
            kind="route",
            provider="google_maps",
            origin=origin,
            destination=destination,
            waypoints=waypoints,
            origin_coords=origin_coords,
            destination_coords=dest_coords,
            waypoint_coords=waypoint_coords,
            avoid_tolls=avoid_tolls,
            consent_unwrapped=consent_unwrapped,
        )

    # 3. Formato pin/lugar: /maps/place/..., /maps/search/..., /maps/@lat,lon, ?q= / ?query=
    place: str | None = None
    place_coords: tuple[float, float] | None = None
    data_part = _extract_data_part(parsed.path)
    data_coords = _extract_data_coords(data_part)

    if "/maps/place/" in parsed.path:
        after = parsed.path.split("/maps/place/", maxsplit=1)[1]
        first = after.split("/", maxsplit=1)[0]
        if first and not first.startswith("@") and not first.startswith("data="):
            place = _clean_segment(first)
        if data_coords:
            place_coords = data_coords[0]
        if place_coords is None:
            place_coords = _extract_at_coords(parsed.path)
    elif "/maps/search/" in parsed.path:
        after = parsed.path.split("/maps/search/", maxsplit=1)[1]
        first = after.split("/", maxsplit=1)[0]
        if first and not first.startswith("@") and not first.startswith("data="):
            place = _clean_segment(first)
        if not place:
            q_val = (params.get("query") or params.get("q") or [""])[0]
            place = _clean_segment(q_val) or None
        if data_coords:
            place_coords = data_coords[0]
        if place_coords is None:
            place_coords = _extract_at_coords(parsed.path)
    else:
        q_val = (params.get("query") or params.get("q") or [""])[0]
        if q_val.strip():
            place = _clean_segment(q_val)
        if data_coords:
            place_coords = data_coords[0]
        if place_coords is None:
            place_coords = _extract_at_coords(parsed.path)

    if place_coords is None and place is not None:
        place_coords = _try_parse_latlon(place)

    if place is not None or place_coords is not None:
        return ParsedMapsUrl(
            kind="place",
            provider="google_maps",
            place=place,
            place_coords=place_coords,
            consent_unwrapped=consent_unwrapped,
        )

    # Confirmar URL de Maps reconocible pero vacía
    _ = urlparse(unwrapped)
    raise MapUrlParseError("La URL de Google Maps no contiene una ruta ni un lugar reconocible.")


__all__ = [
    "ParsedMapsUrl",
    "is_google_maps_url",
    "is_street_address_like",
    "parse_google_maps_url",
    "sanitize_maps_location_label",
    "unwrap_google_consent_url",
]
