"""Orquestador de doble pasada real PostGIS + Valhalla para carburantes en ruta."""

import asyncio
from decimal import Decimal
from urllib.parse import urljoin

import httpx

from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel.maps import ParsedMapRoute, parse_maps_url
from peseta_core.fuel.models import (
    FuelError,
    FuelRouteOptimizationResult,
    FuelRouteRequest,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
)
from peseta_core.fuel.optimizer import optimize_fuel_stops
from peseta_core.maps_url import (
    is_allowed_maps_host,
    is_consent_maps_host,
    validate_maps_url_security,
)
from peseta_server.db.repository import CorridorStation, ServerRepository
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaClient, ValhallaMatrixEntry

_RANGE_MARGIN = Decimal("0.90")
_MAX_MATRIX_STATION_KM = Decimal("350")


class FuelRouteOrchestrator:
    """Coordina geocodificación, corredor PostGIS y doble pasada en Valhalla."""

    def __init__(
        self,
        *,
        repo: ServerRepository,
        valhalla: ValhallaClient,
        geocoder: GeocoderService,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.repo = repo
        self.valhalla = valhalla
        self.geocoder = geocoder
        self._http_client = http_client

    async def _resolve_maps_url(self, raw_url: str) -> ParsedMapRoute:
        """Sigue redirects HTTP (HEAD + fallback stream GET) validando anti-SSRF en cada salto."""
        from urllib.parse import parse_qs

        from peseta_core.fuel.maps_url import unwrap_google_consent_url

        parsed = validate_maps_url_security(raw_url, allow_shorteners=True, allow_consent=True)
        host = (parsed.hostname or "").lower().rstrip(".")
        current_url = raw_url.strip()

        def _maybe_unwrap(candidate: str) -> tuple[str, bool]:
            cand_parsed = validate_maps_url_security(
                candidate, allow_shorteners=True, allow_consent=True
            )
            cand_host = (cand_parsed.hostname or "").lower().rstrip(".")
            if not is_consent_maps_host(cand_host):
                return candidate, False
            params = parse_qs(cand_parsed.query, keep_blank_values=True)
            if not (params.get("continue") or [""])[0].strip():
                return candidate, False
            return unwrap_google_consent_url(candidate, max_depth=3)

        if is_consent_maps_host(host):
            current_url, did_unwrap = _maybe_unwrap(current_url)
            if did_unwrap:
                parsed = validate_maps_url_security(
                    current_url, allow_shorteners=True, allow_consent=True
                )
                host = (parsed.hostname or "").lower().rstrip(".")

        if not (is_allowed_maps_host(host) or is_consent_maps_host(host)):
            owns_client = self._http_client is None
            client = self._http_client or httpx.AsyncClient(timeout=8.0)
            try:
                for _ in range(5):
                    resp = await client.head(current_url, follow_redirects=False)
                    if resp.status_code in {403, 405, 501}:
                        async with client.stream(
                            "GET", current_url, follow_redirects=False
                        ) as get_resp:
                            is_redir = get_resp.is_redirect
                            raw_loc = (
                                str(get_resp.headers["location"]).strip()
                                if "location" in get_resp.headers
                                else ""
                            )
                    else:
                        is_redir = resp.is_redirect
                        raw_loc = (
                            str(resp.headers["location"]).strip()
                            if "location" in resp.headers
                            else ""
                        )
                    if not (is_redir and raw_loc):
                        break
                    candidate = urljoin(current_url, raw_loc)
                    next_parsed = validate_maps_url_security(
                        candidate,
                        allow_shorteners=True,
                        allow_consent=True,
                    )
                    next_host = (next_parsed.hostname or "").lower().rstrip(".")
                    if is_consent_maps_host(next_host):
                        candidate, did_unwrap = _maybe_unwrap(candidate)
                        if not did_unwrap:
                            current_url = candidate
                            break
                        next_parsed = validate_maps_url_security(
                            candidate,
                            allow_shorteners=True,
                            allow_consent=True,
                        )
                        next_host = (next_parsed.hostname or "").lower().rstrip(".")
                    current_url = candidate
                    if is_allowed_maps_host(next_host):
                        break
                else:
                    raise MapUrlParseError(
                        "Demasiadas redirecciones al resolver el enlace de Maps; "
                        "indica la ruta manualmente con --from y --to."
                    )
            except httpx.HTTPError as exc:
                raise MapUrlParseError(
                    f"No se pudo resolver el enlace corto de Maps: {exc}. "
                    "Indica la ruta manualmente con --from y --to."
                ) from exc
            finally:
                if owns_client:
                    await client.aclose()

        return parse_maps_url(current_url)

    async def optimize(self, request: FuelRouteRequest) -> FuelRouteOptimizationResult:
        """Ejecuta el pipeline completo de optimización de repostaje en ruta."""
        assumptions: list[str] = [
            f"Radio de corredor espacial PostGIS: {request.corridor_radius_m} m.",
            "Pasada 2 ejecutada con Valhalla type='break' (sin heading rígido sobre surtidor).",
        ]
        warnings: list[str] = []

        if request.origin and request.destination:
            origin_str = request.origin
            dest_str = request.destination
            waypoint_strs = list(request.waypoints)
        else:
            assert request.maps_url is not None
            parsed_map = await self._resolve_maps_url(request.maps_url)
            origin_str = parsed_map.origin
            dest_str = parsed_map.destination
            waypoint_strs = [*parsed_map.waypoints, *request.waypoints]
            warnings.extend(parsed_map.warnings)

        origin_geo = await self.geocoder.geocode(origin_str)
        dest_geo = await self.geocoder.geocode(dest_str)
        waypoint_geos = [await self.geocoder.geocode(wp) for wp in waypoint_strs]

        route_points = [origin_geo.point, *[wp.point for wp in waypoint_geos], dest_geo.point]
        base_route = await self.valhalla.base_route(route_points)
        if base_route.uses_ferry:
            warnings.append(
                "La ruta incluye un tramo marítimo/ferry cuyo billete, coste y horario no están "
                "contemplados en el cálculo de combustible."
            )
        if base_route.distance_km == Decimal("0"):
            warnings.append(
                "Origen y destino coinciden (0 km); se evalúan estaciones cercanas al punto "
                "indicado."
            )

        corridor_stations, avg_price, freshness = await self.repo.query_corridor_stations(
            base_route.linestring_wkt,
            request.fuel_type,
            request.corridor_radius_m,
            base_route.distance_km,
            limit=30,
        )

        if not corridor_stations:
            return optimize_fuel_stops(
                origin=origin_geo.point,
                destination=dest_geo.point,
                fuel_type=request.fuel_type,
                base_distance_km=base_route.distance_km,
                base_duration_min=base_route.duration_min,
                liters_to_refuel=request.liters_to_refuel,
                consumption_l_per_100km=request.consumption_l_per_100km,
                candidates=[],
                remaining_range_km=request.remaining_range_km,
                time_value_eur_h=request.time_value_eur_h,
                data_freshness=freshness,
                source="postgis+valhalla",
                extra_assumptions=assumptions,
                extra_warnings=warnings,
            )

        filtered: list[CorridorStation]
        if request.remaining_range_km is not None:
            safe_km = request.remaining_range_km * _RANGE_MARGIN
            filtered = [s for s in corridor_stations if s.distance_from_origin_km <= safe_km]
        else:
            filtered = list(corridor_stations)

        if not filtered:
            return optimize_fuel_stops(
                origin=origin_geo.point,
                destination=dest_geo.point,
                fuel_type=request.fuel_type,
                base_distance_km=base_route.distance_km,
                base_duration_min=base_route.duration_min,
                liters_to_refuel=request.liters_to_refuel,
                consumption_l_per_100km=request.consumption_l_per_100km,
                candidates=[
                    StationCandidate(
                        station_id=s.station_id,
                        rotulo=s.rotulo,
                        municipality=s.municipality,
                        province=s.province,
                        address=s.address,
                        schedule=s.schedule,
                        lat=s.lat,
                        lon=s.lon,
                        price_eur_l=s.price_eur_l,
                        route_progress=s.route_progress,
                        distance_from_origin_km=s.distance_from_origin_km,
                        extra_km=Decimal("0"),
                        extra_min=Decimal("0"),
                    )
                    for s in corridor_stations
                ],
                remaining_range_km=request.remaining_range_km,
                time_value_eur_h=request.time_value_eur_h,
                corridor_avg_price_eur_l=avg_price,
                data_freshness=freshness,
                source="postgis+valhalla",
                extra_assumptions=assumptions,
                extra_warnings=warnings,
            )

        # Pasada 1: /sources_to_targets para filtrar el Top 5 preliminar.
        # Valhalla aplica por defecto un límite de 400 km en matriz (error_code=154).
        # Para rutas largas (> 350 km), evitamos el 400 en matriz y preseleccionamos por
        # precio en corredor PostGIS manteniendo el desvío exacto /route en la Pasada 2.
        near_indices = [
            idx
            for idx, station in enumerate(filtered)
            if station.distance_from_origin_km <= _MAX_MATRIX_STATION_KM
        ]
        matrix_by_idx: dict[int, ValhallaMatrixEntry] = {}
        matrix_omitted = False
        if near_indices:
            near_points = [
                GeoPoint(lat=filtered[idx].lat, lon=filtered[idx].lon, label=filtered[idx].rotulo)
                for idx in near_indices
            ]
            try:
                matrix_entries = await self.valhalla.sources_to_targets(
                    [origin_geo.point], near_points
                )
                for entry in matrix_entries:
                    if 0 <= entry.target_index < len(near_indices):
                        matrix_by_idx[near_indices[entry.target_index]] = entry
            except FuelError:
                matrix_omitted = True
        if len(near_indices) < len(filtered):
            warnings.append(
                "Ruta superior a 350 km: preselección rápida por precio en corredor PostGIS "
                "antes de validar el desvío exacto en Valhalla /route."
            )
        elif matrix_omitted:
            warnings.append(
                "Matriz rápida Valhalla omitida por límite de distancia o disponibilidad; "
                "preselección por precio en corredor y desvío exacto en /route."
            )

        preliminary_ranked: list[tuple[Decimal, CorridorStation]] = []
        for idx, station in enumerate(filtered):
            matrix_entry = matrix_by_idx.get(idx)
            approx_extra_km = (
                max(Decimal("0"), matrix_entry.distance_km - station.distance_from_origin_km)
                if matrix_entry is not None
                else Decimal("0")
            )
            approx_detour_l = (approx_extra_km / Decimal("100")) * request.consumption_l_per_100km
            prelim_cost = round_eur(
                (request.liters_to_refuel + approx_detour_l) * station.price_eur_l
            )
            preliminary_ranked.append((prelim_cost, station))

        preliminary_ranked.sort(key=lambda pair: (pair[0], pair[1].station_id))
        top5 = [station for _, station in preliminary_ranked[:5]]

        # Pasada 2: hasta 5 llamadas concurrentes a /route con type="break" y preferred_side="same"
        detour_routes = await asyncio.gather(
            *(
                self.valhalla.route_with_fuel_stop(
                    origin_geo.point,
                    GeoPoint(lat=station.lat, lon=station.lon, label=station.rotulo),
                    dest_geo.point,
                )
                for station in top5
            )
        )
        candidates: list[StationCandidate] = []
        for station, detour_route in zip(top5, detour_routes, strict=True):
            extra_km = max(Decimal("0"), detour_route.distance_km - base_route.distance_km)
            extra_min = max(Decimal("0"), detour_route.duration_min - base_route.duration_min)
            candidates.append(
                StationCandidate(
                    station_id=station.station_id,
                    rotulo=station.rotulo,
                    municipality=station.municipality,
                    province=station.province,
                    address=station.address,
                    schedule=station.schedule,
                    lat=station.lat,
                    lon=station.lon,
                    price_eur_l=station.price_eur_l,
                    route_progress=station.route_progress,
                    distance_from_origin_km=station.distance_from_origin_km,
                    extra_km=extra_km,
                    extra_min=extra_min,
                )
            )

        return optimize_fuel_stops(
            origin=origin_geo.point,
            destination=dest_geo.point,
            fuel_type=request.fuel_type,
            base_distance_km=base_route.distance_km,
            base_duration_min=base_route.duration_min,
            liters_to_refuel=request.liters_to_refuel,
            consumption_l_per_100km=request.consumption_l_per_100km,
            candidates=candidates,
            remaining_range_km=request.remaining_range_km,
            time_value_eur_h=request.time_value_eur_h,
            corridor_avg_price_eur_l=avg_price,
            max_stops=5,
            data_freshness=freshness,
            source="postgis+valhalla",
            extra_assumptions=assumptions,
            extra_warnings=warnings,
        )
