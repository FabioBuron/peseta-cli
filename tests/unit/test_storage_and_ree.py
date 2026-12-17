"""Tests unitarios de SQLite local y cliente PVPC apidatos.ree.es con HTTP mockeado."""

import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from peseta_cli.clients.ree import ReePvpcClient, chunk_date_range_monthly
from peseta_cli.storage.db import LocalDatabase, hash_cups
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import HourlyPricePoint

pytestmark = pytest.mark.unit


def _build_ree_payload(
    start_day: date,
    end_day: date,
    eur_mwh: str = "125.00",
) -> dict[str, object]:
    values: list[dict[str, object]] = []
    cursor = start_day
    while cursor <= end_day:
        for local_dt in hours_in_local_day(cursor, MADRID_TZ):
            values.append(
                {
                    "value": float(eur_mwh),
                    "datetime": local_dt.isoformat(),
                }
            )
        cursor += timedelta(days=1)

    return {
        "data": {"type": "Precios mercados tiempo real", "id": "preciomercado"},
        "included": [
            {
                "type": "PVPC (€/MWh)",
                "id": "1001",
                "attributes": {"title": "PVPC (€/MWh)", "values": values},
            }
        ],
    }


def test_local_database_schema_and_cups_hash_privacy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inicializa tablas privadas/caché y garantiza que nunca se guarda CUPS en claro."""
    db_file = tmp_path / "peseta_test.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_file))

    db = LocalDatabase()
    assert db.db_path == db_file
    assert {
        "user_supplies",
        "hourly_consumption",
        "maximeter_peaks",
        "invoices_parsed",
        "cache_pvpc",
        "cache_cnmc_lkg",
    }.issubset(db.list_tables())

    raw_cups = "ES0021000000000101YY"
    supply_id = db.upsert_supply(
        cups=raw_cups,
        postal_code="28013",
        territory="PENINSULA_BALEARES",
        contracted_p1_kw=Decimal("4.6"),
        contracted_p2_kw=Decimal("4.6"),
        current_marketer="Test",
    )
    assert supply_id >= 1

    with sqlite3.connect(db_file) as conn:
        row = conn.execute("SELECT cups_hash, cups_masked FROM user_supplies").fetchone()
    assert row is not None
    assert row[0] == hash_cups(raw_cups)
    assert raw_cups not in row[0]
    assert raw_cups not in row[1]


def test_pvpc_cache_ttl_24h_past_vs_1h_today(tmp_path: Path) -> None:
    """Valida TTL de 24h para días pasados y 1h para el día en curso."""
    db = LocalDatabase(tmp_path / "ttl.db")
    now = datetime(2025, 2, 15, 12, 0, tzinfo=UTC)

    past_ts = datetime(2025, 2, 10, 10, 0, tzinfo=UTC)
    today_ts = datetime(2025, 2, 15, 9, 0, tzinfo=UTC)

    # Guardados hace 2 horas: pasado sigue vigente (<24h), hoy está expirado (>1h)
    fetched_2h_ago = now - timedelta(hours=2)
    db.upsert_pvpc_prices(
        8741,
        [
            HourlyPricePoint(ts_utc=past_ts, price_eur_kwh=Decimal("0.11")),
            HourlyPricePoint(ts_utc=today_ts, price_eur_kwh=Decimal("0.19")),
        ],
        fetched_at=fetched_2h_ago,
    )

    valid = db.get_cached_pvpc(8741, date(2025, 2, 10), date(2025, 2, 15), now_utc=now)
    assert [p.ts_utc for p in valid] == [past_ts]

    # Guardado pasado hace 25h también expira en get_cached_pvpc, pero sobrevive en stale
    db.upsert_pvpc_prices(
        8741,
        [HourlyPricePoint(ts_utc=past_ts, price_eur_kwh=Decimal("0.11"))],
        fetched_at=now - timedelta(hours=25),
    )
    assert db.get_cached_pvpc(8741, date(2025, 2, 10), date(2025, 2, 10), now_utc=now) == []
    stale, _ = db.get_stale_cached_pvpc(8741, date(2025, 2, 10), date(2025, 2, 10))
    assert len(stale) == 1


def test_ree_client_monthly_chunking_cache_hit_and_network_fallback(tmp_path: Path) -> None:
    """Trocea un rango de ~65 días en 3 meses, cachea en SQLite y degrada ante fallo HTTP."""
    chunks = chunk_date_range_monthly(date(2025, 1, 15), date(2025, 3, 20))
    assert chunks == [
        (date(2025, 1, 15), date(2025, 1, 31)),
        (date(2025, 2, 1), date(2025, 2, 28)),
        (date(2025, 3, 1), date(2025, 3, 20)),
    ]

    seen_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        start_s = request.url.params["start_date"][:10]
        end_s = request.url.params["end_date"][:10]
        seen_calls.append((start_s, end_s))
        payload = _build_ree_payload(date.fromisoformat(start_s), date.fromisoformat(end_s))
        return httpx.Response(200, json=payload)

    db = LocalDatabase(tmp_path / "ree.db")
    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    client = ReePvpcClient(db=db, http_client=mock_http)

    now = datetime(2025, 3, 25, 10, 0, tzinfo=UTC)
    res1 = client.fetch_pvpc(date(2025, 1, 15), date(2025, 3, 20), now_utc=now)
    assert len(seen_calls) == 3
    assert not res1.degraded_mode
    assert res1.source == "apidatos.ree.es"
    assert len(res1.prices) == (65 * 24)  # Ene 17d + Feb 28d + Mar 20d (sin DST aún)
    assert res1.prices[0].price_eur_kwh == Decimal("0.125")

    # Segunda llamada dentro del TTL -> 0 peticiones HTTP
    seen_calls.clear()
    res2 = client.fetch_pvpc(
        date(2025, 1, 15),
        date(2025, 3, 20),
        now_utc=now + timedelta(minutes=30),
    )
    assert seen_calls == []
    assert res2.source == "sqlite_cache"
    assert len(res2.prices) == len(res1.prices)

    # Error de red -> fallback limpio a caché stale si existe (>24h después)
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network down", request=request)

    failing_client = ReePvpcClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(failing_handler)),
    )
    res3 = failing_client.fetch_pvpc(
        date(2025, 1, 15),
        date(2025, 3, 20),
        now_utc=now + timedelta(hours=30),
    )
    assert res3.degraded_mode is True
    assert res3.source == "sqlite_stale_cache"
    assert len(res3.prices) == len(res1.prices)
    assert any("apidatos.ree.es" in w for w in res3.warnings)

    # Error de red sin caché previa -> lista vacía con degraded_mode=True sin lanzar excepción
    empty_db = LocalDatabase(tmp_path / "empty_ree.db")
    empty_client = ReePvpcClient(
        db=empty_db,
        http_client=httpx.Client(transport=httpx.MockTransport(failing_handler)),
    )
    res4 = empty_client.fetch_pvpc(date(2025, 1, 1), date(2025, 1, 5), now_utc=now)
    assert res4.degraded_mode is True
    assert res4.source == "unavailable"
    assert res4.prices == []
