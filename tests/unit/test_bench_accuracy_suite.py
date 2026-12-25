"""Tests para scripts/bench_core.py y la suite determinista de precisión."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ROOT_DIR = Path(__file__).resolve().parents[2]
BENCH_PATH = ROOT_DIR / "scripts" / "bench_core.py"


def _load_bench_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_core", BENCH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_fuel_dp_vs_bruteforce_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_fuel_dp_vs_bruteforce()
    assert res.name == "fuel_dp_vs_bruteforce"
    assert isinstance(res.metrics["dp_cost_eur"], float)
    assert isinstance(res.metrics["oracle_cost_eur"], float)
    assert res.passed, res.summary


def test_ev_dp_feasibility_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_ev_dp_feasibility()
    assert res.name == "ev_dp_feasibility"
    assert res.metrics["soc_ok"] is True
    assert res.metrics["cost_ok"] is True
    assert res.metrics["energy_ok"] is True
    assert res.passed, res.summary


def test_telco_dp_vs_exhaustive_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_telco_dp_vs_exhaustive()
    assert res.name == "telco_dp_vs_exhaustive"
    assert res.passed, res.summary


def test_solar_seasonal_accuracy_reports_signed_errors() -> None:
    bench = _load_bench_module()
    res = bench.check_solar_seasonal_accuracy()
    assert res.name == "solar_seasonal_accuracy"
    assert isinstance(res.metrics["ground_truth_365d_eur"], float)
    assert isinstance(res.metrics["june_err_pct"], float)
    assert isinstance(res.metrics["dec_err_pct"], float)
    assert res.metrics["threshold_pct"] == 5.0


def test_pii_precision_recall_f1_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_pii_precision_recall_f1()
    assert res.name == "pii_precision_recall_f1"
    assert res.metrics["precision"] == 1.0
    assert res.metrics["recall"] == 1.0
    assert res.metrics["f1"] == 1.0
    assert res.passed, res.summary


def test_maps_url_security_and_parser_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_maps_url_security_and_parser()
    assert res.name == "maps_url_security_and_parser"
    assert res.metrics["accuracy"] == 1.0
    assert res.passed, res.summary


def test_electricity_8760h_parity_accuracy() -> None:
    bench = _load_bench_module()
    res = bench.check_electricity_8760h_parity()
    assert res.name == "electricity_8760h_parity"
    assert res.metrics["max_diff_eur"] == 0.0
    assert res.passed, res.summary


def test_bench_core_cli_json_out(tmp_path: Path) -> None:
    out_file = tmp_path / "bench_out.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(BENCH_PATH),
            "--iterations",
            "2",
            "--cli-runs",
            "1",
            "--accuracy",
            "--json-out",
            str(out_file),
        ],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    assert out_file.is_file()

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert set(payload.keys()) == {"cli", "core", "accuracy"}
    assert len(payload["cli"]) >= 8
    assert len(payload["core"]) >= 15
    assert len(payload["accuracy"]) == 7

    for item in payload["cli"]:
        assert {"label", "command", "runs", "mean_ms", "median_ms", "min_ms", "max_ms"} <= set(
            item.keys()
        )
    for item in payload["core"]:
        assert {"label", "iterations", "total_ms", "ops_per_sec", "p50_ms", "p95_ms"} <= set(
            item.keys()
        )
    for item in payload["accuracy"]:
        assert {"name", "passed", "summary", "metrics"} <= set(item.keys())
