"""Optimizador determinista (Decimal) de rutas EV (0, 1 o N paradas DC) con curva por tramos."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from peseta_core.ev.models import (
    EvChargerCandidate,
    EvRouteError,
    EvRouteOptimizationResult,
    EvVsCombustionComparison,
    RankedEvStop,
    _normalize_operator_key,
)
from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel.maps import (
    build_apple_maps_dir_url,
    build_apple_maps_multistop_url,
    build_google_maps_dir_url,
    build_google_maps_multistop_url,
)
from peseta_core.fuel.models import GeoPoint, build_toll_notices

_HUNDRED = Decimal("100")
_SIXTY = Decimal("60")
_TWO = Decimal("2")
_KWH_QUANT = Decimal("0.01")
_MIN_QUANT = Decimal("0.1")
_PCT_QUANT = Decimal("0.1")
_KW_QUANT = Decimal("0.1")
_FACTOR_QUANT = Decimal("0.01")
_LITERS_QUANT = Decimal("0.01")
_KM_QUANT = Decimal("0.01")

# Factores realistas de curva de carga DC por tramos de SoC:
# - 0-60%: meseta de potencia sostenida (0.85)
# - 60-80%: taper intermedio (0.60)
# - 80-95%: taper acusado (0.30)
# - 95-100%: carga final muy lenta / trickle (0.12)
DC_CURVE_FACTOR_0_TO_60 = Decimal("0.85")
DC_CURVE_FACTOR_60_TO_80 = Decimal("0.60")
DC_CURVE_FACTOR_80_TO_95 = Decimal("0.30")
DC_CURVE_FACTOR_95_TO_100 = Decimal("0.12")
DC_CURVE_BANDS: tuple[tuple[Decimal, Decimal, Decimal], ...] = (
    (Decimal("0"), Decimal("60"), DC_CURVE_FACTOR_0_TO_60),
    (Decimal("60"), Decimal("80"), DC_CURVE_FACTOR_60_TO_80),
    (Decimal("80"), Decimal("95"), DC_CURVE_FACTOR_80_TO_95),
    (Decimal("95"), Decimal("100"), DC_CURVE_FACTOR_95_TO_100),
)

# Constantes heredadas mantenidas por compatibilidad de API pública.
DC_CURVE_FACTOR_TO_80 = Decimal("0.75")
DC_CURVE_FACTOR_80_TO_90 = Decimal("0.35")

PRIMARY_TARGET_SOC_CAP_PCT = Decimal("80")
EXTENDED_TARGET_SOC_CAP_PCT = Decimal("90")
MAX_TARGET_SOC_CAP_PCT = Decimal("95")
DEFAULT_STOP_RESERVE_FLOOR_PCT = Decimal("10")

_MAX_DP_NODES = 80
_MAX_DP_BUCKETS = 20
_MAX_PLAN_STOPS = 8
_DP_SOC_BUCKET_STEP = 5.0
_DP_TARGET_GRID: tuple[float, ...] = (60.0, 70.0, 75.0, 80.0, 85.0, 90.0, 95.0)
_DEDUP_DIST_M = 80.0
_MIN_STEP_CAP_KM = Decimal("15")


def compute_dc_charging_metrics(
    *,
    bateria_kwh: Decimal,
    arrival_soc_pct: Decimal,
    target_soc_pct: Decimal,
    charger_power_kw: Decimal,
    car_max_dc_kw: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Calcula `(energy_added_kwh, charging_min, effective_power_kw, curve_factor)`.

    Integra la curva DC realista en 4 tramos: 0-60% (0,85), 60-80% (0,60),
    80-95% (0,30) y 95-100% (0,12).
    """
    if charger_power_kw <= Decimal("0") or car_max_dc_kw <= Decimal("0"):
        raise EvRouteError(
            "La potencia del cargador y del vehículo deben ser mayores que 0 kW.",
            code="INVALID_EV_PARAMS",
        )
    peak_kw = min(charger_power_kw, car_max_dc_kw)
    if target_soc_pct <= arrival_soc_pct:
        eff = (peak_kw * DC_CURVE_FACTOR_0_TO_60).quantize(_KW_QUANT, rounding=ROUND_HALF_UP)
        return Decimal("0.00"), Decimal("0.0"), eff, DC_CURVE_FACTOR_0_TO_60

    energy_raw = bateria_kwh * (target_soc_pct - arrival_soc_pct) / _HUNDRED
    energy_added_kwh = energy_raw.quantize(_KWH_QUANT, rounding=ROUND_HALF_UP)

    hours = Decimal("0")
    for lo, hi, factor in DC_CURVE_BANDS:
        band_lo = max(arrival_soc_pct, lo)
        band_hi = min(target_soc_pct, hi)
        if band_hi > band_lo:
            band_kwh = bateria_kwh * (band_hi - band_lo) / _HUNDRED
            hours += band_kwh / (peak_kw * factor)

    charging_min = (hours * _SIXTY).quantize(_MIN_QUANT, rounding=ROUND_HALF_UP)
    eff_kw_raw = energy_raw / hours if hours > Decimal("0") else peak_kw * DC_CURVE_FACTOR_0_TO_60
    effective_power_kw = eff_kw_raw.quantize(_KW_QUANT, rounding=ROUND_HALF_UP)
    curve_factor = (eff_kw_raw / peak_kw).quantize(_FACTOR_QUANT, rounding=ROUND_HALF_UP)
    return energy_added_kwh, charging_min, effective_power_kw, curve_factor


_NUM_SOC_BUCKETS = int(100.0 / _DP_SOC_BUCKET_STEP) + 2  # 0..100+ safety slot

# Factores inversos precalculados de la curva DC de 4 tramos para tiempo acumulado O(1).
_INV_0_60 = 1.0 / 0.85
_INV_60_80 = 1.0 / 0.60
_INV_80_95 = 1.0 / 0.30
_INV_95_100 = 1.0 / 0.12
_CUM_60 = 60.0 * _INV_0_60
_CUM_80 = _CUM_60 + 20.0 * _INV_60_80
_CUM_95 = _CUM_80 + 15.0 * _INV_80_95


def _unit_cum_time(soc: float) -> float:
    """Tiempo acumulado normalizado de 0% a `soc` (multiplicar por batt_kwh * 0.6 / peak_kw)."""
    if soc <= 0.0:
        return 0.0
    if soc <= 60.0:
        return soc * _INV_0_60
    if soc <= 80.0:
        return _CUM_60 + (soc - 60.0) * _INV_60_80
    if soc <= 95.0:
        return _CUM_80 + (soc - 80.0) * _INV_80_95
    return _CUM_95 + (soc - 95.0) * _INV_95_100


_UNIT_T_GRID: tuple[tuple[float, float], ...] = tuple(
    (g, _unit_cum_time(g)) for g in _DP_TARGET_GRID
)


def _charging_min_float(
    batt_kwh: float,
    arr_soc: float,
    tgt_soc: float,
    peak_kw: float,
) -> float:
    """Versión float rápida (prefijo O(1)) de la curva DC de 4 tramos para búsqueda DP."""
    if tgt_soc <= arr_soc or peak_kw <= 0.0:
        return 0.0
    return (_unit_cum_time(tgt_soc) - _unit_cum_time(arr_soc)) * (batt_kwh * 0.6 / peak_kw)


def _local_distance_m(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    cos_lat = math.cos(math.radians((lat_a + lat_b) * 0.5))
    dlat = (lat_a - lat_b) * 111_320.0
    dlon = (lon_a - lon_b) * 111_320.0 * cos_lat
    return math.hypot(dlat, dlon)


def _deduplicate_ev_candidates(
    candidates: Sequence[EvChargerCandidate],
) -> list[EvChargerCandidate]:
    """Fusiona cargadores duplicados/colocalizados conservando mejor potencia/precio/fuente."""
    ordered = sorted(
        candidates,
        key=lambda c: (
            0 if c.price_source == "reve_live" else 1,
            -c.max_power_kw,
            c.price_eur_kwh,
            c.extra_km,
            c.charger_id,
        ),
    )
    kept: list[EvChargerCandidate] = []
    kept_ops: list[str] = []
    for cand in ordered:
        op_key = _normalize_operator_key(cand.operator)
        is_dup = False
        for existing, ex_op in zip(kept, kept_ops, strict=True):
            if abs(cand.lat - existing.lat) > 0.001 or abs(cand.lon - existing.lon) > 0.0015:
                continue
            dist_m = _local_distance_m(cand.lat, cand.lon, existing.lat, existing.lon)
            if dist_m > _DEDUP_DIST_M:
                continue
            same_op = bool(
                op_key
                and ex_op
                and (
                    op_key == ex_op
                    or (len(op_key) >= 4 and op_key in ex_op)
                    or (len(ex_op) >= 4 and ex_op in op_key)
                )
            )
            if same_op:
                is_dup = True
                break
        if not is_dup:
            kept.append(cand)
            kept_ops.append(op_key)
    return kept


def _select_dp_candidates(
    candidates: Sequence[EvChargerCandidate],
    *,
    base_distance_km: Decimal,
    max_nodes: int = _MAX_DP_NODES,
) -> list[EvChargerCandidate]:
    """Deduplica y selecciona hasta `max_nodes` nodos Pareto repartidos por el corredor."""
    deduped = _deduplicate_ev_candidates(candidates)
    if len(deduped) <= max_nodes:
        return sorted(
            deduped,
            key=lambda c: (
                c.distance_from_origin_km,
                c.extra_km,
                c.price_eur_kwh,
                -c.max_power_kw,
                c.charger_id,
            ),
        )

    bucket_count = _MAX_DP_BUCKETS
    per_bucket = max(1, max_nodes // bucket_count)
    dist_span = float(max(Decimal("1"), base_distance_km))
    buckets: list[list[EvChargerCandidate]] = [[] for _ in range(bucket_count)]
    for cand in deduped:
        ratio = min(0.9999, max(0.0, float(cand.distance_from_origin_km) / dist_span))
        idx = int(ratio * bucket_count)
        buckets[idx].append(cand)

    selected: list[EvChargerCandidate] = []
    selected_ids: set[str] = set()
    for bucket in buckets:
        if not bucket:
            continue
        by_cheap = sorted(bucket, key=lambda c: (c.price_eur_kwh, c.extra_km, -c.max_power_kw))
        by_fast = sorted(bucket, key=lambda c: (-c.max_power_kw, c.extra_km, c.price_eur_kwh))
        by_detour = sorted(bucket, key=lambda c: (c.extra_km, c.price_eur_kwh, -c.max_power_kw))
        by_live = sorted(
            bucket,
            key=lambda c: (
                0 if c.price_source == "reve_live" else 1,
                c.price_eur_kwh,
                -c.max_power_kw,
            ),
        )
        diverse_pool = [by_cheap[0], by_fast[0], by_detour[0], by_live[0], *by_cheap]
        added_here = 0
        for cand in diverse_pool:
            if cand.charger_id in selected_ids:
                continue
            selected.append(cand)
            selected_ids.add(cand.charger_id)
            added_here += 1
            if added_here >= per_bucket or len(selected) >= max_nodes:
                break

    if len(selected) < max_nodes:
        for cand in sorted(
            deduped,
            key=lambda c: (c.extra_km, c.price_eur_kwh, -c.max_power_kw, c.charger_id),
        ):
            if cand.charger_id not in selected_ids:
                selected.append(cand)
                selected_ids.add(cand.charger_id)
                if len(selected) >= max_nodes:
                    break

    return sorted(
        selected,
        key=lambda c: (
            c.distance_from_origin_km,
            c.extra_km,
            c.price_eur_kwh,
            -c.max_power_kw,
            c.charger_id,
        ),
    )


def build_combustion_comparison(
    *,
    base_distance_km: Decimal,
    trip_energy_kwh: Decimal,
    fast_charge_kwh: Decimal,
    fast_charge_cost_eur: Decimal,
    home_electricity_price_eur_kwh: Decimal,
    combustion_fuel_type: str,
    combustion_consumption_l_100km: Decimal,
    combustion_price_eur_l: Decimal,
) -> EvVsCombustionComparison:
    """Compara el coste total del trayecto en EV (casa + carga rápida) frente a combustión."""
    ev_trip_kwh = trip_energy_kwh.quantize(_KWH_QUANT, rounding=ROUND_HALF_UP)
    ev_fast_kwh = fast_charge_kwh.quantize(_KWH_QUANT, rounding=ROUND_HALF_UP)
    ev_home_kwh = max(Decimal("0.00"), ev_trip_kwh - ev_fast_kwh).quantize(
        _KWH_QUANT, rounding=ROUND_HALF_UP
    )
    ev_home_cost = round_eur(ev_home_kwh * home_electricity_price_eur_kwh)
    ev_fast_cost = round_eur(fast_charge_cost_eur)
    ev_total = ev_home_cost + ev_fast_cost

    comb_liters = ((base_distance_km / _HUNDRED) * combustion_consumption_l_100km).quantize(
        _LITERS_QUANT, rounding=ROUND_HALF_UP
    )
    comb_total = round_eur(comb_liters * combustion_price_eur_l)

    if base_distance_km > Decimal("0"):
        ev_per_100 = round_eur((ev_total / base_distance_km) * _HUNDRED)
        comb_per_100 = round_eur((comb_total / base_distance_km) * _HUNDRED)
    else:
        ev_per_100 = Decimal("0.00")
        comb_per_100 = Decimal("0.00")

    savings = round_eur(comb_total - ev_total)
    savings_pct = (
        ((savings / comb_total) * _HUNDRED).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
        if comb_total > Decimal("0")
        else Decimal("0.0")
    )

    return EvVsCombustionComparison(
        ev_trip_energy_kwh=ev_trip_kwh,
        ev_home_energy_kwh=ev_home_kwh,
        ev_home_price_eur_kwh=home_electricity_price_eur_kwh,
        ev_home_cost_eur=ev_home_cost,
        ev_fast_charge_kwh=ev_fast_kwh,
        ev_fast_charge_cost_eur=ev_fast_cost,
        ev_total_trip_cost_eur=ev_total,
        ev_cost_per_100km_eur=ev_per_100,
        combustion_fuel_type=combustion_fuel_type,
        combustion_consumption_l_100km=combustion_consumption_l_100km,
        combustion_price_eur_l=combustion_price_eur_l,
        combustion_total_liters=comb_liters,
        combustion_total_trip_cost_eur=comb_total,
        combustion_cost_per_100km_eur=comb_per_100,
        ev_savings_eur=savings,
        ev_savings_pct=savings_pct,
    )


def _score_single_stop_decimal(
    *,
    cand: EvChargerCandidate,
    base_distance_km: Decimal,
    bateria_kwh: Decimal,
    consumo_ev_kwh_100km: Decimal,
    potencia_max_dc_kw: Decimal,
    initial_energy_kwh: Decimal,
    stop_reserve_pct: Decimal,
    dest_min_kwh: Decimal,
    valor_tiempo_eur_h: Decimal,
) -> tuple[Decimal, Decimal, Decimal, str, EvChargerCandidate] | None:
    """Evalúa factibilidad y coste neto exacto en Decimal sin construir Pydantic ni URLs."""
    half_detour_km = cand.extra_km / _TWO
    leg1_km = cand.distance_from_origin_km + half_detour_km
    leg2_km = max(Decimal("0"), base_distance_km - cand.distance_from_origin_km) + half_detour_km

    leg1_kwh = (leg1_km / _HUNDRED) * consumo_ev_kwh_100km
    arrival_kwh = initial_energy_kwh - leg1_kwh
    arrival_soc_raw = (arrival_kwh / bateria_kwh) * _HUNDRED
    if arrival_soc_raw < stop_reserve_pct:
        return None

    leg2_kwh = (leg2_km / _HUNDRED) * consumo_ev_kwh_100km
    required_depart_kwh = leg2_kwh + dest_min_kwh
    required_depart_soc_raw = (required_depart_kwh / bateria_kwh) * _HUNDRED
    if required_depart_soc_raw > MAX_TARGET_SOC_CAP_PCT:
        return None

    target_soc_raw = max(arrival_soc_raw, required_depart_soc_raw)
    energy_added_kwh, charging_min, _, _ = compute_dc_charging_metrics(
        bateria_kwh=bateria_kwh,
        arrival_soc_pct=arrival_soc_raw,
        target_soc_pct=target_soc_raw,
        charger_power_kw=cand.max_power_kw,
        car_max_dc_kw=potencia_max_dc_kw,
    )
    detour_energy_kwh = ((cand.extra_km / _HUNDRED) * consumo_ev_kwh_100km).quantize(
        _KWH_QUANT, rounding=ROUND_HALF_UP
    )
    route_charge_kwh = max(Decimal("0.00"), energy_added_kwh - detour_energy_kwh)
    charge_cost_eur = round_eur(route_charge_kwh * cand.price_eur_kwh)
    detour_energy_cost_eur = round_eur(detour_energy_kwh * cand.price_eur_kwh)
    total_stop_min = (charging_min + cand.extra_min).quantize(_MIN_QUANT, rounding=ROUND_HALF_UP)
    time_penalty_eur = round_eur((total_stop_min / _SIXTY) * valor_tiempo_eur_h)
    net_cost_eur = charge_cost_eur + detour_energy_cost_eur + time_penalty_eur
    return (net_cost_eur, total_stop_min, cand.extra_km, cand.charger_id, cand)


def _evaluate_single_stop_decimal(
    *,
    cand: EvChargerCandidate,
    origin: GeoPoint,
    destination: GeoPoint,
    base_distance_km: Decimal,
    bateria_kwh: Decimal,
    consumo_ev_kwh_100km: Decimal,
    potencia_max_dc_kw: Decimal,
    initial_energy_kwh: Decimal,
    stop_reserve_pct: Decimal,
    dest_min_kwh: Decimal,
    valor_tiempo_eur_h: Decimal,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
) -> tuple[RankedEvStop, str] | None:
    half_detour_km = cand.extra_km / _TWO
    leg1_km = cand.distance_from_origin_km + half_detour_km
    leg2_km = max(Decimal("0"), base_distance_km - cand.distance_from_origin_km) + half_detour_km

    leg1_kwh = (leg1_km / _HUNDRED) * consumo_ev_kwh_100km
    arrival_kwh = initial_energy_kwh - leg1_kwh
    arrival_soc_raw = (arrival_kwh / bateria_kwh) * _HUNDRED
    if arrival_soc_raw < stop_reserve_pct:
        return None

    leg2_kwh = (leg2_km / _HUNDRED) * consumo_ev_kwh_100km
    required_depart_kwh = leg2_kwh + dest_min_kwh
    required_depart_soc_raw = (required_depart_kwh / bateria_kwh) * _HUNDRED
    if required_depart_soc_raw > MAX_TARGET_SOC_CAP_PCT:
        return None

    target_soc_raw = max(arrival_soc_raw, required_depart_soc_raw)
    energy_added_kwh, charging_min, effective_kw, curve_factor = compute_dc_charging_metrics(
        bateria_kwh=bateria_kwh,
        arrival_soc_pct=arrival_soc_raw,
        target_soc_pct=target_soc_raw,
        charger_power_kw=cand.max_power_kw,
        car_max_dc_kw=potencia_max_dc_kw,
    )

    detour_energy_kwh = ((cand.extra_km / _HUNDRED) * consumo_ev_kwh_100km).quantize(
        _KWH_QUANT, rounding=ROUND_HALF_UP
    )
    route_charge_kwh = max(Decimal("0.00"), energy_added_kwh - detour_energy_kwh)
    charge_cost_eur = round_eur(route_charge_kwh * cand.price_eur_kwh)
    detour_energy_cost_eur = round_eur(detour_energy_kwh * cand.price_eur_kwh)
    total_stop_min = (charging_min + cand.extra_min).quantize(_MIN_QUANT, rounding=ROUND_HALF_UP)
    time_penalty_eur = round_eur((total_stop_min / _SIXTY) * valor_tiempo_eur_h)
    net_cost_eur = charge_cost_eur + detour_energy_cost_eur + time_penalty_eur

    depart_kwh = arrival_kwh + energy_added_kwh
    dest_soc_pct = (((depart_kwh - leg2_kwh) / bateria_kwh) * _HUNDRED).quantize(
        _PCT_QUANT, rounding=ROUND_HALF_UP
    )

    stop_point = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.name)
    if round_trip and round_trip_turnaround is not None:
        if via_points:
            half_progs = [p / _TWO for p in via_progresses]
            if cand.leg_direction == "return":
                rt_wps: list[GeoPoint] = [
                    *via_points,
                    round_trip_turnaround,
                    *_interleave_ev_via_and_stops(
                        list(reversed(via_points)),
                        [Decimal("1") - p for p in reversed(half_progs)],
                        [(cand.route_progress, stop_point)],
                    ),
                ]
            else:
                rt_wps = [
                    *_interleave_ev_via_and_stops(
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
        ordered_wps = _interleave_ev_via_and_stops(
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
        RankedEvStop(
            rank=0,
            charger_id=cand.charger_id,
            name=cand.name,
            operator=cand.operator,
            municipality=cand.municipality,
            province=cand.province,
            address=cand.address,
            lat=cand.lat,
            lon=cand.lon,
            max_power_kw=cand.max_power_kw,
            effective_power_kw=effective_kw,
            curve_factor=curve_factor,
            connector_type=cand.connector_type,
            price_eur_kwh=cand.price_eur_kwh,
            price_source=cand.price_source,
            leg_direction=cand.leg_direction,
            route_progress=cand.route_progress,
            distance_from_origin_km=cand.distance_from_origin_km,
            arrival_soc_pct=arrival_soc_raw.quantize(_PCT_QUANT, rounding=ROUND_HALF_UP),
            target_soc_pct=target_soc_raw.quantize(_PCT_QUANT, rounding=ROUND_HALF_UP),
            destination_soc_pct=dest_soc_pct,
            energy_added_kwh=energy_added_kwh,
            charging_min=charging_min,
            extra_km=cand.extra_km,
            extra_min=cand.extra_min,
            total_stop_min=total_stop_min,
            charge_cost_eur=charge_cost_eur,
            detour_energy_kwh=detour_energy_kwh,
            detour_energy_cost_eur=detour_energy_cost_eur,
            time_penalty_eur=time_penalty_eur,
            net_cost_eur=net_cost_eur,
            estimated_savings_eur=Decimal("0.00"),
            google_maps_url=google_url,
            apple_maps_url=apple_url,
        ),
        apple_warning,
    )


def _prune_dominated_states(
    bucket_map: dict[int, tuple[float, float, float, float, tuple[int, int, int] | None, float]],
) -> dict[int, tuple[float, float, float, float, tuple[int, int, int] | None, float]]:
    """Conserva solo estados no dominados en `(arr_soc >=, cost <=, stop_min <=)`."""
    if len(bucket_map) <= 1:
        return bucket_map
    # Recorrer de mayor SoC a menor: un estado con SoC menor solo aporta si es más barato o rápido
    kept: dict[int, tuple[float, float, float, float, tuple[int, int, int] | None, float]] = {}
    best_cost = float("inf")
    best_min = float("inf")
    for bucket in sorted(bucket_map, reverse=True):
        state = bucket_map[bucket]
        cost, stop_min = state[0], state[1]
        if cost < best_cost - 1e-6 or stop_min < best_min - 1e-6:
            kept[bucket] = state
            if cost < best_cost:
                best_cost = cost
            if stop_min < best_min:
                best_min = stop_min
    return kept


def _build_exact_itinerary(
    *,
    steps: Sequence[tuple[EvChargerCandidate, Decimal]],
    origin: GeoPoint,
    destination: GeoPoint,
    base_distance_km: Decimal,
    bateria_kwh: Decimal,
    consumo_ev_kwh_100km: Decimal,
    potencia_max_dc_kw: Decimal,
    soc_inicial_pct: Decimal,
    stop_reserve_pct: Decimal,
    margen_llegada_pct: Decimal,
    valor_tiempo_eur_h: Decimal,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
) -> (
    tuple[list[RankedEvStop], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal] | None
):
    """Reconstruye y verifica en Decimal exacto un itinerario multi-parada."""
    if not steps:
        return None
    cur_kwh = bateria_kwh * (soc_inicial_pct / _HUNDRED)
    prev_dist = Decimal("0")
    prev_half_detour = Decimal("0")
    ranked_stops: list[RankedEvStop] = []

    tot_energy = Decimal("0.00")
    tot_charge_min = Decimal("0.0")
    tot_detour_km = Decimal("0.00")
    tot_detour_min = Decimal("0.0")
    tot_charge_cost = Decimal("0.00")
    tot_net_cost = Decimal("0.00")
    last_dest_soc = Decimal("0.0")

    for idx, (cand, raw_target_soc) in enumerate(steps):
        half_detour = cand.extra_km / _TWO
        leg_in_km = (cand.distance_from_origin_km - prev_dist) + prev_half_detour + half_detour
        if leg_in_km < Decimal("0"):
            leg_in_km = Decimal("0")
        leg_in_kwh = (leg_in_km / _HUNDRED) * consumo_ev_kwh_100km
        arrival_kwh = cur_kwh - leg_in_kwh
        arrival_soc_raw = (arrival_kwh / bateria_kwh) * _HUNDRED
        if arrival_soc_raw < stop_reserve_pct:
            return None

        # Calcular SoC mínimo exacto para alcanzar el siguiente nodo (o destino)
        if idx + 1 < len(steps):
            nxt_cand = steps[idx + 1][0]
            leg_out_km = (
                (nxt_cand.distance_from_origin_km - cand.distance_from_origin_km)
                + half_detour
                + (nxt_cand.extra_km / _TWO)
            )
            required_arr_pct = stop_reserve_pct
        else:
            leg_out_km = (
                max(Decimal("0"), base_distance_km - cand.distance_from_origin_km) + half_detour
            )
            required_arr_pct = margen_llegada_pct

        leg_out_kwh = (leg_out_km / _HUNDRED) * consumo_ev_kwh_100km
        min_req_depart_soc = ((leg_out_kwh / bateria_kwh) * _HUNDRED) + required_arr_pct
        target_soc = max(arrival_soc_raw, min_req_depart_soc, raw_target_soc)
        if target_soc > MAX_TARGET_SOC_CAP_PCT:
            if min_req_depart_soc <= MAX_TARGET_SOC_CAP_PCT:
                target_soc = MAX_TARGET_SOC_CAP_PCT
            else:
                return None

        # Ajustar ligeramente (+0.1%) si el redondeo a 0.01 kWh dejase el tramo corto
        for _ in range(3):
            energy_added_kwh, charging_min, effective_kw, curve_factor = (
                compute_dc_charging_metrics(
                    bateria_kwh=bateria_kwh,
                    arrival_soc_pct=arrival_soc_raw,
                    target_soc_pct=target_soc,
                    charger_power_kw=cand.max_power_kw,
                    car_max_dc_kw=potencia_max_dc_kw,
                )
            )
            depart_kwh = arrival_kwh + energy_added_kwh
            end_soc_raw = ((depart_kwh - leg_out_kwh) / bateria_kwh) * _HUNDRED
            if end_soc_raw >= required_arr_pct or target_soc >= MAX_TARGET_SOC_CAP_PCT:
                break
            target_soc = min(MAX_TARGET_SOC_CAP_PCT, target_soc + Decimal("0.1"))

        if end_soc_raw < required_arr_pct - Decimal("0.05"):
            return None

        detour_energy_kwh = ((cand.extra_km / _HUNDRED) * consumo_ev_kwh_100km).quantize(
            _KWH_QUANT, rounding=ROUND_HALF_UP
        )
        route_charge_kwh = max(Decimal("0.00"), energy_added_kwh - detour_energy_kwh)
        charge_cost_eur = round_eur(route_charge_kwh * cand.price_eur_kwh)
        detour_energy_cost_eur = round_eur(detour_energy_kwh * cand.price_eur_kwh)
        total_stop_min = (charging_min + cand.extra_min).quantize(
            _MIN_QUANT, rounding=ROUND_HALF_UP
        )
        time_penalty_eur = round_eur((total_stop_min / _SIXTY) * valor_tiempo_eur_h)
        net_cost_eur = charge_cost_eur + detour_energy_cost_eur + time_penalty_eur

        end_soc_pct = end_soc_raw.quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
        stop_point = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.name)
        if round_trip and round_trip_turnaround is not None:
            if via_points:
                half_progs = [p / _TWO for p in via_progresses]
                if cand.leg_direction == "return":
                    rt_wps: list[GeoPoint] = [
                        *via_points,
                        round_trip_turnaround,
                        *_interleave_ev_via_and_stops(
                            list(reversed(via_points)),
                            [Decimal("1") - p for p in reversed(half_progs)],
                            [(cand.route_progress, stop_point)],
                        ),
                    ]
                else:
                    rt_wps = [
                        *_interleave_ev_via_and_stops(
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
            apple_url, _ = build_apple_maps_multistop_url(
                origin, origin, rt_wps, avoid_tolls=avoid_tolls
            )
        elif via_points:
            ordered_wps = _interleave_ev_via_and_stops(
                via_points, via_progresses, [(cand.route_progress, stop_point)]
            )
            google_url = build_google_maps_multistop_url(
                origin, destination, ordered_wps, avoid_tolls=avoid_tolls
            )
            apple_url, _ = build_apple_maps_multistop_url(
                origin, destination, ordered_wps, avoid_tolls=avoid_tolls
            )
        else:
            google_url = build_google_maps_dir_url(
                origin, destination, stop_point, avoid_tolls=avoid_tolls
            )
            apple_url, _ = build_apple_maps_dir_url(
                origin, destination, stop_point, avoid_tolls=avoid_tolls
            )

        ranked_stops.append(
            RankedEvStop(
                rank=idx + 1,
                charger_id=cand.charger_id,
                name=cand.name,
                operator=cand.operator,
                municipality=cand.municipality,
                province=cand.province,
                address=cand.address,
                lat=cand.lat,
                lon=cand.lon,
                max_power_kw=cand.max_power_kw,
                effective_power_kw=effective_kw,
                curve_factor=curve_factor,
                connector_type=cand.connector_type,
                price_eur_kwh=cand.price_eur_kwh,
                price_source=cand.price_source,
                leg_direction=cand.leg_direction,
                route_progress=cand.route_progress,
                distance_from_origin_km=cand.distance_from_origin_km,
                arrival_soc_pct=arrival_soc_raw.quantize(_PCT_QUANT, rounding=ROUND_HALF_UP),
                target_soc_pct=target_soc.quantize(_PCT_QUANT, rounding=ROUND_HALF_UP),
                destination_soc_pct=end_soc_pct,
                energy_added_kwh=energy_added_kwh,
                charging_min=charging_min,
                extra_km=cand.extra_km,
                extra_min=cand.extra_min,
                total_stop_min=total_stop_min,
                charge_cost_eur=charge_cost_eur,
                detour_energy_kwh=detour_energy_kwh,
                detour_energy_cost_eur=detour_energy_cost_eur,
                time_penalty_eur=time_penalty_eur,
                net_cost_eur=net_cost_eur,
                estimated_savings_eur=Decimal("0.00"),
                google_maps_url=google_url,
                apple_maps_url=apple_url,
            )
        )

        tot_energy += energy_added_kwh
        tot_charge_min += charging_min
        tot_detour_km += cand.extra_km
        tot_detour_min += cand.extra_min
        tot_charge_cost += charge_cost_eur + detour_energy_cost_eur
        tot_net_cost += net_cost_eur
        last_dest_soc = end_soc_pct

        cur_kwh = depart_kwh
        prev_dist = cand.distance_from_origin_km
        prev_half_detour = half_detour

    return (
        ranked_stops,
        last_dest_soc,
        tot_energy.quantize(_KWH_QUANT, rounding=ROUND_HALF_UP),
        tot_charge_min.quantize(_MIN_QUANT, rounding=ROUND_HALF_UP),
        tot_detour_km.quantize(_KM_QUANT, rounding=ROUND_HALF_UP),
        tot_detour_min.quantize(_MIN_QUANT, rounding=ROUND_HALF_UP),
        round_eur(tot_charge_cost),
        round_eur(tot_net_cost),
    )


def _solve_multistop_dp(
    *,
    candidates: Sequence[EvChargerCandidate],
    origin: GeoPoint,
    destination: GeoPoint,
    base_distance_km: Decimal,
    bateria_kwh: Decimal,
    consumo_ev_kwh_100km: Decimal,
    potencia_max_dc_kw: Decimal,
    soc_inicial_pct: Decimal,
    stop_reserve_pct: Decimal,
    margen_llegada_pct: Decimal,
    valor_tiempo_eur_h: Decimal,
    min_stop_count: int = 2,
    max_plan_stops: int = _MAX_PLAN_STOPS,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
) -> dict[
    int,
    tuple[list[RankedEvStop], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal],
]:
    """DP exacto sobre DAG `(nodo, k_paradas, soc_bucket)` con listas planas y poda A*."""
    nodes = _select_dp_candidates(candidates, base_distance_km=base_distance_km)
    n = len(nodes)
    if n < min_stop_count:
        return {}

    base_dist_f = float(base_distance_km)
    batt_f = float(bateria_kwh)
    batt_01 = batt_f * 0.01
    batt_06 = batt_f * 0.6
    cons_f = float(consumo_ev_kwh_100km)
    car_kw_f = float(potencia_max_dc_kw)
    soc_init_f = float(soc_inicial_pct)
    reserve_f = float(stop_reserve_pct)
    margen_f = float(margen_llegada_pct)
    vtime_f = float(valor_tiempo_eur_h)
    vt_per_min = vtime_f / 60.0
    max_cap_f = float(MAX_TARGET_SOC_CAP_PCT)
    soc_per_km = (cons_f / batt_f) if batt_f > 0.0 else 1000.0
    min_step_f = float(min(_MIN_STEP_CAP_KM, base_distance_km * Decimal("0.05")))
    max_reach_from_cap = (max_cap_f - reserve_f) / soc_per_km
    inv_bucket_step = 1.0 / _DP_SOC_BUCKET_STEP
    num_buckets = _NUM_SOC_BUCKETS
    _inf = math.inf

    dists = [float(c.distance_from_origin_km) for c in nodes]
    half_det = [float(c.extra_km) * 0.5 for c in nodes]
    extra_km = [float(c.extra_km) for c in nodes]
    extra_min = [float(c.extra_min) for c in nodes]
    prices = [float(c.price_eur_kwh) for c in nodes]
    scales = [batt_06 / min(float(c.max_power_kw), car_kw_f) for c in nodes]
    rem_dest_soc = [
        (base_dist_f - dists[i] if base_dist_f > dists[i] else 0.0) * soc_per_km + margen_f
        for i in range(n)
    ]

    # Cota inferior admisible del precio mínimo de kWh desde cada nodo j hasta el destino
    min_suffix_price = [0.0] * n
    cur_min_p = _inf
    for i in range(n - 1, -1, -1):
        if prices[i] < cur_min_p:
            cur_min_p = prices[i]
        min_suffix_price[i] = cur_min_p

    # Precalcular aristas factibles (j, leg_ij_soc, min_dep_soc, allow_overcharge)
    unit_t_grid = tuple((g, t) for g, t in _UNIT_T_GRID if g <= max_cap_f)
    has_vtime = vtime_f > 0.0

    # dp[i][k] es una lista fija de `num_buckets` elementos (o None si vacía):
    # entrada = (cost, stop_min, detour_km, arr_soc, prev_node, prev_k, prev_bucket, dep_soc)
    _State = tuple[float, float, float, float, int, int, int, float]
    k_slots = max_plan_stops + 1
    dp: list[list[list[_State | None]]] = [
        [[None] * num_buckets for _ in range(k_slots)] for _ in range(n)
    ]
    dp_nonempty: list[list[bool]] = [[False] * k_slots for _ in range(n)]

    # Inicialización desde origen (k = 1)
    for i in range(n):
        arr_soc = soc_init_f - (dists[i] + half_det[i]) * soc_per_km
        if arr_soc >= reserve_f:
            b = int(arr_soc * inv_bucket_step)
            if b >= num_buckets:
                b = num_buckets - 1
            existing = dp[i][1][b]
            if existing is None or arr_soc > existing[3]:
                dp[i][1][b] = (0.0, 0.0, 0.0, arr_soc, -1, -1, -1, 0.0)
                dp_nonempty[i][1] = True

    # best_dest[k] = (cost, stop_min, detour_km, last_node, last_k, last_bucket, last_dep_soc)
    best_dest: dict[int, tuple[float, float, float, int, int, int, float]] = {}
    best_dest_cost: list[float] = [_inf] * k_slots
    min_k_found: int | None = None

    for i in range(n):
        if not any(dp_nonempty[i]):
            continue
        d_i = dists[i]
        hd_i = half_det[i]
        ex_km_i = extra_km[i]
        ex_min_i = extra_min[i]
        ex_time_cost_i = ex_min_i * vt_per_min
        price_i = prices[i]
        scale_i = scales[i]
        req_dest_soc = rem_dest_soc[i] + hd_i * soc_per_km
        can_dest = req_dest_soc <= max_cap_f

        k_upper = max_plan_stops
        if min_k_found is not None and min_k_found + 1 < k_upper:
            k_upper = min_k_found + 1

        # Precalcular vecinos j > i una sola vez para todos los k y estados de i
        adj: list[tuple[int, float, float, float, bool]] = []
        for j in range(i + 1, n):
            forward_km = dists[j] - d_i
            if forward_km < min_step_f:
                continue
            if forward_km + hd_i > max_reach_from_cap:
                break
            leg_ij_soc = (forward_km + hd_i + half_det[j]) * soc_per_km
            min_dep_soc = leg_ij_soc + reserve_f
            if min_dep_soc > max_cap_f:
                continue
            adj.append(
                (
                    j,
                    leg_ij_soc,
                    min_dep_soc,
                    _unit_cum_time(min_dep_soc),
                    has_vtime or price_i < prices[j] - 0.005,
                )
            )

        for k in range(1, k_upper + 1):
            if not dp_nonempty[i][k]:
                continue
            row_ik = dp[i][k]
            # Poda Pareto en orden descendente de SoC sin crear dicts ni ordenar
            active_states: list[tuple[int, float, float, float, float, float]] = []
            best_c = _inf
            best_m = _inf
            for b in range(num_buckets - 1, -1, -1):
                st = row_ik[b]
                if st is not None:
                    c_s, m_s, dkm_s, arr_soc = st[0], st[1], st[2], st[3]
                    if c_s < best_c - 1e-6 or m_s < best_m - 1e-6:
                        active_states.append((b, c_s, m_s, dkm_s, arr_soc, _unit_cum_time(arr_soc)))
                        if c_s < best_c:
                            best_c = c_s
                        if m_s < best_m:
                            best_m = m_s
            if not active_states:
                continue

            # 1) Transición hacia DEST (solo si k >= min_stop_count)
            if k >= min_stop_count and can_dest:
                t_dest = _unit_cum_time(req_dest_soc)
                prev_best = best_dest.get(k)
                prev_key = (prev_best[0], prev_best[1], prev_best[2]) if prev_best else None
                for b, cost_s, min_s, dkm_s, arr_soc, t_arr in active_states:
                    if arr_soc >= req_dest_soc:
                        tgt = arr_soc
                        chg_min = 0.0
                        added_kwh = 0.0
                    else:
                        tgt = req_dest_soc
                        chg_min = (t_dest - t_arr) * scale_i
                        added_kwh = batt_01 * (tgt - arr_soc)
                    stop_min = chg_min + ex_min_i
                    cand_cost = cost_s + added_kwh * price_i + stop_min * vt_per_min
                    cand_min = min_s + stop_min
                    cand_dkm = dkm_s + ex_km_i
                    if prev_key is None or (cand_cost, cand_min, cand_dkm) < prev_key:
                        prev_key = (cand_cost, cand_min, cand_dkm)
                        best_dest[k] = (cand_cost, cand_min, cand_dkm, i, k, b, tgt)
                        best_dest_cost[k] = cand_cost
                        if min_k_found is None or k < min_k_found:
                            min_k_found = k

            # 2) Transiciones hacia nodos siguientes j > i
            if k >= k_upper or not adj:
                continue

            nk = k + 1
            ref_limit = best_dest_cost[nk] + 1e-6
            # Factorización algebraica exacta:
            # 1) Ordenar estados activos por arr_soc ascendente y mantener el mínimo potencial
            #    del prefijo para elegir en O(log B) el ÚNICO estado óptimo que carga a min_dep_soc.
            # 2) Para cada target g de la rejilla, precalcular el ÚNICO estado óptimo global
            #    (indep. de j), reduciendo el bucle interno en ~10x sin ninguna aproximación.
            b_price_i = batt_01 * price_i
            vt_scale_i = scale_i * vt_per_min
            asc_states = list(reversed(active_states))  # active_states venía descendente
            arr_socs: list[float] = []
            # prefix_best[idx] = (pot_cost, pot_min, b, cost_s, min_s, dkm_s, arr_soc, t_arr)
            prefix_best: list[tuple[float, float, int, float, float, float, float, float]] = []
            best_pot_key: tuple[float, float] | None = None
            best_pot_rec: tuple[float, float, int, float, float, float, float, float] | None = None

            # best_grid_by_g: para cada g, la mejor tupla (new_cost_g, new_min_g, new_dkm_g, b)
            n_grid = len(unit_t_grid)
            grid_best: list[tuple[float, float, float, int] | None] = [None] * n_grid

            for b, cost_s, min_s, dkm_s, arr_soc, t_arr in asc_states:
                pot_c = cost_s - b_price_i * arr_soc - vt_scale_i * t_arr
                pot_m = min_s - scale_i * t_arr
                pk = (pot_c, pot_m)
                if best_pot_key is None or pk < best_pot_key:
                    best_pot_key = pk
                    best_pot_rec = (pot_c, pot_m, b, cost_s, min_s, dkm_s, arr_soc, t_arr)
                assert best_pot_rec is not None
                arr_socs.append(arr_soc)
                prefix_best.append(best_pot_rec)

                if cost_s + ex_time_cost_i <= ref_limit:
                    dkm_g = dkm_s + ex_km_i
                    for gi in range(n_grid):
                        g, t_g = unit_t_grid[gi]
                        if g <= arr_soc + 0.5:
                            continue
                        chg_min_g = (t_g - t_arr) * scale_i
                        stop_min_g = chg_min_g + ex_min_i
                        new_cost_g = cost_s + (g - arr_soc) * b_price_i + stop_min_g * vt_per_min
                        if new_cost_g > ref_limit:
                            break
                        new_min_g = min_s + stop_min_g
                        prev_g = grid_best[gi]
                        if prev_g is None or (new_cost_g, new_min_g) < (prev_g[0], prev_g[1]):
                            grid_best[gi] = (new_cost_g, new_min_g, dkm_g, b)

            grid_opts: list[tuple[float, float, float, float, int]] = []
            for gi in range(n_grid):
                g_rec = grid_best[gi]
                if g_rec is not None:
                    g_val = unit_t_grid[gi][0]
                    grid_opts.append((g_val, g_rec[0], g_rec[1], g_rec[2], g_rec[3]))

            # Pre-filtrar estados de paso sin recarga (solo para arr_soc >= min_dep_soc)
            n_asc = len(asc_states)
            has_limit = ref_limit < _inf
            reserve_bj = int(reserve_f * inv_bucket_step)
            if reserve_bj >= num_buckets:
                reserve_bj = num_buckets - 1

            for j, leg_ij_soc, min_dep_soc, t_min_dep, allow_overcharge in adj:
                next_row = dp[j][nk]
                rem_j_soc = rem_dest_soc[j]
                min_p_j = min_suffix_price[j]
                added_any = False

                # A) Estados con arr_soc < min_dep_soc: solo el único ganador del prefijo
                p_idx = bisect_right(arr_socs, min_dep_soc)
                if p_idx > 0:
                    pot_c, pot_m, pb, _cs, _ms, p_dkm, _pa, _pt = prefix_best[p_idx - 1]
                    new_cost0 = (
                        pot_c + min_dep_soc * b_price_i + t_min_dep * vt_scale_i + ex_time_cost_i
                    )
                    if not has_limit or (
                        new_cost0 <= ref_limit
                        and (
                            (rem_j_soc - reserve_f) <= 0.0
                            or new_cost0 + (rem_j_soc - reserve_f) * batt_01 * min_p_j <= ref_limit
                        )
                    ):
                        new_min0 = pot_m + t_min_dep * scale_i + ex_min_i
                        existing = next_row[reserve_bj]
                        if (
                            existing is None
                            or new_cost0 < existing[0]
                            or (
                                new_cost0 == existing[0]
                                and (
                                    new_min0 < existing[1]
                                    or (new_min0 == existing[1] and reserve_f > existing[3])
                                )
                            )
                        ):
                            next_row[reserve_bj] = (
                                new_cost0,
                                new_min0,
                                p_dkm + ex_km_i,
                                reserve_f,
                                i,
                                k,
                                pb,
                                min_dep_soc,
                            )
                            added_any = True

                # B) Estados con arr_soc >= min_dep_soc (pasan sin cargar en i)
                if p_idx < n_asc:
                    for si in range(p_idx, n_asc):
                        b, cost_s, min_s, dkm_s, arr_soc, _ = asc_states[si]
                        new_cost0 = cost_s + ex_time_cost_i
                        if has_limit and new_cost0 > ref_limit:
                            continue
                        arr_j = arr_soc - leg_ij_soc
                        if arr_j < reserve_f - 1e-9:
                            continue
                        if has_limit:
                            need_kwh = (rem_j_soc - arr_j) * batt_01
                            if need_kwh > 0.0 and new_cost0 + need_kwh * min_p_j > ref_limit:
                                continue
                        new_min0 = min_s + ex_min_i
                        bj = int(arr_j * inv_bucket_step)
                        existing = next_row[bj]
                        if (
                            existing is None
                            or new_cost0 < existing[0]
                            or (
                                new_cost0 == existing[0]
                                and (
                                    new_min0 < existing[1]
                                    or (new_min0 == existing[1] and arr_j > existing[3])
                                )
                            )
                        ):
                            next_row[bj] = (
                                new_cost0,
                                new_min0,
                                dkm_s + ex_km_i,
                                arr_j,
                                i,
                                k,
                                b,
                                arr_soc,
                            )
                            added_any = True

                # C) Sobrecarga en rejilla g (a lo sumo 1 tupla precomputada por cada g)
                if allow_overcharge and grid_opts:
                    min_dep_plus = min_dep_soc + 0.5
                    for g, new_cost_g, new_min_g, new_dkm_g, gb in grid_opts:
                        if g <= min_dep_plus:
                            continue
                        if has_limit and new_cost_g > ref_limit:
                            break
                        arr_j = g - leg_ij_soc
                        if arr_j < reserve_f - 1e-9:
                            continue
                        if has_limit:
                            need_kwh = (rem_j_soc - arr_j) * batt_01
                            if need_kwh > 0.0 and new_cost_g + need_kwh * min_p_j > ref_limit:
                                continue
                        bj = int(arr_j * inv_bucket_step)
                        existing = next_row[bj]
                        if (
                            existing is None
                            or new_cost_g < existing[0]
                            or (
                                new_cost_g == existing[0]
                                and (
                                    new_min_g < existing[1]
                                    or (new_min_g == existing[1] and arr_j > existing[3])
                                )
                            )
                        ):
                            next_row[bj] = (
                                new_cost_g,
                                new_min_g,
                                new_dkm_g,
                                arr_j,
                                i,
                                k,
                                gb,
                                g,
                            )
                            added_any = True

                if added_any:
                    dp_nonempty[j][nk] = True

    exact_plans: dict[
        int,
        tuple[list[RankedEvStop], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal],
    ] = {}
    for k, entry in sorted(best_dest.items()):
        _, _, _, cur_i, cur_k, cur_b, cur_tgt = entry
        chain: list[tuple[EvChargerCandidate, Decimal]] = []
        while True:
            chain.append((nodes[cur_i], Decimal(f"{cur_tgt:.1f}")))
            state = dp[cur_i][cur_k][cur_b]
            assert state is not None
            prev_i = state[4]
            if prev_i == -1:
                break
            cur_tgt = state[7]
            cur_i, cur_k, cur_b = prev_i, state[5], state[6]
        chain.reverse()
        verified = _build_exact_itinerary(
            steps=chain,
            origin=origin,
            destination=destination,
            base_distance_km=base_distance_km,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev_kwh_100km,
            potencia_max_dc_kw=potencia_max_dc_kw,
            soc_inicial_pct=soc_inicial_pct,
            stop_reserve_pct=stop_reserve_pct,
            margen_llegada_pct=margen_llegada_pct,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            round_trip=round_trip,
            round_trip_turnaround=round_trip_turnaround,
            avoid_tolls=avoid_tolls,
            via_points=via_points,
            via_progresses=via_progresses,
        )
        if verified is not None:
            exact_plans[k] = verified

    return exact_plans


def _should_prefer_multistop(
    *,
    single_best: RankedEvStop,
    multi_plan: tuple[
        list[RankedEvStop], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal
    ],
    valor_tiempo_eur_h: Decimal,
) -> bool:
    """Política anti-parada gratuita: solo cambia a >=2 paradas si compensa claramente."""
    multi_stops, _, _, multi_chg_min, _, multi_det_min, _, multi_net_cost = multi_plan
    multi_stop_min = multi_chg_min + multi_det_min
    if valor_tiempo_eur_h > Decimal("0") and multi_net_cost < single_best.net_cost_eur:
        return True
    all_under_80 = all(s.target_soc_pct <= PRIMARY_TARGET_SOC_CAP_PCT for s in multi_stops)
    return (
        single_best.target_soc_pct > PRIMARY_TARGET_SOC_CAP_PCT
        and all_under_80
        and multi_net_cost <= single_best.net_cost_eur
        and multi_stop_min < single_best.total_stop_min
    )


def _interleave_ev_via_and_stops(
    via_points: Sequence[GeoPoint],
    via_progresses: Sequence[Decimal],
    stop_items: Sequence[tuple[Decimal, GeoPoint]],
) -> list[GeoPoint]:
    """Mezcla paradas obligatorias y recargas DC respetando el orden de progreso."""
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


def optimize_ev_route(
    *,
    origin: GeoPoint,
    destination: GeoPoint,
    base_distance_km: Decimal,
    base_duration_min: Decimal,
    bateria_kwh: Decimal,
    consumo_ev_kwh_100km: Decimal,
    potencia_max_dc_kw: Decimal,
    candidates: Sequence[EvChargerCandidate],
    soc_inicial_pct: Decimal = Decimal("80"),
    margen_llegada_pct: Decimal = Decimal("15"),
    valor_tiempo_eur_h: Decimal = Decimal("0.00"),
    home_electricity_price_eur_kwh: Decimal = Decimal("0.15"),
    combustion_fuel_type: str = "G95E5",
    combustion_consumption_l_100km: Decimal = Decimal("6.5"),
    combustion_price_eur_l: Decimal = Decimal("1.55"),
    max_stops: int = 5,
    round_trip: bool = False,
    round_trip_turnaround: GeoPoint | None = None,
    avoid_tolls: bool = False,
    has_toll: bool | None = None,
    toll_km: Decimal | None = None,
    toll_roads: Sequence[str] = (),
    via_points: Sequence[GeoPoint] = (),
    via_progresses: Sequence[Decimal] = (),
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> EvRouteOptimizationResult:
    """Optimiza rutas EV (0, 1 o múltiples paradas DC) con curva por tramos y DP exacto."""
    if base_distance_km <= Decimal("0"):
        raise EvRouteError(
            "La distancia de la ruta debe ser mayor que 0 km.",
            code="INVALID_EV_PARAMS",
        )
    if (
        bateria_kwh <= Decimal("0")
        or consumo_ev_kwh_100km <= Decimal("0")
        or potencia_max_dc_kw <= Decimal("0")
    ):
        raise EvRouteError(
            "Batería (--bateria-kwh), consumo EV (--consumo-ev) y potencia DC (--potencia-dc) "
            "deben ser mayores que 0.",
            code="INVALID_EV_PARAMS",
        )
    if not (Decimal("0") < soc_inicial_pct <= _HUNDRED):
        raise EvRouteError(
            "El SoC inicial (--soc-inicial) debe estar entre 1 y 100 %.",
            code="INVALID_EV_PARAMS",
        )
    if not (Decimal("5") <= margen_llegada_pct <= Decimal("50")):
        raise EvRouteError(
            "El margen de llegada (--margen-llegada) debe estar entre 5 y 50 %.",
            code="INVALID_EV_PARAMS",
        )
    if valor_tiempo_eur_h < Decimal("0"):
        raise EvRouteError(
            "El valor del tiempo (--valor-tiempo) no puede ser negativo.",
            code="INVALID_EV_PARAMS",
        )

    stop_reserve_pct = min(DEFAULT_STOP_RESERVE_FLOOR_PCT, margen_llegada_pct)
    base_trip_kwh = (base_distance_km / _HUNDRED) * consumo_ev_kwh_100km
    initial_energy_kwh = bateria_kwh * (soc_inicial_pct / _HUNDRED)
    arrival_no_stop_kwh = initial_energy_kwh - base_trip_kwh
    arrival_soc_no_stop_pct = ((arrival_no_stop_kwh / bateria_kwh) * _HUNDRED).quantize(
        _PCT_QUANT, rounding=ROUND_HALF_UP
    )

    toll_assumptions, toll_warnings = build_toll_notices(
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=toll_roads,
    )
    assumptions = [
        (
            f"Curva de carga DC por tramos (factor sobre min(cargador_kW, coche_DC_kW)): "
            f"0-60% x{DC_CURVE_FACTOR_0_TO_60:.2f}, "
            f"60-80% x{DC_CURVE_FACTOR_60_TO_80:.2f}, "
            f"80-95% x{DC_CURVE_FACTOR_80_TO_95:.2f}, "
            f"95-100% x{DC_CURVE_FACTOR_95_TO_100:.2f}."
        ),
        (
            f"Reserva mínima de llegada al cargador: {stop_reserve_pct:.0f}% SoC; "
            f"margen mínimo en destino: {margen_llegada_pct:.0f}% SoC."
        ),
        (
            f"Comparativa combustión: EV en casa a {home_electricity_price_eur_kwh:.2f} EUR/kWh "
            f"vs {combustion_fuel_type} ({combustion_consumption_l_100km:.1f} L/100km a "
            f"{combustion_price_eur_l:.3f} EUR/L)."
        ),
        f"Valor del tiempo aplicado en carga + desvío: {valor_tiempo_eur_h:.2f} EUR/h.",
        *toll_assumptions,
        *extra_assumptions,
    ]
    warnings = [*toll_warnings, *extra_warnings]

    # Caso 0: 0 paradas necesarias (llega con >= margen_llegada_pct)
    if arrival_soc_no_stop_pct >= margen_llegada_pct:
        comparison = build_combustion_comparison(
            base_distance_km=base_distance_km,
            trip_energy_kwh=base_trip_kwh,
            fast_charge_kwh=Decimal("0.00"),
            fast_charge_cost_eur=Decimal("0.00"),
            home_electricity_price_eur_kwh=home_electricity_price_eur_kwh,
            combustion_fuel_type=combustion_fuel_type,
            combustion_consumption_l_100km=combustion_consumption_l_100km,
            combustion_price_eur_l=combustion_price_eur_l,
        )
        g0_url: str | None = None
        a0_url: str | None = None
        if via_points:
            if round_trip and round_trip_turnaround is not None:
                rt_wps0 = [*via_points, round_trip_turnaround, *reversed(via_points)]
                g0_url = build_google_maps_multistop_url(
                    origin, origin, rt_wps0, avoid_tolls=avoid_tolls
                )
                a0_url, _ = build_apple_maps_multistop_url(
                    origin, origin, rt_wps0, avoid_tolls=avoid_tolls
                )
            else:
                g0_url = build_google_maps_multistop_url(
                    origin, destination, via_points, avoid_tolls=avoid_tolls
                )
                a0_url, _ = build_apple_maps_multistop_url(
                    origin, destination, via_points, avoid_tolls=avoid_tolls
                )
        return EvRouteOptimizationResult(
            origin=origin,
            destination=destination,
            via_points=list(via_points),
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev_kwh_100km,
            potencia_max_dc_kw=potencia_max_dc_kw,
            soc_inicial_pct=soc_inicial_pct,
            margen_llegada_pct=margen_llegada_pct,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=list(toll_roads),
            stops_required=0,
            arrival_soc_without_stop_pct=arrival_soc_no_stop_pct,
            total_trip_duration_min=base_duration_min,
            candidate_count=len(candidates),
            best_stop=None,
            stops=[],
            planned_stops=[],
            final_destination_soc_pct=arrival_soc_no_stop_pct,
            total_energy_added_kwh=Decimal("0.00"),
            total_charging_min=Decimal("0.0"),
            total_detour_km=Decimal("0.00"),
            total_detour_min=Decimal("0.0"),
            total_charge_cost_eur=Decimal("0.00"),
            total_net_cost_eur=Decimal("0.00"),
            google_maps_itinerary_url=g0_url,
            apple_maps_itinerary_url=a0_url,
            combustion_comparison=comparison,
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    # Pre-chequeo teórico de batería (multi-parada)
    max_first_leg_kwh = max(
        Decimal("0"), bateria_kwh * (soc_inicial_pct - stop_reserve_pct) / _HUNDRED
    )
    max_middle_leg_kwh = max(
        Decimal("0"),
        bateria_kwh * (MAX_TARGET_SOC_CAP_PCT - stop_reserve_pct) / _HUNDRED,
    )
    max_last_leg_kwh = max(
        Decimal("0"),
        bateria_kwh * (MAX_TARGET_SOC_CAP_PCT - margen_llegada_pct) / _HUNDRED,
    )
    max_first_leg_km = (max_first_leg_kwh / consumo_ev_kwh_100km) * _HUNDRED
    max_middle_leg_km = (max_middle_leg_kwh / consumo_ev_kwh_100km) * _HUNDRED
    max_last_leg_km = (max_last_leg_kwh / consumo_ev_kwh_100km) * _HUNDRED

    if max_first_leg_km <= Decimal("0") or max_last_leg_km <= Decimal("0"):
        raise EvRouteError(
            (
                f"Ruta de {base_distance_km:.1f} km inviable con una batería de "
                f"{bateria_kwh:.1f} kWh y consumo {consumo_ev_kwh_100km:.1f} kWh/100km "
                f"(alcance útil insuficiente con SoC inicial {soc_inicial_pct:.0f}% "
                f"y margen {margen_llegada_pct:.0f}%)."
            ),
            code="INSUFFICIENT_BATTERY",
            hint=(
                "Aumenta --soc-inicial (p. ej. 100%), reduce --margen-llegada (mín. 5%) "
                "o revisa --bateria-kwh y --consumo-ev."
            ),
        )

    if not candidates:
        if base_distance_km > max_first_leg_km + max_last_leg_km and (
            base_distance_km / max(Decimal("1"), max_middle_leg_km)
        ) > Decimal("5"):
            raise EvRouteError(
                (
                    f"Ruta de {base_distance_km:.1f} km inviable para una batería de "
                    f"{bateria_kwh:.1f} kWh y consumo {consumo_ev_kwh_100km:.1f} kWh/100km "
                    f"(autonomía máxima entre paradas ~{max_middle_leg_km:.1f} km)."
                ),
                code="INSUFFICIENT_BATTERY",
                hint=(
                    "Divide el viaje en tramos con --parada / dos rutas, aumenta --soc-inicial "
                    "(p. ej. 100%) o revisa --bateria-kwh y --consumo-ev."
                ),
            )
        raise EvRouteError(
            "No se encontraron cargadores rápidos DC (>=50 kW CCS2) en el corredor de la ruta.",
            code="NO_REACHABLE_CHARGER",
            hint=(
                "Prueba sin --offline, amplía el viaje con un punto intermedio o ejecuta "
                "'peseta ruta --ev --demo'."
            ),
        )

    dest_min_kwh = bateria_kwh * (margen_llegada_pct / _HUNDRED)
    scored_single: list[tuple[Decimal, Decimal, Decimal, str, EvChargerCandidate]] = []
    for cand in candidates:
        scored = _score_single_stop_decimal(
            cand=cand,
            base_distance_km=base_distance_km,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev_kwh_100km,
            potencia_max_dc_kw=potencia_max_dc_kw,
            initial_energy_kwh=initial_energy_kwh,
            stop_reserve_pct=stop_reserve_pct,
            dest_min_kwh=dest_min_kwh,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
        )
        if scored is not None:
            scored_single.append(scored)

    ranked_single: list[RankedEvStop] = []
    if scored_single:
        avg_net_cost = round_eur(
            sum((item[0] for item in scored_single), Decimal("0")) / Decimal(len(scored_single))
        )
        scored_single.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        for idx, (_, _, _, _, cand) in enumerate(scored_single[:max_stops], start=1):
            single = _evaluate_single_stop_decimal(
                cand=cand,
                origin=origin,
                destination=destination,
                base_distance_km=base_distance_km,
                bateria_kwh=bateria_kwh,
                consumo_ev_kwh_100km=consumo_ev_kwh_100km,
                potencia_max_dc_kw=potencia_max_dc_kw,
                initial_energy_kwh=initial_energy_kwh,
                stop_reserve_pct=stop_reserve_pct,
                dest_min_kwh=dest_min_kwh,
                valor_tiempo_eur_h=valor_tiempo_eur_h,
                round_trip=round_trip,
                round_trip_turnaround=round_trip_turnaround,
                avoid_tolls=avoid_tolls,
                via_points=via_points,
                via_progresses=via_progresses,
            )
            if single is not None:
                stop_obj, apple_warning = single
                if apple_warning not in warnings:
                    warnings.append(apple_warning)
                ranked_single.append(
                    stop_obj.model_copy(
                        update={
                            "rank": idx,
                            "estimated_savings_eur": round_eur(
                                avg_net_cost - stop_obj.net_cost_eur
                            ),
                        }
                    )
                )

    # Buscar planes multi-parada cuando no hay 1 parada factible o podría evitar taper/bajar coste
    chosen_multi: (
        tuple[list[RankedEvStop], Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]
        | None
    ) = None
    should_check_multi = (not ranked_single) or (
        valor_tiempo_eur_h > Decimal("0")
        or ranked_single[0].target_soc_pct > PRIMARY_TARGET_SOC_CAP_PCT
    )
    if should_check_multi:
        dp_max_stops = 2 if ranked_single else _MAX_PLAN_STOPS
        multi_plans = _solve_multistop_dp(
            candidates=candidates,
            origin=origin,
            destination=destination,
            base_distance_km=base_distance_km,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev_kwh_100km,
            potencia_max_dc_kw=potencia_max_dc_kw,
            soc_inicial_pct=soc_inicial_pct,
            stop_reserve_pct=stop_reserve_pct,
            margen_llegada_pct=margen_llegada_pct,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            min_stop_count=2,
            max_plan_stops=dp_max_stops,
            round_trip=round_trip,
            round_trip_turnaround=round_trip_turnaround,
            avoid_tolls=avoid_tolls,
            via_points=via_points,
            via_progresses=via_progresses,
        )
        if ranked_single:
            cand_2 = multi_plans.get(2)
            if cand_2 is not None and _should_prefer_multistop(
                single_best=ranked_single[0],
                multi_plan=cand_2,
                valor_tiempo_eur_h=valor_tiempo_eur_h,
            ):
                chosen_multi = cand_2
        elif multi_plans:
            k_min = min(multi_plans)
            chosen_multi = multi_plans[k_min]
            cand_next = multi_plans.get(k_min + 1)
            if cand_next is not None:
                min_stops, _, _, min_chg, _, min_det, _, min_cost = chosen_multi
                nxt_stops, _, _, nxt_chg, _, nxt_det, _, nxt_cost = cand_next
                min_over_80 = any(s.target_soc_pct > PRIMARY_TARGET_SOC_CAP_PCT for s in min_stops)
                nxt_under_80 = all(
                    s.target_soc_pct <= PRIMARY_TARGET_SOC_CAP_PCT for s in nxt_stops
                )
                if (valor_tiempo_eur_h > Decimal("0") and nxt_cost < min_cost) or (
                    min_over_80
                    and nxt_under_80
                    and nxt_cost <= min_cost
                    and (nxt_chg + nxt_det) < (min_chg + min_det)
                ):
                    chosen_multi = cand_next

    if not ranked_single and chosen_multi is None:
        min_first_cand_km = min(
            (c.distance_from_origin_km + c.extra_km / _TWO for c in candidates),
            default=base_distance_km,
        )
        if max_first_leg_km < min_first_cand_km and max_middle_leg_km < Decimal("120"):
            raise EvRouteError(
                (
                    f"Ruta de {base_distance_km:.1f} km inviable con una batería de "
                    f"{bateria_kwh:.1f} kWh y consumo {consumo_ev_kwh_100km:.1f} kWh/100km "
                    f"(alcance inicial {max_first_leg_km:.1f} km, primer cargador a "
                    f"{min_first_cand_km:.1f} km)."
                ),
                code="INSUFFICIENT_BATTERY",
                hint=(
                    "Divide el viaje en tramos, aumenta --soc-inicial (p. ej. 100%) o revisa "
                    "--bateria-kwh y --consumo-ev."
                ),
            )
        raise EvRouteError(
            (
                f"Ninguna combinación de hasta {_MAX_PLAN_STOPS} paradas entre "
                f"{len(candidates)} cargadores del corredor permite llegar con "
                f">={stop_reserve_pct:.0f}% SoC en cada parada y "
                f">={margen_llegada_pct:.0f}% SoC en destino."
            ),
            code="NO_REACHABLE_CHARGER",
            hint=(
                "Aumenta --soc-inicial, reduce --margen-llegada (mín. 5%) o divide el trayecto "
                "en dos tramos."
            ),
        )

    if chosen_multi is not None:
        (
            planned_stops,
            final_dest_soc,
            total_energy_added,
            total_charging_min,
            total_detour_km,
            total_detour_min,
            total_charge_cost,
            total_net_cost,
        ) = chosen_multi
        best = planned_stops[0]
        output_stops = list(planned_stops)
        if any(s.target_soc_pct >= Decimal("80.5") for s in planned_stops):
            max_tgt = max(s.target_soc_pct for s in planned_stops)
            warnings.append(
                f"El itinerario óptimo requiere cargar hasta {max_tgt:.0f}% SoC en alguna parada "
                "(por encima del 80% con mayor taper DC) para completar el trayecto."
            )
    else:
        best = ranked_single[0]
        planned_stops = [best]
        output_stops = ranked_single
        final_dest_soc = best.destination_soc_pct
        total_energy_added = best.energy_added_kwh
        total_charging_min = best.charging_min
        total_detour_km = best.extra_km
        total_detour_min = best.extra_min
        total_charge_cost = round_eur(best.charge_cost_eur + best.detour_energy_cost_eur)
        total_net_cost = best.net_cost_eur
        if best.target_soc_pct >= Decimal("80.5"):
            warnings.append(
                f"La parada óptima requiere cargar hasta {best.target_soc_pct:.0f}% SoC "
                "(por encima del 80% con mayor taper DC) para llegar con el margen pedido."
            )

    if any(s.price_source == "cpo_curated" for s in output_stops):
        warnings.append(
            "Algunos precios EUR/kWh proceden del catálogo curado CPO (pago por uso sin "
            "suscripción, price_source='cpo_curated'); confirma la tarifa vigente en la app."
        )
    low_arr_stops = [s for s in planned_stops if s.arrival_soc_pct < margen_llegada_pct]
    if low_arr_stops:
        min_arr = min(s.arrival_soc_pct for s in low_arr_stops)
        warnings.append(
            f"Alguna parada intermedia llega al {min_arr:.1f}% SoC (por debajo del margen de "
            f"destino {margen_llegada_pct:.0f}%, respetando la reserva intermedia de "
            f"{stop_reserve_pct:.0f}%)."
        )

    if round_trip and round_trip_turnaround is not None:
        out_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.name))
            for s in planned_stops
            if s.leg_direction != "return"
        ]
        ret_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.name))
            for s in planned_stops
            if s.leg_direction == "return"
        ]
        half_progs = [p / Decimal("2") for p in via_progresses]
        out_wps = _interleave_ev_via_and_stops(via_points, half_progs, out_items)
        ret_wps = _interleave_ev_via_and_stops(
            list(reversed(via_points)),
            [Decimal("1") - p for p in reversed(half_progs)],
            ret_items,
        )
        rt_waypoints = [*out_wps, round_trip_turnaround, *ret_wps]
        google_itinerary = build_google_maps_multistop_url(
            origin, origin, rt_waypoints, avoid_tolls=avoid_tolls
        )
        apple_itinerary, apple_warning = build_apple_maps_multistop_url(
            origin, origin, rt_waypoints, avoid_tolls=avoid_tolls
        )
    else:
        stop_items = [
            (s.route_progress, GeoPoint(lat=s.lat, lon=s.lon, label=s.name)) for s in planned_stops
        ]
        ordered_ev_wps = _interleave_ev_via_and_stops(via_points, via_progresses, stop_items)
        google_itinerary = build_google_maps_multistop_url(
            origin, destination, ordered_ev_wps, avoid_tolls=avoid_tolls
        )
        apple_itinerary, apple_warning = build_apple_maps_multistop_url(
            origin, destination, ordered_ev_wps, avoid_tolls=avoid_tolls
        )
    if apple_warning not in warnings:
        warnings.append(apple_warning)

    total_detour_energy_kwh = sum((s.detour_energy_kwh for s in planned_stops), Decimal("0.00"))
    total_ev_energy = base_trip_kwh + total_detour_energy_kwh
    comparison = build_combustion_comparison(
        base_distance_km=base_distance_km,
        trip_energy_kwh=total_ev_energy,
        fast_charge_kwh=total_energy_added,
        fast_charge_cost_eur=total_charge_cost,
        home_electricity_price_eur_kwh=home_electricity_price_eur_kwh,
        combustion_fuel_type=combustion_fuel_type,
        combustion_consumption_l_100km=combustion_consumption_l_100km,
        combustion_price_eur_l=combustion_price_eur_l,
    )

    total_trip_duration = (base_duration_min + total_charging_min + total_detour_min).quantize(
        _MIN_QUANT, rounding=ROUND_HALF_UP
    )

    return EvRouteOptimizationResult(
        origin=origin,
        destination=destination,
        via_points=list(via_points),
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        bateria_kwh=bateria_kwh,
        consumo_ev_kwh_100km=consumo_ev_kwh_100km,
        potencia_max_dc_kw=potencia_max_dc_kw,
        soc_inicial_pct=soc_inicial_pct,
        margen_llegada_pct=margen_llegada_pct,
        valor_tiempo_eur_h=valor_tiempo_eur_h,
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        has_toll=has_toll,
        toll_km=toll_km,
        toll_roads=list(toll_roads),
        stops_required=len(planned_stops),
        arrival_soc_without_stop_pct=arrival_soc_no_stop_pct,
        total_trip_duration_min=total_trip_duration,
        candidate_count=len(candidates),
        best_stop=best,
        stops=output_stops,
        planned_stops=planned_stops,
        final_destination_soc_pct=final_dest_soc,
        total_energy_added_kwh=total_energy_added,
        total_charging_min=total_charging_min,
        total_detour_km=total_detour_km,
        total_detour_min=total_detour_min,
        total_charge_cost_eur=total_charge_cost,
        total_net_cost_eur=total_net_cost,
        google_maps_itinerary_url=google_itinerary,
        apple_maps_itinerary_url=apple_itinerary,
        combustion_comparison=comparison,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


__all__ = [
    "DC_CURVE_BANDS",
    "DC_CURVE_FACTOR_0_TO_60",
    "DC_CURVE_FACTOR_60_TO_80",
    "DC_CURVE_FACTOR_80_TO_90",
    "DC_CURVE_FACTOR_80_TO_95",
    "DC_CURVE_FACTOR_95_TO_100",
    "DC_CURVE_FACTOR_TO_80",
    "DEFAULT_STOP_RESERVE_FLOOR_PCT",
    "EXTENDED_TARGET_SOC_CAP_PCT",
    "MAX_TARGET_SOC_CAP_PCT",
    "PRIMARY_TARGET_SOC_CAP_PCT",
    "build_combustion_comparison",
    "compute_dc_charging_metrics",
    "optimize_ev_route",
]
