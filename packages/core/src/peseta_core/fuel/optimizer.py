"""Optimizador determinista de paradas de repostaje por coste neto real."""

from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from peseta_core.fiscal.rules import round_eur
from peseta_core.fuel.maps import (
    APPLE_MAPS_MULTISTOP_WARNING,
    build_apple_maps_dir_url,
    build_google_maps_dir_url,
)
from peseta_core.fuel.models import (
    FuelRouteOptimizationResult,
    FuelType,
    GeoPoint,
    RankedFuelStop,
    StationCandidate,
)

_LITERS_QUANT = Decimal("0.001")
_PRICE_QUANT = Decimal("0.0001")
_HUNDRED = Decimal("100")
_SIXTY = Decimal("60")
_DEFAULT_RANGE_MARGIN = Decimal("0.90")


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
    time_value_eur_h: Decimal = Decimal("0.00"),
    corridor_avg_price_eur_l: Decimal | None = None,
    max_stops: int = 5,
    data_freshness: datetime | None = None,
    source: str = "peseta-core",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> FuelRouteOptimizationResult:
    """Evalúa y ordena gasolineras candidatas por coste neto real en Decimal."""
    assumptions = [
        f"Valor del tiempo aplicado en el desvío: {time_value_eur_h:.2f} EUR/h.",
        *extra_assumptions,
    ]
    warnings = list(extra_warnings)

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
    baseline_cost_eur = round_eur(liters_to_refuel * avg_price)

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

    evaluated: list[RankedFuelStop] = []
    for cand in reachable:
        stop_point = GeoPoint(lat=cand.lat, lon=cand.lon, label=cand.rotulo)
        detour_fuel_l = ((cand.extra_km / _HUNDRED) * consumption_l_per_100km).quantize(
            _LITERS_QUANT, rounding=ROUND_HALF_UP
        )
        refuel_cost_eur = round_eur(liters_to_refuel * cand.price_eur_l)
        detour_fuel_cost_eur = round_eur(detour_fuel_l * cand.price_eur_l)
        time_penalty_eur = round_eur((cand.extra_min / _SIXTY) * time_value_eur_h)
        net_cost_eur = refuel_cost_eur + detour_fuel_cost_eur + time_penalty_eur
        estimated_savings_eur = round_eur(baseline_cost_eur - net_cost_eur)

        google_url = build_google_maps_dir_url(origin, destination, stop_point)
        apple_url, apple_warning = build_apple_maps_dir_url(origin, destination, stop_point)
        if apple_warning not in warnings:
            warnings.append(apple_warning)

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

    evaluated.sort(
        key=lambda stop: (
            stop.net_cost_eur,
            stop.extra_km,
            stop.extra_min,
            stop.station_id,
        )
    )

    ranked = [
        stop.model_copy(update={"rank": idx})
        for idx, stop in enumerate(evaluated[:max_stops], start=1)
    ]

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

    return FuelRouteOptimizationResult(
        origin=origin,
        destination=destination,
        fuel_type=fuel_type,
        base_distance_km=base_distance_km,
        base_duration_min=base_duration_min,
        liters_to_refuel=liters_to_refuel,
        consumption_l_per_100km=consumption_l_per_100km,
        remaining_range_km=remaining_range_km,
        corridor_avg_price_eur_l=avg_price,
        candidate_count=len(candidates),
        best_stop=ranked[0] if ranked else None,
        stops=ranked,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )
