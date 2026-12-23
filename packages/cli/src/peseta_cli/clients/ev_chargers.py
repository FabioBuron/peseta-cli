"""Cliente de cargadores rápidos EV: MITECO REVE primario (OCPI) + fallback Overpass + SQLite."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from bisect import bisect_left
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from peseta_cli import __version__
from peseta_core.data import load_ev_cpo_catalog
from peseta_core.ev.models import EvCpoCatalog, EvPriceSource, EvRouteError

if TYPE_CHECKING:
    import httpx

    from peseta_cli.storage.db import LocalDatabase

REVE_LOCATIONS_URL = "https://www.mapareve.es/api/public/v1/locations"
OVERPASS_INTERPRETER_URL = "https://overpass-api.de/api/interpreter"
_CCS2_STANDARD = "IEC_62196_T2_COMBO"
_HUMAN_PRICE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:EUR|€)\s*/\s*kWh", re.IGNORECASE)
_KW_NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:k\s*w)?", re.IGNORECASE)
_SERIAL_NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{9,}$")
_MIN_DC_FAST_PRICE_EUR_KWH = Decimal("0.20")
_MAX_DC_FAST_PRICE_EUR_KWH = Decimal("2.50")
_MAX_CCS2_WATTS = Decimal("600000")
_MAX_CACHED_CORRIDOR_CHARGERS = 240
_DEFAULT_TTL_HOURS = 24
_MAX_CORRIDOR_TILES = 14
_MAX_PAGES_PER_TILE = 2
_REVE_PER_PAGE = 25
_REVE_MAX_CONCURRENCY = 4
_REVE_LONG_ROUTE_TILE_DELAY_S = 0.15


class _ReveRateLimitedError(RuntimeError):
    """MITECO REVE devolvió HTTP 429; abortar inmediatamente el resto de cajas."""


def _user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


class RawEvCharger(BaseModel):
    """Representación compacta de un cargador rápido DC persistida en `cache_ev_chargers`."""

    charger_id: str
    name: str
    operator: str
    municipality: str = ""
    province: str = ""
    address: str = ""
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    max_power_kw: Decimal = Field(gt=Decimal("0"))
    connector_type: str = "CCS2"
    available_connectors: int | None = None
    total_connectors: int | None = None
    status: str | None = None
    price_eur_kwh: Decimal | None = Field(default=None, gt=Decimal("0"))
    price_source: EvPriceSource = "cpo_curated"


class EvChargersFetchResult(BaseModel):
    """Resultado tipado de descarga/caché de cargadores EV para un corredor."""

    chargers: list[RawEvCharger]
    source: str
    data_freshness: datetime | None = None
    degraded_mode: bool = False
    warnings: list[str] = Field(default_factory=list)


def _corridor_cache_key(
    polyline: Sequence[tuple[float, float]],
    *,
    corridor_radius_m: int,
    min_power_kw: int,
) -> str:
    lats = [p[0] for p in polyline]
    lons = [p[1] for p in polyline]
    lat_pad = corridor_radius_m / 111_000.0 + 0.03
    lon_pad = corridor_radius_m / 70_000.0 + 0.03
    min_lat = round((min(lats) - lat_pad) * 20) / 20.0
    max_lat = round((max(lats) + lat_pad) * 20) / 20.0
    min_lon = round((min(lons) - lon_pad) * 20) / 20.0
    max_lon = round((max(lons) + lon_pad) * 20) / 20.0
    return f"ev_corridor:{min_lat:.2f},{min_lon:.2f},{max_lat:.2f},{max_lon:.2f}:p{min_power_kw}"


def _build_corridor_tiles(
    polyline: Sequence[tuple[float, float]],
    *,
    corridor_radius_m: int,
    max_tiles: int = _MAX_CORRIDOR_TILES,
) -> list[tuple[float, float, float, float]]:
    """Trocea la polilínea en cajas compactas `(sw_lat, sw_lon, ne_lat, ne_lon)`."""
    if not polyline:
        return []
    lat_pad = corridor_radius_m / 111_000.0 + 0.04
    lon_pad = corridor_radius_m / 70_000.0 + 0.04

    n = len(polyline)
    if n <= 2:
        lats = [p[0] for p in polyline]
        lons = [p[1] for p in polyline]
        return [
            (min(lats) - lat_pad, min(lons) - lon_pad, max(lats) + lat_pad, max(lons) + lon_pad)
        ]

    # Escalar dinámicamente únicamente por distancia real acumulada (~1 caja cada 90 km),
    # nunca por densidad de vértices (evita saturar 14 cajas en polilíneas urbanas detalladas).
    cum_km: list[float] = [0.0]
    for i in range(n - 1):
        seg_km = (
            _point_to_segment_dist_m(
                polyline[i][0],
                polyline[i][1],
                polyline[i + 1][0],
                polyline[i + 1][1],
                polyline[i + 1][0],
                polyline[i + 1][1],
            )
            / 1000.0
        )
        cum_km.append(cum_km[-1] + seg_km)
    route_km = cum_km[-1]
    if route_km <= 0.0:
        lats = [p[0] for p in polyline]
        lons = [p[1] for p in polyline]
        return [
            (
                round(min(lats) - lat_pad, 5),
                round(min(lons) - lon_pad, 5),
                round(max(lats) + lat_pad, 5),
                round(max(lons) + lon_pad, 5),
            )
        ]

    tile_count = min(max_tiles, max(1, math.ceil(route_km / 90.0)))
    # Para rutas largas (> 1.2° de extensión) usar al menos 4 cajas para evitar ruido urbano masivo
    span = max(
        max(p[0] for p in polyline) - min(p[0] for p in polyline),
        max(p[1] for p in polyline) - min(p[1] for p in polyline),
    )
    if span > 1.2:
        tile_count = min(max_tiles, max(tile_count, 4))

    tiles: list[tuple[float, float, float, float]] = []
    for idx in range(tile_count):
        start_km = (idx * route_km) / tile_count
        end_km = ((idx + 1) * route_km) / tile_count
        start_i = min(n - 1, bisect_left(cum_km, start_km))
        end_i = min(n - 1, bisect_left(cum_km, end_km))
        if end_i < start_i:
            end_i = start_i
        chunk = polyline[start_i : end_i + 1]
        lats = [p[0] for p in chunk]
        lons = [p[1] for p in chunk]
        tiles.append(
            (
                round(min(lats) - lat_pad, 5),
                round(min(lons) - lon_pad, 5),
                round(max(lats) + lat_pad, 5),
                round(max(lons) + lon_pad, 5),
            )
        )
    return tiles


def _format_charger_display_name(
    raw_name: str,
    *,
    operator_name: str,
    address: str,
    municipality: str,
) -> str:
    """Reemplaza números de serie crudos (ej. C6E15BCC22HVGXBEFR) por una etiqueta legible."""
    cleaned = raw_name.strip()
    is_serial = bool(
        cleaned
        and " " not in cleaned
        and _SERIAL_NAME_RE.fullmatch(cleaned)
        and sum(ch.isdigit() for ch in cleaned) >= 2
    )
    if not is_serial and cleaned:
        return cleaned
    location = address or municipality
    if location:
        return f"{operator_name} — {location}"
    return operator_name


def _point_to_segment_dist_m(
    lat: float,
    lon: float,
    a_lat: float,
    a_lon: float,
    b_lat: float,
    b_lon: float,
) -> float:
    """Distancia aproximada en metros desde un punto al segmento A-B (proyección local)."""
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    ax = (a_lon - lon) * 111_000.0 * cos_lat
    ay = (a_lat - lat) * 111_000.0
    bx = (b_lon - lon) * 111_000.0 * cos_lat
    by = (b_lat - lat) * 111_000.0
    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-6:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg_len_sq))
    return math.hypot(ax + t * dx, ay + t * dy)


def _filter_corridor_chargers(
    chargers: Sequence[RawEvCharger],
    polyline: Sequence[tuple[float, float]],
    *,
    corridor_radius_m: int,
    max_count: int = _MAX_CACHED_CORRIDOR_CHARGERS,
) -> list[RawEvCharger]:
    """Filtra cargadores lejanos y reparte el cupo de forma estratificada en el corredor."""
    if not chargers or not polyline:
        return list(chargers[:max_count])
    step = max(1, len(polyline) // 120)
    sampled = list(polyline[::step])
    if sampled[-1] != polyline[-1]:
        sampled.append(polyline[-1])
    max_dist_m = float(max(corridor_radius_m * 3, 25_000))
    bucket_count = min(20, max(4, len(sampled) // 5))
    buckets: list[list[tuple[float, Decimal, RawEvCharger]]] = [[] for _ in range(bucket_count)]

    seg_count = max(1, len(sampled) - 1)
    for chg in chargers:
        if len(sampled) == 1:
            dist_m = _point_to_segment_dist_m(
                chg.lat, chg.lon, sampled[0][0], sampled[0][1], sampled[0][0], sampled[0][1]
            )
            best_seg = 0
        else:
            dist_m = float("inf")
            best_seg = 0
            for i in range(seg_count):
                d = _point_to_segment_dist_m(
                    chg.lat,
                    chg.lon,
                    sampled[i][0],
                    sampled[i][1],
                    sampled[i + 1][0],
                    sampled[i + 1][1],
                )
                if d < dist_m:
                    dist_m = d
                    best_seg = i
        if dist_m <= max_dist_m:
            ratio = min(0.9999, best_seg / seg_count)
            bucket_idx = int(ratio * bucket_count)
            buckets[bucket_idx].append((dist_m, -chg.max_power_kw, chg))

    total_scored = sum(len(b) for b in buckets)
    if total_scored == 0:
        return list(chargers[:max_count])

    for b in buckets:
        b.sort(key=lambda item: (item[0], item[1]))

    # Retención round-robin estratificada para evitar que clusters urbanos expulsen zonas rurales
    retained: list[RawEvCharger] = []
    pos = 0
    while len(retained) < max_count:
        added_any = False
        for b in buckets:
            if pos < len(b):
                retained.append(b[pos][2])
                added_any = True
                if len(retained) >= max_count:
                    break
        if not added_any:
            break
        pos += 1
    return retained


def _extract_reve_connector_price(
    tariffs: Any,
    *,
    charger_power_kw: Decimal,
) -> Decimal | None:
    """Extrae el precio EUR/kWh en vivo de una estructura OCPI de REVE si es limpio y válido."""
    if not isinstance(tariffs, list) or not tariffs:
        return None

    # 1) Preferir texto normalizado `human` si especifica un único EUR/kWh
    for t_item in tariffs:
        if not isinstance(t_item, dict):
            continue
        human = t_item.get("human")
        if isinstance(human, list):
            for entry in human:
                if not isinstance(entry, str):
                    continue
                if match := _HUMAN_PRICE_RE.search(entry):
                    try:
                        val = Decimal(match.group(1).replace(",", "."))
                    except InvalidOperation:
                        continue
                    if _MIN_DC_FAST_PRICE_EUR_KWH <= val <= _MAX_DC_FAST_PRICE_EUR_KWH:
                        return val.quantize(Decimal("0.01"))

    # 2) Parsear elementos OCPI `ENERGY` filtrando por `max_power` y horario diurno si aplica
    matched_prices: list[Decimal] = []
    fallback_prices: list[Decimal] = []
    for t_item in tariffs:
        if not isinstance(t_item, dict):
            continue
        tariff_obj = t_item.get("tariff")
        if not isinstance(tariff_obj, dict):
            continue
        if str(tariff_obj.get("currency") or "EUR").upper() != "EUR":
            continue
        elements = tariff_obj.get("elements")
        if not isinstance(elements, list):
            continue
        for el in elements:
            if not isinstance(el, dict):
                continue
            raw_restr = el.get("restrictions")
            restr: dict[str, Any] = raw_restr if isinstance(raw_restr, dict) else {}
            if restr.get("reservation"):
                continue
            max_p = restr.get("max_power")
            if max_p is not None:
                try:
                    if Decimal(str(max_p)) < charger_power_kw:
                        continue
                except InvalidOperation:
                    pass
            start_t = str(restr.get("start_time") or "")
            is_night_only = start_t.startswith(("00:", "23:"))
            components = el.get("price_components")
            if not isinstance(components, list):
                continue
            for pc in components:
                if not isinstance(pc, dict) or pc.get("type") != "ENERGY":
                    continue
                raw_price = pc.get("price")
                if raw_price is None:
                    continue
                try:
                    price_val = Decimal(str(raw_price))
                except InvalidOperation:
                    continue
                if _MIN_DC_FAST_PRICE_EUR_KWH <= price_val <= _MAX_DC_FAST_PRICE_EUR_KWH:
                    if is_night_only:
                        fallback_prices.append(price_val)
                    else:
                        matched_prices.append(price_val)

    chosen = matched_prices or fallback_prices
    if not chosen:
        return None
    # Elegir tarifa pública estándar más baja dentro de los tramos aplicables diurnos
    return min(chosen).quantize(Decimal("0.01"))


def parse_reve_locations_payload(
    payload: dict[str, Any],
    *,
    min_power_kw: int = 50,
    catalog: EvCpoCatalog | None = None,
) -> list[RawEvCharger]:
    """Convierte una respuesta JSON de `POST /api/public/v1/locations` en `RawEvCharger`."""
    cpo_catalog = catalog or load_ev_cpo_catalog()
    items = payload.get("data")
    if not isinstance(items, list):
        return []

    parsed: list[RawEvCharger] = []
    min_watts = Decimal(min_power_kw) * Decimal("1000")

    for loc in items:
        if not isinstance(loc, dict):
            continue
        loc_id = str(loc.get("id") or "").strip()
        if not loc_id:
            continue
        coords = loc.get("coordinates")
        if not isinstance(coords, dict):
            continue
        try:
            lat = float(coords["latitude"])
            lon = float(coords["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue

        evses = loc.get("evses")
        if not isinstance(evses, list):
            continue

        best_kw = Decimal("0")
        best_live_price: Decimal | None = None
        total_ccs = 0
        avail_ccs = 0
        for evse in evses:
            if not isinstance(evse, dict):
                continue
            evse_status = str(evse.get("status") or "").upper()
            connectors = evse.get("connectors")
            if not isinstance(connectors, list):
                continue
            for conn in connectors:
                if not isinstance(conn, dict):
                    continue
                if str(conn.get("standard") or "").upper() != _CCS2_STANDARD:
                    continue
                raw_power = conn.get("max_electric_power")
                try:
                    watts = Decimal(str(raw_power or 0))
                except InvalidOperation:
                    watts = Decimal("0")
                if watts < min_watts or watts > _MAX_CCS2_WATTS:
                    continue
                kw = (watts / Decimal("1000")).quantize(Decimal("0.1"))
                total_ccs += 1
                if evse_status == "AVAILABLE":
                    avail_ccs += 1
                live_price = _extract_reve_connector_price(conn.get("tariffs"), charger_power_kw=kw)
                if kw > best_kw:
                    best_kw = kw
                    best_live_price = live_price
                elif kw == best_kw and best_live_price is None and live_price is not None:
                    best_live_price = live_price

        if total_ccs == 0 or best_kw < Decimal(min_power_kw):
            continue

        raw_owner = loc.get("owner")
        owner: dict[str, Any] = raw_owner if isinstance(raw_owner, dict) else {}
        operator_name = str(owner.get("name") or "Operador desconocido").strip()
        raw_name = str(loc.get("name") or operator_name).strip()
        address = str(loc.get("address") or "").strip()
        municipality = str(loc.get("city") or "").strip()
        name = _format_charger_display_name(
            raw_name,
            operator_name=operator_name,
            address=address,
            municipality=municipality,
        )
        province = str(loc.get("state") or "").strip()
        status = str(loc.get("status") or "").strip() or None

        if best_live_price is not None:
            price = best_live_price
            price_source: EvPriceSource = "reve_live"
        else:
            _, price = cpo_catalog.match_operator(operator_name, best_kw)
            price_source = "cpo_curated"

        parsed.append(
            RawEvCharger(
                charger_id=f"REVE-{loc_id[:16]}",
                name=name,
                operator=operator_name,
                municipality=municipality,
                province=province,
                address=address,
                lat=lat,
                lon=lon,
                max_power_kw=best_kw,
                connector_type="CCS2",
                available_connectors=avail_ccs,
                total_connectors=total_ccs,
                status=status,
                price_eur_kwh=price,
                price_source=price_source,
            )
        )
    return parsed


def _parse_osm_power_kw(tags: dict[str, Any]) -> Decimal | None:
    """Extrae la potencia máxima DC (kW) de etiquetas OSM `socket:type2_combo:output`."""
    for key in (
        "socket:type2_combo:output",
        "socket:ccs:output",
        "charging_station:output",
        "maxpower",
        "power",
    ):
        raw = tags.get(key)
        if not raw:
            continue
        text = str(raw)
        vals: list[Decimal] = []
        for match in _KW_NUMBER_RE.finditer(text):
            try:
                num = Decimal(match.group(1).replace(",", "."))
            except InvalidOperation:
                continue
            # Algunas etiquetas OSM expresan vatios (p. ej. 150000)
            if num >= Decimal("1000"):
                num = num / Decimal("1000")
            if Decimal("1") <= num <= Decimal("1000"):
                vals.append(num)
        if vals:
            return max(vals).quantize(Decimal("0.1"))
    return None


def parse_overpass_payload(
    payload: dict[str, Any],
    *,
    min_power_kw: int = 50,
    catalog: EvCpoCatalog | None = None,
) -> list[RawEvCharger]:
    """Convierte respuesta JSON de Overpass (`amenity=charging_station`) en `RawEvCharger`."""
    cpo_catalog = catalog or load_ev_cpo_catalog()
    elements = payload.get("elements")
    if not isinstance(elements, list):
        return []

    parsed: list[RawEvCharger] = []
    for el in elements:
        if not isinstance(el, dict):
            continue
        el_type = str(el.get("type") or "node")
        el_id = el.get("id")
        if el_id is None:
            continue
        lat_raw = el.get("lat")
        lon_raw = el.get("lon")
        if (lat_raw is None or lon_raw is None) and isinstance(el.get("center"), dict):
            lat_raw = el["center"].get("lat")
            lon_raw = el["center"].get("lon")
        try:
            lat = float(lat_raw)  # type: ignore[arg-type]
            lon = float(lon_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue

        tags = el.get("tags")
        if not isinstance(tags, dict):
            continue
        ccs_val = str(tags.get("socket:type2_combo") or "").strip().lower()
        if not ccs_val or ccs_val in {"0", "no", "false"}:
            continue
        power_kw = _parse_osm_power_kw(tags)
        if power_kw is None or power_kw < Decimal(min_power_kw):
            continue

        operator_name = str(
            tags.get("operator")
            or tags.get("network")
            or tags.get("brand")
            or tags.get("name")
            or "Operador público"
        ).strip()
        name = str(tags.get("name") or f"{operator_name} ({power_kw:.0f} kW)").strip()
        municipality = str(tags.get("addr:city") or tags.get("addr:municipality") or "").strip()
        province = str(tags.get("addr:province") or "").strip()
        address = str(tags.get("addr:street") or "").strip()
        total_ccs: int | None = None
        if ccs_val.isdigit():
            total_ccs = int(ccs_val)

        _, curated_price = cpo_catalog.match_operator(operator_name, power_kw)
        parsed.append(
            RawEvCharger(
                charger_id=f"OSM-{el_type[0].upper()}{el_id}",
                name=name,
                operator=operator_name,
                municipality=municipality,
                province=province,
                address=address,
                lat=lat,
                lon=lon,
                max_power_kw=power_kw,
                connector_type="CCS2",
                available_connectors=None,
                total_connectors=total_ccs,
                status=None,
                price_eur_kwh=curated_price,
                price_source="cpo_curated",
            )
        )
    return parsed


def _serialize_chargers(chargers: Sequence[RawEvCharger]) -> str:
    return json.dumps(
        [c.model_dump(mode="json", exclude_none=True, exclude_defaults=True) for c in chargers],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _deserialize_chargers(payload_json: str) -> list[RawEvCharger]:
    raw = json.loads(payload_json)
    if not isinstance(raw, list):
        return []
    return [RawEvCharger.model_validate(item) for item in raw]


class EvChargersClient:
    """Cliente local-first de puntos de recarga rápidos DC (REVE -> Overpass -> SQLite stale)."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        reve_url: str = REVE_LOCATIONS_URL,
        overpass_url: str = OVERPASS_INTERPRETER_URL,
        ttl_hours: int = _DEFAULT_TTL_HOURS,
        catalog: EvCpoCatalog | None = None,
    ) -> None:
        self._db = db
        self._http_client = http_client
        self._reve_url = reve_url
        self._overpass_url = overpass_url
        self._ttl_hours = ttl_hours
        self._catalog = catalog or load_ev_cpo_catalog()

    def _fetch_single_reve_tile(
        self,
        tile: tuple[float, float, float, float],
        *,
        min_power_kw: int,
        client: httpx.Client,
        headers: dict[str, str],
        stop_event: threading.Event | None = None,
    ) -> list[RawEvCharger]:
        sw_lat, sw_lon, ne_lat, ne_lon = tile
        body = {
            "latitude_ne": ne_lat,
            "longitude_ne": ne_lon,
            "latitude_sw": sw_lat,
            "longitude_sw": sw_lon,
            "power_min": min_power_kw,
            "connector_types": [_CCS2_STANDARD],
        }
        found: list[RawEvCharger] = []
        for page in range(1, _MAX_PAGES_PER_TILE + 1):
            if stop_event is not None and stop_event.is_set():
                return found
            resp = client.post(
                self._reve_url,
                params={"page": page, "per_page": _REVE_PER_PAGE},
                headers=headers,
                json=body,
            )
            if resp.status_code == 429:
                if stop_event is not None:
                    stop_event.set()
                raise _ReveRateLimitedError("REVE devolvió HTTP 429 (límite temporal).")
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or "data" not in payload:
                raise ValueError("Respuesta inesperada del endpoint REVE /locations.")
            found.extend(
                parse_reve_locations_payload(
                    payload,
                    min_power_kw=min_power_kw,
                    catalog=self._catalog,
                )
            )
            pagination = payload.get("pagination")
            if not isinstance(pagination, dict) or not pagination.get("next"):
                break
        return found

    def _fetch_from_reve(
        self,
        tiles: Sequence[tuple[float, float, float, float]],
        *,
        min_power_kw: int,
        client: httpx.Client,
        tile_delay_s: float = 0.0,
        max_workers: int = 1,
    ) -> list[RawEvCharger]:
        dedup: dict[str, RawEvCharger] = {}
        headers = {
            "User-Agent": _user_agent(),
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if max_workers <= 1 or len(tiles) <= 1:
            for tile_idx, tile in enumerate(tiles):
                if tile_idx > 0 and tile_delay_s > 0.0:
                    time.sleep(tile_delay_s)
                try:
                    tile_chargers = self._fetch_single_reve_tile(
                        tile,
                        min_power_kw=min_power_kw,
                        client=client,
                        headers=headers,
                    )
                except _ReveRateLimitedError as exc:
                    if dedup:
                        raise _ReveRateLimitedError(
                            f"REVE devolvió HTTP 429 tras obtener {len(dedup)} cargador(es)."
                        ) from exc
                    raise
                for chg in tile_chargers:
                    dedup[chg.charger_id] = chg
            return list(dedup.values())

        stop_event = threading.Event()
        tile_results: dict[int, list[RawEvCharger]] = {}
        rate_limited_err: _ReveRateLimitedError | None = None
        first_other_err: Exception | None = None
        with ThreadPoolExecutor(max_workers=min(max_workers, len(tiles))) as pool:
            futures = {
                pool.submit(
                    self._fetch_single_reve_tile,
                    tile,
                    min_power_kw=min_power_kw,
                    client=client,
                    headers=headers,
                    stop_event=stop_event,
                ): idx
                for idx, tile in enumerate(tiles)
            }
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    tile_results[idx] = fut.result()
                except _ReveRateLimitedError as exc:
                    stop_event.set()
                    if rate_limited_err is None:
                        rate_limited_err = exc
                except Exception as exc:
                    if first_other_err is None:
                        first_other_err = exc

        for idx in range(len(tiles)):
            for chg in tile_results.get(idx, ()):
                dedup[chg.charger_id] = chg

        if rate_limited_err is not None:
            if dedup:
                raise _ReveRateLimitedError(
                    f"REVE devolvió HTTP 429 tras obtener {len(dedup)} cargador(es)."
                ) from rate_limited_err
            raise rate_limited_err
        if first_other_err is not None:
            raise first_other_err
        return list(dedup.values())

    def _fetch_from_overpass(
        self,
        polyline: Sequence[tuple[float, float]],
        *,
        corridor_radius_m: int,
        min_power_kw: int,
        client: httpx.Client,
    ) -> list[RawEvCharger]:
        lats = [p[0] for p in polyline]
        lons = [p[1] for p in polyline]
        lat_pad = corridor_radius_m / 111_000.0 + 0.04
        lon_pad = corridor_radius_m / 70_000.0 + 0.04
        s = min(lats) - lat_pad
        w = min(lons) - lon_pad
        n = max(lats) + lat_pad
        e = max(lons) + lon_pad
        query = (
            "[out:json][timeout:15];("
            f'node["amenity"="charging_station"]["socket:type2_combo"]({s:.5f},{w:.5f},{n:.5f},{e:.5f});'
            f'way["amenity"="charging_station"]["socket:type2_combo"]({s:.5f},{w:.5f},{n:.5f},{e:.5f});'
            ");out center tags;"
        )
        resp = client.post(
            self._overpass_url,
            headers={"User-Agent": _user_agent(), "Accept": "application/json"},
            data={"data": query},
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or "elements" not in payload:
            raise ValueError("Respuesta inesperada de Overpass API.")
        return parse_overpass_payload(
            payload,
            min_power_kw=min_power_kw,
            catalog=self._catalog,
        )

    def fetch_chargers_for_corridor(
        self,
        polyline: Sequence[tuple[float, float]],
        *,
        corridor_radius_m: int = 5000,
        min_power_kw: int = 50,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> EvChargersFetchResult:
        """Obtiene cargadores DC (>=50 kW CCS2) para el corredor con caché SQLite 24h."""
        import httpx

        if not polyline:
            return EvChargersFetchResult(
                chargers=[],
                source="none",
                data_freshness=None,
                degraded_mode=False,
                warnings=[],
            )

        cache_key = _corridor_cache_key(
            polyline,
            corridor_radius_m=corridor_radius_m,
            min_power_kw=min_power_kw,
        )
        if self._db is not None:
            fresh = self._db.get_cached_ev_chargers(
                cache_key,
                now_utc=now_utc,
                ttl_hours=self._ttl_hours,
            )
            if fresh is not None:
                src, fetched_at, raw_json = fresh
                return EvChargersFetchResult(
                    chargers=_deserialize_chargers(raw_json),
                    source=f"{src}:cache",
                    data_freshness=fetched_at,
                    degraded_mode=(src == "overpass_live"),
                    warnings=[],
                )

        if offline:
            if self._db is not None:
                stale = self._db.get_stale_ev_chargers_cache(cache_key)
                if stale is not None:
                    src, fetched_at, raw_json = stale
                    return EvChargersFetchResult(
                        chargers=_deserialize_chargers(raw_json),
                        source=f"{src}:stale_cache",
                        data_freshness=fetched_at,
                        degraded_mode=True,
                        warnings=[
                            "Modo --offline: usando caché local caducada de cargadores EV "
                            f"({fetched_at.date().isoformat()})."
                        ],
                    )
            raise EvRouteError(
                "No hay caché SQLite local de cargadores EV para este corredor en modo --offline.",
                code="OFFLINE_NO_CACHE",
                hint="Ejecuta una vez con conexión o prueba 'peseta ruta --ev --demo'.",
            )

        warnings: list[str] = []
        tiles = _build_corridor_tiles(polyline, corridor_radius_m=corridor_radius_m)
        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(
            timeout=12.0,
            follow_redirects=True,
            limits=httpx.Limits(
                max_connections=_REVE_MAX_CONCURRENCY + 2,
                max_keepalive_connections=_REVE_MAX_CONCURRENCY,
            ),
        )
        now_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)

        try:
            reve_error: str | None = None
            rate_limited = False
            max_workers = _REVE_MAX_CONCURRENCY if owns_client else 1
            try:
                reve_chargers = self._fetch_from_reve(
                    tiles,
                    min_power_kw=min_power_kw,
                    client=client,
                    tile_delay_s=0.0,
                    max_workers=max_workers,
                )
                if reve_chargers:
                    compact_chargers = _filter_corridor_chargers(
                        reve_chargers,
                        polyline,
                        corridor_radius_m=corridor_radius_m,
                    )
                    if self._db is not None:
                        self._db.save_ev_chargers_cache(
                            cache_key,
                            source="reve_live",
                            payload_json=_serialize_chargers(compact_chargers),
                            fetched_at=now_dt,
                        )
                    return EvChargersFetchResult(
                        chargers=compact_chargers,
                        source="reve_live",
                        data_freshness=now_dt,
                        degraded_mode=False,
                        warnings=[],
                    )
                reve_error = "REVE no devolvió cargadores CCS2 >=50 kW en las cajas del corredor"
            except _ReveRateLimitedError as exc:
                rate_limited = True
                warnings.append(
                    f"MITECO REVE limitó temporalmente (HTTP 429): {exc} "
                    "No se envían más peticiones a REVE en este lote."
                )
                reve_error = str(exc)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                reve_error = str(exc)

            if not rate_limited:
                warnings.append(
                    f"MITECO REVE no disponible o sin resultados ({reve_error}); "
                    "usando fallback OpenStreetMap/Overpass con tarifas CPO curadas."
                )
            else:
                if self._db is not None:
                    stale = self._db.get_stale_ev_chargers_cache(cache_key)
                    if stale is not None:
                        src, fetched_at, raw_json = stale
                        warnings.append(
                            "Usando caché SQLite local caducada de cargadores EV "
                            f"({fetched_at.date().isoformat()}) tras HTTP 429 de REVE."
                        )
                        return EvChargersFetchResult(
                            chargers=_deserialize_chargers(raw_json),
                            source=f"{src}:stale_cache",
                            data_freshness=fetched_at,
                            degraded_mode=True,
                            warnings=warnings,
                        )
                warnings.append("Usando fallback OpenStreetMap/Overpass con tarifas CPO curadas.")

            try:
                overpass_chargers = self._fetch_from_overpass(
                    polyline,
                    corridor_radius_m=corridor_radius_m,
                    min_power_kw=min_power_kw,
                    client=client,
                )
                compact_overpass = _filter_corridor_chargers(
                    overpass_chargers,
                    polyline,
                    corridor_radius_m=corridor_radius_m,
                )
                if self._db is not None and compact_overpass:
                    self._db.save_ev_chargers_cache(
                        cache_key,
                        source="overpass_live",
                        payload_json=_serialize_chargers(compact_overpass),
                        fetched_at=now_dt,
                    )
                return EvChargersFetchResult(
                    chargers=compact_overpass,
                    source="overpass_live",
                    data_freshness=now_dt,
                    degraded_mode=True,
                    warnings=warnings,
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as overpass_exc:
                warnings.append(f"Overpass tampoco respondió correctamente ({overpass_exc}).")
        finally:
            if owns_client:
                client.close()

        if self._db is not None:
            stale = self._db.get_stale_ev_chargers_cache(cache_key)
            if stale is not None:
                src, fetched_at, raw_json = stale
                warnings.append(
                    "Usando caché SQLite local caducada de cargadores EV "
                    f"({fetched_at.date().isoformat()}) tras fallo de red."
                )
                return EvChargersFetchResult(
                    chargers=_deserialize_chargers(raw_json),
                    source=f"{src}:stale_cache",
                    data_freshness=fetched_at,
                    degraded_mode=True,
                    warnings=warnings,
                )

        raise EvRouteError(
            "No se pudieron consultar cargadores EV (REVE y Overpass inaccesibles y sin caché).",
            code="EV_CHARGERS_UNAVAILABLE",
            hint="Comprueba tu conexión o ejecuta 'peseta ruta --ev --demo' offline.",
        )


__all__ = [
    "OVERPASS_INTERPRETER_URL",
    "REVE_LOCATIONS_URL",
    "EvChargersClient",
    "EvChargersFetchResult",
    "RawEvCharger",
    "parse_overpass_payload",
    "parse_reve_locations_payload",
]
