"""Tests deterministas de rendimiento, exactitud y etiquetas v0.8.0 en peseta-core."""

from __future__ import annotations

import itertools
import json
import random
import sys
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest

from peseta_core.data import load_curated_telco_offers
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.electricity.simulator import (
    ElectricitySimulationOutput,
    ElectricityTariff,
    HourlyConsumptionPoint,
    HourlyPricePoint,
    compare_tariffs,
    compare_tariffs_with_simulations,
    simulate_bill,
)
from peseta_core.energy.solar_ev_sim import simulate_solar_self_consumption
from peseta_core.ev.models import EvChargerCandidate
from peseta_core.ev.optimizer import optimize_ev_route
from peseta_core.fiscal.rules import Territory
from peseta_core.fuel.models import GeoPoint, StationCandidate
from peseta_core.fuel.optimizer import (
    _downsample_corridor_stations,
    optimize_fuel_multistop,
    optimize_fuel_stops,
)
from peseta_core.gas.models import GasSimulationOutput, GasTariffComparisonItem
from peseta_core.privacy import PiiLeakError, assert_no_pii, contains_pii, redact_pii
from peseta_core.reporting import render_markdown_report
from peseta_core.telco.models import (
    MobileLineRequirement,
    TelcoOptimizationRequest,
    TelcoTariffOffer,
)
from peseta_core.telco.optimizer import optimize_telco_bundle


def _station(
    idx: int,
    dist_km: float,
    price: float,
    extra_km: float = 0.0,
    extra_min: float = 0.0,
    lat: float | None = None,
    lon: float | None = None,
) -> StationCandidate:
    return StationCandidate(
        station_id=f"st-{idx}",
        rotulo=f"EST {idx}",
        municipality="Mun",
        province="Prov",
        address="C/ Prueba 1",
        schedule="24H",
        lat=lat if lat is not None else round(40.4 - idx * 0.02, 6),
        lon=lon if lon is not None else round(-3.7 + idx * 0.05, 6),
        price_eur_l=Decimal(f"{price:.3f}"),
        distance_from_origin_km=Decimal(f"{dist_km:.2f}"),
        extra_km=Decimal(f"{extra_km:.2f}"),
        extra_min=Decimal(f"{extra_min:.2f}"),
        route_progress=Decimal(f"{min(0.99, max(0.01, dist_km / 600.0)):.4f}"),
    )


def _brute_force_fuel_cost(
    stations: list[StationCandidate],
    *,
    base_d: float,
    tank_l: float,
    init_pct: float,
    res_pct: float,
    arr_pct: float,
    cons_l_100: float,
    stop_friction: float,
    vt_eur_h: float,
    max_stops: int | None = None,
) -> float:
    """Fuerza bruta exacta (regla Khuller de llenado óptimo) sobre subconjuntos pequeños."""
    c_km = cons_l_100 / 100.0
    init_l = tank_l * init_pct / 100.0
    res_l = tank_l * res_pct / 100.0
    arr_min_l = tank_l * arr_pct / 100.0
    vt_min = vt_eur_h / 60.0
    stop_pen = max(stop_friction, 5.0 * vt_min)
    eps = 1e-6

    ordered = sorted(stations, key=lambda s: float(s.distance_from_origin_km))
    best = float("inf")
    max_r = len(ordered) if max_stops is None else min(len(ordered), max_stops)
    for r in range(1, max_r + 1):
        for combo in itertools.combinations(ordered, r):
            curr_km = 0.0
            curr_l = init_l
            prev_h = 0.0
            total = 0.0
            feasible = True
            for idx, st in enumerate(combo):
                d = float(st.distance_from_origin_km)
                h = float(st.extra_km) * 0.5 * c_km
                p = float(st.price_eur_l)
                f_cost = float(st.extra_min) * vt_min + stop_pen
                leg_in = (d - curr_km) * c_km + prev_h + h
                arr_l = curr_l - leg_in
                min_req = res_l if idx > 0 or init_l >= res_l else 0.0
                if arr_l < min_req - eps or arr_l > tank_l + eps:
                    feasible = False
                    break
                if idx == len(combo) - 1:
                    leg_out = max(0.0, base_d - d) * c_km + h
                    target = arr_min_l + leg_out
                else:
                    nxt = combo[idx + 1]
                    nxt_h = float(nxt.extra_km) * 0.5 * c_km
                    leg_out = (float(nxt.distance_from_origin_km) - d) * c_km + h + nxt_h
                    target = res_l + leg_out if float(nxt.price_eur_l) < p else tank_l
                if target > tank_l + eps or arr_l > target + eps:
                    feasible = False
                    break
                total += (target - arr_l) * p + f_cost
                curr_km = d
                curr_l = target
                prev_h = h
            if feasible and total < best:
                best = total
    return best


def test_fuel_dp_matches_bruteforce_and_preserves_via_points() -> None:
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia")
    rng = random.Random(42)

    for trial in range(12):
        base_d = 420.0
        dists = sorted(rng.uniform(40.0, 380.0) for _ in range(7))
        cands = [
            _station(
                i,
                dists[i],
                rng.uniform(1.30, 1.75),
                extra_km=rng.uniform(0.0, 6.0),
                extra_min=rng.uniform(0.0, 5.0),
            )
            for i in range(7)
        ]
        max_st = 2 if trial % 3 == 0 else None
        bf = _brute_force_fuel_cost(
            cands,
            base_d=base_d,
            tank_l=24.0,
            init_pct=45.0,
            res_pct=15.0,
            arr_pct=15.0,
            cons_l_100=10.0,
            stop_friction=2.0,
            vt_eur_h=12.0,
            max_stops=max_st,
        )
        if bf == float("inf"):
            continue
        res = optimize_fuel_multistop(
            origin=origin,
            destination=dest,
            fuel_type="G95E5",
            base_distance_km=Decimal(f"{base_d:.1f}"),
            base_duration_min=Decimal("260"),
            tank_capacity_l=Decimal("24"),
            consumption_l_per_100km=Decimal("10.0"),
            candidates=cands,
            initial_fuel_pct=Decimal("45"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            time_value_eur_h=Decimal("12.00"),
            stop_friction_eur=Decimal("2.00"),
            max_stops=max_st,
        )
        # Recompute floating cost of chosen DP sequence using the same formula
        dp_cost = _brute_force_fuel_cost(
            [c for s in res.stops for c in cands if c.station_id == s.station_id],
            base_d=base_d,
            tank_l=24.0,
            init_pct=45.0,
            res_pct=15.0,
            arr_pct=15.0,
            cons_l_100=10.0,
            stop_friction=2.0,
            vt_eur_h=12.0,
            max_stops=len(res.stops),
        )
        assert abs(dp_cost - bf) <= 0.05

    # Round 2 P2 #1: via_points deben aparecer en cada RankedFuelStop URL en orden exacto de ruta
    via_early = GeoPoint(lat=40.1000, lon=-2.5000, label="Via1")
    via_late = GeoPoint(lat=39.7000, lon=-1.2000, label="Via2")
    stop_mid = _station(1, 300.0, 1.38, extra_km=1.0, extra_min=1.0, lat=39.9500, lon=-1.9500)
    stop_mid = stop_mid.model_copy(update={"route_progress": Decimal("0.5000")})
    stop_res = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("600"),
        base_duration_min=Decimal("360"),
        liters_to_refuel=Decimal("35"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[stop_mid],
        via_points=[via_early, via_late],
        via_progresses=[Decimal("0.2000"), Decimal("0.8000")],
    )
    assert len(stop_res.stops) == 1
    g_wps = parse_qs(urlparse(stop_res.stops[0].google_maps_url).query)["waypoints"][0].split("|")
    assert g_wps == [
        "40.100000,-2.500000",
        "39.950000,-1.950000",
        "39.700000,-1.200000",
    ]
    assert "40.100000%2C-2.500000+to:39.950000%2C-1.950000+to:39.700000%2C-1.200000" in (
        stop_res.stops[0].apple_maps_url
    )

    # _downsample_corridor_stations prioriza coste neto efectivo frente a precio bruto con desvío
    bad_cheap = _station(90, 100.0, 1.30, extra_km=60.0, extra_min=45.0)
    good_mid = _station(91, 101.0, 1.35, extra_km=0.5, extra_min=1.0)
    fillers = [_station(i, 102.0 + i * 0.2, 1.50 + i * 0.01, extra_km=1.0) for i in range(130)]
    kept = _downsample_corridor_stations(
        [bad_cheap, good_mid, *fillers],
        max_candidates=20,
        consumption_l_per_100km=Decimal("8.0"),
        ref_liters=Decimal("40.0"),
    )
    kept_ids = {s.station_id for s in kept}
    assert "st-91" in kept_ids


def test_ev_dp_feasibility_speed_and_via_urls() -> None:
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia")
    cands = [
        EvChargerCandidate(
            charger_id=f"c-{i}",
            name=f"CHG {i}",
            operator=f"OP{i % 5}",
            municipality="M",
            province="P",
            address="A",
            lat=round(40.4 - i * 0.004, 6),
            lon=round(-3.7 + i * 0.015, 6),
            max_power_kw=Decimal(str([50, 100, 150, 300][i % 4])),
            connector_type="CCS2",
            price_eur_kwh=Decimal(f"{0.39 + (i % 5) * 0.07:.2f}"),
            price_source="cpo_curated",
            distance_from_origin_km=Decimal(f"{10 + i * 5.9:.2f}"),
            extra_km=Decimal(f"{(i % 4) * 1.5:.2f}"),
            extra_min=Decimal(f"{(i % 4) * 2.0:.2f}"),
            route_progress=Decimal(f"{min(0.99, (10 + i * 5.9) / 900.0):.4f}"),
        )
        for i in range(150)
    ]
    via_pt = GeoPoint(lat=40.0500, lon=-2.1000, label="ViaEV")
    t0 = time.perf_counter()
    res = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("900"),
        base_duration_min=Decimal("520"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("18"),
        potencia_max_dc_kw=Decimal("150"),
        candidates=cands,
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("15"),
        via_points=[via_pt],
        via_progresses=[Decimal("0.3000")],
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res.stops_required >= 2
    assert res.final_destination_soc_pct >= Decimal("15")
    assert all(s.arrival_soc_pct >= Decimal("10") for s in res.planned_stops)
    assert all("40.050000%2C-2.100000" in s.google_maps_url for s in res.planned_stops)
    budget_ms = 500.0 if sys.gettrace() is None else 20000.0
    assert elapsed_ms < budget_ms, f"EV DP tardó {elapsed_ms:.1f} ms (>= {budget_ms:.0f} ms)"


def test_telco_dp_exactness_and_speed() -> None:
    offers = load_curated_telco_offers()
    req = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[
            MobileLineRequirement(min_gb=30),
            MobileLineRequirement(min_gb=50),
            MobileLineRequirement(min_gb=100),
        ],
        needs_landline=True,
        current_monthly_eur=Decimal("85"),
    )
    t0 = time.perf_counter()
    out = optimize_telco_bundle(req, offers)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert out.best_overall.effective_rank_annual_eur > Decimal("0")
    assert out.best_single_operator is not None
    assert out.best_split is not None
    assert elapsed_ms < 50.0

    # Verificar exactitud DP frente a fuerza bruta 3^N en un caso con 3 líneas y slots mixtos
    base = TelcoTariffOffer(
        offer_id="conv-x",
        operator="OpA",
        tariff_name="Conv X",
        kind="convergent",
        fiber_mbps=600,
        mobile_gb=50,
        included_mobile_lines=1,
        max_extra_lines=1,
        extra_mobile_line_eur_month=Decimal("9.00"),
        extra_mobile_line_gb=100,
        monthly_eur=Decimal("40.00"),
        includes_landline=True,
        networks=["movistar"],
    )
    mobs = [
        TelcoTariffOffer(
            offer_id="m-50",
            operator="OpB",
            tariff_name="M50",
            kind="mobile_only",
            mobile_gb=50,
            monthly_eur=Decimal("6.00"),
            networks=["orange"],
        ),
        TelcoTariffOffer(
            offer_id="m-120",
            operator="OpB",
            tariff_name="M120",
            kind="mobile_only",
            mobile_gb=120,
            monthly_eur=Decimal("12.00"),
            networks=["orange"],
        ),
    ]
    req_small = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[
            MobileLineRequirement(min_gb=40),
            MobileLineRequirement(min_gb=80),
            MobileLineRequirement(min_gb=40),
        ],
    )
    res_small = optimize_telco_bundle(req_small, [base, *mobs])
    # Óptimo: línea 0 incluida (0€), línea 1 extra 100GB (9€), línea 2 m-50 (6€)
    # Total mensual: 40 + 0 + 9 + 6 = 55€ -> 660€/año
    assert res_small.best_overall.definitive_annual_eur == Decimal("660.00")


def test_electricity_preagg_zero_cent_parity_8760h() -> None:
    start_dt = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    hourly = [
        HourlyConsumptionPoint(
            ts_utc=start_dt + timedelta(hours=h),
            kwh=Decimal(
                f"{0.3 + 0.4 * ((h % 24 in range(18, 23)) + (h % 24 in range(10, 14))):.3f}"
            ),
        )
        for h in range(8760)
    ]
    prices = [
        HourlyPricePoint(
            ts_utc=start_dt + timedelta(hours=h),
            price_eur_kwh=Decimal(f"{0.08 + (h % 24) * 0.005:.4f}"),
        )
        for h in range(8760)
    ]
    tariffs = [
        ElectricityTariff(
            offer_id="fix-1",
            marketer="M1",
            tariff_name="Fija",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("28.50"),
            power_p2_eur_kw_year=Decimal("2.10"),
            energy_p1_eur_kwh=Decimal("0.1450"),
            energy_p2_eur_kwh=Decimal("0.1450"),
            energy_p3_eur_kwh=Decimal("0.1450"),
        ),
        ElectricityTariff(
            offer_id="tou-1",
            marketer="M2",
            tariff_name="3 Periodos",
            mode="three_periods",
            power_p1_eur_kw_year=Decimal("27.00"),
            power_p2_eur_kw_year=Decimal("1.90"),
            energy_p1_eur_kwh=Decimal("0.1800"),
            energy_p2_eur_kwh=Decimal("0.1300"),
            energy_p3_eur_kwh=Decimal("0.0850"),
        ),
        ElectricityTariff(
            offer_id="idx-1",
            marketer="M3",
            tariff_name="Indexada",
            mode="indexed",
            power_p1_eur_kw_year=Decimal("26.90"),
            power_p2_eur_kw_year=Decimal("1.50"),
            indexed_fee_eur_month=Decimal("3.00"),
        ),
    ]
    rep, sims = compare_tariffs_with_simulations(
        baseline_total_eur=Decimal("900.00"),
        tariffs=tariffs,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        hourly_consumption=hourly,
        hourly_prices=prices,
    )
    rep_legacy = compare_tariffs(
        baseline_total_eur=Decimal("900.00"),
        tariffs=tariffs,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        hourly_consumption=hourly,
        hourly_prices=prices,
    )
    assert rep == rep_legacy
    assert len(sims) == len(rep.comparisons) == len(tariffs)
    sims_by_id = {sim.tariff_id: sim for sim in sims}
    for comp, sim in zip(rep.comparisons, sims, strict=True):
        assert comp.offer_id == sim.tariff_id
        assert comp.simulated_total_eur == sim.total_eur
    for tariff in tariffs:
        indiv = simulate_bill(
            tariff=tariff,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            hourly_consumption=hourly,
            hourly_prices=prices,
        )
        assert sims_by_id[tariff.offer_id].total_eur == indiv.total_eur
        assert sims_by_id[tariff.offer_id].energy_eur == indiv.energy_eur


def test_compare_tariffs_with_simulations_duplicate_and_empty_offer_id() -> None:
    """No debe colisionar ni sobrescribir simulaciones/permanencia ante offer_id repetido o vacío."""
    tariffs = [
        ElectricityTariff(
            offer_id="dup-id",
            marketer="Cara",
            tariff_name="Oferta Cara",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("30.00"),
            power_p2_eur_kw_year=Decimal("2.00"),
            energy_p1_eur_kwh=Decimal("0.2200"),
            energy_p2_eur_kwh=Decimal("0.2200"),
            energy_p3_eur_kwh=Decimal("0.2200"),
            permanence_months=12,
        ),
        ElectricityTariff(
            offer_id="dup-id",
            marketer="Barata",
            tariff_name="Oferta Barata",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("25.00"),
            power_p2_eur_kw_year=Decimal("1.00"),
            energy_p1_eur_kwh=Decimal("0.1100"),
            energy_p2_eur_kwh=Decimal("0.1100"),
            energy_p3_eur_kwh=Decimal("0.1100"),
            permanence_months=0,
        ),
        ElectricityTariff(
            offer_id="",
            marketer="VaciaA",
            tariff_name="Sin ID A",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("28.00"),
            power_p2_eur_kw_year=Decimal("1.50"),
            energy_p1_eur_kwh=Decimal("0.1500"),
            energy_p2_eur_kwh=Decimal("0.1500"),
            energy_p3_eur_kwh=Decimal("0.1500"),
            permanence_months=6,
        ),
        ElectricityTariff(
            offer_id="",
            marketer="VaciaB",
            tariff_name="Sin ID B",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("27.00"),
            power_p2_eur_kw_year=Decimal("1.50"),
            energy_p1_eur_kwh=Decimal("0.1300"),
            energy_p2_eur_kwh=Decimal("0.1300"),
            energy_p3_eur_kwh=Decimal("0.1300"),
            permanence_months=3,
        ),
    ]
    rep, ordered_sims = compare_tariffs_with_simulations(
        baseline_total_eur=Decimal("100.00"),
        tariffs=tariffs,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=Decimal("80"),
        consumption_p2_kwh=Decimal("80"),
        consumption_p3_kwh=Decimal("100"),
    )
    assert len(ordered_sims) == 4
    assert len(rep.comparisons) == 4
    assert [c.marketer for c in rep.comparisons] == ["Barata", "VaciaB", "VaciaA", "Cara"]
    assert [c.permanence_months for c in rep.comparisons] == [0, 3, 6, 12]
    assert [s.marketer for s in ordered_sims] == ["Barata", "VaciaB", "VaciaA", "Cara"]
    assert rep.best_offer is not None
    assert rep.best_offer.marketer == "Barata"
    assert ordered_sims[0].total_eur == rep.best_offer.simulated_total_eur
    assert ordered_sims[3].total_eur > ordered_sims[0].total_eur


def test_solar_seasonal_projection_june_and_dec_within_5_pct() -> None:
    def _res_kwh(local_hr: int) -> Decimal:
        if 0 <= local_hr < 7:
            return Decimal("0.20")
        if 7 <= local_hr < 9:
            return Decimal("0.55")
        if 9 <= local_hr < 14:
            return Decimal("0.40")
        if 14 <= local_hr < 18:
            return Decimal("0.35")
        if 18 <= local_hr < 23:
            return Decimal("0.75")
        return Decimal("0.25")

    start_dt = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    hourly_year = [
        HourlyConsumptionPoint(
            ts_utc=start_dt + timedelta(hours=h),
            kwh=_res_kwh((start_dt + timedelta(hours=h)).astimezone(MADRID_TZ).hour),
        )
        for h in range(8760)
    ]
    tariff = ElectricityTariff(
        offer_id="solar-tou",
        marketer="M1",
        tariff_name="2.0TD Solar",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("28.50"),
        power_p2_eur_kw_year=Decimal("2.10"),
        energy_p1_eur_kwh=Decimal("0.18"),
        energy_p2_eur_kwh=Decimal("0.14"),
        energy_p3_eur_kwh=Decimal("0.09"),
    )
    full = simulate_solar_self_consumption(
        hourly_year,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="IV",
        surplus_price_eur_kwh=Decimal("0.07"),
    )
    june_pts = [
        p
        for p in hourly_year
        if date(2025, 6, 10) <= p.ts_utc.astimezone(MADRID_TZ).date() <= date(2025, 6, 16)
    ]
    dec_pts = [
        p
        for p in hourly_year
        if date(2025, 12, 10) <= p.ts_utc.astimezone(MADRID_TZ).date() <= date(2025, 12, 16)
    ]
    s_jun = simulate_solar_self_consumption(
        june_pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="IV",
        surplus_price_eur_kwh=Decimal("0.07"),
    )
    s_dec = simulate_solar_self_consumption(
        dec_pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="IV",
        surplus_price_eur_kwh=Decimal("0.07"),
    )
    jun_err = abs(s_jun.annual_savings_eur - full.annual_savings_eur) / full.annual_savings_eur
    dec_err = abs(s_dec.annual_savings_eur - full.annual_savings_eur) / full.annual_savings_eur
    assert jun_err < Decimal("0.05")
    assert dec_err < Decimal("0.05")
    assert s_jun.kwh_generated_period > s_dec.kwh_generated_period
    assert any("estacionalmente" in w for w in s_jun.warnings)
    assert any("estacional" in a.lower() for a in s_dec.assumptions)


def test_privacy_redactor_fast_path_and_recall() -> None:
    clean_json = json.dumps(
        {
            "items": [
                {
                    "id": i,
                    "kwh": round(0.1234 * i, 4),
                    "eur": round(12.34 + i, 2),
                    "date": "2025-06-15",
                    "label": "Consumo valle periodo tres factura",
                }
                for i in range(150)
            ]
        }
    )
    assert len(clean_json) >= 15_000
    t0 = time.perf_counter()
    for _ in range(20):
        assert assert_no_pii(clean_json) == clean_json
    avg_ms = (time.perf_counter() - t0) / 20.0 * 1000.0
    assert avg_ms < 5.0

    # Recall en casos adversarios incluyendo Unicode que cambia longitud (ß -> SS) y CIF con guiones
    samples = [
        ("IBAN", "ES91 2100 0418 4502 0005 1332"),
        ("CUPS", "ES0021000000000001RK"),
        ("EMAIL", "usuario.test@ejemplo.es"),
        ("DNI_NIE", "12345678Z"),
        ("CIF", "B12345674"),
        ("CIF", "B-1-2-3-4-5-6-7-4"),
        ("MATRICULA", "1234 BCD"),
        ("MATRICULA", "M-1234-AB"),
        ("TELEFONO", "+34 612 345 678"),
    ]
    for expected_type, val in samples:
        text = f"Straße dato: {val} fin"
        assert contains_pii(text), f"Missed {expected_type}: {val}"
        red = redact_pii(text)
        assert val not in red.redacted_text
        assert any(f.entity_type == expected_type for f in red.findings)
        with pytest.raises(PiiLeakError):
            assert_no_pii(text)


@pytest.mark.parametrize(
    ("territory", "expected_label"),
    [
        ("PENINSULA_BALEARES", "Península/Baleares"),
        ("CANARIAS", "Canarias"),
        ("CEUTA", "Ceuta"),
        ("MELILLA", "Melilla"),
    ],
)
def test_markdown_report_uses_human_territory_labels(
    territory: Territory,
    expected_label: str,
) -> None:
    tariff = ElectricityTariff(
        offer_id="rep-t1",
        marketer="Demo",
        tariff_name="Fija",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("28.00"),
        power_p2_eur_kw_year=Decimal("2.00"),
        energy_p1_eur_kwh=Decimal("0.15"),
        energy_p2_eur_kwh=Decimal("0.15"),
        energy_p3_eur_kwh=Decimal("0.15"),
    )
    report = compare_tariffs(
        baseline_total_eur=Decimal("80.00"),
        tariffs=[tariff],
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        territory=territory,
        consumption_p1_kwh=Decimal("80"),
        consumption_p2_kwh=Decimal("80"),
        consumption_p3_kwh=Decimal("100"),
    )
    elec_out = ElectricitySimulationOutput(
        input_mode="manual",
        source="test",
        territory=territory,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        billing_days=31,
        is_annual_projection=True,
        report=report,
    )
    gas_item = GasTariffComparisonItem(
        rank=1,
        offer_id="g1",
        marketer="Demo",
        tariff_name="TUR.1",
        tariff_type="TUR",
        toll="RL1",
        simulated_total_eur=Decimal("40.00"),
        annualized_eur=Decimal("480.00"),
        savings_period_eur=Decimal("5.00"),
        savings_annual_eur=Decimal("60.00"),
    )
    gas_out = GasSimulationOutput(
        input_mode="kwh",
        source="test",
        territory=territory,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
        billing_days=31,
        is_annual_projection=True,
        total_kwh=Decimal("300"),
        annualized_kwh=Decimal("3532"),
        current_toll="RL1",
        inferred_toll="RL1",
        baseline_total_eur=Decimal("45.00"),
        baseline_annualized_eur=Decimal("529.84"),
        best_offer=gas_item,
        tur_offer=gas_item,
        comparisons=[gas_item],
    )
    md = render_markdown_report(electricity=elec_out, gas=gas_out)
    assert f"· {expected_label})" in md
    assert "PENINSULA_BALEARES" not in md


def test_redactor_unicode_dotless_i_long_s_regression() -> None:
    """U+0131/U+017F/U+212A no deben romper la detección de emails/PII en el fast-path."""
    s1 = "nifa@b.es\u017fdniES0021000000000001ABCD"
    s2 = "a@b.es\u0131x1234567lk"
    assert contains_pii(s1) is True
    assert "a@b.es" not in redact_pii(s2).redacted_text


def test_solar_projection_virtual_battery_carries_credit_across_months() -> None:
    """La batería virtual proyectada a 12 meses acumula excedentes antes de descontar cuota."""
    tariff = ElectricityTariff(
        offer_id="vb-test",
        marketer="Demo",
        tariff_name="BV Fija",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("26.00"),
        power_p2_eur_kw_year=Decimal("0.80"),
        energy_p1_eur_kwh=Decimal("0.18"),
        energy_p2_eur_kwh=Decimal("0.14"),
        energy_p3_eur_kwh=Decimal("0.10"),
        surplus_compensation_eur_kwh=Decimal("0.08"),
    )

    def _build_points(start: datetime, days: int) -> list[HourlyConsumptionPoint]:
        out: list[HourlyConsumptionPoint] = []
        for h in range(days * 24):
            dt = start + timedelta(hours=h)
            hr = dt.astimezone(MADRID_TZ).hour
            kwh = Decimal("0.20") if 10 <= hr <= 16 else Decimal("0.50")
            out.append(HourlyConsumptionPoint(ts_utc=dt, kwh=kwh))
        return out

    sim_year = simulate_solar_self_consumption(
        _build_points(datetime(2025, 1, 1, 0, 0, tzinfo=UTC), 365),
        installed_kwp=Decimal("5.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="III",
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("10.00"),
    )
    sim_week = simulate_solar_self_consumption(
        _build_points(datetime(2025, 6, 9, 0, 0, tzinfo=UTC), 7),
        installed_kwp=Decimal("5.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="III",
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("10.00"),
    )
    err_pct = abs(
        (sim_week.annual_savings_eur - sim_year.annual_savings_eur) / sim_year.annual_savings_eur
    ) * Decimal("100")
    assert err_pct < Decimal("5.0"), (
        f"BV err={err_pct:.2f}% ({sim_week.annual_savings_eur} vs {sim_year.annual_savings_eur})"
    )
