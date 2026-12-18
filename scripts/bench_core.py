"""Suite reproducible de benchmarks para cold-start CLI y motores de peseta-core."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from peseta_core.data import load_curated_telco_offers, load_demo_profile
from peseta_core.electricity import parse_cnmc_qr, simulate_bill
from peseta_core.gas import parse_cnmc_gas_qr, simulate_gas_bill
from peseta_core.insurance import verify_policy_grounding
from peseta_core.privacy import DNI_LETTERS, assert_no_pii, redact_pii
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoOptimizationRequest,
    optimize_telco_bundle,
)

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


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int((pct / 100.0) * len(sorted_vals) + 0.5) - 1))
    return sorted_vals[idx]


def bench_cli_cold_start(cli_runs: int) -> list[CliBenchResult]:
    """Mide tiempo extremo a extremo (cold-start de subproceso) de comandos clave."""
    venv_peseta = ROOT_DIR / ".venv" / "bin" / "peseta"
    peseta_bin = str(venv_peseta if venv_peseta.is_file() else Path(sys.executable))
    prefix = [peseta_bin] if venv_peseta.is_file() else [peseta_bin, "-m", "peseta_cli.cli"]

    commands: list[tuple[str, list[str]]] = [
        ("venv: peseta --version", [*prefix, "--version"]),
        ("venv: peseta --help", [*prefix, "--help"]),
        ("venv: peseta describe --json", [*prefix, "describe", "--json"]),
        ("venv: luz --demo --json", [*prefix, "luz", "--demo", "--json"]),
        ("venv: telco --demo --json", [*prefix, "telco", "--demo", "--json"]),
        ("venv: gas --demo --json", [*prefix, "gas", "--demo", "--json"]),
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
    """Mide throughput (ops/s) y latencias p50/p95 sobre 1.000 iteraciones en memoria."""
    demo = load_demo_profile()
    qr = parse_cnmc_qr(demo.qr_url)
    local_days = [pt.ts_utc.date() for pt in demo.hourly_consumption]
    elec_start = min(local_days)
    elec_end = max(local_days)

    gas_scen = demo.gas_demo
    ins_scen = demo.insurance_demo
    assert gas_scen is not None and ins_scen is not None

    clean_payload = (
        "Factura resumen Iberia Energía. Consumo 1850.00 kWh. Importe 140.81 EUR. "
        "CP 28013 Madrid. Sin identificadores personales."
    )
    cups_digits = "0021000000000101"
    cups_rem = int(cups_digits) % 529
    valid_cups = f"ES{cups_digits}{DNI_LETTERS[cups_rem // 23]}{DNI_LETTERS[cups_rem % 23]}0F"
    dirty_payload = (
        f"Titular {valid_cups} · DNI 12345678Z · IBAN ES9121000418450200051332 · "
        "Tel 612345678 · cliente@ejemplo.es · Consumo 120 kWh."
    )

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

    def _run_gas() -> None:
        simulate_gas_bill(
            tariff=gas_scen.current_tariff,
            start_date=gas_scen.start_date,
            end_date=gas_scen.end_date,
            consumption_kwh=gas_scen.consumption_kwh or Decimal("1850"),
            territory="PENINSULA_BALEARES",
        )

    def _run_pii() -> None:
        red = redact_pii(dirty_payload)
        assert_no_pii(red.redacted_text, context="benchmark")
        assert_no_pii(clean_payload, context="benchmark clean")

    def _run_grounding() -> None:
        verify_policy_grounding(ins_scen.current_policy, ins_scen.current_pages)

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

    def _run_gas_qr() -> None:
        parse_cnmc_gas_qr(gas_qr_url)

    def _run_telco() -> None:
        optimize_telco_bundle(telco_req, telco_offers)

    workloads = [
        ("Electricidad 2.0TD (simulate_bill, 168h)", _run_elec),
        ("Gas Natural TUR (simulate_gas_bill, 60d)", _run_gas),
        ("Gas QR CNMC (parse_cnmc_gas_qr)", _run_gas_qr),
        ("Telco combinatorio (optimize_telco_bundle)", _run_telco),
        ("PII 2-pasos (redact_pii + assert_no_pii)", _run_pii),
        ("Grounding literal (verify_policy_grounding)", _run_grounding),
    ]

    results: list[CoreBenchResult] = []
    for label, fn in workloads:
        fn()  # Warmup de caché inicial
        lat_ms: list[float] = []
        suite_t0 = time.perf_counter()
        for _ in range(iterations):
            t0 = time.perf_counter()
            fn()
            lat_ms.append((time.perf_counter() - t0) * 1000.0)
        total_s = time.perf_counter() - suite_t0
        sorted_lat = sorted(lat_ms)
        results.append(
            CoreBenchResult(
                label=label,
                iterations=iterations,
                total_ms=total_s * 1000.0,
                ops_per_sec=iterations / total_s if total_s > 0 else 0.0,
                p50_ms=_percentile(sorted_lat, 50.0),
                p95_ms=_percentile(sorted_lat, 95.0),
            )
        )
    return results


def main() -> None:
    """Ejecuta benchmarks CLI y core imprimiendo tabla legible o JSON."""
    parser = argparse.ArgumentParser(description="Benchmarks reproducibles de peseta")
    parser.add_argument("--cli-runs", type=int, default=5)
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    cli_res = bench_cli_cold_start(args.cli_runs)
    core_res = bench_core_throughput(args.iterations)

    if args.json:
        payload = {
            "cli": [r.__dict__ for r in cli_res],
            "core": [r.__dict__ for r in core_res],
        }
        print(json.dumps(payload, indent=2))
        return

    print("=== CLI COLD-START BENCHMARKS ===")
    for item in cli_res:
        print(
            f"{item.label:<35} mean={item.mean_ms:7.1f}ms  median={item.median_ms:7.1f}ms  "
            f"min={item.min_ms:7.1f}ms  max={item.max_ms:7.1f}ms"
        )
    print("\n=== PESETA-CORE THROUGHPUT BENCHMARKS ===")
    for core_item in core_res:
        print(
            f"{core_item.label:<45} iters={core_item.iterations}  "
            f"ops/s={core_item.ops_per_sec:9.1f}  p50={core_item.p50_ms:.4f}ms  "
            f"p95={core_item.p95_ms:.4f}ms  total={core_item.total_ms:6.1f}ms"
        )


if __name__ == "__main__":
    main()
