"""Tests unitarios de `peseta telco` CLI, `/v1/telco/catalog` y caché SQLite v4."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.vps import VpsClient
from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
from peseta_cli.storage.db import LocalDatabase
from peseta_core.fuel.models import GeoPoint
from peseta_core.privacy import assert_no_pii
from peseta_core.telco import TelcoError, TelcoOptimizationOutput
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary

pytestmark = pytest.mark.unit


class _DummyValhalla:
    async def health(self) -> bool:
        return True

    async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
        return ValhallaRouteSummary(
            distance_km=Decimal("10"),
            duration_min=Decimal("10"),
            linestring_wkt="LINESTRING(-3.7 40.4, -3.6 40.5)",
            coordinates=[(40.4, -3.7), (40.5, -3.6)],
        )

    async def sources_to_targets(
        self, s: list[GeoPoint], t: list[GeoPoint]
    ) -> list[ValhallaMatrixEntry]:
        return []

    async def route_with_fuel_stop(
        self, o: GeoPoint, st: GeoPoint, d: GeoPoint
    ) -> ValhallaRouteSummary:
        return await self.base_route([o, d])


def test_parse_mobile_lines_spec_and_errors() -> None:
    """Parsea formatos habituales y rechaza entradas inválidas."""
    assert parse_mobile_lines_spec("") == []
    assert parse_mobile_lines_spec("0") == []
    reqs = parse_mobile_lines_spec("50,100GB,ilimitado")
    assert [r.min_gb for r in reqs] == [50, 100, 1000]
    with pytest.raises(TelcoError):
        parse_mobile_lines_spec("abc")
    with pytest.raises(TelcoError):
        parse_mobile_lines_spec(",".join(["20"] * 11))


def test_server_telco_catalog_etag_vps_cache_and_sqlite_v4(tmp_path: Path) -> None:
    """GET /v1/telco/catalog soporta ETag/304, caché SQLite v4 y fallback offline."""
    repo = InMemoryServerRepository()
    api_app = create_app(
        repo=repo,
        valhalla=_DummyValhalla(),
        geocoder=GeocoderService(repo),
        cache_ttl_seconds=30.0,
    )
    with TestClient(api_app) as client:
        r_health = client.get("/v1/health")
        assert r_health.status_code == 200
        assert r_health.json()["telco_offers_count"] >= 40

        r_cat = client.get("/v1/telco/catalog")
        assert r_cat.status_code == 200
        body = r_cat.json()
        assert body["catalog_source"] == "curated_fallback"
        assert body["offer_count"] == len(body["offers"]) >= 40
        etag = r_cat.headers["ETag"]
        assert client.get("/v1/telco/catalog", headers={"If-None-Match": etag}).status_code == 304

        def _transport(request: httpx.Request) -> httpx.Response:
            resp = client.request(request.method, request.url.path)
            clean_headers = {
                k: v
                for k, v in resp.headers.items()
                if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            }
            return httpx.Response(resp.status_code, content=resp.content, headers=clean_headers)

        db = LocalDatabase(tmp_path / "telco_v4.db")
        vps = VpsClient(
            "http://vps.local",
            http_client=httpx.Client(transport=httpx.MockTransport(_transport)),
        )
        out = run_telco_optimization(
            min_fiber_mbps=600,
            mobile_lines=parse_mobile_lines_spec("50,100"),
            current_monthly_eur=Decimal("68.00"),
            db=db,
            vps_client=vps,
        )
        assert out.source.startswith("vps:/v1/telco/catalog")
        assert out.annual_savings_eur > Decimal("0.00")
        history = db.list_telco_optimizations()
        assert len(history) == 1

        # Offline usa caché SQLite recién poblada (vps_lkg)
        out_offline = run_telco_optimization(
            min_fiber_mbps=600,
            mobile_lines=parse_mobile_lines_spec("50"),
            offline=True,
            db=db,
        )
        assert out_offline.catalog_source == "vps_lkg"
        assert out_offline.source.startswith("sqlite:telco:")

    # Migración idempotente v3 -> v4
    v3_path = tmp_path / "legacy_v3.db"
    with sqlite3.connect(v3_path) as conn:
        conn.executescript(
            """
            CREATE TABLE cache_catalogs (
                kind TEXT PRIMARY KEY,
                snapshot_id TEXT NOT NULL,
                catalog_source TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            PRAGMA user_version = 3;
            """
        )
    migrated = LocalDatabase(v3_path)
    assert migrated.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert "telco_optimizations" in migrated.list_tables()


def test_cli_telco_demo_manual_and_validation_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta telco soporta --demo, tabla Rich, flags manuales, --json y errores código 2."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "telco_cli.db"))
    runner = CliRunner(env={"COLUMNS": "140"})

    res_human = runner.invoke(app, ["telco", "--demo"])
    assert res_human.exit_code == 0, res_human.output
    assert "Resumen Telco" in res_human.stdout
    assert "Def. €/año" in res_human.stdout

    res_json = runner.invoke(app, ["telco", "--demo", "--json"])
    assert res_json.exit_code == 0, res_json.stderr
    assert res_json.stderr == ""
    assert_no_pii(res_json.stdout, context="telco demo json")
    model = TelcoOptimizationOutput.model_validate_json(res_json.stdout)
    assert model.catalog_source == "demo"
    assert model.annual_savings_eur > Decimal("0.00")

    res_manual = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,100",
            "--fijo",
            "--sin-permanencia",
            "--incluir-promos",
            "--actual",
            "68,50",
            "--top",
            "3",
            "--offline",
            "--json",
        ],
    )
    assert res_manual.exit_code == 0, res_manual.stderr
    parsed = json.loads(res_manual.stdout)
    assert len(parsed["top_combinations"]) <= 3
    assert parsed["best_overall"]["max_permanence_months"] == 0

    assert runner.invoke(app, ["telco", "--actual", "0", "--json"]).exit_code == 2
    assert runner.invoke(app, ["telco", "--actual", "no-es-numero", "--json"]).exit_code == 2
    assert runner.invoke(app, ["telco", "--top", "0", "--json"]).exit_code == 2
    assert runner.invoke(app, ["telco", "--moviles", "bad", "--json"]).exit_code == 2


def test_telco_service_vps_unavailable_uses_sqlite_cache_and_warnings(tmp_path: Path) -> None:
    """Si el VPS falla tras haber cacheado catálogo, degrada a sqlite:telco con aviso."""
    db = LocalDatabase(tmp_path / "telco_fb.db")

    # Poblamos caché y luego simulamos caída de red en VPS
    repo = InMemoryServerRepository()
    api_app = create_app(repo=repo, valhalla=_DummyValhalla(), geocoder=GeocoderService(repo))
    with TestClient(api_app) as client:

        def _ok_tr(request: httpx.Request) -> httpx.Response:
            resp = client.request(request.method, request.url.path)
            clean_h = {
                k: v
                for k, v in resp.headers.items()
                if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            }
            return httpx.Response(resp.status_code, content=resp.content, headers=clean_h)

        ok_vps = VpsClient(
            "http://vps.local",
            http_client=httpx.Client(transport=httpx.MockTransport(_ok_tr)),
        )
        run_telco_optimization(
            min_fiber_mbps=600,
            mobile_lines=parse_mobile_lines_spec("50"),
            db=db,
            vps_client=ok_vps,
        )

    def _down_tr(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    bad_vps = VpsClient(
        "http://vps.local",
        http_client=httpx.Client(transport=httpx.MockTransport(_down_tr)),
    )
    degraded = run_telco_optimization(
        min_fiber_mbps=600,
        mobile_lines=parse_mobile_lines_spec("50"),
        db=db,
        vps_client=bad_vps,
    )
    assert degraded.degraded_mode is True
    assert degraded.catalog_source == "vps_lkg"
    assert degraded.source.startswith("sqlite:telco:")
    assert any("VPS no disponible" in w for w in degraded.warnings)

    with pytest.raises(TelcoError):
        run_telco_optimization(demo=True, top_n=0, db=db)
