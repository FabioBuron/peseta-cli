"""Repositorio SQLite local para datos privados anonimizados y cachés públicas con TTL."""

import hashlib
import json
import logging
import os
import sqlite3
import time
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from peseta_core.electricity.calendar import (
    MADRID_TZ,
    classify_energy_period,
    classify_power_period,
    hours_in_local_day,
)
from peseta_core.electricity.simulator import (
    HourlyConsumptionPoint,
    HourlyPricePoint,
    MaximeterPeakPoint,
)
from peseta_core.fiscal.rules import Territory
from peseta_core.fuel import GeoPoint
from peseta_core.privacy import assert_no_pii
from peseta_core.privacy.validators import normalize_identifier
from peseta_core.profile import (
    PROFILE_FIELDS,
    McpProfilePolicy,
    ProfileFieldSource,
    ProfileSnapshot,
    ProfileValidationError,
    UserProfile,
    factory_profile_snapshot,
    normalize_mcp_profile_policy,
)

logger = logging.getLogger("peseta_cli.storage.db")

_MAX_GEOCODE_CACHE_ROWS = 200
_MAX_ROUTE_CACHE_ROWS = 100
_MAX_EV_CHARGER_CACHE_ROWS = 20
_MAX_STORED_POLYLINE_POINTS = 250
_PVPC_RETENTION_DAYS = 90
_MITECO_RETENTION_HOURS = 24
_MITECO_ALL_STATIONS_MAX_MINUTES = 60
_GEOCODE_RETENTION_DAYS = 30
_ROUTE_RETENTION_DAYS = 7
_EV_CHARGER_RETENTION_DAYS = 7
_VALID_ANALYSIS_VERTICALS = frozenset({"luz", "gas", "ruta", "telco", "seguros", "hipoteca"})


def _downsample_polyline(
    polyline: Sequence[tuple[float, float]],
    max_points: int = _MAX_STORED_POLYLINE_POINTS,
) -> list[tuple[float, float]]:
    """Reduce la polilínea preservando inicio y fin exactos para mantener SQLite compacto."""
    n = len(polyline)
    if n <= max_points:
        return list(polyline)
    last_idx = n - 1
    indices = [round(i * last_idx / (max_points - 1)) for i in range(max_points)]
    indices[0] = 0
    indices[-1] = last_idx
    return [polyline[idx] for idx in indices]


def compact_route_polyline(
    polyline: Sequence[tuple[float, float]],
    max_points: int = _MAX_STORED_POLYLINE_POINTS,
) -> list[tuple[float, float]]:
    """Normaliza la polilínea (<=250 pts, 5 dec) para paridad exacta frío/caché."""
    return [
        (round(lat, 5), round(lon, 5))
        for lat, lon in _downsample_polyline(polyline, max_points=max_points)
    ]


_ZLIB_PREFIX = b"Z1"


def _compact_json_str(raw: str) -> str:
    """Re-codifica JSON válido sin espacios extra para mantener SQLite compacto."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    return json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)


def _compress_cache_payload(payload_json: str) -> bytes:
    """Comprime JSON compacto con zlib (prefijo Z1) para mantener peseta.db < 1 MB."""
    compact = _compact_json_str(payload_json)
    return _ZLIB_PREFIX + zlib.compress(compact.encode("utf-8"), level=6)


def _decompress_cache_payload(raw: object) -> str | None:
    """Descomprime payloads Z1 o devuelve texto legado UTF-8; None si está corrupto."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        blob = bytes(raw)
        if blob.startswith(_ZLIB_PREFIX):
            try:
                return zlib.decompress(blob[len(_ZLIB_PREFIX) :]).decode("utf-8")
            except (zlib.error, UnicodeDecodeError):
                return None
        try:
            return blob.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return str(raw)


def resolve_db_path(explicit_path: Path | None = None) -> Path:
    """Resuelve la ruta de la base SQLite local creando el directorio si no existe."""
    if explicit_path is not None:
        target = explicit_path
    elif env_path := os.environ.get("PESETA_DB_PATH"):
        target = Path(env_path)
    else:
        xdg_base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
        target = xdg_base / "peseta" / "peseta.db"

    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def hash_cups(cups: str) -> str:
    """Calcula el hash SHA-256 del CUPS normalizado para evitar almacenar PII en claro."""
    normalized = normalize_identifier(cups)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def mask_cups(cups: str) -> str:
    """Enmascara un CUPS conservando solo prefijo y sufijo."""
    normalized = normalize_identifier(cups)
    if len(normalized) <= 8:
        return "***"
    return f"{normalized[:4]}...{normalized[-4:]}"


def _day_range_utc(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    """Convierte [start_date, end_date] en Europe/Madrid a límites exactos UTC inclusivos."""
    start_hours = hours_in_local_day(start_date, MADRID_TZ)
    end_hours = hours_in_local_day(end_date, MADRID_TZ)
    return start_hours[0].astimezone(UTC), end_hours[-1].astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CachedRouteEntry:
    """Entrada de caché `cache_routes` incluyendo metadatos opcionales de peajes."""

    dist_km: Decimal
    dur_min: Decimal
    polyline: list[tuple[float, float]]
    has_toll: bool | None = None
    toll_km: Decimal | None = None
    toll_roads: tuple[str, ...] = ()


def _is_corruption_error(exc: sqlite3.DatabaseError) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "not a database",
            "database disk image is malformed",
            "malformed",
            "file is encrypted",
            "corrupt",
        )
    )


def _is_readonly_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "readonly" in msg or "read-only" in msg


def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class LocalDatabase:
    """Almacenamiento SQLite local para suministros privados y cachés públicas."""

    SCHEMA_VERSION = 12
    FUEL_PRICE_HISTORY_RETENTION_DAYS = 30
    FUEL_PRICE_HISTORY_MAX_ROWS = 8000

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.recovery_warnings: list[str] = []
        self.read_only: bool = False
        self._init_schema()

    def _quarantine_corrupt_db(self, exc: sqlite3.DatabaseError) -> None:
        """Aparta un archivo SQLite dañado a `.corrupt.<timestamp>` y limpia sidecars WAL/SHM."""
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = self.db_path.with_name(f"{self.db_path.name}.corrupt.{ts}")
        counter = 1
        while backup.exists():
            backup = self.db_path.with_name(f"{self.db_path.name}.corrupt.{ts}.{counter}")
            counter += 1
        if self.db_path.exists():
            self.db_path.replace(backup)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{self.db_path}{suffix}")
            if sidecar.exists():
                sidecar.unlink(missing_ok=True)
        warn = (
            f"Base SQLite corrupta detectada ({exc}); apartada a '{backup.name}' "
            "y reconstruida limpiamente."
        )
        logger.warning(warn)
        self.recovery_warnings.append(warn)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        if not self.read_only:
            try:
                conn.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.OperationalError as exc:
                if _is_readonly_error(exc):
                    self.read_only = True
                else:
                    conn.close()
                    raise
        try:
            with conn:
                yield conn
        except sqlite3.OperationalError as exc:
            if _is_readonly_error(exc):
                self.read_only = True
                raise PermissionError(
                    f"La base SQLite local '{self.db_path.name}' es de solo lectura."
                ) from exc
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        """Aplica migraciones idempotentes hasta SCHEMA_VERSION con recuperación de corrupción."""
        for attempt in range(3):
            try:
                self._init_schema_once()
                return
            except PermissionError:
                self.read_only = True
                warn = (
                    f"Base SQLite '{self.db_path.name}' abierta en modo solo lectura; "
                    "no se persistirán nuevas cachés ni análisis."
                )
                logger.warning(warn)
                if warn not in self.recovery_warnings:
                    self.recovery_warnings.append(warn)
                return
            except sqlite3.OperationalError as exc:
                if _is_readonly_error(exc):
                    self.read_only = True
                    warn = (
                        f"Base SQLite '{self.db_path.name}' abierta en modo solo lectura; "
                        "no se persistirán nuevas cachés ni análisis."
                    )
                    logger.warning(warn)
                    if warn not in self.recovery_warnings:
                        self.recovery_warnings.append(warn)
                    return
                if _is_locked_error(exc) and attempt < 2:
                    time.sleep(0.15 * (attempt + 1))
                    continue
                if _is_corruption_error(exc) and attempt == 0:
                    self._quarantine_corrupt_db(exc)
                    continue
                raise
            except sqlite3.DatabaseError as exc:
                if _is_corruption_error(exc) and attempt == 0:
                    self._quarantine_corrupt_db(exc)
                    continue
                raise

    def _init_schema_once(self) -> None:
        """Ejecuta comprobación rápida y migraciones idempotentes sobre SQLite."""
        needs_compact = False
        with self._connection() as conn:
            check_row = conn.execute("PRAGMA quick_check(1)").fetchone()
            if check_row is not None and str(check_row[0]).lower() != "ok":
                raise sqlite3.DatabaseError(f"quick_check falló: {check_row[0]}")
            row = conn.execute("PRAGMA user_version").fetchone()
            current_version = int(row[0]) if row is not None else 0
            if current_version == 0:
                table_row = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%'"
                ).fetchone()
                if table_row is not None and int(table_row[0]) == 0:
                    conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
            if not self.read_only:
                conn.execute("PRAGMA journal_mode = WAL")
            if current_version >= self.SCHEMA_VERSION:
                return

            if current_version < 1:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS user_supplies (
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

                    CREATE TABLE IF NOT EXISTS hourly_consumption (
                        supply_id INTEGER NOT NULL
                            REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                        ts_utc TEXT NOT NULL,
                        kwh TEXT NOT NULL,
                        period TEXT NOT NULL,
                        source TEXT NOT NULL,
                        PRIMARY KEY (supply_id, ts_utc)
                    );

                    CREATE TABLE IF NOT EXISTS maximeter_peaks (
                        supply_id INTEGER NOT NULL
                            REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                        ts_utc TEXT NOT NULL,
                        peak_kw TEXT NOT NULL,
                        period TEXT NOT NULL,
                        PRIMARY KEY (supply_id, ts_utc)
                    );

                    CREATE TABLE IF NOT EXISTS invoices_parsed (
                        invoice_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        supply_id INTEGER NOT NULL
                            REFERENCES user_supplies(supply_id) ON DELETE CASCADE,
                        ini_date TEXT NOT NULL,
                        fin_date TEXT NOT NULL,
                        total_eur TEXT NOT NULL,
                        source_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS cache_pvpc (
                        geo_id INTEGER NOT NULL,
                        ts_utc TEXT NOT NULL,
                        price_eur_kwh TEXT NOT NULL,
                        fetched_at TEXT NOT NULL,
                        PRIMARY KEY (geo_id, ts_utc)
                    );

                    CREATE TABLE IF NOT EXISTS cache_cnmc_lkg (
                        snapshot_id TEXT PRIMARY KEY,
                        fetched_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        is_active INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS cache_miteco (
                        cache_key TEXT PRIMARY KEY,
                        fetched_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS policy_audits (
                        policy_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        line_of_business TEXT NOT NULL,
                        insurer TEXT NOT NULL,
                        annual_premium_eur TEXT NOT NULL,
                        expiry_date TEXT NOT NULL,
                        cancellation_deadline TEXT NOT NULL,
                        audit_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )

            if current_version < 2:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_profile (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        territorio TEXT,
                        bono_social TEXT,
                        carburante TEXT,
                        consumo_l_100km TEXT,
                        litros_repostaje TEXT,
                        potencia_p1_kw TEXT,
                        potencia_p2_kw TEXT,
                        updated_at TEXT NOT NULL
                    )
                    """
                )

            if current_version < 3:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cache_catalogs (
                        kind TEXT PRIMARY KEY,
                        snapshot_id TEXT NOT NULL,
                        catalog_source TEXT NOT NULL,
                        fetched_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    )
                    """
                )

            if current_version < 4:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS telco_optimizations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at TEXT NOT NULL,
                        request_json TEXT NOT NULL,
                        best_annual_eur TEXT NOT NULL,
                        savings_annual_eur TEXT NOT NULL,
                        strategy TEXT NOT NULL,
                        catalog_source TEXT NOT NULL
                    )
                    """
                )

            if current_version < 5:
                cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
                }
                if cols and "mcp_profile_policy" not in cols:
                    conn.execute(
                        "ALTER TABLE user_profile "
                        "ADD COLUMN mcp_profile_policy TEXT NOT NULL DEFAULT 'ask'"
                    )
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS cache_geocode (
                        query_norm TEXT PRIMARY KEY,
                        lat REAL NOT NULL,
                        lon REAL NOT NULL,
                        label TEXT NOT NULL,
                        fetched_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS cache_routes (
                        route_key TEXT PRIMARY KEY,
                        dist_km TEXT NOT NULL,
                        dur_min TEXT NOT NULL,
                        polyline_json TEXT NOT NULL,
                        fetched_at TEXT NOT NULL,
                        has_toll INTEGER,
                        toll_km TEXT,
                        toll_roads_json TEXT
                    );
                    """
                )

            if current_version < 6:
                existing_tables = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                now_utc = datetime.now(UTC)
                if "cache_cnmc_lkg" in existing_tables:
                    conn.execute("DELETE FROM cache_cnmc_lkg WHERE is_active = 0")
                if "cache_miteco" in existing_tables:
                    miteco_cutoff = (now_utc - timedelta(hours=_MITECO_RETENTION_HOURS)).isoformat()
                    conn.execute("DELETE FROM cache_miteco WHERE fetched_at < ?", (miteco_cutoff,))
                    all_cutoff = (
                        now_utc - timedelta(minutes=_MITECO_ALL_STATIONS_MAX_MINUTES)
                    ).isoformat()
                    conn.execute(
                        "DELETE FROM cache_miteco "
                        "WHERE cache_key = 'all_stations' AND fetched_at < ?",
                        (all_cutoff,),
                    )
                needs_compact = True

            if current_version < 7:
                profile_cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
                }
                if profile_cols:
                    for col_name, col_def in (
                        ("bateria_kwh", "TEXT"),
                        ("consumo_ev_kwh_100km", "TEXT"),
                        ("potencia_max_dc_kw", "TEXT"),
                        ("margen_llegada_pct", "INTEGER"),
                    ):
                        if col_name not in profile_cols:
                            conn.execute(
                                f"ALTER TABLE user_profile ADD COLUMN {col_name} {col_def}"
                            )
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS cache_ev_chargers (
                        cache_key TEXT PRIMARY KEY,
                        source TEXT NOT NULL,
                        fetched_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS recent_analyses (
                        vertical TEXT PRIMARY KEY CHECK (
                            vertical IN ('luz', 'gas', 'ruta', 'telco', 'seguros')
                        ),
                        executed_at TEXT NOT NULL,
                        source TEXT NOT NULL,
                        degraded_mode INTEGER NOT NULL DEFAULT 0,
                        estimated_annual_savings_eur TEXT NOT NULL,
                        summary_label TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    """
                )

            if current_version < 8:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cache_euribor (
                        series_code TEXT PRIMARY KEY,
                        rate_pct TEXT NOT NULL,
                        reference_period TEXT NOT NULL,
                        latest_daily_pct TEXT,
                        latest_daily_date TEXT,
                        source TEXT NOT NULL,
                        fetched_at TEXT NOT NULL
                    )
                    """
                )
                ra_row = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'recent_analyses'"
                ).fetchone()
                ra_ddl = str(ra_row[0]) if (ra_row is not None and ra_row[0] is not None) else ""
                if not ra_ddl:
                    conn.execute(
                        """
                        CREATE TABLE recent_analyses (
                            vertical TEXT PRIMARY KEY CHECK (
                                vertical IN ('luz', 'gas', 'ruta', 'telco', 'seguros', 'hipoteca')
                            ),
                            executed_at TEXT NOT NULL,
                            source TEXT NOT NULL,
                            degraded_mode INTEGER NOT NULL DEFAULT 0,
                            estimated_annual_savings_eur TEXT NOT NULL,
                            summary_label TEXT NOT NULL,
                            payload_json TEXT NOT NULL
                        )
                        """
                    )
                elif "'hipoteca'" not in ra_ddl:
                    conn.execute("DROP TABLE IF EXISTS recent_analyses_v8")
                    conn.execute(
                        """
                        CREATE TABLE recent_analyses_v8 (
                            vertical TEXT PRIMARY KEY CHECK (
                                vertical IN ('luz', 'gas', 'ruta', 'telco', 'seguros', 'hipoteca')
                            ),
                            executed_at TEXT NOT NULL,
                            source TEXT NOT NULL,
                            degraded_mode INTEGER NOT NULL DEFAULT 0,
                            estimated_annual_savings_eur TEXT NOT NULL,
                            summary_label TEXT NOT NULL,
                            payload_json TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        INSERT INTO recent_analyses_v8 (
                            vertical, executed_at, source, degraded_mode,
                            estimated_annual_savings_eur, summary_label, payload_json
                        )
                        SELECT vertical, executed_at, source, degraded_mode,
                               estimated_annual_savings_eur, summary_label, payload_json
                        FROM recent_analyses
                        """
                    )
                    conn.execute("DROP TABLE recent_analyses")
                    conn.execute("ALTER TABLE recent_analyses_v8 RENAME TO recent_analyses")

            if current_version < 9:
                profile_cols_v9 = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
                }
                if profile_cols_v9:
                    for col_name, col_def in (
                        ("deposito_litros", "TEXT"),
                        ("margen_reserva_pct", "INTEGER"),
                        ("excluir_low_cost", "INTEGER"),
                        ("solo_primeras_marcas", "INTEGER"),
                        ("marcas_preferidas", "TEXT"),
                        ("marcas_excluidas", "TEXT"),
                    ):
                        if col_name not in profile_cols_v9:
                            conn.execute(
                                f"ALTER TABLE user_profile ADD COLUMN {col_name} {col_def}"
                            )

            if current_version < 10:
                profile_cols_v10 = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
                }
                if profile_cols_v10 and "descuentos_marca" not in profile_cols_v10:
                    conn.execute("ALTER TABLE user_profile ADD COLUMN descuentos_marca TEXT")

            if current_version < 11:
                profile_cols_v11 = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()
                }
                if profile_cols_v11 and "evitar_peajes" not in profile_cols_v11:
                    conn.execute(
                        "ALTER TABLE user_profile "
                        "ADD COLUMN evitar_peajes INTEGER NOT NULL DEFAULT 0"
                    )
                route_cols_v11 = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(cache_routes)").fetchall()
                }
                if route_cols_v11:
                    for col_name, col_def in (
                        ("has_toll", "INTEGER"),
                        ("toll_km", "TEXT"),
                        ("toll_roads_json", "TEXT"),
                    ):
                        if col_name not in route_cols_v11:
                            conn.execute(
                                f"ALTER TABLE cache_routes ADD COLUMN {col_name} {col_def}"
                            )

            if current_version < 12:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS fuel_price_history (
                        station_id TEXT NOT NULL,
                        fuel_type TEXT NOT NULL,
                        day TEXT NOT NULL,
                        price_eur_l TEXT NOT NULL,
                        PRIMARY KEY (station_id, fuel_type, day)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_fuel_price_history_day
                    ON fuel_price_history(day)
                    """
                )

            conn.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")

        if needs_compact:
            self.compact_caches(reclaim_threshold_bytes=0)

    def get_schema_version(self) -> int:
        """Devuelve la versión actual del esquema SQLite (PRAGMA user_version)."""
        with self._connection() as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0

    def record_fuel_price_history(
        self,
        observations: Sequence[tuple[str, str, Decimal]],
        *,
        day: date | None = None,
    ) -> int:
        """Guarda observaciones diarias de gasolineras con poda a 30 días y tope de 8.000 filas."""
        if self.read_only or not observations:
            return 0
        obs_day = day or datetime.now(UTC).date()
        day_iso = obs_day.isoformat()
        cutoff_iso = (
            obs_day - timedelta(days=self.FUEL_PRICE_HISTORY_RETENTION_DAYS - 1)
        ).isoformat()
        rows = [
            (str(st_id).strip(), str(fuel).strip().upper(), day_iso, f"{price:.3f}")
            for st_id, fuel, price in observations
            if str(st_id).strip() and str(fuel).strip() and price > Decimal("0")
        ]
        if not rows:
            return 0
        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO fuel_price_history (station_id, fuel_type, day, price_eur_l)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(station_id, fuel_type, day)
                DO UPDATE SET price_eur_l = excluded.price_eur_l
                """,
                rows,
            )
            conn.execute("DELETE FROM fuel_price_history WHERE day < ?", (cutoff_iso,))
            cnt_row = conn.execute("SELECT COUNT(*) FROM fuel_price_history").fetchone()
            total = int(cnt_row[0]) if cnt_row is not None else 0
            overflow = total - self.FUEL_PRICE_HISTORY_MAX_ROWS
            if overflow > 0:
                conn.execute(
                    """
                    DELETE FROM fuel_price_history
                    WHERE (station_id, fuel_type, day) IN (
                        SELECT station_id, fuel_type, day
                        FROM fuel_price_history
                        ORDER BY day ASC, station_id ASC, fuel_type ASC
                        LIMIT ?
                    )
                    """,
                    (overflow,),
                )
        return len(rows)

    def get_fuel_price_history(
        self,
        station_ids: Sequence[str],
        fuel_type: str,
        *,
        today: date | None = None,
    ) -> dict[str, list[tuple[date, Decimal]]]:
        """Lee observaciones locales de los últimos 30 días para las estaciones indicadas."""
        cleaned = [str(s).strip() for s in station_ids if str(s).strip()]
        if not cleaned:
            return {}
        ref_day = today or datetime.now(UTC).date()
        cutoff_iso = (
            ref_day - timedelta(days=self.FUEL_PRICE_HISTORY_RETENTION_DAYS - 1)
        ).isoformat()
        placeholders = ",".join("?" for _ in cleaned)
        params: list[Any] = [str(fuel_type).strip().upper(), cutoff_iso, *cleaned]
        out: dict[str, list[tuple[date, Decimal]]] = {}
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, day, price_eur_l
                FROM fuel_price_history
                WHERE fuel_type = ? AND day >= ? AND station_id IN ({placeholders})
                ORDER BY day ASC
                """,  # nosec B608 - placeholders son solo '?'
                params,
            ).fetchall()
        for r in rows:
            try:
                obs_dt = date.fromisoformat(str(r["day"]))
                obs_px = Decimal(str(r["price_eur_l"]))
            except (ValueError, InvalidOperation):
                continue
            out.setdefault(str(r["station_id"]), []).append((obs_dt, obs_px))
        return out

    def list_tables(self) -> set[str]:
        """Devuelve los nombres de tablas presentes en la base SQLite."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        return {str(row["name"]) for row in rows}

    def upsert_supply(
        self,
        *,
        cups: str,
        postal_code: str,
        territory: Territory,
        contracted_p1_kw: Decimal,
        contracted_p2_kw: Decimal,
        current_marketer: str | None = None,
    ) -> int:
        """Inserta o actualiza un suministro guardando únicamente cups_hash y cups_masked."""
        cups_digest = hash_cups(cups)
        masked = mask_cups(cups)
        now_iso = datetime.now(UTC).isoformat()

        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO user_supplies (
                    cups_hash, cups_masked, postal_code, territory,
                    contracted_p1_kw, contracted_p2_kw, current_marketer, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cups_hash) DO UPDATE SET
                    cups_masked = excluded.cups_masked,
                    postal_code = excluded.postal_code,
                    territory = excluded.territory,
                    contracted_p1_kw = excluded.contracted_p1_kw,
                    contracted_p2_kw = excluded.contracted_p2_kw,
                    current_marketer = COALESCE(
                        excluded.current_marketer,
                        user_supplies.current_marketer
                    )
                """,
                (
                    cups_digest,
                    masked,
                    postal_code,
                    territory,
                    str(contracted_p1_kw),
                    str(contracted_p2_kw),
                    current_marketer,
                    now_iso,
                ),
            )
            row = conn.execute(
                "SELECT supply_id FROM user_supplies WHERE cups_hash = ?",
                (cups_digest,),
            ).fetchone()
            assert row is not None
            return int(row["supply_id"])

    def save_hourly_consumption(
        self,
        supply_id: int,
        points: Sequence[HourlyConsumptionPoint],
        *,
        source: str = "datadis_csv",
    ) -> int:
        """Persiste consumos horarios clasificados por periodo 2.0TD."""
        if not points:
            return 0
        rows = [
            (
                supply_id,
                p.ts_utc.astimezone(UTC).isoformat(),
                str(p.kwh),
                classify_energy_period(p.ts_utc),
                source,
            )
            for p in points
        ]
        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO hourly_consumption (supply_id, ts_utc, kwh, period, source)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(supply_id, ts_utc) DO UPDATE SET
                    kwh = excluded.kwh,
                    period = excluded.period,
                    source = excluded.source
                """,
                rows,
            )
        return len(rows)

    def save_maximeter_peaks(
        self,
        supply_id: int,
        peaks: Sequence[MaximeterPeakPoint],
    ) -> int:
        """Persiste picos cuartohorarios de maxímetro clasificados en P1/P2."""
        if not peaks:
            return 0
        rows = [
            (
                supply_id,
                p.ts_utc.astimezone(UTC).isoformat(),
                str(p.peak_kw),
                classify_power_period(p.ts_utc),
            )
            for p in peaks
        ]
        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO maximeter_peaks (supply_id, ts_utc, peak_kw, period)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(supply_id, ts_utc) DO UPDATE SET
                    peak_kw = excluded.peak_kw,
                    period = excluded.period
                """,
                rows,
            )
        return len(rows)

    def save_parsed_invoice(
        self,
        *,
        supply_id: int,
        ini_date: date,
        fin_date: date,
        total_eur: Decimal,
        source_type: str,
        payload_json: str,
    ) -> int:
        """Registra una factura parseada asociada al suministro."""
        now_iso = datetime.now(UTC).isoformat()
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO invoices_parsed (
                    supply_id, ini_date, fin_date, total_eur,
                    source_type, payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    supply_id,
                    ini_date.isoformat(),
                    fin_date.isoformat(),
                    str(total_eur),
                    source_type,
                    payload_json,
                    now_iso,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def upsert_pvpc_prices(
        self,
        geo_id: int,
        points: Sequence[HourlyPricePoint],
        *,
        fetched_at: datetime | None = None,
    ) -> int:
        """Guarda o actualiza precios horarios PVPC en la caché SQLite con retención 90 d."""
        if not points:
            return 0
        now_dt = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        ts_fetched = now_dt.isoformat()
        pvpc_cutoff = (now_dt - timedelta(days=_PVPC_RETENTION_DAYS)).isoformat()
        rows = [
            (
                geo_id,
                p.ts_utc.astimezone(UTC).isoformat(),
                str(p.price_eur_kwh),
                ts_fetched,
            )
            for p in points
        ]
        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO cache_pvpc (geo_id, ts_utc, price_eur_kwh, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(geo_id, ts_utc) DO UPDATE SET
                    price_eur_kwh = excluded.price_eur_kwh,
                    fetched_at = excluded.fetched_at
                """,
                rows,
            )
            conn.execute("DELETE FROM cache_pvpc WHERE fetched_at < ?", (pvpc_cutoff,))
        return len(rows)

    def get_cached_pvpc(
        self,
        geo_id: int,
        start_date: date,
        end_date: date,
        *,
        now_utc: datetime | None = None,
    ) -> list[HourlyPricePoint]:
        """Recupera precios PVPC vigentes según TTL (24h días pasados, 1h día en curso)."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        today_madrid = current_now.astimezone(MADRID_TZ).date()
        start_utc, end_utc = _day_range_utc(start_date, end_date)

        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT ts_utc, price_eur_kwh, fetched_at
                FROM cache_pvpc
                WHERE geo_id = ? AND ts_utc >= ? AND ts_utc <= ?
                ORDER BY ts_utc ASC
                """,
                (geo_id, start_utc.isoformat(), end_utc.isoformat()),
            ).fetchall()

        valid: list[HourlyPricePoint] = []
        for row in rows:
            ts = datetime.fromisoformat(str(row["ts_utc"])).astimezone(UTC)
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
            row_day = ts.astimezone(MADRID_TZ).date()
            ttl = timedelta(hours=24) if row_day < today_madrid else timedelta(hours=1)
            if current_now - fetched <= ttl:
                valid.append(
                    HourlyPricePoint(ts_utc=ts, price_eur_kwh=Decimal(str(row["price_eur_kwh"])))
                )
        return valid

    def get_stale_cached_pvpc(
        self,
        geo_id: int,
        start_date: date,
        end_date: date,
    ) -> tuple[list[HourlyPricePoint], datetime | None]:
        """Recupera precios PVPC en caché ignorando TTL para modo degradado sin red."""
        start_utc, end_utc = _day_range_utc(start_date, end_date)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT ts_utc, price_eur_kwh, fetched_at
                FROM cache_pvpc
                WHERE geo_id = ? AND ts_utc >= ? AND ts_utc <= ?
                ORDER BY ts_utc ASC
                """,
                (geo_id, start_utc.isoformat(), end_utc.isoformat()),
            ).fetchall()

        prices: list[HourlyPricePoint] = []
        latest_fetch: datetime | None = None
        for row in rows:
            ts = datetime.fromisoformat(str(row["ts_utc"])).astimezone(UTC)
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
            if latest_fetch is None or fetched > latest_fetch:
                latest_fetch = fetched
            prices.append(
                HourlyPricePoint(ts_utc=ts, price_eur_kwh=Decimal(str(row["price_eur_kwh"])))
            )
        return prices, latest_fetch

    def save_cnmc_lkg_snapshot(
        self,
        snapshot_id: str,
        payload_json: str,
        *,
        fetched_at: datetime | None = None,
    ) -> None:
        """Persiste solo el snapshot activo Last-Known-Good del catálogo CNMC (compacto)."""
        ts_fetched = (fetched_at or datetime.now(UTC)).astimezone(UTC).isoformat()
        compact = _compact_json_str(payload_json)
        with self._connection() as conn:
            conn.execute("UPDATE cache_cnmc_lkg SET is_active = 0 WHERE is_active = 1")
            conn.execute(
                """
                INSERT INTO cache_cnmc_lkg (snapshot_id, fetched_at, payload_json, is_active)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    fetched_at = excluded.fetched_at,
                    payload_json = excluded.payload_json,
                    is_active = 1
                """,
                (snapshot_id, ts_fetched, compact),
            )
            conn.execute("DELETE FROM cache_cnmc_lkg WHERE is_active = 0")

    def get_active_cnmc_lkg(self) -> tuple[str, datetime, str] | None:
        """Devuelve (snapshot_id, fetched_at, payload_json) del snapshot CNMC activo."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT snapshot_id, fetched_at, payload_json
                FROM cache_cnmc_lkg
                WHERE is_active = 1
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        return (
            str(row["snapshot_id"]),
            datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC),
            str(row["payload_json"]),
        )

    def save_catalog_cache(
        self,
        kind: str,
        *,
        snapshot_id: str,
        catalog_source: str,
        payload_json: str,
        fetched_at: datetime | None = None,
    ) -> None:
        """Guarda un catálogo normalizado compacto (electricity, gas, telco) en SQLite local."""
        ts_fetched = (fetched_at or datetime.now(UTC)).astimezone(UTC).isoformat()
        compact_blob = _compress_cache_payload(payload_json)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_catalogs (
                    kind, snapshot_id, catalog_source, fetched_at, payload_json
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(kind) DO UPDATE SET
                    snapshot_id = excluded.snapshot_id,
                    catalog_source = excluded.catalog_source,
                    fetched_at = excluded.fetched_at,
                    payload_json = excluded.payload_json
                """,
                (kind, snapshot_id, catalog_source, ts_fetched, compact_blob),
            )

    def _validate_or_evict_catalog_json(self, kind: str, raw_payload: object) -> str | None:
        payload_json = _decompress_cache_payload(raw_payload)
        if payload_json is None:
            logger.warning("Caché corrupta detectada en cache_catalogs (%s); se descarta.", kind)
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_catalogs WHERE kind = ?", (kind,))
            return None
        try:
            json.loads(payload_json)
            return payload_json
        except json.JSONDecodeError:
            logger.warning("Caché corrupta detectada en cache_catalogs (%s); se descarta.", kind)
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_catalogs WHERE kind = ?", (kind,))
            return None

    def get_cached_catalog(
        self,
        kind: str,
        *,
        now_utc: datetime | None = None,
        ttl_hours: int = 24,
    ) -> tuple[str, str, datetime, str] | None:
        """Devuelve (snapshot_id, catalog_source, fetched_at, payload_json) si no caducó."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT snapshot_id, catalog_source, fetched_at, payload_json
                FROM cache_catalogs
                WHERE kind = ?
                """,
                (kind,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        except ValueError:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_catalogs WHERE kind = ?", (kind,))
            return None
        if current_now - fetched > timedelta(hours=ttl_hours):
            return None
        valid_payload = self._validate_or_evict_catalog_json(kind, row["payload_json"])
        if valid_payload is None:
            return None
        return (
            str(row["snapshot_id"]),
            str(row["catalog_source"]),
            fetched,
            valid_payload,
        )

    def get_stale_catalog_cache(self, kind: str) -> tuple[str, str, datetime, str] | None:
        """Devuelve la caché SQLite de un catálogo ignorando TTL para modo offline/degradado."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT snapshot_id, catalog_source, fetched_at, payload_json
                FROM cache_catalogs
                WHERE kind = ?
                """,
                (kind,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        except ValueError:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_catalogs WHERE kind = ?", (kind,))
            return None
        valid_payload = self._validate_or_evict_catalog_json(kind, row["payload_json"])
        if valid_payload is None:
            return None
        return (
            str(row["snapshot_id"]),
            str(row["catalog_source"]),
            fetched,
            valid_payload,
        )

    def save_miteco_cache(
        self,
        payload_json: str,
        *,
        fetched_at: datetime | None = None,
        cache_key: str = "all_stations",
    ) -> None:
        """Persiste el feed MITECO compacto en SQLite local y poda entradas caducadas."""
        now_dt = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        ts_fetched = now_dt.isoformat()
        compact_blob = _compress_cache_payload(payload_json)
        cutoff_24h = (now_dt - timedelta(hours=_MITECO_RETENTION_HOURS)).isoformat()
        all_cutoff = (now_dt - timedelta(minutes=_MITECO_ALL_STATIONS_MAX_MINUTES)).isoformat()
        deleted_old = 0
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_miteco (cache_key, fetched_at, payload_json)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    fetched_at = excluded.fetched_at,
                    payload_json = excluded.payload_json
                """,
                (cache_key, ts_fetched, compact_blob),
            )
            cur = conn.execute("DELETE FROM cache_miteco WHERE fetched_at < ?", (cutoff_24h,))
            deleted_old += max(0, cur.rowcount)
            if cache_key.startswith("prov:"):
                cur_all = conn.execute(
                    "DELETE FROM cache_miteco WHERE cache_key = 'all_stations' AND fetched_at < ?",
                    (all_cutoff,),
                )
                deleted_old += max(0, cur_all.rowcount)
        if deleted_old > 0:
            self.compact_caches(now_utc=now_dt)

    def get_cached_miteco(
        self,
        *,
        now_utc: datetime | None = None,
        ttl_minutes: int = 60,
        cache_key: str = "all_stations",
    ) -> tuple[str, datetime] | None:
        """Recupera el feed MITECO desde caché SQLite si no supera el TTL (60 min)."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT fetched_at, payload_json
                FROM cache_miteco
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        if current_now - fetched > timedelta(minutes=ttl_minutes):
            return None
        decoded = _decompress_cache_payload(row["payload_json"])
        if decoded is None:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_miteco WHERE cache_key = ?", (cache_key,))
            return None
        return decoded, fetched

    def get_stale_cached_miteco(
        self,
        *,
        cache_key: str = "all_stations",
    ) -> tuple[str, datetime] | None:
        """Recupera caché MITECO ignorando TTL para degradación sin red."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT fetched_at, payload_json
                FROM cache_miteco
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        decoded = _decompress_cache_payload(row["payload_json"])
        if decoded is None:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_miteco WHERE cache_key = ?", (cache_key,))
            return None
        return (
            decoded,
            datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC),
        )

    def save_geocode_cache(
        self,
        query: str,
        point: GeoPoint,
        *,
        fetched_at: datetime | None = None,
    ) -> None:
        """Persiste la resolución de geocodificación en SQLite local (máx. 200 filas, 30 d)."""
        query_norm = query.strip().lower()
        if not query_norm:
            return
        now_dt = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        ts_fetched = now_dt.isoformat()
        cutoff = (now_dt - timedelta(days=_GEOCODE_RETENTION_DAYS)).isoformat()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_geocode (query_norm, lat, lon, label, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(query_norm) DO UPDATE SET
                    lat = excluded.lat,
                    lon = excluded.lon,
                    label = excluded.label,
                    fetched_at = excluded.fetched_at
                """,
                (query_norm, float(point.lat), float(point.lon), point.label or query, ts_fetched),
            )
            conn.execute("DELETE FROM cache_geocode WHERE fetched_at < ?", (cutoff,))
            conn.execute(
                """
                DELETE FROM cache_geocode
                WHERE query_norm NOT IN (
                    SELECT query_norm FROM cache_geocode
                    ORDER BY fetched_at DESC
                    LIMIT ?
                )
                """,
                (_MAX_GEOCODE_CACHE_ROWS,),
            )

    def get_cached_geocode(
        self,
        query: str,
        *,
        now_utc: datetime | None = None,
        ttl_days: int = 7,
    ) -> GeoPoint | None:
        """Recupera un punto geocodificado vigente según TTL."""
        query_norm = query.strip().lower()
        if not query_norm:
            return None
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT lat, lon, label, fetched_at
                FROM cache_geocode
                WHERE query_norm = ?
                """,
                (query_norm,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        except ValueError:
            return None
        if current_now - fetched > timedelta(days=ttl_days):
            return None
        return GeoPoint(lat=float(row["lat"]), lon=float(row["lon"]), label=str(row["label"]))

    def save_route_cache(
        self,
        route_key: str,
        dist_km: Decimal,
        dur_min: Decimal,
        polyline: Sequence[tuple[float, float]],
        *,
        fetched_at: datetime | None = None,
        has_toll: bool | None = None,
        toll_km: Decimal | None = None,
        toll_roads: Sequence[str] | None = None,
    ) -> None:
        """Persiste ruta compacta (5 dec ~1,1 m, máx. 100 filas, 7 d) y peajes en SQLite."""
        now_dt = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        ts_fetched = now_dt.isoformat()
        cutoff = (now_dt - timedelta(days=_ROUTE_RETENTION_DAYS)).isoformat()
        compacted = compact_route_polyline(polyline)
        poly_json = json.dumps(
            [[lat, lon] for lat, lon in compacted],
            separators=(",", ":"),
        )
        stored_has_toll = None if has_toll is None else (1 if has_toll else 0)
        stored_toll_km = str(toll_km) if toll_km is not None else None
        stored_toll_roads = (
            json.dumps(
                sorted({str(r).strip() for r in toll_roads if str(r).strip()}),
                separators=(",", ":"),
                ensure_ascii=False,
            )
            if toll_roads is not None
            else None
        )
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_routes (
                    route_key, dist_km, dur_min, polyline_json, fetched_at,
                    has_toll, toll_km, toll_roads_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(route_key) DO UPDATE SET
                    dist_km = excluded.dist_km,
                    dur_min = excluded.dur_min,
                    polyline_json = excluded.polyline_json,
                    fetched_at = excluded.fetched_at,
                    has_toll = excluded.has_toll,
                    toll_km = excluded.toll_km,
                    toll_roads_json = excluded.toll_roads_json
                """,
                (
                    route_key,
                    str(dist_km),
                    str(dur_min),
                    poly_json,
                    ts_fetched,
                    stored_has_toll,
                    stored_toll_km,
                    stored_toll_roads,
                ),
            )
            conn.execute("DELETE FROM cache_routes WHERE fetched_at < ?", (cutoff,))
            conn.execute(
                """
                DELETE FROM cache_routes
                WHERE route_key NOT IN (
                    SELECT route_key FROM cache_routes
                    ORDER BY fetched_at DESC
                    LIMIT ?
                )
                """,
                (_MAX_ROUTE_CACHE_ROWS,),
            )

    def compact_caches(
        self,
        *,
        now_utc: datetime | None = None,
        reclaim_threshold_bytes: int = 512 * 1024,
    ) -> dict[str, int]:
        """Poda cachés caducadas/excedentes y recupera espacio libre en disco si supera umbral."""
        now_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
        pvpc_cutoff = (now_dt - timedelta(days=_PVPC_RETENTION_DAYS)).isoformat()
        miteco_cutoff = (now_dt - timedelta(hours=_MITECO_RETENTION_HOURS)).isoformat()
        all_cutoff = (now_dt - timedelta(minutes=_MITECO_ALL_STATIONS_MAX_MINUTES)).isoformat()
        geo_cutoff = (now_dt - timedelta(days=_GEOCODE_RETENTION_DAYS)).isoformat()
        route_cutoff = (now_dt - timedelta(days=_ROUTE_RETENTION_DAYS)).isoformat()
        ev_cutoff = (now_dt - timedelta(days=_EV_CHARGER_RETENTION_DAYS)).isoformat()

        removed: dict[str, int] = {
            "cache_cnmc_lkg": 0,
            "cache_miteco": 0,
            "cache_pvpc": 0,
            "cache_geocode": 0,
            "cache_routes": 0,
            "cache_ev_chargers": 0,
        }
        with self._connection() as conn:
            existing_tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "cache_cnmc_lkg" in existing_tables:
                removed["cache_cnmc_lkg"] = max(
                    0,
                    conn.execute("DELETE FROM cache_cnmc_lkg WHERE is_active = 0").rowcount,
                )
            if "cache_miteco" in existing_tables:
                c_m1 = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_miteco WHERE fetched_at < ?", (miteco_cutoff,)
                    ).rowcount,
                )
                c_m2 = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_miteco "
                        "WHERE cache_key = 'all_stations' AND fetched_at < ?",
                        (all_cutoff,),
                    ).rowcount,
                )
                removed["cache_miteco"] = c_m1 + c_m2
            if "cache_pvpc" in existing_tables:
                removed["cache_pvpc"] = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_pvpc WHERE fetched_at < ?", (pvpc_cutoff,)
                    ).rowcount,
                )
            if "cache_geocode" in existing_tables:
                c_g1 = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_geocode WHERE fetched_at < ?", (geo_cutoff,)
                    ).rowcount,
                )
                c_g2 = max(
                    0,
                    conn.execute(
                        """
                        DELETE FROM cache_geocode
                        WHERE query_norm NOT IN (
                            SELECT query_norm FROM cache_geocode
                            ORDER BY fetched_at DESC
                            LIMIT ?
                        )
                        """,
                        (_MAX_GEOCODE_CACHE_ROWS,),
                    ).rowcount,
                )
                removed["cache_geocode"] = c_g1 + c_g2
            if "cache_routes" in existing_tables:
                c_r1 = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_routes WHERE fetched_at < ?", (route_cutoff,)
                    ).rowcount,
                )
                c_r2 = max(
                    0,
                    conn.execute(
                        """
                        DELETE FROM cache_routes
                        WHERE route_key NOT IN (
                            SELECT route_key FROM cache_routes
                            ORDER BY fetched_at DESC
                            LIMIT ?
                        )
                        """,
                        (_MAX_ROUTE_CACHE_ROWS,),
                    ).rowcount,
                )
                removed["cache_routes"] = c_r1 + c_r2
            if "cache_ev_chargers" in existing_tables:
                c_e1 = max(
                    0,
                    conn.execute(
                        "DELETE FROM cache_ev_chargers WHERE fetched_at < ?", (ev_cutoff,)
                    ).rowcount,
                )
                c_e2 = max(
                    0,
                    conn.execute(
                        """
                        DELETE FROM cache_ev_chargers
                        WHERE cache_key NOT IN (
                            SELECT cache_key FROM cache_ev_chargers
                            ORDER BY fetched_at DESC
                            LIMIT ?
                        )
                        """,
                        (_MAX_EV_CHARGER_CACHE_ROWS,),
                    ).rowcount,
                )
                removed["cache_ev_chargers"] = c_e1 + c_e2

            free_pages_row = conn.execute("PRAGMA freelist_count").fetchone()
            page_size_row = conn.execute("PRAGMA page_size").fetchone()
            auto_vac_row = conn.execute("PRAGMA auto_vacuum").fetchone()
            free_bytes = (
                int(free_pages_row[0]) * int(page_size_row[0])
                if free_pages_row is not None and page_size_row is not None
                else 0
            )
            auto_vac_mode = int(auto_vac_row[0]) if auto_vac_row is not None else 0

        if free_bytes >= reclaim_threshold_bytes and free_bytes > 0:
            vac_conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
            try:
                if auto_vac_mode == 2:
                    vac_conn.execute("PRAGMA incremental_vacuum")
                else:
                    vac_conn.execute("VACUUM")
            finally:
                vac_conn.close()
            removed["reclaimed_bytes"] = free_bytes
        else:
            removed["reclaimed_bytes"] = 0
        return removed

    def get_cached_route_with_meta(
        self,
        route_key: str,
        *,
        now_utc: datetime | None = None,
        ttl_hours: int = 24,
    ) -> CachedRouteEntry | None:
        """Recupera una ruta cacheada y sus metadatos de peaje si no supera el TTL."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT dist_km, dur_min, polyline_json, fetched_at,
                       has_toll, toll_km, toll_roads_json
                FROM cache_routes
                WHERE route_key = ?
                """,
                (route_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
            if current_now - fetched > timedelta(hours=ttl_hours):
                return None
            raw_poly = json.loads(str(row["polyline_json"]))
            polyline = [(float(pt[0]), float(pt[1])) for pt in raw_poly]
            dist_km = Decimal(str(row["dist_km"]))
            dur_min = Decimal(str(row["dur_min"]))
        except (ValueError, TypeError, IndexError):
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_routes WHERE route_key = ?", (route_key,))
            return None

        has_toll_raw = row["has_toll"]
        has_toll = None if has_toll_raw is None else bool(int(has_toll_raw))
        toll_km: Decimal | None = None
        if row["toll_km"] is not None:
            try:
                toll_km = Decimal(str(row["toll_km"]))
            except (ValueError, TypeError, ArithmeticError):
                toll_km = None
        toll_roads: tuple[str, ...] = ()
        if row["toll_roads_json"] is not None:
            try:
                parsed_roads = json.loads(str(row["toll_roads_json"]))
                if isinstance(parsed_roads, list):
                    toll_roads = tuple(
                        sorted({str(r).strip() for r in parsed_roads if str(r).strip()})
                    )
            except (ValueError, TypeError):
                toll_roads = ()
        return CachedRouteEntry(
            dist_km=dist_km,
            dur_min=dur_min,
            polyline=polyline,
            has_toll=has_toll,
            toll_km=toll_km,
            toll_roads=toll_roads,
        )

    def get_cached_route(
        self,
        route_key: str,
        *,
        now_utc: datetime | None = None,
        ttl_hours: int = 24,
    ) -> tuple[Decimal, Decimal, list[tuple[float, float]]] | None:
        """Recupera una ruta cacheada en SQLite si no supera el TTL."""
        entry = self.get_cached_route_with_meta(route_key, now_utc=now_utc, ttl_hours=ttl_hours)
        if entry is None:
            return None
        return entry.dist_km, entry.dur_min, entry.polyline

    def save_ev_chargers_cache(
        self,
        cache_key: str,
        *,
        source: str,
        payload_json: str,
        fetched_at: datetime | None = None,
    ) -> None:
        """Persiste cargadores EV compactos en SQLite local (máx. 50 filas, 7 d)."""
        now_dt = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        ts_fetched = now_dt.isoformat()
        cutoff = (now_dt - timedelta(days=_EV_CHARGER_RETENTION_DAYS)).isoformat()
        compact_blob = _compress_cache_payload(payload_json)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_ev_chargers (cache_key, source, fetched_at, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    source = excluded.source,
                    fetched_at = excluded.fetched_at,
                    payload_json = excluded.payload_json
                """,
                (cache_key, source, ts_fetched, compact_blob),
            )
            conn.execute("DELETE FROM cache_ev_chargers WHERE fetched_at < ?", (cutoff,))
            conn.execute(
                """
                DELETE FROM cache_ev_chargers
                WHERE cache_key NOT IN (
                    SELECT cache_key FROM cache_ev_chargers
                    ORDER BY fetched_at DESC
                    LIMIT ?
                )
                """,
                (_MAX_EV_CHARGER_CACHE_ROWS,),
            )

    def _validate_or_evict_ev_chargers_json(
        self, cache_key: str, raw_payload: object
    ) -> str | None:
        payload_json = _decompress_cache_payload(raw_payload)
        if payload_json is None:
            logger.warning(
                "Caché corrupta detectada en cache_ev_chargers (%s); se descarta.",
                cache_key,
            )
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_ev_chargers WHERE cache_key = ?", (cache_key,))
            return None
        try:
            json.loads(payload_json)
            return payload_json
        except json.JSONDecodeError:
            logger.warning(
                "Caché corrupta detectada en cache_ev_chargers (%s); se descarta.",
                cache_key,
            )
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_ev_chargers WHERE cache_key = ?", (cache_key,))
            return None

    def get_cached_ev_chargers(
        self,
        cache_key: str,
        *,
        now_utc: datetime | None = None,
        ttl_hours: int = 24,
    ) -> tuple[str, datetime, str] | None:
        """Devuelve (source, fetched_at, payload_json) si no caducó."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT source, fetched_at, payload_json
                FROM cache_ev_chargers
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        except ValueError:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_ev_chargers WHERE cache_key = ?", (cache_key,))
            return None
        if current_now - fetched > timedelta(hours=ttl_hours):
            return None
        valid_payload = self._validate_or_evict_ev_chargers_json(cache_key, row["payload_json"])
        if valid_payload is None:
            return None
        return str(row["source"]), fetched, valid_payload

    def get_stale_ev_chargers_cache(self, cache_key: str) -> tuple[str, datetime, str] | None:
        """Devuelve caché de cargadores EV ignorando TTL para modo degradado/offline."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT source, fetched_at, payload_json
                FROM cache_ev_chargers
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            fetched = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        except ValueError:
            with self._connection() as conn:
                conn.execute("DELETE FROM cache_ev_chargers WHERE cache_key = ?", (cache_key,))
            return None
        valid_payload = self._validate_or_evict_ev_chargers_json(cache_key, row["payload_json"])
        if valid_payload is None:
            return None
        return str(row["source"]), fetched, valid_payload

    def save_recent_analysis(
        self,
        vertical: str,
        *,
        source: str,
        degraded_mode: bool,
        estimated_annual_savings_eur: Decimal,
        summary_label: str,
        payload_json: str,
        executed_at: datetime | None = None,
    ) -> None:
        """Guarda únicamente la última ejecución de un vertical tras verificar cero PII."""
        if vertical not in _VALID_ANALYSIS_VERTICALS:
            raise ValueError(
                f"Vertical inválido para recent_analyses: {vertical!r}. "
                f"Valores válidos: {sorted(_VALID_ANALYSIS_VERTICALS)}."
            )
        assert_no_pii(source, context=f"sqlite:recent_analyses:{vertical}:source")
        assert_no_pii(summary_label, context=f"sqlite:recent_analyses:{vertical}:summary")
        assert_no_pii(payload_json, context=f"sqlite:recent_analyses:{vertical}:payload")
        ts_exec = (executed_at or datetime.now(UTC)).astimezone(UTC).isoformat()
        compact = _compact_json_str(payload_json)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO recent_analyses (
                    vertical, executed_at, source, degraded_mode,
                    estimated_annual_savings_eur, summary_label, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vertical) DO UPDATE SET
                    executed_at = excluded.executed_at,
                    source = excluded.source,
                    degraded_mode = excluded.degraded_mode,
                    estimated_annual_savings_eur = excluded.estimated_annual_savings_eur,
                    summary_label = excluded.summary_label,
                    payload_json = excluded.payload_json
                """,
                (
                    vertical,
                    ts_exec,
                    source,
                    int(degraded_mode),
                    str(estimated_annual_savings_eur),
                    summary_label,
                    compact,
                ),
            )

    def get_recent_analyses(self) -> dict[str, dict[str, Any]]:
        """Recupera la última ejecución registrada por cada vertical."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT vertical, executed_at, source, degraded_mode,
                       estimated_annual_savings_eur, summary_label, payload_json
                FROM recent_analyses
                ORDER BY vertical ASC
                """
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            vertical = str(row["vertical"])
            result[vertical] = {
                "vertical": vertical,
                "executed_at": datetime.fromisoformat(str(row["executed_at"])).astimezone(UTC),
                "source": str(row["source"]),
                "degraded_mode": bool(row["degraded_mode"]),
                "estimated_annual_savings_eur": Decimal(str(row["estimated_annual_savings_eur"])),
                "summary_label": str(row["summary_label"]),
                "payload_json": str(row["payload_json"]),
            }
        return result

    def clear_recent_analyses(self) -> None:
        """Elimina todas las ejecuciones recientes registradas en recent_analyses."""
        with self._connection() as conn:
            conn.execute("DELETE FROM recent_analyses")

    def save_policy_audit(
        self,
        *,
        line_of_business: str,
        insurer: str,
        annual_premium_eur: Decimal,
        expiry_date: date,
        cancellation_deadline: date,
        audit_json: str,
    ) -> int:
        """Persiste una auditoría de seguros redactada tras verificar cero PII."""
        assert_no_pii(insurer, context="SQLite policy_audits.insurer")
        assert_no_pii(audit_json, context="SQLite policy_audits.audit_json")
        now_iso = datetime.now(UTC).isoformat()
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO policy_audits (
                    line_of_business, insurer, annual_premium_eur,
                    expiry_date, cancellation_deadline, audit_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    line_of_business,
                    insurer,
                    str(annual_premium_eur),
                    expiry_date.isoformat(),
                    cancellation_deadline.isoformat(),
                    audit_json,
                    now_iso,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def list_policy_audits(self, *, limit: int = 20) -> list[dict[str, str]]:
        """Recupera el histórico reciente de auditorías de pólizas sin PII."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT policy_id, line_of_business, insurer, annual_premium_eur,
                       expiry_date, cancellation_deadline, audit_json, created_at
                FROM policy_audits
                ORDER BY policy_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "policy_id": str(row["policy_id"]),
                "line_of_business": str(row["line_of_business"]),
                "insurer": str(row["insurer"]),
                "annual_premium_eur": str(row["annual_premium_eur"]),
                "expiry_date": str(row["expiry_date"]),
                "cancellation_deadline": str(row["cancellation_deadline"]),
                "audit_json": str(row["audit_json"]),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        ]

    def get_user_profile(self) -> ProfileSnapshot:
        """Devuelve el perfil singleton guardado o los valores de fábrica si no existe."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT territorio, bono_social, carburante, consumo_l_100km,
                       litros_repostaje, potencia_p1_kw, potencia_p2_kw,
                       bateria_kwh, consumo_ev_kwh_100km, potencia_max_dc_kw,
                       margen_llegada_pct, deposito_litros, margen_reserva_pct,
                       excluir_low_cost, solo_primeras_marcas,
                       marcas_preferidas, marcas_excluidas, descuentos_marca,
                       evitar_peajes, mcp_profile_policy, updated_at
                FROM user_profile
                WHERE id = 1
                """
            ).fetchone()
        if row is None:
            return factory_profile_snapshot()

        int_fields = {"margen_llegada_pct", "margen_reserva_pct"}
        bool_fields = {"excluir_low_cost", "solo_primeras_marcas", "evitar_peajes"}
        list_fields = {"marcas_preferidas", "marcas_excluidas"}
        dict_fields = {"descuentos_marca"}
        raw_values: dict[str, Any] = {}
        sources: dict[str, ProfileFieldSource] = {}
        for field in PROFILE_FIELDS:
            val = row[field]
            if field == "evitar_peajes":
                flag = bool(int(val)) if val is not None else False
                raw_values[field] = flag
                sources[field] = "perfil" if flag else "fabrica"
            elif val is not None:
                if field in int_fields:
                    raw_values[field] = int(val)
                elif field in bool_fields:
                    raw_values[field] = bool(int(val))
                elif field in list_fields:
                    try:
                        parsed_list = json.loads(str(val))
                        raw_values[field] = parsed_list if isinstance(parsed_list, list) else []
                    except json.JSONDecodeError:
                        raw_values[field] = []
                elif field in dict_fields:
                    try:
                        parsed_dict = json.loads(str(val))
                        raw_values[field] = parsed_dict if isinstance(parsed_dict, dict) else {}
                    except json.JSONDecodeError:
                        raw_values[field] = {}
                else:
                    raw_values[field] = str(val)
                sources[field] = "perfil"
            else:
                sources[field] = "fabrica"

        profile = UserProfile(**raw_values)
        updated_raw = str(row["updated_at"])
        raw_policy = row["mcp_profile_policy"]
        policy: McpProfilePolicy = (
            normalize_mcp_profile_policy(str(raw_policy)) if raw_policy is not None else "ask"
        )
        has_saved_prefs = any(
            (bool(int(row[field])) if field == "evitar_peajes" else row[field] is not None)
            for field in PROFILE_FIELDS
        )
        return ProfileSnapshot(
            profile=profile,
            persisted=has_saved_prefs,
            mcp_profile_policy=policy,
            updated_at=datetime.fromisoformat(updated_raw).astimezone(UTC),
            sources=sources,
        )

    def upsert_user_profile(
        self,
        updates: dict[str, Any],
        *,
        mcp_profile_policy: McpProfilePolicy | None = None,
        clear_fields: set[str] | None = None,
    ) -> ProfileSnapshot:
        """Valida y persiste parcialmente campos en el perfil singleton (id = 1)."""
        unknown = (set(updates) | (clear_fields or set())) - set(PROFILE_FIELDS)
        if unknown:
            raise ProfileValidationError(f"Campos de perfil desconocidos: {sorted(unknown)}")

        int_fields = {"margen_llegada_pct", "margen_reserva_pct"}
        bool_fields = {"excluir_low_cost", "solo_primeras_marcas", "evitar_peajes"}
        list_fields = {"marcas_preferidas", "marcas_excluidas"}
        dict_fields = {"descuentos_marca"}

        with self._connection() as conn:
            existing = conn.execute(
                """
                SELECT territorio, bono_social, carburante, consumo_l_100km,
                       litros_repostaje, potencia_p1_kw, potencia_p2_kw,
                       bateria_kwh, consumo_ev_kwh_100km, potencia_max_dc_kw,
                       margen_llegada_pct, deposito_litros, margen_reserva_pct,
                       excluir_low_cost, solo_primeras_marcas,
                       marcas_preferidas, marcas_excluidas, descuentos_marca,
                       evitar_peajes, mcp_profile_policy
                FROM user_profile
                WHERE id = 1
                """
            ).fetchone()
            merged: dict[str, Any] = {}
            existing_policy: McpProfilePolicy = "ask"
            if existing is not None:
                for field in PROFILE_FIELDS:
                    if existing[field] is not None:
                        if field in int_fields:
                            merged[field] = int(existing[field])
                        elif field in bool_fields:
                            merged[field] = bool(int(existing[field]))
                        elif field in list_fields:
                            try:
                                parsed_list = json.loads(str(existing[field]))
                                merged[field] = parsed_list if isinstance(parsed_list, list) else []
                            except json.JSONDecodeError:
                                merged[field] = []
                        elif field in dict_fields:
                            try:
                                parsed_dict = json.loads(str(existing[field]))
                                merged[field] = parsed_dict if isinstance(parsed_dict, dict) else {}
                            except json.JSONDecodeError:
                                merged[field] = {}
                        else:
                            merged[field] = str(existing[field])
                if existing["mcp_profile_policy"] is not None:
                    existing_policy = normalize_mcp_profile_policy(
                        str(existing["mcp_profile_policy"])
                    )

            for field in clear_fields or set():
                merged.pop(field, None)

            for field, val in updates.items():
                if val is not None:
                    merged[field] = val

            resolved_policy: McpProfilePolicy = (
                mcp_profile_policy if mcp_profile_policy is not None else existing_policy
            )

            try:
                validated = UserProfile(**merged)
            except (ValidationError, ValueError) as exc:
                msg = (
                    exc.errors()[0]["msg"]
                    if isinstance(exc, ValidationError) and exc.errors()
                    else str(exc)
                )
                raise ProfileValidationError(f"Valores de perfil inválidos: {msg}") from exc

            validated_dump = validated.model_dump()
            stored_cols: dict[str, str | int | None] = {}
            for field in PROFILE_FIELDS:
                if field == "evitar_peajes":
                    stored_cols[field] = 1 if validated_dump[field] else 0
                elif field not in merged or validated_dump[field] is None:
                    stored_cols[field] = None
                elif field in int_fields:
                    stored_cols[field] = int(validated_dump[field])
                elif field in bool_fields:
                    stored_cols[field] = 1 if validated_dump[field] else 0
                elif field in list_fields:
                    stored_cols[field] = json.dumps(
                        list(validated_dump[field]), separators=(",", ":"), ensure_ascii=False
                    )
                elif field in dict_fields:
                    stored_cols[field] = json.dumps(
                        dict(validated_dump[field]),
                        separators=(",", ":"),
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                else:
                    stored_cols[field] = str(validated_dump[field])
            now_iso = datetime.now(UTC).isoformat()
            conn.execute(
                """
                INSERT INTO user_profile (
                    id, territorio, bono_social, carburante, consumo_l_100km,
                    litros_repostaje, potencia_p1_kw, potencia_p2_kw,
                    bateria_kwh, consumo_ev_kwh_100km, potencia_max_dc_kw,
                    margen_llegada_pct, deposito_litros, margen_reserva_pct,
                    excluir_low_cost, solo_primeras_marcas,
                    marcas_preferidas, marcas_excluidas, descuentos_marca,
                    evitar_peajes, mcp_profile_policy, updated_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    territorio = excluded.territorio,
                    bono_social = excluded.bono_social,
                    carburante = excluded.carburante,
                    consumo_l_100km = excluded.consumo_l_100km,
                    litros_repostaje = excluded.litros_repostaje,
                    potencia_p1_kw = excluded.potencia_p1_kw,
                    potencia_p2_kw = excluded.potencia_p2_kw,
                    bateria_kwh = excluded.bateria_kwh,
                    consumo_ev_kwh_100km = excluded.consumo_ev_kwh_100km,
                    potencia_max_dc_kw = excluded.potencia_max_dc_kw,
                    margen_llegada_pct = excluded.margen_llegada_pct,
                    deposito_litros = excluded.deposito_litros,
                    margen_reserva_pct = excluded.margen_reserva_pct,
                    excluir_low_cost = excluded.excluir_low_cost,
                    solo_primeras_marcas = excluded.solo_primeras_marcas,
                    marcas_preferidas = excluded.marcas_preferidas,
                    marcas_excluidas = excluded.marcas_excluidas,
                    descuentos_marca = excluded.descuentos_marca,
                    evitar_peajes = excluded.evitar_peajes,
                    mcp_profile_policy = excluded.mcp_profile_policy,
                    updated_at = excluded.updated_at
                """,
                (
                    stored_cols["territorio"],
                    stored_cols["bono_social"],
                    stored_cols["carburante"],
                    stored_cols["consumo_l_100km"],
                    stored_cols["litros_repostaje"],
                    stored_cols["potencia_p1_kw"],
                    stored_cols["potencia_p2_kw"],
                    stored_cols["bateria_kwh"],
                    stored_cols["consumo_ev_kwh_100km"],
                    stored_cols["potencia_max_dc_kw"],
                    stored_cols["margen_llegada_pct"],
                    stored_cols["deposito_litros"],
                    stored_cols["margen_reserva_pct"],
                    stored_cols["excluir_low_cost"],
                    stored_cols["solo_primeras_marcas"],
                    stored_cols["marcas_preferidas"],
                    stored_cols["marcas_excluidas"],
                    stored_cols["descuentos_marca"],
                    stored_cols["evitar_peajes"],
                    resolved_policy,
                    now_iso,
                ),
            )
        return self.get_user_profile()

    def set_mcp_profile_policy(self, policy: McpProfilePolicy) -> ProfileSnapshot:
        """Persiste únicamente la política MCP preservando el resto del perfil."""
        return self.upsert_user_profile({}, mcp_profile_policy=policy)

    def reset_user_profile(self) -> ProfileSnapshot:
        """Elimina el perfil guardado devolviendo los valores por defecto de fábrica."""
        with self._connection() as conn:
            conn.execute("DELETE FROM user_profile WHERE id = 1")
        return factory_profile_snapshot()

    def save_telco_optimization(
        self,
        *,
        request_json: str,
        best_annual_eur: Decimal,
        savings_annual_eur: Decimal,
        strategy: str,
        catalog_source: str,
    ) -> int:
        """Guarda un resultado de optimización telco verificando ausencia de PII."""
        assert_no_pii(request_json, context="sqlite:telco_request")
        created_at = datetime.now(UTC).isoformat()
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO telco_optimizations (
                    created_at,
                    request_json,
                    best_annual_eur,
                    savings_annual_eur,
                    strategy,
                    catalog_source
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    request_json,
                    str(best_annual_eur),
                    str(savings_annual_eur),
                    strategy,
                    catalog_source,
                ),
            )
            return int(cur.lastrowid or 0)

    def list_telco_optimizations(self, limit: int = 20) -> list[dict[str, Any]]:
        """Devuelve el historial reciente de optimizaciones telco ordenadas desc."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, request_json, best_annual_eur,
                       savings_annual_eur, strategy, catalog_source
                FROM telco_optimizations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def save_euribor_cache(
        self,
        series_code: str,
        snapshot: Any,
        *,
        fetched_at: datetime | None = None,
    ) -> None:
        """Persiste una fila compacta de referencia Euríbor 12M en `cache_euribor`."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        latest_date_str = (
            snapshot.latest_daily_date.isoformat()
            if snapshot.latest_daily_date is not None
            else None
        )
        latest_pct_str = (
            str(snapshot.latest_daily_pct) if snapshot.latest_daily_pct is not None else None
        )
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO cache_euribor (
                    series_code, rate_pct, reference_period,
                    latest_daily_pct, latest_daily_date, source, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_code) DO UPDATE SET
                    rate_pct = excluded.rate_pct,
                    reference_period = excluded.reference_period,
                    latest_daily_pct = excluded.latest_daily_pct,
                    latest_daily_date = excluded.latest_daily_date,
                    source = excluded.source,
                    fetched_at = excluded.fetched_at
                """,
                (
                    series_code,
                    str(snapshot.rate_pct),
                    snapshot.reference_period,
                    latest_pct_str,
                    latest_date_str,
                    snapshot.source,
                    ts.isoformat(),
                ),
            )

    def _row_to_euribor(self, row: sqlite3.Row, *, source_override: str) -> tuple[Any, datetime]:
        from peseta_core.mortgage.models import EuriborSnapshot

        fetched_dt = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        latest_date_raw = row["latest_daily_date"]
        latest_pct_raw = row["latest_daily_pct"]
        snap = EuriborSnapshot(
            rate_pct=Decimal(str(row["rate_pct"])),
            reference_period=str(row["reference_period"]),
            latest_daily_pct=Decimal(str(latest_pct_raw)) if latest_pct_raw is not None else None,
            latest_daily_date=(
                date.fromisoformat(str(latest_date_raw)) if latest_date_raw is not None else None
            ),
            source=source_override,  # type: ignore[arg-type]
            verified_at=fetched_dt.date(),
            source_url="https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv",
        )
        return snap, fetched_dt

    def get_cached_euribor(
        self,
        series_code: str,
        *,
        now_utc: datetime | None = None,
        ttl_hours: int = 24,
    ) -> tuple[Any, datetime] | None:
        """Devuelve Euríbor 12M en caché local si no ha superado `ttl_hours`."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT rate_pct, reference_period, latest_daily_pct,
                       latest_daily_date, source, fetched_at
                FROM cache_euribor
                WHERE series_code = ?
                """,
                (series_code,),
            ).fetchone()
        if row is None:
            return None
        fetched_dt = datetime.fromisoformat(str(row["fetched_at"])).astimezone(UTC)
        now_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
        if now_dt - fetched_dt > timedelta(hours=ttl_hours):
            return None
        stored_src = str(row["source"])
        override = "bde_mirror" if stored_src == "bde_mirror" else "bde_live:cache"
        return self._row_to_euribor(row, source_override=override)

    def get_stale_euribor_cache(self, series_code: str) -> tuple[Any, datetime] | None:
        """Devuelve la última referencia Euríbor 12M guardada aunque haya caducado."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT rate_pct, reference_period, latest_daily_pct,
                       latest_daily_date, source, fetched_at
                FROM cache_euribor
                WHERE series_code = ?
                """,
                (series_code,),
            ).fetchone()
        if row is None:
            return None
        stored_src = str(row["source"])
        override = "bde_mirror" if stored_src == "bde_mirror" else "bde_live:stale_cache"
        return self._row_to_euribor(row, source_override=override)
