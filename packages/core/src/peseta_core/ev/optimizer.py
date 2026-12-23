"""Optimizador determinista (Decimal) de rutas EV de 0 o 1 parada y comparativa combustión."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from peseta_core.ev.models import (
    EvChargerCandidate,
    EvRouteError,
    EvRouteOptimizationResult,
    EvVsCombustionComparison,
    RankedEvStop,
)
from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel.maps import (
    APPLE_MAPS_MULTISTOP_WARNING,
    build_apple_maps_dir_url,
    build_google_maps_dir_url,
)
from peseta_core.fuel.models import GeoPoint

_HUNDRED = Decimal("100")
_SIXTY = Decimal("60")
_TWO = Decimal("2")
_KWH_QUANT = Decimal("0.01")
_MIN_QUANT = Decimal("0.1")
_PCT_QUANT = Decimal("0.1")
_KW_QUANT = Decimal("0.1")
_FACTOR_QUANT = Decimal("0.01")
_LITERS_QUANT = Decimal("0.01")

# Factores realistas de curva de carga DC (cuentan rampa térmica y taper):
# - Hasta 80% SoC: 75% de min(cargador_kW, coche_max_DC_kW) de media.
# - Tramo 80%-90% SoC (solo si es imprescindible para llegar al destino): 35% por taper acusado.
DC_CURVE_FACTOR_TO_80 = Decimal("0.75")
DC_CURVE_FACTOR_80_TO_90 = Decimal("0.35")
PRIMARY_TARGET_SOC_CAP_PCT = Decimal("80")
EXTENDED_TARGET_SOC_CAP_PCT = Decimal("90")
DEFAULT_STOP_RESERVE_FLOOR_PCT = Decimal("10")


def compute_dc_charging_metrics(
    *,
    bateria_kwh: Decimal,
    arrival_soc_pct: Decimal,
    target_soc_pct: Decimal,
    charger_power_kw: Decimal,
    car_max_dc_kw: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Calcula `(energy_added_kwh, charging_min, effective_power_kw, curve_factor)`.

    Aplica factor de curva DC 0,75 hasta el 80% de SoC y taper 0,35 en el tramo 80%-90%.
    """
    peak_kw = min(charger_power_kw, car_max_dc_kw)
    if target_soc_pct <= arrival_soc_pct:
        eff = (peak_kw * DC_CURVE_FACTOR_TO_80).quantize(_KW_QUANT, rounding=ROUND_HALF_UP)
        return Decimal("0.00"), Decimal("0.0"), eff, DC_CURVE_FACTOR_TO_80

    energy_raw = bateria_kwh * (target_soc_pct - arrival_soc_pct) / _HUNDRED
    energy_added_kwh = energy_raw.quantize(_KWH_QUANT, rounding=ROUND_HALF_UP)

    if target_soc_pct <= PRIMARY_TARGET_SOC_CAP_PCT:
        kwh_fast = energy_raw
        kwh_taper = Decimal("0")
    elif arrival_soc_pct >= PRIMARY_TARGET_SOC_CAP_PCT:
        kwh_fast = Decimal("0")
        kwh_taper = energy_raw
    else:
        kwh_fast = bateria_kwh * (PRIMARY_TARGET_SOC_CAP_PCT - arrival_soc_pct) / _HUNDRED
        kwh_taper = bateria_kwh * (target_soc_pct - PRIMARY_TARGET_SOC_CAP_PCT) / _HUNDRED

    fast_kw = peak_kw * DC_CURVE_FACTOR_TO_80
    taper_kw = peak_kw * DC_CURVE_FACTOR_80_TO_90
    hours = (kwh_fast / fast_kw) + (kwh_taper / taper_kw)
    charging_min = (hours * _SIXTY).quantize(_MIN_QUANT, rounding=ROUND_HALF_UP)

    eff_kw_raw = energy_raw / hours if hours > Decimal("0") else fast_kw
    effective_power_kw = eff_kw_raw.quantize(_KW_QUANT, rounding=ROUND_HALF_UP)
    curve_factor = (eff_kw_raw / peak_kw).quantize(_FACTOR_QUANT, rounding=ROUND_HALF_UP)
    return energy_added_kwh, charging_min, effective_power_kw, curve_factor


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
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> EvRouteOptimizationResult:
    """Evalúa si el trayecto EV requiere 0 o 1 parada y ordena los mejores cargadores DC."""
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

    assumptions = [
        (
            f"Curva de carga DC realista: potencia media efectiva = "
            f"min(cargador_kW, coche_DC_kW) x {DC_CURVE_FACTOR_TO_80:.2f} hasta 80% SoC "
            f"(y x {DC_CURVE_FACTOR_80_TO_90:.2f} en tramo 80-90% SoC por taper)."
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
        *extra_assumptions,
    ]
    warnings = list(extra_warnings)

    # Caso 1: 0 paradas necesarias (llega con >= margen_llegada_pct)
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
        return EvRouteOptimizationResult(
            origin=origin,
            destination=destination,
            base_distance_km=base_distance_km,
            base_duration_min=base_duration_min,
            bateria_kwh=bateria_kwh,
            consumo_ev_kwh_100km=consumo_ev_kwh_100km,
            potencia_max_dc_kw=potencia_max_dc_kw,
            soc_inicial_pct=soc_inicial_pct,
            margen_llegada_pct=margen_llegada_pct,
            valor_tiempo_eur_h=valor_tiempo_eur_h,
            stops_required=0,
            arrival_soc_without_stop_pct=arrival_soc_no_stop_pct,
            total_trip_duration_min=base_duration_min,
            candidate_count=len(candidates),
            best_stop=None,
            stops=[],
            combustion_comparison=comparison,
            data_freshness=data_freshness,
            source=source,
            degraded_mode=degraded_mode,
            assumptions=assumptions,
            warnings=list(dict.fromkeys(warnings)),
        )

    # Pre-chequeo teórico de viabilidad con 1 sola parada (incluso cargando hasta el 90%)
    max_leg1_kwh = max(Decimal("0"), bateria_kwh * (soc_inicial_pct - stop_reserve_pct) / _HUNDRED)
    max_leg2_kwh = max(
        Decimal("0"),
        bateria_kwh * (EXTENDED_TARGET_SOC_CAP_PCT - margen_llegada_pct) / _HUNDRED,
    )
    max_leg1_km = (max_leg1_kwh / consumo_ev_kwh_100km) * _HUNDRED
    max_leg2_km = (max_leg2_kwh / consumo_ev_kwh_100km) * _HUNDRED
    max_one_stop_km = (max_leg1_km + max_leg2_km).quantize(_MIN_QUANT, rounding=ROUND_HALF_UP)
    if (
        max_leg1_km <= Decimal("0")
        or max_leg2_km <= Decimal("0")
        or max_one_stop_km < base_distance_km
    ):
        raise EvRouteError(
            (
                f"Ruta de {base_distance_km:.1f} km inviable con 1 sola parada para una batería "
                f"de {bateria_kwh:.1f} kWh y consumo {consumo_ev_kwh_100km:.1f} kWh/100km "
                f"(alcance máximo teórico con 1 parada hasta 90% SoC: {max_one_stop_km:.1f} km)."
            ),
            code="INSUFFICIENT_BATTERY",
            hint=(
                "Divide el viaje en tramos con --parada / dos rutas, aumenta --soc-inicial "
                "(p. ej. 100%) o revisa --bateria-kwh y --consumo-ev."
            ),
        )

    if not candidates:
        raise EvRouteError(
            "No se encontraron cargadores rápidos DC (>=50 kW CCS2) en el corredor de la ruta.",
            code="NO_REACHABLE_CHARGER",
            hint=(
                "Prueba sin --offline, amplía el viaje con un punto intermedio o ejecuta "
                "'peseta ruta --ev --demo'."
            ),
        )

    dest_min_kwh = bateria_kwh * (margen_llegada_pct / _HUNDRED)
    evaluated: list[RankedEvStop] = []
    any_required_over_80 = False

    for cand in candidates:
        half_detour_km = cand.extra_km / _TWO
        leg1_km = cand.distance_from_origin_km + half_detour_km
        leg2_km = (
            max(Decimal("0"), base_distance_km - cand.distance_from_origin_km) + half_detour_km
        )

        leg1_kwh = (leg1_km / _HUNDRED) * consumo_ev_kwh_100km
        arrival_kwh = initial_energy_kwh - leg1_kwh
        arrival_soc_raw = (arrival_kwh / bateria_kwh) * _HUNDRED
        if arrival_soc_raw < stop_reserve_pct:
            continue

        leg2_kwh = (leg2_km / _HUNDRED) * consumo_ev_kwh_100km
        required_depart_kwh = leg2_kwh + dest_min_kwh
        required_depart_soc_raw = (required_depart_kwh / bateria_kwh) * _HUNDRED
        if required_depart_soc_raw > EXTENDED_TARGET_SOC_CAP_PCT:
            continue

        # Comprobamos 80% primero; solo subimos hasta 90% si es imprescindible para llegar
        target_soc_raw = max(arrival_soc_raw, required_depart_soc_raw)
        if target_soc_raw > PRIMARY_TARGET_SOC_CAP_PCT:
            any_required_over_80 = True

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
        total_stop_min = (charging_min + cand.extra_min).quantize(
            _MIN_QUANT, rounding=ROUND_HALF_UP
        )
        time_penalty_eur = round_eur((total_stop_min / _SIXTY) * valor_tiempo_eur_h)
        net_cost_eur = charge_cost_eur + detour_energy_cost_eur + time_penalty_eur

        depart_kwh = arrival_kwh + energy_added_kwh
        dest_soc_pct = (((depart_kwh - leg2_kwh) / bateria_kwh) * _HUNDRED).quantize(
            _PCT_QUANT, rounding=ROUND_HALF_UP
        )

        stop_point = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.name)
        google_url = build_google_maps_dir_url(origin, destination, stop_point)
        apple_url, apple_warning = build_apple_maps_dir_url(origin, destination, stop_point)
        if apple_warning not in warnings:
            warnings.append(apple_warning)

        evaluated.append(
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
            )
        )

    if not evaluated:
        raise EvRouteError(
            (
                f"Ningún cargador del corredor ({len(candidates)} evaluados) permite llegar con "
                f">={stop_reserve_pct:.0f}% SoC y alcanzar el destino con "
                f">={margen_llegada_pct:.0f}% SoC en 1 sola parada."
            ),
            code="NO_REACHABLE_CHARGER",
            hint=(
                "Aumenta --soc-inicial, reduce --margen-llegada (mín. 5%) o divide el trayecto "
                "en dos tramos."
            ),
        )

    avg_net_cost = round_eur(
        sum((s.net_cost_eur for s in evaluated), Decimal("0")) / Decimal(len(evaluated))
    )
    evaluated = [
        s.model_copy(update={"estimated_savings_eur": round_eur(avg_net_cost - s.net_cost_eur)})
        for s in evaluated
    ]

    evaluated.sort(
        key=lambda stop: (
            stop.net_cost_eur,
            stop.total_stop_min,
            stop.extra_km,
            stop.charger_id,
        )
    )
    ranked = [
        stop.model_copy(update={"rank": idx})
        for idx, stop in enumerate(evaluated[:max_stops], start=1)
    ]

    best = ranked[0]
    if any_required_over_80 and best.target_soc_pct > PRIMARY_TARGET_SOC_CAP_PCT:
        warnings.append(
            f"La parada óptima requiere cargar hasta {best.target_soc_pct:.0f}% SoC "
            "(por encima del 80% con mayor taper DC) para llegar con el margen pedido."
        )
    if any(s.price_source == "cpo_curated" for s in ranked):
        warnings.append(
            "Algunos precios EUR/kWh proceden del catálogo curado CPO (pago por uso sin "
            "suscripción, price_source='cpo_curated'); confirma la tarifa vigente en la app."
        )
    if APPLE_MAPS_MULTISTOP_WARNING not in warnings:
        warnings.append(APPLE_MAPS_MULTISTOP_WARNING)

    total_ev_energy = base_trip_kwh + best.detour_energy_kwh
    fast_charge_cost = best.charge_cost_eur + best.detour_energy_cost_eur
    comparison = build_combustion_comparison(
        base_distance_km=base_distance_km,
        trip_energy_kwh=total_ev_energy,
        fast_charge_kwh=best.energy_added_kwh,
        fast_charge_cost_eur=fast_charge_cost,
        home_electricity_price_eur_kwh=home_electricity_price_eur_kwh,
        combustion_fuel_type=combustion_fuel_type,
        combustion_consumption_l_100km=combustion_consumption_l_100km,
        combustion_price_eur_l=combustion_price_eur_l,
    )

    return EvRouteOptimizationResult(
        origin=origin,
        destination=destination,
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        bateria_kwh=bateria_kwh,
        consumo_ev_kwh_100km=consumo_ev_kwh_100km,
        potencia_max_dc_kw=potencia_max_dc_kw,
        soc_inicial_pct=soc_inicial_pct,
        margen_llegada_pct=margen_llegada_pct,
        valor_tiempo_eur_h=valor_tiempo_eur_h,
        stops_required=1,
        arrival_soc_without_stop_pct=arrival_soc_no_stop_pct,
        total_trip_duration_min=(base_duration_min + best.total_stop_min).quantize(
            _MIN_QUANT, rounding=ROUND_HALF_UP
        ),
        candidate_count=len(candidates),
        best_stop=best,
        stops=ranked,
        combustion_comparison=comparison,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


__all__ = [
    "DC_CURVE_FACTOR_80_TO_90",
    "DC_CURVE_FACTOR_TO_80",
    "DEFAULT_STOP_RESERVE_FLOOR_PCT",
    "EXTENDED_TARGET_SOC_CAP_PCT",
    "PRIMARY_TARGET_SOC_CAP_PCT",
    "build_combustion_comparison",
    "compute_dc_charging_metrics",
    "optimize_ev_route",
]
