"""Benchmark reproducible de 30 rutas reales EV por España (Valhalla + Photon + REVE).

Respeta estrictamente las APIs públicas:
- Pausa explícita >= 1.6 s entre peticiones live.
- Caché SQLite temporal reutilizada dentro del lote.
- User-Agent identificativo `peseta-cli/<version>`.
- Aborta el resto de llamadas live inmediatamente si aparece un HTTP 429.
"""

from __future__ import annotations

import argparse
import statistics
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import EvRouteError
from peseta_core.privacy import assert_no_pii

LIVE_DELAY_SECONDS = 1.6


@dataclass(frozen=True)
class BenchmarkScenario:
    id: str
    bucket: str
    origin: str
    destination: str
    bateria_kwh: Decimal
    consumo_ev: Decimal
    potencia_dc: Decimal
    soc_inicial: Decimal
    margen_llegada: int
    valor_tiempo: Decimal


SCENARIOS: tuple[BenchmarkScenario, ...] = (
    # 6 cortas (0 paradas)
    BenchmarkScenario(
        "EV-01",
        "corta_0",
        "Madrid",
        "Segovia",
        Decimal("60"),
        Decimal("16.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-02",
        "corta_0",
        "Madrid",
        "Toledo",
        Decimal("42"),
        Decimal("15.5"),
        Decimal("85"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-03",
        "corta_0",
        "Barcelona",
        "Girona",
        Decimal("60"),
        Decimal("16.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-04",
        "corta_0",
        "Valencia",
        "Castellón",
        Decimal("50"),
        Decimal("16.0"),
        Decimal("100"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-05",
        "corta_0",
        "Sevilla",
        "Cádiz",
        Decimal("60"),
        Decimal("17.0"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-06",
        "corta_0",
        "Bilbao",
        "San Sebastián",
        Decimal("42"),
        Decimal("16.0"),
        Decimal("85"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    # 10 medias (1 parada típica)
    BenchmarkScenario(
        "EV-07",
        "media_1",
        "Madrid",
        "Valencia",
        Decimal("60"),
        Decimal("17.0"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-08",
        "media_1",
        "Madrid",
        "Valencia",
        Decimal("60"),
        Decimal("17.0"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-09",
        "media_1",
        "Palencia",
        "Madrid",
        Decimal("50"),
        Decimal("17.0"),
        Decimal("100"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-10",
        "media_1",
        "Madrid",
        "Zaragoza",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-11",
        "media_1",
        "Barcelona",
        "Valencia",
        Decimal("60"),
        Decimal("17.0"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-12",
        "media_1",
        "Madrid",
        "León",
        Decimal("55"),
        Decimal("17.5"),
        Decimal("130"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-13",
        "media_1",
        "Madrid",
        "Alicante",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-14",
        "media_1",
        "Bilbao",
        "Zaragoza",
        Decimal("50"),
        Decimal("17.0"),
        Decimal("100"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-15",
        "media_1",
        "Sevilla",
        "Málaga",
        Decimal("42"),
        Decimal("16.5"),
        Decimal("85"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-16",
        "media_1",
        "Madrid",
        "Bilbao",
        Decimal("60"),
        Decimal("18.0"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    # 10 largas (2-3 paradas)
    BenchmarkScenario(
        "EV-17",
        "larga_2_3",
        "Madrid",
        "Barcelona",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-18",
        "larga_2_3",
        "Madrid",
        "Barcelona",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-19",
        "larga_2_3",
        "Madrid",
        "Sevilla",
        Decimal("55"),
        Decimal("17.5"),
        Decimal("130"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-20",
        "larga_2_3",
        "Madrid",
        "A Coruña",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-21",
        "larga_2_3",
        "Madrid",
        "Málaga",
        Decimal("50"),
        Decimal("17.0"),
        Decimal("100"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-22",
        "larga_2_3",
        "Barcelona",
        "Bilbao",
        Decimal("55"),
        Decimal("17.5"),
        Decimal("130"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-23",
        "larga_2_3",
        "Valencia",
        "Sevilla",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-24",
        "larga_2_3",
        "Zaragoza",
        "Málaga",
        Decimal("77"),
        Decimal("18.5"),
        Decimal("170"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-25",
        "larga_2_3",
        "Madrid",
        "Vigo",
        Decimal("50"),
        Decimal("17.5"),
        Decimal("100"),
        Decimal("80"),
        15,
        Decimal("0"),
    ),
    BenchmarkScenario(
        "EV-26",
        "larga_2_3",
        "Bilbao",
        "Valencia",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("80"),
        15,
        Decimal("18"),
    ),
    # 4 ultra-largas (3-5 paradas)
    BenchmarkScenario(
        "EV-27",
        "ultra_3_5",
        "A Coruña",
        "Cádiz",
        Decimal("50"),
        Decimal("17.5"),
        Decimal("130"),
        Decimal("90"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-28",
        "ultra_3_5",
        "A Coruña",
        "Cádiz",
        Decimal("77"),
        Decimal("18.0"),
        Decimal("170"),
        Decimal("90"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-29",
        "ultra_3_5",
        "Bilbao",
        "Málaga",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("90"),
        15,
        Decimal("18"),
    ),
    BenchmarkScenario(
        "EV-30",
        "ultra_3_5",
        "Barcelona",
        "Sevilla",
        Decimal("60"),
        Decimal("17.5"),
        Decimal("150"),
        Decimal("90"),
        15,
        Decimal("18"),
    ),
)


def _run_benchmark(output_path: Path, db_path: Path | None = None) -> int:
    rows: list[dict[str, object]] = []
    rate_limited = False

    def execute_in(db_file: Path) -> None:
        nonlocal rate_limited
        db = LocalDatabase(db_file)
        for idx, sc in enumerate(SCENARIOS):
            if idx > 0:
                time.sleep(LIVE_DELAY_SECONDS)
            t0 = time.perf_counter()
            try:
                bundle = run_ev_route_optimization(
                    origin=sc.origin,
                    destination=sc.destination,
                    bateria_kwh=sc.bateria_kwh,
                    consumo_ev_kwh_100km=sc.consumo_ev,
                    potencia_max_dc_kw=sc.potencia_dc,
                    soc_inicial_pct=sc.soc_inicial,
                    margen_llegada_pct=sc.margen_llegada,
                    valor_tiempo_eur_h=sc.valor_tiempo,
                    include_qr=False,
                    verify_detour=False,
                    use_profile=False,
                    db=db,
                )
                cold_ms = (time.perf_counter() - t0) * 1000.0
                res = bundle.result

                # Medir latencia en caché caliente (sin llamadas HTTP adicionales)
                tw = time.perf_counter()
                run_ev_route_optimization(
                    origin=sc.origin,
                    destination=sc.destination,
                    bateria_kwh=sc.bateria_kwh,
                    consumo_ev_kwh_100km=sc.consumo_ev,
                    potencia_max_dc_kw=sc.potencia_dc,
                    soc_inicial_pct=sc.soc_inicial,
                    margen_llegada_pct=sc.margen_llegada,
                    valor_tiempo_eur_h=sc.valor_tiempo,
                    include_qr=False,
                    offline=True,
                    verify_detour=False,
                    use_profile=False,
                    db=db,
                )
                warm_ms = (time.perf_counter() - tw) * 1000.0

                planned = res.planned_stops
                live_count = sum(1 for s in planned if s.price_source == "reve_live")
                curated_count = sum(1 for s in planned if s.price_source == "cpo_curated")
                joined_warnings = " | ".join(res.warnings)
                hit_429 = "429" in joined_warnings
                rows.append(
                    {
                        "id": sc.id,
                        "bucket": sc.bucket,
                        "route": f"{sc.origin} → {sc.destination}",
                        "ev": f"{sc.bateria_kwh} kWh / {sc.potencia_dc} kW / vt={sc.valor_tiempo}",
                        "status": "OK",
                        "dist_km": f"{res.base_distance_km:.1f}",
                        "stops": res.stops_required,
                        "chg_min": f"{res.total_charging_min:.1f}",
                        "net_eur": f"{res.total_net_cost_eur:.2f}",
                        "savings_eur": f"{res.combustion_comparison.ev_savings_eur:+.2f}",
                        "live_vs_curated": f"{live_count}/{curated_count}",
                        "source": res.source,
                        "degraded": res.degraded_mode,
                        "cold_ms": round(cold_ms, 1),
                        "warm_ms": round(warm_ms, 1),
                        "notes": "; ".join(w[:70] for w in res.warnings[:2])
                        if res.warnings
                        else "-",
                    }
                )
                if hit_429:
                    rate_limited = True
                    break
            except Exception as exc:
                cold_ms = (time.perf_counter() - t0) * 1000.0
                msg = str(exc)
                code = exc.code if isinstance(exc, EvRouteError) else type(exc).__name__
                rows.append(
                    {
                        "id": sc.id,
                        "bucket": sc.bucket,
                        "route": f"{sc.origin} → {sc.destination}",
                        "ev": f"{sc.bateria_kwh} kWh / {sc.potencia_dc} kW / vt={sc.valor_tiempo}",
                        "status": f"ERR:{code}",
                        "dist_km": "-",
                        "stops": "-",
                        "chg_min": "-",
                        "net_eur": "-",
                        "savings_eur": "-",
                        "live_vs_curated": "-",
                        "source": "-",
                        "degraded": True,
                        "cold_ms": round(cold_ms, 1),
                        "warm_ms": 0.0,
                        "notes": msg[:120],
                    }
                )
                if "429" in msg:
                    rate_limited = True
                    break

        db_size = db_file.stat().st_size if db_file.exists() else 0
        _write_report(output_path, rows, db_size_bytes=db_size, rate_limited=rate_limited)

    if db_path is not None:
        execute_in(db_path)
    else:
        with tempfile.TemporaryDirectory(prefix="peseta-ev-bench-") as tmp_dir:
            execute_in(Path(tmp_dir) / "bench.db")
    return 0


def _write_report(
    output_path: Path,
    rows: list[dict[str, object]],
    *,
    db_size_bytes: int,
    rate_limited: bool,
) -> None:
    ok_rows = [r for r in rows if r["status"] == "OK"]
    err_rows = [r for r in rows if r["status"] != "OK"]
    warm_vals = [float(str(r["warm_ms"])) for r in ok_rows]
    cold_vals = [float(str(r["cold_ms"])) for r in ok_rows]
    median_warm = statistics.median(warm_vals) if warm_vals else 0.0
    median_cold = statistics.median(cold_vals) if cold_vals else 0.0
    degraded_count = sum(1 for r in ok_rows if r["degraded"])
    multistop_count = sum(1 for r in ok_rows if isinstance(r["stops"], int) and r["stops"] >= 2)
    stop_sum_live = sum(int(str(r["live_vs_curated"]).split("/")[0]) for r in ok_rows)
    stop_sum_cur = sum(int(str(r["live_vs_curated"]).split("/")[1]) for r in ok_rows)

    lines = [
        "# Benchmark EV España — 30 rutas reales (Fase 2)",
        "",
        "Ejecutado con `scripts/benchmark_ev_routes.py` sobre Valhalla público (FOSSGIS),",
        "Photon geocoder y MITECO REVE (fallback Overpass + catálogo CPO curado),",
        "respetando pausa `>= 1.6 s` entre llamadas live y caché SQLite temporal.",
        "",
        "## Resumen ejecutivo",
        "",
        f"- **Rutas ejecutadas:** {len(rows)} / {len(SCENARIOS)}",
        f"- **Éxitos (`OK`):** {len(ok_rows)} · **Errores:** {len(err_rows)}",
        f"- **Abortado por HTTP 429:** {'Sí' if rate_limited else 'No'}",
        f"- **Itinerarios multi-parada (`>= 2` paradas):** {multistop_count}",
        f"- **Rutas en modo degradado (Overpass / stale):** {degraded_count}",
        f"- **Paradas `reve_live` vs `cpo_curated`:** {stop_sum_live} / {stop_sum_cur}",
        f"- **Latencia mediana en frío (red + DP):** {median_cold:.1f} ms",
        f"- **Latencia mediana en caliente (caché SQLite offline + DP):** {median_warm:.1f} ms",
        f"- **Tamaño `bench.db` (30 rutas + cachés):** {db_size_bytes:,} B "
        f"({db_size_bytes / 1024:.1f} KiB)",
        "",
        "## Resultados por ruta",
        "",
        "| ID | Trayecto | Vehículo | Estado | km | Paradas | Carga (min) "
        "| Coste neto | Ahorro vs comb. | live/curated | Fuente | Frío (ms) | Caliente (ms) |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | :---: | --- | ---: | ---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['route']} | {r['ev']} | {r['status']} | {r['dist_km']} | "
            f"{r['stops']} | {r['chg_min']} | {r['net_eur']} | {r['savings_eur']} | "
            f"{r['live_vs_curated']} | {r['source']} | {r['cold_ms']} | {r['warm_ms']} |"
        )

    lines.extend(["", "## Anomalías y avisos observados", ""])
    flagged = [r for r in rows if r["status"] != "OK" or r["degraded"] or r["notes"] != "-"]
    if not flagged:
        lines.append("Sin anomalías ni errores en el lote ejecutado.")
    else:
        for r in flagged:
            lines.append(f"- **{r['id']} ({r['route']}, {r['status']}):** {r['notes']}")

    content = "\n".join(lines) + "\n"
    assert_no_pii(content, context="EV benchmark report")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark EV de 30 rutas reales por España.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/EV_BENCHMARK_30_ROUTES.md"),
        help="Ruta del informe Markdown de salida.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Ruta opcional para conservar la caché SQLite entre ejecuciones.",
    )
    args = parser.parse_args()
    return _run_benchmark(args.output, db_path=args.db_path)


if __name__ == "__main__":
    raise SystemExit(main())
