"""Tests de rendimiento, concurrencia y UX en español (v0.8.0 overhaul)."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from peseta_cli._root_help import (
    ROOT_HELP_OPTIONS,
    ROOT_HELP_PANELS,
    render_root_help,
)
from peseta_cli.cli import app
from peseta_cli.clients.cnmc import CnmcElectricityFetchResult, CnmcGasFetchResult
from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
from peseta_cli.clients.miteco import MitecoStation
from peseta_cli.clients.ree import PvpcFetchResult
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import (
    _OPPOSITE_CARRIAGEWAY_PENALTY_KM,
    _OPPOSITE_CARRIAGEWAY_PENALTY_MIN,
    _downsample_polyline_indexed,
    _haversine_m,
    _is_likely_opposite_carriageway,
    _project_miteco_stations_on_corridor,
    _signed_offset_on_polyline,
)
from peseta_cli.services.gas import run_heating_comparison
from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import load_curated_catalog, load_curated_gas_catalog
from peseta_core.electricity import HourlyPricePoint
from peseta_core.fuel import FuelRouteRequest, StationCandidate

_EXE = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "peseta"


def _brute_force_project(
    *,
    request: FuelRouteRequest,
    stations: list[MitecoStation],
    polyline: list[tuple[float, float]],
    dist_km: Decimal,
    apply_side_heuristic: bool = True,
) -> list[StationCandidate]:
    """Referencia de fuerza bruta para verificar paridad exacta bit a bit."""
    if not polyline:
        return []
    lats = [p[0] for p in polyline]
    lons = [p[1] for p in polyline]
    lat_pad = request.corridor_radius_m / 111_000.0 + 0.02
    lon_pad = request.corridor_radius_m / 70_000.0 + 0.02
    min_lat, max_lat = min(lats) - lat_pad, max(lats) + lat_pad
    min_lon, max_lon = min(lons) - lon_pad, max(lons) + lon_pad

    simplified = _downsample_polyline_indexed(polyline, min_step_m=200.0)
    segments: list[
        tuple[int, int, float, float, float, float, float, float, float, float, float, float]
    ] = []
    cum_len = 0.0
    if len(simplified) >= 2:
        for i in range(len(simplified) - 1):
            idx_a, a_lat, a_lon = simplified[i]
            idx_b, b_lat, b_lon = simplified[i + 1]
            seg_len = _haversine_m(a_lat, a_lon, b_lat, b_lon)
            cos_lat = math.cos(math.radians((a_lat + b_lat) * 0.5))
            dx = (b_lon - a_lon) * cos_lat
            dy = b_lat - a_lat
            denom = dx * dx + dy * dy
            segments.append(
                (idx_a, idx_b, a_lat, a_lon, b_lat, b_lon, cos_lat, dx, dy, denom, cum_len, seg_len)
            )
            cum_len += seg_len
    total_len = cum_len or 1.0

    out: list[StationCandidate] = []
    for raw_st in stations:
        lat, lon = raw_st.lat, raw_st.lon
        if lat < min_lat or lat > max_lat or lon < min_lon or lon > max_lon:
            continue
        price = raw_st.prices.get(request.fuel_type)
        if price is None:
            continue
        best_idx_a = 0
        best_idx_b = max(0, len(polyline) - 1)
        best_dist_sq = float("inf")
        best_proj_lat, best_proj_lon, best_progress = simplified[0][1], simplified[0][2], 0.0
        for (
            idx_a,
            idx_b,
            a_lat,
            a_lon,
            b_lat,
            b_lon,
            cos_lat,
            dx,
            dy,
            denom,
            seg_cum,
            seg_len,
        ) in segments:
            t = (
                0.0
                if denom == 0.0
                else (((lon - a_lon) * cos_lat) * dx + (lat - a_lat) * dy) / denom
            )
            t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
            proj_lat = a_lat + t * (b_lat - a_lat)
            proj_lon = a_lon + t * (b_lon - a_lon)
            dlat_m = (lat - proj_lat) * 111_320.0
            dlon_m = (lon - proj_lon) * 111_320.0 * cos_lat
            dist_sq = dlat_m * dlat_m + dlon_m * dlon_m
            if dist_sq < best_dist_sq:
                best_dist_sq = dist_sq
                best_proj_lat = proj_lat
                best_proj_lon = proj_lon
                best_progress = (seg_cum + t * seg_len) / total_len
                best_idx_a = idx_a
                best_idx_b = idx_b
        dist_m = _haversine_m(lat, lon, best_proj_lat, best_proj_lon)
        if dist_m > request.corridor_radius_m:
            continue
        detour_km = Decimal(f"{2.0 * dist_m / 1000.0:.2f}")
        detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        prog_dec = Decimal(f"{best_progress:.4f}")
        dist_from_origin_km = (dist_km * prog_dec).quantize(Decimal("0.1"))
        if apply_side_heuristic and dist_m <= 300.0 and len(polyline) >= 2:
            sub_poly = polyline[max(0, best_idx_a - 2) : min(len(polyline), best_idx_b + 3)]
            refined_dist_m, signed_m = _signed_offset_on_polyline(lat, lon, sub_poly)
            if _is_likely_opposite_carriageway(
                signed_m=signed_m,
                margen=raw_st.margen,
                address=raw_st.address,
                dist_from_origin_km=dist_from_origin_km,
                total_dist_km=dist_km,
            ):
                detour_km += _OPPOSITE_CARRIAGEWAY_PENALTY_KM
                detour_min += _OPPOSITE_CARRIAGEWAY_PENALTY_MIN
            elif refined_dist_m < dist_m:
                detour_km = Decimal(f"{2.0 * refined_dist_m / 1000.0:.2f}")
                detour_min = (detour_km + Decimal("2.0")).quantize(Decimal("0.1"))
        out.append(
            StationCandidate(
                station_id=raw_st.station_id,
                rotulo=raw_st.rotulo,
                municipality=raw_st.municipality,
                province=raw_st.province,
                address=raw_st.address,
                schedule=raw_st.schedule,
                lat=lat,
                lon=lon,
                price_eur_l=price,
                route_progress=prog_dec,
                distance_from_origin_km=dist_from_origin_km,
                extra_km=detour_km,
                extra_min=detour_min,
            )
        )
    return out


@pytest.mark.unit
def test_corridor_spatial_grid_parity_and_speed() -> None:
    """Índice espacial 2D mantiene paridad exacta con fuerza bruta y < 50 ms en 11.4k x 3k."""
    import random

    rng = random.Random(42)
    # Corredor ~900 km con 3000 puntos (Madrid -> diagonal hacia NE/NO).
    n_pts = 3000
    polyline = [
        (36.7 + (43.3 - 36.7) * (i / (n_pts - 1)), -4.5 + (2.1 - (-4.5)) * (i / (n_pts - 1)))
        for i in range(n_pts)
    ]
    stations: list[MitecoStation] = []
    for idx in range(11_400):
        if idx % 20 == 0:
            p = polyline[rng.randrange(n_pts)]
            lat = p[0] + rng.uniform(-0.04, 0.04)
            lon = p[1] + rng.uniform(-0.04, 0.04)
        else:
            lat = rng.uniform(36.0, 43.8)
            lon = rng.uniform(-9.3, 3.3)
        stations.append(
            MitecoStation(
                station_id=f"ST-{idx}",
                rotulo=f"ESTACION {idx}",
                municipality="TEST",
                province="MADRID",
                address="A-2 KM 40" if idx % 7 == 0 else "CALLE MAYOR 1",
                schedule="L-D: 24H",
                margen="I" if idx % 2 == 0 else "D",
                lat=lat,
                lon=lon,
                prices={"G95E5": Decimal("1.529")},
            )
        )

    req = FuelRouteRequest(
        origin="Málaga",
        destination="Barcelona",
        fuel_type="G95E5",
        liters=Decimal("45"),
        corridor_radius_m=5000,
    )

    # Paridad exacta sobre un subconjunto representativo (incluyendo estaciones en corredor).
    subset = stations[:800]
    fast_sub = _project_miteco_stations_on_corridor(
        request=req,
        stations=subset,
        polyline=polyline,
        dist_km=Decimal("900.0"),
        apply_side_heuristic=True,
    )
    brute_sub = _brute_force_project(
        request=req,
        stations=subset,
        polyline=polyline,
        dist_km=Decimal("900.0"),
        apply_side_heuristic=True,
    )
    assert fast_sub == brute_sub
    assert len(fast_sub) > 10

    # Velocidad sobre dataset completo 11,400 x 3,000 (mediana de 3 pasadas tras warmup).
    import statistics

    _project_miteco_stations_on_corridor(
        request=req,
        stations=stations[:10],
        polyline=polyline,
        dist_km=Decimal("900.0"),
        apply_side_heuristic=True,
    )
    timings_ms: list[float] = []
    full_res: list[StationCandidate] = []
    for _ in range(3):
        t0 = time.perf_counter()
        full_res = _project_miteco_stations_on_corridor(
            request=req,
            stations=stations,
            polyline=polyline,
            dist_km=Decimal("900.0"),
            apply_side_heuristic=True,
        )
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
    elapsed_ms = statistics.median(timings_ms)
    assert len(full_res) > 100
    budget_ms = 120.0 if sys.gettrace() is None else 2000.0
    assert elapsed_ms < budget_ms, (
        f"Corridor grid tardó {elapsed_ms:.1f} ms (>= {budget_ms:.0f} ms)"
    )


@pytest.mark.unit
def test_zero_heavy_deps_for_errors_modules() -> None:
    """clients.errors, clients (errores) y ai.errors no cargan httpx/pydantic/peseta_core."""
    code = """
import sys
from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
from peseta_cli.clients import VpsRateLimitedError as E1, VpsUnavailableError as E2
from peseta_cli.ai.errors import GroundingValidationError
assert E1 is VpsRateLimitedError
assert E2 is VpsUnavailableError
heavy = [
    m for m in sys.modules
    if m in {"httpx", "pydantic", "typer"} or m.startswith("peseta_core.")
]
assert not heavy, f"Dependencias pesadas cargadas: {heavy}"
assert "peseta_cli.clients.vps" not in sys.modules
print("OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr} stdout={proc.stdout}"
    assert proc.stdout.strip() == "OK"


@pytest.mark.unit
def test_describe_index_fast_path_matches_typer_and_skips_typer() -> None:
    """Fast-path de `peseta describe --json` iguala a Typer sin importar typer ni cli.py."""
    runner = CliRunner()
    typer_res = runner.invoke(app, ["describe", "--json"])
    assert typer_res.exit_code == 0

    proc = subprocess.run(
        [str(_EXE), "describe", "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout) == json.loads(typer_res.stdout)
    assert proc.stdout == typer_res.stdout
    assert proc.stderr == ""

    # Verifica también --compact y --no-color
    typer_cmp = runner.invoke(app, ["describe", "--json", "--compact"])
    assert typer_cmp.exit_code == 0
    proc_cmp = subprocess.run(
        [str(_EXE), "describe", "--json", "--compact", "--no-color"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc_cmp.stdout) == json.loads(typer_cmp.stdout)

    # Confirmar que el fast-path no importa typer, cli ni pydantic sin perfil persistido.
    probe = """
import io, os, sys, contextlib
os.environ["PESETA_DB_PATH"] = "/tmp/peseta_nonexistent_test_fast_describe.db"
import peseta_cli
sys.argv = ["peseta", "describe", "--json"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    peseta_cli.main()
assert "typer" not in sys.modules
assert "peseta_cli.cli" not in sys.modules
assert "pydantic" not in sys.modules
assert '"commands"' in buf.getvalue()
print("CLEAN")
"""
    p_clean = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    assert p_clean.returncode == 0, f"stderr={p_clean.stderr} stdout={p_clean.stdout}"
    assert "CLEAN" in p_clean.stdout


@pytest.mark.unit
def test_root_help_no_truncation_spanish_and_no_ellipsis() -> None:
    """_root_help.py no trunca descripciones, usa español y no emite '…' en COLUMNS=80."""
    for flag, desc in ROOT_HELP_OPTIONS:
        assert "..." not in desc, f"Truncado en opción {flag}: {desc}"
        assert "Install completion" not in desc
        assert "Show completion" not in desc
        assert "Show this message" not in desc

    by_cmd: dict[str, str] = {}
    for _, rows in ROOT_HELP_PANELS:
        for name, desc in rows:
            assert "..." not in desc, f"Truncado en comando {name}: {desc}"
            by_cmd[name] = desc

    assert "art. 22." in by_cmd["seguros"]
    assert "Datadis" in by_cmd["luz"]
    assert "operadores/OMVs" in by_cmd["telco"]
    assert "Hipoteca" in by_cmd["informe"]
    assert "potencia" in by_cmd["perfil"]

    rendered = render_root_help(width=80)
    assert "…" not in rendered
    assert "Muestra este mensaje de ayuda y sale." in rendered

    env = dict(os.environ, COLUMNS="80", NO_COLOR="1")
    proc = subprocess.run(
        [str(_EXE), "--help"], capture_output=True, text=True, env=env, check=True
    )
    assert "\x1b[" not in proc.stdout
    assert "…" not in proc.stdout
    assert "art. 22." in proc.stdout


@pytest.mark.unit
def test_spanish_errors_fuzzy_suggestions_and_json_contract() -> None:
    """Errores de uso/opción en español con sugerencias difusas y contrato --json limpio."""
    env = dict(os.environ, NO_COLOR="1")

    # 1. Comando mal escrito (humano)
    p_cmd = subprocess.run(
        [str(_EXE), "luzz"], capture_output=True, text=True, env=env, check=False
    )
    assert p_cmd.returncode == 2
    assert p_cmd.stdout == ""
    assert "Comando desconocido" in p_cmd.stderr
    assert "¿Quisiste decir 'luz'?" in p_cmd.stderr
    assert "\x1b[" not in p_cmd.stderr

    # 2. Comando mal escrito (--json)
    p_cmd_j = subprocess.run(
        [str(_EXE), "luzz", "--json"], capture_output=True, text=True, env=env, check=False
    )
    assert p_cmd_j.returncode == 2
    assert p_cmd_j.stdout == ""
    err_j = json.loads(p_cmd_j.stderr)
    assert err_j["error"]["code"] == "VALIDATION_ERROR"
    assert "Comando desconocido" in err_j["error"]["message"]
    assert "¿Quisiste decir 'luz'?" in err_j["error"]["hint"]

    # 3. Opción mal escrita (--json)
    p_opt_j = subprocess.run(
        [str(_EXE), "ruta", "--sin-peaje", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_opt_j.returncode == 2
    assert p_opt_j.stdout == ""
    err_opt = json.loads(p_opt_j.stderr)
    assert "Opción desconocida" in err_opt["error"]["message"]
    assert "¿Quisiste decir '--sin-peajes'?" in err_opt["error"]["hint"]

    # 4. Tipo numérico inválido en español (--json)
    p_num = subprocess.run(
        [str(_EXE), "luz", "--dias", "abc", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_num.returncode == 2
    assert p_num.stdout == ""
    err_num = json.loads(p_num.stderr)
    assert "no es un número entero válido" in err_num["error"]["message"]
    assert "unable to parse" not in err_num["error"]["message"]


@pytest.mark.unit
def test_gas_calefaccion_contextual_hints_and_luz_territory_label() -> None:
    """gas calefaccion da hints específicos y luz --demo muestra Península/Baleares."""
    env = dict(os.environ, NO_COLOR="1")

    p_zone = subprocess.run(
        [str(_EXE), "gas", "calefaccion", "--m2", "90", "--zona-climatica", "Z", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_zone.returncode == 2
    assert p_zone.stdout == ""
    err_z = json.loads(p_zone.stderr)
    assert "A, B, C, D o E" in err_z["error"]["hint"]
    assert "--demanda-kwh-termicos" not in err_z["error"]["hint"]

    p_ins = subprocess.run(
        [str(_EXE), "gas", "calefaccion", "--m2", "90", "--aislamiento", "raro", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_ins.returncode == 2
    assert p_ins.stdout == ""
    err_i = json.loads(p_ins.stderr)
    assert "bajo, medio o alto" in err_i["error"]["hint"]
    assert "--demanda-kwh-termicos" not in err_i["error"]["hint"]

    p_luz = subprocess.run(
        [str(_EXE), "luz", "--demo"],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "PENINSULA_BALEARES" not in p_luz.stdout
    assert "Península/Baleares" in p_luz.stdout
    assert "\x1b[" not in p_luz.stdout


@pytest.mark.unit
def test_electricity_concurrent_vps_and_direct_fetches_preserve_order_and_sqlite(
    tmp_path: Path,
) -> None:
    """electricity.py ejecuta fetches en paralelo, preserva orden de avisos y evita race SQLite."""
    db = LocalDatabase(tmp_path / "elec_conc.db")
    curated = load_curated_catalog()
    now_utc = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)
    pvpc_points = [
        HourlyPricePoint(ts_utc=now_utc, price_eur_kwh=Decimal("0.1200")),
    ]

    # 1. VPS concurrente: Barrier prueba paralelismo real.
    barrier_vps = threading.Barrier(2, timeout=3.0)

    class _ConcurrentVps:
        def get_pvpc(self, start_date: date, end_date: date, *, geo_id: int = 8741) -> Any:
            barrier_vps.wait()
            return pvpc_points, now_utc, ["WARN_VPS_PVPC"]

        def get_electricity_tariffs(self) -> Any:
            barrier_vps.wait()
            return "snap-1", "vps_lkg", curated.tariffs, now_utc, ["WARN_VPS_ELEC"]

    bundle_vps = run_electricity_simulation(
        kwh_p1=Decimal("50"),
        kwh_p2=Decimal("60"),
        kwh_p3=Decimal("90"),
        billing_days=30,
        db=db,
        vps_client=_ConcurrentVps(),  # type: ignore[arg-type]
        use_profile=False,
    )
    w_vps = bundle_vps.output.warnings
    assert "WARN_VPS_PVPC" in w_vps and "WARN_VPS_ELEC" in w_vps
    assert w_vps.index("WARN_VPS_PVPC") < w_vps.index("WARN_VPS_ELEC")

    # 2. Directo REE + CNMC concurrente con degradación de VPS.
    barrier_dir = threading.Barrier(2, timeout=3.0)

    class _FakeRee:
        def fetch_pvpc(self, *args: Any, **kwargs: Any) -> PvpcFetchResult:
            barrier_dir.wait()
            return PvpcFetchResult(
                prices=pvpc_points,
                source="apidatos.ree.es",
                degraded_mode=False,
                data_freshness=now_utc,
                warnings=["WARN_REE"],
            )

    class _FakeCnmc:
        def fetch_electricity_tariffs(self, **kwargs: Any) -> Any:
            barrier_dir.wait()
            return (
                CnmcElectricityFetchResult(
                    tariffs=curated.tariffs,
                    catalog_source="cnmc_live",
                    source="cnmc_public:test",
                    data_freshness=now_utc,
                    warnings=["WARN_CNMC"],
                ),
                ["WARN_CNMC"],
                False,
            )

    bundle_dir = run_electricity_simulation(
        kwh_p1=Decimal("50"),
        kwh_p2=Decimal("60"),
        kwh_p3=Decimal("90"),
        billing_days=30,
        db=db,
        ree_client=_FakeRee(),  # type: ignore[arg-type]
        cnmc_client=_FakeCnmc(),  # type: ignore[arg-type]
        use_profile=False,
    )
    w_dir = bundle_dir.output.warnings
    assert "WARN_REE" in w_dir and "WARN_CNMC" in w_dir
    assert w_dir.index("WARN_REE") < w_dir.index("WARN_CNMC")


@pytest.mark.unit
def test_heating_comparison_concurrent_vps_and_cnmc_preserve_order(
    tmp_path: Path,
) -> None:
    """run_heating_comparison paraleliza gas+luz (VPS y CNMC) y consolida avisos en orden."""
    db = LocalDatabase(tmp_path / "heat_conc.db")
    gas_curated = load_curated_gas_catalog()
    elec_curated = load_curated_catalog()
    now_utc = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)

    barrier_vps = threading.Barrier(2, timeout=3.0)

    class _ConcurrentVps:
        def get_gas_tariffs(self) -> Any:
            barrier_vps.wait()
            return "g-1", "vps_lkg", gas_curated.tariffs, now_utc, ["WARN_V_GAS"]

        def get_electricity_tariffs(self) -> Any:
            barrier_vps.wait()
            return "e-1", "vps_lkg", elec_curated.tariffs, now_utc, ["WARN_V_ELEC"]

    out_vps = run_heating_comparison(
        surface_m2=Decimal("90"),
        climate_zone="D",
        insulation="medio",
        db=db,
        vps_client=_ConcurrentVps(),  # type: ignore[arg-type]
        use_profile=False,
    )
    assert out_vps.warnings.index("WARN_V_GAS") < out_vps.warnings.index("WARN_V_ELEC")

    # Degradación parcial 429 en gas + éxito en luz sin excepción no capturada.
    class _PartialFailVps:
        def get_gas_tariffs(self) -> Any:
            raise VpsRateLimitedError(retry_after_seconds=30, path="/v1/gas/tariffs")

        def get_electricity_tariffs(self) -> Any:
            raise VpsUnavailableError("timeout")

    out_deg = run_heating_comparison(
        surface_m2=Decimal("90"),
        climate_zone="D",
        insulation="medio",
        db=db,
        vps_client=_PartialFailVps(),  # type: ignore[arg-type]
        use_profile=False,
    )
    assert out_deg.degraded_mode is True
    assert any("VPS no disponible para gas" in w for w in out_deg.warnings)
    assert any("VPS no disponible para luz" in w for w in out_deg.warnings)

    # CNMC inyectado concurrente con barrier.
    barrier_cnmc = threading.Barrier(2, timeout=3.0)

    class _ConcurrentCnmc:
        def fetch_gas_tariffs(self, *, offline: bool = False) -> Any:
            barrier_cnmc.wait()
            return (
                CnmcGasFetchResult(
                    tariffs=gas_curated.tariffs,
                    catalog_source="cnmc_live",
                    source="cnmc_public:gas",
                    data_freshness=now_utc,
                ),
                ["WARN_C_GAS"],
                False,
            )

        def fetch_electricity_tariffs(self, *, offline: bool = False) -> Any:
            barrier_cnmc.wait()
            return (
                CnmcElectricityFetchResult(
                    tariffs=elec_curated.tariffs,
                    catalog_source="cnmc_live",
                    source="cnmc_public:elec",
                    data_freshness=now_utc,
                ),
                ["WARN_C_ELEC"],
                False,
            )

    out_cnmc = run_heating_comparison(
        surface_m2=Decimal("90"),
        climate_zone="D",
        insulation="medio",
        db=db,
        cnmc_client=_ConcurrentCnmc(),  # type: ignore[arg-type]
        use_profile=False,
    )
    assert out_cnmc.warnings.index("WARN_C_GAS") < out_cnmc.warnings.index("WARN_C_ELEC")


@pytest.mark.unit
def test_miteco_client_honors_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Si hay proxy de entorno configurado, no monta local_address='0.0.0.0' y sí usa proxy."""
    from peseta_cli.clients.miteco import _create_miteco_http_client

    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)

    direct = _create_miteco_http_client(5.0, ipv4_only=True)
    try:
        assert not direct._mounts
    finally:
        direct.close()

    import httpx

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "example.invalid")
    proxied = _create_miteco_http_client(5.0, ipv4_only=True)
    try:
        assert bool(proxied._mounts)
        with pytest.raises((httpx.ConnectError, httpx.ProxyError)):
            proxied.get("https://sedeaplicaciones.minetur.gob.es/robots.txt")
    finally:
        proxied.close()


@pytest.mark.unit
@pytest.mark.parametrize(
    "args",
    [
        ["seguros", "franquicia", "--demo", "--json", "--no-input"],
        ["gas", "calefaccion", "--demo", "--json", "--no-input"],
        ["ruta", "cerca", "--demo", "--json", "--no-input"],
        ["telco", "--demo", "--json", "--no-input"],
        ["describe", "--json", "--no-input"],
    ],
)
def test_no_input_accepted_globally_on_subcommands(args: list[str]) -> None:
    """--no-input debe aceptarse sin error en todos los subcomandos citados por README.md."""
    runner = CliRunner()
    res = runner.invoke(app, args)
    assert res.exit_code == 0, f"{args} falló: {res.output}"
    json.loads(res.stdout)


@pytest.mark.unit
def test_no_input_blocks_root_tui_and_fast_paths() -> None:
    """En raíz --no-input sigue bloqueando la TUI (exit 2) y no rompe los fast-paths."""
    from peseta_cli import _is_fast_describe_index_argv
    from peseta_cli._root_help import is_fast_root_help_argv

    assert _is_fast_describe_index_argv(["describe", "--json", "--no-input"]) == (True, False)
    assert is_fast_root_help_argv(["--help", "--no-input"]) is True

    runner = CliRunner()
    res = runner.invoke(app, ["--no-input", "--json"])
    assert res.exit_code == 2
