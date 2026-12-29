"""Orquestación de optimización de carburantes en ruta (demo, VPS, ORS y Valhalla directo)."""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from pydantic import BaseModel

from peseta_cli import __version__
from peseta_core.data import load_demo_profile
from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel import (
    BRAND_FILTER_ASSUMPTION,
    FuelBrandFilter,
    FuelError,
    FuelRouteOptimizationResult,
    FuelRouteRequest,
    GeoPoint,
    MapUrlParseError,
    NearbyFuelResult,
    StationCandidate,
    apply_brand_filter,
    apply_discounts_to_candidates,
    build_degraded_fuel_route_result,
    compute_station_price_trend,
    extract_city_or_postal_from_address,
    is_street_address_like,
    normalize_fuel_type,
    optimize_fuel_stops,
    optimize_nearby_fuel,
    parse_brand_discounts,
    parse_brand_inputs,
    parse_google_maps_url,
    parse_maps_url,
    resolve_spain_place_offline,
    sanitize_maps_location_label,
    validate_brand_filter,
)
from peseta_core.maps_url import looks_like_maps_url, validate_maps_url_security
from peseta_core.privacy import assert_no_pii
from peseta_core.privacy.redactor import contains_pii
from peseta_core.profile import profile_fuel_to_core

if TYPE_CHECKING:
    import httpx

    from peseta_cli.clients.miteco import MitecoClient
    from peseta_cli.clients.vps import VpsClient
    from peseta_cli.storage.db import LocalDatabase

_COORDS_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_EARTH_RADIUS_M = 6_371_000.0
_ORS_BASE = "https://api.openrouteservice.org"
_PUBLIC_VALHALLA_BASE = "https://valhalla1.openstreetmap.de"
_PUBLIC_GEOCODER_BASE = "https://photon.komoot.io/api"
_VALHALLA_DISABLED_VALUES = {"off", "none", "disabled", "false", "0"}
_SPAIN_PHOTON_BBOX = "-18.5,27.5,4.5,43.9"
_DIVIDED_HIGHWAY_ADDR_RE = re.compile(
    r"\b(?:AUTOV[IÍ]A|AUTOPISTA|A-\d{1,4}|AP-\d{1,3}|R-\d{1,2}|M-\d{2,3}|"
    r"B-\d{2,3}|V-\d{2,3}|Z-\d{2,3}|SE-\d{2,3}|AG-\d{1,2}|CM-\d{2,4}|"
    r"EX-A\d|CL-\d{3}|RM-\d{1,2}|CV-\d{2,3})\b",
    re.IGNORECASE,
)
_OPPOSITE_CARRIAGEWAY_PENALTY_KM = Decimal("14.00")
_OPPOSITE_CARRIAGEWAY_PENALTY_MIN = Decimal("11.0")
_PUBLIC_VALHALLA_DETOUR_SPACING_S = 0.35


class _ValhallaUnavailableError(FuelError):
    """Error interno cuando Valhalla no es accesible (DNS, red, timeout, 5xx o 429)."""


class _ValhallaRateLimitedError(_ValhallaUnavailableError):
    """Error interno cuando Valhalla devuelve HTTP 429 en verificación de desvíos."""


class _PhotonNetworkError(FuelError):
    """Error interno cuando Photon no es accesible por red o DNS."""


class _OrsNetworkError(FuelError):
    """Error interno cuando OpenRouteService no es accesible por red o DNS."""


def _public_user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


def _validate_http_base_url(url: str, label: str) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise FuelError(f"URL inválida para {label}: {url!r}. Usa esquema http:// o https://.")
    return cleaned


def _decode_polyline6(encoded: str) -> list[tuple[float, float]]:
    """Decodifica una polilínea6 de Valhalla (precisión 1e-6) a pares (lat, lon)."""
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


def _parse_direct_coords(query: str) -> GeoPoint | None:
    cleaned = query.strip()
    if match := _COORDS_RE.fullmatch(cleaned):
        lat = float(match.group(1))
        lon = float(match.group(2))
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise FuelError(f"Coordenadas fuera de rango: {cleaned!r}.")
        return GeoPoint(lat=lat, lon=lon, label=cleaned)
    return None


def _photon_norm_text(raw: str) -> str:
    import unicodedata

    nfkd = unicodedata.normalize("NFKD", raw.strip().lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _photon_feature_score(
    feat: dict[str, object],
    query_norm: str,
    *,
    prefers_admin: bool,
    original_index: int,
) -> tuple[int, int, int, int]:
    """Puntúa candidatos de Photon priorizando núcleos urbanos sobre provincias."""
    props = feat.get("properties")
    props_dict = props if isinstance(props, dict) else {}
    place_type = str(props_dict.get("type") or "").strip().lower()
    osm_value = str(props_dict.get("osm_value") or "").strip().lower()
    effective_type = place_type or osm_value

    populated_rank = {
        "city": 0,
        "town": 1,
        "municipality": 2,
        "village": 3,
        "locality": 6,
        "suburb": 7,
        "hamlet": 8,
    }
    admin_types = {"county", "state", "province", "region", "district"}

    name_norm = _photon_norm_text(str(props_dict.get("name") or ""))
    # Soporta nombres bilingües de Photon como "València / Valencia"
    name_parts = [p.strip() for p in name_norm.split("/") if p.strip()]
    if query_norm and (name_norm == query_norm or query_norm in name_parts):
        name_score = 0
    elif query_norm and any(p.startswith(query_norm) for p in name_parts):
        name_score = 1
    else:
        name_score = 2

    if prefers_admin:
        kind_score = 0 if effective_type in admin_types else 1
    elif effective_type in populated_rank:
        kind_score = populated_rank[effective_type]
    elif effective_type in {"county", "province"} and name_score == 0:
        # Evita elegir un paraje/pico homónimo (ej. "Castellón" en Granada) antes que la provincia
        kind_score = 4
    elif not effective_type:
        kind_score = 10
    elif effective_type in admin_types:
        kind_score = 30
    else:
        kind_score = 15

    is_city_boost = 0 if (not prefers_admin and effective_type == "city") else 1
    return (is_city_boost if kind_score < 10 else 2, kind_score, name_score, original_index)


def _photon_geocode(query: str, geocoder_base_url: str, client: httpx.Client) -> GeoPoint:
    import httpx

    cleaned = query.strip()
    if direct := _parse_direct_coords(cleaned):
        return direct

    try:
        resp = client.get(
            geocoder_base_url,
            params={"q": cleaned, "limit": "10", "bbox": _SPAIN_PHOTON_BBOX},
            headers={"User-Agent": _public_user_agent()},
        )
        resp.raise_for_status()
        payload = resp.json()
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            raise FuelError(f"Photon no encontró coordenadas en España para {cleaned!r}.")

        es_candidates: list[tuple[int, dict[str, object]]] = []
        bbox_candidates: list[tuple[int, dict[str, object]]] = []
        for idx, feat in enumerate(features):
            if not isinstance(feat, dict):
                continue
            props = feat.get("properties")
            if isinstance(props, dict) and str(props.get("countrycode") or "").upper() == "ES":
                es_candidates.append((idx, feat))
                continue
            geom = feat.get("geometry")
            coords = geom.get("coordinates") if isinstance(geom, dict) else None
            if isinstance(coords, list) and len(coords) >= 2:
                lon_cand = float(coords[0])
                lat_cand = float(coords[1])
                if -18.5 <= lon_cand <= 4.5 and 27.5 <= lat_cand <= 43.9:
                    bbox_candidates.append((idx, feat))

        pool = es_candidates or bbox_candidates
        if not pool:
            raise FuelError(
                f"No se encontró ninguna ubicación en España para {cleaned!r} con Photon."
            )

        query_norm = _photon_norm_text(cleaned)
        prefers_admin = query_norm.startswith(("provincia ", "comunidad ", "region "))
        _, chosen = min(
            pool,
            key=lambda item: _photon_feature_score(
                item[1],
                query_norm,
                prefers_admin=prefers_admin,
                original_index=item[0],
            ),
        )

        geom = chosen["geometry"]
        assert isinstance(geom, dict)
        coords = geom["coordinates"]
        props = chosen.get("properties")
        props_dict = props if isinstance(props, dict) else {}
        label = str(props_dict.get("name") or cleaned)
        state = str(props_dict.get("state") or "").strip()
        if state and state.lower() not in label.lower():
            label = f"{label}, {state}"
        return GeoPoint(lat=float(coords[1]), lon=float(coords[0]), label=label)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, FuelError):
            raise
        if isinstance(exc, httpx.HTTPError):
            raise _PhotonNetworkError(
                f"Error geocodificando {cleaned!r} con Photon: {exc}"
            ) from exc
        raise FuelError(f"Error geocodificando {cleaned!r} con Photon: {exc}") from exc


def _geocode_with_offline_fallback(
    query: str,
    geocoder_base_url: str,
    client: httpx.Client,
) -> tuple[GeoPoint, bool, str | None]:
    """Geocodifica con Photon y cae al nomenclátor curado local si hay fallo de red/DNS."""
    try:
        return _photon_geocode(query, geocoder_base_url, client), False, None
    except _PhotonNetworkError as exc:
        offline_pt = resolve_spain_place_offline(query)
        if offline_pt is not None:
            warn = (
                f"Photon no disponible ({exc}); usando coordenadas de referencia local para "
                f"'{offline_pt.label}' (aprox. centro urbano)."
            )
            return offline_pt, True, warn
        raise FuelError(
            f"{exc}. No se encontró '{query.strip()}' en el nomenclátor offline de España; "
            "puedes indicar coordenadas directas 'lat,lon' o un enlace de Google/Apple Maps."
        ) from exc


def _classify_spain_landmass(lat: float, lon: float) -> str:
    """Clasifica unas coordenadas españolas por masa terrestre para evitar rutas por mar."""
    if lat < 30.5 and lon < -12.0:
        return "canarias"
    if 38.5 <= lat <= 40.3 and 1.0 <= lon <= 4.6:
        return "baleares"
    if 35.80 <= lat <= 35.95 and -5.45 <= lon <= -5.20:
        return "ceuta"
    if 35.20 <= lat <= 35.36 and -3.02 <= lon <= -2.85:
        return "melilla"
    return "peninsula"


def _build_geodesic_fallback_route(
    all_pts: Sequence[GeoPoint],
) -> tuple[Decimal, Decimal, list[tuple[float, float]]]:
    """Estima distancia, duración y polilínea geodésica (x1,22) cuando Valhalla falla."""
    impossible_msg = (
        "No existe una ruta continua por carretera entre el origen y el destino "
        "(requiere ferry o no es alcanzable por carretera)."
    )
    if len(all_pts) < 2:
        raise FuelError("Se necesitan al menos origen y destino para calcular la ruta.")
    landmasses = {_classify_spain_landmass(p.lat, p.lon) for p in all_pts}
    if len(landmasses) > 1:
        raise FuelError(impossible_msg)

    straight_km_total = 0.0
    polyline: list[tuple[float, float]] = [(all_pts[0].lat, all_pts[0].lon)]
    for idx in range(len(all_pts) - 1):
        p_a = all_pts[idx]
        p_b = all_pts[idx + 1]
        seg_km = _haversine_m(p_a.lat, p_a.lon, p_b.lat, p_b.lon) / 1000.0
        straight_km_total += seg_km
        steps = max(1, math.ceil(seg_km / 5.0))
        for step in range(1, steps + 1):
            frac = step / steps
            polyline.append(
                (p_a.lat + (p_b.lat - p_a.lat) * frac, p_a.lon + (p_b.lon - p_a.lon) * frac)
            )

    est_dist_km = max(
        Decimal("0.50"),
        (Decimal(str(straight_km_total)) * Decimal("1.22")).quantize(Decimal("0.01")),
    )
    est_dur_min = (est_dist_km / Decimal("90") * Decimal("60")).quantize(Decimal("0.1"))
    return est_dist_km, est_dur_min, polyline


def _project_miteco_stations_on_geodesic_corridor(
    *,
    request: FuelRouteRequest,
    stations: list[object],
    all_pts: Sequence[GeoPoint],
    dist_km: Decimal,
) -> list[StationCandidate]:
    """Proyecta estaciones MITECO por exceso triangular sobre cada tramo geodésico."""
    legs: list[tuple[GeoPoint, GeoPoint, float, float]] = []
    cum_straight_km = 0.0
    for idx in range(len(all_pts) - 1):
        p_a = all_pts[idx]
        p_b = all_pts[idx + 1]
        leg_km = _haversine_m(p_a.lat, p_a.lon, p_b.lat, p_b.lon) / 1000.0
        legs.append((p_a, p_b, leg_km, cum_straight_km))
        cum_straight_km += leg_km
    total_straight_km = cum_straight_km
    max_excess_km = max(float(request.corridor_radius_m) / 1000.0 * 2.0, 22.0)

    outbound: list[StationCandidate] = []
    for raw_st in stations:
        prices = raw_st.prices  # type: ignore[attr-defined]
        price = prices.get(request.fuel_type)
        if price is None or price <= Decimal("0"):
            continue
        lat = float(raw_st.lat)  # type: ignore[attr-defined]
        lon = float(raw_st.lon)  # type: ignore[attr-defined]

        best_excess_km: float | None = None
        best_prog = 0.0
        for p_a, p_b, leg_km, leg_start_km in legs:
            d_a = _haversine_m(p_a.lat, p_a.lon, lat, lon) / 1000.0
            d_b = _haversine_m(p_b.lat, p_b.lon, lat, lon) / 1000.0
            excess_km = max(0.0, d_a + d_b - leg_km)
            if excess_km > max_excess_km:
                continue
            if best_excess_km is None or excess_km < best_excess_km:
                best_excess_km = excess_km
                if leg_km > 1e-6:
                    t = (d_a * d_a - d_b * d_b + leg_km * leg_km) / (2.0 * leg_km * leg_km)
                    t = min(1.0, max(0.0, t))
                else:
                    t = 0.0
                if total_straight_km > 1e-6:
                    best_prog = min(1.0, max(0.0, (leg_start_km + t * leg_km) / total_straight_km))
                else:
                    best_prog = 0.0

        if best_excess_km is None:
            continue
        extra_km = Decimal(f"{best_excess_km * 1.22:.2f}")
        raw_min = (extra_km / Decimal("60") * Decimal("60")).quantize(Decimal("0.1"))
        extra_min = max(Decimal("0.5"), raw_min) if extra_km > Decimal("0") else Decimal("0.0")
        prog_dec = Decimal(f"{best_prog:.4f}")
        dist_from_origin = (dist_km * prog_dec).quantize(Decimal("0.1"))
        outbound.append(
            StationCandidate(
                station_id=raw_st.station_id,  # type: ignore[attr-defined]
                rotulo=raw_st.rotulo,  # type: ignore[attr-defined]
                municipality=raw_st.municipality,  # type: ignore[attr-defined]
                province=raw_st.province,  # type: ignore[attr-defined]
                address=raw_st.address,  # type: ignore[attr-defined]
                schedule=raw_st.schedule,  # type: ignore[attr-defined]
                lat=lat,
                lon=lon,
                price_eur_l=price,
                route_progress=prog_dec,
                distance_from_origin_km=dist_from_origin,
                extra_km=extra_km,
                extra_min=extra_min,
            )
        )

    if not request.round_trip:
        return outbound

    combined: list[StationCandidate] = []
    for c in outbound:
        combined.append(
            c.model_copy(
                update={
                    "station_id": f"{c.station_id}@ida",
                    "route_progress": (c.route_progress / Decimal("2")).quantize(Decimal("0.0001")),
                    "leg_direction": "outbound",
                }
            )
        )
    for c in outbound:
        ret_prog = Decimal("1") - c.route_progress
        combined.append(
            c.model_copy(
                update={
                    "station_id": f"{c.station_id}@vuelta",
                    "distance_from_origin_km": (dist_km + dist_km * ret_prog).quantize(
                        Decimal("0.1")
                    ),
                    "route_progress": ((Decimal("1") + ret_prog) / Decimal("2")).quantize(
                        Decimal("0.0001")
                    ),
                    "leg_direction": "return",
                }
            )
        )
    return combined


@dataclass(frozen=True, slots=True)
class ValhallaTollMetadata:
    """Metadatos de peaje extraídos de una única respuesta POST /route de Valhalla."""

    has_toll: bool
    toll_km: Decimal
    toll_roads: list[str]


def _extract_valhalla_toll_metadata(trip: dict[str, Any]) -> ValhallaTollMetadata:
    """Extrae has_toll, km de peaje (Decimal) y nombres únicos de vías desde maniobras Valhalla."""
    summary = trip.get("summary")
    has_toll = bool(summary.get("has_toll")) if isinstance(summary, dict) else False
    toll_km = Decimal("0")
    roads: set[str] = set()
    legs = trip.get("legs")
    if isinstance(legs, list):
        for leg in legs:
            if not isinstance(leg, dict):
                continue
            leg_summary = leg.get("summary")
            if isinstance(leg_summary, dict) and leg_summary.get("has_toll"):
                has_toll = True
            maneuvers = leg.get("maneuvers")
            if not isinstance(maneuvers, list):
                continue
            for man in maneuvers:
                if not isinstance(man, dict) or not man.get("toll"):
                    continue
                has_toll = True
                raw_len = man.get("length")
                if raw_len is not None:
                    with contextlib.suppress(ValueError, TypeError, ArithmeticError):
                        toll_km += Decimal(str(raw_len))
                street_names = man.get("street_names")
                if isinstance(street_names, list):
                    for name in street_names:
                        cleaned = str(name).strip()
                        if cleaned:
                            roads.add(cleaned)
    return ValhallaTollMetadata(
        has_toll=has_toll,
        toll_km=toll_km.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        toll_roads=sorted(roads),
    )


def _valhalla_public_route_with_tolls(
    points: list[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal, list[tuple[float, float]], ValhallaTollMetadata]:
    """Ejecuta una única llamada POST /route contra Valhalla extrayendo metadatos de peaje."""
    import httpx

    impossible_msg = (
        "No existe una ruta continua por carretera entre el origen y el destino "
        "(requiere ferry o no es alcanzable por carretera)."
    )
    body: dict[str, object] = {
        "locations": [{"lat": p.lat, "lon": p.lon} for p in points],
        "costing": "auto",
        "units": "kilometers",
        "directions_options": {"units": "kilometers", "directions_type": "maneuvers"},
    }
    if avoid_tolls:
        body["costing_options"] = {"auto": {"use_tolls": 0}}
    try:
        resp = client.post(
            f"{valhalla_base_url}/route",
            headers={
                "User-Agent": _public_user_agent(),
                "X-Client-Id": "peseta-cli",
                "Content-Type": "application/json",
            },
            json=body,
        )
        if resp.status_code == 429:
            raise _ValhallaRateLimitedError("Valhalla devolvió HTTP 429 (límite temporal).")
        if resp.status_code == 400:
            raise FuelError(impossible_msg)
        resp.raise_for_status()
        payload = resp.json()
        trip = payload.get("trip") if isinstance(payload, dict) else None
        if not isinstance(trip, dict):
            raise FuelError("Respuesta de Valhalla sin objeto 'trip'.")
        summary = trip.get("summary")
        legs = trip.get("legs")
        if not isinstance(summary, dict) or not isinstance(legs, list) or not legs:
            raise FuelError("Respuesta de Valhalla incompleta.")

        uses_ferry = bool(summary.get("has_ferry"))
        polyline: list[tuple[float, float]] = []
        for leg in legs:
            if not isinstance(leg, dict):
                continue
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
                leg_coords = _decode_polyline6(shape)
                if polyline and leg_coords and polyline[-1] == leg_coords[0]:
                    polyline.extend(leg_coords[1:])
                else:
                    polyline.extend(leg_coords)

        if uses_ferry:
            raise FuelError(impossible_msg)
        if len(polyline) < 2:
            raise FuelError("Respuesta de Valhalla sin geometría suficiente de ruta.")

        dist_km = Decimal(str(summary["length"])).quantize(Decimal("0.01"))
        dur_min = (Decimal(str(summary["time"])) / Decimal("60")).quantize(Decimal("0.1"))
        toll_meta = _extract_valhalla_toll_metadata(trip)
        return dist_km, dur_min, polyline, toll_meta
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, FuelError):
            raise
        if isinstance(exc, httpx.RequestError) or (
            isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {502, 503, 504}
        ):
            raise _ValhallaUnavailableError(
                f"Error calculando ruta con Valhalla ({valhalla_base_url}): {exc}"
            ) from exc
        raise FuelError(f"Error calculando ruta con Valhalla ({valhalla_base_url}): {exc}") from exc


def _valhalla_public_route(
    points: list[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal, list[tuple[float, float]]]:
    """Ejecuta estrictamente una única llamada POST /route contra Valhalla."""
    dist_km, dur_min, polyline, _ = _valhalla_public_route_with_tolls(
        points, valhalla_base_url, client, avoid_tolls=avoid_tolls
    )
    return dist_km, dur_min, polyline


def _valhalla_route_with_stops(
    origin: GeoPoint,
    stops: Sequence[StationCandidate],
    dest: GeoPoint,
    waypoints: list[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal]:
    """Ejecuta POST /route con 1..N paradas 'break' y preferred_side='same'."""
    import httpx

    ordered_mids: list[tuple[float, dict[str, object]]] = []
    if waypoints:
        for idx, wp in enumerate(waypoints, start=1):
            ordered_mids.append((idx / (len(waypoints) + 1), {"lat": wp.lat, "lon": wp.lon}))
    for stop in stops:
        ordered_mids.append(
            (
                float(stop.route_progress),
                {
                    "lat": stop.lat,
                    "lon": stop.lon,
                    "type": "break",
                    "preferred_side": "same",
                },
            )
        )
    ordered_mids.sort(key=lambda item: item[0])
    mid_locs = [item[1] for item in ordered_mids]

    locations: list[dict[str, object]] = [
        {"lat": origin.lat, "lon": origin.lon},
        *mid_locs,
        {"lat": dest.lat, "lon": dest.lon},
    ]
    body: dict[str, object] = {
        "locations": locations,
        "costing": "auto",
        "units": "kilometers",
        "directions_options": {"units": "kilometers"},
    }
    if avoid_tolls:
        body["costing_options"] = {"auto": {"use_tolls": 0}}
    try:
        resp = client.post(
            f"{valhalla_base_url}/route",
            headers={
                "User-Agent": _public_user_agent(),
                "X-Client-Id": "peseta-cli",
                "Content-Type": "application/json",
            },
            json=body,
        )
        if resp.status_code == 429:
            raise _ValhallaRateLimitedError("Valhalla devolvió HTTP 429 (límite temporal).")
        if resp.status_code == 400:
            raise FuelError("Parada no alcanzable por carretera en Valhalla.")
        resp.raise_for_status()
        payload = resp.json()
        trip = payload.get("trip") if isinstance(payload, dict) else None
        if not isinstance(trip, dict):
            raise FuelError("Respuesta de Valhalla sin objeto 'trip'.")
        summary = trip.get("summary")
        legs = trip.get("legs")
        if not isinstance(summary, dict) or not isinstance(legs, list) or not legs:
            raise FuelError("Respuesta de Valhalla incompleta.")

        if bool(summary.get("has_ferry")):
            raise FuelError("El desvío requiere ferry en Valhalla.")
        for leg in legs:
            if isinstance(leg, dict):
                leg_summary = leg.get("summary")
                if isinstance(leg_summary, dict) and leg_summary.get("has_ferry"):
                    raise FuelError("El desvío requiere ferry en Valhalla.")

        dist_km = Decimal(str(summary["length"])).quantize(Decimal("0.01"))
        dur_min = (Decimal(str(summary["time"])) / Decimal("60")).quantize(Decimal("0.1"))
        return dist_km, dur_min
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, FuelError):
            raise
        raise FuelError(
            f"Error verificando desvío con Valhalla ({valhalla_base_url}): {exc}"
        ) from exc


def _valhalla_route_with_stop(
    origin: GeoPoint,
    stop: StationCandidate,
    dest: GeoPoint,
    waypoints: list[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal]:
    """Ejecuta POST /route con parada tipo 'break' y preferred_side='same'."""
    return _valhalla_route_with_stops(
        origin,
        (stop,),
        dest,
        waypoints,
        valhalla_base_url,
        client,
        avoid_tolls=avoid_tolls,
    )


def _verify_top_candidates_with_valhalla(
    *,
    all_candidates: list[StationCandidate],
    request: FuelRouteRequest,
    origin_pt: GeoPoint,
    dest_pt: GeoPoint,
    wp_pts: list[GeoPoint],
    base_dist_km: Decimal,
    base_dur_min: Decimal,
    safe_valhalla_url: str,
    is_public_fossgis: bool,
    db: LocalDatabase,
    valhalla_http_client: httpx.Client | None,
    max_calls: int = 5,
) -> tuple[list[StationCandidate], int, bool, list[str]]:
    """Verifica desvíos reales en Valhalla (Branch-and-Bound 1 parada o multi-parada en 1 req)."""
    import httpx

    pre_res = optimize_fuel_stops(
        origin=origin_pt,
        destination=dest_pt,
        fuel_type=request.fuel_type,
        base_distance_km=base_dist_km,
        base_duration_min=base_dur_min,
        liters_to_refuel=request.liters_to_refuel,
        consumption_l_per_100km=request.consumption_l_per_100km,
        candidates=all_candidates,
        remaining_range_km=request.remaining_range_km,
        tank_capacity_l=request.tank_capacity_l,
        initial_fuel_pct=request.initial_fuel_pct,
        reserve_margin_pct=request.reserve_margin_pct,
        arrival_fuel_pct=request.arrival_fuel_pct,
        time_value_eur_h=request.time_value_eur_h,
        stop_friction_eur=request.stop_penalty_eur,
        max_itinerary_stops=request.max_stops,
        max_stops=len(all_candidates),
    )
    by_id = {c.station_id: c for c in all_candidates}
    wp_part = "|wp:" + "|".join(f"{p.lat:.5f},{p.lon:.5f}" for p in wp_pts) if wp_pts else ""
    tolls_tag = "tolls=0" if request.avoid_tolls else "tolls=1"

    if request.tank_capacity_l is not None:
        if pre_res.stops_required == 0:
            return all_candidates, 0, False, []
        if pre_res.is_multistop and len(pre_res.stops) >= 2:
            planned_cands = [by_id[s.station_id] for s in pre_res.stops if s.station_id in by_id]
            if len(planned_cands) != len(pre_res.stops):
                return all_candidates, 0, False, []
            multi_key = (
                f"fuel_detour_multi:{safe_valhalla_url}:{tolls_tag}:"
                f"{origin_pt.lat:.5f},{origin_pt.lon:.5f}|"
                f"{','.join(c.station_id for c in planned_cands)}|"
                f"{dest_pt.lat:.5f},{dest_pt.lon:.5f}{wp_part}"
            )
            cached_multi = db.get_cached_route(multi_key)
            if cached_multi is not None:
                tot_km, tot_min, _ = cached_multi
            else:
                owns_val = valhalla_http_client is None
                client = valhalla_http_client or httpx.Client(timeout=20.0)
                try:
                    tot_km, tot_min = _valhalla_route_with_stops(
                        origin_pt,
                        planned_cands,
                        dest_pt,
                        wp_pts,
                        safe_valhalla_url,
                        client,
                        avoid_tolls=request.avoid_tolls,
                    )
                    db.save_route_cache(multi_key, tot_km, tot_min, [])
                except _ValhallaRateLimitedError:
                    return (
                        all_candidates,
                        0,
                        False,
                        [
                            "Valhalla limitó temporalmente (HTTP 429) verificando itinerario "
                            "multi-parada."
                        ],
                    )
                except FuelError as exc:
                    return (
                        all_candidates,
                        0,
                        False,
                        [f"No se pudo verificar el itinerario multi-parada en Valhalla ({exc})."],
                    )
                finally:
                    if owns_val:
                        client.close()

            total_extra_km = max(Decimal("0.00"), (tot_km - base_dist_km).quantize(Decimal("0.01")))
            total_extra_min = max(Decimal("0.0"), (tot_min - base_dur_min).quantize(Decimal("0.1")))
            est_km_sum = sum((c.extra_km for c in planned_cands), Decimal("0.00"))
            est_min_sum = sum((c.extra_min for c in planned_cands), Decimal("0.0"))
            count = Decimal(len(planned_cands))
            updated_multi: list[StationCandidate] = []
            rem_km = total_extra_km
            rem_min = total_extra_min
            for idx, cand in enumerate(planned_cands):
                if idx == len(planned_cands) - 1:
                    share_km = max(Decimal("0.00"), rem_km)
                    share_min = max(Decimal("0.0"), rem_min)
                else:
                    w_km = (
                        (cand.extra_km / est_km_sum)
                        if est_km_sum > Decimal("0")
                        else (Decimal("1") / count)
                    )
                    w_min = (
                        (cand.extra_min / est_min_sum)
                        if est_min_sum > Decimal("0")
                        else (Decimal("1") / count)
                    )
                    share_km = (total_extra_km * w_km).quantize(Decimal("0.01"))
                    share_min = (total_extra_min * w_min).quantize(Decimal("0.1"))
                    rem_km -= share_km
                    rem_min -= share_min
                updated_multi.append(
                    cand.model_copy(update={"extra_km": share_km, "extra_min": share_min})
                )
            return updated_multi, len(updated_multi), False, []

    all_reachable = [by_id[s.station_id] for s in pre_res.stops if s.station_id in by_id]
    if not all_reachable:
        return all_candidates, 0, False, []

    # Cota inferior estricta: coste del repostaje suponiendo 0 km de desvío.
    lb_by_id = {
        c.station_id: round_eur(request.liters_to_refuel * c.price_eur_l) for c in all_reachable
    }
    verified: list[StationCandidate] = []
    best_verified_net_cost: Decimal | None = None
    proved_optimal = False
    verify_warnings: list[str] = []
    live_calls = 0
    rate_limited = False
    had_partial_error = False

    owns_val = valhalla_http_client is None
    client = valhalla_http_client or httpx.Client(timeout=20.0)
    try:
        for idx, cand in enumerate(all_reachable[:max_calls]):
            detour_key = (
                f"detour:{safe_valhalla_url}:{tolls_tag}:"
                f"{origin_pt.lat:.5f},{origin_pt.lon:.5f}|"
                f"{cand.station_id}|"
                f"{dest_pt.lat:.5f},{dest_pt.lon:.5f}{wp_part}"
            )
            cached = db.get_cached_route(detour_key)
            if cached is not None:
                tot_km, tot_min, _ = cached
            else:
                if is_public_fossgis and valhalla_http_client is None and live_calls > 0:
                    time.sleep(_PUBLIC_VALHALLA_DETOUR_SPACING_S)
                try:
                    tot_km, tot_min = _valhalla_route_with_stop(
                        origin_pt,
                        cand,
                        dest_pt,
                        wp_pts,
                        safe_valhalla_url,
                        client,
                        avoid_tolls=request.avoid_tolls,
                    )
                    live_calls += 1
                    db.save_route_cache(detour_key, tot_km, tot_min, [])
                except _ValhallaRateLimitedError:
                    rate_limited = True
                    break
                except FuelError:
                    had_partial_error = True
                    continue

            extra_km = max(Decimal("0.00"), (tot_km - base_dist_km).quantize(Decimal("0.01")))
            extra_min = max(Decimal("0.0"), (tot_min - base_dur_min).quantize(Decimal("0.1")))
            updated = cand.model_copy(update={"extra_km": extra_km, "extra_min": extra_min})
            verified.append(updated)

            detour_fuel_l = (
                (extra_km / Decimal("100")) * request.consumption_l_per_100km
            ).quantize(Decimal("0.001"))
            net_cost = (
                round_eur(request.liters_to_refuel * updated.price_eur_l)
                + round_eur(detour_fuel_l * updated.price_eur_l)
                + round_eur((extra_min / Decimal("60")) * request.time_value_eur_h)
            )
            if best_verified_net_cost is None or net_cost < best_verified_net_cost:
                best_verified_net_cost = net_cost

            remaining = all_reachable[idx + 1 :]
            if not had_partial_error and (
                not remaining
                or min(lb_by_id[r.station_id] for r in remaining) >= best_verified_net_cost
            ):
                proved_optimal = True
                break
    finally:
        if owns_val:
            client.close()

    if not verified:
        verify_warnings.append(
            "No se pudo verificar el desvío real en Valhalla (límite o error temporal); "
            "mostrando estimación local."
        )
        return all_candidates, 0, False, verify_warnings

    if rate_limited:
        proved_optimal = False
        verify_warnings.append(
            f"Valhalla limitó temporalmente (HTTP 429) tras verificar {len(verified)} parada(s)."
        )
    elif had_partial_error:
        proved_optimal = False
        verify_warnings.append(
            "Alguna parada candidata no pudo verificarse en Valhalla y se excluyó "
            "del Top verificado."
        )
    return verified, len(verified), proved_optimal, verify_warnings


def _downsample_polyline_indexed(
    polyline: list[tuple[float, float]],
    *,
    min_step_m: float = 200.0,
) -> list[tuple[int, float, float]]:
    """Simplifica la polilínea conservando índices originales, extremos y paso >= min_step_m."""
    if not polyline:
        return []
    if len(polyline) <= 2:
        return [(idx, pt[0], pt[1]) for idx, pt in enumerate(polyline)]
    simplified: list[tuple[int, float, float]] = [(0, polyline[0][0], polyline[0][1])]
    last_lat, last_lon = polyline[0]
    min_step_sq = min_step_m * min_step_m
    last_idx = len(polyline) - 1
    for idx in range(1, last_idx):
        pt_lat, pt_lon = polyline[idx]
        cos_lat = math.cos(math.radians((last_lat + pt_lat) * 0.5))
        dlat_m = (pt_lat - last_lat) * 111_320.0
        dlon_m = (pt_lon - last_lon) * 111_320.0 * cos_lat
        if (dlat_m * dlat_m + dlon_m * dlon_m) >= min_step_sq:
            simplified.append((idx, pt_lat, pt_lon))
            last_lat, last_lon = pt_lat, pt_lon
    if simplified[-1][0] != last_idx:
        simplified.append((last_idx, polyline[last_idx][0], polyline[last_idx][1]))
    return simplified


def _downsample_polyline(
    polyline: list[tuple[float, float]],
    *,
    min_step_m: float = 200.0,
) -> list[tuple[float, float]]:
    """Simplifica la polilínea conservando extremos y vértices separados >= min_step_m."""
    return [
        (lat, lon) for _, lat, lon in _downsample_polyline_indexed(polyline, min_step_m=min_step_m)
    ]


def _signed_offset_on_polyline(
    lat: float,
    lon: float,
    sub_poly: list[tuple[float, float]],
) -> tuple[float, float]:
    """Devuelve (distancia_m, offset_con_signo_m) (+ derecha, - izquierda) en un subtramo."""
    if len(sub_poly) < 2:
        dist_m = _haversine_m(lat, lon, sub_poly[0][0], sub_poly[0][1])
        return dist_m, dist_m

    best_dist_sq = float("inf")
    best_proj_lat = sub_poly[0][0]
    best_proj_lon = sub_poly[0][1]
    best_cross = 0.0
    for i in range(len(sub_poly) - 1):
        a_lat, a_lon = sub_poly[i]
        b_lat, b_lon = sub_poly[i + 1]
        cos_lat = math.cos(math.radians((a_lat + b_lat) * 0.5))
        tx = (b_lon - a_lon) * cos_lat
        ty = b_lat - a_lat
        rx = (lon - a_lon) * cos_lat
        ry = lat - a_lat
        denom = tx * tx + ty * ty
        if denom == 0.0:
            t = 0.0
        else:
            t = (rx * tx + ry * ty) / denom
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
        proj_lat = a_lat + t * (b_lat - a_lat)
        proj_lon = a_lon + t * (b_lon - a_lon)
        dlat_m = (lat - proj_lat) * 111_320.0
        dlon_m = (lon - proj_lon) * 111_320.0 * cos_lat
        dist_sq = dlat_m * dlat_m + dlon_m * dlon_m
        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_proj_lat = proj_lat
            best_proj_lon = proj_lon
            best_cross = tx * ry - ty * rx
    dist_m = _haversine_m(lat, lon, best_proj_lat, best_proj_lon)
    signed_m = -dist_m if best_cross > 0.0 else dist_m
    return dist_m, signed_m


def _is_likely_opposite_carriageway(
    *,
    signed_m: float,
    margen: str,
    address: str,
    dist_from_origin_km: Decimal,
    total_dist_km: Decimal,
) -> bool:
    """Detecta estaciones pegadas al margen izquierdo de una vía rápida dividida."""
    if total_dist_km < Decimal("15.0"):
        return False
    if dist_from_origin_km < Decimal("3.0") or (total_dist_km - dist_from_origin_km) < Decimal(
        "3.0"
    ):
        return False
    if not (-220.0 <= signed_m <= -15.0):
        return False
    return bool(_DIVIDED_HIGHWAY_ADDR_RE.search(address))


def _project_miteco_stations_on_corridor(
    *,
    request: FuelRouteRequest,
    stations: list[object],
    polyline: list[tuple[float, float]],
    dist_km: Decimal,
    apply_side_heuristic: bool = True,
) -> list[StationCandidate]:
    from peseta_cli.clients.miteco import MitecoStation

    if not polyline:
        return []

    lats = [p[0] for p in polyline]
    lons = [p[1] for p in polyline]
    lat_pad = request.corridor_radius_m / 111_000.0 + 0.02
    lon_pad = request.corridor_radius_m / 70_000.0 + 0.02
    min_lat = min(lats) - lat_pad
    max_lat = max(lats) + lat_pad
    min_lon = min(lons) - lon_pad
    max_lon = max(lons) + lon_pad

    simplified = _downsample_polyline_indexed(polyline, min_step_m=200.0)
    segments: list[
        tuple[int, int, float, float, float, float, float, float, float, float, float, float]
    ] = []
    cum_len = 0.0
    if len(simplified) >= 2:
        for i in range(len(simplified) - 1):
            idx_a, a_lat, a_lon = simplified[i]
            idx_b, b_lat, b_lon = simplified[i + 1]
            seg_len = _haversine_m(a_lat, a_lon, b_lat, b_lon)
            cos_lat = math.cos(math.radians((a_lat + b_lat) * 0.5))
            dx = (b_lon - a_lon) * cos_lat
            dy = b_lat - a_lat
            denom = dx * dx + dy * dy
            segments.append(
                (idx_a, idx_b, a_lat, a_lon, b_lat, b_lon, cos_lat, dx, dy, denom, cum_len, seg_len)
            )
            cum_len += seg_len
    total_len = cum_len or 1.0

    # Índice espacial 2D uniforme para descartar en O(1) estaciones fuera del corredor.
    grid: dict[tuple[int, int], list[int]] = {}
    cell_size = max(0.06, lat_pad)
    floor = math.floor
    if segments:
        for seg_idx, seg in enumerate(segments):
            a_lat, a_lon, b_lat, b_lon = seg[2], seg[3], seg[4], seg[5]
            c_lat0 = floor(((a_lat if a_lat < b_lat else b_lat) - lat_pad) / cell_size)
            c_lat1 = floor(((a_lat if a_lat > b_lat else b_lat) + lat_pad) / cell_size)
            c_lon0 = floor(((a_lon if a_lon < b_lon else b_lon) - lon_pad) / cell_size)
            c_lon1 = floor(((a_lon if a_lon > b_lon else b_lon) + lon_pad) / cell_size)
            for c_lat in range(c_lat0, c_lat1 + 1):
                for c_lon in range(c_lon0, c_lon1 + 1):
                    key = (c_lat, c_lon)
                    bucket = grid.get(key)
                    if bucket is None:
                        grid[key] = [seg_idx]
                    else:
                        bucket.append(seg_idx)

    grid_get = grid.get
    candidates: list[StationCandidate] = []
    for raw_st in stations:
        if not isinstance(raw_st, MitecoStation):
            continue
        lat = raw_st.lat
        lon = raw_st.lon
        if lat < min_lat or lat > max_lat or lon < min_lon or lon > max_lon:
            continue
        price = raw_st.prices.get(request.fuel_type)
        if price is None:
            continue

        best_idx_a = 0
        best_idx_b = max(0, len(polyline) - 1)
        if not segments:
            dist_m = _haversine_m(lat, lon, simplified[0][1], simplified[0][2])
            progress = 0.0
        else:
            cell_seg_indices = grid_get((floor(lat / cell_size), floor(lon / cell_size)))
            if not cell_seg_indices:
                continue
            best_dist_sq = float("inf")
            best_proj_lat = simplified[0][1]
            best_proj_lon = simplified[0][2]
            best_progress = 0.0
            for seg_idx in cell_seg_indices:
                (
                    idx_a,
                    idx_b,
                    a_lat,
                    a_lon,
                    b_lat,
                    b_lon,
                    cos_lat,
                    dx,
                    dy,
                    denom,
                    seg_cum,
                    seg_len,
                ) = segments[seg_idx]
                if denom == 0.0:
                    t = 0.0
                else:
                    t = (((lon - a_lon) * cos_lat) * dx + (lat - a_lat) * dy) / denom
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                proj_lat = a_lat + t * (b_lat - a_lat)
                proj_lon = a_lon + t * (b_lon - a_lon)
                dlat_m = (lat - proj_lat) * 111_320.0
                dlon_m = (lon - proj_lon) * 111_320.0 * cos_lat
                dist_sq = dlat_m * dlat_m + dlon_m * dlon_m
                if dist_sq < best_dist_sq:
                    best_dist_sq = dist_sq
                    best_proj_lat = proj_lat
                    best_proj_lon = proj_lon
                    best_progress = (seg_cum + t * seg_len) / total_len
                    best_idx_a = idx_a
                    best_idx_b = idx_b
            dist_m = _haversine_m(lat, lon, best_proj_lat, best_proj_lon)
            progress = best_progress

        if dist_m > request.corridor_radius_m:
            continue
        detour_km = Decimal(f"{2.0 * dist_m / 1000.0:.2f}")
        detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        prog_dec = Decimal(f"{progress:.4f}")
        dist_from_origin_km = (dist_km * prog_dec).quantize(Decimal("0.1"))
        if apply_side_heuristic and dist_m <= 300.0 and len(polyline) >= 2:
            sub_poly = polyline[max(0, best_idx_a - 2) : min(len(polyline), best_idx_b + 3)]
            refined_dist_m, signed_m = _signed_offset_on_polyline(lat, lon, sub_poly)
            if _is_likely_opposite_carriageway(
                signed_m=signed_m,
                margen=raw_st.margen,
                address=raw_st.address,
                dist_from_origin_km=dist_from_origin_km,
                total_dist_km=dist_km,
            ):
                detour_km += _OPPOSITE_CARRIAGEWAY_PENALTY_KM
                detour_min += _OPPOSITE_CARRIAGEWAY_PENALTY_MIN
            elif refined_dist_m < dist_m:
                detour_km = Decimal(f"{2.0 * refined_dist_m / 1000.0:.2f}")
                detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        candidates.append(
            StationCandidate(
                station_id=raw_st.station_id,
                rotulo=raw_st.rotulo,
                municipality=raw_st.municipality,
                province=raw_st.province,
                address=raw_st.address,
                schedule=raw_st.schedule,
                lat=lat,
                lon=lon,
                price_eur_l=price,
                route_progress=prog_dec,
                distance_from_origin_km=dist_from_origin_km,
                extra_km=detour_km,
                extra_min=detour_min,
            )
        )
    return candidates


def _build_round_trip_fuel_candidates(
    *,
    request: FuelRouteRequest,
    stations: list[object],
    polyline: list[tuple[float, float]],
    dist_km: Decimal,
    apply_side_heuristic: bool = False,
) -> list[StationCandidate]:
    """Proyecta estaciones sobre ida [0, D] y vuelta [D, 2D] invirtiendo sentido lateral."""
    out_cands = _project_miteco_stations_on_corridor(
        request=request,
        stations=stations,
        polyline=polyline,
        dist_km=dist_km,
        apply_side_heuristic=apply_side_heuristic,
    )
    ret_cands = _project_miteco_stations_on_corridor(
        request=request,
        stations=stations,
        polyline=list(reversed(polyline)),
        dist_km=dist_km,
        apply_side_heuristic=apply_side_heuristic,
    )
    combined: list[StationCandidate] = []
    for c in out_cands:
        combined.append(
            c.model_copy(
                update={
                    "station_id": f"{c.station_id}@ida",
                    "route_progress": (c.route_progress / Decimal("2")).quantize(Decimal("0.0001")),
                    "leg_direction": "outbound",
                }
            )
        )
    for c in ret_cands:
        combined.append(
            c.model_copy(
                update={
                    "station_id": f"{c.station_id}@vuelta",
                    "distance_from_origin_km": (dist_km + c.distance_from_origin_km).quantize(
                        Decimal("0.1")
                    ),
                    "route_progress": ((Decimal("1") + c.route_progress) / Decimal("2")).quantize(
                        Decimal("0.0001")
                    ),
                    "leg_direction": "return",
                }
            )
        )
    return combined


@dataclass(frozen=True, slots=True)
class _ResolvedEndpoint:
    """Extremo de ruta ya validado y sanitizado contra PII/URLs crudas."""

    query: str
    coords: tuple[float, float] | None
    safe_label: str = ""
    skip_geocode_cache: bool = False


def _sanitize_plain_location_endpoint(raw: str, *, fallback_label: str) -> _ResolvedEndpoint:
    """Si un texto plano contiene calle o PII, envía solo ciudad/CP al geocodificador."""
    cleaned = raw.strip()
    if not (is_street_address_like(cleaned) or contains_pii(cleaned)):
        return _ResolvedEndpoint(query=cleaned, coords=None)
    city_or_cp = extract_city_or_postal_from_address(cleaned)
    if city_or_cp is None:
        raise MapUrlParseError(
            "La dirección contiene una calle sin ciudad ni código postal reconocible. "
            "Indica solo la ciudad o código postal de salida."
        )
    return _ResolvedEndpoint(
        query=city_or_cp,
        coords=None,
        safe_label=fallback_label,
        skip_geocode_cache=True,
    )


def _endpoint_from_maps_place(
    raw_place: str | None,
    coords: tuple[float, float] | None,
    *,
    fallback: str,
) -> _ResolvedEndpoint:
    safe_lbl = sanitize_maps_location_label(raw_place, fallback=fallback)
    if coords is not None:
        return _ResolvedEndpoint(
            query=f"{coords[0]:.6f},{coords[1]:.6f}",
            coords=coords,
            safe_label=safe_lbl,
            skip_geocode_cache=True,
        )
    if not raw_place or not raw_place.strip():
        raise MapUrlParseError(
            "La URL de Maps no contiene coordenadas ni nombre de lugar reconocible."
        )
    cleaned = raw_place.strip()
    if is_street_address_like(cleaned) or contains_pii(cleaned):
        city_or_cp = extract_city_or_postal_from_address(cleaned)
        if city_or_cp is None:
            raise MapUrlParseError(
                "La dirección de Maps contiene una calle sin ciudad ni código postal reconocible. "
                "Indica solo la ciudad o código postal de salida."
            )
        return _ResolvedEndpoint(
            query=city_or_cp,
            coords=None,
            safe_label=safe_lbl,
            skip_geocode_cache=True,
        )
    return _ResolvedEndpoint(
        query=cleaned,
        coords=None,
        safe_label=safe_lbl,
        skip_geocode_cache=False,
    )


def _expand_and_parse_maps_input(
    raw_url: str,
    *,
    expand_http_client: httpx.Client | None,
) -> Any:
    """Valida seguridad anti-SSRF, expande acortadores y parsea ruta o pin Maps."""
    expanded = expand_maps_short_url(raw_url, http_client=expand_http_client)
    return parse_google_maps_url(expanded)


def _resolve_maps_route_inputs(
    *,
    origin: str | None,
    destination: str | None,
    waypoints: Sequence[str],
    maps_url: str | None,
    profile: object | None,
    expand_http_client: httpx.Client | None,
) -> tuple[
    _ResolvedEndpoint,
    _ResolvedEndpoint,
    list[_ResolvedEndpoint],
    bool | None,
    list[str],
    list[str],
]:
    """Resuelve 1-arg URL ruta, 2-arg con pins o ruta móvil sin origen, o texto normal."""
    warnings: list[str] = []
    assumptions: list[str] = []
    url_avoid_tolls: bool | None = None
    extra_wp_eps: list[_ResolvedEndpoint] = []
    if len(waypoints) > 3:
        raise FuelError("Máximo 3 paradas intermedias (--pasando-por).")
    for i, w in enumerate(waypoints):
        if looks_like_maps_url(w):
            parsed_wp = _expand_and_parse_maps_input(w, expand_http_client=expand_http_client)
            warnings.extend(parsed_wp.warnings)
            if parsed_wp.kind != "place":
                raise MapUrlParseError(
                    f"La parada intermedia #{i + 1} contiene una ruta completa, no un lugar/pin."
                )
            extra_wp_eps.append(
                _endpoint_from_maps_place(
                    parsed_wp.place,
                    parsed_wp.place_coords,
                    fallback=f"Parada {i + 1}",
                )
            )
        else:
            extra_wp_eps.append(
                _sanitize_plain_location_endpoint(w, fallback_label=f"Parada {i + 1}")
            )

    if maps_url is not None and not (origin and destination):
        parsed = _expand_and_parse_maps_input(maps_url, expand_http_client=expand_http_client)
        warnings.extend(parsed.warnings)
        if parsed.kind == "place":
            raise MapUrlParseError(
                "El enlace de Maps corresponde a un lugar o pin, no a una ruta. "
                'Usa \'peseta ruta "Origen" "<url>"\' o \'peseta ruta cerca "<url>"\'.'
            )
        if parsed.origin is None and parsed.origin_coords is None:
            cp = getattr(profile, "codigo_postal", None) if profile is not None else None
            if cp:
                cp_str = str(cp).strip()
                origin_ep = _ResolvedEndpoint(
                    query=cp_str,
                    coords=None,
                    safe_label=f"CP {cp_str}",
                    skip_geocode_cache=True,
                )
                assumptions.append(
                    f"Origen deducido desde el código postal del perfil ({cp_str}) "
                    "porque el enlace de Maps usa 'Mi ubicación'."
                )
            else:
                raise MapUrlParseError(
                    "El enlace de Google Maps usa 'Mi ubicación' y no incluye origen. "
                    'Indica tu punto de salida: peseta ruta "Tu ciudad" "<url>".'
                )
        else:
            origin_ep = _endpoint_from_maps_place(
                parsed.origin,
                parsed.origin_coords,
                fallback="Origen (Maps)",
            )
        dest_ep = _endpoint_from_maps_place(
            parsed.destination,
            parsed.destination_coords,
            fallback="Destino (Maps)",
        )
        wp_eps = [
            _endpoint_from_maps_place(
                wp,
                parsed.waypoint_coords[i] if i < len(parsed.waypoint_coords) else None,
                fallback=f"Parada {i + 1}",
            )
            for i, wp in enumerate(parsed.waypoints)
        ]
        wp_eps.extend(extra_wp_eps)
        url_avoid_tolls = parsed.avoid_tolls
        return origin_ep, dest_ep, wp_eps, url_avoid_tolls, assumptions, warnings

    if not (origin and destination):
        raise MapUrlParseError(
            "Debes indicar origen y destino, o bien una URL oficial de Google/Apple Maps."
        )

    if looks_like_maps_url(origin):
        parsed_o = _expand_and_parse_maps_input(origin, expand_http_client=expand_http_client)
        warnings.extend(parsed_o.warnings)
        if parsed_o.kind != "place":
            raise MapUrlParseError(
                "El argumento ORIGEN contiene una ruta completa de Maps. "
                'Pásala como único argumento: peseta ruta "<url>".'
            )
        origin_ep = _endpoint_from_maps_place(
            parsed_o.place,
            parsed_o.place_coords,
            fallback="Origen (Maps)",
        )
    else:
        origin_ep = _sanitize_plain_location_endpoint(origin, fallback_label="Origen")

    wp_eps = []
    if looks_like_maps_url(destination):
        parsed_d = _expand_and_parse_maps_input(destination, expand_http_client=expand_http_client)
        warnings.extend(parsed_d.warnings)
        if parsed_d.kind == "place":
            dest_ep = _endpoint_from_maps_place(
                parsed_d.place,
                parsed_d.place_coords,
                fallback="Destino (Maps)",
            )
        elif parsed_d.origin is None and parsed_d.origin_coords is None:
            dest_ep = _endpoint_from_maps_place(
                parsed_d.destination,
                parsed_d.destination_coords,
                fallback="Destino (Maps)",
            )
            wp_eps.extend(
                _endpoint_from_maps_place(
                    wp,
                    parsed_d.waypoint_coords[i] if i < len(parsed_d.waypoint_coords) else None,
                    fallback=f"Parada {i + 1}",
                )
                for i, wp in enumerate(parsed_d.waypoints)
            )
            url_avoid_tolls = parsed_d.avoid_tolls
        else:
            raise MapUrlParseError(
                "El argumento DESTINO contiene una ruta completa con origen y destino. "
                'Pásala como único argumento: peseta ruta "<url>".'
            )
    else:
        dest_ep = _sanitize_plain_location_endpoint(destination, fallback_label="Destino")

    wp_eps.extend(extra_wp_eps)
    return origin_ep, dest_ep, wp_eps, url_avoid_tolls, assumptions, warnings


def _resolve_route_endpoints(
    *,
    request: FuelRouteRequest,
    expand_http_client: httpx.Client | None,
    initial_warnings: list[str],
) -> tuple[str, str, list[str]]:
    if request.origin and request.destination:
        return request.origin, request.destination, list(request.waypoints)
    assert request.maps_url is not None
    expanded = expand_maps_short_url(request.maps_url, http_client=expand_http_client)
    parsed = parse_maps_url(expanded)
    initial_warnings.extend(parsed.warnings)
    return parsed.origin, parsed.destination, [*parsed.waypoints, *request.waypoints]


class FuelOptimizationBundle(BaseModel):
    """Paquete completo para CLI/TUI con resultado validado, candidatas y QR terminal."""

    result: FuelRouteOptimizationResult
    scenario_label: str
    all_candidates: list[StationCandidate]
    qr_unicode: str | None = None


def render_qr_unicode(url: str, *, compact_border: int = 1) -> str:
    """Genera un código QR compacto en Unicode puro (sin escapes ANSI) con segno."""
    import segno

    buf = io.StringIO()
    segno.make(url, error="l").terminal(out=buf, compact=True, border=compact_border)
    return buf.getvalue().rstrip("\n")


def _filter_candidates_by_brand(
    candidates: list[StationCandidate],
    brand_filter: FuelBrandFilter,
) -> tuple[list[StationCandidate], str | None, int, list[str]]:
    """Aplica filtros de marca devolviendo candidatas válidas, resumen, descartes y supuestos."""
    if not brand_filter.is_active:
        return candidates, None, 0, []
    brand_res = apply_brand_filter(candidates, brand_filter)
    summary = brand_res.active_summary
    if brand_res.total_before > 0 and not brand_res.kept:
        raise FuelError(
            f"Ninguna gasolinera en el corredor cumple el filtro de marcas '{summary}' "
            f"({brand_res.excluded_count} estación(es) descartada(s)). Relaja el filtro "
            "(ej. --incluir-low-cost, --todas-las-marcas o amplía --marca)."
        )
    assumptions = [
        f"Filtro de marcas aplicado ({summary}): {brand_res.excluded_count} de "
        f"{brand_res.total_before} estación(es) descartada(s).",
        BRAND_FILTER_ASSUMPTION,
    ]
    return brand_res.kept, summary, brand_res.excluded_count, assumptions


def _save_recent_fuel_analysis(
    database: LocalDatabase,
    result: FuelRouteOptimizationResult,
) -> None:
    """Persiste el ahorro puntual por ruta (NO anualizado) en recent_analyses."""
    if result.is_multistop:
        route_sav = max(Decimal("0.00"), result.total_estimated_savings_eur or Decimal("0.00"))
    elif result.stops_required == 0:
        route_sav = Decimal("0.00")
    elif result.best_stop is not None:
        route_sav = max(Decimal("0.00"), result.best_stop.estimated_savings_eur)
    else:
        route_sav = Decimal("0.00")
    net_cost_str = (
        str(result.total_trip_net_cost_eur) if result.total_trip_net_cost_eur is not None else None
    )
    summary_payload = {
        "fuel_type": result.fuel_type,
        "base_distance_km": str(result.base_distance_km),
        "liters_to_refuel": str(result.liters_to_refuel),
        "is_multistop": result.is_multistop,
        "stops_required": result.stops_required,
        "brand_filter_applied": result.brand_filter_applied,
        "stations_excluded_by_brand": result.stations_excluded_by_brand,
        "best_stop_rotulo": result.best_stop.rotulo if result.best_stop else None,
        "best_stop_municipality": result.best_stop.municipality if result.best_stop else None,
        "best_stop_price_eur_l": str(result.best_stop.price_eur_l) if result.best_stop else None,
        "best_stop_net_cost_eur": str(result.best_stop.net_cost_eur) if result.best_stop else None,
        "total_trip_net_cost_eur": net_cost_str,
        "route_savings_eur": str(route_sav),
        "degraded_reason": result.degraded_reason,
        "unit": "EUR/ruta",
        "annualized": False,
        "data_freshness": result.data_freshness.isoformat() if result.data_freshness else None,
    }
    stops_label = f", {result.stops_required} paradas" if result.is_multistop else ""
    database.save_recent_analysis(
        "ruta",
        source=result.source,
        degraded_mode=result.degraded_mode,
        estimated_annual_savings_eur=route_sav,
        summary_label=(
            f"Ruta {result.fuel_type} ({result.base_distance_km} km{stops_label}, "
            "ahorro puntual por ruta)"
        ),
        payload_json=json.dumps(summary_payload, separators=(",", ":"), ensure_ascii=False),
    )


def expand_maps_short_url(url: str, *, http_client: httpx.Client | None = None) -> str:
    """Sigue redirecciones HTTP de enlaces cortos de Maps validando anti-SSRF en cada salto."""
    from peseta_cli.clients.maps_resolver import resolve_short_maps_url

    return resolve_short_maps_url(url, http_client=http_client)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _compute_via_progresses(
    wp_pts: Sequence[GeoPoint],
    polyline: list[tuple[float, float]],
) -> list[Decimal]:
    """Proyecta cada punto intermedio sobre la polilínea devolviendo progreso [0, 1]."""
    if not wp_pts:
        return []
    if len(polyline) < 2:
        return [
            (Decimal(i + 1) / Decimal(len(wp_pts) + 1)).quantize(Decimal("0.0001"))
            for i in range(len(wp_pts))
        ]
    out: list[Decimal] = []
    for pt in wp_pts:
        _, prog = _project_onto_polyline(pt.lat, pt.lon, polyline)
        clamped = max(0.0, min(1.0, prog))
        out.append(Decimal(f"{clamped:.4f}"))
    return out


def _record_station_history_safe(
    database: LocalDatabase,
    fuel_type: str,
    stops: Sequence[Any],
    *,
    day: date | None = None,
) -> None:
    """Persiste precios en el histórico local 30d tolerando bases de solo lectura."""
    obs = [
        (s.station_id, fuel_type, s.pump_price_eur_l or s.price_eur_l)
        for s in stops
        if getattr(s, "station_id", None)
    ]
    if not obs:
        return
    try:
        database.record_fuel_price_history(obs, day=day)
    except PermissionError:
        return


def _project_onto_polyline(
    lat: float,
    lon: float,
    polyline: list[tuple[float, float]],
) -> tuple[float, float]:
    """Devuelve (distancia_m, progreso_0_1) de una estación respecto a la polilínea."""
    if len(polyline) < 2:
        return _haversine_m(lat, lon, polyline[0][0], polyline[0][1]), 0.0

    seg_lengths = [
        _haversine_m(polyline[i][0], polyline[i][1], polyline[i + 1][0], polyline[i + 1][1])
        for i in range(len(polyline) - 1)
    ]
    total_len = sum(seg_lengths) or 1.0
    best_dist = float("inf")
    best_progress = 0.0
    cum_len = 0.0

    for idx, seg_len in enumerate(seg_lengths):
        a_lat, a_lon = polyline[idx]
        b_lat, b_lon = polyline[idx + 1]
        cos_lat = math.cos(math.radians((a_lat + b_lat) / 2.0))
        dx = (b_lon - a_lon) * cos_lat
        dy = b_lat - a_lat
        denom = dx * dx + dy * dy
        t = (
            0.0
            if denom == 0
            else max(0.0, min(1.0, (((lon - a_lon) * cos_lat) * dx + (lat - a_lat) * dy) / denom))
        )
        proj_lat = a_lat + t * (b_lat - a_lat)
        proj_lon = a_lon + t * (b_lon - a_lon)
        dist = _haversine_m(lat, lon, proj_lat, proj_lon)
        if dist < best_dist:
            best_dist = dist
            best_progress = (cum_len + t * seg_len) / total_len
        cum_len += seg_len

    return best_dist, best_progress


def _ors_geocode(query: str, api_key: str, client: httpx.Client) -> GeoPoint:
    import httpx

    cleaned = query.strip()
    if direct := _parse_direct_coords(cleaned):
        return direct

    try:
        resp = client.get(
            f"{_ORS_BASE}/geocode/search",
            params={"api_key": api_key, "text": cleaned, "boundary.country": "ES", "size": 1},
        )
        resp.raise_for_status()
        payload = resp.json()
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list) or not features:
            raise FuelError(f"ORS no encontró coordenadas para {cleaned!r}.")
        coords = features[0]["geometry"]["coordinates"]
        label = str(features[0].get("properties", {}).get("label") or cleaned)
        return GeoPoint(lat=float(coords[1]), lon=float(coords[0]), label=label)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, FuelError):
            raise
        if isinstance(exc, httpx.HTTPError):
            raise _OrsNetworkError(f"Error geocodificando {cleaned!r} con ORS: {exc}") from exc
        raise FuelError(f"Error geocodificando {cleaned!r} con ORS: {exc}") from exc


def _ors_route(
    points: list[GeoPoint],
    api_key: str,
    client: httpx.Client,
) -> tuple[Decimal, Decimal, list[tuple[float, float]]]:
    import httpx

    try:
        resp = client.post(
            f"{_ORS_BASE}/v2/directions/driving-car/geojson",
            headers={"Authorization": api_key},
            json={"coordinates": [[p.lon, p.lat] for p in points]},
        )
        resp.raise_for_status()
        payload = resp.json()
        feature = payload["features"][0]
        summary = feature["properties"]["summary"]
        coords_raw = feature["geometry"]["coordinates"]
        polyline = [(float(c[1]), float(c[0])) for c in coords_raw]
        dist_km = (Decimal(str(summary["distance"])) / Decimal("1000")).quantize(Decimal("0.01"))
        dur_min = (Decimal(str(summary["duration"])) / Decimal("60")).quantize(Decimal("0.1"))
        return dist_km, dur_min, polyline
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise FuelError(f"Error calculando ruta con OpenRouteService: {exc}") from exc


def _run_ors_miteco_fallback(
    *,
    request: FuelRouteRequest,
    ors_api_key: str,
    db: LocalDatabase,
    miteco_client: MitecoClient | None,
    ors_http_client: httpx.Client | None,
    expand_http_client: httpx.Client | None,
    initial_warnings: list[str],
    brand_filter: FuelBrandFilter | None = None,
    vps_fallback: bool = False,
    resolved_origin_ep: _ResolvedEndpoint | None = None,
    resolved_dest_ep: _ResolvedEndpoint | None = None,
    resolved_wp_eps: Sequence[_ResolvedEndpoint] | None = None,
    initial_assumptions: Sequence[str] = (),
    disable_mirror: bool = False,
) -> tuple[FuelRouteOptimizationResult, list[StationCandidate]]:
    import httpx

    from peseta_cli.clients.miteco import MitecoClient, is_mirror_disabled

    if resolved_origin_ep is not None and resolved_dest_ep is not None:
        origin_ep = resolved_origin_ep
        dest_ep = resolved_dest_ep
        wp_eps = list(resolved_wp_eps or ())
    else:
        origin_str, dest_str, waypoints_str = _resolve_route_endpoints(
            request=request,
            expand_http_client=expand_http_client,
            initial_warnings=initial_warnings,
        )
        origin_ep = _ResolvedEndpoint(query=origin_str, coords=None)
        dest_ep = _ResolvedEndpoint(query=dest_str, coords=None)
        wp_eps = [_ResolvedEndpoint(query=wp, coords=None) for wp in waypoints_str]

    def _resolve_ors_ep(ep: _ResolvedEndpoint, client: httpx.Client) -> GeoPoint:
        if ep.coords is not None:
            return GeoPoint(
                lat=ep.coords[0],
                lon=ep.coords[1],
                label=ep.safe_label or f"{ep.coords[0]:.4f},{ep.coords[1]:.4f}",
            )
        try:
            pt = _ors_geocode(ep.query, ors_api_key, client)
        except _OrsNetworkError as exc:
            offline_pt = resolve_spain_place_offline(ep.query)
            if offline_pt is None:
                raise
            initial_warnings.append(
                f"OpenRouteService no disponible ({exc}); usando coordenadas de referencia local "
                f"para '{offline_pt.label}' (aprox. centro urbano)."
            )
            pt = offline_pt
        if ep.safe_label:
            return GeoPoint(lat=pt.lat, lon=pt.lon, label=ep.safe_label)
        return pt

    owns_ors = ors_http_client is None
    client = ors_http_client or httpx.Client(timeout=15.0)
    try:
        origin_pt = _resolve_ors_ep(origin_ep, client)
        dest_pt = _resolve_ors_ep(dest_ep, client)
        wp_pts = [_resolve_ors_ep(wp, client) for wp in wp_eps]
        dist_km, dur_min, polyline = _ors_route([origin_pt, *wp_pts, dest_pt], ors_api_key, client)
    finally:
        if owns_ors:
            client.close()

    m_client = miteco_client or MitecoClient(
        db=db,
        allow_mirror=not is_mirror_disabled(disable_mirror=disable_mirror),
    )
    if hasattr(m_client, "fetch_stations_for_corridor"):
        miteco_res = m_client.fetch_stations_for_corridor(
            polyline, request.fuel_type, offline=False
        )
    else:
        miteco_res = m_client.fetch_stations(offline=False)
    initial_warnings.extend(miteco_res.warnings)

    if not miteco_res.stations:
        err_detail = getattr(miteco_res, "error_detail", None)
        cause_txt = err_detail.summary if err_detail is not None else "sin respuesta"
        degraded_reason = f"MITECO no disponible ({cause_txt}) y sin caché local"
        eff_dist_km = (
            (dist_km * Decimal("2")).quantize(Decimal("0.01")) if request.round_trip else dist_km
        )
        eff_dur_min = (
            (dur_min * Decimal("2")).quantize(Decimal("0.1")) if request.round_trip else dur_min
        )
        degraded_res = build_degraded_fuel_route_result(
            origin=origin_pt,
            destination=dest_pt,
            fuel_type=request.fuel_type,
            base_distance_km=eff_dist_km,
            base_duration_min=eff_dur_min,
            liters_to_refuel=request.liters_to_refuel,
            consumption_l_per_100km=request.consumption_l_per_100km,
            degraded_reason=degraded_reason,
            source="fallback:ors+miteco_unavailable",
            waypoints=wp_pts,
            remaining_range_km=request.remaining_range_km,
            tank_capacity_l=request.tank_capacity_l,
            initial_fuel_pct=request.initial_fuel_pct,
            reserve_margin_pct=request.reserve_margin_pct,
            arrival_fuel_pct=request.arrival_fuel_pct,
            brand_discounts_applied=request.brand_discounts,
            round_trip=request.round_trip,
            round_trip_turnaround=dest_pt if request.round_trip else None,
            avoid_tolls=request.avoid_tolls,
            extra_assumptions=list(initial_assumptions),
            extra_warnings=[
                *initial_warnings,
                f"Sin precios de gasolineras: {degraded_reason}. Se devuelve la ruta base "
                "y estimación de combustible sin inventar costes.",
            ],
        )
        return degraded_res, []

    if request.round_trip:
        candidates = _build_round_trip_fuel_candidates(
            request=request,
            stations=list(miteco_res.stations),
            polyline=polyline,
            dist_km=dist_km,
            apply_side_heuristic=False,
        )
        eff_dist_km = (dist_km * Decimal("2")).quantize(Decimal("0.01"))
        eff_dur_min = (dur_min * Decimal("2")).quantize(Decimal("0.1"))
    else:
        candidates = _project_miteco_stations_on_corridor(
            request=request,
            stations=list(miteco_res.stations),
            polyline=polyline,
            dist_km=dist_km,
        )
        eff_dist_km = dist_km
        eff_dur_min = dur_min
    active_brand_filter = brand_filter or FuelBrandFilter()
    candidates, brand_label, brand_excluded, brand_assumptions = _filter_candidates_by_brand(
        candidates, active_brand_filter
    )
    candidates, discount_assumptions = apply_discounts_to_candidates(
        candidates, request.brand_discounts
    )

    warnings = [
        *initial_warnings,
        "Fallback sin VPS (ORS + MITECO directo): no se aplicó doble pasada Valhalla en autovía; "
        "verifica el sentido de la calzada antes de desviarte.",
    ]
    wp_progs = _compute_via_progresses(wp_pts, polyline)
    result = optimize_fuel_stops(
        origin=origin_pt,
        destination=dest_pt,
        fuel_type=request.fuel_type,
        base_distance_km=eff_dist_km,
        base_duration_min=eff_dur_min,
        liters_to_refuel=request.liters_to_refuel,
        consumption_l_per_100km=request.consumption_l_per_100km,
        candidates=candidates,
        remaining_range_km=request.remaining_range_km,
        tank_capacity_l=request.tank_capacity_l,
        initial_fuel_pct=request.initial_fuel_pct,
        reserve_margin_pct=request.reserve_margin_pct,
        arrival_fuel_pct=request.arrival_fuel_pct,
        time_value_eur_h=request.time_value_eur_h,
        stop_friction_eur=request.stop_penalty_eur,
        max_itinerary_stops=request.max_stops,
        data_freshness=miteco_res.data_freshness,
        source=f"fallback:ors+{miteco_res.source}",
        degraded_mode=True,
        brand_filter_applied=brand_label,
        stations_excluded_by_brand=brand_excluded,
        brand_discounts_applied=request.brand_discounts,
        round_trip=request.round_trip,
        round_trip_turnaround=dest_pt if request.round_trip else None,
        avoid_tolls=request.avoid_tolls,
        via_points=wp_pts,
        via_progresses=wp_progs,
        extra_assumptions=[
            *initial_assumptions,
            "Desvío estimado linealmente (2x distancia al corredor ORS) sin grafo Valhalla.",
            *brand_assumptions,
            *discount_assumptions,
        ],
        extra_warnings=warnings,
    )
    stale_err_detail = getattr(miteco_res, "error_detail", None)
    if miteco_res.degraded_mode and stale_err_detail is not None:
        result = result.model_copy(
            update={
                "degraded_reason": (
                    f"MITECO live no disponible ({stale_err_detail.summary}); "
                    "usando caché local caducada"
                )
            }
        )
    return result, candidates


def _run_valhalla_direct_fallback(
    *,
    request: FuelRouteRequest,
    valhalla_base_url: str,
    geocoder_base_url: str,
    db: LocalDatabase,
    miteco_client: MitecoClient | None,
    valhalla_http_client: httpx.Client | None,
    geocoder_http_client: httpx.Client | None,
    expand_http_client: httpx.Client | None,
    initial_warnings: list[str],
    brand_filter: FuelBrandFilter | None = None,
    vps_fallback: bool = False,
    verify_detour: bool = False,
    resolved_origin_ep: _ResolvedEndpoint | None = None,
    resolved_dest_ep: _ResolvedEndpoint | None = None,
    resolved_wp_eps: Sequence[_ResolvedEndpoint] | None = None,
    initial_assumptions: Sequence[str] = (),
    disable_mirror: bool = False,
) -> tuple[FuelRouteOptimizationResult, list[StationCandidate]]:
    import httpx

    from peseta_cli.clients.miteco import MitecoClient, is_mirror_disabled

    safe_valhalla_url = _validate_http_base_url(valhalla_base_url, "PESETA_VALHALLA_URL")
    safe_geocoder_url = _validate_http_base_url(geocoder_base_url, "PESETA_GEOCODER_URL")

    if resolved_origin_ep is not None and resolved_dest_ep is not None:
        origin_ep = resolved_origin_ep
        dest_ep = resolved_dest_ep
        wp_eps = list(resolved_wp_eps or ())
    else:
        origin_str, dest_str, waypoints_str = _resolve_route_endpoints(
            request=request,
            expand_http_client=expand_http_client,
            initial_warnings=initial_warnings,
        )
        origin_ep = _ResolvedEndpoint(query=origin_str, coords=None)
        dest_ep = _ResolvedEndpoint(query=dest_str, coords=None)
        wp_eps = [_ResolvedEndpoint(query=wp, coords=None) for wp in waypoints_str]

    all_eps = [origin_ep, *wp_eps, dest_ep]
    resolved_pts: dict[str, GeoPoint] = {}
    uncached_eps: list[_ResolvedEndpoint] = []
    for ep in all_eps:
        cleaned_q = ep.query.strip()
        if ep.coords is not None:
            resolved_pts[cleaned_q] = GeoPoint(
                lat=ep.coords[0],
                lon=ep.coords[1],
                label=ep.safe_label or f"{ep.coords[0]:.4f},{ep.coords[1]:.4f}",
            )
            continue
        if cleaned_q in resolved_pts:
            continue
        if direct := _parse_direct_coords(cleaned_q):
            resolved_pts[cleaned_q] = (
                GeoPoint(lat=direct.lat, lon=direct.lon, label=ep.safe_label)
                if ep.safe_label
                else direct
            )
            continue
        if not ep.skip_geocode_cache:
            cached_pt = db.get_cached_geocode(cleaned_q)
            if cached_pt is not None:
                resolved_pts[cleaned_q] = (
                    GeoPoint(lat=cached_pt.lat, lon=cached_pt.lon, label=ep.safe_label)
                    if ep.safe_label
                    else cached_pt
                )
                continue
        if all(u.query.strip() != cleaned_q for u in uncached_eps):
            uncached_eps.append(ep)

    if uncached_eps:
        owns_geo = geocoder_http_client is None
        if owns_geo and len(uncached_eps) > 1:

            def _fetch_one(
                ep_item: _ResolvedEndpoint,
            ) -> tuple[_ResolvedEndpoint, GeoPoint, bool, str | None]:
                with httpx.Client(timeout=15.0) as worker_client:
                    pt, used_offline, warn = _geocode_with_offline_fallback(
                        ep_item.query.strip(), safe_geocoder_url, worker_client
                    )
                    return ep_item, pt, used_offline, warn

            with ThreadPoolExecutor(max_workers=min(4, len(uncached_eps))) as pool:
                for ep_item, pt, used_offline, warn in pool.map(_fetch_one, uncached_eps):
                    raw_q = ep_item.query.strip()
                    safe_pt = (
                        GeoPoint(lat=pt.lat, lon=pt.lon, label=ep_item.safe_label)
                        if ep_item.safe_label
                        else pt
                    )
                    resolved_pts[raw_q] = safe_pt
                    if warn is not None:
                        initial_warnings.append(warn)
                    if not ep_item.skip_geocode_cache and not used_offline:
                        db.save_geocode_cache(raw_q, pt)
        else:
            geo_client = geocoder_http_client or httpx.Client(timeout=15.0)
            try:
                for ep_item in uncached_eps:
                    raw_q = ep_item.query.strip()
                    pt, used_offline, warn = _geocode_with_offline_fallback(
                        raw_q, safe_geocoder_url, geo_client
                    )
                    safe_pt = (
                        GeoPoint(lat=pt.lat, lon=pt.lon, label=ep_item.safe_label)
                        if ep_item.safe_label
                        else pt
                    )
                    resolved_pts[raw_q] = safe_pt
                    if warn is not None:
                        initial_warnings.append(warn)
                    if not ep_item.skip_geocode_cache and not used_offline:
                        db.save_geocode_cache(raw_q, pt)
            finally:
                if owns_geo:
                    geo_client.close()

    origin_pt = resolved_pts[origin_ep.query.strip()]
    dest_pt = resolved_pts[dest_ep.query.strip()]
    wp_pts = [resolved_pts[wp.query.strip()] for wp in wp_eps]
    all_pts = [origin_pt, *wp_pts, dest_pt]

    used_geodesic_fallback = False
    valhalla_error_summary = ""
    has_toll: bool | None = None
    toll_km: Decimal | None = None
    toll_roads: list[str] = []

    tolls_tag = "tolls=0" if request.avoid_tolls else "tolls=1"
    route_key = f"valhalla:{safe_valhalla_url}:{tolls_tag}:" + "|".join(
        f"{p.lat:.5f},{p.lon:.5f}" for p in all_pts
    )
    cached_route = db.get_cached_route_with_meta(route_key)
    if cached_route is not None:
        dist_km = cached_route.dist_km
        dur_min = cached_route.dur_min
        polyline = cached_route.polyline
        has_toll = cached_route.has_toll
        toll_km = cached_route.toll_km
        toll_roads = list(cached_route.toll_roads)
    else:
        owns_val = valhalla_http_client is None
        val_client = valhalla_http_client or httpx.Client(timeout=20.0)
        try:
            from peseta_cli.storage.db import compact_route_polyline

            dist_km, dur_min, raw_polyline, toll_meta = _valhalla_public_route_with_tolls(
                all_pts,
                safe_valhalla_url,
                val_client,
                avoid_tolls=request.avoid_tolls,
            )
            polyline = compact_route_polyline(raw_polyline)
            has_toll = toll_meta.has_toll
            toll_km = toll_meta.toll_km
            toll_roads = toll_meta.toll_roads
            db.save_route_cache(
                route_key,
                dist_km,
                dur_min,
                polyline,
                has_toll=has_toll,
                toll_km=toll_km,
                toll_roads=toll_roads,
            )
        except _ValhallaUnavailableError as val_exc:
            used_geodesic_fallback = True
            valhalla_error_summary = str(val_exc)
            dist_km, dur_min, polyline = _build_geodesic_fallback_route(all_pts)
            has_toll = None
            toll_km = None
            toll_roads = []
        finally:
            if owns_val:
                val_client.close()

    m_client = miteco_client or MitecoClient(
        db=db,
        allow_mirror=not is_mirror_disabled(disable_mirror=disable_mirror),
    )
    if hasattr(m_client, "fetch_stations_for_corridor"):
        miteco_res = m_client.fetch_stations_for_corridor(
            polyline, request.fuel_type, offline=False
        )
    else:
        miteco_res = m_client.fetch_stations(offline=False)
    initial_warnings.extend(miteco_res.warnings)
    if not miteco_res.stations:
        err_detail = getattr(miteco_res, "error_detail", None)
        cause_txt = err_detail.summary if err_detail is not None else "sin respuesta"
        source_prefix = "fallback" if vps_fallback else "local"
        eff_dist_km = (
            (dist_km * Decimal("2")).quantize(Decimal("0.01")) if request.round_trip else dist_km
        )
        eff_dur_min = (
            (dur_min * Decimal("2")).quantize(Decimal("0.1")) if request.round_trip else dur_min
        )
        eff_toll_km = (
            (toll_km * Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if (request.round_trip and toll_km is not None)
            else toll_km
        )
        if used_geodesic_fallback:
            source_engine = "geodesic_fallback"
            degraded_reason = (
                f"Valhalla no disponible ({valhalla_error_summary}) y "
                f"MITECO no disponible ({cause_txt})"
            )
            route_attribution = (
                "Ruta aproximada mediante corredor geodésico (haversine x1,22) sin "
                "verificación de carretera, peajes ni sentido de calzada."
            )
            degraded_warnings = [
                *initial_warnings,
                f"Valhalla no disponible ({valhalla_error_summary}); distancia y duración "
                "estimadas por corredor geodésico (x1,22). Abre el enlace de Google/Apple Maps "
                "para ver la ruta real.",
                f"Sin precios de gasolineras: MITECO no disponible ({cause_txt}) y sin caché "
                "local. Se devuelve la ruta estimada sin inventar costes.",
            ]
        else:
            degraded_reason = f"MITECO no disponible ({cause_txt}) y sin caché local"
            is_public_fossgis = "valhalla1.openstreetmap.de" in safe_valhalla_url.lower()
            source_engine = "valhalla_public" if is_public_fossgis else "valhalla"
            route_attribution = (
                "Datos de ruta © OpenStreetMap contributors vía Valhalla "
                "(servidor comunitario FOSSGIS valhalla1.openstreetmap.de, 1 llamada /route)."
                if is_public_fossgis
                else "Datos de ruta © OpenStreetMap contributors vía Valhalla."
            )
            degraded_warnings = [
                *initial_warnings,
                f"Sin precios de gasolineras: {degraded_reason}. Se devuelve la ruta base, peajes "
                "y estimación de combustible sin inventar costes.",
            ]
            if is_public_fossgis:
                degraded_warnings.append(
                    "Ruta calculada en valhalla1.openstreetmap.de (servicio comunitario OSM "
                    "fair-use); puedes configurar PESETA_VALHALLA_URL propio para uso intensivo."
                )
        degraded_res = build_degraded_fuel_route_result(
            origin=origin_pt,
            destination=dest_pt,
            fuel_type=request.fuel_type,
            base_distance_km=eff_dist_km,
            base_duration_min=eff_dur_min,
            liters_to_refuel=request.liters_to_refuel,
            consumption_l_per_100km=request.consumption_l_per_100km,
            degraded_reason=degraded_reason,
            source=f"{source_prefix}:{source_engine}+miteco_unavailable",
            waypoints=wp_pts,
            remaining_range_km=request.remaining_range_km,
            tank_capacity_l=request.tank_capacity_l,
            initial_fuel_pct=request.initial_fuel_pct,
            reserve_margin_pct=request.reserve_margin_pct,
            arrival_fuel_pct=request.arrival_fuel_pct,
            brand_discounts_applied=request.brand_discounts,
            round_trip=request.round_trip,
            round_trip_turnaround=dest_pt if request.round_trip else None,
            avoid_tolls=request.avoid_tolls,
            has_toll=has_toll,
            toll_km=eff_toll_km,
            toll_roads=toll_roads,
            extra_assumptions=[*initial_assumptions, route_attribution],
            extra_warnings=degraded_warnings,
        )
        return degraded_res, []

    if used_geodesic_fallback:
        candidates = _project_miteco_stations_on_geodesic_corridor(
            request=request,
            stations=list(miteco_res.stations),
            all_pts=all_pts,
            dist_km=dist_km,
        )
        if request.round_trip:
            eff_dist_km = (dist_km * Decimal("2")).quantize(Decimal("0.01"))
            eff_dur_min = (dur_min * Decimal("2")).quantize(Decimal("0.1"))
        else:
            eff_dist_km = dist_km
            eff_dur_min = dur_min
    elif request.round_trip:
        candidates = _build_round_trip_fuel_candidates(
            request=request,
            stations=list(miteco_res.stations),
            polyline=polyline,
            dist_km=dist_km,
            apply_side_heuristic=True,
        )
        eff_dist_km = (dist_km * Decimal("2")).quantize(Decimal("0.01"))
        eff_dur_min = (dur_min * Decimal("2")).quantize(Decimal("0.1"))
    else:
        candidates = _project_miteco_stations_on_corridor(
            request=request,
            stations=list(miteco_res.stations),
            polyline=polyline,
            dist_km=dist_km,
            apply_side_heuristic=True,
        )
        eff_dist_km = dist_km
        eff_dur_min = dur_min
    active_brand_filter = brand_filter or FuelBrandFilter()
    candidates, brand_label, brand_excluded, brand_assumptions = _filter_candidates_by_brand(
        candidates, active_brand_filter
    )
    candidates, discount_assumptions = apply_discounts_to_candidates(
        candidates, request.brand_discounts
    )

    is_public_fossgis = (
        not used_geodesic_fallback and "valhalla1.openstreetmap.de" in safe_valhalla_url.lower()
    )
    if used_geodesic_fallback:
        osm_attribution = (
            "Corredor aproximado sin Valhalla (distancia geodésica haversine x1,22); "
            "sin verificación de peajes ni sentido de calzada."
        )
    else:
        osm_attribution = (
            "Datos de ruta © OpenStreetMap contributors vía Valhalla "
            "(servidor comunitario FOSSGIS valhalla1.openstreetmap.de, 1 llamada /route)."
            if is_public_fossgis and not verify_detour
            else (
                "Datos de ruta © OpenStreetMap contributors vía Valhalla "
                "(servidor comunitario FOSSGIS valhalla1.openstreetmap.de)."
                if is_public_fossgis
                else "Datos de ruta © OpenStreetMap contributors vía Valhalla."
            )
        )

    corridor_avg_price: Decimal | None = None
    eval_candidates = candidates
    verified_count = 0
    proved_optimal = False
    verify_warnings: list[str] = []
    if used_geodesic_fallback:
        if verify_detour:
            verify_warnings.append(
                "No se pudo verificar el desvío real en Valhalla "
                f"({valhalla_error_summary}); se usa exceso triangular geodésico (x1,22)."
            )
    elif verify_detour and candidates and not request.round_trip:
        corridor_avg_price = (
            sum((c.price_eur_l for c in candidates), Decimal("0")) / Decimal(len(candidates))
        ).quantize(Decimal("0.0001"))
        (
            eval_candidates,
            verified_count,
            proved_optimal,
            verify_warnings,
        ) = _verify_top_candidates_with_valhalla(
            all_candidates=candidates,
            request=request,
            origin_pt=origin_pt,
            dest_pt=dest_pt,
            wp_pts=wp_pts,
            base_dist_km=dist_km,
            base_dur_min=dur_min,
            safe_valhalla_url=safe_valhalla_url,
            is_public_fossgis=is_public_fossgis,
            db=db,
            valhalla_http_client=valhalla_http_client,
        )
    elif verify_detour and request.round_trip:
        verify_warnings.append(
            "En modo --ida-y-vuelta se estima el desvío por calzada invertida en la vuelta "
            "(sin verificación Valhalla por tramo)."
        )

    if used_geodesic_fallback:
        detour_assumption = (
            "Desvío estimado por exceso triangular geodésico (x1,22) sin grafo vial ni "
            "verificación de sentido de calzada."
        )
        side_warning = (
            f"Valhalla no disponible ({valhalla_error_summary}); ruta y desvíos estimados por "
            "corredor geodésico (x1,22) sin verificación de peajes ni sentido de calzada. "
            "Abre el enlace de Google Maps o Apple Maps para confirmar el trazado real."
        )
    elif verified_count > 0 and not verify_warnings and proved_optimal:
        detour_assumption = (
            f"Desvío real y sentido de calzada verificados en Valhalla "
            f"(Branch-and-Bound, {verified_count} parada(s), óptimo global demostrado, "
            f"preferred_side=same)."
        )
        side_warning = None
    elif verified_count > 0 and not verify_warnings:
        detour_assumption = (
            f"Desvío real y sentido de calzada verificados en Valhalla "
            f"(Branch-and-Bound, Top {verified_count}, preferred_side=same)."
        )
        side_warning = None
    elif verified_count > 0:
        detour_assumption = (
            f"Desvío real y sentido de calzada verificados parcialmente en Valhalla "
            f"({verified_count} parada(s), preferred_side=same)."
        )
        side_warning = None
    else:
        detour_assumption = (
            "Desvío estimado localmente (2x distancia al corredor + heurística de sentido de "
            "calzada en vías rápidas divididas)."
        )
        side_warning = (
            "Fallback sin VPS (Valhalla directo + MITECO): sentido de calzada estimado por "
            "heurística local; usa --verificar-desvio para comprobar el desvío real en Valhalla "
            "(parada temprana, máx. 5)."
            if vps_fallback
            else (
                "Modo local (Valhalla + MITECO): sentido de calzada estimado por heurística "
                "local; usa --verificar-desvio para comprobar el desvío real en Valhalla "
                "(parada temprana, máx. 5)."
            )
        )

    warnings = [*initial_warnings, *verify_warnings]
    if side_warning is not None:
        warnings.append(side_warning)
    if vps_fallback:
        if is_public_fossgis:
            warnings.append(
                "Ruta calculada contra el servidor comunitario valhalla1.openstreetmap.de "
                "(uso fair-use, no apto para producción intensiva); configura PESETA_API_URL o "
                "PESETA_VALHALLA_URL propio para uso intensivo."
            )
        source_prefix = "fallback"
        effective_degraded = True
    else:
        if is_public_fossgis:
            warnings.append(
                "Ruta calculada en valhalla1.openstreetmap.de (servicio comunitario OSM fair-use); "
                "puedes configurar PESETA_VALHALLA_URL propio para uso intensivo."
            )
        source_prefix = "local"
        effective_degraded = used_geodesic_fallback or miteco_res.degraded_mode

    source_engine = (
        "geodesic_fallback"
        if used_geodesic_fallback
        else ("valhalla_public" if is_public_fossgis else "valhalla")
    )
    rt_assumptions = (
        ["Ruta ida y vuelta (A -> B -> A): sentido lateral invertido en el tramo de regreso."]
        if request.round_trip
        else []
    )
    eff_toll_km = (
        (toll_km * Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if (request.round_trip and toll_km is not None)
        else toll_km
    )
    wp_progs = _compute_via_progresses(wp_pts, polyline)
    result = optimize_fuel_stops(
        origin=origin_pt,
        destination=dest_pt,
        fuel_type=request.fuel_type,
        base_distance_km=eff_dist_km,
        base_duration_min=eff_dur_min,
        liters_to_refuel=request.liters_to_refuel,
        consumption_l_per_100km=request.consumption_l_per_100km,
        candidates=eval_candidates,
        remaining_range_km=request.remaining_range_km,
        tank_capacity_l=request.tank_capacity_l,
        initial_fuel_pct=request.initial_fuel_pct,
        reserve_margin_pct=request.reserve_margin_pct,
        arrival_fuel_pct=request.arrival_fuel_pct,
        time_value_eur_h=request.time_value_eur_h,
        stop_friction_eur=request.stop_penalty_eur,
        max_itinerary_stops=request.max_stops,
        corridor_avg_price_eur_l=corridor_avg_price,
        data_freshness=miteco_res.data_freshness,
        source=f"{source_prefix}:{source_engine}+{miteco_res.source}",
        degraded_mode=effective_degraded,
        brand_filter_applied=brand_label,
        stations_excluded_by_brand=brand_excluded,
        brand_discounts_applied=request.brand_discounts,
        round_trip=request.round_trip,
        round_trip_turnaround=dest_pt if request.round_trip else None,
        avoid_tolls=request.avoid_tolls,
        has_toll=has_toll,
        toll_km=eff_toll_km,
        toll_roads=toll_roads,
        via_points=wp_pts,
        via_progresses=wp_progs,
        extra_assumptions=[
            *initial_assumptions,
            osm_attribution,
            detour_assumption,
            *rt_assumptions,
            *brand_assumptions,
            *discount_assumptions,
        ],
        extra_warnings=warnings,
    )
    stale_err_detail = getattr(miteco_res, "error_detail", None)
    if used_geodesic_fallback:
        result = result.model_copy(
            update={
                "degraded_reason": (
                    f"Valhalla no disponible ({valhalla_error_summary}); ruta y desvíos "
                    f"estimados por corredor geodésico (x1,22) con precios de gasolineras "
                    f"({miteco_res.source})"
                )
            }
        )
    elif miteco_res.degraded_mode and stale_err_detail is not None:
        result = result.model_copy(
            update={
                "degraded_reason": (
                    f"MITECO live no disponible ({stale_err_detail.summary}); "
                    "usando caché local caducada"
                )
            }
        )
    return result, candidates


def run_fuel_optimization(
    *,
    demo: bool = False,
    origin: str | None = None,
    destination: str | None = None,
    waypoints: list[str] | None = None,
    maps_url: str | None = None,
    fuel_type: str | None = None,
    liters_to_refuel: Decimal | None = None,
    consumption_l_per_100km: Decimal | None = None,
    remaining_range_km: Decimal | None = None,
    tank_capacity_l: Decimal | None = None,
    initial_fuel_pct: Decimal | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: Sequence[str] | None = None,
    exclude_brands: Sequence[str] | None = None,
    brand_discounts: Sequence[str] | Mapping[str, str] | None = None,
    ignore_discounts: bool = False,
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    time_value_eur_h: Decimal = Decimal("0.00"),
    max_stops: int | None = None,
    stop_penalty_eur: Decimal = Decimal("2.00"),
    include_qr: bool = True,
    offline: bool = False,
    disable_mirror: bool = False,
    use_profile: bool = True,
    verify_detour: bool = False,
    db: LocalDatabase | None = None,
    vps_client: VpsClient | None = None,
    miteco_client: MitecoClient | None = None,
    ors_api_key: str | None = None,
    ors_http_client: httpx.Client | None = None,
    valhalla_url: str | None = None,
    valhalla_http_client: httpx.Client | None = None,
    geocoder_url: str | None = None,
    geocoder_http_client: httpx.Client | None = None,
    expand_http_client: httpx.Client | None = None,
) -> FuelOptimizationBundle:
    """Optimiza repostaje en ruta usando --demo, VPS, ORS o Valhalla directo + MITECO."""
    if demo:
        demo_profile = load_demo_profile()
        if demo_profile.fuel_demo is None:
            raise FuelError("El perfil demo.json no contiene escenario fuel_demo.")
        scen = demo_profile.fuel_demo
        demo_brand_filter = validate_brand_filter(
            FuelBrandFilter(
                exclude_low_cost=bool(exclude_low_cost),
                major_brands_only=bool(major_brands_only),
                include_brands=parse_brand_inputs(include_brands),
                exclude_brands=parse_brand_inputs(exclude_brands),
            )
        )
        demo_cands, brand_label, brand_excluded, brand_assumptions = _filter_candidates_by_brand(
            list(scen.candidates), demo_brand_filter
        )
        demo_discounts = {} if ignore_discounts else parse_brand_discounts(brand_discounts)
        demo_cands, demo_disc_notes = apply_discounts_to_candidates(demo_cands, demo_discounts)
        result = optimize_fuel_stops(
            origin=scen.origin,
            destination=scen.destination,
            fuel_type=scen.fuel_type,
            base_distance_km=(
                (scen.base_distance_km * Decimal("2")).quantize(Decimal("0.01"))
                if round_trip
                else scen.base_distance_km
            ),
            base_duration_min=(
                (scen.base_duration_min * Decimal("2")).quantize(Decimal("0.1"))
                if round_trip
                else scen.base_duration_min
            ),
            liters_to_refuel=scen.liters_to_refuel,
            consumption_l_per_100km=scen.consumption_l_per_100km,
            remaining_range_km=scen.remaining_range_km,
            tank_capacity_l=tank_capacity_l,
            initial_fuel_pct=initial_fuel_pct,
            reserve_margin_pct=reserve_margin_pct,
            arrival_fuel_pct=arrival_fuel_pct,
            time_value_eur_h=time_value_eur_h,
            stop_friction_eur=stop_penalty_eur,
            max_itinerary_stops=max_stops,
            candidates=demo_cands,
            data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
            source="demo.json (offline)",
            degraded_mode=False,
            brand_filter_applied=brand_label,
            stations_excluded_by_brand=brand_excluded,
            brand_discounts_applied=demo_discounts,
            round_trip=round_trip,
            round_trip_turnaround=scen.destination if round_trip else None,
            avoid_tolls=bool(avoid_tolls),
            extra_assumptions=[
                "Escenario --demo 100% offline con estación en sentido contrario "
                "y otra fuera de autonomía.",
                *brand_assumptions,
                *demo_disc_notes,
            ],
        )
        assert_no_pii(result.model_dump_json(), context="fuel --demo output")
        qr_target = (
            result.google_maps_itinerary_url
            if result.is_multistop
            else (
                result.best_stop.google_maps_url
                if (result.best_stop is not None and result.stops_required > 0)
                else None
            )
        )
        qr_text = render_qr_unicode(qr_target) if (include_qr and qr_target) else None
        return FuelOptimizationBundle(
            result=result,
            scenario_label=scen.scenario_name,
            all_candidates=scen.candidates,
            qr_unicode=qr_text,
        )

    from peseta_cli.services.profile import load_profile_readonly
    from peseta_core.profile import factory_profile_snapshot

    if use_profile:
        profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    else:
        profile_snap = factory_profile_snapshot()
    prof = profile_snap.profile
    resolved_fuel = (
        normalize_fuel_type(fuel_type)
        if fuel_type is not None
        else profile_fuel_to_core(prof.carburante)
    )
    resolved_liters = liters_to_refuel if liters_to_refuel is not None else prof.litros_repostaje
    resolved_consumption = (
        consumption_l_per_100km if consumption_l_per_100km is not None else prof.consumo_l_100km
    )
    resolved_tank = tank_capacity_l if tank_capacity_l is not None else prof.deposito_litros
    # Si el usuario pide explícitamente parámetros de multi-parada sin depósito, fallar limpio.
    if resolved_tank is None and max_stops is not None:
        raise FuelError(
            "Para fijar --max-paradas debes indicar --deposito-litros "
            "(o guardarlo en 'peseta perfil configurar --deposito-litros N')."
        )
    if resolved_tank is None and (
        initial_fuel_pct is not None
        or reserve_margin_pct is not None
        or arrival_fuel_pct is not None
    ):
        raise FuelError(
            "Para planificar por nivel de depósito debes indicar --deposito-litros "
            "(o guardarlo en 'peseta perfil configurar --deposito-litros N')."
        )
    resolved_reserve = (
        reserve_margin_pct
        if reserve_margin_pct is not None
        else (prof.margen_reserva_pct if prof.margen_reserva_pct is not None else 15)
    )
    resolved_initial_pct = initial_fuel_pct if initial_fuel_pct is not None else None
    resolved_arrival_pct = arrival_fuel_pct if arrival_fuel_pct is not None else None

    brand_filter = validate_brand_filter(
        FuelBrandFilter(
            exclude_low_cost=(
                exclude_low_cost if exclude_low_cost is not None else prof.excluir_low_cost
            ),
            major_brands_only=(
                major_brands_only if major_brands_only is not None else prof.solo_primeras_marcas
            ),
            include_brands=(
                parse_brand_inputs(include_brands)
                if include_brands is not None
                else list(prof.marcas_preferidas)
            ),
            exclude_brands=(
                parse_brand_inputs(exclude_brands)
                if exclude_brands is not None
                else list(prof.marcas_excluidas)
            ),
        )
    )
    if ignore_discounts:
        resolved_discounts: dict[str, str] = {}
    else:
        resolved_discounts = dict(prof.descuentos_marca)
        if brand_discounts:
            resolved_discounts.update(parse_brand_discounts(brand_discounts))

    if waypoints and len(waypoints) > 3:
        raise FuelError("Máximo 3 paradas intermedias (--pasando-por).")

    if offline:
        # Validar seguridad anti-SSRF antes de rechazar modo offline
        for maybe_url in (maps_url, origin, destination, *(waypoints or ())):
            if maybe_url and looks_like_maps_url(maybe_url):
                validate_maps_url_security(maybe_url, allow_shorteners=True, allow_consent=True)
        raise FuelError(
            "El cálculo real de rutas requiere conexión a internet; usa --demo para probar offline."
        )

    origin_ep, dest_ep, wp_eps, url_avoid_tolls, maps_assumptions, maps_warnings = (
        _resolve_maps_route_inputs(
            origin=origin,
            destination=destination,
            waypoints=waypoints or [],
            maps_url=maps_url,
            profile=prof,
            expand_http_client=expand_http_client,
        )
    )

    if avoid_tolls is not None:
        resolved_avoid_tolls = avoid_tolls
    elif url_avoid_tolls is True:
        resolved_avoid_tolls = True
        maps_assumptions.append("Evitación de peajes heredada del enlace de Maps.")
    else:
        resolved_avoid_tolls = prof.evitar_peajes if use_profile else False

    request = FuelRouteRequest(
        origin=origin_ep.query,
        destination=dest_ep.query,
        waypoints=[wp.query for wp in wp_eps],
        maps_url=None,
        fuel_type=resolved_fuel,
        liters_to_refuel=resolved_liters,
        consumption_l_per_100km=resolved_consumption,
        remaining_range_km=remaining_range_km,
        tank_capacity_l=resolved_tank,
        initial_fuel_pct=resolved_initial_pct,
        reserve_margin_pct=resolved_reserve if resolved_tank is not None else None,
        arrival_fuel_pct=resolved_arrival_pct if resolved_tank is not None else None,
        exclude_low_cost=brand_filter.exclude_low_cost,
        major_brands_only=brand_filter.major_brands_only,
        include_brands=brand_filter.include_brands,
        exclude_brands=brand_filter.exclude_brands,
        brand_discounts=resolved_discounts,
        round_trip=round_trip,
        avoid_tolls=resolved_avoid_tolls,
        time_value_eur_h=time_value_eur_h,
        max_stops=max_stops,
        stop_penalty_eur=stop_penalty_eur,
    )

    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
    from peseta_cli.storage.db import LocalDatabase

    warnings: list[str] = list(maps_warnings)
    vps_failed = False
    if vps_client is not None:
        active_vps: VpsClient | None = vps_client
    elif os.environ.get("PESETA_API_URL", "").strip() or "peseta_cli.clients.vps" in sys.modules:
        from peseta_cli.clients.vps import VpsClient

        active_vps = VpsClient.from_env()
    else:
        active_vps = None
    if active_vps is not None:
        try:
            vps_result = active_vps.optimize_fuel_route(request)
            assert_no_pii(vps_result.model_dump_json(), context="fuel VPS output")
            vps_db = db or LocalDatabase()
            _save_recent_fuel_analysis(vps_db, vps_result)
            qr_text = (
                render_qr_unicode(vps_result.best_stop.google_maps_url)
                if (include_qr and vps_result.best_stop is not None)
                else None
            )
            orig_lbl = sanitize_maps_location_label(
                vps_result.origin.label or origin_ep.safe_label, fallback="Origen"
            )
            dest_lbl = sanitize_maps_location_label(
                vps_result.destination.label or dest_ep.safe_label, fallback="Destino"
            )
            label = f"{orig_lbl} → {dest_lbl}"
            return FuelOptimizationBundle(
                result=vps_result,
                scenario_label=label,
                all_candidates=[],
                qr_unicode=qr_text,
            )
        except VpsRateLimitedError:
            raise
        except VpsUnavailableError as exc:
            vps_failed = True
            warnings.append(f"VPS inaccesible ({exc}); usando cálculo local de rutas.")

    effective_ors = (
        ors_api_key if ors_api_key is not None else os.environ.get("ORS_API_KEY", "").strip()
    )
    if effective_ors:
        if verify_detour:
            warnings.append(
                "--verificar-desvio solo aplica al motor Valhalla (no a OpenRouteService)."
            )
        database = db or LocalDatabase()
        fb_result, fb_candidates = _run_ors_miteco_fallback(
            request=request,
            ors_api_key=effective_ors,
            db=database,
            miteco_client=miteco_client,
            ors_http_client=ors_http_client,
            expand_http_client=expand_http_client,
            initial_warnings=warnings,
            brand_filter=brand_filter,
            vps_fallback=vps_failed,
            resolved_origin_ep=origin_ep,
            resolved_dest_ep=dest_ep,
            resolved_wp_eps=wp_eps,
            initial_assumptions=maps_assumptions,
            disable_mirror=disable_mirror,
        )
    else:
        raw_valhalla = (
            valhalla_url
            if valhalla_url is not None
            else os.environ.get("PESETA_VALHALLA_URL", _PUBLIC_VALHALLA_BASE)
        )
        cleaned_valhalla = raw_valhalla.strip()
        if not cleaned_valhalla or cleaned_valhalla.lower() in _VALHALLA_DISABLED_VALUES:
            raise FuelError(
                "No hay motor de rutas activo. Retira PESETA_VALHALLA_URL=off "
                "(o define una URL Valhalla propia / ORS_API_KEY) o ejecuta --demo."
            )
        effective_geocoder = (
            geocoder_url
            if geocoder_url is not None
            else os.environ.get("PESETA_GEOCODER_URL", _PUBLIC_GEOCODER_BASE)
        ).strip() or _PUBLIC_GEOCODER_BASE
        database = db or LocalDatabase()
        fb_result, fb_candidates = _run_valhalla_direct_fallback(
            request=request,
            valhalla_base_url=cleaned_valhalla,
            geocoder_base_url=effective_geocoder,
            db=database,
            miteco_client=miteco_client,
            valhalla_http_client=valhalla_http_client,
            geocoder_http_client=geocoder_http_client,
            expand_http_client=expand_http_client,
            disable_mirror=disable_mirror,
            initial_warnings=warnings,
            brand_filter=brand_filter,
            vps_fallback=vps_failed,
            verify_detour=verify_detour,
            resolved_origin_ep=origin_ep,
            resolved_dest_ep=dest_ep,
            resolved_wp_eps=wp_eps,
            initial_assumptions=maps_assumptions,
        )

    assert_no_pii(fb_result.model_dump_json(), context="fuel fallback output")
    if not fb_result.degraded_mode and fb_result.stops:
        _record_station_history_safe(database, fb_result.fuel_type, fb_result.stops[:5])
    _save_recent_fuel_analysis(database, fb_result)
    qr_target = (
        fb_result.google_maps_itinerary_url
        if fb_result.is_multistop or (fb_result.degraded_mode and fb_result.best_stop is None)
        else (
            fb_result.best_stop.google_maps_url
            if (fb_result.best_stop is not None and fb_result.stops_required > 0)
            else None
        )
    )
    qr_text = render_qr_unicode(qr_target) if (include_qr and qr_target) else None
    orig_fb = fb_result.origin.label or "Origen"
    dest_fb = fb_result.destination.label or "Destino"
    return FuelOptimizationBundle(
        result=fb_result,
        scenario_label=(
            f"{orig_fb} ↔ {dest_fb} (ida y vuelta)"
            if fb_result.round_trip
            else f"{orig_fb} → {dest_fb}"
        ),
        all_candidates=fb_candidates,
        qr_unicode=qr_text,
    )


class NearbyFuelBundle(BaseModel):
    """Paquete de resultado local (`peseta ruta cerca`) con QR opcional."""

    result: NearbyFuelResult
    qr_unicode: str | None = None


def _build_demo_nearby_stations(location: GeoPoint, fuel_type: str) -> list[StationCandidate]:
    """Cinco gasolineras realistas para `peseta ruta cerca --demo`."""
    del fuel_type
    specs = (
        ("NB-1", "PETROPRIX", "Madrid", "Madrid", "C/ Alcalá 400", 0.012, 0.015, "1.399"),
        ("NB-2", "REPSOL", "Madrid", "Madrid", "Paseo Castellana 120", 0.008, -0.005, "1.469"),
        ("NB-3", "MOEVE", "Madrid", "Madrid", "Av. América 45", 0.015, 0.010, "1.489"),
        ("NB-4", "CARREFOUR", "Madrid", "Madrid", "C.C. Los Ángeles", 0.032, -0.020, "1.439"),
        ("NB-5", "SHELL", "Madrid", "Madrid", "C/ Arturo Soria 90", 0.022, 0.022, "1.499"),
    )
    out: list[StationCandidate] = []
    for sid, rot, mun, prov, addr, dlat, dlon, price in specs:
        lat = location.lat + dlat
        lon = location.lon + dlon
        straight_km = Decimal(f"{_haversine_m(location.lat, location.lon, lat, lon) / 1000.0:.2f}")
        road_km = (straight_km * Decimal("1.25")).quantize(Decimal("0.01"))
        extra_km = (road_km * Decimal("2")).quantize(Decimal("0.01"))
        extra_min = (extra_km / Decimal("50") * Decimal("60")).quantize(Decimal("0.1"))
        out.append(
            StationCandidate(
                station_id=sid,
                rotulo=rot,
                municipality=mun,
                province=prov,
                address=addr,
                schedule="L-D: 24H",
                lat=lat,
                lon=lon,
                price_eur_l=Decimal(price),
                route_progress=Decimal("0"),
                distance_from_origin_km=straight_km,
                extra_km=extra_km,
                extra_min=extra_min,
            )
        )
    return out


def _verify_nearby_with_valhalla(
    *,
    location: GeoPoint,
    candidates: list[StationCandidate],
    one_way_detour: bool,
    liters: Decimal,
    consumption: Decimal,
    time_value_eur_h: Decimal,
    safe_valhalla_url: str,
    is_public_fossgis: bool,
    db: LocalDatabase,
    valhalla_http_client: httpx.Client | None,
    max_calls: int = 5,
) -> tuple[list[StationCandidate], int, list[str]]:
    """Verifica distancias reales por carretera para el Top <=5 en `ruta cerca`."""
    import httpx

    def _score(c: StationCandidate) -> Decimal:
        det_l = (c.extra_km / Decimal("100")) * consumption
        return (
            liters * c.price_eur_l
            + det_l * c.price_eur_l
            + (c.extra_min / Decimal("60")) * time_value_eur_h
        )

    ordered = sorted(candidates, key=lambda c: (_score(c), c.extra_km, c.station_id))
    verified_by_id: dict[str, StationCandidate] = {}
    warnings: list[str] = []
    live_calls = 0
    owns_val = valhalla_http_client is None
    client = valhalla_http_client or httpx.Client(timeout=20.0)
    try:
        for cand in ordered[:max_calls]:
            mode_tag = "1w" if one_way_detour else "2w"
            ckey = (
                f"nearby_detour:{mode_tag}:{safe_valhalla_url}:"
                f"{location.lat:.5f},{location.lon:.5f}|{cand.station_id}"
            )
            cached = db.get_cached_route(ckey)
            if cached is not None:
                tot_km, tot_min, _ = cached
            else:
                if is_public_fossgis and valhalla_http_client is None and live_calls > 0:
                    time.sleep(_PUBLIC_VALHALLA_DETOUR_SPACING_S)
                pts = (
                    [location, GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.rotulo)]
                    if one_way_detour
                    else [
                        location,
                        GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.rotulo),
                        location,
                    ]
                )
                try:
                    tot_km, tot_min, _ = _valhalla_public_route(pts, safe_valhalla_url, client)
                    live_calls += 1
                    db.save_route_cache(ckey, tot_km, tot_min, [])
                except _ValhallaRateLimitedError:
                    warnings.append(
                        "Valhalla limitó temporalmente (HTTP 429) verificando distancias locales."
                    )
                    break
                except _ValhallaUnavailableError as val_exc:
                    warnings.append(
                        f"No se pudo verificar el desvío real en Valhalla ({val_exc}); "
                        "se mantienen distancias estimadas por Haversine (1,25x)."
                    )
                    break
                except FuelError:
                    continue
            verified_by_id[cand.station_id] = cand.model_copy(
                update={"extra_km": tot_km, "extra_min": tot_min}
            )
    finally:
        if owns_val:
            client.close()
    merged = [verified_by_id.get(c.station_id, c) for c in candidates]
    return merged, len(verified_by_id), warnings


def run_nearby_fuel(
    *,
    location_query: str | None = None,
    demo: bool = False,
    fuel_type: str | None = None,
    liters_to_refuel: Decimal | None = None,
    radius_km: Decimal = Decimal("10"),
    consumption_l_per_100km: Decimal | None = None,
    one_way_detour: bool = False,
    time_value_eur_h: Decimal = Decimal("0.00"),
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: Sequence[str] | None = None,
    exclude_brands: Sequence[str] | None = None,
    brand_discounts: Sequence[str] | Mapping[str, str] | None = None,
    ignore_discounts: bool = False,
    verify_detour: bool = False,
    top_n: int = 5,
    include_qr: bool = True,
    offline: bool = False,
    disable_mirror: bool = False,
    use_profile: bool = True,
    db: LocalDatabase | None = None,
    miteco_client: MitecoClient | None = None,
    geocoder_url: str | None = None,
    geocoder_http_client: httpx.Client | None = None,
    valhalla_url: str | None = None,
    valhalla_http_client: httpx.Client | None = None,
    expand_http_client: httpx.Client | None = None,
) -> NearbyFuelBundle:
    """Busca y ordena gasolineras cercanas (`peseta ruta cerca`) con descuentos y desvío."""
    import httpx

    from peseta_cli.clients.miteco import MitecoClient, is_mirror_disabled
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.profile import factory_profile_snapshot

    if use_profile and not demo:
        profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    else:
        profile_snap = factory_profile_snapshot()
    prof = profile_snap.profile

    resolved_fuel = (
        normalize_fuel_type(fuel_type)
        if fuel_type is not None
        else profile_fuel_to_core(prof.carburante)
    )
    resolved_liters = (
        liters_to_refuel
        if liters_to_refuel is not None
        else (
            prof.litros_repostaje
            if profile_snap.sources.get("litros_repostaje") == "perfil"
            else Decimal("45")
        )
    )
    resolved_consumption = (
        consumption_l_per_100km if consumption_l_per_100km is not None else prof.consumo_l_100km
    )
    brand_filter = validate_brand_filter(
        FuelBrandFilter(
            exclude_low_cost=(
                exclude_low_cost if exclude_low_cost is not None else prof.excluir_low_cost
            ),
            major_brands_only=(
                major_brands_only if major_brands_only is not None else prof.solo_primeras_marcas
            ),
            include_brands=(
                parse_brand_inputs(include_brands)
                if include_brands is not None
                else list(prof.marcas_preferidas)
            ),
            exclude_brands=(
                parse_brand_inputs(exclude_brands)
                if exclude_brands is not None
                else list(prof.marcas_excluidas)
            ),
        )
    )
    if ignore_discounts:
        resolved_discounts: dict[str, str] = {}
    else:
        resolved_discounts = dict(prof.descuentos_marca)
        if brand_discounts:
            resolved_discounts.update(parse_brand_discounts(brand_discounts))

    if demo:
        loc_pt = GeoPoint(lat=40.416775, lon=-3.703790, label=location_query or "Madrid (demo)")
        raw_cands = _build_demo_nearby_stations(loc_pt, resolved_fuel)
        if one_way_detour:
            raw_cands = [
                c.model_copy(
                    update={
                        "extra_km": (c.extra_km / Decimal("2")).quantize(Decimal("0.01")),
                        "extra_min": (c.extra_min / Decimal("2")).quantize(Decimal("0.1")),
                    }
                )
                for c in raw_cands
            ]
        filtered, b_lbl, b_excl, b_notes = _filter_candidates_by_brand(raw_cands, brand_filter)
        discounted, d_notes = apply_discounts_to_candidates(filtered, resolved_discounts)
        res = optimize_nearby_fuel(
            location=loc_pt,
            fuel_type=resolved_fuel,
            liters_to_refuel=resolved_liters,
            consumption_l_per_100km=resolved_consumption,
            radius_km=radius_km,
            candidates=discounted,
            one_way_detour=one_way_detour,
            time_value_eur_h=time_value_eur_h,
            top_n=top_n,
            brand_filter_applied=b_lbl,
            stations_excluded_by_brand=b_excl,
            brand_discounts_applied=resolved_discounts,
            data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
            source="demo_nearby (offline)",
            degraded_mode=False,
            extra_assumptions=[*b_notes, *d_notes],
        )
        assert_no_pii(res.model_dump_json(), context="nearby fuel demo")
        qr_txt = (
            render_qr_unicode(res.best_stop.google_maps_url)
            if (include_qr and res.best_stop is not None)
            else None
        )
        return NearbyFuelBundle(result=res, qr_unicode=qr_txt)

    if not location_query or not location_query.strip():
        raise FuelError("Debes indicar una ubicación para 'peseta ruta cerca' (o usar --demo).")
    if offline:
        if location_query and looks_like_maps_url(location_query):
            validate_maps_url_security(location_query, allow_shorteners=True, allow_consent=True)
        raise FuelError("La búsqueda local real requiere conexión; usa --demo para probar offline.")

    database = db or LocalDatabase()
    raw_query = location_query.strip()
    maps_ep: _ResolvedEndpoint | None = None
    if looks_like_maps_url(raw_query):
        parsed_loc = _expand_and_parse_maps_input(raw_query, expand_http_client=expand_http_client)
        if parsed_loc.kind == "route":
            raise MapUrlParseError(
                "El enlace de Maps corresponde a una ruta completa, no a un pin. "
                "Usa 'peseta ruta \"<url>\"' o indica un enlace de lugar para 'ruta cerca'."
            )
        maps_ep = _endpoint_from_maps_place(
            parsed_loc.place,
            parsed_loc.place_coords,
            fallback="Ubicación (Maps)",
        )
        raw_query = maps_ep.query

    else:
        maps_ep = _sanitize_plain_location_endpoint(raw_query, fallback_label="Ubicación")
        raw_query = maps_ep.query

    warnings: list[str] = []
    used_offline_nearby_geo = False
    used_direct_coords = False
    if maps_ep is not None and maps_ep.coords is not None:
        used_direct_coords = True
        loc_pt = GeoPoint(
            lat=maps_ep.coords[0],
            lon=maps_ep.coords[1],
            label=maps_ep.safe_label or "Ubicación (Maps)",
        )
    elif direct := _parse_direct_coords(raw_query):
        used_direct_coords = True
        loc_pt = (
            GeoPoint(lat=direct.lat, lon=direct.lon, label=maps_ep.safe_label)
            if (maps_ep is not None and maps_ep.safe_label)
            else direct
        )
    else:
        skip_cache = maps_ep.skip_geocode_cache if maps_ep is not None else False
        cached_pt = None if skip_cache else database.get_cached_geocode(raw_query)
        if cached_pt is not None:
            loc_pt = (
                GeoPoint(lat=cached_pt.lat, lon=cached_pt.lon, label=maps_ep.safe_label)
                if (maps_ep is not None and maps_ep.safe_label)
                else cached_pt
            )
        else:
            eff_geo = (
                geocoder_url
                if geocoder_url is not None
                else os.environ.get("PESETA_GEOCODER_URL", _PUBLIC_GEOCODER_BASE)
            ).strip() or _PUBLIC_GEOCODER_BASE
            safe_geo = _validate_http_base_url(eff_geo, "PESETA_GEOCODER_URL")
            owns_geo = geocoder_http_client is None
            geo_client = geocoder_http_client or httpx.Client(timeout=15.0)
            try:
                geocoded, used_offline_nearby_geo, geo_warn = _geocode_with_offline_fallback(
                    raw_query, safe_geo, geo_client
                )
                if geo_warn is not None:
                    warnings.append(geo_warn)
                loc_pt = (
                    GeoPoint(lat=geocoded.lat, lon=geocoded.lon, label=maps_ep.safe_label)
                    if (maps_ep is not None and maps_ep.safe_label)
                    else geocoded
                )
                if not skip_cache and not used_offline_nearby_geo:
                    database.save_geocode_cache(raw_query, geocoded)
            finally:
                if owns_geo:
                    geo_client.close()

    m_client = miteco_client or MitecoClient(
        db=database,
        allow_mirror=not is_mirror_disabled(disable_mirror=disable_mirror),
    )
    pad_deg = max(0.08, float(radius_km) / 111.0 + 0.03)
    if hasattr(m_client, "fetch_stations_for_corridor"):
        miteco_res = m_client.fetch_stations_for_corridor(
            [
                (loc_pt.lat - pad_deg, loc_pt.lon - pad_deg),
                (loc_pt.lat + pad_deg, loc_pt.lon + pad_deg),
            ],
            resolved_fuel,
            offline=False,
        )
    else:
        miteco_res = m_client.fetch_stations(offline=False)

    if not miteco_res.stations:
        err_detail = getattr(miteco_res, "error_detail", None)
        if err_detail is not None:
            details_payload: dict[str, Any] = {
                "cause": err_detail.category,
                "http_status": err_detail.http_status,
                "endpoint": err_detail.endpoint,
                "summary": err_detail.summary,
            }
            cause_summary = err_detail.summary
        else:
            details_payload = {
                "cause": "unknown",
                "http_status": None,
                "endpoint": "MITECO",
                "summary": "sin datos",
            }
            cause_summary = "sin datos"
        raise FuelError(
            f"MITECO no disponible ({cause_summary}) y sin caché local.",
            details=details_payload,
        )

    radius_m = float(radius_km) * 1000.0
    in_radius: list[StationCandidate] = []
    for raw_st in miteco_res.stations:
        price = raw_st.prices.get(resolved_fuel)
        if price is None or price <= Decimal("0"):
            continue
        dist_m = _haversine_m(loc_pt.lat, loc_pt.lon, raw_st.lat, raw_st.lon)
        if dist_m > radius_m:
            continue
        straight_km = Decimal(f"{dist_m / 1000.0:.2f}")
        road_km = (straight_km * Decimal("1.25")).quantize(Decimal("0.01"))
        extra_km = road_km if one_way_detour else (road_km * Decimal("2")).quantize(Decimal("0.01"))
        extra_min = (extra_km / Decimal("50") * Decimal("60")).quantize(Decimal("0.1"))
        in_radius.append(
            StationCandidate(
                station_id=raw_st.station_id,
                rotulo=raw_st.rotulo,
                municipality=raw_st.municipality,
                province=raw_st.province,
                address=raw_st.address,
                schedule=raw_st.schedule,
                lat=raw_st.lat,
                lon=raw_st.lon,
                price_eur_l=price,
                route_progress=Decimal("0"),
                distance_from_origin_km=straight_km,
                extra_km=extra_km,
                extra_min=extra_min,
            )
        )

    if not in_radius:
        raise FuelError(
            f"No se encontraron gasolineras {resolved_fuel} en un radio de {radius_km:.1f} km "
            f"de '{loc_pt.label or raw_query}'. Prueba a ampliar --radio-km."
        )

    filtered, b_lbl, b_excl, b_notes = _filter_candidates_by_brand(in_radius, brand_filter)
    discounted, d_notes = apply_discounts_to_candidates(filtered, resolved_discounts)

    warnings.extend(miteco_res.warnings)
    verified_count = 0
    if verify_detour and discounted:
        raw_val = (
            valhalla_url
            if valhalla_url is not None
            else os.environ.get("PESETA_VALHALLA_URL", _PUBLIC_VALHALLA_BASE)
        ).strip()
        if raw_val and raw_val.lower() not in _VALHALLA_DISABLED_VALUES:
            safe_val = _validate_http_base_url(raw_val, "PESETA_VALHALLA_URL")
            is_pub = "valhalla1.openstreetmap.de" in safe_val.lower()
            discounted, verified_count, v_warns = _verify_nearby_with_valhalla(
                location=loc_pt,
                candidates=discounted,
                one_way_detour=one_way_detour,
                liters=resolved_liters,
                consumption=resolved_consumption,
                time_value_eur_h=time_value_eur_h,
                safe_valhalla_url=safe_val,
                is_public_fossgis=is_pub,
                db=database,
                valhalla_http_client=valhalla_http_client,
            )
            warnings.extend(v_warns)

    if verify_detour and discounted and verified_count == 0 and not warnings:
        warnings.append(
            "No se pudo verificar el desvío real en Valhalla; "
            "se mantienen distancias estimadas por Haversine (1,25x)."
        )
    detour_note = (
        f"Distancia real por carretera verificada en Valhalla ({verified_count} estación(es))."
        if verified_count > 0
        else "Distancia por carretera estimada (1.25x Haversine; usa --verificar-desvio "
        "para Valhalla)."
    )
    geo_src = (
        "coords"
        if used_direct_coords
        else ("offline_gazetteer" if used_offline_nearby_geo else "photon")
    )
    res = optimize_nearby_fuel(
        location=loc_pt,
        fuel_type=resolved_fuel,
        liters_to_refuel=resolved_liters,
        consumption_l_per_100km=resolved_consumption,
        radius_km=radius_km,
        candidates=discounted,
        one_way_detour=one_way_detour,
        time_value_eur_h=time_value_eur_h,
        top_n=top_n,
        brand_filter_applied=b_lbl,
        stations_excluded_by_brand=b_excl,
        brand_discounts_applied=resolved_discounts,
        data_freshness=miteco_res.data_freshness,
        source=f"local:{geo_src}+{miteco_res.source}",
        degraded_mode=miteco_res.degraded_mode or used_offline_nearby_geo,
        extra_assumptions=[detour_note, *b_notes, *d_notes],
        extra_warnings=warnings,
    )
    assert_no_pii(res.model_dump_json(), context="nearby fuel output")
    if res.stops:
        today_utc = datetime.now(UTC).date()
        _record_station_history_safe(database, resolved_fuel, res.stops, day=today_utc)
        history_map = database.get_fuel_price_history(
            [s.station_id for s in res.stops],
            resolved_fuel,
            today=today_utc,
        )
        enriched_stops = [
            s.model_copy(
                update={
                    "price_trend": compute_station_price_trend(
                        s.pump_price_eur_l or s.price_eur_l,
                        history_map.get(s.station_id, []),
                        today=today_utc,
                    )
                }
            )
            for s in res.stops
        ]
        res = res.model_copy(
            update={
                "stops": enriched_stops,
                "best_stop": enriched_stops[0] if enriched_stops else None,
            }
        )
    qr_txt = (
        render_qr_unicode(res.best_stop.google_maps_url)
        if (include_qr and res.best_stop is not None)
        else None
    )
    return NearbyFuelBundle(result=res, qr_unicode=qr_txt)
