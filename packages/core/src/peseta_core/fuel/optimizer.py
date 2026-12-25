"""Optimizador determinista de paradas de repostaje (1 parada y Gas Station Problem DP)."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel.maps import (
    APPLE_MAPS_MULTISTOP_WARNING,
    build_apple_maps_dir_url,
    build_apple_maps_multistop_url,
    build_google_maps_dir_url,
    build_google_maps_multistop_url,
)
from peseta_core.fuel.models import (
    FuelError,
    FuelRouteOptimizationResult,
    FuelType,
    GeoPoint,
    NearbyFuelResult,
    RankedFuelStop,
    StationCandidate,
    build_toll_notices,
)

_LITERS_QUANT = Decimal("0.001")
_PCT_QUANT = Decimal("0.1")
_PRICE_QUANT = Decimal("0.0001")
_HUNDRED = Decimal("100")
_SIXTY = Decimal("60")
_TWO = Decimal("2")
_DEFAULT_RANGE_MARGIN = Decimal("0.90")
_DEFAULT_RESERVE_MARGIN_PCT = 15
_DEFAULT_ARRIVAL_FUEL_PCT = 15
_DEFAULT_INITIAL_FUEL_PCT = Decimal("50")
_REFUEL_STOP_MIN = Decimal("5.0")
_DEFAULT_STOP_FRICTION_EUR = Decimal("2.00")
_MAX_DP_CANDIDATES = 120
_DP_BUCKET_KM = 25.0


def _downsample_corridor_stations(
    candidates: Sequence[StationCandidate],
    *,
    max_candidates: int = _MAX_DP_CANDIDATES,
    consumption_l_per_100km: Decimal | None = None,
    ref_liters: Decimal = Decimal("40.0"),
    time_value_eur_h: Decimal = Decimal("0.00"),
) -> list[StationCandidate]:
    """Conserva cobertura completa del corredor priorizando menor coste neto efectivo y desvío."""
    ordered = sorted(
        candidates,
        key=lambda c: (c.distance_from_origin_km, c.extra_km, c.price_eur_l, c.station_id),
    )
    if len(ordered) <= max_candidates:
        return ordered

    c_per_km = float(consumption_l_per_100km) / 100.0 if consumption_l_per_100km else 0.07
    ref_l = float(ref_liters) if ref_liters > Decimal("0") else 40.0
    vt_per_min = float(time_value_eur_h) / 60.0

    def _eff_net_cost(c: StationCandidate) -> tuple[float, float, str]:
        p = float(c.price_eur_l)
        cost = (ref_l + float(c.extra_km) * c_per_km) * p + float(c.extra_min) * vt_per_min
        return (cost, float(c.extra_km), c.station_id)

    buckets: dict[int, list[StationCandidate]] = {}
    for cand in ordered:
        b_idx = int(float(cand.distance_from_origin_km) // _DP_BUCKET_KM)
        buckets.setdefault(b_idx, []).append(cand)

    ranked_buckets: dict[int, list[StationCandidate]] = {}
    for b_idx, items in buckets.items():
        by_eff_cost = sorted(items, key=_eff_net_cost)
        by_detour = sorted(items, key=lambda c: (c.extra_km, c.price_eur_l, c.station_id))
        picked_ids: set[str] = set()
        b_order: list[StationCandidate] = []
        # Primero las 3 de menor coste neto efectivo + 1 de mínimo desvío, luego el resto
        for cand in (*by_eff_cost[:3], *by_detour[:1], *by_eff_cost[3:]):
            if cand.station_id not in picked_ids:
                picked_ids.add(cand.station_id)
                b_order.append(cand)
        ranked_buckets[b_idx] = b_order

    # Retención round-robin estratificada para no dejar huecos en tramos rurales
    selected: list[StationCandidate] = []
    pos = 0
    sorted_keys = sorted(ranked_buckets)
    while len(selected) < max_candidates:
        added = False
        for b_idx in sorted_keys:
            b_items = ranked_buckets[b_idx]
            if pos < len(b_items):
                selected.append(b_items[pos])
                added = True
                if len(selected) >= max_candidates:
                    break
        if not added:
            break
        pos += 1

    selected.sort(
        key=lambda c: (c.distance_from_origin_km, c.extra_km, c.price_eur_l, c.station_id)
    )
    return selected


def _score_stop_decimal(
    *,
    cand: StationCandidate,
    liters_for_cost: Decimal,
    consumption_l_per_100km: Decimal,
    time_value_eur_h: Decimal,
    multistop_tank_mode: bool,
    refuel_time_min: Decimal | None = None,
) -> Decimal:
    """Calcula exactamente `net_cost_eur` en Decimal sin construir Pydantic ni URLs."""
    refuel_cost_eur = round_eur(liters_for_cost * cand.price_eur_l)
    if multistop_tank_mode:
        eff_stop_min = refuel_time_min if refuel_time_min is not None else _REFUEL_STOP_MIN
        time_penalty_eur = round_eur(((cand.extra_min + eff_stop_min) / _SIXTY) * time_value_eur_h)
        return refuel_cost_eur + time_penalty_eur
    detour_fuel_l = ((cand.extra_km / _HUNDRED) * consumption_l_per_100km).quantize(
        _LITERS_QUANT, rounding=ROUND_HALF_UP
    )
    detour_fuel_cost_eur = round_eur(detour_fuel_l * cand.price_eur_l)
    time_penalty_eur = round_eur((cand.extra_min / _SIXTY) * time_value_eur_h)
    return refuel_cost_eur + detour_fuel_cost_eur + time_penalty_eur


def _build_ranked_stop(
    *,
    rank: int,
    cand: StationCandidate,
    origin: GeoPoint,
    destination: GeoPoint,
    liters_for_cost: Decimal,
    consumption_l_per_100km: Decimal,
    time_value_eur_h: Decimal,
    avg_price: Decimal,
    multistop_tank_mode: bool = False,
    arrival_fuel_pct: Decimal | None = None,
    departure_fuel_pct: Decimal | None = None,
    refuel_time_min: Decimal | None = None,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
) -> tuple[RankedFuelStop, str]:
    stop_point = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.rotulo)
    detour_fuel_l = ((cand.extra_km / _HUNDRED) * consumption_l_per_100km).quantize(
        _LITERS_QUANT, rounding=ROUND_HALF_UP
    )
    refuel_cost_eur = round_eur(liters_for_cost * cand.price_eur_l)
    detour_fuel_cost_eur = round_eur(detour_fuel_l * cand.price_eur_l)
    if multistop_tank_mode:
        eff_stop_min = refuel_time_min if refuel_time_min is not None else _REFUEL_STOP_MIN
        time_penalty_eur = round_eur(((cand.extra_min + eff_stop_min) / _SIXTY) * time_value_eur_h)
        # En balance de depósito, el combustible del desvío ya está incluido en liters_filled.
        net_cost_eur = refuel_cost_eur + time_penalty_eur
        baseline_eur = round_eur(liters_for_cost * avg_price)
        estimated_savings_eur = round_eur(baseline_eur - net_cost_eur)
        liters_filled_field: Decimal | None = liters_for_cost
        refuel_time_field: Decimal | None = eff_stop_min
    else:
        time_penalty_eur = round_eur((cand.extra_min / _SIXTY) * time_value_eur_h)
        net_cost_eur = refuel_cost_eur + detour_fuel_cost_eur + time_penalty_eur
        baseline_eur = round_eur(liters_for_cost * avg_price)
        estimated_savings_eur = round_eur(baseline_eur - net_cost_eur)
        liters_filled_field = None
        refuel_time_field = None

    if round_trip and round_trip_turnaround is not None:
        if via_points:
            half_progs = [p / _TWO for p in via_progresses]
            if cand.leg_direction == "return":
                rt_wps: list[GeoPoint] = [
                    *via_points,
                    round_trip_turnaround,
                    *_interleave_via_and_stops(
                        list(reversed(via_points)),
                        [Decimal("1") - p for p in reversed(half_progs)],
                        [(cand.route_progress, stop_point)],
                    ),
                ]
            else:
                rt_wps = [
                    *_interleave_via_and_stops(
                        via_points,
                        half_progs,
                        [(cand.route_progress, stop_point)],
                    ),
                    round_trip_turnaround,
                    *reversed(via_points),
                ]
        else:
            rt_wps = (
                [stop_point, round_trip_turnaround]
                if cand.leg_direction != "return"
                else [round_trip_turnaround, stop_point]
            )
        google_url = build_google_maps_multistop_url(
            origin, origin, rt_wps, avoid_tolls=avoid_tolls
        )
        apple_url, apple_warning = build_apple_maps_multistop_url(
            origin, origin, rt_wps, avoid_tolls=avoid_tolls
        )
    elif via_points:
        ordered_wps = _interleave_via_and_stops(
            via_points, via_progresses, [(cand.route_progress, stop_point)]
        )
        google_url = build_google_maps_multistop_url(
            origin, destination, ordered_wps, avoid_tolls=avoid_tolls
        )
        apple_url, apple_warning = build_apple_maps_multistop_url(
            origin, destination, ordered_wps, avoid_tolls=avoid_tolls
        )
    else:
        google_url = build_google_maps_dir_url(
            origin, destination, stop_point, avoid_tolls=avoid_tolls
        )
        apple_url, apple_warning = build_apple_maps_dir_url(
            origin, destination, stop_point, avoid_tolls=avoid_tolls
        )
    return (
        RankedFuelStop(
            rank=rank,
            station_id=cand.station_id,
            rotulo=cand.rotulo,
            municipality=cand.municipality,
            province=cand.province,
            address=cand.address,
            schedule=cand.schedule,
            lat=cand.lat,
            lon=cand.lon,
            price_eur_l=cand.price_eur_l,
            pump_price_eur_l=cand.pump_price_eur_l or cand.price_eur_l,
            discount_applied_eur_l=cand.discount_applied_eur_l,
            effective_price_eur_l=cand.price_eur_l,
            leg_direction=cand.leg_direction,
            route_progress=cand.route_progress,
            distance_from_origin_km=cand.distance_from_origin_km,
            extra_km=cand.extra_km,
            extra_min=cand.extra_min,
            refuel_cost_eur=refuel_cost_eur,
            detour_fuel_l=detour_fuel_l,
            detour_fuel_cost_eur=detour_fuel_cost_eur,
            time_penalty_eur=time_penalty_eur,
            net_cost_eur=net_cost_eur,
            estimated_savings_eur=estimated_savings_eur,
            liters_filled=liters_filled_field,
            arrival_fuel_pct=arrival_fuel_pct,
            departure_fuel_pct=departure_fuel_pct,
            refuel_time_min=refuel_time_field,
            google_maps_url=google_url,
            apple_maps_url=apple_url,
        ),
        apple_warning,
    )


def _max_reachable_km(
    *,
    stations: Sequence[StationCandidate],
    init_l: float,
    reserve_l: float,
    tank_l: float,
    c_l_per_km: float,
    base_dist_km: float,
) -> float:
    """Estima el kilómetro máximo alcanzable antes de quedarse sin combustible."""
    start_min_arr = reserve_l if init_l >= reserve_l else 0.0
    max_reach = max(0.0, (init_l - start_min_arr) / c_l_per_km) if c_l_per_km > 0 else base_dist_km
    full_range_km = max(0.0, (tank_l - reserve_l) / c_l_per_km) if c_l_per_km > 0 else base_dist_km
    for st in stations:
        d = float(st.distance_from_origin_km)
        half_det_km = float(st.extra_km) * 0.5
        if d + half_det_km <= max_reach + 1e-6:
            cand_reach = d - half_det_km + full_range_km
            if cand_reach > max_reach:
                max_reach = cand_reach
        else:
            break
    return min(base_dist_km, max_reach)


def _min_physical_stops(
    *,
    dists: Sequence[float],
    half_dets: Sequence[float],
    init_f: float,
    res_f: float,
    cap_f: float,
    arr_min_f: float,
    base_d_f: float,
    c_per_km: float,
    eps: float,
) -> int | None:
    """Calcula por BFS el mínimo físico de paradas necesarias para llegar a destino."""
    n = len(dists)
    start_min_arr = res_f if init_f >= res_f else 0.0
    max_leg_fuel = cap_f - res_f + eps
    max_dest_fuel = cap_f - arr_min_f + eps
    visited = [False] * n
    queue: deque[tuple[int, int]] = deque()
    for i in range(n):
        leg_0_i = dists[i] * c_per_km + half_dets[i]
        arr_i = init_f - leg_0_i
        if arr_i >= start_min_arr - eps and arr_i <= cap_f + eps:
            visited[i] = True
            queue.append((i, 1))
    while queue:
        idx, hops = queue.popleft()
        leg_i_d = half_dets[idx] + max(0.0, base_d_f - dists[idx]) * c_per_km
        if leg_i_d <= max_dest_fuel:
            return hops
        d_i = dists[idx]
        h_i = half_dets[idx]
        for j in range(idx + 1, n):
            if visited[j]:
                continue
            base_leg = (dists[j] - d_i) * c_per_km + h_i
            if base_leg > max_leg_fuel:
                break
            if base_leg + half_dets[j] <= max_leg_fuel:
                visited[j] = True
                queue.append((j, hops + 1))
    return None


def _reconstruct_decimal_plan(
    *,
    selected: Sequence[StationCandidate],
    origin: GeoPoint,
    destination: GeoPoint,
    base_distance_km: Decimal,
    tank_capacity_l: Decimal,
    initial_fuel_l: Decimal,
    reserve_l: Decimal,
    arrival_min_l: Decimal,
    consumption_l_per_100km: Decimal,
    time_value_eur_h: Decimal,
    avg_price: Decimal,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
) -> tuple[list[RankedFuelStop], Decimal, Decimal, Decimal, Decimal, Decimal, list[str]]:
    """Reconstruye y verifica al céntimo en Decimal la secuencia óptima de paradas."""
    stops: list[RankedFuelStop] = []
    warnings: list[str] = []
    curr_km = Decimal("0")
    curr_l = initial_fuel_l
    prev_half_det_l = Decimal("0")
    total_filled_l = Decimal("0.000")
    total_fuel_eur = Decimal("0.00")
    total_net_eur = Decimal("0.00")

    for idx, cand in enumerate(selected):
        half_det_l = (cand.extra_km / _TWO / _HUNDRED) * consumption_l_per_100km
        leg_in_l = (
            ((cand.distance_from_origin_km - curr_km) / _HUNDRED) * consumption_l_per_100km
            + prev_half_det_l
            + half_det_l
        )
        arr_l = curr_l - leg_in_l
        if arr_l < Decimal("0"):
            raise FuelError(
                f"Tramo imposible antes del km {cand.distance_from_origin_km:.0f} "
                f"({cand.rotulo}): déficit de combustible ({arr_l:.2f} L)."
            )

        if idx == len(selected) - 1:
            leg_out_l = (
                (base_distance_km - cand.distance_from_origin_km) / _HUNDRED
            ) * consumption_l_per_100km + half_det_l
            target_dep_l = arrival_min_l + leg_out_l
        else:
            nxt = selected[idx + 1]
            nxt_half_det_l = (nxt.extra_km / _TWO / _HUNDRED) * consumption_l_per_100km
            leg_out_l = (
                ((nxt.distance_from_origin_km - cand.distance_from_origin_km) / _HUNDRED)
                * consumption_l_per_100km
                + half_det_l
                + nxt_half_det_l
            )
            if nxt.price_eur_l < cand.price_eur_l:
                target_dep_l = reserve_l + leg_out_l
            else:
                target_dep_l = tank_capacity_l

        if target_dep_l > tank_capacity_l + Decimal("0.05"):
            raise FuelError(
                f"Tramo imposible tras el km {cand.distance_from_origin_km:.0f} "
                f"({cand.rotulo}): requiere {target_dep_l:.1f} L y el depósito es de "
                f"{tank_capacity_l:.1f} L."
            )
        clamped_target = min(tank_capacity_l, target_dep_l)
        fill_l = max(Decimal("0.000"), (clamped_target - arr_l)).quantize(
            _LITERS_QUANT, rounding=ROUND_HALF_UP
        )
        if arr_l + fill_l > tank_capacity_l:
            fill_l = max(Decimal("0.000"), tank_capacity_l - arr_l).quantize(
                _LITERS_QUANT, rounding=ROUND_HALF_UP
            )
        dep_l = arr_l + fill_l

        arr_pct = ((arr_l / tank_capacity_l) * _HUNDRED).quantize(
            _PCT_QUANT, rounding=ROUND_HALF_UP
        )
        dep_pct = ((dep_l / tank_capacity_l) * _HUNDRED).quantize(
            _PCT_QUANT, rounding=ROUND_HALF_UP
        )

        stop_obj, apple_warn = _build_ranked_stop(
            rank=idx + 1,
            cand=cand,
            origin=origin,
            destination=destination,
            liters_for_cost=fill_l,
            consumption_l_per_100km=consumption_l_per_100km,
            time_value_eur_h=time_value_eur_h,
            avg_price=avg_price,
            multistop_tank_mode=True,
            arrival_fuel_pct=arr_pct,
            departure_fuel_pct=dep_pct,
            refuel_time_min=_REFUEL_STOP_MIN,
            round_trip=round_trip,
            round_trip_turnaround=round_trip_turnaround,
            avoid_tolls=avoid_tolls,
            via_points=via_points,
            via_progresses=via_progresses,
        )
        if apple_warn not in warnings:
            warnings.append(apple_warn)
        stops.append(stop_obj)
        total_filled_l += fill_l
        total_fuel_eur += stop_obj.refuel_cost_eur
        total_net_eur += stop_obj.net_cost_eur
        curr_km = cand.distance_from_origin_km
        curr_l = dep_l
        prev_half_det_l = half_det_l

    leg_dest_l = (
        (base_distance_km - curr_km) / _HUNDRED
    ) * consumption_l_per_100km + prev_half_det_l
    final_l = max(Decimal("0.000"), curr_l - leg_dest_l)
    final_pct = ((final_l / tank_capacity_l) * _HUNDRED).quantize(
        _PCT_QUANT, rounding=ROUND_HALF_UP
    )
    total_savings_eur = round_eur(sum((s.estimated_savings_eur for s in stops), Decimal("0.00")))
    return (
        stops,
        total_filled_l.quantize(_LITERS_QUANT, rounding=ROUND_HALF_UP),
        round_eur(total_fuel_eur),
        round_eur(total_net_eur),
        total_savings_eur,
        final_pct,
        warnings,
    )


def _interleave_via_and_stops(
    via_points: Sequence[GeoPoint],
    via_progresses: Sequence[Decimal],
    stop_items: Sequence[tuple[Decimal, GeoPoint]],
) -> list[GeoPoint]:
    """Mezcla paradas obligatorias y repostajes respetando orden de progreso en ruta."""
    if not via_points:
        return [pt for _, pt in stop_items]
    tagged: list[tuple[Decimal, int, int, GeoPoint]] = []
    for idx, pt in enumerate(via_points):
        prog = (
            via_progresses[idx]
            if idx < len(via_progresses)
            else Decimal(idx + 1) / Decimal(len(via_points) + 1)
        )
        tagged.append((prog, 0, idx, pt))
    for idx, (prog, pt) in enumerate(stop_items):
        tagged.append((prog, 1, idx, pt))
    tagged.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in tagged]


def optimize_fuel_multistop(
    *,
    origin: GeoPoint,
    destination: GeoPoint,
    fuel_type: FuelType,
    base_distance_km: Decimal,
    base_duration_min: Decimal,
    tank_capacity_l: Decimal,
    consumption_l_per_100km: Decimal,
    candidates: Sequence[StationCandidate],
    initial_fuel_pct: Decimal = _DEFAULT_INITIAL_FUEL_PCT,
    reserve_margin_pct: int = _DEFAULT_RESERVE_MARGIN_PCT,
    arrival_fuel_pct: int = _DEFAULT_ARRIVAL_FUEL_PCT,
    time_value_eur_h: Decimal = Decimal("0.00"),
    stop_friction_eur: Decimal = _DEFAULT_STOP_FRICTION_EUR,
    max_stops: int | None = None,
    corridor_avg_price_eur_l: Decimal | None = None,
    max_optional_stops: int = 5,
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    brand_filter_applied: str | None = None,
    stations_excluded_by_brand: int = 0,
    brand_discounts_applied: dict[str, str] | None = None,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    has_toll: bool | None = None,
    toll_km: Decimal | None = None,
    toll_roads: Sequence[str] = (),
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> FuelRouteOptimizationResult:
    """Planifica 0, 1 o N paradas óptimas en combustión mediante Gas Station Problem en DP."""
    if tank_capacity_l <= Decimal("0"):
        raise FuelError("La capacidad del depósito (--deposito-litros) debe ser mayor que 0.")
    if consumption_l_per_100km <= Decimal("0"):
        raise FuelError("El consumo (--consumo) debe ser mayor que 0.")
    if not (Decimal("0") < initial_fuel_pct <= _HUNDRED):
        raise FuelError("El combustible inicial debe estar entre > 0 y 100 %.")
    if not (5 <= reserve_margin_pct <= 40):
        raise FuelError("El margen de reserva debe estar entre 5 y 40 %.")
    if not (5 <= arrival_fuel_pct <= 50):
        raise FuelError("El nivel mínimo de llegada debe estar entre 5 y 50 %.")
    if stop_friction_eur < Decimal("0"):
        raise FuelError("La penalización por parada (--penalizacion-parada) no puede ser negativa.")
    if max_stops is not None and max_stops < 1:
        raise FuelError("El máximo de paradas (--max-paradas) debe ser mayor o igual que 1.")

    initial_l = (tank_capacity_l * initial_fuel_pct) / _HUNDRED
    reserve_l = (tank_capacity_l * Decimal(reserve_margin_pct)) / _HUNDRED
    arrival_min_l = (tank_capacity_l * Decimal(arrival_fuel_pct)) / _HUNDRED
    trip_fuel_l = (base_distance_km / _HUNDRED) * consumption_l_per_100km

    assumptions = [
        f"Planificación por depósito ({tank_capacity_l:.1f} L, inicio {initial_fuel_pct:.0f}%, "
        f"reserva {reserve_margin_pct}%, llegada mín. {arrival_fuel_pct}%).",
        f"Valor del tiempo aplicado en desvío + repostaje ({_REFUEL_STOP_MIN:.0f} min/parada): "
        f"{time_value_eur_h:.2f} EUR/h.",
    ]
    if stop_friction_eur > Decimal("0"):
        friction_str = f"{stop_friction_eur:.2f}".replace(".", ",")
        assumptions.append(
            f"Selección multi-parada con fricción anti-microparadas de {friction_str} €/parada "
            "(no incluida en el coste real de carburante)."
        )
    if max_stops is not None:
        assumptions.append(f"Límite máximo de paradas aplicado: {max_stops}.")
    toll_assumptions, toll_warnings = build_toll_notices(
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=toll_roads,
    )
    assumptions.extend(toll_assumptions)
    assumptions.extend(extra_assumptions)
    warnings = [*toll_warnings, *extra_warnings]

    avg_price = (
        corridor_avg_price_eur_l.quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
        if corridor_avg_price_eur_l is not None
        else (
            (
                sum((c.price_eur_l for c in candidates), Decimal("0")) / Decimal(len(candidates))
            ).quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
            if candidates
            else Decimal("0.0000")
        )
    )

    # Caso 0 paradas: el combustible inicial cubre todo el trayecto respetando el margen de llegada
    if initial_l - trip_fuel_l >= arrival_min_l:
        final_l = initial_l - trip_fuel_l
        final_pct = ((final_l / tank_capacity_l) * _HUNDRED).quantize(
            _PCT_QUANT, rounding=ROUND_HALF_UP
        )
        assumptions.append(
            f"No necesitas parar a repostar: llegas con ~{final_pct:.1f}% de depósito "
            f"(>= {arrival_fuel_pct}% requerido)."
        )
        optional_stops: list[RankedFuelStop] = []
        if candidates:
            opt_liters = min(tank_capacity_l - initial_l + trip_fuel_l / _TWO, tank_capacity_l)
            eff_opt_liters = max(Decimal("10"), min(tank_capacity_l, opt_liters)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            )
            scored_opt: list[tuple[Decimal, Decimal, Decimal, str, StationCandidate]] = []
            for cand in candidates:
                if cand.distance_from_origin_km > base_distance_km:
                    continue
                net_c = _score_stop_decimal(
                    cand=cand,
                    liters_for_cost=eff_opt_liters,
                    consumption_l_per_100km=consumption_l_per_100km,
                    time_value_eur_h=time_value_eur_h,
                    multistop_tank_mode=False,
                )
                scored_opt.append((net_c, cand.extra_km, cand.extra_min, cand.station_id, cand))
            scored_opt.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            for idx, (_, _, _, _, cand) in enumerate(scored_opt[:max_optional_stops], start=1):
                stop_obj, apple_warn = _build_ranked_stop(
                    rank=idx,
                    cand=cand,
                    origin=origin,
                    destination=destination,
                    liters_for_cost=eff_opt_liters,
                    consumption_l_per_100km=consumption_l_per_100km,
                    time_value_eur_h=time_value_eur_h,
                    avg_price=avg_price,
                    multistop_tank_mode=False,
                    round_trip=round_trip,
                    round_trip_turnaround=round_trip_turnaround,
                    avoid_tolls=avoid_tolls,
                    via_points=via_points,
                    via_progresses=via_progresses,
                )
                if apple_warn not in warnings:
                    warnings.append(apple_warn)
                optional_stops.append(stop_obj)
        if round_trip and round_trip_turnaround is not None:
            rt_wps = [*via_points, round_trip_turnaround, *reversed(via_points)]
            g_url = build_google_maps_multistop_url(origin, origin, rt_wps, avoid_tolls=avoid_tolls)
            a_url, _ = build_apple_maps_multistop_url(
                origin, origin, rt_wps, avoid_tolls=avoid_tolls
            )
        else:
            g_url = build_google_maps_multistop_url(
                origin, destination, via_points, avoid_tolls=avoid_tolls
            )
            a_url, _ = build_apple_maps_multistop_url(
                origin, destination, via_points, avoid_tolls=avoid_tolls
            )
        return FuelRouteOptimizationResult(
            origin=origin,
            destination=destination,
            via_points=list(via_points),
            fuel_type=fuel_type,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            liters_to_refuel=Decimal("0.000"),
            consumption_l_per_100km=consumption_l_per_100km,
            tank_capacity_l=tank_capacity_l,
            initial_fuel_pct=initial_fuel_pct,
            reserve_margin_pct=reserve_margin_pct,
            arrival_fuel_pct=arrival_fuel_pct,
            final_fuel_pct=final_pct,
            is_multistop=False,
            stops_required=0,
            total_liters_filled=Decimal("0.000"),
            total_trip_fuel_cost_eur=Decimal("0.00"),
            total_trip_net_cost_eur=Decimal("0.00"),
            total_estimated_savings_eur=Decimal("0.00"),
            google_maps_itinerary_url=g_url,
            apple_maps_itinerary_url=a_url,
            brand_filter_applied=brand_filter_applied,
            stations_excluded_by_brand=stations_excluded_by_brand,
            brand_discounts_applied=dict(brand_discounts_applied or {}),
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=list(toll_roads),
            corridor_avg_price_eur_l=avg_price,
            candidate_count=len(candidates),
            best_stop=optional_stops[0] if optional_stops else None,
            stops=optional_stops,
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    # Filtrar estaciones dentro de la distancia de la ruta (tolerancia 0.5 km por proyección)
    route_cands = [
        c for c in candidates if c.distance_from_origin_km <= base_distance_km + Decimal("0.5")
    ]
    if not route_cands:
        brand_note = (
            f" ({stations_excluded_by_brand} estación(es) descartadas por el filtro "
            f"'{brand_filter_applied}')"
            if stations_excluded_by_brand > 0 and brand_filter_applied
            else ""
        )
        raise FuelError(
            f"Autonomía insuficiente: se requieren repostajes en ruta ({base_distance_km:.0f} km) "
            f"pero no hay gasolineras válidas en el corredor{brand_note}."
        )

    stations = _downsample_corridor_stations(
        route_cands,
        consumption_l_per_100km=consumption_l_per_100km,
        ref_liters=max(Decimal("20.0"), tank_capacity_l - reserve_l),
        time_value_eur_h=time_value_eur_h,
    )
    n = len(stations)
    cap_f = float(tank_capacity_l)
    init_f = float(initial_l)
    res_f = float(reserve_l)
    arr_min_f = float(arrival_min_l)
    base_d_f = float(base_distance_km)
    c_per_km = float(consumption_l_per_100km) / 100.0
    vt_per_min = float(time_value_eur_h) / 60.0
    stop_pen_min = float(_REFUEL_STOP_MIN)
    eps = 1e-6

    dists = [float(s.distance_from_origin_km) for s in stations]
    prices = [float(s.price_eur_l) for s in stations]
    half_dets = [float(s.extra_km) * 0.5 * c_per_km for s in stations]
    # Evitar doble conteo entre fricción anti-microparadas y valor del tiempo de repostaje.
    refuel_stop_penalty = max(float(stop_friction_eur), stop_pen_min * vt_per_min)
    fix_costs = [float(s.extra_min) * vt_per_min + refuel_stop_penalty for s in stations]

    # Cota inferior admisible de precio mínimo restante desde cada estación j hasta destino
    _inf = math.inf
    min_suffix_price = [0.0] * n
    cur_min_p = _inf
    for i in range(n - 1, -1, -1):
        if prices[i] < cur_min_p:
            cur_min_p = prices[i]
        min_suffix_price[i] = cur_min_p
    rem_fuel_dest = [
        (base_d_f - dists[i] if base_d_f > dists[i] else 0.0) * c_per_km + arr_min_f
        for i in range(n)
    ]

    # Gas Station Problem exacto en DP con listas planas indexadas por nodo, poda Pareto
    # y branch-and-bound A* (sin dicts con claves tupla ni lambdas en sort).
    # Estado: [cost, arr_fuel, src_slot, stops_cnt, parent_node, parent_sidx]
    track_stops = max_stops is not None
    max_k_eff = min(max_stops, n) if max_stops is not None else 0
    _tol = 1e-9

    node_states_raw: list[list[list[float | int]]] = [[] for _ in range(n)]
    if track_stops:
        best_slot_cost_k: list[list[list[float]]] = [
            [[_inf] * (j + 2) for _ in range(max_k_eff + 1)] for j in range(n)
        ]
        slot_state_idx_k: list[list[list[int]]] = [
            [[-1] * (j + 2) for _ in range(max_k_eff + 1)] for j in range(n)
        ]
    else:
        best_slot_cost: list[list[float]] = [[_inf] * (j + 2) for j in range(n)]
        slot_state_idx: list[list[int]] = [[-1] * (j + 2) for j in range(n)]

    # Estados finalizados (tras poda Pareto) para que parent_state_idx sea inmutable.
    final_states: list[list[tuple[float, float, int, int, int, int]]] = [[] for _ in range(n)]

    start_min_arr = res_f if init_f >= res_f else 0.0
    init_stops_cnt = 1 if track_stops else 0
    for i in range(n):
        leg_0_i = dists[i] * c_per_km + half_dets[i]
        arr_i = init_f - leg_0_i
        if arr_i >= start_min_arr - eps and arr_i <= cap_f + eps:
            arr_val = arr_i if arr_i > 0.0 else 0.0
            st_list = node_states_raw[i]
            idx_s = len(st_list)
            st_list.append([0.0, arr_val, 0, init_stops_cnt, -1, -1])
            if track_stops:
                if init_stops_cnt <= max_k_eff:
                    best_slot_cost_k[i][init_stops_cnt][0] = 0.0
                    slot_state_idx_k[i][init_stops_cnt][0] = idx_s
            else:
                best_slot_cost[i][0] = 0.0
                slot_state_idx[i][0] = idx_s

    best_dest_cost = _inf
    best_dest_node = -1
    best_dest_sidx = -1
    max_leg_fuel = cap_f - res_f + eps
    max_dest_fuel = cap_f - arr_min_f + eps

    # Expandir nodos en orden creciente de km
    for i in range(n):
        raw_i = node_states_raw[i]
        if not raw_i:
            continue

        # Poda branch-and-bound + Pareto ordenando tuplas (-arr_fuel, cost, ...) en C (sin lambda).
        if track_stops:
            by_k: dict[int, list[tuple[float, float, int, int, int, int]]] = {}
            for st in raw_i:
                c_val = st[0]
                if c_val >= best_dest_cost - _tol:
                    continue
                k_val = int(st[3])
                by_k.setdefault(k_val, []).append(
                    (-st[1], c_val, int(st[2]), k_val, int(st[4]), int(st[5]))
                )
            pruned_i: list[tuple[float, float, int, int, int, int]] = []
            for _k_val, group in by_k.items():
                if len(group) > 1:
                    group.sort()
                min_c = _inf
                for neg_a, c_val, slot_v, kv, pn, ps in group:
                    if c_val < min_c - _tol:
                        min_c = c_val
                        pruned_i.append((c_val, -neg_a, slot_v, kv, pn, ps))
        else:
            cand_tuples = [
                (-st[1], st[0], int(st[2]), 0, int(st[4]), int(st[5]))
                for st in raw_i
                if st[0] < best_dest_cost - _tol
            ]
            if len(cand_tuples) > 1:
                cand_tuples.sort()
            pruned_i = []
            min_c = _inf
            for neg_a, c_val, slot_v, _kv, pn, ps in cand_tuples:
                if c_val < min_c - _tol:
                    min_c = c_val
                    pruned_i.append((c_val, -neg_a, slot_v, 0, pn, ps))

        if not pruned_i:
            continue
        final_states[i] = pruned_i

        p_i = prices[i]
        d_i = dists[i]
        h_i = half_dets[i]
        f_i = fix_costs[i]
        rem_km = base_d_f - d_i
        leg_i_d = h_i + (rem_km * c_per_km if rem_km > 0.0 else 0.0)
        can_reach_dest = leg_i_d <= max_dest_fuel
        dest_target = arr_min_f + leg_i_d

        # Precalcular vecinos alcanzables j > i con depósito lleno (cap_f - res_f)
        neighbors: list[tuple[int, bool, float, float, float, float]] = []
        for j in range(i + 1, n):
            base_leg = (dists[j] - d_i) * c_per_km + h_i
            if base_leg > max_leg_fuel:
                break
            leg_i_j = base_leg + half_dets[j]
            if leg_i_j <= max_leg_fuel:
                if prices[j] < p_i:
                    arr_j_val = res_f
                    need_j = rem_fuel_dest[j] - arr_j_val
                    lb_j = need_j * min_suffix_price[j] if need_j > 0.0 else 0.0
                    neighbors.append((j, True, res_f + leg_i_j, arr_j_val, lb_j, 0.0))
                else:
                    raw_arr_j = cap_f - leg_i_j
                    arr_j_val = raw_arr_j if raw_arr_j > res_f else res_f
                    need_j = rem_fuel_dest[j] - arr_j_val
                    lb_j = need_j * min_suffix_price[j] if need_j > 0.0 else 0.0
                    neighbors.append((j, False, cap_f, arr_j_val, lb_j, 0.0))

        full_slot = i + 2
        for s_idx, (cur_cost, arr_i, _src_slot, stops_cnt, _pn, _ps) in enumerate(pruned_i):
            # 1) Ir directo a destino D desde i
            if can_reach_dest:
                diff_d = dest_target - arr_i
                fill_d = diff_d if diff_d > 0.0 else 0.0
                if arr_i + fill_d <= cap_f + eps:
                    total_c = cur_cost + fill_d * p_i + f_i
                    if total_c < best_dest_cost - _tol:
                        best_dest_cost = total_c
                        best_dest_node = i
                        best_dest_sidx = s_idx

            # 2) Branch-and-bound: si ya no puede mejorar best_dest_cost, saltar transiciones
            base_out_cost = cur_cost + f_i
            dest_limit = best_dest_cost - _tol
            if base_out_cost >= dest_limit:
                continue
            if track_stops and stops_cnt >= max_k_eff:
                continue

            next_stops_cnt = stops_cnt + 1 if track_stops else 0
            cap_fill = cap_f - arr_i if cap_f > arr_i else 0.0
            full_new_cost = base_out_cost + cap_fill * p_i
            for j, j_cheaper, target_dep, arr_j, lb_j, _ in neighbors:
                if j_cheaper:
                    if arr_i > target_dep + eps:
                        continue
                    diff_f = target_dep - arr_i
                    new_cost = base_out_cost + (diff_f * p_i if diff_f > 0.0 else 0.0)
                    slot = 1
                else:
                    if arr_i > cap_f + eps:
                        continue
                    new_cost = full_new_cost
                    slot = full_slot
                if new_cost + lb_j >= dest_limit:
                    continue

                if track_stops:
                    bsc_j = best_slot_cost_k[j]
                    dominated = False
                    for prev_k in range(1, next_stops_cnt + 1):
                        if bsc_j[prev_k][slot] <= new_cost + _tol:
                            dominated = True
                            break
                    if dominated:
                        continue
                    bsc_jk = bsc_j[next_stops_cnt]
                    idx_map_jk = slot_state_idx_k[j][next_stops_cnt]
                    existing_idx = idx_map_jk[slot]
                    bsc_jk[slot] = new_cost
                    if existing_idx == -1:
                        raw_j = node_states_raw[j]
                        idx_map_jk[slot] = len(raw_j)
                        raw_j.append([new_cost, arr_j, slot, next_stops_cnt, i, s_idx])
                    else:
                        st_j = node_states_raw[j][existing_idx]
                        st_j[0] = new_cost
                        st_j[1] = arr_j
                        st_j[4] = i
                        st_j[5] = s_idx
                else:
                    bsc_j_flat = best_slot_cost[j]
                    if new_cost >= bsc_j_flat[slot] - _tol:
                        continue
                    bsc_j_flat[slot] = new_cost
                    idx_map_j = slot_state_idx[j]
                    existing_idx = idx_map_j[slot]
                    if existing_idx == -1:
                        raw_j = node_states_raw[j]
                        idx_map_j[slot] = len(raw_j)
                        raw_j.append([new_cost, arr_j, slot, 0, i, s_idx])
                    else:
                        st_j = node_states_raw[j][existing_idx]
                        st_j[0] = new_cost
                        st_j[1] = arr_j
                        st_j[4] = i
                        st_j[5] = s_idx

    if best_dest_node == -1:
        if max_stops is not None:
            min_needed = _min_physical_stops(
                dists=dists,
                half_dets=half_dets,
                init_f=init_f,
                res_f=res_f,
                cap_f=cap_f,
                arr_min_f=arr_min_f,
                base_d_f=base_d_f,
                c_per_km=c_per_km,
                eps=eps,
            )
            if min_needed is not None:
                raise FuelError(
                    f"Imposible completar la ruta en máximo {max_stops} parada(s): con depósito "
                    f"{tank_capacity_l:.0f} L, inicio {initial_fuel_pct:.0f}% y reserva "
                    f"{reserve_margin_pct}% se necesitan físicamente al menos {min_needed} "
                    f"parada(s). Aumenta --max-paradas a {min_needed} o más, o omítelo."
                )
        max_km = _max_reachable_km(
            stations=stations,
            init_l=init_f,
            reserve_l=res_f,
            tank_l=cap_f,
            c_l_per_km=c_per_km,
            base_dist_km=base_d_f,
        )
        brand_note = (
            f" Tras el filtro de marcas '{brand_filter_applied}' se descartaron "
            f"{stations_excluded_by_brand} estación(es)."
            if stations_excluded_by_brand > 0 and brand_filter_applied
            else ""
        )
        raise FuelError(
            f"Tramo imposible: te quedas sin autonomía alrededor del km {max_km:.0f} de "
            f"{base_distance_km:.0f} km con depósito {tank_capacity_l:.0f} L, inicio "
            f"{initial_fuel_pct:.0f}% y reserva {reserve_margin_pct}%.{brand_note} "
            "Aumenta el combustible inicial, reduce el margen o relaja el filtro de marcas."
        )

    # Reconstruir secuencia óptima
    chosen_indices: list[int] = []
    cur_node = best_dest_node
    cur_sidx = best_dest_sidx
    while cur_node != -1:
        chosen_indices.append(cur_node)
        st_rec = final_states[cur_node][cur_sidx]
        cur_node = st_rec[4]
        cur_sidx = st_rec[5]
    chosen_indices.reverse()
    best_dest_stops = len(chosen_indices)
    selected_cands = [stations[idx] for idx in chosen_indices]

    # Si 1 parada es óptima, puntuar en tuplas ligeras y construir Top K (compatibilidad UX)
    scored_single: list[
        tuple[Decimal, Decimal, Decimal, str, StationCandidate, Decimal, Decimal, Decimal]
    ] = []
    if best_dest_stops == 1:
        start_min = res_f if init_f >= res_f else 0.0
        for i, cand in enumerate(stations):
            leg_0_i = dists[i] * c_per_km + half_dets[i]
            arr_i_f = init_f - leg_0_i
            if arr_i_f < start_min - eps:
                continue
            leg_i_d = half_dets[i] + max(0.0, base_d_f - dists[i]) * c_per_km
            if leg_i_d > cap_f - arr_min_f + eps:
                continue
            arr_i_dec = (
                initial_l
                - (cand.distance_from_origin_km / _HUNDRED) * consumption_l_per_100km
                - (cand.extra_km / _TWO / _HUNDRED) * consumption_l_per_100km
            )
            leg_out_dec = (
                max(Decimal("0"), base_distance_km - cand.distance_from_origin_km) / _HUNDRED
            ) * consumption_l_per_100km + (
                cand.extra_km / _TWO / _HUNDRED
            ) * consumption_l_per_100km
            target_dec = arrival_min_l + leg_out_dec
            if arr_i_dec < Decimal("0") or target_dec > tank_capacity_l + Decimal("0.05"):
                continue
            fill_dec = max(Decimal("0.000"), min(tank_capacity_l, target_dec) - arr_i_dec).quantize(
                _LITERS_QUANT, rounding=ROUND_HALF_UP
            )
            dep_dec = arr_i_dec + fill_dec
            arr_pct = ((arr_i_dec / tank_capacity_l) * _HUNDRED).quantize(
                _PCT_QUANT, rounding=ROUND_HALF_UP
            )
            dep_pct = ((dep_dec / tank_capacity_l) * _HUNDRED).quantize(
                _PCT_QUANT, rounding=ROUND_HALF_UP
            )
            net_c = _score_stop_decimal(
                cand=cand,
                liters_for_cost=fill_dec,
                consumption_l_per_100km=consumption_l_per_100km,
                time_value_eur_h=time_value_eur_h,
                multistop_tank_mode=True,
                refuel_time_min=_REFUEL_STOP_MIN,
            )
            scored_single.append(
                (
                    net_c,
                    cand.extra_km,
                    cand.extra_min,
                    cand.station_id,
                    cand,
                    fill_dec,
                    arr_pct,
                    dep_pct,
                )
            )

    if best_dest_stops == 1 and scored_single:
        scored_single.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        ranked_single: list[RankedFuelStop] = []
        for idx, (_, _, _, _, cand, fill_dec, arr_pct, dep_pct) in enumerate(
            scored_single[:max_optional_stops], start=1
        ):
            stop_obj, aw = _build_ranked_stop(
                rank=idx,
                cand=cand,
                origin=origin,
                destination=destination,
                liters_for_cost=fill_dec,
                consumption_l_per_100km=consumption_l_per_100km,
                time_value_eur_h=time_value_eur_h,
                avg_price=avg_price,
                multistop_tank_mode=True,
                arrival_fuel_pct=arr_pct,
                departure_fuel_pct=dep_pct,
                refuel_time_min=_REFUEL_STOP_MIN,
                round_trip=round_trip,
                round_trip_turnaround=round_trip_turnaround,
                avoid_tolls=avoid_tolls,
                via_points=via_points,
                via_progresses=via_progresses,
            )
            if aw not in warnings:
                warnings.append(aw)
            ranked_single.append(stop_obj)
        best = ranked_single[0]
        leg_final_l = (
            (base_distance_km - best.distance_from_origin_km) / _HUNDRED
        ) * consumption_l_per_100km + (best.extra_km / _TWO / _HUNDRED) * consumption_l_per_100km
        dep_best_l = (
            (best.departure_fuel_pct / _HUNDRED) * tank_capacity_l
            if best.departure_fuel_pct is not None
            else arrival_min_l + leg_final_l
        )
        final_pct = (
            (max(Decimal("0"), dep_best_l - leg_final_l) / tank_capacity_l) * _HUNDRED
        ).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
        if APPLE_MAPS_MULTISTOP_WARNING not in warnings:
            warnings.append(APPLE_MAPS_MULTISTOP_WARNING)
        assumptions.append(
            "Con 1 parada basta para completar la ruta; el combustible del desvío ya está "
            "incluido en los litros repostados."
        )
        best_pt = GeoPoint(lat=best.lat, lon=best.lon, label=best.rotulo)
        if via_points:
            if round_trip and round_trip_turnaround is not None:
                half_progs = [p / Decimal("2") for p in via_progresses]
                if best.leg_direction == "return":
                    mid_wps = [
                        *via_points,
                        round_trip_turnaround,
                        *_interleave_via_and_stops(
                            list(reversed(via_points)),
                            [Decimal("1") - p for p in reversed(half_progs)],
                            [(best.route_progress, best_pt)],
                        ),
                    ]
                else:
                    mid_wps = [
                        *_interleave_via_and_stops(
                            via_points,
                            half_progs,
                            [(best.route_progress, best_pt)],
                        ),
                        round_trip_turnaround,
                        *reversed(via_points),
                    ]
                single_g_url = build_google_maps_multistop_url(
                    origin, origin, mid_wps, avoid_tolls=avoid_tolls
                )
                single_a_url, _ = build_apple_maps_multistop_url(
                    origin, origin, mid_wps, avoid_tolls=avoid_tolls
                )
            else:
                ordered_mid = _interleave_via_and_stops(
                    via_points, via_progresses, [(best.route_progress, best_pt)]
                )
                single_g_url = build_google_maps_multistop_url(
                    origin, destination, ordered_mid, avoid_tolls=avoid_tolls
                )
                single_a_url, _ = build_apple_maps_multistop_url(
                    origin, destination, ordered_mid, avoid_tolls=avoid_tolls
                )
        else:
            single_g_url = best.google_maps_url
            single_a_url = best.apple_maps_url
        return FuelRouteOptimizationResult(
            origin=origin,
            destination=destination,
            via_points=list(via_points),
            fuel_type=fuel_type,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            liters_to_refuel=best.liters_filled or Decimal("0.000"),
            consumption_l_per_100km=consumption_l_per_100km,
            tank_capacity_l=tank_capacity_l,
            initial_fuel_pct=initial_fuel_pct,
            reserve_margin_pct=reserve_margin_pct,
            arrival_fuel_pct=arrival_fuel_pct,
            final_fuel_pct=final_pct,
            is_multistop=False,
            stops_required=1,
            total_liters_filled=best.liters_filled or Decimal("0.000"),
            total_trip_fuel_cost_eur=best.refuel_cost_eur,
            total_trip_net_cost_eur=best.net_cost_eur,
            total_estimated_savings_eur=best.estimated_savings_eur,
            google_maps_itinerary_url=single_g_url,
            apple_maps_itinerary_url=single_a_url,
            brand_filter_applied=brand_filter_applied,
            stations_excluded_by_brand=stations_excluded_by_brand,
            brand_discounts_applied=dict(brand_discounts_applied or {}),
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=list(toll_roads),
            corridor_avg_price_eur_l=avg_price,
            candidate_count=len(candidates),
            best_stop=best,
            stops=ranked_single,
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    # Itinerario multi-parada (>= 2 paradas) verificado exactamente en Decimal
    (
        plan_stops,
        total_filled_l,
        total_fuel_eur,
        total_net_eur,
        total_savings_eur,
        final_pct,
        plan_warnings,
    ) = _reconstruct_decimal_plan(
        selected=selected_cands,
        origin=origin,
        destination=destination,
        base_distance_km=base_distance_km,
        tank_capacity_l=tank_capacity_l,
        initial_fuel_l=initial_l,
        reserve_l=reserve_l,
        arrival_min_l=arrival_min_l,
        consumption_l_per_100km=consumption_l_per_100km,
        time_value_eur_h=time_value_eur_h,
        avg_price=avg_price,
        round_trip=round_trip,
        round_trip_turnaround=round_trip_turnaround,
        avoid_tolls=avoid_tolls,
        via_points=via_points,
        via_progresses=via_progresses,
    )
    warnings.extend(plan_warnings)
    if APPLE_MAPS_MULTISTOP_WARNING not in warnings:
        warnings.append(APPLE_MAPS_MULTISTOP_WARNING)
    assumptions.append(
        "Itinerario multi-parada óptimo (Gas Station Problem DP): reposta solo lo justo "
        "si la siguiente estación alcanzable es más barata, y llena si es más cara. "
        "El combustible de los desvíos ya está incluido en 'liters_filled'."
    )
    if round_trip and round_trip_turnaround is not None:
        out_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.rotulo))
            for s in plan_stops
            if s.leg_direction != "return"
        ]
        ret_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.rotulo))
            for s in plan_stops
            if s.leg_direction == "return"
        ]
        half_progs = [p / Decimal("2") for p in via_progresses]
        out_wps = _interleave_via_and_stops(via_points, half_progs, out_items)
        ret_wps = _interleave_via_and_stops(
            list(reversed(via_points)),
            [Decimal("1") - p for p in reversed(half_progs)],
            ret_items,
        )
        rt_waypoints = [*out_wps, round_trip_turnaround, *ret_wps]
        g_itin_url = build_google_maps_multistop_url(
            origin, origin, rt_waypoints, avoid_tolls=avoid_tolls
        )
        a_itin_url, _ = build_apple_maps_multistop_url(
            origin, origin, rt_waypoints, avoid_tolls=avoid_tolls
        )
    else:
        stop_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.rotulo)) for s in plan_stops
        ]
        ordered_wps = _interleave_via_and_stops(via_points, via_progresses, stop_items)
        g_itin_url = build_google_maps_multistop_url(
            origin, destination, ordered_wps, avoid_tolls=avoid_tolls
        )
        a_itin_url, _ = build_apple_maps_multistop_url(
            origin, destination, ordered_wps, avoid_tolls=avoid_tolls
        )

    return FuelRouteOptimizationResult(
        origin=origin,
        destination=destination,
        via_points=list(via_points),
        fuel_type=fuel_type,
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        liters_to_refuel=total_filled_l,
        consumption_l_per_100km=consumption_l_per_100km,
        tank_capacity_l=tank_capacity_l,
        initial_fuel_pct=initial_fuel_pct,
        reserve_margin_pct=reserve_margin_pct,
        arrival_fuel_pct=arrival_fuel_pct,
        final_fuel_pct=final_pct,
        is_multistop=len(plan_stops) >= 2,
        stops_required=len(plan_stops),
        total_liters_filled=total_filled_l,
        total_trip_fuel_cost_eur=total_fuel_eur,
        total_trip_net_cost_eur=total_net_eur,
        total_estimated_savings_eur=total_savings_eur,
        google_maps_itinerary_url=g_itin_url,
        apple_maps_itinerary_url=a_itin_url,
        brand_filter_applied=brand_filter_applied,
        stations_excluded_by_brand=stations_excluded_by_brand,
        brand_discounts_applied=dict(brand_discounts_applied or {}),
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=list(toll_roads),
        corridor_avg_price_eur_l=avg_price,
        candidate_count=len(candidates),
        best_stop=plan_stops[0] if plan_stops else None,
        stops=plan_stops,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


def optimize_fuel_stops(
    *,
    origin: GeoPoint,
    destination: GeoPoint,
    fuel_type: FuelType,
    base_distance_km: Decimal,
    base_duration_min: Decimal,
    liters_to_refuel: Decimal,
    consumption_l_per_100km: Decimal,
    candidates: Sequence[StationCandidate],
    remaining_range_km: Decimal | None = None,
    range_safety_margin: Decimal = _DEFAULT_RANGE_MARGIN,
    tank_capacity_l: Decimal | None = None,
    initial_fuel_pct: Decimal | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
    time_value_eur_h: Decimal = Decimal("0.00"),
    stop_friction_eur: Decimal = _DEFAULT_STOP_FRICTION_EUR,
    max_itinerary_stops: int | None = None,
    corridor_avg_price_eur_l: Decimal | None = None,
    max_stops: int = 5,
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    brand_filter_applied: str | None = None,
    stations_excluded_by_brand: int = 0,
    brand_discounts_applied: dict[str, str] | None = None,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    has_toll: bool | None = None,
    toll_km: Decimal | None = None,
    toll_roads: Sequence[str] = (),
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> FuelRouteOptimizationResult:
    """Evalúa y ordena gasolineras (1 parada retrocompatible o multi-parada DP si hay depósito)."""
    if tank_capacity_l is not None:
        return optimize_fuel_multistop(
            origin=origin,
            destination=destination,
            fuel_type=fuel_type,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            tank_capacity_l=tank_capacity_l,
            consumption_l_per_100km=consumption_l_per_100km,
            candidates=candidates,
            initial_fuel_pct=(
                initial_fuel_pct if initial_fuel_pct is not None else _DEFAULT_INITIAL_FUEL_PCT
            ),
            reserve_margin_pct=(
                reserve_margin_pct
                if reserve_margin_pct is not None
                else _DEFAULT_RESERVE_MARGIN_PCT
            ),
            arrival_fuel_pct=(
                arrival_fuel_pct if arrival_fuel_pct is not None else _DEFAULT_ARRIVAL_FUEL_PCT
            ),
            time_value_eur_h=time_value_eur_h,
            stop_friction_eur=stop_friction_eur,
            max_stops=max_itinerary_stops,
            corridor_avg_price_eur_l=corridor_avg_price_eur_l,
            max_optional_stops=max_stops,
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            brand_filter_applied=brand_filter_applied,
            stations_excluded_by_brand=stations_excluded_by_brand,
            brand_discounts_applied=brand_discounts_applied,
            round_trip=round_trip,
            round_trip_turnaround=round_trip_turnaround,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=toll_roads,
            via_points=via_points,
            via_progresses=via_progresses,
            extra_assumptions=extra_assumptions,
            extra_warnings=extra_warnings,
        )

    toll_assumptions, toll_warnings = build_toll_notices(
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=toll_roads,
    )
    assumptions = [
        f"Valor del tiempo aplicado en el desvío: {time_value_eur_h:.2f} EUR/h.",
        *toll_assumptions,
        *extra_assumptions,
    ]
    warnings = [*toll_warnings, *extra_warnings]

    if not candidates:
        warnings.append("No se encontraron gasolineras candidatas en el corredor de la ruta.")
        return FuelRouteOptimizationResult(
            origin=origin,
            destination=destination,
            fuel_type=fuel_type,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            liters_to_refuel=liters_to_refuel,
            consumption_l_per_100km=consumption_l_per_100km,
            remaining_range_km=remaining_range_km,
            is_multistop=False,
            stops_required=0,
            brand_filter_applied=brand_filter_applied,
            stations_excluded_by_brand=stations_excluded_by_brand,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=list(toll_roads),
            corridor_avg_price_eur_l=Decimal("0.0000"),
            candidate_count=0,
            best_stop=None,
            stops=[],
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    avg_price = (
        corridor_avg_price_eur_l.quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
        if corridor_avg_price_eur_l is not None
        else (
            sum((c.price_eur_l for c in candidates), Decimal("0")) / Decimal(len(candidates))
        ).quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
    )

    reachable: list[StationCandidate]
    if remaining_range_km is not None:
        safe_limit_km = (remaining_range_km * range_safety_margin).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
        assumptions.append(
            f"Margen de autonomía aplicado ({range_safety_margin:.0%}): "
            f"estaciones a <= {safe_limit_km} km del origen."
        )
        reachable = [c for c in candidates if c.distance_from_origin_km <= safe_limit_km]
    else:
        reachable = list(candidates)

    if not reachable:
        warnings.append(
            "Ninguna estación candidata entra dentro del margen seguro de autonomía restante."
        )
        return FuelRouteOptimizationResult(
            origin=origin,
            destination=destination,
            fuel_type=fuel_type,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            liters_to_refuel=liters_to_refuel,
            consumption_l_per_100km=consumption_l_per_100km,
            remaining_range_km=remaining_range_km,
            is_multistop=False,
            stops_required=0,
            brand_filter_applied=brand_filter_applied,
            stations_excluded_by_brand=stations_excluded_by_brand,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=list(toll_roads),
            corridor_avg_price_eur_l=avg_price,
            candidate_count=len(candidates),
            best_stop=None,
            stops=[],
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    scored: list[tuple[Decimal, Decimal, Decimal, str, StationCandidate]] = []
    for cand in reachable:
        net_c = _score_stop_decimal(
            cand=cand,
            liters_for_cost=liters_to_refuel,
            consumption_l_per_100km=consumption_l_per_100km,
            time_value_eur_h=time_value_eur_h,
            multistop_tank_mode=False,
        )
        scored.append((net_c, cand.extra_km, cand.extra_min, cand.station_id, cand))
    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    ranked: list[RankedFuelStop] = []
    for idx, (_, _, _, _, cand) in enumerate(scored[:max_stops], start=1):
        stop_obj, apple_warning = _build_ranked_stop(
            rank=idx,
            cand=cand,
            origin=origin,
            destination=destination,
            liters_for_cost=liters_to_refuel,
            consumption_l_per_100km=consumption_l_per_100km,
            time_value_eur_h=time_value_eur_h,
            avg_price=avg_price,
            multistop_tank_mode=False,
            round_trip=round_trip,
            round_trip_turnaround=round_trip_turnaround,
            avoid_tolls=avoid_tolls,
            via_points=via_points,
            via_progresses=via_progresses,
        )
        if apple_warning not in warnings:
            warnings.append(apple_warning)
        ranked.append(stop_obj)

    if time_value_eur_h == Decimal("0") and len(ranked) >= 2:
        extra_time_diff = ranked[0].extra_min - ranked[1].extra_min
        net_savings_diff = ranked[1].net_cost_eur - ranked[0].net_cost_eur
        if extra_time_diff > Decimal("10") and net_savings_diff < Decimal("0.50"):
            warnings.append(
                f"Desvío desproporcionado en opción #1 ({ranked[0].rotulo}): añade "
                f"+{extra_time_diff:.1f} min frente a la #2 ({ranked[1].rotulo}) para ahorrar solo "
                f"{net_savings_diff:.2f} € netos. Revisa la #2 o indica --valor-tiempo."
            )

    if APPLE_MAPS_MULTISTOP_WARNING not in warnings:
        warnings.append(APPLE_MAPS_MULTISTOP_WARNING)

    best = ranked[0] if ranked else None
    g_it_url: str | None = best.google_maps_url if best is not None else None
    a_it_url: str | None = best.apple_maps_url if best is not None else None
    if best is not None and via_points:
        best_pt = GeoPoint(lat=best.lat, lon=best.lon, label=best.rotulo)
        if round_trip and round_trip_turnaround is not None:
            half_progs = [p / Decimal("2") for p in via_progresses]
            if best.leg_direction == "return":
                mid_wps = [
                    *via_points,
                    round_trip_turnaround,
                    *_interleave_via_and_stops(
                        list(reversed(via_points)),
                        [Decimal("1") - p for p in reversed(half_progs)],
                        [(best.route_progress, best_pt)],
                    ),
                ]
            else:
                mid_wps = [
                    *_interleave_via_and_stops(
                        via_points,
                        half_progs,
                        [(best.route_progress, best_pt)],
                    ),
                    round_trip_turnaround,
                    *reversed(via_points),
                ]
            g_it_url = build_google_maps_multistop_url(
                origin, origin, mid_wps, avoid_tolls=avoid_tolls
            )
            a_it_url, _ = build_apple_maps_multistop_url(
                origin, origin, mid_wps, avoid_tolls=avoid_tolls
            )
        else:
            ordered_mid = _interleave_via_and_stops(
                via_points, via_progresses, [(best.route_progress, best_pt)]
            )
            g_it_url = build_google_maps_multistop_url(
                origin, destination, ordered_mid, avoid_tolls=avoid_tolls
            )
            a_it_url, _ = build_apple_maps_multistop_url(
                origin, destination, ordered_mid, avoid_tolls=avoid_tolls
            )
    return FuelRouteOptimizationResult(
        origin=origin,
        destination=destination,
        via_points=list(via_points),
        fuel_type=fuel_type,
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        liters_to_refuel=liters_to_refuel,
        consumption_l_per_100km=consumption_l_per_100km,
        remaining_range_km=remaining_range_km,
        is_multistop=False,
        stops_required=1 if best is not None else 0,
        total_liters_filled=liters_to_refuel if best is not None else Decimal("0.000"),
        total_trip_fuel_cost_eur=best.refuel_cost_eur if best is not None else Decimal("0.00"),
        total_trip_net_cost_eur=best.net_cost_eur if best is not None else Decimal("0.00"),
        total_estimated_savings_eur=(
            best.estimated_savings_eur if best is not None else Decimal("0.00")
        ),
        google_maps_itinerary_url=g_it_url,
        apple_maps_itinerary_url=a_it_url,
        brand_filter_applied=brand_filter_applied,
        stations_excluded_by_brand=stations_excluded_by_brand,
        brand_discounts_applied=dict(brand_discounts_applied or {}),
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=list(toll_roads),
        corridor_avg_price_eur_l=avg_price,
        candidate_count=len(candidates),
        best_stop=best,
        stops=ranked,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


def optimize_nearby_fuel(
    *,
    location: GeoPoint,
    fuel_type: FuelType,
    liters_to_refuel: Decimal,
    consumption_l_per_100km: Decimal,
    radius_km: Decimal,
    candidates: Sequence[StationCandidate],
    one_way_detour: bool = False,
    time_value_eur_h: Decimal = Decimal("0.00"),
    top_n: int = 5,
    area_avg_price_eur_l: Decimal | None = None,
    brand_filter_applied: str | None = None,
    stations_excluded_by_brand: int = 0,
    brand_discounts_applied: dict[str, str] | None = None,
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> NearbyFuelResult:
    """Rankea gasolineras cercanas por coste neto real (ida y vuelta 2x o solo ida)."""
    if liters_to_refuel <= Decimal("0"):
        raise FuelError("Los litros a repostar (--litros) deben ser mayores que 0.")
    if consumption_l_per_100km <= Decimal("0"):
        raise FuelError("El consumo (--consumo) debe ser mayor que 0.")
    if radius_km <= Decimal("0"):
        raise FuelError("El radio de búsqueda (--radio-km) debe ser mayor que 0.")
    if top_n < 1:
        raise FuelError("El parámetro --top debe ser mayor o igual que 1.")

    detour_mode = "solo ida (1x)" if one_way_detour else "ida y vuelta (2x)"
    assumptions = [
        f"Búsqueda local en radio {radius_km:.1f} km desde {location.label or 'ubicación'} "
        f"({liters_to_refuel} L, consumo {consumption_l_per_100km} L/100km, desvío {detour_mode}).",
        f"Valor del tiempo aplicado en el desvío: {time_value_eur_h:.2f} EUR/h.",
        *extra_assumptions,
    ]
    warnings = list(extra_warnings)

    if not candidates:
        raise FuelError(
            f"No se encontraron gasolineras {fuel_type} en un radio de {radius_km:.1f} km. "
            "Prueba a ampliar --radio-km o relajar los filtros de marca."
        )

    avg_price = (
        area_avg_price_eur_l.quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
        if area_avg_price_eur_l is not None
        else (
            sum((c.price_eur_l for c in candidates), Decimal("0")) / Decimal(len(candidates))
        ).quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
    )

    evaluated: list[RankedFuelStop] = []
    for cand in candidates:
        stop_pt = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.rotulo)
        detour_fuel_l = ((cand.extra_km / _HUNDRED) * consumption_l_per_100km).quantize(
            _LITERS_QUANT, rounding=ROUND_HALF_UP
        )
        refuel_cost_eur = round_eur(liters_to_refuel * cand.price_eur_l)
        detour_fuel_cost_eur = round_eur(detour_fuel_l * cand.price_eur_l)
        time_penalty_eur = round_eur((cand.extra_min / _SIXTY) * time_value_eur_h)
        net_cost_eur = refuel_cost_eur + detour_fuel_cost_eur + time_penalty_eur
        baseline_eur = round_eur(liters_to_refuel * avg_price)
        estimated_savings_eur = round_eur(baseline_eur - net_cost_eur)
        google_url = build_google_maps_multistop_url(location, stop_pt, ())
        apple_url, apple_warn = build_apple_maps_multistop_url(location, stop_pt, ())
        if apple_warn not in warnings:
            warnings.append(apple_warn)
        evaluated.append(
            RankedFuelStop(
                rank=0,
                station_id=cand.station_id,
                rotulo=cand.rotulo,
                municipality=cand.municipality,
                province=cand.province,
                address=cand.address,
                schedule=cand.schedule,
                lat=cand.lat,
                lon=cand.lon,
                price_eur_l=cand.price_eur_l,
                pump_price_eur_l=cand.pump_price_eur_l or cand.price_eur_l,
                discount_applied_eur_l=cand.discount_applied_eur_l,
                effective_price_eur_l=cand.price_eur_l,
                distance_straight_km=cand.distance_from_origin_km,
                route_progress=cand.route_progress,
                distance_from_origin_km=cand.distance_from_origin_km,
                extra_km=cand.extra_km,
                extra_min=cand.extra_min,
                refuel_cost_eur=refuel_cost_eur,
                detour_fuel_l=detour_fuel_l,
                detour_fuel_cost_eur=detour_fuel_cost_eur,
                time_penalty_eur=time_penalty_eur,
                net_cost_eur=net_cost_eur,
                estimated_savings_eur=estimated_savings_eur,
                google_maps_url=google_url,
                apple_maps_url=apple_url,
            )
        )

    evaluated.sort(key=lambda s: (s.net_cost_eur, s.extra_km, s.extra_min, s.station_id))
    ranked = [
        s.model_copy(update={"rank": idx}) for idx, s in enumerate(evaluated[:top_n], start=1)
    ]
    return NearbyFuelResult(
        location=location,
        fuel_type=fuel_type,
        liters_to_refuel=liters_to_refuel,
        consumption_l_per_100km=consumption_l_per_100km,
        radius_km=radius_km,
        one_way_detour=one_way_detour,
        time_value_eur_h=time_value_eur_h,
        brand_filter_applied=brand_filter_applied,
        stations_excluded_by_brand=stations_excluded_by_brand,
        brand_discounts_applied=dict(brand_discounts_applied or {}),
        area_avg_price_eur_l=avg_price,
        candidate_count=len(candidates),
        best_stop=ranked[0] if ranked else None,
        stops=ranked,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


def estimate_trip_fuel_requirements(
    *,
    distance_km: Decimal,
    consumption_l_per_100km: Decimal,
    tank_capacity_l: Decimal | None = None,
    initial_fuel_pct: Decimal | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
) -> tuple[Decimal, int | None]:
    """Calcula litros estimados del trayecto y paradas mínimas (si se conoce depósito)."""
    trip_l = (distance_km / _HUNDRED) * consumption_l_per_100km
    est_liters = trip_l.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if tank_capacity_l is None:
        return est_liters, None
    init_pct = initial_fuel_pct if initial_fuel_pct is not None else _DEFAULT_INITIAL_FUEL_PCT
    res_pct = Decimal(
        reserve_margin_pct if reserve_margin_pct is not None else _DEFAULT_RESERVE_MARGIN_PCT
    )
    arr_pct = Decimal(
        arrival_fuel_pct if arrival_fuel_pct is not None else _DEFAULT_ARRIVAL_FUEL_PCT
    )
    init_l = (tank_capacity_l * init_pct) / _HUNDRED
    arr_l = (tank_capacity_l * arr_pct) / _HUNDRED
    deficit = trip_l + arr_l - init_l
    if deficit <= Decimal("0"):
        return est_liters, 0
    usable_l = (tank_capacity_l * (_HUNDRED - res_pct)) / _HUNDRED
    if usable_l <= Decimal("0"):
        return est_liters, None
    min_stops = max(1, int((deficit / usable_l).to_integral_value(rounding=ROUND_CEILING)))
    return est_liters, min_stops


def build_degraded_fuel_route_result(
    *,
    origin: GeoPoint,
    destination: GeoPoint,
    fuel_type: FuelType,
    base_distance_km: Decimal,
    base_duration_min: Decimal,
    liters_to_refuel: Decimal,
    consumption_l_per_100km: Decimal,
    degraded_reason: str,
    source: str,
    waypoints: Sequence[GeoPoint] = (),
    remaining_range_km: Decimal | None = None,
    tank_capacity_l: Decimal | None = None,
    initial_fuel_pct: Decimal | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
    brand_filter_applied: str | None = None,
    brand_discounts_applied: dict[str, str] | None = None,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    has_toll: bool | None = None,
    toll_km: Decimal | None = None,
    toll_roads: Sequence[str] = (),
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> FuelRouteOptimizationResult:
    """Construye una ruta degradada válida sin precios inventados cuando MITECO no responde."""
    est_liters, min_stops = estimate_trip_fuel_requirements(
        distance_km=base_distance_km,
        consumption_l_per_100km=consumption_l_per_100km,
        tank_capacity_l=tank_capacity_l,
        initial_fuel_pct=initial_fuel_pct,
        reserve_margin_pct=reserve_margin_pct,
        arrival_fuel_pct=arrival_fuel_pct,
    )
    if round_trip and round_trip_turnaround is not None:
        rt_wps = [*waypoints, round_trip_turnaround, *reversed(waypoints)]
        g_url = build_google_maps_multistop_url(origin, origin, rt_wps, avoid_tolls=avoid_tolls)
        a_url, apple_warn = build_apple_maps_multistop_url(
            origin, origin, rt_wps, avoid_tolls=avoid_tolls
        )
        include_apple_warn = True
    else:
        g_url = build_google_maps_multistop_url(
            origin, destination, waypoints, avoid_tolls=avoid_tolls
        )
        a_url, apple_warn = build_apple_maps_multistop_url(
            origin, destination, waypoints, avoid_tolls=avoid_tolls
        )
        include_apple_warn = bool(waypoints)

    toll_assumptions, toll_warnings = build_toll_notices(
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=toll_roads,
    )
    assumptions = [
        f"Consumo estimado del trayecto ({consumption_l_per_100km} L/100km): {est_liters:.2f} L.",
        *toll_assumptions,
        *extra_assumptions,
    ]
    if min_stops is not None:
        assumptions.append(
            f"Paradas mínimas estimadas por depósito ({tank_capacity_l} L): {min_stops}."
        )
    warnings = [*toll_warnings, *extra_warnings]
    if include_apple_warn and apple_warn not in warnings:
        warnings.append(apple_warn)

    return FuelRouteOptimizationResult(
        origin=origin,
        destination=destination,
        via_points=list(waypoints),
        fuel_type=fuel_type,
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        liters_to_refuel=liters_to_refuel,
        consumption_l_per_100km=consumption_l_per_100km,
        remaining_range_km=remaining_range_km,
        tank_capacity_l=tank_capacity_l,
        initial_fuel_pct=initial_fuel_pct,
        reserve_margin_pct=reserve_margin_pct,
        arrival_fuel_pct=arrival_fuel_pct,
        is_multistop=False,
        stops_required=min_stops if min_stops is not None else 0,
        total_liters_filled=Decimal("0.000"),
        total_trip_fuel_cost_eur=None,
        total_trip_net_cost_eur=None,
        total_estimated_savings_eur=None,
        estimated_trip_liters=est_liters,
        min_stops_estimate=min_stops,
        google_maps_itinerary_url=g_url,
        apple_maps_itinerary_url=a_url,
        brand_filter_applied=brand_filter_applied,
        stations_excluded_by_brand=0,
        brand_discounts_applied=dict(brand_discounts_applied or {}),
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=list(toll_roads),
        corridor_avg_price_eur_l=None,
        candidate_count=0,
        best_stop=None,
        stops=[],
        data_freshness=None,
        source=source,
        degraded_mode=True,
        degraded_reason=degraded_reason,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


__all__ = [
    "build_degraded_fuel_route_result",
    "estimate_trip_fuel_requirements",
    "optimize_fuel_multistop",
    "optimize_fuel_stops",
    "optimize_nearby_fuel",
]
