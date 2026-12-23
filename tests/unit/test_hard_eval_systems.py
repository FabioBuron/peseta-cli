"""Hard Eval III: concurrencia SQLite WAL, 0-drift CLI/schema, MCP fuzzing y HTTP chaos."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import click
import httpx
import jsonschema
import pytest
import typer.main
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.vps import VpsClient, VpsUnavailableError
from peseta_cli.storage.db import LocalDatabase
from peseta_core.describe import CliErrorEnvelope, DescribeCommandResponse, DescribeIndexResponse
from peseta_core.insurance import InsuranceRenewalComparisonResult
from peseta_core.insurance.cancellation import CancellationLetterResult
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 1. SQLite WAL 20-thread concurrency, migrations & corrupt JSON recovery
# ---------------------------------------------------------------------------


def test_sqlite_wal_20_concurrent_threads_and_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_stress.db"
    db = LocalDatabase(db_path)

    def _worker(worker_id: int) -> None:
        local = LocalDatabase(db_path)
        for step in range(5):
            local.upsert_user_profile(
                {
                    "litros_repostaje": Decimal(str(35 + (worker_id + step) % 25)),
                    "carburante": "G95E5" if step % 2 == 0 else "GOA",
                }
            )
            _ = local.get_user_profile()
            local.save_catalog_cache(
                f"cat-{worker_id % 4}",
                snapshot_id=f"s-{worker_id}-{step}",
                catalog_source="cnmc_live",
                payload_json=json.dumps({"worker": worker_id, "step": step}),
            )
            _ = local.get_cached_catalog(f"cat-{worker_id % 4}")
            local.save_telco_optimization(
                request_json=json.dumps({"worker": worker_id, "step": step}),
                best_annual_eur=Decimal("420.00"),
                savings_annual_eur=Decimal("180.00"),
                strategy="convergent_single",
                catalog_source="curated_fallback",
            )
            _ = local.list_telco_optimizations(limit=5)
            local.save_policy_audit(
                line_of_business="AUTO",
                insurer="Aseguradora Test",
                annual_premium_eur=Decimal("490.00"),
                expiry_date=date(2027, 6, 30),
                cancellation_deadline=date(2027, 5, 30),
                audit_json=json.dumps({"ok": True, "w": worker_id}),
            )
            _ = local.list_policy_audits(limit=5)

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(_worker, i) for i in range(20)]
        for fut in futures:
            fut.result()

    conn = sqlite3.connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert integrity == "ok"
    finally:
        conn.close()

    assert len(db.list_telco_optimizations(limit=200)) == 100
    assert len(db.list_policy_audits(limit=200)) == 100


@pytest.mark.parametrize("legacy_version", [0, 1, 2, 3])
def test_sqlite_migrations_from_legacy_user_versions_and_corrupt_json(
    tmp_path: Path, legacy_version: int
) -> None:
    db_path = tmp_path / f"legacy_v{legacy_version}.db"
    conn = sqlite3.connect(db_path)
    if legacy_version >= 1:
        conn.execute(
            """
            CREATE TABLE user_supplies (
                supply_id INTEGER PRIMARY KEY AUTOINCREMENT,
                cups_hash TEXT NOT NULL UNIQUE,
                cups_masked TEXT NOT NULL,
                postal_code TEXT NOT NULL,
                territory TEXT NOT NULL,
                contracted_p1_kw TEXT NOT NULL,
                contracted_p2_kw TEXT NOT NULL,
                current_marketer TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO user_supplies VALUES (1,'h','ES00...1','28001','PENINSULA_BALEARES',"
            "'4.6','4.6','Demo','2026-01-01T00:00:00+00:00')"
        )
    if legacy_version >= 2:
        conn.execute(
            """
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                territorio TEXT, bono_social TEXT, carburante TEXT,
                consumo_l_100km TEXT, litros_repostaje TEXT,
                potencia_p1_kw TEXT, potencia_p2_kw TEXT, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO user_profile VALUES (1,'canarias',NULL,'GOA',NULL,'50',NULL,NULL,"
            "'2026-01-01T00:00:00+00:00')"
        )
    if legacy_version >= 3:
        conn.execute(
            """
            CREATE TABLE cache_catalogs (
                kind TEXT PRIMARY KEY,
                snapshot_id TEXT NOT NULL,
                catalog_source TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('electricity','s1','cnmc_live',?,'{truncado')",
            (datetime.now(UTC).isoformat(),),
        )
    conn.execute(f"PRAGMA user_version = {legacy_version}")
    conn.commit()
    conn.close()

    db = LocalDatabase(db_path)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert {"user_profile", "cache_catalogs", "telco_optimizations"}.issubset(db.list_tables())
    if legacy_version >= 2:
        assert db.get_user_profile().profile.territorio == "canarias"
    if legacy_version >= 3:
        # JSON truncado -> descarte limpio sin crash
        assert db.get_cached_catalog("electricity") is None
        assert db.get_stale_catalog_cache("electricity") is None


# ---------------------------------------------------------------------------
# 2. 0-Drift Click Tree vs describe --json + JSON Schema Draft 2020-12
# ---------------------------------------------------------------------------


def _collect_click_flags(cmd: Any) -> set[str]:
    flags: set[str] = set()
    for param in getattr(cmd, "params", ()):
        if isinstance(param, click.Option) or hasattr(param, "opts"):
            flags.update(getattr(param, "opts", ()))
            flags.update(getattr(param, "secondary_opts", ()))
    sub_cmds = getattr(cmd, "commands", None)
    if isinstance(sub_cmds, dict):
        for sub in sub_cmds.values():
            flags.update(_collect_click_flags(sub))
    return flags


def test_zero_drift_click_tree_vs_describe_and_jsonschema_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_audit.db"))
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()

    root_cmd = typer.main.get_command(app)
    assert hasattr(root_cmd, "commands")
    visible_commands = {
        name for name, sub in root_cmd.commands.items() if not getattr(sub, "hidden", False)
    }

    idx_res = runner.invoke(app, ["describe", "--json"])
    assert idx_res.exit_code == 0, idx_res.stderr
    idx_doc = DescribeIndexResponse.model_validate_json(idx_res.stdout)
    described_commands = {c.name for c in idx_doc.commands}
    assert visible_commands == described_commands

    for name in sorted(visible_commands):
        d_res = runner.invoke(app, ["describe", name, "--json"])
        assert d_res.exit_code == 0, d_res.stderr
        d_doc = DescribeCommandResponse.model_validate_json(d_res.stdout)
        click_flags = _collect_click_flags(root_cmd.commands[name])
        for param in d_doc.parameters:
            if param.kind == "option":
                for flag in param.flags:
                    assert flag in click_flags, f"Flag obsoleto en describe {name}: {flag}"

    schema_checks = [
        ("luz", ["luz", "--demo", "--json"]),
        ("gas", ["gas", "--demo", "--json"]),
        ("ruta", ["ruta", "--demo", "--json"]),
        ("telco", ["telco", "--demo", "--json"]),
        ("seguros", ["seguros", "--demo", "--json"]),
        ("informe", ["informe", "--demo", "--json"]),
        ("perfil", ["perfil", "mostrar", "--json"]),
        ("describe", ["describe", "--json"]),
    ]
    for cmd_name, args in schema_checks:
        desc_res = runner.invoke(app, ["describe", cmd_name, "--json"])
        assert desc_res.exit_code == 0, desc_res.stderr
        schema = json.loads(desc_res.stdout)["output_schema"]
        exec_res = runner.invoke(app, args)
        assert exec_res.exit_code == 0, f"{args} failed: {exec_res.stderr}"
        payload = json.loads(exec_res.stdout)
        jsonschema.Draft202012Validator(schema).validate(payload)
        assert_no_pii(exec_res.stdout, context=f"cli:{cmd_name}")

    # Subcomandos adicionales de seguros
    comp = runner.invoke(app, ["seguros", "comparar", "--demo", "--json"])
    assert comp.exit_code == 0, comp.stderr
    InsuranceRenewalComparisonResult.model_validate_json(comp.stdout)

    baja = runner.invoke(app, ["seguros", "baja", "--vencimiento", "2027-06-30", "--json"])
    assert baja.exit_code == 0, baja.stderr
    CancellationLetterResult.model_validate_json(baja.stdout)


@pytest.mark.parametrize(
    "bad_args",
    [
        ["luz", "https://evil.example/qr", "--json"],
        ["luz", "http://comparador.cnmc.gob.es/inseguro", "--json"],
        ["luz", "no_existe_factura.pdf", "--json"],
        ["gas", "https://evil.example/gas", "--json"],
        ["gas", "--kwh", "-10", "--json"],
        ["gas", "--m3", "-5", "--json"],
        ["ruta", "https://127.0.0.1/maps/dir/A/B", "--json"],
        ["ruta", "https://maps.google.com.evil.com/maps/dir/A/B", "--json"],
        ["telco", "--fibra", "-500", "--json"],
        ["telco", "--actual", "0", "--json"],
        ["seguros", "baja", "--vencimiento", "no-es-fecha", "--json"],
        ["seguros", "baja", "--vencimiento", "2027-06-30", "--guardar", "../../evil.md", "--json"],
        ["perfil", "configurar", "--territorio", "marte", "--json"],
        ["perfil", "configurar", "--litros", "-1", "--json"],
        ["describe", "comando_inexistente", "--json"],
    ],
)
def test_15_invalid_cli_json_invocations_emit_clean_stderr_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_args: list[str]
) -> None:
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_err.db"))
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()
    res = runner.invoke(app, bad_args)
    assert res.exit_code in (1, 2), f"{bad_args} -> rc={res.exit_code} out={res.stdout!r}"
    assert res.stdout == "", f"{bad_args} filtró texto a stdout: {res.stdout!r}"
    envelope = CliErrorEnvelope.model_validate_json(res.stderr)
    assert envelope.error.message


# ---------------------------------------------------------------------------
# 3. Black-Box MCP stdio fuzzing
# ---------------------------------------------------------------------------


def test_mcp_stdio_black_box_fuzzing_valid_jsonrpc_and_no_pii() -> None:
    exe = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "peseta"
    requests: list[str] = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "hard-eval", "version": "1.0"},
                },
            }
        ),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        # Valid demo calls
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "simulate_electricity_20td", "arguments": {"demo": True}},
            }
        ),
        # Adversarial / extreme inputs using real tool schemas
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "optimize_telco_bundle",
                    "arguments": {"min_fiber_mbps": -500, "mobile_lines": [50] * 50},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "optimize_fuel_route",
                    "arguments": {"maps_url": "https://127.0.0.1:8010/v1/health"},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "simulate_gas_tur",
                    "arguments": {"demo": False, "kwh": "tipo-erroneo"},
                },
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "compare_insurance_renewals",
                    "arguments": {"demo": True},
                },
            }
        ),
        # Malformed JSON-RPC line sent last
        "{esto no es json",
    ]
    proc = subprocess.Popen(
        [str(exe), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    responses_by_id: dict[Any, dict[str, Any]] = {}
    raw_lines: list[str] = []
    try:
        for req_line in requests:
            proc.stdin.write(req_line + "\n")
            proc.stdin.flush()
            req_obj = None
            try:
                req_obj = json.loads(req_line)
            except json.JSONDecodeError:
                continue
            if req_obj.get("id") is None:
                continue
            out_line = proc.stdout.readline()
            assert out_line, f"Sin respuesta JSON-RPC para id={req_obj['id']}"
            raw_lines.append(out_line)
            obj = json.loads(out_line)  # exige JSON-RPC puro en stdout
            assert obj.get("jsonrpc") == "2.0"
            assert_no_pii(out_line, context="mcp stdio response")
            if "id" in obj and obj["id"] is not None:
                responses_by_id[obj["id"]] = obj
        proc.stdin.close()
        stderr_out = proc.stderr.read() if proc.stderr is not None else ""
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert proc.returncode == 0, f"stderr={stderr_out}"
    assert len(raw_lines) == 7, f"Respuestas incompletas: {raw_lines}"

    tools = responses_by_id[2]["result"]["tools"]
    assert len(tools) == 15
    assert "result" in responses_by_id[3]
    assert "result" in responses_by_id[7]
    # Las entradas extremas / SSRF / tipo erróneo nunca matan al proceso MCP
    for bad_id in (4, 5, 6):
        resp = responses_by_id[bad_id]
        assert "error" in resp or resp.get("result", {}).get("isError") is True


# ---------------------------------------------------------------------------
# 4. CLI VpsClient HTTP chaos (offline MockTransport)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "handler",
    [
        lambda req: (_ for _ in ()).throw(httpx.ConnectError("down", request=req)),
        lambda req: httpx.Response(500, text="boom"),
        lambda req: httpx.Response(502, text="bad gateway"),
        lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=req)),
        lambda req: httpx.Response(200, content=b'{"tariffs": [truncado'),
    ],
)
def test_vps_client_degrades_cleanly_under_http_chaos(handler: Any) -> None:
    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, timeout=0.01) as http:
        client = VpsClient("https://vps.example", http_client=http)
        with pytest.raises(VpsUnavailableError):
            client.get_electricity_tariffs()
