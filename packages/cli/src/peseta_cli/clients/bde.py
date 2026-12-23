"""Cliente oficial Banco de España para Euríbor 12M (`ti_1_7.csv`, serie `D_DNBAF172`)."""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING

from peseta_cli import __version__
from peseta_core.mortgage.models import EuriborSnapshot

if TYPE_CHECKING:
    import httpx

    from peseta_cli.storage.db import LocalDatabase

BDE_EURIBOR_CSV_URL = "https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv"
BDE_EURIBOR_12M_SERIES = "D_DNBAF172"
_DEFAULT_TTL_HOURS = 24

# Referencia verificada en vivo contra ti_1_7.csv el 2026-12-23
CURATED_EURIBOR_12M_PCT = Decimal("3.314")
CURATED_EURIBOR_REFERENCE_PERIOD = "2026-11"
CURATED_EURIBOR_LATEST_DAILY_PCT = Decimal("3.368")
CURATED_EURIBOR_LATEST_DAILY_DATE = date(2026, 12, 21)
CURATED_EURIBOR_VERIFIED_AT = date(2026, 12, 23)

_SPANISH_MONTHS: dict[str, int] = {
    "ENE": 1,
    "FEB": 2,
    "MAR": 3,
    "ABR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AGO": 8,
    "SEP": 9,
    "SET": 9,
    "OCT": 10,
    "NOV": 11,
    "DIC": 12,
}


def _user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


def _parse_bde_date(raw: str) -> date | None:
    parts = raw.strip().upper().split()
    if len(parts) != 3:
        return None
    day_s, month_s, year_s = parts
    month = _SPANISH_MONTHS.get(month_s[:3])
    if month is None:
        return None
    try:
        return date(int(year_s), month, int(day_s))
    except ValueError:
        return None


def parse_bde_euribor_csv(
    raw_bytes: bytes,
    *,
    series_code: str = BDE_EURIBOR_12M_SERIES,
    source_url: str = BDE_EURIBOR_CSV_URL,
    verified_at: date | None = None,
) -> EuriborSnapshot:
    """Extrae la media mensual del último mes completo y el último dato diario de `ti_1_7.csv`."""
    text = raw_bytes.decode("latin-1", errors="replace")
    reader = csv.reader(io.StringIO(text))
    col_idx: int | None = None
    monthly_values: dict[tuple[int, int], list[Decimal]] = {}
    latest_daily: tuple[date, Decimal] | None = None

    for row in reader:
        if not row:
            continue
        first_cell = row[0].strip()
        if col_idx is None:
            if series_code in row:
                col_idx = row.index(series_code)
            continue
        if len(row) <= col_idx:
            continue
        dt = _parse_bde_date(first_cell)
        if dt is None:
            continue
        raw_val = row[col_idx].strip()
        if not raw_val or raw_val == "_":
            continue
        try:
            val = Decimal(raw_val.replace(",", "."))
        except InvalidOperation:
            continue
        if val < Decimal("0") or val > Decimal("25"):
            continue
        monthly_values.setdefault((dt.year, dt.month), []).append(val)
        if latest_daily is None or dt >= latest_daily[0]:
            latest_daily = (dt, val)

    if not monthly_values or latest_daily is None:
        raise ValueError(f"No se encontraron datos válidos para la serie {series_code} en BdE.")

    sorted_months = sorted(monthly_values)
    chosen_ym = sorted_months[-1]
    # Si el último mes aún está en curso (último día < 26) y existe mes previo completo, usar previo
    if len(sorted_months) >= 2 and latest_daily[0].day < 26:
        chosen_ym = sorted_months[-2]

    vals = monthly_values[chosen_ym]
    avg_pct = (sum(vals, Decimal("0")) / Decimal(len(vals))).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )
    return EuriborSnapshot(
        rate_pct=avg_pct,
        reference_period=f"{chosen_ym[0]:04d}-{chosen_ym[1]:02d}",
        latest_daily_pct=latest_daily[1].quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
        latest_daily_date=latest_daily[0],
        source="bde_live",
        verified_at=verified_at or datetime.now(UTC).date(),
        source_url=source_url,
    )


def curated_euribor_snapshot() -> EuriborSnapshot:
    """Devuelve el snapshot oficial verificado de respaldo (offline / caída de BdE)."""
    return EuriborSnapshot(
        rate_pct=CURATED_EURIBOR_12M_PCT,
        reference_period=CURATED_EURIBOR_REFERENCE_PERIOD,
        latest_daily_pct=CURATED_EURIBOR_LATEST_DAILY_PCT,
        latest_daily_date=CURATED_EURIBOR_LATEST_DAILY_DATE,
        source="bde_curated",
        verified_at=CURATED_EURIBOR_VERIFIED_AT,
        source_url=BDE_EURIBOR_CSV_URL,
    )


class BdeEuriborClient:
    """Cliente local-first de Euríbor 12M con caché SQLite 24 h y fallback curado verificado."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        csv_url: str = BDE_EURIBOR_CSV_URL,
        ttl_hours: int = _DEFAULT_TTL_HOURS,
    ) -> None:
        self._db = db
        self._http_client = http_client
        self._csv_url = csv_url
        self._ttl_hours = ttl_hours

    def fetch_euribor_12m(
        self,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> tuple[EuriborSnapshot, datetime | None, bool, list[str]]:
        """Devuelve `(snapshot, fetched_at, degraded_mode, warnings)`."""
        import httpx

        now_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
        if self._db is not None:
            fresh = self._db.get_cached_euribor(
                BDE_EURIBOR_12M_SERIES,
                now_utc=now_dt,
                ttl_hours=self._ttl_hours,
            )
            if fresh is not None:
                snap, fetched_at = fresh
                return snap, fetched_at, False, []

        if offline:
            if self._db is not None:
                stale = self._db.get_stale_euribor_cache(BDE_EURIBOR_12M_SERIES)
                if stale is not None:
                    snap, fetched_at = stale
                    return (
                        snap.model_copy(update={"source": "bde_live:stale_cache"}),
                        fetched_at,
                        True,
                        [
                            "Modo --offline: usando Euríbor 12M en caché local caducada "
                            f"({snap.reference_period})."
                        ],
                    )
            cur = curated_euribor_snapshot()
            return (
                cur,
                datetime.combine(cur.verified_at, datetime.min.time(), tzinfo=UTC),
                True,
                [
                    f"Modo --offline: usando referencia Euríbor 12M verificada "
                    f"({cur.rate_pct:.3f} %, {cur.reference_period})."
                ],
            )

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=10.0, follow_redirects=True)
        try:
            resp = client.get(self._csv_url, headers={"User-Agent": _user_agent()})
            resp.raise_for_status()
            snap = parse_bde_euribor_csv(
                resp.content,
                source_url=self._csv_url,
                verified_at=now_dt.date(),
            )
            if self._db is not None:
                import logging
                import sqlite3

                try:
                    self._db.save_euribor_cache(BDE_EURIBOR_12M_SERIES, snap, fetched_at=now_dt)
                except sqlite3.Error as db_exc:
                    logging.getLogger("peseta_cli.clients.bde").warning(
                        "No se pudo guardar Euríbor 12M en caché SQLite: %s", db_exc
                    )
            return snap, now_dt, False, []
        except (httpx.HTTPError, ValueError) as exc:
            if self._db is not None:
                stale = self._db.get_stale_euribor_cache(BDE_EURIBOR_12M_SERIES)
                if stale is not None:
                    snap, fetched_at = stale
                    return (
                        snap.model_copy(update={"source": "bde_live:stale_cache"}),
                        fetched_at,
                        True,
                        [
                            f"Banco de España no disponible ({exc}); usando caché local "
                            f"caducada de Euríbor 12M ({snap.reference_period})."
                        ],
                    )
            cur = curated_euribor_snapshot()
            return (
                cur,
                datetime.combine(cur.verified_at, datetime.min.time(), tzinfo=UTC),
                True,
                [
                    f"Banco de España no disponible ({exc}); usando referencia verificada "
                    f"({cur.rate_pct:.3f} %, {cur.reference_period})."
                ],
            )
        finally:
            if owns_client:
                client.close()


__all__ = [
    "BDE_EURIBOR_12M_SERIES",
    "BDE_EURIBOR_CSV_URL",
    "CURATED_EURIBOR_12M_PCT",
    "CURATED_EURIBOR_LATEST_DAILY_DATE",
    "CURATED_EURIBOR_LATEST_DAILY_PCT",
    "CURATED_EURIBOR_REFERENCE_PERIOD",
    "CURATED_EURIBOR_VERIFIED_AT",
    "BdeEuriborClient",
    "curated_euribor_snapshot",
    "parse_bde_euribor_csv",
]
