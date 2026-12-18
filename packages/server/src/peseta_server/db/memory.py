"""Implementación en memoria de ServerRepository para tests unitarios y de regresión."""

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.fuel.models import FuelType
from peseta_server.db.repository import (
    CnmcLkgSnapshot,
    CnmcOfferRecord,
    CorridorStation,
    DbHealthSnapshot,
    GasLkgSnapshot,
    GasOfferRecord,
    GeocodeCacheEntry,
    MitecoStationRecord,
    PvpcRow,
)

_EARTH_RADIUS_M = 6_371_000.0


def _parse_linestring_wkt(wkt: str) -> list[tuple[float, float]]:
    """Convierte 'LINESTRING(lon lat, ...)' en lista de (lat, lon)."""
    cleaned = wkt.strip()
    if not cleaned.upper().startswith("LINESTRING"):
        raise ValueError(f"WKT inválido: {wkt!r}")
    inner = cleaned[cleaned.find("(") + 1 : cleaned.rfind(")")]
    coords: list[tuple[float, float]] = []
    for part in inner.split(","):
        lon_str, lat_str = part.strip().split()
        coords.append((float(lat_str), float(lon_str)))
    return coords


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia geodésica aproximada en metros entre dos coordenadas WGS84."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _project_point_onto_polyline(
    lat: float,
    lon: float,
    polyline: list[tuple[float, float]],
) -> tuple[float, float, float]:
    """Calcula (distancia_m, progreso_0_1, azimuth_deg) de un punto respecto a la ruta."""
    if len(polyline) < 2:
        p_lat, p_lon = polyline[0]
        return _haversine_m(lat, lon, p_lat, p_lon), 0.0, 0.0

    seg_lengths = [
        _haversine_m(polyline[i][0], polyline[i][1], polyline[i + 1][0], polyline[i + 1][1])
        for i in range(len(polyline) - 1)
    ]
    total_len = sum(seg_lengths) or 1.0

    best_dist = float("inf")
    best_progress = 0.0
    best_az = 0.0
    cum_len = 0.0

    for idx, seg_len in enumerate(seg_lengths):
        a_lat, a_lon = polyline[idx]
        b_lat, b_lon = polyline[idx + 1]
        # Proyección plana local suficiente para calcular t en [0, 1] y distancia haversine
        cos_lat = math.cos(math.radians((a_lat + b_lat) / 2.0))
        dx = (b_lon - a_lon) * cos_lat
        dy = b_lat - a_lat
        denom = dx * dx + dy * dy
        if denom == 0:
            t = 0.0
        else:
            px = (lon - a_lon) * cos_lat
            py = lat - a_lat
            t = max(0.0, min(1.0, (px * dx + py * dy) / denom))

        proj_lat = a_lat + t * (b_lat - a_lat)
        proj_lon = a_lon + t * (b_lon - a_lon)
        dist = _haversine_m(lat, lon, proj_lat, proj_lon)
        if dist < best_dist:
            best_dist = dist
            best_progress = (cum_len + t * seg_len) / total_len
            best_az = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
        cum_len += seg_len

    return best_dist, best_progress, best_az


class InMemoryServerRepository:
    """Repositorio en memoria con semántica fiel a PostGIS y CNMC LKG."""

    def __init__(self) -> None:
        self._pvpc: dict[tuple[datetime, int], PvpcRow] = {}
        self._snapshots: list[
            tuple[int, datetime, Literal["valid", "rejected"], str, int, bool, str | None]
        ] = []
        self._offers_by_snapshot: dict[int, list[CnmcOfferRecord]] = {}
        self._next_snapshot_id = 1
        self._gas_snapshots: list[
            tuple[int, datetime, Literal["valid", "rejected"], str, int, bool, str | None]
        ] = []
        self._gas_offers_by_snapshot: dict[int, list[GasOfferRecord]] = {}
        self._next_gas_snapshot_id = 1
        self._stations: dict[str, MitecoStationRecord] = {}
        self._price_history: dict[tuple[str, date, str], Decimal] = {}
        self._geocode_cache: dict[str, GeocodeCacheEntry] = {}

    async def ensure_schema(self) -> None:
        """No requiere DDL en memoria."""
        return None

    async def get_health(self) -> DbHealthSnapshot:
        """Devuelve frescura agregada del estado en memoria."""
        last_pvpc = max((row.ts_utc for row in self._pvpc.values()), default=None)
        last_miteco = max((s.updated_at for s in self._stations.values()), default=None)
        lkg_row = next((s for s in self._snapshots if s[5]), None)
        last_row = self._snapshots[-1] if self._snapshots else None
        gas_lkg = next((s for s in self._gas_snapshots if s[5]), None)
        gas_last = self._gas_snapshots[-1] if self._gas_snapshots else None
        return DbHealthSnapshot(
            db_ok=True,
            last_pvpc_at=last_pvpc,
            last_miteco_at=last_miteco,
            cnmc_lkg_at=lkg_row[1] if lkg_row else None,
            cnmc_last_status=last_row[2] if last_row else None,
            cnmc_last_error=last_row[6] if last_row else None,
            electricity_tariffs_count=lkg_row[4] if lkg_row else 0,
            electricity_source=lkg_row[3] if lkg_row else None,
            gas_lkg_at=gas_lkg[1] if gas_lkg else None,
            gas_last_status=gas_last[2] if gas_last else None,
            gas_last_error=gas_last[6] if gas_last else None,
            gas_tariffs_count=gas_lkg[4] if gas_lkg else 0,
            gas_source=gas_lkg[3] if gas_lkg else None,
        )

    async def upsert_pvpc_rows(self, rows: Sequence[PvpcRow]) -> int:
        """Guarda filas PVPC en memoria."""
        for row in rows:
            self._pvpc[(row.ts_utc.astimezone(UTC), row.geo_id)] = row
        return len(rows)

    async def get_pvpc_rows(
        self,
        geo_id: int,
        start_utc: datetime,
        end_utc: datetime,
    ) -> list[PvpcRow]:
        """Devuelve filas PVPC ordenadas por ts_utc."""
        s_utc = start_utc.astimezone(UTC)
        e_utc = end_utc.astimezone(UTC)
        matched = [
            row
            for row in self._pvpc.values()
            if row.geo_id == geo_id and s_utc <= row.ts_utc.astimezone(UTC) <= e_utc
        ]
        matched.sort(key=lambda r: r.ts_utc)
        return matched

    async def record_cnmc_valid_snapshot(
        self,
        offers: Sequence[CnmcOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int:
        """Promociona un nuevo snapshot LKG desactivando el anterior."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        snap_id = self._next_snapshot_id
        self._next_snapshot_id += 1
        self._snapshots = [
            (sid, f_at, st, src, cnt, False, err)
            for sid, f_at, st, src, cnt, _, err in self._snapshots
        ]
        self._snapshots.append((snap_id, ts, "valid", source, len(offers), True, None))
        self._offers_by_snapshot[snap_id] = list(offers)
        return snap_id

    async def record_cnmc_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int:
        """Registra snapshot rechazado preservando intacto is_lkg = TRUE."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        snap_id = self._next_snapshot_id
        self._next_snapshot_id += 1
        self._snapshots.append(
            (snap_id, ts, "rejected", "cnmc_live", offer_count, False, error_detail)
        )
        return snap_id

    async def get_active_cnmc_lkg(self) -> CnmcLkgSnapshot | None:
        """Devuelve el snapshot LKG activo junto con el estado del último intento."""
        lkg = next((s for s in self._snapshots if s[5]), None)
        if lkg is None:
            return None
        last_row = self._snapshots[-1]
        return CnmcLkgSnapshot(
            snapshot_id=lkg[0],
            fetched_at=lkg[1],
            source=lkg[3],
            offer_count=lkg[4],
            offers=list(self._offers_by_snapshot.get(lkg[0], [])),
            last_attempt_status=last_row[2],
            last_attempt_error=last_row[6],
        )

    async def record_gas_valid_snapshot(
        self,
        offers: Sequence[GasOfferRecord],
        *,
        fetched_at: datetime | None = None,
        source: str = "curated_fallback",
    ) -> int:
        """Promociona un nuevo snapshot LKG de gas desactivando el anterior."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        snap_id = self._next_gas_snapshot_id
        self._next_gas_snapshot_id += 1
        self._gas_snapshots = [
            (sid, f_at, st, src, cnt, False, err)
            for sid, f_at, st, src, cnt, _, err in self._gas_snapshots
        ]
        self._gas_snapshots.append((snap_id, ts, "valid", source, len(offers), True, None))
        self._gas_offers_by_snapshot[snap_id] = list(offers)
        return snap_id

    async def record_gas_rejected_snapshot(
        self,
        error_detail: str,
        *,
        offer_count: int = 0,
        fetched_at: datetime | None = None,
    ) -> int:
        """Registra snapshot de gas rechazado preservando intacto is_lkg = TRUE."""
        ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        snap_id = self._next_gas_snapshot_id
        self._next_gas_snapshot_id += 1
        self._gas_snapshots.append(
            (snap_id, ts, "rejected", "cnmc_live", offer_count, False, error_detail)
        )
        return snap_id

    async def get_active_gas_lkg(self, *, toll: GasToll | None = None) -> GasLkgSnapshot | None:
        """Devuelve el snapshot LKG activo de gas filtrado opcionalmente por peaje."""
        lkg = next((s for s in self._gas_snapshots if s[5]), None)
        if lkg is None:
            return None
        last_row = self._gas_snapshots[-1]
        offers = list(self._gas_offers_by_snapshot.get(lkg[0], []))
        if toll is not None:
            offers = [o for o in offers if o.toll == toll]
        return GasLkgSnapshot(
            snapshot_id=lkg[0],
            fetched_at=lkg[1],
            source=lkg[3],
            offer_count=len(offers) if toll is not None else lkg[4],
            offers=offers,
            last_attempt_status=last_row[2],
            last_attempt_error=last_row[6],
        )

    async def upsert_miteco_stations(
        self,
        stations: Sequence[MitecoStationRecord],
        recorded_date: date,
    ) -> int:
        """Guarda estaciones e histórico diario en memoria."""
        for st in stations:
            self._stations[st.station_id] = st
            for fuel_type, price_str in st.latest_prices.items():
                self._price_history[(st.station_id, recorded_date, fuel_type)] = Decimal(price_str)
        return len(stations)

    async def query_corridor_stations(
        self,
        route_linestring_wkt: str,
        fuel_type: FuelType,
        corridor_radius_m: int,
        base_distance_km: Decimal,
        limit: int = 30,
    ) -> tuple[list[CorridorStation], Decimal | None, datetime | None]:
        """Simula el corredor espacial ST_DWithin + ST_LineLocatePoint en memoria."""
        polyline = _parse_linestring_wkt(route_linestring_wkt)
        matches: list[CorridorStation] = []
        freshness: datetime | None = None

        for st in self._stations.values():
            raw_price = st.latest_prices.get(fuel_type)
            if not raw_price:
                continue
            price = Decimal(raw_price)
            if price <= Decimal("0"):
                continue
            dist_m, progress, az = _project_point_onto_polyline(st.lat, st.lon, polyline)
            if dist_m <= corridor_radius_m:
                prog_dec = Decimal(f"{progress:.4f}")
                dist_km = (base_distance_km * prog_dec).quantize(Decimal("0.1"))
                if freshness is None or st.updated_at > freshness:
                    freshness = st.updated_at
                matches.append(
                    CorridorStation(
                        station_id=st.station_id,
                        rotulo=st.rotulo,
                        municipality=st.municipality,
                        province=st.province,
                        address=st.address,
                        schedule=st.schedule,
                        lat=st.lat,
                        lon=st.lon,
                        price_eur_l=price,
                        route_progress=prog_dec,
                        distance_from_origin_km=dist_km,
                        segment_azimuth_deg=az,
                    )
                )

        if not matches:
            return [], None, None

        avg_price = sum((s.price_eur_l for s in matches), Decimal("0")) / Decimal(len(matches))
        matches.sort(key=lambda item: (item.price_eur_l, item.route_progress))
        limited = matches[:limit]
        return limited, avg_price.quantize(Decimal("0.0001")), freshness

    async def get_geocode_cache(
        self,
        query_norm: str,
        *,
        now_utc: datetime | None = None,
    ) -> GeocodeCacheEntry | None:
        """Devuelve entrada cacheada vigente."""
        now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        entry = self._geocode_cache.get(query_norm)
        if entry is None or entry.expires_at.astimezone(UTC) <= now:
            return None
        return entry

    async def put_geocode_cache(self, entry: GeocodeCacheEntry) -> None:
        """Guarda o actualiza geocode_cache en memoria."""
        self._geocode_cache[entry.query_norm] = entry
