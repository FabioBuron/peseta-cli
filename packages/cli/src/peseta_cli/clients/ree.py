"""Cliente PVPC live para apidatos.ree.es con troceado mensual, caché SQLite y fallback."""

import calendar
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, Field

from peseta_cli import __version__
from peseta_cli.clients.mirror import (
    PVPC_MIRROR_URL,
    download_mirror_json,
    is_mirror_disabled,
)
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import HourlyPricePoint
from peseta_core.fiscal.rules import Territory

PVPC_MIRROR_MAX_COMPRESSED_BYTES = 2 * 1024 * 1024
PVPC_MIRROR_MAX_DECOMPRESSED_BYTES = 12 * 1024 * 1024


def _ree_user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


REE_PVPC_ENDPOINT = "https://apidatos.ree.es/es/datos/mercados/precios-mercados-tiempo-real"


class PvpcFetchResult(BaseModel):
    """Resultado de obtención de serie PVPC horaria con metadatos de frescura y modo."""

    prices: list[HourlyPricePoint] = Field(default_factory=list)
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    geo_id: int | None = None
    geo_limit: str | None = None
    warnings: list[str] = Field(default_factory=list)


def resolve_ree_geo(
    *,
    territory: Territory = "PENINSULA_BALEARES",
    postal_code: str | None = None,
    explicit_territory: str | None = None,
) -> tuple[int, str]:
    """Mapea territorio o código postal al identificador geográfico de apidatos.ree.es."""
    if postal_code:
        prefix = postal_code.strip()[:2]
        if prefix == "07":
            return 8743, "baleares"
        if prefix in {"35", "38"}:
            return 8742, "canarias"
        if prefix == "51":
            return 8744, "ceuta"
        if prefix == "52":
            return 8745, "melilla"
    if explicit_territory:
        norm = explicit_territory.strip().lower()
        if "baleares" in norm or "balears" in norm:
            return 8743, "baleares"
        if "canarias" in norm:
            return 8742, "canarias"
        if "ceuta" in norm:
            return 8744, "ceuta"
        if "melilla" in norm:
            return 8745, "melilla"
        if "peninsul" in norm:
            return 8741, "peninsular"
    if territory == "CANARIAS":
        return 8742, "canarias"
    if territory == "CEUTA":
        return 8744, "ceuta"
    if territory == "MELILLA":
        return 8745, "melilla"
    return 8741, "peninsular"


def chunk_date_range_monthly(start_date: date, end_date: date) -> list[tuple[date, date]]:
    """Trocea [start_date, end_date] en ventanas de mes natural (<= 31 días) para REE."""
    if start_date > end_date:
        raise ValueError(
            f"Rango de fechas inválido para REE: {start_date.isoformat()} > {end_date.isoformat()}."
        )

    chunks: list[tuple[date, date]] = []
    cursor = start_date
    while cursor <= end_date:
        last_dom = calendar.monthrange(cursor.year, cursor.month)[1]
        month_end = date(cursor.year, cursor.month, last_dom)
        chunk_end = min(month_end, end_date)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def _expected_utc_hours(start_date: date, end_date: date) -> set[datetime]:
    """Devuelve todos los instantes horarios UTC reales en [start_date, end_date]."""
    expected: set[datetime] = set()
    cursor = start_date
    while cursor <= end_date:
        for local_dt in hours_in_local_day(cursor, MADRID_TZ):
            expected.add(local_dt.astimezone(UTC))
        cursor += timedelta(days=1)
    return expected


def _parse_ree_pvpc_payload(payload: dict[str, Any]) -> list[HourlyPricePoint]:
    """Extrae precios PVPC (EUR/MWh -> EUR/kWh) del JSON de apidatos.ree.es."""
    included = payload.get("included")
    if not isinstance(included, list) or not included:
        raise ValueError("Respuesta de REE sin series en 'included'.")

    selected: dict[str, Any] | None = None
    for item in included:
        if not isinstance(item, dict):
            continue
        series_id = str(item.get("id") or "")
        attrs = item.get("attributes")
        title = str(attrs.get("title") or "").upper() if isinstance(attrs, dict) else ""
        if series_id == "1001" or "PVPC" in title:
            selected = item
            break

    if selected is None:
        first = included[0]
        if not isinstance(first, dict):
            raise ValueError("Formato inesperado en 'included' de REE.")
        selected = first

    attrs = selected.get("attributes")
    if not isinstance(attrs, dict) or not isinstance(attrs.get("values"), list):
        raise ValueError("Serie REE sin lista 'attributes.values'.")

    points: list[HourlyPricePoint] = []
    for entry in attrs["values"]:
        if not isinstance(entry, dict):
            continue
        raw_dt = entry.get("datetime")
        raw_val = entry.get("value")
        if raw_dt is None or raw_val is None:
            continue
        ts_utc = datetime.fromisoformat(str(raw_dt)).astimezone(UTC)
        price_kwh = Decimal(str(raw_val)) / Decimal("1000")
        points.append(HourlyPricePoint(ts_utc=ts_utc, price_eur_kwh=price_kwh))

    if not points:
        raise ValueError("La respuesta de REE no contiene puntos horarios PVPC válidos.")
    return points


class ReePvpcClient:
    """Cliente síncrono de PVPC contra apidatos.ree.es con caché TTL en SQLite."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        allow_mirror: bool = True,
        mirror_url: str = PVPC_MIRROR_URL,
        mirror_http_client: httpx.Client | None = None,
    ) -> None:
        self.db = db
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.allow_mirror = allow_mirror
        self.mirror_url = mirror_url
        self._mirror_http_client = mirror_http_client

    def _mirror_enabled(self) -> bool:
        return self.allow_mirror and not is_mirror_disabled()

    def _download_pvpc_mirror(
        self,
        *,
        geo_id: int,
        geo_limit: str,
        expected_hours: set[datetime],
        now_utc: datetime,
        live_reason: str,
    ) -> PvpcFetchResult | None:
        # Aislamiento estricto en tests que inyectan http_client sin mirror_http_client.
        if not self._mirror_enabled():
            return None
        if self._mirror_http_client is None and self._http_client is not None:
            return None
        payload = download_mirror_json(
            self.mirror_url,
            gzipped=True,
            max_compressed_bytes=PVPC_MIRROR_MAX_COMPRESSED_BYTES,
            max_decompressed_bytes=PVPC_MIRROR_MAX_DECOMPRESSED_BYTES,
            timeout_seconds=10.0,
            user_agent=_ree_user_agent(),
            http_client=self._mirror_http_client,
        )
        if payload is None:
            return None
        geos = payload.get("geos")
        if not isinstance(geos, dict):
            return None
        raw_rows = geos.get(str(geo_id))
        if not isinstance(raw_rows, list) or not raw_rows:
            return None
        all_points: list[HourlyPricePoint] = []
        matched: dict[datetime, HourlyPricePoint] = {}
        for row in raw_rows:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            try:
                ts_utc = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00")).astimezone(UTC)
                price_kwh = Decimal(str(row[1])) / Decimal("1000")
            except (ValueError, TypeError, ArithmeticError):
                continue
            pt = HourlyPricePoint(ts_utc=ts_utc, price_eur_kwh=price_kwh)
            all_points.append(pt)
            if ts_utc in expected_hours:
                matched[ts_utc] = pt
        if not matched:
            return None
        raw_fetched = payload.get("fetched_at_utc")
        snapshot_dt = now_utc
        if isinstance(raw_fetched, str) and raw_fetched.strip():
            try:
                parsed_dt = datetime.fromisoformat(raw_fetched.strip().replace("Z", "+00:00"))
                snapshot_dt = (
                    parsed_dt.astimezone(UTC)
                    if parsed_dt.tzinfo is not None
                    else parsed_dt.replace(tzinfo=UTC)
                )
            except ValueError:
                snapshot_dt = now_utc
        if self.db is not None and all_points:
            self.db.upsert_pvpc_prices(geo_id, all_points, fetched_at=snapshot_dt)
            self.db.save_catalog_cache(
                f"pvpc_meta:{geo_id}",
                snapshot_id=f"pvpc-{snapshot_dt.date().isoformat()}",
                catalog_source="ree_mirror",
                payload_json="{}",
                fetched_at=snapshot_dt,
            )
        ordered = [matched[ts] for ts in sorted(matched)]
        return PvpcFetchResult(
            prices=ordered,
            source="mirror:github_pvpc_snapshot",
            degraded_mode=True,
            data_freshness=snapshot_dt,
            geo_id=geo_id,
            geo_limit=geo_limit,
            warnings=[
                f"{live_reason} Usando snapshot espejo diario PVPC de GitHub "
                f"({snapshot_dt.strftime('%Y-%m-%d %H:%M UTC')}, {len(ordered)}/"
                f"{len(expected_hours)} h) en modo degradado."
            ],
        )

    def _fetch_chunk_http(
        self,
        client: httpx.Client,
        chunk_start: date,
        chunk_end: date,
        geo_id: int,
        geo_limit: str,
    ) -> list[HourlyPricePoint]:
        """Solicita un bloque mensual a apidatos.ree.es y lo convierte a EUR/kWh."""
        start_local = hours_in_local_day(chunk_start, MADRID_TZ)[0]
        end_local = hours_in_local_day(chunk_end, MADRID_TZ)[-1]
        params = {
            "start_date": start_local.strftime("%Y-%m-%dT%H:%M"),
            "end_date": end_local.strftime("%Y-%m-%dT%H:%M"),
            "time_trunc": "hour",
            "geo_limit": geo_limit,
            "geo_ids": str(geo_id),
        }
        response = client.get(
            REE_PVPC_ENDPOINT,
            params=params,
            headers={"Accept": "application/json", "User-Agent": _ree_user_agent()},
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("JSON inesperado de REE: raíz no es objeto.")
        return _parse_ree_pvpc_payload(data)

    def fetch_pvpc(
        self,
        start_date: date,
        end_date: date,
        *,
        territory: Territory = "PENINSULA_BALEARES",
        postal_code: str | None = None,
        explicit_territory: str | None = None,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> PvpcFetchResult:
        """Obtiene precios PVPC horarios priorizando caché SQLite y fallback limpio."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        geo_id, geo_limit = resolve_ree_geo(
            territory=territory,
            postal_code=postal_code,
            explicit_territory=explicit_territory,
        )
        expected_hours = _expected_utc_hours(start_date, end_date)

        cached_map: dict[datetime, HourlyPricePoint] = {}
        if self.db is not None:
            for pt in self.db.get_cached_pvpc(geo_id, start_date, end_date, now_utc=current_now):
                cached_map[pt.ts_utc] = pt

        if expected_hours.issubset(cached_map):
            ordered = [cached_map[ts] for ts in sorted(expected_hours)]
            if self.db is not None:
                meta = self.db.get_stale_catalog_cache(f"pvpc_meta:{geo_id}")
                if meta is not None and meta[1] == "ree_mirror":
                    meta_snap_id, _, meta_dt, _ = meta
                    return PvpcFetchResult(
                        prices=ordered,
                        source="sqlite_cache:mirror:github_pvpc_snapshot",
                        degraded_mode=True,
                        data_freshness=meta_dt,
                        geo_id=geo_id,
                        geo_limit=geo_limit,
                        warnings=[
                            "Usando snapshot espejo diario PVPC de GitHub en caché local "
                            f"({meta_snap_id}) en modo degradado."
                        ],
                    )
            return PvpcFetchResult(
                prices=ordered,
                source="sqlite_cache",
                degraded_mode=False,
                data_freshness=current_now,
                geo_id=geo_id,
                geo_limit=geo_limit,
            )

        if offline:
            return self._fallback_from_stale(
                geo_id=geo_id,
                geo_limit=geo_limit,
                start_date=start_date,
                end_date=end_date,
                cached_map=cached_map,
                reason="Modo offline activo: no se consulta apidatos.ree.es.",
            )

        missing_chunks = [
            (c_start, c_end)
            for c_start, c_end in chunk_date_range_monthly(start_date, end_date)
            if not _expected_utc_hours(c_start, c_end).issubset(cached_map)
        ]

        fetched_map: dict[datetime, HourlyPricePoint] = dict(cached_map)
        errors: list[str] = []

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        try:
            for c_start, c_end in missing_chunks:
                try:
                    chunk_points = self._fetch_chunk_http(client, c_start, c_end, geo_id, geo_limit)
                    if self.db is not None:
                        self.db.upsert_pvpc_prices(geo_id, chunk_points, fetched_at=current_now)
                        self.db.save_catalog_cache(
                            f"pvpc_meta:{geo_id}",
                            snapshot_id=f"pvpc-{current_now.date().isoformat()}",
                            catalog_source="ree_live",
                            payload_json="{}",
                            fetched_at=current_now,
                        )
                    for pt in chunk_points:
                        if pt.ts_utc in expected_hours:
                            fetched_map[pt.ts_utc] = pt
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    errors.append(f"{c_start.isoformat()}..{c_end.isoformat()}: {exc}")
        finally:
            if owns_client:
                client.close()

        if errors:
            live_reason = f"Error al consultar apidatos.ree.es ({'; '.join(errors)})."
            mirror_res = self._download_pvpc_mirror(
                geo_id=geo_id,
                geo_limit=geo_limit,
                expected_hours=expected_hours,
                now_utc=current_now,
                live_reason=live_reason,
            )
            if mirror_res is not None:
                return mirror_res
            return self._fallback_from_stale(
                geo_id=geo_id,
                geo_limit=geo_limit,
                start_date=start_date,
                end_date=end_date,
                cached_map=fetched_map,
                reason=live_reason,
            )

        ordered_prices = [fetched_map[ts] for ts in sorted(fetched_map) if ts in expected_hours]
        return PvpcFetchResult(
            prices=ordered_prices,
            source="apidatos.ree.es",
            degraded_mode=False,
            data_freshness=current_now,
            geo_id=geo_id,
            geo_limit=geo_limit,
        )

    def _fallback_from_stale(
        self,
        *,
        geo_id: int,
        geo_limit: str | None = None,
        start_date: date,
        end_date: date,
        cached_map: dict[datetime, HourlyPricePoint],
        reason: str,
    ) -> PvpcFetchResult:
        """Degrada a caché stale local si está disponible, o devuelve aviso explícito."""
        merged: dict[datetime, HourlyPricePoint] = dict(cached_map)
        freshness: datetime | None = None

        if self.db is not None:
            stale_prices, stale_ts = self.db.get_stale_cached_pvpc(geo_id, start_date, end_date)
            freshness = stale_ts
            for pt in stale_prices:
                merged.setdefault(pt.ts_utc, pt)

        ordered = [merged[ts] for ts in sorted(merged)]
        if ordered:
            meta = (
                self.db.get_stale_catalog_cache(f"pvpc_meta:{geo_id}")
                if self.db is not None
                else None
            )
            if meta is not None and meta[1] == "ree_mirror":
                warnings = [
                    f"{reason} Se usan precios PVPC del snapshot espejo diario de GitHub "
                    f"({meta[0]}) en caché local (modo degradado)."
                ]
                source = "sqlite_stale:mirror:github_pvpc_snapshot"
            else:
                warnings = [f"{reason} Se usan precios PVPC cacheados localmente (modo degradado)."]
                source = "sqlite_stale_cache"
        else:
            warnings = [f"{reason} No hay precios PVPC cacheados para el periodo solicitado."]
            source = "unavailable"

        return PvpcFetchResult(
            prices=ordered,
            source=source,
            degraded_mode=True,
            data_freshness=freshness,
            geo_id=geo_id,
            geo_limit=geo_limit,
            warnings=warnings,
        )
