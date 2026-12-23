"""Tests unitarios de la fundación v0.5.0: SQLite v7, perfil EV y recent_analyses."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from peseta_cli.services.profile import configure_profile, reset_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_core.privacy import PiiLeakError
from peseta_core.profile import PROFILE_FIELDS, ProfileValidationError, UserProfile

pytestmark = pytest.mark.unit


def _create_legacy_v6_db(db_path: Path) -> None:
    """Crea una BD idéntica al esquema v6 previo con datos persistidos."""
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
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                territorio TEXT,
                bono_social TEXT,
                carburante TEXT,
                consumo_l_100km TEXT,
                litros_repostaje TEXT,
                potencia_p1_kw TEXT,
                potencia_p2_kw TEXT,
                mcp_profile_policy TEXT NOT NULL DEFAULT 'ask',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE cache_catalogs (
                kind TEXT PRIMARY KEY,
                snapshot_id TEXT NOT NULL,
                catalog_source TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE telco_optimizations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                request_json TEXT NOT NULL,
                best_annual_eur TEXT NOT NULL,
                savings_annual_eur TEXT NOT NULL,
                strategy TEXT NOT NULL,
                catalog_source TEXT NOT NULL
            );
            CREATE TABLE cache_geocode (
                query_norm TEXT PRIMARY KEY,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                label TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE cache_routes (
                route_key TEXT PRIMARY KEY,
                dist_km TEXT NOT NULL,
                dur_min TEXT NOT NULL,
                polyline_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );
            INSERT INTO user_profile (
                id, territorio, bono_social, carburante, consumo_l_100km,
                litros_repostaje, potencia_p1_kw, potencia_p2_kw,
                mcp_profile_policy, updated_at
            ) VALUES (
                1, 'canarias', 'vulnerable', 'GOA+', '5.5',
                '45', '3.45', '3.45',
                'always', '2026-12-20T10:00:00+00:00'
            );
            INSERT INTO cache_catalogs (
                kind, snapshot_id, catalog_source, fetched_at, payload_json
            ) VALUES (
                'electricity', 'snap-v6', 'cnmc_live', '2026-12-20T10:00:00+00:00', '[]'
            );
            INSERT INTO cache_geocode (query_norm, lat, lon, label, fetched_at)
            VALUES ('palencia', 42.0096, -4.5288, 'Palencia', '2026-12-20T10:00:00+00:00');
            INSERT INTO cache_routes (route_key, dist_km, dur_min, polyline_json, fetched_at)
            VALUES (
                'pal-mad', '240.0', '145.0', '[[42.0,-4.5],[40.4,-3.7]]',
                '2026-12-20T10:00:00+00:00'
            );
            PRAGMA user_version = 6;
            """
        )


def test_empty_db_initializes_directly_to_v7_with_ev_columns_and_tables(tmp_path: Path) -> None:
    """Una BD nueva nace en versión 8 con cache_euribor, cache_ev_chargers y recent_analyses."""
    db_path = tmp_path / "fresh_v8.db"
    db = LocalDatabase(db_path)

    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert LocalDatabase.SCHEMA_VERSION == 11
    assert {"cache_euribor", "cache_ev_chargers", "recent_analyses", "user_profile"}.issubset(
        db.list_tables()
    )

    with db._connection() as conn:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()}
    assert {
        "bateria_kwh",
        "consumo_ev_kwh_100km",
        "potencia_max_dc_kw",
        "margen_llegada_pct",
    }.issubset(cols)
    assert len(PROFILE_FIELDS) == 19
    default_profile = UserProfile()
    assert default_profile.bateria_kwh is None
    assert default_profile.consumo_ev_kwh_100km is None
    assert default_profile.potencia_max_dc_kw is None
    assert default_profile.margen_llegada_pct == 15


def test_v6_snapshot_migrates_idempotently_to_v7_preserving_all_data(tmp_path: Path) -> None:
    """Migrar un snapshot v6 conserva perfil, catálogos, geocoding y rutas sin fallos."""
    db_path = tmp_path / "snapshot_v6.db"
    _create_legacy_v6_db(db_path)

    db = LocalDatabase(db_path)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert {"cache_euribor", "cache_ev_chargers", "recent_analyses"}.issubset(db.list_tables())

    snap = db.get_user_profile()
    assert snap.persisted is True
    assert snap.mcp_profile_policy == "always"
    assert snap.profile.territorio == "canarias"
    assert snap.profile.bono_social == "vulnerable"
    assert snap.profile.carburante == "GOA+"
    assert snap.profile.consumo_l_100km == Decimal("5.5")
    assert snap.profile.bateria_kwh is None
    assert snap.profile.margen_llegada_pct == 15
    assert snap.sources["territorio"] == "perfil"
    assert snap.sources["bateria_kwh"] == "fabrica"
    assert snap.sources["margen_llegada_pct"] == "fabrica"

    with db._connection() as conn:
        assert conn.execute("SELECT snapshot_id FROM cache_catalogs").fetchone()[0] == "snap-v6"
        assert conn.execute("SELECT label FROM cache_geocode").fetchone()[0] == "Palencia"
        assert conn.execute("SELECT route_key FROM cache_routes").fetchone()[0] == "pal-mad"

    # Reapertura idempotente tras guardar campos EV
    updated = configure_profile(
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("16.8"),
        potencia_max_dc_kw=Decimal("150"),
        margen_llegada_pct=20,
        db=db,
    )
    assert updated.profile.bateria_kwh == Decimal("60")
    assert updated.profile.margen_llegada_pct == 20
    assert updated.sources["bateria_kwh"] == "perfil"
    assert updated.sources["margen_llegada_pct"] == "perfil"

    reopened = LocalDatabase(db_path)
    assert reopened.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    reloaded = reopened.get_user_profile()
    assert reloaded.profile.territorio == "canarias"
    assert reloaded.profile.bateria_kwh == Decimal("60")
    assert reloaded.profile.consumo_ev_kwh_100km == Decimal("16.8")
    assert reloaded.profile.potencia_max_dc_kw == Decimal("150")
    assert reloaded.profile.margen_llegada_pct == 20
    assert reloaded.mcp_profile_policy == "always"


def test_ev_profile_validation_and_reset(tmp_path: Path) -> None:
    """Valida límites de campos EV y reset restaura los defaults de fábrica."""
    db = LocalDatabase(tmp_path / "ev_bounds.db")

    for bad_kwargs in (
        {"bateria_kwh": Decimal("0")},
        {"bateria_kwh": Decimal("251")},
        {"consumo_ev_kwh_100km": Decimal("0")},
        {"consumo_ev_kwh_100km": Decimal("61")},
        {"potencia_max_dc_kw": Decimal("0")},
        {"potencia_max_dc_kw": Decimal("501")},
        {"margen_llegada_pct": 4},
        {"margen_llegada_pct": 51},
    ):
        with pytest.raises(ProfileValidationError):
            configure_profile(db=db, **bad_kwargs)  # type: ignore[arg-type]

    configure_profile(
        bateria_kwh=Decimal("77"),
        consumo_ev_kwh_100km=Decimal("18.5"),
        potencia_max_dc_kw=Decimal("175"),
        margen_llegada_pct=18,
        db=db,
    )
    reset_snap = reset_profile(db=db)
    assert reset_snap.persisted is False
    assert reset_snap.profile.bateria_kwh is None
    assert reset_snap.profile.margen_llegada_pct == 15
    assert all(src == "fabrica" for src in reset_snap.sources.values())


def test_ev_chargers_cache_ttl_stale_corruption_and_pruning(tmp_path: Path) -> None:
    """cache_ev_chargers compacta JSON, respeta TTL, descarta corrupción y limita a 50 filas."""
    db = LocalDatabase(tmp_path / "ev_cache.db")
    base_now = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)

    payload = json.dumps([{"id": "chg-1", "kw": 150}], indent=4)
    db.save_ev_chargers_cache(
        "corridor:mad-val", source="reve_live", payload_json=payload, fetched_at=base_now
    )

    fresh = db.get_cached_ev_chargers(
        "corridor:mad-val", now_utc=base_now + timedelta(hours=2), ttl_hours=24
    )
    assert fresh is not None
    src, ts, raw = fresh
    assert src == "reve_live"
    assert ts == base_now
    assert raw == '[{"id":"chg-1","kw":150}]'

    assert (
        db.get_cached_ev_chargers(
            "corridor:mad-val", now_utc=base_now + timedelta(hours=25), ttl_hours=24
        )
        is None
    )
    stale = db.get_stale_ev_chargers_cache("corridor:mad-val")
    assert stale is not None and stale[0] == "reve_live"

    # Corrupt payload gets evicted cleanly
    with db._connection() as conn:
        conn.execute(
            "INSERT INTO cache_ev_chargers (cache_key, source, fetched_at, payload_json) "
            "VALUES (?, ?, ?, ?)",
            ("corrupt-key", "overpass_live", base_now.isoformat(), "{bad-json"),
        )
    assert db.get_cached_ev_chargers("corrupt-key", now_utc=base_now) is None
    assert db.get_stale_ev_chargers_cache("corrupt-key") is None

    # Invalid fetched_at gets evicted cleanly
    with db._connection() as conn:
        conn.execute(
            "INSERT INTO cache_ev_chargers (cache_key, source, fetched_at, payload_json) "
            "VALUES (?, ?, ?, ?)",
            ("bad-ts-key", "overpass_live", "not-a-date", "[]"),
        )
    assert db.get_cached_ev_chargers("bad-ts-key", now_utc=base_now) is None

    # Row cap of 20 enforced
    for i in range(30):
        db.save_ev_chargers_cache(
            f"k-{i:02d}",
            source="overpass_live",
            payload_json="[]",
            fetched_at=base_now + timedelta(minutes=i),
        )
    with db._connection() as conn:
        count = int(conn.execute("SELECT COUNT(*) FROM cache_ev_chargers").fetchone()[0])
    assert count == 20

    # compact_caches prunes expired rows
    removed = db.compact_caches(now_utc=base_now + timedelta(days=10))
    assert removed["cache_ev_chargers"] == 20


def test_recent_analyses_keeps_latest_per_vertical_blocks_pii_and_stays_tiny(
    tmp_path: Path,
) -> None:
    """recent_analyses guarda solo 1 fila/vertical, bloquea PII y mantiene peseta.db < 256 KB."""
    db_path = tmp_path / "peseta.db"
    db = LocalDatabase(db_path)
    t1 = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="Vertical inválido"):
        db.save_recent_analysis(
            "cripto",
            source="manual",
            degraded_mode=False,
            estimated_annual_savings_eur=Decimal("100.00"),
            summary_label="Test",
            payload_json="{}",
        )

    for bad_field in (
        {"source": "dni 12345678Z"},
        {"summary_label": "cliente ES9121000418450200051332"},
        {"payload_json": json.dumps({"cups": "ES0021000000000001RK"})},
        {"payload_json": json.dumps({"email": "usuario@ejemplo.es"})},
    ):
        with pytest.raises(PiiLeakError):
            db.save_recent_analysis(
                "luz",
                source=str(bad_field.get("source", "cnmc_live")),
                degraded_mode=False,
                estimated_annual_savings_eur=Decimal("50.00"),
                summary_label=str(bad_field.get("summary_label", "Tarifa")),
                payload_json=str(bad_field.get("payload_json", "{}")),
            )
    assert db.get_recent_analyses() == {}

    # Save twice for luz -> keeps only latest
    db.save_recent_analysis(
        "luz",
        source="cnmc_live",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("120.50"),
        summary_label="Vieja",
        payload_json='{"best": "A"}',
        executed_at=t1,
    )
    for vertical, savings in (
        ("luz", Decimal("185.20")),
        ("gas", Decimal("210.00")),
        ("ruta", Decimal("4.35")),
        ("telco", Decimal("360.00")),
        ("seguros", Decimal("95.00")),
    ):
        db.save_recent_analysis(
            vertical,
            source="local",
            degraded_mode=False,
            estimated_annual_savings_eur=savings,
            summary_label=f"Resumen {vertical}",
            payload_json=json.dumps({"vertical": vertical, "savings": str(savings)}, indent=2),
            executed_at=t2,
        )

    recent = db.get_recent_analyses()
    assert set(recent) == {"luz", "gas", "ruta", "telco", "seguros"}
    assert recent["luz"]["estimated_annual_savings_eur"] == Decimal("185.20")
    assert recent["luz"]["summary_label"] == "Resumen luz"
    assert recent["luz"]["executed_at"] == t2
    assert recent["luz"]["degraded_mode"] is False
    assert db_path.stat().st_size < 256 * 1024

    db.clear_recent_analyses()
    assert db.get_recent_analyses() == {}
