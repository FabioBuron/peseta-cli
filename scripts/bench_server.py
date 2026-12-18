"""Benchmark reproducible de carga secuencial y concurrente sobre peseta-server vivo."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

DEFAULT_API_URL = os.getenv("PESETA_API_URL", "http://127.0.0.1:8010").rstrip("/")


def _percentile(sorted_ms: list[float], pct: float) -> float:
    if not sorted_ms:
        return 0.0
    idx = (len(sorted_ms) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_ms) - 1)
    frac = idx - lo
    return sorted_ms[lo] * (1.0 - frac) + sorted_ms[hi] * frac


async def _run_scenario(
    client: httpx.AsyncClient,
    *,
    name: str,
    method: str,
    path: str,
    total_requests: int,
    concurrency: int,
    params: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sem = asyncio.Semaphore(concurrency)
    latencies_ms: list[float] = []
    errors = 0

    # Warmup 2 peticiones para excluir resolución inicial de pool cliente
    for _ in range(min(2, total_requests)):
        await client.request(method, path, params=params, json=json_body)

    async def _one() -> None:
        nonlocal errors
        async with sem:
            t0 = time.perf_counter()
            try:
                resp = await client.request(method, path, params=params, json=json_body)
                if resp.status_code >= 400:
                    errors += 1
            except httpx.HTTPError:
                errors += 1
            finally:
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    t_wall0 = time.perf_counter()
    await asyncio.gather(*(_one() for _ in range(total_requests)))
    wall_s = max(time.perf_counter() - t_wall0, 1e-6)

    sorted_ms = sorted(latencies_ms)
    return {
        "scenario": name,
        "concurrency": concurrency,
        "requests": total_requests,
        "errors": errors,
        "error_rate_pct": round((errors / max(total_requests, 1)) * 100.0, 2),
        "rps": round(total_requests / wall_s, 2),
        "p50_ms": round(_percentile(sorted_ms, 50.0), 2),
        "p95_ms": round(_percentile(sorted_ms, 95.0), 2),
        "p99_ms": round(_percentile(sorted_ms, 99.0), 2),
        "mean_ms": round(statistics.fmean(sorted_ms), 2),
    }


def _collect_docker_stats() -> list[dict[str, str]]:
    try:
        proc = subprocess.run(
            [
                "docker",
                "stats",
                "--no-stream",
                "--format",
                "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except Exception:
        return []
    rows: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and parts[0].startswith("infra-"):
            rows.append(
                {
                    "container": parts[0],
                    "cpu": parts[1],
                    "mem_usage": parts[2],
                    "mem_pct": parts[3],
                }
            )
    return rows


async def run_benchmarks(base_url: str) -> dict[str, Any]:
    """Ejecuta escenarios secuenciales y concurrentes (c=1, c=10, c=25)."""
    today = datetime.now(UTC).date()
    start_d = (today - timedelta(days=2)).isoformat()
    end_d = today.isoformat()
    fuel_payload = {
        "origin": "Palencia",
        "destination": "Madrid",
        "fuel_type": "G95E5",
        "liters_to_refuel": "45",
        "consumption_l_per_100km": "6.5",
        "corridor_radius_m": 4000,
    }

    limits = httpx.Limits(max_connections=60, max_keepalive_connections=30)
    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=30.0,
        limits=limits,
        headers={"Accept-Encoding": "gzip"},
    ) as client:
        scenarios = [
            ("GET /v1/health (c=1)", "GET", "/v1/health", 25, 1, None, None),
            ("GET /v1/health (c=10)", "GET", "/v1/health", 60, 10, None, None),
            ("GET /v1/health (c=25)", "GET", "/v1/health", 100, 25, None, None),
            ("GET /v1/tariffs/cnmc (c=1)", "GET", "/v1/tariffs/cnmc", 25, 1, None, None),
            ("GET /v1/tariffs/cnmc (c=10)", "GET", "/v1/tariffs/cnmc", 60, 10, None, None),
            ("GET /v1/tariffs/cnmc (c=25)", "GET", "/v1/tariffs/cnmc", 100, 25, None, None),
            (
                "GET /v1/pvpc (c=1)",
                "GET",
                "/v1/pvpc",
                25,
                1,
                {"start_date": start_d, "end_date": end_d},
                None,
            ),
            (
                "GET /v1/pvpc (c=10)",
                "GET",
                "/v1/pvpc",
                60,
                10,
                {"start_date": start_d, "end_date": end_d},
                None,
            ),
            (
                "GET /v1/pvpc (c=25)",
                "GET",
                "/v1/pvpc",
                100,
                25,
                {"start_date": start_d, "end_date": end_d},
                None,
            ),
            (
                "POST /v1/fuel/optimize-route (c=1)",
                "POST",
                "/v1/fuel/optimize-route",
                10,
                1,
                None,
                fuel_payload,
            ),
            (
                "POST /v1/fuel/optimize-route (c=10)",
                "POST",
                "/v1/fuel/optimize-route",
                20,
                10,
                None,
                fuel_payload,
            ),
            (
                "POST /v1/fuel/optimize-route (c=25)",
                "POST",
                "/v1/fuel/optimize-route",
                25,
                25,
                None,
                fuel_payload,
            ),
        ]
        results = []
        for name, method, path, count, conc, params, body in scenarios:
            res = await _run_scenario(
                client,
                name=name,
                method=method,
                path=path,
                total_requests=count,
                concurrency=conc,
                params=params,
                json_body=body,
            )
            results.append(res)

    return {
        "api_url": base_url,
        "measured_at_utc": datetime.now(UTC).isoformat(),
        "results": results,
        "docker_stats": _collect_docker_stats(),
    }


def main() -> None:
    """Ejecuta el benchmark de carga y muestra tabla Markdown o JSON."""
    parser = argparse.ArgumentParser(description="Benchmark HTTP concurrente de peseta-server.")
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    report = asyncio.run(run_benchmarks(args.api_url.rstrip("/")))
    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"# peseta-server load benchmark ({report['api_url']})\n")
    print("| Escenario | Req | Conc | RPS | p50 ms | p95 ms | p99 ms | Err % |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in report["results"]:
        print(
            f"| {row['scenario']} | {row['requests']} | {row['concurrency']} | "
            f"{row['rps']:.2f} | {row['p50_ms']:.2f} | {row['p95_ms']:.2f} | "
            f"{row['p99_ms']:.2f} | {row['error_rate_pct']:.2f}% |"
        )
    if report["docker_stats"]:
        print("\n| Contenedor | CPU % | Mem Usage | Mem % |")
        print("| :--- | ---: | ---: | ---: |")
        for st in report["docker_stats"]:
            print(f"| {st['container']} | {st['cpu']} | {st['mem_usage']} | {st['mem_pct']} |")


if __name__ == "__main__":
    main()
