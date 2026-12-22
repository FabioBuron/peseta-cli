"""Cliente directo del feed MITECO para fallback de carburantes con caché SQLite."""

import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from peseta_cli import __version__
from peseta_cli.storage.db import LocalDatabase
from peseta_core.fuel.models import FuelType


def _miteco_user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


MITECO_STATIONS_URLS: tuple[str, ...] = (
    "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/",
)
MITECO_STATIONS_URL = MITECO_STATIONS_URLS[0]
MITECO_PROVINCE_PRODUCT_URL_TEMPLATES: tuple[str, ...] = (
    "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/FiltroProvinciaProducto/{province_id}/{product_id}",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/FiltroProvinciaProducto/{province_id}/{product_id}",
)
_MADRID_TZ = ZoneInfo("Europe/Madrid")

_MITECO_PRODUCT_IDS: dict[FuelType, str] = {
    "G95E5": "1",
    "G98E5": "3",
    "GOA": "4",
    "GOA_PLUS": "5",
    "GLP": "17",
}

# Cajas (min_lat, max_lat, min_lon, max_lon) de las 52 provincias españolas (08 Barcelona saneada)
SPAIN_PROVINCE_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "01": (42.4906, 43.1486, -3.1225, -2.3121),
    "02": (38.1512, 39.3673, -2.7515, -0.9430),
    "03": (37.8598, 38.8584, -1.0468, 0.1864),
    "04": (36.7097, 37.8596, -3.0039, -1.6643),
    "05": (40.1396, 41.1324, -5.5165, -4.3330),
    "06": (38.0286, 39.3636, -7.1680, -4.9470),
    "07": (38.7084, 40.0078, 1.2978, 4.2716),
    "08": (41.1900, 42.2500, 1.3500, 2.7600),
    "09": (41.5736, 43.1670, -4.2452, -2.6961),
    "10": (39.1328, 40.3849, -7.2983, -5.1985),
    "11": (36.0187, 36.9342, -6.4328, -5.1638),
    "12": (39.7404, 40.6636, -0.7035, 0.4752),
    "13": (38.4312, 39.4603, -4.9728, -2.6916),
    "14": (37.2269, 38.5729, -5.4433, -4.1004),
    "15": (42.5543, 43.7318, -9.2652, -7.8451),
    "16": (39.3255, 40.4508, -3.0831, -1.2729),
    "17": (41.6758, 42.4629, 1.9220, 3.2762),
    "18": (36.6990, 37.9833, -4.2848, -2.3333),
    "19": (40.2980, 41.2144, -3.4548, -1.6833),
    "20": (42.9493, 43.3564, -2.5353, -1.7527),
    "21": (37.0201, 38.1382, -7.4098, -6.2209),
    "22": (41.4134, 42.7740, -0.7866, 0.5647),
    "23": (37.4116, 38.4146, -4.2613, -2.5570),
    "24": (42.0764, 43.0145, -6.9216, -4.9787),
    "25": (41.3651, 42.8321, 0.3930, 1.8455),
    "26": (41.9828, 42.5752, -3.0132, -1.7260),
    "27": (42.4742, 43.6874, -7.9299, -7.0176),
    "28": (40.0207, 41.1349, -4.4762, -3.1123),
    "29": (36.3326, 37.2680, -5.3363, -3.8762),
    "30": (37.3889, 38.6202, -1.9732, -0.7079),
    "31": (41.9266, 43.3094, -2.3966, -0.9393),
    "32": (41.8252, 42.5130, -8.2460, -6.9788),
    "33": (43.0381, 43.6082, -7.1486, -4.5574),
    "34": (41.7863, 42.8946, -4.9663, -4.0759),
    "35": (27.7533, 29.1489, -15.7957, -13.4649),
    "36": (41.9108, 42.7934, -8.8836, -7.9416),
    "37": (40.3408, 41.2363, -6.8247, -5.2008),
    "38": (27.7053, 28.8316, -18.0119, -16.2086),
    "39": (42.8051, 43.4853, -4.6062, -3.1547),
    "40": (40.7135, 41.4398, -4.6993, -3.3839),
    "41": (36.8532, 38.0903, -6.3238, -4.6776),
    "42": (41.1690, 42.0278, -3.1926, -1.9265),
    "43": (40.5333, 41.5386, 0.2844, 1.6244),
    "44": (40.0635, 41.2198, -1.6519, 0.2148),
    "45": (39.3778, 40.2447, -5.3328, -2.9898),
    "46": (38.7361, 40.1270, -1.4372, -0.0727),
    "47": (41.1804, 42.1611, -5.3307, -4.1139),
    "48": (42.9867, 43.4199, -3.3557, -2.4957),
    "49": (41.1714, 42.0893, -6.8385, -5.2970),
    "50": (41.1172, 42.4909, -2.1228, 0.3324),
    "51": (35.8795, 35.8947, -5.3368, -5.3009),
    "52": (35.2696, 35.2969, -2.9484, -2.9346),
}

_MITECO_FUEL_FIELDS: tuple[tuple[str, FuelType], ...] = (
    ("Precio Gasolina 95 E5", "G95E5"),
    ("Precio Gasolina 98 E5", "G98E5"),
    ("Precio Gasoleo A", "GOA"),
    ("Precio Gasoleo Premium", "GOA_PLUS"),
    ("Precio Gases licuados del petróleo", "GLP"),
)


class MitecoStation(BaseModel):
    """Estación normalizada desde el feed oficial MITECO."""

    station_id: str
    rotulo: str
    municipality: str
    province: str
    address: str = ""
    schedule: str = "L-D: 24H"
    margen: str = "N"
    lat: float
    lon: float
    prices: dict[FuelType, Decimal]


class MitecoFetchResult(BaseModel):
    """Resultado de lectura MITECO con trazabilidad de caché y degradación."""

    stations: list[MitecoStation] = Field(default_factory=list)
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    warnings: list[str] = Field(default_factory=list)


def _parse_decimal(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        val = Decimal(text)
    except InvalidOperation:
        return None
    if val <= Decimal("0") or val >= Decimal("10"):
        return None
    return val.quantize(Decimal("0.001"))


def _parse_coord(raw: Any, *, min_val: float, max_val: float) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if min_val <= val <= max_val else None


def _parse_miteco_fecha(raw: Any, fallback: datetime) -> datetime:
    """Convierte el campo 'Fecha' de MITECO ('dd/mm/YYYY H:M:S' Europe/Madrid) a UTC."""
    if not raw:
        return fallback
    text = str(raw).strip()
    try:
        naive = datetime.strptime(text, "%d/%m/%Y %H:%M:%S")
        return naive.replace(tzinfo=_MADRID_TZ).astimezone(UTC)
    except ValueError:
        return fallback


def provinces_for_polyline(
    polyline: Sequence[tuple[float, float]],
    *,
    pad_deg: float = 0.08,
) -> list[str]:
    """Devuelve los códigos INE provinciales cuyas cajas intersecta la polilínea."""
    if not polyline:
        return []
    seg_boxes: list[tuple[float, float, float, float]] = []
    if len(polyline) == 1:
        lat, lon = polyline[0]
        seg_boxes.append((lat, lat, lon, lon))
    else:
        for i in range(len(polyline) - 1):
            a_lat, a_lon = polyline[i]
            b_lat, b_lon = polyline[i + 1]
            seg_boxes.append(
                (
                    min(a_lat, b_lat),
                    max(a_lat, b_lat),
                    min(a_lon, b_lon),
                    max(a_lon, b_lon),
                )
            )
    matched: list[str] = []
    for pid, (p_min_lat, p_max_lat, p_min_lon, p_max_lon) in SPAIN_PROVINCE_BBOXES.items():
        lo_lat = p_min_lat - pad_deg
        hi_lat = p_max_lat + pad_deg
        lo_lon = p_min_lon - pad_deg
        hi_lon = p_max_lon + pad_deg
        if any(
            not (
                s_max_lat < lo_lat or s_min_lat > hi_lat or s_max_lon < lo_lon or s_min_lon > hi_lon
            )
            for s_min_lat, s_max_lat, s_min_lon, s_max_lon in seg_boxes
        ):
            matched.append(pid)
    return sorted(matched)


def _compact_miteco_payload(
    payload: dict[str, Any],
    *,
    fixed_fuel_type: FuelType | None = None,
) -> dict[str, Any]:
    """Conserva únicamente los campos necesarios de MITECO antes de guardar en SQLite."""
    raw_list = payload.get("ListaEESSPrecio")
    if not isinstance(raw_list, list):
        return payload
    base_keys = (
        "IDEESS",
        "Rótulo",
        "Municipio",
        "Provincia",
        "Dirección",
        "Horario",
        "Margen",
        "Latitud",
        "Longitud (WGS84)",
    )
    price_keys = (
        ("PrecioProducto", *(field_name for field_name, _ in _MITECO_FUEL_FIELDS))
        if fixed_fuel_type is not None
        else tuple(field_name for field_name, _ in _MITECO_FUEL_FIELDS)
    )
    keep_keys = (*base_keys, *price_keys)
    compact_list: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        compact_list.append({k: item[k] for k in keep_keys if k in item})
    out: dict[str, Any] = {"ListaEESSPrecio": compact_list}
    if "Fecha" in payload:
        out["Fecha"] = payload["Fecha"]
    return out


def parse_miteco_stations(
    payload: dict[str, Any],
    *,
    fixed_fuel_type: FuelType | None = None,
) -> list[MitecoStation]:
    """Convierte el JSON oficial de MITECO a lista tipada de estaciones."""
    raw_list = payload.get("ListaEESSPrecio")
    if not isinstance(raw_list, list):
        raise ValueError("Respuesta MITECO inválida: falta 'ListaEESSPrecio'.")

    stations: list[MitecoStation] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        station_id = str(item.get("IDEESS") or "").strip()
        lat = _parse_coord(item.get("Latitud"), min_val=-90.0, max_val=90.0)
        lon = _parse_coord(item.get("Longitud (WGS84)"), min_val=-180.0, max_val=180.0)
        if not station_id or lat is None or lon is None:
            continue

        prices: dict[FuelType, Decimal] = {}
        if fixed_fuel_type is not None and "PrecioProducto" in item:
            val = _parse_decimal(item.get("PrecioProducto"))
            if val is not None:
                prices[fixed_fuel_type] = val
        else:
            for field_name, fuel_type in _MITECO_FUEL_FIELDS:
                val = _parse_decimal(item.get(field_name))
                if val is not None:
                    prices[fuel_type] = val
        if not prices:
            continue

        raw_margen = str(item.get("Margen") or "N").strip().upper()
        margen = raw_margen[:1] if raw_margen[:1] in {"D", "I", "N"} else "N"
        stations.append(
            MitecoStation(
                station_id=station_id,
                rotulo=str(item.get("Rótulo") or "SIN RÓTULO").strip(),
                municipality=str(item.get("Municipio") or "").strip(),
                province=str(item.get("Provincia") or "").strip(),
                address=str(item.get("Dirección") or "").strip(),
                schedule=str(item.get("Horario") or "L-D: 24H").strip(),
                margen=margen,
                lat=lat,
                lon=lon,
                prices=prices,
            )
        )
    if not stations:
        raise ValueError(
            "Respuesta MITECO sin estaciones válidas (ListaEESSPrecio vacío o corrupto)."
        )
    return stations


class MitecoClient:
    """Cliente directo MITECO con caché TTL de 60 minutos en SQLite local."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 20.0,
        urls: tuple[str, ...] = MITECO_STATIONS_URLS,
    ) -> None:
        self.db = db
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.urls = urls

    def fetch_stations(
        self,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> MitecoFetchResult:
        """Obtiene estaciones MITECO desde caché SQLite (TTL 60 min) o descarga directa."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)

        if self.db is not None:
            cached = self.db.get_cached_miteco(now_utc=current_now, ttl_minutes=60)
            if cached is not None:
                raw_json, fetched_at = cached
                payload = json.loads(raw_json)
                return MitecoFetchResult(
                    stations=parse_miteco_stations(payload),
                    source="sqlite_cache:miteco",
                    degraded_mode=False,
                    data_freshness=_parse_miteco_fecha(payload.get("Fecha"), fetched_at),
                )

        if offline:
            return self._fallback_stale("Modo offline activo: no se descarga el feed MITECO.")

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        errors: list[str] = []
        try:
            for idx, candidate_url in enumerate(self.urls):
                try:
                    resp = client.get(
                        candidate_url,
                        headers={
                            "Accept": "application/json",
                            "User-Agent": _miteco_user_agent(),
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    if not isinstance(payload, dict):
                        raise ValueError("JSON MITECO inesperado: raíz no es objeto.")
                    stations = parse_miteco_stations(payload)
                    if self.db is not None:
                        compact = _compact_miteco_payload(payload)
                        self.db.save_miteco_cache(json.dumps(compact), fetched_at=current_now)
                    warnings = (
                        [
                            "Endpoint primario MITECO no disponible; resuelto vía espejo oficial "
                            f"({candidate_url})."
                        ]
                        if idx > 0
                        else []
                    )
                    return MitecoFetchResult(
                        stations=stations,
                        source="miteco_direct",
                        degraded_mode=False,
                        data_freshness=_parse_miteco_fecha(payload.get("Fecha"), current_now),
                        warnings=warnings,
                    )
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    errors.append(f"{candidate_url}: {exc}")
            return self._fallback_stale(
                f"Error al consultar feed directo MITECO ({'; '.join(errors)})."
            )
        finally:
            if owns_client:
                client.close()

    def _fetch_province_product(
        self,
        *,
        province_id: str,
        product_id: str,
        fuel_type: FuelType,
        current_now: datetime,
        http_client: httpx.Client | None,
    ) -> tuple[list[MitecoStation], datetime, list[str]]:
        errors: list[str] = []
        owns = http_client is None
        client = http_client or httpx.Client(timeout=10.0)
        try:
            for idx, tmpl in enumerate(MITECO_PROVINCE_PRODUCT_URL_TEMPLATES):
                url = tmpl.format(province_id=province_id, product_id=product_id)
                try:
                    resp = client.get(
                        url,
                        headers={
                            "Accept": "application/json",
                            "User-Agent": _miteco_user_agent(),
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    if not isinstance(payload, dict):
                        raise ValueError("JSON MITECO provincial inesperado: raíz no es objeto.")
                    stations = parse_miteco_stations(payload, fixed_fuel_type=fuel_type)
                    if self.db is not None:
                        compact = _compact_miteco_payload(payload, fixed_fuel_type=fuel_type)
                        self.db.save_miteco_cache(
                            json.dumps(compact),
                            fetched_at=current_now,
                            cache_key=f"prov:{province_id}:prod:{product_id}",
                        )
                    warnings = (
                        [
                            f"Endpoint primario MITECO provincial ({province_id}) no disponible; "
                            f"resuelto vía espejo oficial."
                        ]
                        if idx > 0
                        else []
                    )
                    return (
                        stations,
                        _parse_miteco_fecha(payload.get("Fecha"), current_now),
                        warnings,
                    )
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    errors.append(f"{url}: {exc}")
            raise ValueError("; ".join(errors))
        finally:
            if owns:
                client.close()

    def fetch_stations_for_corridor(
        self,
        polyline: Sequence[tuple[float, float]],
        fuel_type: FuelType,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> MitecoFetchResult:
        """Descarga en paralelo solo las provincias y producto del corredor con caché SQLite."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)

        if self.db is not None:
            cached_all = self.db.get_cached_miteco(now_utc=current_now, ttl_minutes=60)
            if cached_all is not None:
                raw_json, fetched_at = cached_all
                payload = json.loads(raw_json)
                return MitecoFetchResult(
                    stations=parse_miteco_stations(payload),
                    source="sqlite_cache:miteco",
                    degraded_mode=False,
                    data_freshness=_parse_miteco_fecha(payload.get("Fecha"), fetched_at),
                )

        if self.urls != MITECO_STATIONS_URLS:
            return self.fetch_stations(offline=offline, now_utc=current_now)

        prov_ids = provinces_for_polyline(polyline)
        prod_id = _MITECO_PRODUCT_IDS.get(fuel_type)
        if not prov_ids or len(prov_ids) > 14 or prod_id is None:
            return self.fetch_stations(offline=offline, now_utc=current_now)

        stations_by_id: dict[str, MitecoStation] = {}
        missing: list[str] = []
        freshness_dates: list[datetime] = []
        warnings: list[str] = []
        used_stale = False
        used_network = False

        for pid in prov_ids:
            cache_key = f"prov:{pid}:prod:{prod_id}"
            cached = (
                self.db.get_cached_miteco(
                    now_utc=current_now,
                    ttl_minutes=60,
                    cache_key=cache_key,
                )
                if self.db is not None
                else None
            )
            if cached is not None:
                raw_json, fetched_at = cached
                payload = json.loads(raw_json)
                for st in parse_miteco_stations(payload, fixed_fuel_type=fuel_type):
                    stations_by_id[st.station_id] = st
                freshness_dates.append(_parse_miteco_fecha(payload.get("Fecha"), fetched_at))
            else:
                missing.append(pid)

        if missing:
            if offline:
                for pid in missing:
                    stale = (
                        self.db.get_stale_cached_miteco(cache_key=f"prov:{pid}:prod:{prod_id}")
                        if self.db is not None
                        else None
                    )
                    if stale is None:
                        return self.fetch_stations(offline=True, now_utc=current_now)
                    raw_json, fetched_at = stale
                    payload = json.loads(raw_json)
                    for st in parse_miteco_stations(payload, fixed_fuel_type=fuel_type):
                        stations_by_id[st.station_id] = st
                    freshness_dates.append(fetched_at)
                    used_stale = True
            else:
                try:
                    if self._http_client is None:
                        with ThreadPoolExecutor(max_workers=min(6, len(missing))) as pool:
                            futures = [
                                pool.submit(
                                    self._fetch_province_product,
                                    province_id=pid,
                                    product_id=prod_id,
                                    fuel_type=fuel_type,
                                    current_now=current_now,
                                    http_client=None,
                                )
                                for pid in missing
                            ]
                            for fut in futures:
                                prov_stations, prov_dt, prov_warns = fut.result()
                                for st in prov_stations:
                                    stations_by_id[st.station_id] = st
                                freshness_dates.append(prov_dt)
                                warnings.extend(prov_warns)
                    else:
                        for pid in missing:
                            prov_stations, prov_dt, prov_warns = self._fetch_province_product(
                                province_id=pid,
                                product_id=prod_id,
                                fuel_type=fuel_type,
                                current_now=current_now,
                                http_client=self._http_client,
                            )
                            for st in prov_stations:
                                stations_by_id[st.station_id] = st
                            freshness_dates.append(prov_dt)
                            warnings.extend(prov_warns)
                    used_network = True
                except (httpx.HTTPError, ValueError, TypeError):
                    return self.fetch_stations(offline=offline, now_utc=current_now)

        if not stations_by_id:
            return self.fetch_stations(offline=offline, now_utc=current_now)

        if used_stale:
            source = "sqlite_stale_cache:miteco_provincial"
            warnings.append("Modo offline activo: usando caché provincial de MITECO.")
        elif used_network:
            source = "miteco_provincial"
        else:
            source = "sqlite_cache:miteco_provincial"

        return MitecoFetchResult(
            stations=list(stations_by_id.values()),
            source=source,
            degraded_mode=used_stale,
            data_freshness=min(freshness_dates) if freshness_dates else current_now,
            warnings=warnings,
        )

    def _fallback_stale(self, reason: str) -> MitecoFetchResult:
        if self.db is not None:
            stale = self.db.get_stale_cached_miteco()
            if stale is not None:
                raw_json, fetched_at = stale
                payload = json.loads(raw_json)
                return MitecoFetchResult(
                    stations=parse_miteco_stations(payload),
                    source="sqlite_stale_cache:miteco",
                    degraded_mode=True,
                    data_freshness=fetched_at,
                    warnings=[f"{reason} Usando caché local de MITECO en modo degradado."],
                )
        return MitecoFetchResult(
            stations=[],
            source="unavailable",
            degraded_mode=True,
            data_freshness=None,
            warnings=[f"{reason} No hay estaciones MITECO cacheadas en SQLite."],
        )
