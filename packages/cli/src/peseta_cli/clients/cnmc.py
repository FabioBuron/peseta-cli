"""Cliente directo de la API pública CNMC (luz + gas) con caché SQLite compacta de 24 h."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, TypeAdapter

from peseta_cli import __version__
from peseta_cli.clients.mirror import (
    CNMC_MIRROR_URL,
    download_mirror_json,
    is_mirror_disabled,
)
from peseta_cli.storage.db import LocalDatabase
from peseta_core.cnmc import (
    CNMC_ATTRIBUTION,
    CNMC_PUBLIC_OFFERS_URL,
    CNMC_PUBLIC_PARAMS_URL,
    parse_cnmc_electricity_tariffs,
    parse_cnmc_gas_tariffs,
)
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.electricity.simulator import ElectricityTariff
from peseta_core.gas.models import GasTariff

CNMC_MIRROR_MAX_COMPRESSED_BYTES = 2 * 1024 * 1024
CNMC_MIRROR_MAX_DECOMPRESSED_BYTES = 12 * 1024 * 1024

_CNMC_DISABLED_VALUES = {"off", "0", "false", "disabled", "none"}
_ELEC_ADAPTER = TypeAdapter(list[ElectricityTariff])
_GAS_ADAPTER = TypeAdapter(list[GasTariff])


def _cnmc_live_enabled() -> bool:
    raw = os.environ.get("PESETA_CNMC_LIVE", "on").strip().lower()
    return raw not in _CNMC_DISABLED_VALUES


def _public_user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


class CnmcElectricityFetchResult(BaseModel):
    """Resultado de lectura local/directa del catálogo eléctrico CNMC."""

    tariffs: list[ElectricityTariff] = Field(default_factory=list)
    catalog_source: Literal["cnmc_live", "cnmc_mirror", "vps_lkg"] = "cnmc_live"
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    warnings: list[str] = Field(default_factory=list)


class CnmcGasFetchResult(BaseModel):
    """Resultado de lectura local/directa del catálogo de gas CNMC."""

    tariffs: list[GasTariff] = Field(default_factory=list)
    catalog_source: Literal["cnmc_live", "cnmc_mirror", "vps_lkg"] = "cnmc_live"
    source: str
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    warnings: list[str] = Field(default_factory=list)


class CnmcPublicClient:
    """Descarga ofertas oficiales CNMC una sola vez al día y guarda ambos catálogos compactos."""

    def __init__(
        self,
        *,
        db: LocalDatabase | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        offers_url: str = CNMC_PUBLIC_OFFERS_URL,
        params_url: str = CNMC_PUBLIC_PARAMS_URL,
        allow_mirror: bool = True,
        mirror_url: str = CNMC_MIRROR_URL,
        mirror_http_client: httpx.Client | None = None,
    ) -> None:
        self.db = db
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.offers_url = offers_url
        self.params_url = params_url
        self.allow_mirror = allow_mirror
        self.mirror_url = mirror_url
        self._mirror_http_client = mirror_http_client

    def _mirror_enabled(self) -> bool:
        return self.allow_mirror and not is_mirror_disabled()

    def _download_cnmc_mirror(
        self,
        now_utc: datetime,
    ) -> tuple[list[ElectricityTariff], list[GasTariff], str, datetime] | None:
        # Aislamiento estricto en tests que inyectan http_client sin mirror_http_client.
        if not self._mirror_enabled():
            return None
        if self._mirror_http_client is None and self._http_client is not None:
            return None
        payload = download_mirror_json(
            self.mirror_url,
            gzipped=True,
            max_compressed_bytes=CNMC_MIRROR_MAX_COMPRESSED_BYTES,
            max_decompressed_bytes=CNMC_MIRROR_MAX_DECOMPRESSED_BYTES,
            timeout_seconds=10.0,
            user_agent=_public_user_agent(),
            http_client=self._mirror_http_client,
        )
        if payload is None:
            return None
        try:
            elec_raw = payload.get("electricity")
            gas_raw = payload.get("gas")
            elec_tariffs = (
                _ELEC_ADAPTER.validate_python(elec_raw) if isinstance(elec_raw, list) else []
            )
            gas_tariffs = _GAS_ADAPTER.validate_python(gas_raw) if isinstance(gas_raw, list) else []
        except ValueError:
            return None
        if not elec_tariffs and not gas_tariffs:
            return None

        snapshot_dt = now_utc
        raw_fetched = payload.get("fetched_at_utc")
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
        snap_id = str(
            payload.get("snapshot_id") or f"cnmc-{snapshot_dt.date().isoformat()}"
        ).strip()

        if self.db is not None:
            if len(elec_tariffs) >= 5:
                elec_json = _ELEC_ADAPTER.dump_json(
                    elec_tariffs, exclude_none=True, exclude_defaults=True
                ).decode("utf-8")
                self.db.save_catalog_cache(
                    "electricity",
                    snapshot_id=snap_id,
                    catalog_source="cnmc_mirror",
                    payload_json=elec_json,
                    fetched_at=snapshot_dt,
                )
            if len(gas_tariffs) >= 5:
                gas_json = _GAS_ADAPTER.dump_json(
                    gas_tariffs, exclude_none=True, exclude_defaults=True
                ).decode("utf-8")
                self.db.save_catalog_cache(
                    "gas",
                    snapshot_id=snap_id,
                    catalog_source="cnmc_mirror",
                    payload_json=gas_json,
                    fetched_at=snapshot_dt,
                )
        return elec_tariffs, gas_tariffs, snap_id, snapshot_dt

    def _load_fresh_electricity(self, now_utc: datetime) -> CnmcElectricityFetchResult | None:
        if self.db is None:
            return None
        cached = self.db.get_cached_catalog("electricity", now_utc=now_utc, ttl_hours=24)
        if cached is None:
            return None
        snap_id, cat_src, fetched_at, payload_json = cached
        tariffs = _ELEC_ADAPTER.validate_json(payload_json)
        if not tariffs:
            return None
        if cat_src == "cnmc_mirror":
            warn = (
                f"Usando snapshot espejo diario CNMC de GitHub en caché local ({snap_id}) "
                "en modo degradado."
            )
            return CnmcElectricityFetchResult(
                tariffs=tariffs,
                catalog_source="cnmc_mirror",
                source=f"sqlite_cache:mirror:github_cnmc_snapshot:{snap_id}",
                degraded_mode=True,
                data_freshness=fetched_at,
                warnings=[warn],
            )
        norm_src: Literal["cnmc_live", "vps_lkg"] = (
            "vps_lkg" if cat_src == "vps_lkg" else "cnmc_live"
        )
        return CnmcElectricityFetchResult(
            tariffs=tariffs,
            catalog_source=norm_src,
            source=f"sqlite_cache:{norm_src}:{snap_id}",
            degraded_mode=False,
            data_freshness=fetched_at,
        )

    def _load_fresh_gas(self, now_utc: datetime) -> CnmcGasFetchResult | None:
        if self.db is None:
            return None
        cached = self.db.get_cached_catalog("gas", now_utc=now_utc, ttl_hours=24)
        if cached is None:
            return None
        snap_id, cat_src, fetched_at, payload_json = cached
        tariffs = _GAS_ADAPTER.validate_json(payload_json)
        if not tariffs:
            return None
        if cat_src == "cnmc_mirror":
            warn = (
                f"Usando snapshot espejo diario CNMC de GitHub en caché local ({snap_id}) "
                "en modo degradado."
            )
            return CnmcGasFetchResult(
                tariffs=tariffs,
                catalog_source="cnmc_mirror",
                source=f"sqlite_cache:mirror:github_cnmc_snapshot:{snap_id}",
                degraded_mode=True,
                data_freshness=fetched_at,
                warnings=[warn],
            )
        norm_src: Literal["cnmc_live", "vps_lkg"] = (
            "vps_lkg" if cat_src == "vps_lkg" else "cnmc_live"
        )
        return CnmcGasFetchResult(
            tariffs=tariffs,
            catalog_source=norm_src,
            source=f"sqlite_cache:{norm_src}:{snap_id}",
            degraded_mode=False,
            data_freshness=fetched_at,
        )

    def _load_stale_electricity(self, warning: str | None) -> CnmcElectricityFetchResult | None:
        if self.db is None:
            return None
        cached = self.db.get_stale_catalog_cache("electricity")
        if cached is None:
            return None
        snap_id, cat_src, fetched_at, payload_json = cached
        tariffs = _ELEC_ADAPTER.validate_json(payload_json)
        if not tariffs:
            return None
        if cat_src == "cnmc_mirror":
            mirror_warn = warning or (
                f"Usando snapshot espejo diario CNMC de GitHub caducado ({snap_id}) "
                "en modo degradado."
            )
            return CnmcElectricityFetchResult(
                tariffs=tariffs,
                catalog_source="cnmc_mirror",
                source=f"sqlite_stale:mirror:github_cnmc_snapshot:{snap_id}",
                degraded_mode=True,
                data_freshness=fetched_at,
                warnings=[mirror_warn],
            )
        norm_src: Literal["cnmc_live", "vps_lkg"] = (
            "vps_lkg" if cat_src == "vps_lkg" else "cnmc_live"
        )
        return CnmcElectricityFetchResult(
            tariffs=tariffs,
            catalog_source=norm_src,
            source=f"sqlite_stale:{norm_src}:{snap_id}",
            degraded_mode=bool(warning),
            data_freshness=fetched_at,
            warnings=[warning] if warning else [],
        )

    def _load_stale_gas(self, warning: str | None) -> CnmcGasFetchResult | None:
        if self.db is None:
            return None
        cached = self.db.get_stale_catalog_cache("gas")
        if cached is None:
            return None
        snap_id, cat_src, fetched_at, payload_json = cached
        tariffs = _GAS_ADAPTER.validate_json(payload_json)
        if not tariffs:
            return None
        if cat_src == "cnmc_mirror":
            mirror_warn = warning or (
                f"Usando snapshot espejo diario CNMC de GitHub caducado ({snap_id}) "
                "en modo degradado."
            )
            return CnmcGasFetchResult(
                tariffs=tariffs,
                catalog_source="cnmc_mirror",
                source=f"sqlite_stale:mirror:github_cnmc_snapshot:{snap_id}",
                degraded_mode=True,
                data_freshness=fetched_at,
                warnings=[mirror_warn],
            )
        norm_src: Literal["cnmc_live", "vps_lkg"] = (
            "vps_lkg" if cat_src == "vps_lkg" else "cnmc_live"
        )
        return CnmcGasFetchResult(
            tariffs=tariffs,
            catalog_source=norm_src,
            source=f"sqlite_stale:{norm_src}:{snap_id}",
            degraded_mode=bool(warning),
            data_freshness=fetched_at,
            warnings=[warning] if warning else [],
        )

    def _download_and_store_both(
        self,
        now_utc: datetime,
    ) -> tuple[list[ElectricityTariff], list[GasTariff], str, list[str]]:
        madrid_day = now_utc.astimezone(MADRID_TZ).date()
        fecha_str = madrid_day.strftime("%d/%m/%Y")
        snap_id = f"cnmc-{madrid_day.isoformat()}"
        headers = {
            "Accept": "application/json",
            "User-Agent": _public_user_agent(),
        }
        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        warnings: list[str] = []
        try:
            offers_resp = client.get(
                self.offers_url,
                params={"fecha": fecha_str},
                headers=headers,
            )
            offers_resp.raise_for_status()
            raw_offers = offers_resp.json()

            raw_params: Any = []
            try:
                params_resp = client.get(
                    self.params_url,
                    params={"fecha": fecha_str},
                    headers=headers,
                )
                if params_resp.status_code == 200:
                    raw_params = params_resp.json()
            except (httpx.HTTPError, ValueError):
                warnings.append(
                    "Parámetros TUR CNMC no disponibles temporalmente; se usa referencia BOE local."
                )
        finally:
            if owns_client:
                client.close()

        elec_tariffs = parse_cnmc_electricity_tariffs(raw_offers, reference_date=madrid_day)
        gas_tariffs = parse_cnmc_gas_tariffs(raw_offers, raw_params, reference_date=madrid_day)

        if self.db is not None:
            if len(elec_tariffs) >= 5:
                elec_json = _ELEC_ADAPTER.dump_json(
                    elec_tariffs, exclude_none=True, exclude_defaults=True
                ).decode("utf-8")
                self.db.save_catalog_cache(
                    "electricity",
                    snapshot_id=snap_id,
                    catalog_source="cnmc_live",
                    payload_json=elec_json,
                    fetched_at=now_utc,
                )
            if len(gas_tariffs) >= 5:
                gas_json = _GAS_ADAPTER.dump_json(
                    gas_tariffs, exclude_none=True, exclude_defaults=True
                ).decode("utf-8")
                self.db.save_catalog_cache(
                    "gas",
                    snapshot_id=snap_id,
                    catalog_source="cnmc_live",
                    payload_json=gas_json,
                    fetched_at=now_utc,
                )

        return elec_tariffs, gas_tariffs, snap_id, warnings

    def fetch_electricity_tariffs(
        self,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> tuple[CnmcElectricityFetchResult | None, list[str], bool]:
        """Devuelve (resultado, warnings, degraded) para tarifas eléctricas CNMC."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        fresh = self._load_fresh_electricity(current_now)
        if fresh is not None:
            return fresh, list(fresh.warnings), fresh.degraded_mode

        if offline:
            stale = self._load_stale_electricity(warning=None)
            if stale is not None:
                return stale, list(stale.warnings), stale.degraded_mode
            return None, [], False

        if not _cnmc_live_enabled():
            return None, [], False

        try:
            elec_tariffs, _, snap_id, dl_warnings = self._download_and_store_both(current_now)
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            mirror_data = self._download_cnmc_mirror(current_now)
            if mirror_data is not None and len(mirror_data[0]) >= 5:
                m_elec, _, m_snap_id, m_dt = mirror_data
                m_warn = (
                    f"API pública CNMC no disponible ({type(exc).__name__}); usando snapshot "
                    f"espejo diario de GitHub ({m_dt.strftime('%Y-%m-%d %H:%M UTC')}) "
                    "en modo degradado."
                )
                return (
                    CnmcElectricityFetchResult(
                        tariffs=m_elec,
                        catalog_source="cnmc_mirror",
                        source=f"mirror:github_cnmc_snapshot:{m_snap_id}",
                        degraded_mode=True,
                        data_freshness=m_dt,
                        warnings=[m_warn],
                    ),
                    [m_warn],
                    True,
                )
            warn = (
                f"API pública CNMC no disponible ({type(exc).__name__}); "
                "usando caché local o catálogo curado."
            )
            stale = self._load_stale_electricity(warning=warn)
            if stale is not None:
                return stale, stale.warnings, True
            return None, [warn], True

        if len(elec_tariffs) < 5:
            mirror_data = self._download_cnmc_mirror(current_now)
            if mirror_data is not None and len(mirror_data[0]) >= 5:
                m_elec, _, m_snap_id, m_dt = mirror_data
                m_warn = (
                    f"API pública CNMC devolvió pocas ofertas eléctricas ({len(elec_tariffs)}); "
                    f"usando snapshot espejo diario de GitHub "
                    f"({m_dt.strftime('%Y-%m-%d %H:%M UTC')}) en modo degradado."
                )
                return (
                    CnmcElectricityFetchResult(
                        tariffs=m_elec,
                        catalog_source="cnmc_mirror",
                        source=f"mirror:github_cnmc_snapshot:{m_snap_id}",
                        degraded_mode=True,
                        data_freshness=m_dt,
                        warnings=[m_warn],
                    ),
                    [m_warn],
                    True,
                )
            warn = (
                f"API pública CNMC devolvió pocas ofertas eléctricas ({len(elec_tariffs)}); "
                "usando caché local o catálogo curado."
            )
            stale = self._load_stale_electricity(warning=warn)
            if stale is not None:
                return stale, stale.warnings, True
            return None, [warn], True

        return (
            CnmcElectricityFetchResult(
                tariffs=elec_tariffs,
                catalog_source="cnmc_live",
                source=f"cnmc_public:{snap_id}",
                degraded_mode=False,
                data_freshness=current_now,
                warnings=dl_warnings,
            ),
            dl_warnings,
            False,
        )

    def fetch_gas_tariffs(
        self,
        *,
        offline: bool = False,
        now_utc: datetime | None = None,
    ) -> tuple[CnmcGasFetchResult | None, list[str], bool]:
        """Devuelve (resultado, warnings, degraded) para tarifas de gas CNMC."""
        current_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        fresh = self._load_fresh_gas(current_now)
        if fresh is not None:
            return fresh, list(fresh.warnings), fresh.degraded_mode

        if offline:
            stale = self._load_stale_gas(warning=None)
            if stale is not None:
                return stale, list(stale.warnings), stale.degraded_mode
            return None, [], False

        if not _cnmc_live_enabled():
            return None, [], False

        try:
            _, gas_tariffs, snap_id, dl_warnings = self._download_and_store_both(current_now)
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            mirror_data = self._download_cnmc_mirror(current_now)
            if mirror_data is not None and len(mirror_data[1]) >= 5:
                _, m_gas, m_snap_id, m_dt = mirror_data
                m_warn = (
                    f"API pública CNMC no disponible ({type(exc).__name__}); usando snapshot "
                    f"espejo diario de GitHub ({m_dt.strftime('%Y-%m-%d %H:%M UTC')}) "
                    "en modo degradado."
                )
                return (
                    CnmcGasFetchResult(
                        tariffs=m_gas,
                        catalog_source="cnmc_mirror",
                        source=f"mirror:github_cnmc_snapshot:{m_snap_id}",
                        degraded_mode=True,
                        data_freshness=m_dt,
                        warnings=[m_warn],
                    ),
                    [m_warn],
                    True,
                )
            warn = (
                f"API pública CNMC no disponible ({type(exc).__name__}); "
                "usando caché local o catálogo curado."
            )
            stale = self._load_stale_gas(warning=warn)
            if stale is not None:
                return stale, stale.warnings, True
            return None, [warn], True

        if len(gas_tariffs) < 5:
            mirror_data = self._download_cnmc_mirror(current_now)
            if mirror_data is not None and len(mirror_data[1]) >= 5:
                _, m_gas, m_snap_id, m_dt = mirror_data
                m_warn = (
                    f"API pública CNMC devolvió pocas ofertas de gas ({len(gas_tariffs)}); "
                    f"usando snapshot espejo diario de GitHub "
                    f"({m_dt.strftime('%Y-%m-%d %H:%M UTC')}) en modo degradado."
                )
                return (
                    CnmcGasFetchResult(
                        tariffs=m_gas,
                        catalog_source="cnmc_mirror",
                        source=f"mirror:github_cnmc_snapshot:{m_snap_id}",
                        degraded_mode=True,
                        data_freshness=m_dt,
                        warnings=[m_warn],
                    ),
                    [m_warn],
                    True,
                )
            warn = (
                f"API pública CNMC devolvió pocas ofertas de gas ({len(gas_tariffs)}); "
                "usando caché local o catálogo curado."
            )
            stale = self._load_stale_gas(warning=warn)
            if stale is not None:
                return stale, stale.warnings, True
            return None, [warn], True

        return (
            CnmcGasFetchResult(
                tariffs=gas_tariffs,
                catalog_source="cnmc_live",
                source=f"cnmc_public:{snap_id}",
                degraded_mode=False,
                data_freshness=current_now,
                warnings=dl_warnings,
            ),
            dl_warnings,
            False,
        )


__all__ = [
    "CNMC_ATTRIBUTION",
    "CNMC_PUBLIC_OFFERS_URL",
    "CNMC_PUBLIC_PARAMS_URL",
    "CnmcElectricityFetchResult",
    "CnmcGasFetchResult",
    "CnmcPublicClient",
]
