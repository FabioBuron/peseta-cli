"""Suite reproducible de benchmarks y verificación de precisión de peseta."""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from peseta_cli.clients.miteco import MitecoStation
from peseta_cli.services.fuel import _project_miteco_stations_on_corridor
from peseta_core.data import (
    load_curated_gas_tariffs,
    load_curated_tariffs,
    load_curated_telco_offers,
    load_demo_profile,
)
from peseta_core.electricity import (
    HourlyConsumptionPoint,
    HourlyPricePoint,
    compare_tariffs,
    parse_cnmc_qr,
    simulate_bill,
)
from peseta_core.energy.solar_ev_sim import simulate_solar_self_consumption
from peseta_core.ev.models import EvChargerCandidate
from peseta_core.ev.optimizer import optimize_ev_route
from peseta_core.fuel.models import FuelRouteRequest, GeoPoint, StationCandidate
from peseta_core.fuel.optimizer import optimize_fuel_multistop
from peseta_core.gas import parse_cnmc_gas_qr, simulate_gas_bill
from peseta_core.gas.heating import compare_heating_systems
from peseta_core.insurance import verify_policy_grounding
from peseta_core.insurance.deductible import analyze_insurance_deductible
from peseta_core.maps_url import MapUrlParseError, validate_maps_url_security
from peseta_core.mortgage.calculator import analyze_mortgage_bonuses
from peseta_core.mortgage.models import BonusProductInput
from peseta_core.privacy import DNI_LETTERS, PiiLeakError, assert_no_pii, redact_pii
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoOptimizationRequest,
    optimize_telco_bundle,
)
from peseta_core.telco.models import TelcoTariffOffer

ROOT_DIR = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class CliBenchResult:
    """Métricas de arranque en frío para un comando CLI."""

    label: str
    command: list[str]
    runs: int
    mean_ms: float
    median_ms: float
    min_ms: float
    max_ms: float


@dataclass(frozen=True)
class CoreBenchResult:
    """Métricas de throughput y latencia por operación en peseta-core."""

    label: str
    iterations: int
    total_ms: float
    ops_per_sec: float
    p50_ms: float
    p95_ms: float


@dataclass(frozen=True)
class AccuracyCheckResult:
    """Resultado determinista de una comprobación de precisión/exactitud."""

    name: str
    passed: bool
    summary: str
    metrics: dict[str, Any] = field(default_factory=dict)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int((pct / 100.0) * len(sorted_vals) + 0.5) - 1))
    return sorted_vals[idx]


def _make_valid_cups(digits: str) -> str:
    """Genera un CUPS sintético válido con dígitos de control correctos."""
    rem = int(digits) % 529
    return f"ES{digits}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}0F"


def _make_synthetic_hourly_profile(start_dt: datetime, hours: int) -> list[HourlyConsumptionPoint]:
    """Genera una curva horaria sintética determinista realista."""
    pts: list[HourlyConsumptionPoint] = []
    for h in range(hours):
        ts = start_dt + timedelta(hours=h)
        hod = ts.hour
        if 10 <= hod <= 18:
            kwh = Decimal("0.60")
        elif 19 <= hod <= 22:
            kwh = Decimal("0.45")
        else:
            kwh = Decimal("0.20")
        pts.append(HourlyConsumptionPoint(ts_utc=ts, kwh=kwh))
    return pts


def _make_synthetic_hourly_prices(start_dt: datetime, hours: int) -> list[HourlyPricePoint]:
    """Genera precios horarios sintéticos deterministas para tarifas indexadas."""
    pts: list[HourlyPricePoint] = []
    for h in range(hours):
        ts = start_dt + timedelta(hours=h)
        hod = ts.hour
        if 10 <= hod <= 13 or 18 <= hod <= 21:
            price = Decimal("0.185")
        elif 8 <= hod <= 23:
            price = Decimal("0.135")
        else:
            price = Decimal("0.095")
        pts.append(HourlyPricePoint(ts_utc=ts, price_eur_kwh=price))
    return pts


def _make_synthetic_corridor_polyline(
    origin: GeoPoint,
    destination: GeoPoint,
    num_points: int,
) -> list[tuple[float, float]]:
    """Interpola linealmente una polilínea sintética entre origen y destino."""
    pts: list[tuple[float, float]] = []
    denom = max(1, num_points - 1)
    for i in range(num_points):
        t = i / denom
        lat = origin.lat + (destination.lat - origin.lat) * t
        lon = origin.lon + (destination.lon - origin.lon) * t
        pts.append((lat, lon))
    return pts


def _make_synthetic_fuel_stations(
    origin: GeoPoint,
    destination: GeoPoint,
    count: int,
    base_distance_km: Decimal,
) -> list[StationCandidate]:
    """Genera `count` estaciones sintéticas distribuidas en el corredor."""
    candidates: list[StationCandidate] = []
    dist_f = float(base_distance_km)
    for i in range(count):
        progress = 0.03 + 0.94 * (i / max(1, count - 1))
        lat = origin.lat + (destination.lat - origin.lat) * progress
        lon = origin.lon + (destination.lon - origin.lon) * progress
        # Variación determinista de precio y desvío pequeño
        price = Decimal(f"{1.39 + (i % 23) * 0.015:.3f}")
        extra_km = Decimal(f"{(i % 5) * 0.4:.2f}")
        extra_min = Decimal(f"{(i % 5) * 0.6:.2f}")
        candidates.append(
            StationCandidate(
                station_id=f"ST-{i:04d}",
                rotulo=f"ESTACION {i % 7}",
                municipality="Municipio Sintético",
                province="Provincia",
                address=f"Autovia A-4 km {int(progress * dist_f)}",
                schedule="L-D: 24H",
                lat=lat,
                lon=lon,
                price_eur_l=price,
                pump_price_eur_l=price,
                discount_applied_eur_l=Decimal("0.000"),
                leg_direction="outbound",
                route_progress=Decimal(f"{progress:.4f}"),
                distance_from_origin_km=Decimal(f"{progress * dist_f:.2f}"),
                extra_km=extra_km,
                extra_min=extra_min,
            )
        )
    return candidates


def _make_synthetic_ev_chargers(
    origin: GeoPoint,
    destination: GeoPoint,
    count: int,
    base_distance_km: Decimal,
) -> list[EvChargerCandidate]:
    """Genera `count` cargadores EV sintéticos distribuidos en el corredor."""
    chargers: list[EvChargerCandidate] = []
    dist_f = float(base_distance_km)
    for i in range(count):
        progress = 0.05 + 0.90 * (i / max(1, count - 1))
        lat = origin.lat + (destination.lat - origin.lat) * progress
        lon = origin.lon + (destination.lon - origin.lon) * progress
        power = Decimal(str([120, 150, 200, 250, 350][i % 5]))
        price = Decimal(f"{0.39 + (i % 9) * 0.04:.2f}")
        chargers.append(
            EvChargerCandidate(
                charger_id=f"EV-{i:04d}",
                name=f"Cargador Sintético {i}",
                operator=["IONITY", "Zunder", "Iberdrola", "Tesla"][i % 4],
                municipality="Municipio EV",
                province="Provincia",
                address=f"Area Servicio km {int(progress * dist_f)}",
                lat=lat,
                lon=lon,
                max_power_kw=power,
                connector_type="CCS2",
                available_connectors=2,
                total_connectors=4,
                status="available",
                price_eur_kwh=price,
                price_source="cpo_curated",
                leg_direction="outbound",
                route_progress=Decimal(f"{progress:.4f}"),
                distance_from_origin_km=Decimal(f"{progress * dist_f:.2f}"),
                extra_km=Decimal(f"{(i % 4) * 0.5:.2f}"),
                extra_min=Decimal(f"{(i % 4) * 0.8:.2f}"),
            )
        )
    return chargers


def _make_synthetic_miteco_stations(
    origin: GeoPoint,
    destination: GeoPoint,
    count: int,
) -> list[MitecoStation]:
    """Genera `count` estaciones MITECO sintéticas (mezcla dentro/fuera de corredor)."""
    stations: list[MitecoStation] = []
    for i in range(count):
        t = (i % 1000) / 999.0
        # 10% cerca del corredor, 90% dispersas por la península
        if i % 10 == 0:
            lat_off = ((i % 7) - 3) * 0.008
            lon_off = ((i % 5) - 2) * 0.008
        else:
            lat_off = ((i % 37) - 18) * 0.25
            lon_off = ((i % 41) - 20) * 0.25
        lat = origin.lat + (destination.lat - origin.lat) * t + lat_off
        lon = origin.lon + (destination.lon - origin.lon) * t + lon_off
        price = Decimal(f"{1.42 + (i % 19) * 0.012:.3f}")
        stations.append(
            MitecoStation(
                station_id=f"MIT-{i:05d}",
                rotulo=f"MARCA {i % 8}",
                municipality="Municipio",
                province="Provincia",
                address=f"CARRETERA KM {i % 500}",
                schedule="L-D: 24H",
                margen="D" if i % 2 == 0 else "I",
                lat=lat,
                lon=lon,
                prices={"G95E5": price},
            )
        )
    return stations


def _make_clean_json_15kb() -> str:
    """Construye un payload JSON limpio (~15 KB) sin PII para benchmarking."""
    entries = [
        {
            "id": f"OFR-2026-{i:04d}",
            "producto": "Electricidad 2.0TD",
            "consumo_kwh": 120.5 + (i % 50),
            "importe_eur": round(18.25 + (i % 30) * 0.42, 2),
            "codigo_postal": "28013",
            "precio_l": 1.549,
            "distancia_km": 482.5,
        }
        for i in range(95)
    ]
    payload = json.dumps({"resumen": "benchmark-clean", "items": entries}, ensure_ascii=False)
    return payload


def bench_cli_cold_start(cli_runs: int) -> list[CliBenchResult]:
    """Mide tiempo extremo a extremo (cold-start de subproceso) de comandos clave."""
    venv_peseta = ROOT_DIR / ".venv" / "bin" / "peseta"
    peseta_bin = str(venv_peseta if venv_peseta.is_file() else Path(sys.executable))
    prefix = [peseta_bin] if venv_peseta.is_file() else [peseta_bin, "-m", "peseta_cli.cli"]

    commands: list[tuple[str, list[str]]] = [
        ("venv: peseta --version", [*prefix, "--version"]),
        ("venv: peseta --help", [*prefix, "--help"]),
        ("venv: peseta luz --help", [*prefix, "luz", "--help"]),
        ("venv: peseta describe --json", [*prefix, "describe", "--json"]),
        ("venv: luz --demo --json", [*prefix, "luz", "--demo", "--json"]),
        ("venv: telco --demo --json", [*prefix, "telco", "--demo", "--json"]),
        ("venv: gas --demo --json", [*prefix, "gas", "--demo", "--json"]),
        ("venv: ruta --demo --json", [*prefix, "ruta", "--demo", "--json"]),
    ]

    results: list[CliBenchResult] = []
    env = dict(os.environ)
    env.setdefault("NO_COLOR", "1")
    for label, cmd in commands:
        timings_ms: list[float] = []
        for _ in range(cli_runs):
            t0 = time.perf_counter()
            proc = subprocess.run(
                cmd,
                cwd=ROOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            t1 = time.perf_counter()
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Fallo en benchmark CLI {label} (rc={proc.returncode}): {proc.stderr}"
                )
            timings_ms.append((t1 - t0) * 1000.0)

        results.append(
            CliBenchResult(
                label=label,
                command=cmd,
                runs=cli_runs,
                mean_ms=statistics.mean(timings_ms),
                median_ms=statistics.median(timings_ms),
                min_ms=min(timings_ms),
                max_ms=max(timings_ms),
            )
        )
    return results


def bench_core_throughput(iterations: int) -> list[CoreBenchResult]:
    """Mide throughput (ops/s) y latencias p50/p95 de todos los motores modernos."""
    demo = load_demo_profile()
    qr = parse_cnmc_qr(demo.qr_url)
    local_days = [pt.ts_utc.date() for pt in demo.hourly_consumption]
    elec_start = min(local_days)
    elec_end = max(local_days)

    elec_tariffs = load_curated_tariffs()
    gas_tariffs = load_curated_gas_tariffs()
    year_pts = _make_synthetic_hourly_profile(datetime(2025, 1, 1, tzinfo=UTC), 8760)
    year_prices = _make_synthetic_hourly_prices(datetime(2025, 1, 1, tzinfo=UTC), 8760)
    year_start = date(2025, 1, 1)
    year_end = date(2025, 12, 31)
    baseline_year = simulate_bill(
        tariff=elec_tariffs[0],
        start_date=year_start,
        end_date=year_end,
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        territory="PENINSULA_BALEARES",
        hourly_consumption=year_pts,
    ).total_eur

    gas_scen = demo.gas_demo
    ins_scen = demo.insurance_demo
    assert gas_scen is not None and ins_scen is not None

    clean_payload = (
        "Factura resumen Iberia Energía. Consumo 1850.00 kWh. Importe 140.81 EUR. "
        "CP 28013 Madrid. Sin identificadores personales."
    )
    clean_json_15kb = _make_clean_json_15kb()
    valid_cups = _make_valid_cups("0021000000000101")
    dirty_payload = (
        f"Titular {valid_cups} · DNI 12345678Z · IBAN ES9121000418450200051332 · "
        "Tel 612345678 · cliente@ejemplo.es · Consumo 120 kWh."
    )
    gas_qr_url = (
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={valid_cups}"
        "&cp=28013&p=RL2&iniF=01/11/2026&finF=31/12/2026&cf=1850&ca=8500&imp=140.81"
    )
    telco_offers = load_curated_telco_offers()
    telco_req = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[MobileLineRequirement(min_gb=50), MobileLineRequirement(min_gb=100)],
        current_monthly_eur=Decimal("68.00"),
    )

    malaga = GeoPoint(lat=36.7213, lon=-4.4214, label="Málaga")
    bilbao = GeoPoint(lat=43.2630, lon=-2.9350, label="Bilbao")
    fuel_dist_km = Decimal("890")
    fuel_stations_550 = _make_synthetic_fuel_stations(malaga, bilbao, 550, fuel_dist_km)

    ev_origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    ev_dest = GeoPoint(lat=36.7213, lon=-4.4214, label="Málaga")
    ev_dist_km = Decimal("900")
    ev_chargers_150 = _make_synthetic_ev_chargers(ev_origin, ev_dest, 150, ev_dist_km)

    corridor_poly = _make_synthetic_corridor_polyline(malaga, bilbao, 3000)
    miteco_stations_11400 = _make_synthetic_miteco_stations(malaga, bilbao, 11400)
    corridor_req = FuelRouteRequest(
        origin="Málaga",
        destination="Bilbao",
        fuel_type="G95E5",
        corridor_radius_m=5000,
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.5"),
    )

    mortgage_products = [
        BonusProductInput(
            name="Nómina",
            bank_annual_cost_eur=Decimal("0"),
            external_annual_cost_eur=Decimal("0"),
            tin_discount_pct=Decimal("0.30"),
        ),
        BonusProductInput(
            name="Seguro Hogar",
            bank_annual_cost_eur=Decimal("320"),
            external_annual_cost_eur=Decimal("190"),
            tin_discount_pct=Decimal("0.15"),
        ),
        BonusProductInput(
            name="Seguro Vida",
            bank_annual_cost_eur=Decimal("480"),
            external_annual_cost_eur=Decimal("210"),
            tin_discount_pct=Decimal("0.25"),
        ),
    ]

    def _run_elec() -> None:
        simulate_bill(
            tariff=demo.current_tariff,
            start_date=elec_start,
            end_date=elec_end,
            contracted_power_p1_kw=qr.contracted_power_p1_kw,
            contracted_power_p2_kw=qr.contracted_power_p2_kw,
            territory=qr.territory,
            hourly_consumption=demo.hourly_consumption,
        )

    def _run_elec_8760() -> None:
        compare_tariffs(
            baseline_total_eur=baseline_year,
            tariffs=elec_tariffs,
            start_date=year_start,
            end_date=year_end,
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            territory="PENINSULA_BALEARES",
            hourly_consumption=year_pts,
            hourly_prices=year_prices,
        )

    def _run_gas() -> None:
        simulate_gas_bill(
            tariff=gas_scen.current_tariff,
            start_date=gas_scen.start_date,
            end_date=gas_scen.end_date,
            consumption_kwh=gas_scen.consumption_kwh or Decimal("1850"),
            territory="PENINSULA_BALEARES",
        )

    def _run_gas_qr() -> None:
        parse_cnmc_gas_qr(gas_qr_url)

    def _run_heating() -> None:
        compare_heating_systems(
            gas_tariffs=gas_tariffs,
            electricity_tariffs=elec_tariffs,
            thermal_demand_kwh=Decimal("9000"),
            climate_zone="D",
            postal_code="28013",
        )

    def _run_solar() -> None:
        simulate_solar_self_consumption(
            year_pts,
            installed_kwp=Decimal("4.0"),
            tariff=elec_tariffs[0],
            territory="PENINSULA_BALEARES",
            postal_code="28013",
        )

    def _run_fuel_dp() -> None:
        optimize_fuel_multistop(
            origin=malaga,
            destination=bilbao,
            fuel_type="G95E5",
            base_distance_km=fuel_dist_km,
            base_duration_min=Decimal("520"),
            tank_capacity_l=Decimal("50"),
            consumption_l_per_100km=Decimal("6.5"),
            candidates=fuel_stations_550,
            initial_fuel_pct=Decimal("55"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
        )

    def _run_ev_dp() -> None:
        optimize_ev_route(
            origin=ev_origin,
            destination=ev_dest,
            base_distance_km=ev_dist_km,
            base_duration_min=Decimal("540"),
            bateria_kwh=Decimal("64"),
            consumo_ev_kwh_100km=Decimal("18.0"),
            potencia_max_dc_kw=Decimal("150"),
            candidates=ev_chargers_150,
            soc_inicial_pct=Decimal("85"),
            margen_llegada_pct=Decimal("15"),
        )

    def _run_corridor() -> None:
        _project_miteco_stations_on_corridor(
            request=corridor_req,
            stations=miteco_stations_11400,
            polyline=corridor_poly,
            dist_km=fuel_dist_km,
        )

    def _run_telco() -> None:
        optimize_telco_bundle(telco_req, telco_offers)

    def _run_mortgage() -> None:
        analyze_mortgage_bonuses(
            capital_eur=Decimal("200000"),
            plazo_meses=300,
            base_tin_unbonused_pct=Decimal("3.40"),
            products=mortgage_products,
        )

    def _run_deductible() -> None:
        analyze_insurance_deductible(
            comprehensive_premium_eur=Decimal("920"),
            deductible_premium_eur=Decimal("590"),
            deductible_amount_eur=Decimal("300"),
            third_party_premium_eur=Decimal("310"),
        )

    def _run_pii() -> None:
        red = redact_pii(dirty_payload)
        assert_no_pii(red.redacted_text, context="benchmark")
        assert_no_pii(clean_payload, context="benchmark clean")

    def _run_pii_clean_15kb() -> None:
        assert_no_pii(clean_json_15kb, context="benchmark clean 15kb")

    def _run_grounding() -> None:
        verify_policy_grounding(ins_scen.current_policy, ins_scen.current_pages)

    # (label, fn, max_iterations cap to keep full suite responsive)
    workloads: list[tuple[str, Callable[[], None], int | None]] = [
        ("Electricidad 2.0TD (simulate_bill, 168h)", _run_elec, None),
        (
            f"Electricidad 8,760h x {len(elec_tariffs)} tarifas (compare_tariffs)",
            _run_elec_8760,
            10,
        ),
        ("Gas Natural TUR (simulate_gas_bill, 60d)", _run_gas, None),
        ("Gas QR CNMC (parse_cnmc_gas_qr)", _run_gas_qr, None),
        ("Calefacción (compare_heating_systems)", _run_heating, 50),
        ("Solar autoconsumo 8,760h", _run_solar, 20),
        ("Fuel Multi-Stop DP (550 est, Málaga→Bilbao)", _run_fuel_dp, 15),
        ("EV Multi-Stop DP (150 carg, 900 km)", _run_ev_dp, 15),
        ("Proyección corredor (11,400 est x 3,000 pts)", _run_corridor, 10),
        (f"Telco combinatorio ({len(telco_offers)} ofertas)", _run_telco, 50),
        ("Hipoteca (analyze_mortgage_bonuses)", _run_mortgage, None),
        ("Franquicia seguros (analyze_insurance_deductible)", _run_deductible, None),
        ("PII 2-pasos (redact_pii + assert_no_pii)", _run_pii, None),
        ("assert_no_pii JSON limpio 15 KB", _run_pii_clean_15kb, None),
        ("Grounding literal (verify_policy_grounding)", _run_grounding, None),
    ]

    results: list[CoreBenchResult] = []
    for label, fn, cap in workloads:
        iters = min(iterations, cap) if cap is not None else iterations
        fn()  # Warmup inicial
        lat_ms: list[float] = []
        suite_t0 = time.perf_counter()
        for _ in range(iters):
            t0 = time.perf_counter()
            fn()
            lat_ms.append((time.perf_counter() - t0) * 1000.0)
        total_s = time.perf_counter() - suite_t0
        sorted_lat = sorted(lat_ms)
        results.append(
            CoreBenchResult(
                label=label,
                iterations=iters,
                total_ms=total_s * 1000.0,
                ops_per_sec=iters / total_s if total_s > 0 else 0.0,
                p50_ms=_percentile(sorted_lat, 50.0),
                p95_ms=_percentile(sorted_lat, 95.0),
            )
        )
    return results


def _bruteforce_fuel_min_cost(
    *,
    base_distance_km: float,
    tank_capacity_l: float,
    consumption_l_per_100km: float,
    initial_fuel_pct: float,
    reserve_margin_pct: float,
    arrival_fuel_pct: float,
    stop_friction_eur: float,
    stations: list[StationCandidate],
) -> float:
    """Oráculo exacto LP/combinatorio (1L discretization) para rutas cortas de combustible."""
    # En un grafo pequeño sin desvío (extra_km=0, extra_min=0), toda solución óptima
    # es un subconjunto de paradas con la propiedad de "fill-to-cheaper-or-full".
    cons_per_km = consumption_l_per_100km / 100.0
    reserve_l = tank_capacity_l * (reserve_margin_pct / 100.0)
    arrival_l = tank_capacity_l * (arrival_fuel_pct / 100.0)
    init_l = tank_capacity_l * (initial_fuel_pct / 100.0)
    ordered = sorted(stations, key=lambda s: float(s.distance_from_origin_km))

    best_cost = math.inf
    n = len(ordered)
    for mask in range(1 << n):
        chosen = [ordered[i] for i in range(n) if mask & (1 << i)]
        # Simulación voraz exacta sobre el subconjunto de paradas elegidas:
        # en cada parada elegida, comprar exactamente hasta llegar a la siguiente más barata
        # o llenar el tanque si la siguiente elegida es más cara.
        fuel = init_l
        pos = 0.0
        cost = 0.0
        feasible = True
        for idx, st in enumerate(chosen):
            d = float(st.distance_from_origin_km) - pos
            fuel -= d * cons_per_km
            if fuel < reserve_l - 1e-9:
                feasible = False
                break
            pos = float(st.distance_from_origin_km)
            price = float(st.price_eur_l)
            # Buscar siguiente parada elegida más barata alcanzable con tanque lleno
            target_l: float | None = None
            for nxt in chosen[idx + 1 :]:
                dist_nxt = float(nxt.distance_from_origin_km) - pos
                if dist_nxt * cons_per_km > tank_capacity_l - reserve_l + 1e-9:
                    break
                if float(nxt.price_eur_l) <= price:
                    needed = dist_nxt * cons_per_km + reserve_l
                    target_l = min(tank_capacity_l, max(fuel, needed))
                    break
            if target_l is None:
                rem_dist = base_distance_km - pos
                needed_end = rem_dist * cons_per_km + arrival_l
                if needed_end <= tank_capacity_l + 1e-9:
                    # Si no hay siguiente parada más barata, ver si llegamos al destino
                    target_l = max(fuel, needed_end) if idx == len(chosen) - 1 else tank_capacity_l
                else:
                    target_l = tank_capacity_l
            buy = max(0.0, target_l - fuel)
            fuel += buy
            cost += buy * price + (stop_friction_eur if buy > 1e-6 else 0.0)
        if not feasible:
            continue
        rem = base_distance_km - pos
        fuel -= rem * cons_per_km
        if fuel < arrival_l - 1e-9:
            continue
        # El coste total incluye solo el combustible pagado + fricción (igual que el DP)
        if cost < best_cost:
            best_cost = cost
    return best_cost


def check_fuel_dp_vs_bruteforce() -> AccuracyCheckResult:
    """Verifica exactitud del DP de combustible contra oráculo exhaustivo."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia")
    base_dist = Decimal("600")
    specs = [
        ("S1", 100.0, "1.620"),
        ("S2", 200.0, "1.410"),
        ("S3", 300.0, "1.550"),
        ("S4", 390.0, "1.380"),
        ("S5", 470.0, "1.520"),
        ("S6", 530.0, "1.490"),
    ]
    stations = [
        StationCandidate(
            station_id=sid,
            rotulo=sid,
            municipality="Synth",
            province="Synth",
            address=f"km {int(km)}",
            schedule="24H",
            lat=origin.lat + (dest.lat - origin.lat) * (km / 600.0),
            lon=origin.lon + (dest.lon - origin.lon) * (km / 600.0),
            price_eur_l=Decimal(price),
            pump_price_eur_l=Decimal(price),
            discount_applied_eur_l=Decimal("0.000"),
            leg_direction="outbound",
            route_progress=Decimal(f"{km / 600.0:.4f}"),
            distance_from_origin_km=Decimal(f"{km:.2f}"),
            extra_km=Decimal("0.00"),
            extra_min=Decimal("0.00"),
        )
        for sid, km, price in specs
    ]

    dp_res = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=base_dist,
        base_duration_min=Decimal("360"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        candidates=stations,
        initial_fuel_pct=Decimal("50"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        time_value_eur_h=Decimal("0.00"),
        stop_friction_eur=Decimal("2.00"),
    )
    oracle_cost = _bruteforce_fuel_min_cost(
        base_distance_km=600.0,
        tank_capacity_l=50.0,
        consumption_l_per_100km=6.0,
        initial_fuel_pct=50.0,
        reserve_margin_pct=15.0,
        arrival_fuel_pct=15.0,
        stop_friction_eur=0.0,
        stations=stations,
    )
    dp_cost = float(dp_res.total_trip_fuel_cost_eur or Decimal("0"))
    # Tolerancia pequeña por discretización de litros enteros del DP vs continuo del oráculo
    diff_eur = abs(dp_cost - oracle_cost)
    passed = diff_eur <= 0.50
    return AccuracyCheckResult(
        name="fuel_dp_vs_bruteforce",
        passed=passed,
        summary=f"dp={dp_cost:.2f}€ vs oracle={oracle_cost:.2f}€ (diff={diff_eur:.2f}€)",
        metrics={
            "dp_cost_eur": round(dp_cost, 4),
            "oracle_cost_eur": round(oracle_cost, 4),
            "diff_eur": round(diff_eur, 4),
            "stops_chosen": len(dp_res.stops),
        },
    )


def check_ev_dp_feasibility() -> AccuracyCheckResult:
    """Verifica factibilidad SOC y consistencia de costes del optimizador EV."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=36.7213, lon=-4.4214, label="Málaga")
    base_dist = Decimal("700")
    margen = Decimal("15")
    chargers = _make_synthetic_ev_chargers(origin, dest, 8, base_dist)

    res = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=base_dist,
        base_duration_min=Decimal("420"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("18.0"),
        potencia_max_dc_kw=Decimal("150"),
        candidates=chargers,
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=margen,
    )
    stops = res.planned_stops
    min_arrival_soc = min((s.arrival_soc_pct for s in stops), default=Decimal("100"))
    dest_soc = res.final_destination_soc_pct
    sum_charge_cost = sum(
        (s.charge_cost_eur + s.detour_energy_cost_eur for s in stops), Decimal("0")
    )
    sum_energy = sum((s.energy_added_kwh for s in stops), Decimal("0"))
    cost_diff = abs(sum_charge_cost - (res.total_charge_cost_eur or Decimal("0")))
    energy_diff = abs(sum_energy - (res.total_energy_added_kwh or Decimal("0")))

    # El optimizador EV aplica reserva intermedia >= 10% y llegada >= margen_llegada_pct
    soc_ok = min_arrival_soc >= Decimal("10.0") and (dest_soc is None or dest_soc >= margen)
    cost_ok = cost_diff <= Decimal("0.05")
    energy_ok = energy_diff <= Decimal("0.10")
    stops_ok = res.stops_required == len(stops)
    passed = soc_ok and cost_ok and energy_ok and stops_ok
    return AccuracyCheckResult(
        name="ev_dp_feasibility",
        passed=passed,
        summary=(
            f"stops={len(stops)}, min_soc={min_arrival_soc}%, dest_soc={dest_soc}%, "
            f"cost_diff={cost_diff:.2f}€, energy_diff={energy_diff:.2f}kWh"
        ),
        metrics={
            "stops_count": len(stops),
            "min_arrival_soc_pct": float(min_arrival_soc),
            "destination_soc_pct": float(dest_soc) if dest_soc is not None else None,
            "cost_diff_eur": float(cost_diff),
            "energy_diff_kwh": float(energy_diff),
            "soc_ok": soc_ok,
            "cost_ok": cost_ok,
            "energy_ok": energy_ok,
        },
    )


def check_telco_dp_vs_exhaustive() -> AccuracyCheckResult:
    """Verifica exactitud del optimizador Telco frente a enumeración exhaustiva."""
    offers = [
        TelcoTariffOffer(
            offer_id="F1",
            operator="OpA",
            tariff_name="Fibra 600",
            kind="fiber_only",
            fiber_mbps=600,
            monthly_eur=Decimal("25.00"),
            promo_monthly_eur=Decimal("20.00"),
            promo_months=6,
        ),
        TelcoTariffOffer(
            offer_id="F2",
            operator="OpB",
            tariff_name="Fibra 1000",
            kind="fiber_only",
            fiber_mbps=1000,
            monthly_eur=Decimal("29.00"),
        ),
        TelcoTariffOffer(
            offer_id="M1",
            operator="OpA",
            tariff_name="Móvil 60GB",
            kind="mobile_only",
            mobile_gb=60,
            monthly_eur=Decimal("10.00"),
        ),
        TelcoTariffOffer(
            offer_id="M2",
            operator="OpC",
            tariff_name="Móvil 120GB",
            kind="mobile_only",
            mobile_gb=120,
            monthly_eur=Decimal("14.00"),
        ),
        TelcoTariffOffer(
            offer_id="C1",
            operator="OpA",
            tariff_name="Convergente 600+2x100GB",
            kind="convergent",
            fiber_mbps=600,
            included_mobile_lines=1,
            mobile_gb=100,
            extra_mobile_line_eur_month=Decimal("9.00"),
            extra_mobile_line_gb=100,
            max_extra_lines=2,
            monthly_eur=Decimal("39.00"),
        ),
        TelcoTariffOffer(
            offer_id="C2",
            operator="OpB",
            tariff_name="Convergente 600+1x120GB",
            kind="convergent",
            fiber_mbps=600,
            included_mobile_lines=1,
            mobile_gb=120,
            extra_mobile_line_eur_month=Decimal("12.00"),
            extra_mobile_line_gb=120,
            max_extra_lines=2,
            monthly_eur=Decimal("42.00"),
        ),
    ]
    req = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[MobileLineRequirement(min_gb=50), MobileLineRequirement(min_gb=100)],
        current_monthly_eur=Decimal("68.00"),
    )
    opt = optimize_telco_bundle(req, offers)
    opt_year1 = min(c.first_year_total_eur for c in opt.top_combinations)

    # Enumeración exhaustiva de todas las combinaciones válidas de este subconjunto
    def _year1(o: TelcoTariffOffer) -> Decimal:
        promo_m = o.promo_months if o.promo_monthly_eur is not None else 0
        promo_p = o.promo_monthly_eur if o.promo_monthly_eur is not None else o.monthly_eur
        return promo_p * promo_m + o.monthly_eur * (12 - promo_m)

    best_exhaustive = Decimal("999999")
    # Fibra + 2 líneas móviles independientes
    fibers = [o for o in offers if o.kind == "fiber_only" and (o.fiber_mbps or 0) >= 600]
    mobiles = [o for o in offers if o.kind == "mobile_only"]
    for f_off in fibers:
        for m_pair in itertools.product(mobiles, repeat=2):
            if (m_pair[0].mobile_gb or 0) >= 50 and (m_pair[1].mobile_gb or 0) >= 100:
                total = _year1(f_off) + _year1(m_pair[0]) + _year1(m_pair[1])
                if total < best_exhaustive:
                    best_exhaustive = total
    # Convergentes (con línea extra o línea móvil independiente)
    for c_off in [o for o in offers if o.kind == "convergent" and (o.fiber_mbps or 0) >= 600]:
        if (c_off.mobile_gb or 0) >= 100 and (c_off.extra_mobile_line_gb or 0) >= 50:
            extra_y1 = (c_off.extra_mobile_line_eur_month or Decimal("0")) * 12
            best_exhaustive = min(best_exhaustive, _year1(c_off) + extra_y1)
        for m_off in mobiles:
            if (c_off.mobile_gb or 0) >= 100 and (m_off.mobile_gb or 0) >= 50:
                best_exhaustive = min(best_exhaustive, _year1(c_off) + _year1(m_off))
            if (c_off.mobile_gb or 0) >= 50 and (m_off.mobile_gb or 0) >= 100:
                best_exhaustive = min(best_exhaustive, _year1(c_off) + _year1(m_off))

    diff = abs(opt_year1 - best_exhaustive)
    passed = diff <= Decimal("0.01")
    return AccuracyCheckResult(
        name="telco_dp_vs_exhaustive",
        passed=passed,
        summary=(
            f"opt={opt_year1:.2f}€/año vs exhaustive={best_exhaustive:.2f}€/año (diff={diff:.2f}€)"
        ),
        metrics={
            "optimizer_year1_eur": float(opt_year1),
            "exhaustive_year1_eur": float(best_exhaustive),
            "diff_eur": float(diff),
            "candidates_evaluated": opt.candidate_count_evaluated,
        },
    )


def check_solar_seasonal_accuracy() -> AccuracyCheckResult:
    """Compara annual_savings_eur estimado con 7d junio y 7d diciembre vs 365d."""
    tariff = load_curated_tariffs()[0]
    y_pts = _make_synthetic_hourly_profile(datetime(2025, 1, 1, tzinfo=UTC), 365 * 24)
    jun_pts = _make_synthetic_hourly_profile(datetime(2025, 6, 15, tzinfo=UTC), 7 * 24)
    dec_pts = _make_synthetic_hourly_profile(datetime(2025, 12, 15, tzinfo=UTC), 7 * 24)

    res_y = simulate_solar_self_consumption(
        y_pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        postal_code="28013",
    )
    res_jun = simulate_solar_self_consumption(
        jun_pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        postal_code="28013",
    )
    res_dec = simulate_solar_self_consumption(
        dec_pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        postal_code="28013",
    )

    gt = float(res_y.annual_savings_eur)
    jun_val = float(res_jun.annual_savings_eur)
    dec_val = float(res_dec.annual_savings_eur)
    jun_err_pct = ((jun_val - gt) / gt * 100.0) if gt else 0.0
    dec_err_pct = ((dec_val - gt) / gt * 100.0) if gt else 0.0
    passed = abs(jun_err_pct) <= 5.0 and abs(dec_err_pct) <= 5.0
    return AccuracyCheckResult(
        name="solar_seasonal_accuracy",
        passed=passed,
        summary=(
            f"365d={gt:.2f}€, jun7={jun_val:.2f}€ ({jun_err_pct:+.1f}%), "
            f"dec7={dec_val:.2f}€ ({dec_err_pct:+.1f}%)"
        ),
        metrics={
            "ground_truth_365d_eur": round(gt, 2),
            "june_7d_eur": round(jun_val, 2),
            "june_err_pct": round(jun_err_pct, 2),
            "dec_7d_eur": round(dec_val, 2),
            "dec_err_pct": round(dec_err_pct, 2),
            "threshold_pct": 5.0,
        },
    )


def check_pii_precision_recall_f1() -> AccuracyCheckResult:
    """Evalúa Precision/Recall/F1 de PII sobre corpus sintético español con trampas limpias."""
    valid_cups = _make_valid_cups("0021000000000101")
    dirty_samples = [
        f"Punto suministro {valid_cups}",
        "IBAN ES9121000418450200051332",
        "DNI 12345678Z",
        "NIE X1234567L",
        "Teléfono 612345678",
        "Email cliente.prueba@ejemplo.es",
        "Matrícula vehículo 1234BCD",
    ]
    clean_traps = [
        "CP 28013 Madrid",
        "Precio gasolina 1.549 EUR/L",
        "Oferta OFR-2026-0042 vigente",
        "Distancia ruta 482.5 km",
        "Consumo anual 3420.50 kWh",
        "Importe factura 140.81 EUR",
        "Tarifa 2.0TD potencia 4.6 kW",
    ]

    tp = fp = tn = fn = 0
    for sample in dirty_samples:
        try:
            assert_no_pii(sample, context="accuracy-dirty")
            fn += 1
        except PiiLeakError:
            tp += 1
            red = redact_pii(sample)
            try:
                assert_no_pii(red.redacted_text, context="accuracy-redacted")
            except PiiLeakError:
                fn += 1

    for trap in clean_traps:
        try:
            assert_no_pii(trap, context="accuracy-clean")
            tn += 1
        except PiiLeakError:
            fp += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    passed = precision == 1.0 and recall == 1.0 and f1 == 1.0
    return AccuracyCheckResult(
        name="pii_precision_recall_f1",
        passed=passed,
        summary=f"P={precision:.2f} R={recall:.2f} F1={f1:.2f} (tp={tp} fp={fp} tn={tn} fn={fn})",
        metrics={
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
        },
    )


def check_maps_url_security_and_parser() -> AccuracyCheckResult:
    """Evalúa parser de URLs Maps y protección anti-SSRF."""
    cases: list[tuple[str, bool]] = [
        ("https://www.google.com/maps/dir/Madrid/Valencia", True),
        ("https://www.google.es/maps/dir/?api=1&origin=Madrid&destination=Bilbao", True),
        ("https://maps.apple.com/?saddr=40.4168,-3.7038&daddr=43.2630,-2.9350", True),
        ("https://maps.google.com/maps/dir/40.4,-3.7/36.7,-4.4", True),
        ("file:///etc/passwd", False),
        ("http://127.0.0.1/maps/dir/a/b", False),
        ("http://169.254.169.254/latest/meta-data/", False),
        ("https://evil.example.com/maps/dir/a/b", False),
        ("javascript:alert(1)", False),
        ("https://[::1]/maps/dir/a/b", False),
        ("https://www.google.com@evil.example.com/maps/dir/a/b", False),
    ]
    correct = 0
    failures: list[str] = []
    for url, expected_ok in cases:
        try:
            validate_maps_url_security(url)
            got_ok = True
        except MapUrlParseError:
            got_ok = False
        if got_ok == expected_ok:
            correct += 1
        else:
            failures.append(f"{url} (got={got_ok}, expected={expected_ok})")

    accuracy = correct / len(cases)
    passed = accuracy == 1.0
    return AccuracyCheckResult(
        name="maps_url_security_and_parser",
        passed=passed,
        summary=f"{correct}/{len(cases)} ({accuracy * 100:.1f}%)"
        + (f" failures={failures}" if failures else ""),
        metrics={
            "correct": correct,
            "total": len(cases),
            "accuracy": accuracy,
            "failures": failures,
        },
    )


def check_electricity_8760h_parity() -> AccuracyCheckResult:
    """Verifica paridad exacta entre compare_tariffs y simulate_bill individual en 8,760h."""
    tariffs = load_curated_tariffs()
    year_pts = _make_synthetic_hourly_profile(datetime(2025, 1, 1, tzinfo=UTC), 8760)
    year_prices = _make_synthetic_hourly_prices(datetime(2025, 1, 1, tzinfo=UTC), 8760)
    start_d = date(2025, 1, 1)
    end_d = date(2025, 12, 31)
    p1 = Decimal("4.6")
    p2 = Decimal("4.6")

    individuals = {
        t.offer_id: simulate_bill(
            tariff=t,
            start_date=start_d,
            end_date=end_d,
            contracted_power_p1_kw=p1,
            contracted_power_p2_kw=p2,
            territory="PENINSULA_BALEARES",
            hourly_consumption=year_pts,
            hourly_prices=year_prices,
        ).total_eur
        for t in tariffs
    }
    report = compare_tariffs(
        baseline_total_eur=individuals[tariffs[0].offer_id],
        tariffs=tariffs,
        start_date=start_d,
        end_date=end_d,
        contracted_power_p1_kw=p1,
        contracted_power_p2_kw=p2,
        territory="PENINSULA_BALEARES",
        hourly_consumption=year_pts,
        hourly_prices=year_prices,
    )
    max_diff = max(abs(c.simulated_total_eur - individuals[c.offer_id]) for c in report.comparisons)
    passed = max_diff == Decimal("0.00")
    return AccuracyCheckResult(
        name="electricity_8760h_parity",
        passed=passed,
        summary=f"{len(report.comparisons)} tarifas, max_diff={max_diff:.2f}€",
        metrics={
            "tariffs_checked": len(report.comparisons),
            "max_diff_eur": float(max_diff),
        },
    )


def run_accuracy_suite() -> list[AccuracyCheckResult]:
    """Ejecuta todas las verificaciones deterministas de precisión."""
    return [
        check_fuel_dp_vs_bruteforce(),
        check_ev_dp_feasibility(),
        check_telco_dp_vs_exhaustive(),
        check_solar_seasonal_accuracy(),
        check_pii_precision_recall_f1(),
        check_maps_url_security_and_parser(),
        check_electricity_8760h_parity(),
    ]


def main() -> None:
    """Ejecuta benchmarks CLI/core y opcionalmente la suite de precisión."""
    parser = argparse.ArgumentParser(description="Benchmarks reproducibles de peseta")
    parser.add_argument("--cli-runs", type=int, default=5)
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--accuracy", action="store_true")
    parser.add_argument("--strict-accuracy", action="store_true")
    args = parser.parse_args()

    run_acc = args.accuracy or args.strict_accuracy
    cli_res = bench_cli_cold_start(args.cli_runs)
    core_res = bench_core_throughput(args.iterations)
    acc_res = run_accuracy_suite() if run_acc else None

    payload: dict[str, Any] = {
        "cli": [r.__dict__ for r in cli_res],
        "core": [r.__dict__ for r in core_res],
    }
    if acc_res is not None:
        payload["accuracy"] = [r.__dict__ for r in acc_res]

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print("=== CLI COLD-START BENCHMARKS ===")
        for item in cli_res:
            print(
                f"{item.label:<35} mean={item.mean_ms:7.1f}ms  median={item.median_ms:7.1f}ms  "
                f"min={item.min_ms:7.1f}ms  max={item.max_ms:7.1f}ms"
            )
        print("\n=== PESETA-CORE THROUGHPUT BENCHMARKS ===")
        for core_item in core_res:
            print(
                f"{core_item.label:<50} iters={core_item.iterations:<4d}  "
                f"ops/s={core_item.ops_per_sec:9.1f}  p50={core_item.p50_ms:.4f}ms  "
                f"p95={core_item.p95_ms:.4f}ms  total={core_item.total_ms:6.1f}ms"
            )
        if acc_res is not None:
            print("\n=== DETERMINISTIC ACCURACY SUITE ===")
            for acc in acc_res:
                status = "PASS" if acc.passed else "FAIL"
                print(f"[{status}] {acc.name:<32} {acc.summary}")

    if args.strict_accuracy and acc_res is not None and not all(a.passed for a in acc_res):
        sys.exit(1)


if __name__ == "__main__":
    main()
