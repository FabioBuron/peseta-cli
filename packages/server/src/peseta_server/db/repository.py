"""Contratos de repositorio y adaptador PostgreSQL/PostGIS para peseta-server."""

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.resources import files
from typing import Any, Literal, Protocol

import asyncpg
from pydantic import BaseModel, Field

from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.fuel.models import FuelType
from peseta_core.gas.models import GasPricingMode, GasTariffType


def load_schema_sql() -> str:
    """Carga el DDL SQL embebido en el paquete peseta-server."""
    return files("peseta_server.db").joinpath("schema.sql").read_text(encoding="utf-8")


class DbHealthSnapshot(BaseModel):
    """Estado de frescura de datos públicos en base de datos."""

    db_ok: bool
    last_pvpc_at: datetime | None = None
    last_miteco_at: datetime | None = None
    cnmc_lkg_at: datetime | None = None
    cnmc_last_status: Literal["valid", "rejected"] | None = None
    cnmc_last_error: str | None = None
    electricity_tariffs_count: int = 0
    electricity_source: str | None = None
    gas_lkg_at: datetime | None = None
    gas_last_status: Literal["valid", "rejected"] | None = None
    gas_last_error: str | None = None
    gas_tariffs_count: int = 0
    gas_source: str | None = None


class PvpcRow(BaseModel):
    """Fila horaria PVPC almacenada en pvpc_hourly."""

    ts_utc: datetime
    geo_id: int
    price_eur_kwh: Decimal
    period: Literal["P1", "P2", "P3"]


class CnmcOfferRecord(BaseModel):
    """Oferta validada lista para persistencia en cnmc_offers."""

    offer_id: str
    marketer: str
    tariff_name: str
    mode: Literal["fixed_24h", "three_periods", "indexed"] = "three_periods"
    energy_p1: Decimal
    energy_p2: Decimal
    energy_p3: Decimal
    power_p1_day: Decimal
    power_p2_day: Decimal
    indexed_fee_eur_month: Decimal = Decimal("0")
    permanence_months: int = 0
    conditions_json: dict[str, Any] = Field(default_factory=dict)
    valid_from: date | None = None


class CnmcLkgSnapshot(BaseModel):
    """Snapshot Last-Known-Good activo junto con el estado del último intento."""

    snapshot_id: int
    fetched_at: datetime
    source: str = "curated_fallback"
    offer_count: int
    offers: list[CnmcOfferRecord]
    last_attempt_status: Literal["valid", "rejected"] = "valid"
    last_attempt_error: str | None = None


class GasOfferRecord(BaseModel):
    """Oferta de gas validada lista para persistencia en gas_tariff_offers."""

    offer_id: str
    marketer: str
    tariff_name: str
    tariff_type: GasTariffType
    pricing_mode: GasPricingMode = "fija"
    toll: GasToll
    fixed_eur_month: Decimal | None = None
    fixed_eur_day: Decimal | None = None
    variable_eur_kwh: Decimal
    permanence_months: int = 0
    conditions_json: dict[str, Any] = Field(default_factory=dict)
    valid_from: date | None = None


class GasLkgSnapshot(BaseModel):
    """Snapshot Last-Known-Good activo del catálogo de tarifas de Gas Natural."""

    snapshot_id: int
    fetched_at: datetime
    source: str = "curated_fallback"
    offer_count: int
    offers: list[GasOfferRecord]
    last_attempt_status: Literal["valid", "rejected"] = "valid"
    last_attempt_error: str | None = None


class MitecoStationRecord(BaseModel):
    """Estación normalizada procedente del feed MITECO."""

    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str = ""
    schedule: str = "L-D: 24H"
    lat: float
    lon: float
    latest_prices: dict[str, str]
    updated_at: datetime


class CorridorStation(BaseModel):
    """Estación devuelta por la consulta espacial del corredor PostGIS."""

    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str
    schedule: str
    lat: float
    lon: float
    price_eur_l: Decimal
    route_progress: Decimal
    distance_from_origin_km: Decimal
    segment_azimuth_deg: float | None = None


class GeocodeCacheEntry(BaseModel):
    """Entrada persistente en geocode_cache."""

    query_norm: str
    lat: float
    lon: float
    display_name: str
    provider: str
    expires_at: datetime


class ServerRepository(Protocol):
    """Puerto asíncrono de persistencia para API, workers y routing."""

    async def ensure_schema(self) -> None: ...

    async def get_health(self) -> DbHealthSnapshot: ...

    async def upsert_pvpc_rows(self, rows: Sequence[PvpcRow]) -> int: ...

    async def get_pvpc_rows(
        self,
        geo_id: int,
        start_utc: datetime,
        end_utc: datetime,
    ) -> list[PvpcRow]: ...

    async def record_cnmc_valid_snapshot(
        self,
        offers: Sequence[CnmcOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int: ...

    async def record_cnmc_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int: ...

    async def get_active_cnmc_lkg(self) -> CnmcLkgSnapshot | None: ...

    async def record_gas_valid_snapshot(
        self,
        offers: Sequence[GasOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int: ...

    async def record_gas_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int: ...

    async def get_active_gas_lkg(self, *, toll: GasToll | None = None) -> GasLkgSnapshot | None: ...

    async def upsert_miteco_stations(
        self,
        stations: Sequence[MitecoStationRecord],
        recorded_date: date,
    ) -> int: ...

    async def query_corridor_stations(
        self,
        route_linestring_wkt: str,
        fuel_type: FuelType,
        corridor_radius_m: int,
        base_distance_km: Decimal,
        limit: int = 30,
    ) -> tuple[list[CorridorStation], Decimal | None, datetime | None]: ...

    async def get_geocode_cache(
        self,
        query_norm: str,
        *,
        now_utc: datetime | None = None,
    ) -> GeocodeCacheEntry | None: ...

    async def put_geocode_cache(self, entry: GeocodeCacheEntry) -> None: ...


class PostgresServerRepository:
    """Implementación PostgreSQL + PostGIS usando asyncpg.Pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def ensure_schema(self) -> None:
        """Ejecuta el DDL idempotente de PostgreSQL + PostGIS."""
        ddl = load_schema_sql()
        async with self.pool.acquire() as conn:
            await conn.execute(ddl)

    async def get_health(self) -> DbHealthSnapshot:
        """Consulta frescura de tablas públicas y estado de snapshots LKG."""
        async with self.pool.acquire() as conn:
            pvpc_ts = await conn.fetchval("SELECT MAX(ts_utc) FROM pvpc_hourly")
            miteco_ts = await conn.fetchval("SELECT MAX(updated_at) FROM fuel_stations")
            lkg_row = await conn.fetchrow(
                "SELECT fetched_at, offer_count, source FROM cnmc_snapshots "
                "WHERE is_lkg = TRUE LIMIT 1"
            )
            last_row = await conn.fetchrow(
                "SELECT status, error_detail FROM cnmc_snapshots ORDER BY snapshot_id DESC LIMIT 1"
            )
            gas_lkg_row = await conn.fetchrow(
                "SELECT fetched_at, offer_count, source FROM gas_tariff_snapshots "
                "WHERE is_lkg = TRUE LIMIT 1"
            )
            gas_last_row = await conn.fetchrow(
                "SELECT status, error_detail FROM gas_tariff_snapshots "
                "ORDER BY snapshot_id DESC LIMIT 1"
            )
            lkg_map = dict(lkg_row) if lkg_row else {}
            gas_lkg_map = dict(gas_lkg_row) if gas_lkg_row else {}
        return DbHealthSnapshot(
            db_ok=True,
            last_pvpc_at=pvpc_ts,
            last_miteco_at=miteco_ts,
            cnmc_lkg_at=lkg_map.get("fetched_at"),
            cnmc_last_status=last_row["status"] if last_row else None,
            cnmc_last_error=last_row["error_detail"] if last_row else None,
            electricity_tariffs_count=int(lkg_map.get("offer_count") or 0),
            electricity_source=(
                str(lkg_map["source"]) if lkg_map.get("source") is not None else None
            ),
            gas_lkg_at=gas_lkg_map.get("fetched_at"),
            gas_last_status=gas_last_row["status"] if gas_last_row else None,
            gas_last_error=gas_last_row["error_detail"] if gas_last_row else None,
            gas_tariffs_count=int(gas_lkg_map.get("offer_count") or 0),
            gas_source=(
                str(gas_lkg_map["source"]) if gas_lkg_map.get("source") is not None else None
            ),
        )

    async def upsert_pvpc_rows(self, rows: Sequence[PvpcRow]) -> int:
        """Inserta o actualiza series horarias PVPC."""
        if not rows:
            return 0
        records = [(r.ts_utc, r.geo_id, r.price_eur_kwh, r.period) for r in rows]
        async with self.pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO pvpc_hourly (ts_utc, geo_id, price_eur_kwh, period)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (ts_utc, geo_id) DO UPDATE SET
                    price_eur_kwh = EXCLUDED.price_eur_kwh,
                    period = EXCLUDED.period
                """,
                records,
            )
        return len(records)

    async def get_pvpc_rows(
        self,
        geo_id: int,
        start_utc: datetime,
        end_utc: datetime,
    ) -> list[PvpcRow]:
        """Recupera registros PVPC ordenados cronológicamente."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT ts_utc, geo_id, price_eur_kwh, period
                FROM pvpc_hourly
                WHERE geo_id = $1 AND ts_utc >= $2 AND ts_utc <= $3
                ORDER BY ts_utc ASC
                """,
                geo_id,
                start_utc,
                end_utc,
            )
        return [
            PvpcRow(
                ts_utc=row["ts_utc"],
                geo_id=int(row["geo_id"]),
                price_eur_kwh=Decimal(str(row["price_eur_kwh"])),
                period=str(row["period"]).strip(),  # type: ignore[arg-type]
            )
            for row in rows
        ]

    async def record_cnmc_valid_snapshot(
        self,
        offers: Sequence[CnmcOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int:
        """Promociona atómicamente un nuevo snapshot CNMC como is_lkg = TRUE."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("UPDATE cnmc_snapshots SET is_lkg = FALSE WHERE is_lkg = TRUE")
            snapshot_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO cnmc_snapshots (fetched_at, status, offer_count, is_lkg, source)
                    VALUES ($1, 'valid', $2, TRUE, $3)
                    RETURNING snapshot_id
                    """,
                    ts,
                    len(offers),
                    source,
                )
            )
            offer_rows = [
                (
                    snapshot_id,
                    o.offer_id,
                    o.marketer,
                    o.tariff_name,
                    o.mode,
                    o.energy_p1,
                    o.energy_p2,
                    o.energy_p3,
                    o.power_p1_day,
                    o.power_p2_day,
                    o.indexed_fee_eur_month,
                    o.permanence_months,
                    json.dumps(o.conditions_json),
                    o.valid_from,
                )
                for o in offers
            ]
            await conn.executemany(
                """
                INSERT INTO cnmc_offers (
                    snapshot_id, offer_id, marketer, tariff_name, mode,
                    energy_p1, energy_p2, energy_p3, power_p1_day, power_p2_day,
                    indexed_fee_eur_month, permanence_months, conditions_json, valid_from
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13::jsonb, $14)
                """,
                offer_rows,
            )
        return snapshot_id

    async def record_cnmc_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int:
        """Registra un intento fallido de ingesta CNMC sin tocar el snapshot LKG vigente."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        async with self.pool.acquire() as conn:
            snapshot_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO cnmc_snapshots (
                        fetched_at, status, offer_count, is_lkg, error_detail
                    )
                    VALUES ($1, 'rejected', $2, FALSE, $3)
                    RETURNING snapshot_id
                    """,
                    ts,
                    offer_count,
                    error_detail,
                )
            )
        return snapshot_id

    async def get_active_cnmc_lkg(self) -> CnmcLkgSnapshot | None:
        """Devuelve el snapshot LKG activo y señala si la última ingesta fue rechazada."""
        async with self.pool.acquire() as conn:
            lkg = await conn.fetchrow(
                """
                SELECT snapshot_id, fetched_at, source, offer_count
                FROM cnmc_snapshots
                WHERE is_lkg = TRUE
                LIMIT 1
                """
            )
            if lkg is None:
                return None
            last_attempt = await conn.fetchrow(
                """
                SELECT status, error_detail
                FROM cnmc_snapshots
                ORDER BY snapshot_id DESC
                LIMIT 1
                """
            )
            rows = await conn.fetch(
                """
                SELECT offer_id, marketer, tariff_name, mode,
                       energy_p1, energy_p2, energy_p3, power_p1_day, power_p2_day,
                       indexed_fee_eur_month, permanence_months, conditions_json, valid_from
                FROM cnmc_offers
                WHERE snapshot_id = $1
                ORDER BY offer_id ASC
                """,
                lkg["snapshot_id"],
            )

        offers: list[CnmcOfferRecord] = []
        for raw_row in rows:
            row = dict(raw_row)
            offers.append(
                CnmcOfferRecord(
                    offer_id=str(row["offer_id"]),
                    marketer=str(row["marketer"]),
                    tariff_name=str(row["tariff_name"]),
                    mode=row["mode"],
                    energy_p1=Decimal(str(row["energy_p1"])),
                    energy_p2=Decimal(str(row["energy_p2"])),
                    energy_p3=Decimal(str(row["energy_p3"])),
                    power_p1_day=Decimal(str(row["power_p1_day"])),
                    power_p2_day=Decimal(str(row["power_p2_day"])),
                    indexed_fee_eur_month=Decimal(str(row["indexed_fee_eur_month"])),
                    permanence_months=int(row.get("permanence_months") or 0),
                    conditions_json=(
                        json.loads(row["conditions_json"])
                        if isinstance(row["conditions_json"], str)
                        else dict(row["conditions_json"])
                    ),
                    valid_from=row["valid_from"],
                )
            )
        lkg_dict = dict(lkg)
        return CnmcLkgSnapshot(
            snapshot_id=int(lkg_dict["snapshot_id"]),
            fetched_at=lkg_dict["fetched_at"],
            source=str(lkg_dict.get("source") or "curated_fallback"),
            offer_count=int(lkg_dict["offer_count"]),
            offers=offers,
            last_attempt_status=last_attempt["status"] if last_attempt else "valid",
            last_attempt_error=last_attempt["error_detail"] if last_attempt else None,
        )

    async def record_gas_valid_snapshot(
        self,
        offers: Sequence[GasOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int:
        """Promociona atómicamente un nuevo snapshot LKG de tarifas de Gas Natural."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("UPDATE gas_tariff_snapshots SET is_lkg = FALSE WHERE is_lkg = TRUE")
            snapshot_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO gas_tariff_snapshots (
                        fetched_at, status, source, offer_count, is_lkg
                    )
                    VALUES ($1, 'valid', $2, $3, TRUE)
                    RETURNING snapshot_id
                    """,
                    ts,
                    source,
                    len(offers),
                )
            )
            offer_rows = [
                (
                    snapshot_id,
                    o.offer_id,
                    o.marketer,
                    o.tariff_name,
                    o.tariff_type,
                    o.pricing_mode,
                    o.toll,
                    o.fixed_eur_month,
                    o.fixed_eur_day,
                    o.variable_eur_kwh,
                    o.permanence_months,
                    json.dumps(o.conditions_json),
                    o.valid_from,
                )
                for o in offers
            ]
            await conn.executemany(
                """
                INSERT INTO gas_tariff_offers (
                    snapshot_id, offer_id, marketer, tariff_name, tariff_type,
                    pricing_mode, toll, fixed_eur_month, fixed_eur_day,
                    variable_eur_kwh, permanence_months, conditions_json, valid_from
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb, $13)
                """,
                offer_rows,
            )
        return snapshot_id

    async def record_gas_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int:
        """Registra un intento fallido de ingesta de gas preservando el snapshot LKG vigente."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        async with self.pool.acquire() as conn:
            snapshot_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO gas_tariff_snapshots (
                        fetched_at, status, offer_count, is_lkg, error_detail
                    )
                    VALUES ($1, 'rejected', $2, FALSE, $3)
                    RETURNING snapshot_id
                    """,
                    ts,
                    offer_count,
                    error_detail,
                )
            )
        return snapshot_id

    async def get_active_gas_lkg(self, *, toll: GasToll | None = None) -> GasLkgSnapshot | None:
        """Devuelve el snapshot LKG activo de tarifas de gas filtrado opcionalmente por peaje."""
        async with self.pool.acquire() as conn:
            lkg = await conn.fetchrow(
                """
                SELECT snapshot_id, fetched_at, source, offer_count
                FROM gas_tariff_snapshots
                WHERE is_lkg = TRUE
                LIMIT 1
                """
            )
            if lkg is None:
                return None
            last_attempt = await conn.fetchrow(
                """
                SELECT status, error_detail
                FROM gas_tariff_snapshots
                ORDER BY snapshot_id DESC
                LIMIT 1
                """
            )
            if toll is not None:
                rows = await conn.fetch(
                    """
                    SELECT offer_id, marketer, tariff_name, tariff_type, pricing_mode,
                           toll, fixed_eur_month, fixed_eur_day, variable_eur_kwh,
                           permanence_months, conditions_json, valid_from
                    FROM gas_tariff_offers
                    WHERE snapshot_id = $1 AND toll = $2
                    ORDER BY offer_id ASC
                    """,
                    lkg["snapshot_id"],
                    toll,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT offer_id, marketer, tariff_name, tariff_type, pricing_mode,
                           toll, fixed_eur_month, fixed_eur_day, variable_eur_kwh,
                           permanence_months, conditions_json, valid_from
                    FROM gas_tariff_offers
                    WHERE snapshot_id = $1
                    ORDER BY offer_id ASC
                    """,
                    lkg["snapshot_id"],
                )

        offers = [
            GasOfferRecord(
                offer_id=str(row["offer_id"]),
                marketer=str(row["marketer"]),
                tariff_name=str(row["tariff_name"]),
                tariff_type=row["tariff_type"],
                pricing_mode=row["pricing_mode"],
                toll=row["toll"],
                fixed_eur_month=(
                    Decimal(str(row["fixed_eur_month"]))
                    if row["fixed_eur_month"] is not None
                    else None
                ),
                fixed_eur_day=(
                    Decimal(str(row["fixed_eur_day"])) if row["fixed_eur_day"] is not None else None
                ),
                variable_eur_kwh=Decimal(str(row["variable_eur_kwh"])),
                permanence_months=int(row["permanence_months"] or 0),
                conditions_json=(
                    json.loads(row["conditions_json"])
                    if isinstance(row["conditions_json"], str)
                    else dict(row["conditions_json"])
                ),
                valid_from=row["valid_from"],
            )
            for row in rows
        ]
        return GasLkgSnapshot(
            snapshot_id=int(lkg["snapshot_id"]),
            fetched_at=lkg["fetched_at"],
            source=str(lkg["source"] or "curated_fallback"),
            offer_count=len(offers) if toll is not None else int(lkg["offer_count"]),
            offers=offers,
            last_attempt_status=last_attempt["status"] if last_attempt else "valid",
            last_attempt_error=last_attempt["error_detail"] if last_attempt else None,
        )

    async def upsert_miteco_stations(
        self,
        stations: Sequence[MitecoStationRecord],
        recorded_date: date,
    ) -> int:
        """Actualiza fuel_stations (geog WGS84) e historifica en fuel_prices_history."""
        if not stations:
            return 0
        station_rows = [
            (
                s.station_id,
                s.rotulo,
                s.municipality,
                s.province,
                s.address,
                s.schedule,
                s.lon,
                s.lat,
                json.dumps(s.latest_prices),
                s.updated_at,
            )
            for s in stations
        ]
        history_rows = [
            (s.station_id, recorded_date, fuel_type, Decimal(price_str))
            for s in stations
            for fuel_type, price_str in s.latest_prices.items()
        ]
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.executemany(
                    """
                    INSERT INTO fuel_stations (
                        station_id, rotulo, municipality, province, address,
                        schedule, geog, latest_prices, updated_at
                    )
                    VALUES (
                        $1, $2, $3, $4, $5, $6,
                        ST_SetSRID(ST_MakePoint($7, $8), 4326)::geography,
                        $9::jsonb, $10
                    )
                    ON CONFLICT (station_id) DO UPDATE SET
                        rotulo = EXCLUDED.rotulo,
                        municipality = EXCLUDED.municipality,
                        province = EXCLUDED.province,
                        address = EXCLUDED.address,
                        schedule = EXCLUDED.schedule,
                        geog = EXCLUDED.geog,
                        latest_prices = EXCLUDED.latest_prices,
                        updated_at = EXCLUDED.updated_at
                    """,
                    station_rows,
                )
                await conn.executemany(
                    """
                    INSERT INTO fuel_prices_history (
                        station_id, recorded_date, fuel_type, price_eur_l
                    )
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (station_id, recorded_date, fuel_type) DO UPDATE SET
                        price_eur_l = EXCLUDED.price_eur_l
                    """,
                    history_rows,
                )
            await conn.execute("ANALYZE fuel_stations")
        return len(station_rows)

    async def query_corridor_stations(
        self,
        route_linestring_wkt: str,
        fuel_type: FuelType,
        corridor_radius_m: int,
        base_distance_km: Decimal,
        limit: int = 30,
    ) -> tuple[list[CorridorStation], Decimal | None, datetime | None]:
        """Filtra estaciones del corredor en PostGIS usando ::geometry y plan custom."""
        sql = """
        WITH route AS (
            SELECT ST_Simplify(ST_GeomFromText($1, 4326), 0.0002) AS geom
        ),
        corridor AS (
            SELECT
                fs.station_id,
                fs.rotulo,
                fs.municipality,
                fs.province,
                fs.address,
                COALESCE(fs.schedule, 'L-D: 24H') AS schedule,
                fs.geog::geometry AS pt,
                (fs.latest_prices ->> $2)::numeric AS price_eur_l,
                fs.updated_at,
                AVG((fs.latest_prices ->> $2)::numeric) OVER () AS corridor_avg_price
            FROM fuel_stations fs, route
            WHERE (fs.latest_prices ? $2)
              AND (fs.latest_prices ->> $2)::numeric > 0
              AND ST_DWithin(fs.geog, route.geom::geography, $3)
            ORDER BY price_eur_l ASC
            LIMIT $4
        ),
        located AS (
            SELECT
                c.*,
                ST_LineLocatePoint(route.geom, c.pt) AS route_progress
            FROM corridor c, route
        )
        SELECT
            l.station_id,
            l.rotulo,
            l.municipality,
            l.province,
            l.address,
            l.schedule,
            ST_Y(l.pt) AS lat,
            ST_X(l.pt) AS lon,
            l.price_eur_l,
            l.route_progress,
            DEGREES(
                ST_Azimuth(
                    ST_LineInterpolatePoint(
                        route.geom,
                        GREATEST(0.0, l.route_progress - 0.005)
                    ),
                    ST_LineInterpolatePoint(
                        route.geom,
                        LEAST(1.0, l.route_progress + 0.005)
                    )
                )
            ) AS segment_azimuth_deg,
            l.updated_at,
            l.corridor_avg_price
        FROM located l, route
        ORDER BY l.price_eur_l ASC, l.route_progress ASC
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(sql, route_linestring_wkt, fuel_type, corridor_radius_m, limit)

        if not rows:
            return [], None, None

        stations: list[CorridorStation] = []
        freshness: datetime | None = None
        for row in rows:
            progress = Decimal(str(row["route_progress"])).quantize(Decimal("0.0001"))
            dist_km = (base_distance_km * progress).quantize(Decimal("0.1"))
            updated_at = row["updated_at"]
            if freshness is None or (updated_at is not None and updated_at > freshness):
                freshness = updated_at
            az = row["segment_azimuth_deg"]
            stations.append(
                CorridorStation(
                    station_id=str(row["station_id"]),
                    rotulo=str(row["rotulo"]),
                    municipality=str(row["municipality"]),
                    province=str(row["province"]),
                    address=str(row["address"]),
                    schedule=str(row["schedule"]),
                    lat=float(row["lat"]),
                    lon=float(row["lon"]),
                    price_eur_l=Decimal(str(row["price_eur_l"])),
                    route_progress=progress,
                    distance_from_origin_km=dist_km,
                    segment_azimuth_deg=float(az) if az is not None else None,
                )
            )

        avg_raw = rows[0]["corridor_avg_price"]
        avg_price = (
            Decimal(str(avg_raw))
            if avg_raw is not None
            else sum((s.price_eur_l for s in stations), Decimal("0")) / Decimal(len(stations))
        )
        return stations, avg_price.quantize(Decimal("0.0001")), freshness

    async def get_geocode_cache(
        self,
        query_norm: str,
        *,
        now_utc: datetime | None = None,
    ) -> GeocodeCacheEntry | None:
        """Recupera una coordenada cacheada si no ha expirado."""
        now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT query_norm, lat, lon, display_name, provider, expires_at
                FROM geocode_cache
                WHERE query_norm = $1 AND expires_at > $2
                """,
                query_norm,
                now,
            )
        if row is None:
            return None
        return GeocodeCacheEntry(
            query_norm=str(row["query_norm"]),
            lat=float(row["lat"]),
            lon=float(row["lon"]),
            display_name=str(row["display_name"]),
            provider=str(row["provider"]),
            expires_at=row["expires_at"],
        )

    async def put_geocode_cache(self, entry: GeocodeCacheEntry) -> None:
        """Guarda o renueva una entrada en geocode_cache."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO geocode_cache (query_norm, lat, lon, display_name, provider, expires_at)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (query_norm) DO UPDATE SET
                    lat = EXCLUDED.lat,
                    lon = EXCLUDED.lon,
                    display_name = EXCLUDED.display_name,
                    provider = EXCLUDED.provider,
                    expires_at = EXCLUDED.expires_at
                """,
                entry.query_norm,
                entry.lat,
                entry.lon,
                entry.display_name,
                entry.provider,
                entry.expires_at,
            )
