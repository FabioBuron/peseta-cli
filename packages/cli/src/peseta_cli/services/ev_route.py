"""Orquestación de rutas EV (`peseta ruta --ev`): Valhalla + Photon + REVE/Overpass + SQLite."""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel

from peseta_cli.clients.ev_chargers import EvChargersClient, EvChargersFetchResult, RawEvCharger
from peseta_cli.services.fuel import (
    _OPPOSITE_CARRIAGEWAY_PENALTY_KM,
    _OPPOSITE_CARRIAGEWAY_PENALTY_MIN,
    _PUBLIC_GEOCODER_BASE,
    _PUBLIC_VALHALLA_BASE,
    _PUBLIC_VALHALLA_DETOUR_SPACING_S,
    _VALHALLA_DISABLED_VALUES,
    _build_geodesic_fallback_route,
    _downsample_polyline_indexed,
    _geocode_with_offline_fallback,
    _haversine_m,
    _is_likely_opposite_carriageway,
    _parse_direct_coords,
    _public_user_agent,
    _resolve_maps_route_inputs,
    _ResolvedEndpoint,
    _signed_offset_on_polyline,
    _valhalla_public_route_with_tolls,
    _ValhallaRateLimitedError,
    _ValhallaUnavailableError,
    _validate_http_base_url,
    expand_maps_short_url,
    render_qr_unicode,
)
from peseta_core.data import load_ev_cpo_catalog
from peseta_core.ev import (
    DC_CURVE_FACTOR_0_TO_60,
    EvChargerCandidate,
    EvRouteError,
    EvRouteOptimizationResult,
    EvRouteRequest,
    EvVsCombustionComparison,
    optimize_ev_route,
)
from peseta_core.ev.optimizer import _deduplicate_ev_candidates
from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel import (
    FuelError,
    GeoPoint,
    parse_maps_url,
    sanitize_maps_location_label,
)
from peseta_core.maps_url import looks_like_maps_url, validate_maps_url_security
from peseta_core.privacy import assert_no_pii

if TYPE_CHECKING:
    import httpx

    from peseta_cli.storage.db import LocalDatabase

_DEMO_EV_BATERIA_KWH = Decimal("60")
_DEFAULT_EV_CONSUMO_KWH_100KM = Decimal("17.0")
_DEFAULT_EV_POTENCIA_DC_KW = Decimal("150")
_DEFAULT_EV_SOC_INICIAL_PCT = Decimal("80")
_HUNDRED = Decimal("100")
_SIXTY = Decimal("60")


class EvRouteOptimizationBundle(BaseModel):
    """Paquete completo para CLI/MCP con resultado EV validado, candidatas y QR terminal."""

    result: EvRouteOptimizationResult
    scenario_label: str
    all_candidates: list[EvChargerCandidate]
    qr_unicode: str | None = None


def _build_demo_ev_scenario() -> tuple[
    GeoPoint, GeoPoint, Decimal, Decimal, list[EvChargerCandidate]
]:
    """Escenario realista 100% offline Madrid -> Valencia (A-3) con cargadores DC reales."""
    origin = GeoPoint(lat=40.416775, lon=-3.703790, label="Madrid")
    dest = GeoPoint(lat=39.469907, lon=-0.376288, label="Valencia")
    base_dist_km = Decimal("355.00")
    base_dur_min = Decimal("212.0")
    candidates = [
        EvChargerCandidate(
            charger_id="DEMO-EV-TESLA-ATALAYA",
            name="Tesla Supercharger Atalaya del Cañavate (A-3)",
            operator="Tesla Spain SLU",
            municipality="Atalaya del Cañavate",
            province="Cuenca",
            address="Autovía A-3 km 175",
            lat=39.5208,
            lon=-2.2535,
            max_power_kw=Decimal("250.0"),
            connector_type="CCS2",
            available_connectors=10,
            total_connectors=12,
            status="AVAILABLE",
            price_eur_kwh=Decimal("0.53"),
            price_source="reve_live",
            route_progress=Decimal("0.4900"),
            distance_from_origin_km=Decimal("174.0"),
            extra_km=Decimal("0.80"),
            extra_min=Decimal("2.5"),
        ),
        EvChargerCandidate(
            charger_id="DEMO-EV-REPSOL-TARANCON",
            name="Repsol Waylet E.S. Tarancón (A-3)",
            operator="REPSOL SOLUCIONES ENERGÉTICAS SA",
            municipality="Tarancón",
            province="Cuenca",
            address="Autovía A-3 km 82",
            lat=40.0085,
            lon=-3.0052,
            max_power_kw=Decimal("150.0"),
            connector_type="CCS2",
            available_connectors=3,
            total_connectors=4,
            status="AVAILABLE",
            price_eur_kwh=Decimal("0.56"),
            price_source="reve_live",
            route_progress=Decimal("0.2400"),
            distance_from_origin_km=Decimal("85.0"),
            extra_km=Decimal("0.60"),
            extra_min=Decimal("2.0"),
        ),
        EvChargerCandidate(
            charger_id="DEMO-EV-ENDESA-MOTILLA",
            name="Endesa X Way Área Motilla del Palancar",
            operator="ENDESA X WAY, S.L.",
            municipality="Motilla del Palancar",
            province="Cuenca",
            address="Autovía A-3 km 206",
            lat=39.5612,
            lon=-1.9124,
            max_power_kw=Decimal("150.0"),
            connector_type="CCS2",
            available_connectors=4,
            total_connectors=4,
            status="AVAILABLE",
            price_eur_kwh=Decimal("0.57"),
            price_source="cpo_curated",
            route_progress=Decimal("0.5800"),
            distance_from_origin_km=Decimal("206.0"),
            extra_km=Decimal("0.90"),
            extra_min=Decimal("2.5"),
        ),
        EvChargerCandidate(
            charger_id="DEMO-EV-ZUNDER-HONRUBIA",
            name="Zunder Estación Honrubia (A-3)",
            operator="Zunder",
            municipality="Honrubia",
            province="Cuenca",
            address="Autovía A-3 km 168",
            lat=39.6120,
            lon=-2.2815,
            max_power_kw=Decimal("180.0"),
            connector_type="CCS2",
            available_connectors=6,
            total_connectors=8,
            status="AVAILABLE",
            price_eur_kwh=Decimal("0.70"),
            price_source="cpo_curated",
            route_progress=Decimal("0.4700"),
            distance_from_origin_km=Decimal("167.0"),
            extra_km=Decimal("1.40"),
            extra_min=Decimal("3.0"),
        ),
        EvChargerCandidate(
            charger_id="DEMO-EV-WENEA-UTIEL",
            name="Wenea Utiel Rápido 50 kW (desvío pueblo)",
            operator="Wenea Services Spain, S.L.",
            municipality="Utiel",
            province="Valencia",
            address="Ctra. Nacional III, Utiel",
            lat=39.5670,
            lon=-1.2055,
            max_power_kw=Decimal("50.0"),
            connector_type="CCS2",
            available_connectors=2,
            total_connectors=2,
            status="AVAILABLE",
            price_eur_kwh=Decimal("0.49"),
            price_source="cpo_curated",
            route_progress=Decimal("0.7600"),
            distance_from_origin_km=Decimal("270.0"),
            extra_km=Decimal("4.20"),
            extra_min=Decimal("6.0"),
        ),
    ]
    return origin, dest, base_dist_km, base_dur_min, candidates


def _resolve_ev_endpoints(
    *,
    request: EvRouteRequest,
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


def _project_ev_chargers_on_corridor(
    *,
    chargers: Sequence[RawEvCharger],
    polyline: Sequence[tuple[float, float]],
    dist_km: Decimal,
    corridor_radius_m: int,
    apply_side_heuristic: bool = True,
) -> list[EvChargerCandidate]:
    """Proyecta cargadores DC sobre la polilínea de Valhalla y estima desvíos locales."""
    if not polyline:
        return []
    poly_list = list(polyline)
    cpo_catalog = load_ev_cpo_catalog()

    lats = [p[0] for p in poly_list]
    lons = [p[1] for p in poly_list]
    lat_pad = corridor_radius_m / 111_000.0 + 0.02
    lon_pad = corridor_radius_m / 70_000.0 + 0.02
    min_lat = min(lats) - lat_pad
    max_lat = max(lats) + lat_pad
    min_lon = min(lons) - lon_pad
    max_lon = max(lons) + lon_pad

    simplified = _downsample_polyline_indexed(poly_list, min_step_m=200.0)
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

    candidates: list[EvChargerCandidate] = []
    for raw in chargers:
        if raw.lat < min_lat or raw.lat > max_lat or raw.lon < min_lon or raw.lon > max_lon:
            continue
        best_idx_a = 0
        best_idx_b = max(0, len(poly_list) - 1)
        if not segments:
            dist_m = _haversine_m(raw.lat, raw.lon, simplified[0][1], simplified[0][2])
            progress = 0.0
        else:
            best_dist_sq = float("inf")
            best_proj_lat = simplified[0][1]
            best_proj_lon = simplified[0][2]
            best_progress = 0.0
            for (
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
            ) in segments:
                if denom == 0.0:
                    t = 0.0
                else:
                    t = (((raw.lon - a_lon) * cos_lat) * dx + (raw.lat - a_lat) * dy) / denom
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                proj_lat = a_lat + t * (b_lat - a_lat)
                proj_lon = a_lon + t * (b_lon - a_lon)
                dlat_m = (raw.lat - proj_lat) * 111_320.0
                dlon_m = (raw.lon - proj_lon) * 111_320.0 * cos_lat
                dist_sq = dlat_m * dlat_m + dlon_m * dlon_m
                if dist_sq < best_dist_sq:
                    best_dist_sq = dist_sq
                    best_proj_lat = proj_lat
                    best_proj_lon = proj_lon
                    best_progress = (seg_cum + t * seg_len) / total_len
                    best_idx_a = idx_a
                    best_idx_b = idx_b
            dist_m = _haversine_m(raw.lat, raw.lon, best_proj_lat, best_proj_lon)
            progress = best_progress

        if dist_m > corridor_radius_m:
            continue

        detour_km = Decimal(f"{2.0 * dist_m / 1000.0:.2f}")
        detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        prog_dec = Decimal(f"{progress:.4f}")
        dist_from_origin_km = (dist_km * prog_dec).quantize(Decimal("0.1"))
        if apply_side_heuristic and dist_m <= 300.0 and len(poly_list) >= 2:
            sub_poly = poly_list[max(0, best_idx_a - 2) : min(len(poly_list), best_idx_b + 3)]
            refined_dist_m, signed_m = _signed_offset_on_polyline(raw.lat, raw.lon, sub_poly)
            if _is_likely_opposite_carriageway(
                signed_m=signed_m,
                margen="",
                address=f"{raw.name} {raw.address}",
                dist_from_origin_km=dist_from_origin_km,
                total_dist_km=dist_km,
            ):
                detour_km += _OPPOSITE_CARRIAGEWAY_PENALTY_KM
                detour_min += _OPPOSITE_CARRIAGEWAY_PENALTY_MIN
            elif refined_dist_m < dist_m:
                detour_km = Decimal(f"{2.0 * refined_dist_m / 1000.0:.2f}")
                detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))

        if raw.price_eur_kwh is not None:
            price = raw.price_eur_kwh
            price_source = raw.price_source
        else:
            _, price = cpo_catalog.match_operator(raw.operator, raw.max_power_kw)
            price_source = "cpo_curated"

        candidates.append(
            EvChargerCandidate(
                charger_id=raw.charger_id,
                name=raw.name,
                operator=raw.operator,
                municipality=raw.municipality,
                province=raw.province,
                address=raw.address,
                lat=raw.lat,
                lon=raw.lon,
                max_power_kw=raw.max_power_kw,
                connector_type=raw.connector_type,
                available_connectors=raw.available_connectors,
                total_connectors=raw.total_connectors,
                status=raw.status,
                price_eur_kwh=price,
                price_source=price_source,
                route_progress=prog_dec,
                distance_from_origin_km=dist_from_origin_km,
                extra_km=detour_km,
                extra_min=detour_min,
            )
        )
    return _deduplicate_ev_candidates(candidates)


def _valhalla_route_with_ev_stops(
    origin: GeoPoint,
    stops: Sequence[EvChargerCandidate],
    dest: GeoPoint,
    waypoints: Sequence[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal]:
    """Ejecuta POST /route con 1..N paradas EV `break` y `preferred_side='same'`."""
    import httpx

    mid_locs: list[dict[str, object]] = []
    ordered_mids: list[tuple[float, dict[str, object]]] = []
    if waypoints:
        for idx, wp in enumerate(waypoints, start=1):
            prog = idx / (len(waypoints) + 1)
            ordered_mids.append((prog, {"lat": wp.lat, "lon": wp.lon}))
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
            raise FuelError("Parada EV no alcanzable por carretera en Valhalla.")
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
            raise FuelError("El desvío EV requiere ferry en Valhalla.")
        for leg in legs:
            if isinstance(leg, dict):
                leg_summary = leg.get("summary")
                if isinstance(leg_summary, dict) and leg_summary.get("has_ferry"):
                    raise FuelError("El desvío EV requiere ferry en Valhalla.")

        dist_km = Decimal(str(summary["length"])).quantize(Decimal("0.01"))
        dur_min = (Decimal(str(summary["time"])) / _SIXTY).quantize(Decimal("0.1"))
        return dist_km, dur_min
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, FuelError):
            raise
        raise FuelError(
            f"Error verificando desvío EV con Valhalla ({valhalla_base_url}): {exc}"
        ) from exc


def _valhalla_route_with_ev_stop(
    origin: GeoPoint,
    stop: EvChargerCandidate,
    dest: GeoPoint,
    waypoints: Sequence[GeoPoint],
    valhalla_base_url: str,
    client: httpx.Client,
    *,
    avoid_tolls: bool = False,
) -> tuple[Decimal, Decimal]:
    """Ejecuta POST /route con una parada EV `break` y `preferred_side='same'`."""
    return _valhalla_route_with_ev_stops(
        origin,
        (stop,),
        dest,
        waypoints,
        valhalla_base_url,
        client,
        avoid_tolls=avoid_tolls,
    )


def _verify_top_ev_candidates_with_valhalla(
    *,
    all_candidates: list[EvChargerCandidate],
    request: EvRouteRequest,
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
) -> tuple[list[EvChargerCandidate], int, bool, list[str]]:
    """Verifica desvíos reales EV en Valhalla con Branch-and-Bound exacto (máx. 5 paradas)."""
    import httpx

    pre_res = optimize_ev_route(
        origin=origin_pt,
        destination=dest_pt,
        base_distance_km=base_dist_km,
        base_duration_min=base_dur_min,
        bateria_kwh=request.bateria_kwh,
        consumo_ev_kwh_100km=request.consumo_ev_kwh_100km,
        potencia_max_dc_kw=request.potencia_max_dc_kw,
        candidates=all_candidates,
        soc_inicial_pct=request.soc_inicial_pct,
        margen_llegada_pct=request.margen_llegada_pct,
        valor_tiempo_eur_h=request.valor_tiempo_eur_h,
        max_stops=len(all_candidates),
    )
    if pre_res.stops_required == 0 or not pre_res.stops:
        return all_candidates, 0, False, []

    by_id = {c.charger_id: c for c in all_candidates}
    wp_part = "|wp:" + "|".join(f"{p.lat:.5f},{p.lon:.5f}" for p in wp_pts) if wp_pts else ""
    tolls_tag = "tolls=0" if request.avoid_tolls else "tolls=1"

    # Itinerario multi-parada (>=2): verificar paradas planificadas en una llamada Valhalla
    if pre_res.stops_required >= 2 and pre_res.planned_stops:
        planned_cands = [
            by_id[s.charger_id] for s in pre_res.planned_stops if s.charger_id in by_id
        ]
        if len(planned_cands) != len(pre_res.planned_stops):
            return all_candidates, 0, False, []
        multi_key = (
            f"ev_detour_multi:{safe_valhalla_url}:{tolls_tag}:"
            f"{origin_pt.lat:.5f},{origin_pt.lon:.5f}|"
            f"{','.join(c.charger_id for c in planned_cands)}|"
            f"{dest_pt.lat:.5f},{dest_pt.lon:.5f}{wp_part}"
        )
        cached_multi = db.get_cached_route(multi_key)
        if cached_multi is not None:
            tot_km, tot_min, _ = cached_multi
        else:
            owns_val = valhalla_http_client is None
            client = valhalla_http_client or httpx.Client(timeout=20.0)
            try:
                tot_km, tot_min = _valhalla_route_with_ev_stops(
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
        updated_multi: list[EvChargerCandidate] = []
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

    all_feasible = [by_id[s.charger_id] for s in pre_res.stops if s.charger_id in by_id]
    if not all_feasible:
        return all_candidates, 0, False, []

    # Cota inferior estricta (0 km de desvío y factor de curva máximo de la banda 0-60%: 0,85):
    base_trip_kwh = (base_dist_km / _HUNDRED) * request.consumo_ev_kwh_100km
    initial_kwh = request.bateria_kwh * (request.soc_inicial_pct / _HUNDRED)
    dest_min_kwh = request.bateria_kwh * (request.margen_llegada_pct / _HUNDRED)
    min_added_kwh = max(Decimal("0.00"), base_trip_kwh + dest_min_kwh - initial_kwh)
    lb_by_id: dict[str, Decimal] = {}
    for cand in all_feasible:
        eff_max_kw = min(cand.max_power_kw, request.potencia_max_dc_kw) * DC_CURVE_FACTOR_0_TO_60
        min_charge_min = (min_added_kwh / eff_max_kw) * _SIXTY
        lb_cost = round_eur(min_added_kwh * cand.price_eur_kwh) + round_eur(
            (min_charge_min / _SIXTY) * request.valor_tiempo_eur_h
        )
        lb_by_id[cand.charger_id] = lb_cost
    verified: list[EvChargerCandidate] = []
    best_verified_net_cost: Decimal | None = None
    proved_optimal = False
    verify_warnings: list[str] = []
    live_calls = 0
    rate_limited = False
    had_partial_error = False

    owns_val = valhalla_http_client is None
    client = valhalla_http_client or httpx.Client(timeout=20.0)
    try:
        for idx, cand in enumerate(all_feasible[:max_calls]):
            detour_key = (
                f"ev_detour:{safe_valhalla_url}:{tolls_tag}:"
                f"{origin_pt.lat:.5f},{origin_pt.lon:.5f}|"
                f"{cand.charger_id}|"
                f"{dest_pt.lat:.5f},{dest_pt.lon:.5f}{wp_part}"
            )
            cached = db.get_cached_route(detour_key)
            if cached is not None:
                tot_km, tot_min, _ = cached
            else:
                if is_public_fossgis and valhalla_http_client is None and live_calls > 0:
                    time.sleep(_PUBLIC_VALHALLA_DETOUR_SPACING_S)
                try:
                    tot_km, tot_min = _valhalla_route_with_ev_stop(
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

            # Comprobar si sigue siendo alcanzable y calcular su coste neto real
            try:
                single_res = optimize_ev_route(
                    origin=origin_pt,
                    destination=dest_pt,
                    base_distance_km=base_dist_km,
                    base_duration_min=base_dur_min,
                    bateria_kwh=request.bateria_kwh,
                    consumo_ev_kwh_100km=request.consumo_ev_kwh_100km,
                    potencia_max_dc_kw=request.potencia_max_dc_kw,
                    candidates=[updated],
                    soc_inicial_pct=request.soc_inicial_pct,
                    margen_llegada_pct=request.margen_llegada_pct,
                    valor_tiempo_eur_h=request.valor_tiempo_eur_h,
                    max_stops=1,
                )
            except EvRouteError:
                had_partial_error = True
                continue

            verified.append(updated)
            if single_res.best_stop is not None:
                net_cost = single_res.best_stop.net_cost_eur
                if best_verified_net_cost is None or net_cost < best_verified_net_cost:
                    best_verified_net_cost = net_cost

            remaining = all_feasible[idx + 1 :]
            if (
                best_verified_net_cost is not None
                and not had_partial_error
                and (
                    not remaining
                    or min(lb_by_id[r.charger_id] for r in remaining) >= best_verified_net_cost
                )
            ):
                proved_optimal = True
                break
    finally:
        if owns_val:
            client.close()

    if not verified:
        verify_warnings.append(
            "No se pudo verificar el desvío real EV en Valhalla (límite o error temporal); "
            "mostrando estimación local."
        )
        return all_candidates, 0, False, verify_warnings

    if rate_limited:
        proved_optimal = False
        verify_warnings.append(
            f"Valhalla limitó temporalmente (HTTP 429) tras verificar {len(verified)} cargador(es)."
        )
    elif had_partial_error:
        proved_optimal = False
        verify_warnings.append(
            "Algún cargador candidato no pudo verificarse o dejó de ser alcanzable en Valhalla "
            "y se excluyó del Top verificado."
        )
    return verified, len(verified), proved_optimal, verify_warnings


def _persist_recent_ev_analysis(
    db: LocalDatabase,
    result: EvRouteOptimizationResult,
) -> None:
    """Persiste un resumen compacto cero-PII en `recent_analyses` (vertical `ruta`)."""
    orig_lbl = sanitize_maps_location_label(result.origin.label, fallback="Origen")
    dest_lbl = sanitize_maps_location_label(result.destination.label, fallback="Destino")
    comp = result.combustion_comparison
    summary_label = (
        f"EV {orig_lbl} -> {dest_lbl} ({result.stops_required} parada(s), "
        f"ahorro vs combustión {comp.ev_savings_eur:+.2f} EUR/viaje)"
    )
    payload = {
        "mode": "ev",
        "base_distance_km": str(result.base_distance_km),
        "stops_required": result.stops_required,
        "planned_stops_count": len(result.planned_stops),
        "total_net_cost_eur": str(result.total_net_cost_eur),
        "best_operator": result.best_stop.operator if result.best_stop is not None else None,
        "best_net_cost_eur": (
            str(result.best_stop.net_cost_eur) if result.best_stop is not None else None
        ),
        "ev_total_trip_cost_eur": str(comp.ev_total_trip_cost_eur),
        "combustion_total_trip_cost_eur": str(comp.combustion_total_trip_cost_eur),
        "ev_savings_eur": str(comp.ev_savings_eur),
        "ev_savings_pct": str(comp.ev_savings_pct),
        "savings_basis": "per_trip_ev_vs_combustion",
    }
    db.save_recent_analysis(
        "ruta",
        source=result.source,
        degraded_mode=result.degraded_mode,
        estimated_annual_savings_eur=comp.ev_savings_eur,
        summary_label=summary_label,
        payload_json=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
    )


def run_ev_route_optimization(
    *,
    demo: bool = False,
    origin: str | None = None,
    destination: str | None = None,
    waypoints: list[str] | None = None,
    maps_url: str | None = None,
    bateria_kwh: Decimal | None = None,
    consumo_ev_kwh_100km: Decimal | None = None,
    potencia_max_dc_kw: Decimal | None = None,
    soc_inicial_pct: Decimal = _DEFAULT_EV_SOC_INICIAL_PCT,
    margen_llegada_pct: int | None = None,
    valor_tiempo_eur_h: Decimal = Decimal("0.00"),
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    include_qr: bool = True,
    offline: bool = False,
    use_profile: bool = True,
    verify_detour: bool = False,
    db: LocalDatabase | None = None,
    chargers_client: EvChargersClient | None = None,
    valhalla_url: str | None = None,
    valhalla_http_client: httpx.Client | None = None,
    geocoder_url: str | None = None,
    geocoder_http_client: httpx.Client | None = None,
    expand_http_client: httpx.Client | None = None,
) -> EvRouteOptimizationBundle:
    """Optimiza ruta EV (0 o 1 parada DC) con precedencia CLI > perfil SQLite > fábrica."""
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_core.profile import factory_profile_snapshot

    cpo_catalog = load_ev_cpo_catalog()
    if use_profile and not demo:
        profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    else:
        profile_snap = factory_profile_snapshot()
    prof = profile_snap.profile

    extra_assumptions: list[str] = []

    if demo:
        demo_origin, demo_dest, demo_dist, demo_dur, demo_cands = _build_demo_ev_scenario()
        eff_bateria = bateria_kwh if bateria_kwh is not None else _DEMO_EV_BATERIA_KWH
        eff_consumo = (
            consumo_ev_kwh_100km
            if consumo_ev_kwh_100km is not None
            else _DEFAULT_EV_CONSUMO_KWH_100KM
        )
        eff_potencia = (
            potencia_max_dc_kw if potencia_max_dc_kw is not None else _DEFAULT_EV_POTENCIA_DC_KW
        )
        eff_margen = Decimal(str(margen_llegada_pct if margen_llegada_pct is not None else 15))
        result = optimize_ev_route(
            origin=demo_origin,
            destination=demo_dest,
            base_distance_km=demo_dist,
            base_duration_min=demo_dur,
            bateria_kwh=eff_bateria,
            consumo_ev_kwh_100km=eff_consumo,
            potencia_max_dc_kw=eff_potencia,
            candidates=demo_cands,
            soc_inicial_pct=soc_inicial_pct,
            margen_llegada_pct=eff_margen,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            round_trip=round_trip,
            avoid_tolls=bool(avoid_tolls),
            home_electricity_price_eur_kwh=cpo_catalog.default_home_electricity_eur_kwh,
            combustion_fuel_type=cpo_catalog.default_combustion_fuel_type,
            combustion_consumption_l_100km=prof.consumo_l_100km,
            combustion_price_eur_l=cpo_catalog.default_combustion_price_eur_l,
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            source="demo_ev (offline)",
            degraded_mode=False,
            extra_assumptions=[
                "Escenario EV --demo 100% offline (Madrid -> Valencia, A-3) con cargadores DC "
                "REVE/CPO reales de referencia.",
            ],
        )
        assert_no_pii(result.model_dump_json(), context="ev route --demo output")
        qr_text = (
            render_qr_unicode(result.best_stop.google_maps_url)
            if (include_qr and result.best_stop is not None)
            else None
        )
        return EvRouteOptimizationBundle(
            result=result,
            scenario_label="Demo EV: Madrid → Valencia (A-3)",
            all_candidates=demo_cands,
            qr_unicode=qr_text,
        )

    # Resolución estricta CLI > perfil SQLite > fábrica
    resolved_bateria = bateria_kwh if bateria_kwh is not None else prof.bateria_kwh
    if resolved_bateria is None:
        raise EvRouteError(
            "Falta la capacidad útil de batería (--bateria-kwh) "
            "y no está configurada en tu perfil.",
            code="MISSING_EV_BATTERY",
            hint=(
                "Pasa '--bateria-kwh 60' o guárdala una sola vez con "
                "'peseta perfil configurar --bateria-kwh 60 --consumo-ev 17 --potencia-dc 150'."
            ),
        )

    if consumo_ev_kwh_100km is not None:
        resolved_consumo = consumo_ev_kwh_100km
    elif prof.consumo_ev_kwh_100km is not None:
        resolved_consumo = prof.consumo_ev_kwh_100km
    else:
        resolved_consumo = _DEFAULT_EV_CONSUMO_KWH_100KM
        extra_assumptions.append(
            f"Consumo EV de fábrica aplicado ({resolved_consumo:.1f} kWh/100km); "
            "ajusta con --consumo-ev o 'peseta perfil configurar --consumo-ev'."
        )

    if potencia_max_dc_kw is not None:
        resolved_potencia = potencia_max_dc_kw
    elif prof.potencia_max_dc_kw is not None:
        resolved_potencia = prof.potencia_max_dc_kw
    else:
        resolved_potencia = _DEFAULT_EV_POTENCIA_DC_KW
        extra_assumptions.append(
            f"Potencia máxima DC de fábrica aplicada ({resolved_potencia:.0f} kW); "
            "ajusta con --potencia-dc o 'peseta perfil configurar --potencia-dc'."
        )

    resolved_margen = Decimal(
        str(margen_llegada_pct if margen_llegada_pct is not None else prof.margen_llegada_pct)
    )

    if waypoints and len(waypoints) > 3:
        raise EvRouteError(
            "Máximo 3 paradas intermedias (--pasando-por).",
            code="INVALID_EV_PARAMS",
        )
    if offline:
        for maybe_url in (maps_url, origin, destination, *(waypoints or ())):
            if maybe_url and looks_like_maps_url(maybe_url):
                validate_maps_url_security(maybe_url, allow_shorteners=True, allow_consent=True)
        origin_ep = _ResolvedEndpoint(query=origin or "", coords=None)
        dest_ep = _ResolvedEndpoint(query=destination or "", coords=None)
        wp_eps = [_ResolvedEndpoint(query=w, coords=None) for w in (waypoints or [])]
        url_avoid_tolls: bool | None = None
        maps_assumptions: list[str] = []
        maps_warnings: list[str] = []
    else:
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
    extra_assumptions.extend(maps_assumptions)

    if avoid_tolls is not None:
        resolved_avoid_tolls = avoid_tolls
    elif url_avoid_tolls is True:
        resolved_avoid_tolls = True
        extra_assumptions.append("Evitación de peajes heredada del enlace de Maps.")
    else:
        resolved_avoid_tolls = prof.evitar_peajes if use_profile else False

    try:
        request = EvRouteRequest(
            origin=origin_ep.query if origin_ep.query else origin,
            destination=dest_ep.query if dest_ep.query else destination,
            waypoints=[wp.query for wp in wp_eps],
            maps_url=None if origin_ep.query and dest_ep.query else maps_url,
            bateria_kwh=resolved_bateria,
            consumo_ev_kwh_100km=resolved_consumo,
            potencia_max_dc_kw=resolved_potencia,
            soc_inicial_pct=soc_inicial_pct,
            margen_llegada_pct=resolved_margen,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            round_trip=round_trip,
            avoid_tolls=resolved_avoid_tolls,
        )
    except ValueError as exc:
        raise EvRouteError(str(exc), code="INVALID_EV_PARAMS") from exc

    import httpx

    from peseta_cli.storage.db import LocalDatabase

    raw_valhalla = (
        valhalla_url
        if valhalla_url is not None
        else os.environ.get("PESETA_VALHALLA_URL", _PUBLIC_VALHALLA_BASE)
    )
    cleaned_valhalla = raw_valhalla.strip()
    if not cleaned_valhalla or cleaned_valhalla.lower() in _VALHALLA_DISABLED_VALUES:
        raise EvRouteError(
            "No hay motor de rutas Valhalla activo. Retira PESETA_VALHALLA_URL=off "
            "o ejecuta 'peseta ruta --ev --demo'.",
            code="VALHALLA_DISABLED",
        )
    safe_valhalla_url = _validate_http_base_url(cleaned_valhalla, "PESETA_VALHALLA_URL")
    effective_geocoder = (
        geocoder_url
        if geocoder_url is not None
        else os.environ.get("PESETA_GEOCODER_URL", _PUBLIC_GEOCODER_BASE)
    ).strip() or _PUBLIC_GEOCODER_BASE
    safe_geocoder_url = _validate_http_base_url(effective_geocoder, "PESETA_GEOCODER_URL")

    warnings: list[str] = list(maps_warnings)
    if offline and not (origin_ep.query and dest_ep.query):
        origin_str, dest_str, waypoints_str = _resolve_ev_endpoints(
            request=request,
            expand_http_client=expand_http_client,
            initial_warnings=warnings,
        )
        origin_ep = _ResolvedEndpoint(query=origin_str, coords=None)
        dest_ep = _ResolvedEndpoint(query=dest_str, coords=None)
        wp_eps = [_ResolvedEndpoint(query=w, coords=None) for w in waypoints_str]

    database = db or LocalDatabase()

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
            cached_pt = database.get_cached_geocode(cleaned_q)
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
        if offline:
            raise EvRouteError(
                f"No hay coordenadas en caché local para {uncached_eps[0].query.strip()!r} "
                "en modo --offline.",
                code="OFFLINE_NO_CACHE",
                hint="Usa coordenadas 'lat,lon', ejecuta una vez con red o prueba '--demo'.",
            )
        owns_geo = geocoder_http_client is None
        if owns_geo and len(uncached_eps) > 1:

            def _fetch_one(
                ep_item: _ResolvedEndpoint,
            ) -> tuple[_ResolvedEndpoint, GeoPoint, bool, str | None]:
                with httpx.Client(timeout=15.0) as worker_client:
                    try:
                        pt, is_offline, g_warn = _geocode_with_offline_fallback(
                            ep_item.query.strip(), safe_geocoder_url, worker_client
                        )
                    except FuelError as exc:
                        raise EvRouteError(str(exc), code="GEOCODE_FAILED") from exc
                    return ep_item, pt, is_offline, g_warn

            with ThreadPoolExecutor(max_workers=min(4, len(uncached_eps))) as pool:
                for ep_item, pt, is_offline, g_warn in pool.map(_fetch_one, uncached_eps):
                    if g_warn is not None:
                        warnings.append(g_warn)
                    raw_q = ep_item.query.strip()
                    safe_pt = (
                        GeoPoint(lat=pt.lat, lon=pt.lon, label=ep_item.safe_label)
                        if ep_item.safe_label
                        else pt
                    )
                    resolved_pts[raw_q] = safe_pt
                    if not ep_item.skip_geocode_cache and not is_offline:
                        database.save_geocode_cache(raw_q, pt)
        else:
            geo_client = geocoder_http_client or httpx.Client(timeout=15.0)
            try:
                for ep_item in uncached_eps:
                    raw_q = ep_item.query.strip()
                    try:
                        pt, is_offline, g_warn = _geocode_with_offline_fallback(
                            raw_q, safe_geocoder_url, geo_client
                        )
                    except FuelError as exc:
                        raise EvRouteError(str(exc), code="GEOCODE_FAILED") from exc
                    if g_warn is not None:
                        warnings.append(g_warn)
                    safe_pt = (
                        GeoPoint(lat=pt.lat, lon=pt.lon, label=ep_item.safe_label)
                        if ep_item.safe_label
                        else pt
                    )
                    resolved_pts[raw_q] = safe_pt
                    if not ep_item.skip_geocode_cache and not is_offline:
                        database.save_geocode_cache(raw_q, pt)
            finally:
                if owns_geo:
                    geo_client.close()

    origin_pt = resolved_pts[origin_ep.query.strip()]
    dest_pt = resolved_pts[dest_ep.query.strip()]
    wp_pts = [resolved_pts[wp.query.strip()] for wp in wp_eps]
    all_pts = [origin_pt, *wp_pts, dest_pt]

    tolls_tag = "tolls=0" if request.avoid_tolls else "tolls=1"
    coords_key = "|".join(f"{p.lat:.5f},{p.lon:.5f}" for p in all_pts)
    route_key = f"valhalla:{safe_valhalla_url}:{tolls_tag}:{coords_key}"
    cached_route = database.get_cached_route_with_meta(route_key)
    if cached_route is None and offline and not request.avoid_tolls:
        cached_route = database.get_cached_route_with_meta(
            f"valhalla:{safe_valhalla_url}:{coords_key}"
        )
    used_geodesic_fallback = False
    valhalla_error_summary: str | None = None
    if cached_route is not None:
        dist_km = cached_route.dist_km
        dur_min = cached_route.dur_min
        polyline = cached_route.polyline
        has_toll = cached_route.has_toll
        toll_km = cached_route.toll_km
        toll_roads = list(cached_route.toll_roads)
    else:
        if offline:
            raise EvRouteError(
                "No hay geometría de ruta en caché local para este trayecto en modo --offline.",
                code="OFFLINE_NO_CACHE",
                hint="Ejecuta una vez con conexión o prueba 'peseta ruta --ev --demo'.",
            )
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
            database.save_route_cache(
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
            try:
                dist_km, dur_min, polyline = _build_geodesic_fallback_route(all_pts)
            except FuelError as geo_exc:
                raise EvRouteError(str(geo_exc), code="UNREACHABLE_ROUTE") from geo_exc
            has_toll = None
            toll_km = None
            toll_roads = []
        finally:
            if owns_val:
                val_client.close()

    is_public_fossgis = (
        not used_geodesic_fallback and "valhalla1.openstreetmap.de" in safe_valhalla_url.lower()
    )
    if used_geodesic_fallback:
        osm_attribution = (
            "Distancia y duración estimadas geodésicamente (factor carretera 1,22x) al no "
            "poder contactar Valhalla."
        )
        warnings.append(
            f"Valhalla no disponible ({valhalla_error_summary}); ruta EV estimada por corredor "
            "geodésico (1,22x) sin cálculo exacto de peajes."
        )
    else:
        osm_attribution = (
            "Datos de ruta © OpenStreetMap contributors vía Valhalla "
            "(servidor comunitario FOSSGIS valhalla1.openstreetmap.de)."
            if is_public_fossgis
            else "Datos de ruta © OpenStreetMap contributors vía Valhalla."
        )
    extra_assumptions.append(osm_attribution)

    # Comprobar si llega con 0 paradas antes de consultar red de cargadores
    eff_dist_km = (dist_km * Decimal("2")).quantize(Decimal("0.01")) if round_trip else dist_km
    eff_dur_min = (dur_min * Decimal("2")).quantize(Decimal("0.1")) if round_trip else dur_min
    eff_toll_km = (
        (toll_km * Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if (round_trip and toll_km is not None)
        else toll_km
    )
    base_trip_kwh = (eff_dist_km / _HUNDRED) * request.consumo_ev_kwh_100km
    initial_kwh = request.bateria_kwh * (request.soc_inicial_pct / _HUNDRED)
    arrival_soc_no_stop = (
        ((initial_kwh - base_trip_kwh) / request.bateria_kwh) * _HUNDRED
    ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    from peseta_cli.services.fuel import _compute_via_progresses

    wp_progs = _compute_via_progresses(wp_pts, polyline)
    if arrival_soc_no_stop >= request.margen_llegada_pct:
        source_engine = (
            "geodesic_fallback"
            if used_geodesic_fallback
            else ("valhalla_public" if is_public_fossgis else "valhalla")
        )
        result = optimize_ev_route(
            origin=origin_pt,
            destination=dest_pt,
            base_distance_km=eff_dist_km,
            base_duration_min=eff_dur_min,
            bateria_kwh=request.bateria_kwh,
            consumo_ev_kwh_100km=request.consumo_ev_kwh_100km,
            potencia_max_dc_kw=request.potencia_max_dc_kw,
            candidates=[],
            soc_inicial_pct=request.soc_inicial_pct,
            margen_llegada_pct=request.margen_llegada_pct,
            valor_tiempo_eur_h=request.valor_tiempo_eur_h,
            round_trip=round_trip,
            round_trip_turnaround=dest_pt if round_trip else None,
            avoid_tolls=request.avoid_tolls,
            has_toll=has_toll,
            toll_km=eff_toll_km,
            toll_roads=toll_roads,
            via_points=wp_pts,
            via_progresses=wp_progs,
            home_electricity_price_eur_kwh=cpo_catalog.default_home_electricity_eur_kwh,
            combustion_fuel_type=prof.carburante,
            combustion_consumption_l_100km=prof.consumo_l_100km,
            combustion_price_eur_l=cpo_catalog.default_combustion_price_eur_l,
            data_freshness=datetime.now(UTC),
            source=f"local:{source_engine}+no_stop_needed",
            degraded_mode=used_geodesic_fallback,
            extra_assumptions=extra_assumptions,
            extra_warnings=warnings,
        )
        assert_no_pii(result.model_dump_json(), context="ev route 0-stop output")
        _persist_recent_ev_analysis(database, result)
        orig_lbl = result.origin.label or "Origen"
        dest_lbl = result.destination.label or "Destino"
        return EvRouteOptimizationBundle(
            result=result,
            scenario_label=(
                f"EV: {orig_lbl} ↔ {dest_lbl} (ida y vuelta)"
                if round_trip
                else f"EV: {orig_lbl} → {dest_lbl}"
            ),
            all_candidates=[],
            qr_unicode=None,
        )

    ev_client = chargers_client or EvChargersClient(db=database)
    try:
        chargers_res = ev_client.fetch_chargers_for_corridor(
            polyline,
            corridor_radius_m=request.corridor_radius_m,
            min_power_kw=50,
            offline=offline,
        )
    except EvRouteError as exc:
        if exc.code != "EV_CHARGERS_UNAVAILABLE":
            raise
        chargers_res = EvChargersFetchResult(
            chargers=[],
            source="unavailable",
            degraded_mode=True,
            warnings=[str(exc)],
        )
    warnings.extend(chargers_res.warnings)

    if round_trip:
        out_cands = _project_ev_chargers_on_corridor(
            chargers=chargers_res.chargers,
            polyline=polyline,
            dist_km=dist_km,
            corridor_radius_m=request.corridor_radius_m,
            apply_side_heuristic=True,
        )
        ret_cands = _project_ev_chargers_on_corridor(
            chargers=chargers_res.chargers,
            polyline=list(reversed(polyline)),
            dist_km=dist_km,
            corridor_radius_m=request.corridor_radius_m,
            apply_side_heuristic=True,
        )
        candidates = [
            c.model_copy(
                update={
                    "charger_id": f"{c.charger_id}@ida",
                    "route_progress": (c.route_progress / Decimal("2")).quantize(Decimal("0.0001")),
                    "leg_direction": "outbound",
                }
            )
            for c in out_cands
        ] + [
            c.model_copy(
                update={
                    "charger_id": f"{c.charger_id}@vuelta",
                    "distance_from_origin_km": (dist_km + c.distance_from_origin_km).quantize(
                        Decimal("0.1")
                    ),
                    "route_progress": ((Decimal("1") + c.route_progress) / Decimal("2")).quantize(
                        Decimal("0.0001")
                    ),
                    "leg_direction": "return",
                }
            )
            for c in ret_cands
        ]
        extra_assumptions.append(
            "Ruta EV ida y vuelta (A -> B -> A): sentido lateral invertido en el regreso."
        )
    else:
        candidates = _project_ev_chargers_on_corridor(
            chargers=chargers_res.chargers,
            polyline=polyline,
            dist_km=dist_km,
            corridor_radius_m=request.corridor_radius_m,
            apply_side_heuristic=True,
        )

    eval_candidates = candidates
    verified_count = 0
    proved_optimal = False
    verify_warnings: list[str] = []
    if verify_detour and candidates and not round_trip:
        (
            eval_candidates,
            verified_count,
            proved_optimal,
            verify_warnings,
        ) = _verify_top_ev_candidates_with_valhalla(
            all_candidates=candidates,
            request=request,
            origin_pt=origin_pt,
            dest_pt=dest_pt,
            wp_pts=wp_pts,
            base_dist_km=dist_km,
            base_dur_min=dur_min,
            safe_valhalla_url=safe_valhalla_url,
            is_public_fossgis=is_public_fossgis,
            db=database,
            valhalla_http_client=valhalla_http_client,
        )

    if verified_count > 0 and not verify_warnings and proved_optimal:
        extra_assumptions.append(
            f"Desvío real y sentido de calzada verificados en Valhalla "
            f"(Branch-and-Bound EV, {verified_count} cargador(es), óptimo global demostrado, "
            f"preferred_side=same)."
        )
    elif verified_count > 0:
        extra_assumptions.append(
            f"Desvío real y sentido de calzada verificados en Valhalla "
            f"(Branch-and-Bound EV, {verified_count} cargador(es), preferred_side=same)."
        )
    else:
        extra_assumptions.append(
            "Desvío estimado localmente (2x distancia al corredor + heurística de sentido "
            "en vías rápidas divididas)."
        )
        if not verify_detour:
            warnings.append(
                "Sentido de calzada estimado localmente; usa --verificar-desvio para comprobar "
                "el desvío real en Valhalla (parada temprana, máx. 5)."
            )

    warnings.extend(verify_warnings)
    source_engine = (
        "geodesic_fallback"
        if used_geodesic_fallback
        else ("valhalla_public" if is_public_fossgis else "valhalla")
    )
    if not chargers_res.chargers:
        home_price = cpo_catalog.default_home_electricity_eur_kwh
        comb_price = cpo_catalog.default_combustion_price_eur_l
        ev_cost = round_eur(base_trip_kwh * home_price)
        ev_cost_100 = round_eur(request.consumo_ev_kwh_100km * home_price)
        comb_liters = ((eff_dist_km / _HUNDRED) * prof.consumo_l_100km).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        comb_cost = round_eur(comb_liters * comb_price)
        comb_cost_100 = round_eur(prof.consumo_l_100km * comb_price)
        ev_sav = round_eur(comb_cost - ev_cost)
        ev_sav_pct = (
            ((ev_sav / comb_cost) * _HUNDRED).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            if comb_cost > Decimal("0")
            else Decimal("0.0")
        )
        warnings.append(
            "No hay red de cargadores DC accesible (REVE/OSM no disponibles y sin caché local); "
            "se devuelve la estimación de energía sin inventar paradas ni precios DC."
        )
        result = EvRouteOptimizationResult(
            origin=origin_pt,
            destination=dest_pt,
            via_points=wp_pts,
            base_distance_km=eff_dist_km,
            base_duration_min=eff_dur_min,
            bateria_kwh=request.bateria_kwh,
            consumo_ev_kwh_100km=request.consumo_ev_kwh_100km,
            potencia_max_dc_kw=request.potencia_max_dc_kw,
            soc_inicial_pct=request.soc_inicial_pct,
            margen_llegada_pct=request.margen_llegada_pct,
            valor_tiempo_eur_h=request.valor_tiempo_eur_h,
            round_trip=round_trip,
            avoid_tolls=request.avoid_tolls,
            has_toll=has_toll,
            toll_km=eff_toll_km,
            toll_roads=toll_roads,
            stops_required=0,
            arrival_soc_without_stop_pct=arrival_soc_no_stop,
            total_trip_duration_min=eff_dur_min,
            candidate_count=0,
            best_stop=None,
            stops=[],
            planned_stops=[],
            final_destination_soc_pct=arrival_soc_no_stop,
            total_energy_added_kwh=Decimal("0.00"),
            total_charging_min=Decimal("0.0"),
            total_detour_km=Decimal("0.00"),
            total_detour_min=Decimal("0.0"),
            total_charge_cost_eur=Decimal("0.00"),
            total_net_cost_eur=Decimal("0.00"),
            combustion_comparison=EvVsCombustionComparison(
                ev_trip_energy_kwh=base_trip_kwh.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                ev_home_energy_kwh=base_trip_kwh.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                ev_home_price_eur_kwh=home_price,
                ev_home_cost_eur=ev_cost,
                ev_fast_charge_kwh=Decimal("0.00"),
                ev_fast_charge_cost_eur=Decimal("0.00"),
                ev_total_trip_cost_eur=ev_cost,
                ev_cost_per_100km_eur=ev_cost_100,
                combustion_fuel_type=prof.carburante,
                combustion_consumption_l_100km=prof.consumo_l_100km,
                combustion_price_eur_l=comb_price,
                combustion_total_liters=comb_liters,
                combustion_total_trip_cost_eur=comb_cost,
                combustion_cost_per_100km_eur=comb_cost_100,
                ev_savings_eur=ev_sav,
                ev_savings_pct=ev_sav_pct,
            ),
            data_freshness=chargers_res.data_freshness,
            source=f"local:{source_engine}+chargers_unavailable",
            degraded_mode=True,
            assumptions=extra_assumptions,
            warnings=warnings,
        )
        assert_no_pii(result.model_dump_json(), context="ev route degraded output")
        _persist_recent_ev_analysis(database, result)
        orig_lbl = result.origin.label or "Origen"
        dest_lbl = result.destination.label or "Destino"
        return EvRouteOptimizationBundle(
            result=result,
            scenario_label=(
                f"EV: {orig_lbl} ↔ {dest_lbl} (ida y vuelta, degradado)"
                if round_trip
                else f"EV: {orig_lbl} → {dest_lbl} (degradado)"
            ),
            all_candidates=[],
            qr_unicode=None,
        )

    result = optimize_ev_route(
        origin=origin_pt,
        destination=dest_pt,
        base_distance_km=eff_dist_km,
        base_duration_min=eff_dur_min,
        bateria_kwh=request.bateria_kwh,
        consumo_ev_kwh_100km=request.consumo_ev_kwh_100km,
        potencia_max_dc_kw=request.potencia_max_dc_kw,
        candidates=eval_candidates,
        soc_inicial_pct=request.soc_inicial_pct,
        margen_llegada_pct=request.margen_llegada_pct,
        valor_tiempo_eur_h=request.valor_tiempo_eur_h,
        round_trip=round_trip,
        round_trip_turnaround=dest_pt if round_trip else None,
        avoid_tolls=request.avoid_tolls,
        has_toll=has_toll,
        toll_km=eff_toll_km,
        toll_roads=toll_roads,
        via_points=wp_pts,
        via_progresses=wp_progs,
        home_electricity_price_eur_kwh=cpo_catalog.default_home_electricity_eur_kwh,
        combustion_fuel_type=prof.carburante,
        combustion_consumption_l_100km=prof.consumo_l_100km,
        combustion_price_eur_l=cpo_catalog.default_combustion_price_eur_l,
        data_freshness=chargers_res.data_freshness,
        source=f"local:{source_engine}+{chargers_res.source}",
        degraded_mode=chargers_res.degraded_mode or used_geodesic_fallback,
        extra_assumptions=extra_assumptions,
        extra_warnings=warnings,
    )
    assert_no_pii(result.model_dump_json(), context="ev route output")
    _persist_recent_ev_analysis(database, result)

    qr_target_url = result.google_maps_itinerary_url or (
        result.best_stop.google_maps_url if result.best_stop is not None else None
    )
    qr_text = render_qr_unicode(qr_target_url) if (include_qr and qr_target_url) else None
    orig_lbl = result.origin.label or "Origen"
    dest_lbl = result.destination.label or "Destino"
    return EvRouteOptimizationBundle(
        result=result,
        scenario_label=(
            f"EV: {orig_lbl} ↔ {dest_lbl} (ida y vuelta)"
            if round_trip
            else f"EV: {orig_lbl} → {dest_lbl}"
        ),
        all_candidates=candidates,
        qr_unicode=qr_text,
    )


__all__ = [
    "EvRouteOptimizationBundle",
    "run_ev_route_optimization",
]
