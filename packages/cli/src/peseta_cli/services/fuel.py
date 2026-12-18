"""Orquestación de optimización de carburantes en ruta (demo, VPS y fallback ORS+MITECO)."""

from __future__ import annotations

import io
import math
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from pydantic import BaseModel

from peseta_core.data import load_demo_profile
from peseta_core.fuel import (
    FuelError,
    FuelRouteOptimizationResult,
    FuelRouteRequest,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    normalize_fuel_type,
    optimize_fuel_stops,
    parse_maps_url,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import profile_fuel_to_core

if TYPE_CHECKING:
    import httpx

    from peseta_cli.clients.miteco import MitecoClient
    from peseta_cli.clients.vps import VpsClient
    from peseta_cli.storage.db import LocalDatabase

_SHORT_HOSTS = frozenset({"maps.app.goo.gl", "goo.gl"})
_COORDS_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_EARTH_RADIUS_M = 6_371_000.0
_ORS_BASE = "https://api.openrouteservice.org"


class FuelOptimizationBundle(BaseModel):
    """Paquete completo para CLI/TUI con resultado validado, candidatas y QR terminal."""

    result: FuelRouteOptimizationResult
    scenario_label: str
    all_candidates: list[StationCandidate]
    qr_unicode: str | None = None


def render_qr_unicode(url: str) -> str:
    """Genera un código QR compacto en Unicode puro (sin escapes ANSI) con segno."""
    import segno

    buf = io.StringIO()
    segno.make(url).terminal(out=buf, compact=True)
    return buf.getvalue().rstrip("\n")


def expand_maps_short_url(url: str, *, http_client: httpx.Client | None = None) -> str:
    """Sigue redirecciones HTTP de enlaces cortos de Maps sin hacer scraping HTML."""
    import httpx

    current = url.strip()
    host = (urlparse(current).hostname or "").lower()
    if host not in _SHORT_HOSTS:
        return current

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=8.0)
    try:
        for _ in range(5):
            resp = client.get(current, follow_redirects=False)
            if resp.is_redirect and "location" in resp.headers:
                current = str(resp.headers["location"])
                next_host = (urlparse(current).hostname or "").lower()
                if "consent.google." in next_host:
                    return current
                continue
            return current
    except httpx.HTTPError as exc:
        raise MapUrlParseError(
            f"No se pudo expandir el enlace corto {url!r}: {exc}. "
            "Indica la ruta manualmente con --from y --to."
        ) from exc
    finally:
        if owns_client:
            client.close()
    return current


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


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
    if match := _COORDS_RE.fullmatch(cleaned):
        lat = float(match.group(1))
        lon = float(match.group(2))
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise FuelError(f"Coordenadas fuera de rango: {cleaned!r}.")
        return GeoPoint(lat=lat, lon=lon, label=cleaned)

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
) -> tuple[FuelRouteOptimizationResult, list[StationCandidate]]:
    import httpx

    from peseta_cli.clients.miteco import MitecoClient

    if request.origin and request.destination:
        origin_str = request.origin
        dest_str = request.destination
        waypoints_str = list(request.waypoints)
    else:
        assert request.maps_url is not None
        expanded = expand_maps_short_url(request.maps_url, http_client=expand_http_client)
        parsed = parse_maps_url(expanded)
        origin_str = parsed.origin
        dest_str = parsed.destination
        waypoints_str = [*parsed.waypoints, *request.waypoints]
        initial_warnings.extend(parsed.warnings)

    owns_ors = ors_http_client is None
    client = ors_http_client or httpx.Client(timeout=15.0)
    try:
        origin_pt = _ors_geocode(origin_str, ors_api_key, client)
        dest_pt = _ors_geocode(dest_str, ors_api_key, client)
        wp_pts = [_ors_geocode(wp, ors_api_key, client) for wp in waypoints_str]
        dist_km, dur_min, polyline = _ors_route([origin_pt, *wp_pts, dest_pt], ors_api_key, client)
    finally:
        if owns_ors:
            client.close()

    m_client = miteco_client or MitecoClient(db=db)
    miteco_res = m_client.fetch_stations(offline=False)
    initial_warnings.extend(miteco_res.warnings)

    candidates: list[StationCandidate] = []
    for st in miteco_res.stations:
        price = st.prices.get(request.fuel_type)
        if price is None:
            continue
        dist_m, progress = _project_onto_polyline(st.lat, st.lon, polyline)
        if dist_m > request.corridor_radius_m:
            continue
        detour_km = Decimal(f"{2.0 * dist_m / 1000.0:.2f}")
        detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        prog_dec = Decimal(f"{progress:.4f}")
        candidates.append(
            StationCandidate(
                station_id=st.station_id,
                rotulo=st.rotulo,
                municipality=st.municipality,
                province=st.province,
                address=st.address,
                schedule=st.schedule,
                lat=st.lat,
                lon=st.lon,
                price_eur_l=price,
                route_progress=prog_dec,
                distance_from_origin_km=(dist_km * prog_dec).quantize(Decimal("0.1")),
                extra_km=detour_km,
                extra_min=detour_min,
            )
        )

    warnings = [
        *initial_warnings,
        "Fallback sin VPS (ORS + MITECO directo): no se aplicó doble pasada Valhalla en autovía; "
        "verifica el sentido de la calzada antes de desviarte.",
    ]
    result = optimize_fuel_stops(
        origin=origin_pt,
        destination=dest_pt,
        fuel_type=request.fuel_type,
        base_distance_km=dist_km,
        base_duration_min=dur_min,
        liters_to_refuel=request.liters_to_refuel,
        consumption_l_per_100km=request.consumption_l_per_100km,
        candidates=candidates,
        remaining_range_km=request.remaining_range_km,
        time_value_eur_h=request.time_value_eur_h,
        data_freshness=miteco_res.data_freshness,
        source=f"fallback:ors+{miteco_res.source}",
        degraded_mode=True,
        extra_assumptions=[
            "Desvío estimado linealmente (2x distancia al corredor ORS) sin grafo Valhalla.",
        ],
        extra_warnings=warnings,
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
    time_value_eur_h: Decimal = Decimal("0.00"),
    include_qr: bool = True,
    offline: bool = False,
    db: LocalDatabase | None = None,
    vps_client: VpsClient | None = None,
    miteco_client: MitecoClient | None = None,
    ors_api_key: str | None = None,
    ors_http_client: httpx.Client | None = None,
    expand_http_client: httpx.Client | None = None,
) -> FuelOptimizationBundle:
    """Optimiza repostaje en ruta usando --demo, VPS o fallback ORS+MITECO."""
    if demo:
        demo_profile = load_demo_profile()
        if demo_profile.fuel_demo is None:
            raise FuelError("El perfil demo.json no contiene escenario fuel_demo.")
        scen = demo_profile.fuel_demo
        result = optimize_fuel_stops(
            origin=scen.origin,
            destination=scen.destination,
            fuel_type=scen.fuel_type,
            base_distance_km=scen.base_distance_km,
            base_duration_min=scen.base_duration_min,
            liters_to_refuel=scen.liters_to_refuel,
            consumption_l_per_100km=scen.consumption_l_per_100km,
            remaining_range_km=scen.remaining_range_km,
            candidates=scen.candidates,
            data_freshness=datetime(2026, 12, 1, tzinfo=UTC),
            source="demo.json (offline)",
            degraded_mode=False,
            extra_assumptions=[
                "Escenario --demo 100% offline con estación en sentido contrario "
                "y otra fuera de autonomía."
            ],
        )
        assert_no_pii(result.model_dump_json(), context="fuel --demo output")
        qr_text = (
            render_qr_unicode(result.best_stop.google_maps_url)
            if (include_qr and result.best_stop is not None)
            else None
        )
        return FuelOptimizationBundle(
            result=result,
            scenario_label=scen.scenario_name,
            all_candidates=scen.candidates,
            qr_unicode=qr_text,
        )

    from peseta_cli.services.profile import load_profile_readonly

    profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    resolved_fuel = (
        normalize_fuel_type(fuel_type)
        if fuel_type is not None
        else profile_fuel_to_core(profile_snap.profile.carburante)
    )
    resolved_liters = (
        liters_to_refuel if liters_to_refuel is not None else profile_snap.profile.litros_repostaje
    )
    resolved_consumption = (
        consumption_l_per_100km
        if consumption_l_per_100km is not None
        else profile_snap.profile.consumo_l_100km
    )

    effective_url = maps_url
    if effective_url is not None:
        effective_url = expand_maps_short_url(effective_url, http_client=expand_http_client)
        # Validar tempranamente que no sea consent.google.com ni carezca de origen
        parse_maps_url(effective_url)

    request = FuelRouteRequest(
        origin=origin,
        destination=destination,
        waypoints=waypoints or [],
        maps_url=effective_url,
        fuel_type=resolved_fuel,
        liters_to_refuel=resolved_liters,
        consumption_l_per_100km=resolved_consumption,
        remaining_range_km=remaining_range_km,
        time_value_eur_h=time_value_eur_h,
    )

    if offline:
        raise FuelError(
            "El cálculo real de rutas requiere conexión con el VPS (PESETA_API_URL) o "
            "ORS_API_KEY; usa --demo para probar offline."
        )

    from peseta_cli.clients.vps import VpsClient, VpsUnavailableError
    from peseta_cli.storage.db import LocalDatabase

    warnings: list[str] = []
    active_vps = vps_client if vps_client is not None else VpsClient.from_env()
    if active_vps is not None:
        try:
            vps_result = active_vps.optimize_fuel_route(request)
            assert_no_pii(vps_result.model_dump_json(), context="fuel VPS output")
            qr_text = (
                render_qr_unicode(vps_result.best_stop.google_maps_url)
                if (include_qr and vps_result.best_stop is not None)
                else None
            )
            orig_lbl = vps_result.origin.label or origin or "Origen"
            dest_lbl = vps_result.destination.label or destination or "Destino"
            label = f"{orig_lbl} → {dest_lbl}"
            return FuelOptimizationBundle(
                result=vps_result,
                scenario_label=label,
                all_candidates=[],
                qr_unicode=qr_text,
            )
        except VpsUnavailableError as exc:
            warnings.append(f"VPS inaccesible ({exc}); intentando fallback local ORS + MITECO.")

    effective_ors = (
        ors_api_key if ors_api_key is not None else os.environ.get("ORS_API_KEY", "").strip()
    )
    if not effective_ors:
        raise FuelError(
            "No hay backend de rutas disponible. Configura PESETA_API_URL (VPS propio), "
            "define ORS_API_KEY (fallback OpenRouteService + MITECO) o ejecuta --demo."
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
    )
    assert_no_pii(fb_result.model_dump_json(), context="fuel fallback output")
    qr_text = (
        render_qr_unicode(fb_result.best_stop.google_maps_url)
        if (include_qr and fb_result.best_stop is not None)
        else None
    )
    orig_fb = fb_result.origin.label or "Origen"
    dest_fb = fb_result.destination.label or "Destino"
    return FuelOptimizationBundle(
        result=fb_result,
        scenario_label=f"{orig_fb} → {dest_fb}",
        all_candidates=fb_candidates,
        qr_unicode=qr_text,
    )
