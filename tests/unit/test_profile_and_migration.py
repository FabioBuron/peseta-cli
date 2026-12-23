"""Tests unitarios de UserProfile, migración SQLite v1->v2 y precedencia de perfil."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.vps import VpsClient
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.storage.db import LocalDatabase
from peseta_core.fuel import FuelRouteOptimizationResult, FuelRouteRequest, GeoPoint
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import (
    ProfileSnapshot,
    profile_bono_social_params,
    profile_fuel_to_core,
    profile_territory_to_fiscal,
)

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
DATADIS_HOURLY_PATH = (
    ROOT_DIR / "tests" / "fixtures" / "datadis" / "sample_hourly_normal_and_dst.csv"
)


def _create_legacy_v1_db(db_path: Path) -> None:
    """Crea manualmente una BD idéntica a v0.2.0 con PRAGMA user_version = 1 y datos previos."""
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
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
            );
            CREATE TABLE hourly_consumption (
                supply_id INTEGER NOT NULL REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                ts_utc TEXT NOT NULL,
                kwh TEXT NOT NULL,
                period TEXT NOT NULL,
                source TEXT NOT NULL,
                PRIMARY KEY (supply_id, ts_utc)
            );
            CREATE TABLE maximeter_peaks (
                supply_id INTEGER NOT NULL REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                ts_utc TEXT NOT NULL,
                peak_kw TEXT NOT NULL,
                period TEXT NOT NULL,
                PRIMARY KEY (supply_id, ts_utc)
            );
            CREATE TABLE invoices_parsed (
                invoice_id INTEGER PRIMARY KEY AUTOINCREMENT,
                supply_id INTEGER NOT NULL REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                ini_date TEXT NOT NULL,
                fin_date TEXT NOT NULL,
                total_eur TEXT NOT NULL,
                source_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE cache_pvpc (
                geo_id INTEGER NOT NULL,
                ts_utc TEXT NOT NULL,
                price_eur_kwh TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (geo_id, ts_utc)
            );
            CREATE TABLE cache_cnmc_lkg (
                snapshot_id TEXT PRIMARY KEY,
                fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE cache_miteco (
                cache_key TEXT PRIMARY KEY,
                fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE policy_audits (
                policy_id INTEGER PRIMARY KEY AUTOINCREMENT,
                line_of_business TEXT NOT NULL,
                insurer TEXT NOT NULL,
                annual_premium_eur TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                cancellation_deadline TEXT NOT NULL,
                audit_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO user_supplies (
                cups_hash, cups_masked, postal_code, territory,
                contracted_p1_kw, contracted_p2_kw, current_marketer, created_at
            ) VALUES (
                'hash-v1', 'ES00...1234', '28013', 'PENINSULA_BALEARES',
                '4.6', '4.6', 'Demo', '2026-12-01T00:00:00+00:00'
            );
            PRAGMA user_version = 1;
            """
        )


def test_sqlite_migration_v1_to_v2_is_idempotent_and_preserves_data(tmp_path: Path) -> None:
    """Migra una BD v1 existente hasta SCHEMA_VERSION sin perder datos previos."""
    db_file = tmp_path / "legacy_v1.db"
    _create_legacy_v1_db(db_file)

    db = LocalDatabase(db_file)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert {"user_profile", "cache_catalogs", "telco_optimizations"}.issubset(db.list_tables())

    with db._connection() as conn:
        row = conn.execute(
            "SELECT cups_masked, postal_code FROM user_supplies WHERE cups_hash = 'hash-v1'"
        ).fetchone()
        assert row is not None
        assert str(row["cups_masked"]) == "ES00...1234"
        assert str(row["postal_code"]) == "28013"

    # Guarda perfil y vuelve a inicializar para probar idempotencia.
    saved = db.upsert_user_profile({"territorio": "canarias", "carburante": "GOA+"})
    assert saved.persisted is True
    assert saved.sources["territorio"] == "perfil"
    assert saved.sources["carburante"] == "perfil"
    assert saved.sources["litros_repostaje"] == "fabrica"

    db_reopened = LocalDatabase(db_file)
    assert db_reopened.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    reloaded = db_reopened.get_user_profile()
    assert reloaded.profile.territorio == "canarias"
    assert reloaded.profile.carburante == "GOA+"
    assert reloaded.profile.litros_repostaje == Decimal("40")


def test_cli_perfil_show_configure_reset_and_strict_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta perfil mostrar/configurar/reset funciona con --json y valida sin tracebacks."""
    db_path = tmp_path / "profile_cli.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    runner = CliRunner()

    # 1. Estado inicial (sin crear aún peseta.db en disco si solo se lee)
    res_init = runner.invoke(app, ["perfil", "mostrar", "--json"])
    assert res_init.exit_code == 0, res_init.output
    assert_no_pii(res_init.stdout, context="perfil init json")
    snap_init = ProfileSnapshot.model_validate_json(res_init.stdout)
    assert snap_init.persisted is False
    assert snap_init.profile.territorio == "peninsula"
    assert all(src == "fabrica" for src in snap_init.sources.values())
    assert not db_path.exists()

    # 2. Configuración parcial
    res_cfg = runner.invoke(
        app,
        [
            "perfil",
            "configurar",
            "--territorio",
            "Canarias",
            "--bono-social",
            "vulnerable",
            "--carburante",
            "GOA+",
            "--consumo",
            "5.8",
            "--litros",
            "50",
            "--potencia-p1",
            "3.45",
            "--potencia-p2",
            "3.45",
            "--json",
        ],
    )
    assert res_cfg.exit_code == 0, res_cfg.output
    snap_cfg = ProfileSnapshot.model_validate_json(res_cfg.stdout)
    assert snap_cfg.persisted is True
    assert snap_cfg.profile.territorio == "canarias"
    assert snap_cfg.profile.bono_social == "vulnerable"
    assert snap_cfg.profile.carburante == "GOA+"
    assert snap_cfg.profile.consumo_l_100km == Decimal("5.8")
    assert snap_cfg.profile.litros_repostaje == Decimal("50")
    assert snap_cfg.profile.potencia_p1_kw == Decimal("3.45")
    for configured_field in (
        "territorio",
        "bono_social",
        "carburante",
        "consumo_l_100km",
        "litros_repostaje",
        "potencia_p1_kw",
        "potencia_p2_kw",
    ):
        assert snap_cfg.sources[configured_field] == "perfil"
    for ev_field in (
        "bateria_kwh",
        "consumo_ev_kwh_100km",
        "potencia_max_dc_kw",
        "margen_llegada_pct",
    ):
        assert snap_cfg.sources[ev_field] == "fabrica"

    # 3. peseta perfil (sin subcomando) renderiza vista humana
    res_human = runner.invoke(app, ["perfil"])
    assert res_human.exit_code == 0, res_human.output
    assert "canarias" in res_human.stdout
    assert "GOA+" in res_human.stdout

    # 4. Errores de validación -> exit code 2 sin traceback
    invalid_cases = [
        ["perfil", "configurar"],
        ["perfil", "configurar", "--territorio", "andorra"],
        ["perfil", "configurar", "--bono-social", "vip"],
        ["perfil", "configurar", "--carburante", "keroseno"],
        ["perfil", "configurar", "--consumo", "0"],
        ["perfil", "configurar", "--consumo", "45"],
        ["perfil", "configurar", "--litros", "-5"],
        ["perfil", "configurar", "--potencia-p1", "20"],
    ]
    for args in invalid_cases:
        err_res = runner.invoke(app, args)
        assert err_res.exit_code == 2, f"Esperado código 2 en {args}: {err_res.output}"
        assert "Traceback" not in err_res.output

    # 5. Reset vuelve a valores de fábrica
    res_reset = runner.invoke(app, ["perfil", "reset", "--json"])
    assert res_reset.exit_code == 0, res_reset.output
    snap_reset = ProfileSnapshot.model_validate_json(res_reset.stdout)
    assert snap_reset.persisted is False
    assert snap_reset.profile.territorio == "peninsula"
    assert snap_reset.profile.carburante == "G95E5"


def test_profile_cascade_precedence_cli_over_profile_over_factory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Precedencia estricta: flag CLI > perfil SQLite > default de fábrica en luz, gas y ruta."""
    db = LocalDatabase(tmp_path / "cascade.db")
    db.upsert_user_profile(
        {
            "territorio": "canarias",
            "bono_social": "vulnerable",
            "carburante": "GOA+",
            "consumo_l_100km": Decimal("5.4"),
            "litros_repostaje": Decimal("52"),
            "potencia_p1_kw": Decimal("3.45"),
            "potencia_p2_kw": Decimal("3.45"),
        }
    )
    monkeypatch.setenv("PESETA_DB_PATH", str(db.db_path))

    # 1. Electricidad con Datadis CSV: aplica territorio Canarias, bono social y P1/P2 del perfil
    elec_from_profile = run_electricity_simulation(
        datadis_hourly_path=DATADIS_HOURLY_PATH,
        offline=True,
        db=db,
    )
    assert elec_from_profile.output.territory == "CANARIAS"
    assert elec_from_profile.output.report.power_recommendation.current_p1_kw == Decimal("3.45")
    assert elec_from_profile.output.best_simulation is not None
    # RD 897/2017: en modo offline solo hay mercado libre; el descuento aplica solo en PVPC
    assert elec_from_profile.output.best_simulation.bono_social_discount_eur == Decimal("0.00")
    assert any(
        "exclusivamente a la tarifa regulada PVPC" in w for w in elec_from_profile.output.warnings
    )

    # Con override explícito de CLI gana sobre el perfil
    elec_from_cli = run_electricity_simulation(
        datadis_hourly_path=DATADIS_HOURLY_PATH,
        power_p1_kw=Decimal("5.75"),
        power_p2_kw=Decimal("5.75"),
        postal_code="28013",
        bono_social="ninguno",
        offline=True,
        db=db,
    )
    assert elec_from_cli.output.territory == "PENINSULA_BALEARES"
    assert elec_from_cli.output.report.power_recommendation.current_p1_kw == Decimal("5.75")
    assert elec_from_cli.output.best_simulation is not None
    assert elec_from_cli.output.best_simulation.bono_social_discount_eur == Decimal("0.00")

    # 2. Gas Natural: territorio del perfil vs CP explícito CLI
    gas_profile = run_gas_simulation(kwh=Decimal("450"), days=60, db=db)
    assert gas_profile.output.territory == "CANARIAS"
    gas_cli = run_gas_simulation(kwh=Decimal("450"), days=60, postal_code="51001", db=db)
    assert gas_cli.output.territory == "CEUTA"

    # 3. Carburantes: captura payload enviado al VPS mockeado
    captured_requests: list[FuelRouteRequest] = []

    def vps_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/fuel/optimize-route":
            req_model = FuelRouteRequest.model_validate_json(request.content)
            captured_requests.append(req_model)
            result = FuelRouteOptimizationResult(
                origin=GeoPoint(lat=41.99, lon=-4.54, label="Palencia"),
                destination=GeoPoint(lat=40.41, lon=-3.70, label="Madrid"),
                fuel_type=req_model.fuel_type,
                base_distance_km=Decimal("240.0"),
                base_duration_min=Decimal("150.0"),
                liters_to_refuel=req_model.liters_to_refuel,
                consumption_l_per_100km=req_model.consumption_l_per_100km,
                corridor_avg_price_eur_l=Decimal("1.500"),
                candidate_count=0,
                data_freshness=datetime(2026, 12, 18, tzinfo=UTC),
                source="postgis+valhalla",
            )
            return httpx.Response(200, content=result.model_dump_json())
        return httpx.Response(404)

    vps = VpsClient(
        "http://vps.mock",
        http_client=httpx.Client(transport=httpx.MockTransport(vps_handler)),
    )

    run_fuel_optimization(origin="Palencia", destination="Madrid", db=db, vps_client=vps)
    run_fuel_optimization(
        origin="Palencia",
        destination="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("30"),
        consumption_l_per_100km=Decimal("7.2"),
        db=db,
        vps_client=vps,
    )
    assert len(captured_requests) == 2
    # Llamada 1: del perfil (GOA+ -> GOA_PLUS, 52 L, 5.4 L/100km)
    assert captured_requests[0].fuel_type == "GOA_PLUS"
    assert captured_requests[0].liters_to_refuel == Decimal("52")
    assert captured_requests[0].consumption_l_per_100km == Decimal("5.4")
    # Llamada 2: del CLI explícito
    assert captured_requests[1].fuel_type == "G95E5"
    assert captured_requests[1].liters_to_refuel == Decimal("30")
    assert captured_requests[1].consumption_l_per_100km == Decimal("7.2")

    # Helpers de conversión pura de UserProfile
    assert profile_territory_to_fiscal("baleares") == "PENINSULA_BALEARES"
    assert profile_territory_to_fiscal("melilla") == "MELILLA"
    assert profile_bono_social_params("ninguno") == (False, Decimal("0.00"), False)
    assert profile_bono_social_params("vulnerable_severo") == (True, Decimal("0.40"), True)
    assert profile_fuel_to_core("G95E5") == "G95E5"
    assert profile_fuel_to_core("GOA+") == "GOA_PLUS"
