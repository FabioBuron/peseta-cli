"""Cliente HTTP síncrono para conectar peseta-cli con el backend VPS FastAPI."""

import math
import os
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from peseta_cli import __version__
from peseta_core.electricity.simulator import CatalogSource, ElectricityTariff, HourlyPricePoint
from peseta_core.fuel.models import (
    FuelError,
    FuelRouteOptimizationResult,
    FuelRouteRequest,
    GeoPoint,
)
from peseta_core.gas.models import GasTariff
from peseta_core.telco import TelcoCatalogSource, TelcoTariffOffer


class VpsUnavailableError(RuntimeError):
    """Error lanzado cuando el VPS no responde o devuelve fallo de servidor."""


class VpsRateLimitedError(VpsUnavailableError):
    """Error lanzado cuando el VPS responde HTTP 429 (límite de peticiones)."""

    status_code: int = 429

    def __init__(
        self,
        message: str | None = None,
        *,
        retry_after_seconds: int | None = None,
        path: str = "",
        detail: str | None = None,
    ) -> None:
        self.status_code = 429
        self.retry_after_seconds = retry_after_seconds
        self.path = path
        self.detail = detail
        if message is None:
            if retry_after_seconds is not None:
                message = (
                    f"Límite de peticiones alcanzado (HTTP 429). "
                    f"Reintenta en {retry_after_seconds} segundos."
                )
            else:
                message = "Límite de peticiones alcanzado (HTTP 429)."
        super().__init__(message)


def _parse_retry_after_header(raw: str | None) -> int | None:
    """Parsea Retry-After como segundos enteros o fecha HTTP RFC 7231."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        seconds = int(cleaned)
    except ValueError:
        pass
    else:
        return max(1, seconds)
    try:
        dt = parsedate_to_datetime(cleaned)
    except (TypeError, ValueError, IndexError):
        return None
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return max(1, math.ceil((dt - datetime.now(UTC)).total_seconds()))


class VpsClient:
    """Cliente ligero con timeouts cortos para consultar PESETA_API_URL."""

    def __init__(
        self,
        base_url: str,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_env(cls, *, timeout_seconds: float = 5.0) -> "VpsClient | None":
        """Construye un VpsClient si PESETA_API_URL está configurado en el entorno."""
        raw_url = os.environ.get("PESETA_API_URL", "").strip()
        if not raw_url:
            return None
        return cls(raw_url, timeout_seconds=timeout_seconds)

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        try:
            resp = client.request(
                method,
                f"{self.base_url}{path}",
                params=params,
                json=json_body,
                headers={
                    "User-Agent": f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"
                },
            )
            if resp.status_code == 429:
                retry_after = _parse_retry_after_header(resp.headers.get("retry-after"))
                rate_detail: str | None = None
                try:
                    err_data = resp.json()
                except ValueError:
                    err_data = None
                if isinstance(err_data, dict):
                    raw_detail = err_data.get("detail")
                    if raw_detail:
                        rate_detail = str(raw_detail)
                    if retry_after is None:
                        for key in ("retry_after_seconds", "retry_after"):
                            raw_val = err_data.get(key)
                            if raw_val is None or isinstance(raw_val, bool):
                                continue
                            if isinstance(raw_val, int):
                                retry_after = max(1, raw_val)
                                break
                            if isinstance(raw_val, float):
                                retry_after = max(1, math.ceil(raw_val))
                                break
                            if isinstance(raw_val, str):
                                retry_after = _parse_retry_after_header(raw_val)
                                if retry_after is not None:
                                    break
                if retry_after is not None:
                    message = (
                        f"Límite de peticiones alcanzado en {path} (HTTP 429). "
                        f"Reintenta en {retry_after} segundos."
                    )
                else:
                    message = f"Límite de peticiones alcanzado en {path} (HTTP 429)."
                raise VpsRateLimitedError(
                    message,
                    retry_after_seconds=retry_after,
                    path=path,
                    detail=rate_detail,
                )
            if resp.status_code == 422:
                detail = "Petición inválida al servidor."
                try:
                    err_data = resp.json()
                    if isinstance(err_data, dict) and err_data.get("detail"):
                        detail = str(err_data["detail"])
                except ValueError:
                    pass
                raise FuelError(detail)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise VpsUnavailableError("Respuesta inesperada del VPS (raíz no es objeto).")
            return data
        except (httpx.HTTPError, ValueError) as exc:
            if isinstance(exc, (FuelError, VpsRateLimitedError)):
                raise
            raise VpsUnavailableError(f"VPS inaccesible en {self.base_url}{path}: {exc}") from exc
        finally:
            if owns_client:
                client.close()

    def get_pvpc(
        self,
        start_date: date,
        end_date: date,
        *,
        geo_id: int = 8741,
    ) -> tuple[list[HourlyPricePoint], datetime | None, list[str]]:
        """Consulta GET /v1/pvpc en el VPS."""
        payload = self._request_json(
            "GET",
            "/v1/pvpc",
            params={
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "geo_id": str(geo_id),
            },
        )
        raw_rows = payload.get("rows")
        if not isinstance(raw_rows, list):
            raise VpsUnavailableError("Respuesta /v1/pvpc sin lista 'rows'.")

        prices = [
            HourlyPricePoint(
                ts_utc=datetime.fromisoformat(str(row["ts_utc"])).astimezone(UTC),
                price_eur_kwh=Decimal(str(row["price_eur_kwh"])),
            )
            for row in raw_rows
            if isinstance(row, dict)
        ]
        raw_fresh = payload.get("data_freshness")
        freshness = datetime.fromisoformat(str(raw_fresh)).astimezone(UTC) if raw_fresh else None
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        return prices, freshness, warnings

    def get_cnmc_tariffs(self) -> tuple[str, list[ElectricityTariff], datetime | None, list[str]]:
        """Consulta GET /v1/tariffs/cnmc (snapshot LKG) y adapta precios anuales."""
        payload = self._request_json("GET", "/v1/tariffs/cnmc")
        raw_offers = payload.get("offers")
        if not isinstance(raw_offers, list):
            raise VpsUnavailableError("Respuesta /v1/tariffs/cnmc sin lista 'offers'.")

        tariffs: list[ElectricityTariff] = []
        for offer in raw_offers:
            if not isinstance(offer, dict):
                continue
            p1_year = (Decimal(str(offer["power_p1_day"])) * Decimal("365")).quantize(
                Decimal("0.000001")
            )
            p2_year = (Decimal(str(offer["power_p2_day"])) * Decimal("365")).quantize(
                Decimal("0.000001")
            )
            tariffs.append(
                ElectricityTariff(
                    offer_id=str(offer["offer_id"]),
                    marketer=str(offer["marketer"]),
                    tariff_name=str(offer["tariff_name"]),
                    mode=offer.get("mode", "three_periods"),
                    power_p1_eur_kw_year=p1_year,
                    power_p2_eur_kw_year=p2_year,
                    energy_p1_eur_kwh=Decimal(str(offer["energy_p1"])),
                    energy_p2_eur_kwh=Decimal(str(offer["energy_p2"])),
                    energy_p3_eur_kwh=Decimal(str(offer["energy_p3"])),
                    indexed_fee_eur_month=Decimal(str(offer.get("indexed_fee_eur_month", "0"))),
                    permanence_months=int(offer.get("permanence_months") or 0),
                )
            )

        snapshot_id = str(payload.get("snapshot_id") or "lkg")
        raw_fresh = payload.get("data_freshness") or payload.get("fetched_at")
        freshness = datetime.fromisoformat(str(raw_fresh)).astimezone(UTC) if raw_fresh else None
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        return snapshot_id, tariffs, freshness, warnings

    def get_electricity_tariffs(
        self,
        *,
        sin_permanencia: bool = False,
    ) -> tuple[str, CatalogSource, list[ElectricityTariff], datetime | None, list[str]]:
        """Consulta GET /v1/electricity/tariffs con degradación limpia a /v1/tariffs/cnmc."""
        params: dict[str, str] | None = {"sin_permanencia": "true"} if sin_permanencia else None
        try:
            payload = self._request_json("GET", "/v1/electricity/tariffs", params=params)
        except VpsRateLimitedError:
            raise
        except VpsUnavailableError as exc:
            if "404" in str(exc):
                snap_id, old_tariffs, fresh, warns = self.get_cnmc_tariffs()
                filtered = (
                    [t for t in old_tariffs if t.permanence_months == 0]
                    if sin_permanencia
                    else old_tariffs
                )
                return snap_id, "vps_lkg", filtered, fresh, warns
            raise

        raw_tariffs = payload.get("tariffs")
        if not isinstance(raw_tariffs, list):
            raise VpsUnavailableError("Respuesta /v1/electricity/tariffs sin lista 'tariffs'.")

        tariffs = [ElectricityTariff.model_validate(item) for item in raw_tariffs]
        raw_fresh = payload.get("as_of")
        freshness = datetime.fromisoformat(str(raw_fresh)).astimezone(UTC) if raw_fresh else None
        raw_src = str(payload.get("catalog_source") or "vps_lkg")
        catalog_src: CatalogSource = (
            "cnmc_live"
            if raw_src == "cnmc_live"
            else ("curated_fallback" if raw_src == "curated_fallback" else "vps_lkg")
        )
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        snap_id = freshness.strftime("%Y%m%dT%H%M%SZ") if freshness else "vps"
        return snap_id, catalog_src, tariffs, freshness, warnings

    def get_gas_tariffs(
        self,
        *,
        toll: str | None = None,
        sin_permanencia: bool = False,
    ) -> tuple[str, CatalogSource, list[GasTariff], datetime | None, list[str]]:
        """Consulta GET /v1/gas/tariffs filtrando opcionalmente por peaje y permanencia."""
        params: dict[str, str] = {}
        if toll is not None:
            params["peaje"] = toll
        if sin_permanencia:
            params["sin_permanencia"] = "true"
        payload = self._request_json("GET", "/v1/gas/tariffs", params=params or None)
        raw_tariffs = payload.get("tariffs")
        if not isinstance(raw_tariffs, list):
            raise VpsUnavailableError("Respuesta /v1/gas/tariffs sin lista 'tariffs'.")

        tariffs = [GasTariff.model_validate(item) for item in raw_tariffs]
        raw_fresh = payload.get("as_of")
        freshness = datetime.fromisoformat(str(raw_fresh)).astimezone(UTC) if raw_fresh else None
        raw_src = str(payload.get("catalog_source") or "vps_lkg")
        catalog_src: CatalogSource = (
            "cnmc_live"
            if raw_src == "cnmc_live"
            else ("curated_fallback" if raw_src == "curated_fallback" else "vps_lkg")
        )
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        snap_id = freshness.strftime("%Y%m%dT%H%M%SZ") if freshness else "vps"
        return snap_id, catalog_src, tariffs, freshness, warnings

    def get_telco_catalog(
        self,
    ) -> tuple[str, TelcoCatalogSource, list[TelcoTariffOffer], datetime | None, list[str]]:
        """Consulta GET /v1/telco/catalog en el VPS."""
        payload = self._request_json("GET", "/v1/telco/catalog")
        raw_offers = payload.get("offers")
        if not isinstance(raw_offers, list):
            raise VpsUnavailableError("Respuesta /v1/telco/catalog sin lista 'offers'.")

        offers = [TelcoTariffOffer.model_validate(item) for item in raw_offers]
        raw_fresh = payload.get("as_of")
        freshness = datetime.fromisoformat(str(raw_fresh)).astimezone(UTC) if raw_fresh else None
        raw_src = str(payload.get("catalog_source") or "curated_fallback")
        catalog_src: TelcoCatalogSource = (
            "cnmc_live"
            if raw_src == "cnmc_live"
            else ("vps_lkg" if raw_src == "vps_lkg" else "curated_fallback")
        )
        version = str(payload.get("version") or "vps")
        warnings = [str(w) for w in (payload.get("warnings") or [])]
        return version, catalog_src, offers, freshness, warnings

    def optimize_fuel_route(self, request: FuelRouteRequest) -> FuelRouteOptimizationResult:
        """Consulta POST /v1/fuel/optimize-route en el VPS."""
        body = request.model_dump(mode="json")
        payload = self._request_json("POST", "/v1/fuel/optimize-route", json_body=body)
        return FuelRouteOptimizationResult.model_validate(payload)

    def geocode(self, query: str) -> tuple[GeoPoint, str, bool]:
        """Consulta GET /v1/geocode en el VPS."""
        payload = self._request_json("GET", "/v1/geocode", params={"q": query})
        point = GeoPoint(
            lat=float(payload["lat"]),
            lon=float(payload["lon"]),
            label=str(payload.get("display_name") or query),
        )
        return point, str(payload.get("source") or "vps:geocode"), bool(payload.get("cached"))
