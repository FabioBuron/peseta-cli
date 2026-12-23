"""Cargadores tipados para el catálogo curado CNMC y el perfil de demostración."""

import json
import tomllib
from datetime import date
from functools import lru_cache
from importlib.resources import files

from pydantic import BaseModel

from peseta_core.electricity.simulator import (
    ElectricityTariff,
    HourlyConsumptionPoint,
    HourlyPricePoint,
    MaximeterPeakPoint,
)
from peseta_core.ev.models import EvCpoCatalog, EvCpoTariffEntry
from peseta_core.fuel.models import DemoFuelScenario
from peseta_core.gas.models import DemoGasScenario, GasTariff
from peseta_core.insurance.models import DemoInsuranceScenario
from peseta_core.telco.models import (
    StreamingCatalogData,
    StreamingServiceOffer,
    TelcoCatalogData,
    TelcoTariffOffer,
)


class CuratedCatalog(BaseModel):
    """Catálogo curado local de tarifas de mercado libre 2.0TD."""

    version: str
    updated_at: date
    source: str
    tariffs: list[ElectricityTariff]


class CuratedGasCatalog(BaseModel):
    """Catálogo curado local de tarifas de Gas Natural (TUR BOE y mercado libre)."""

    version: str
    updated_at: date
    boe_quarter: str
    source: str
    tariffs: list[GasTariff]


class DemoProfile(BaseModel):
    """Perfil ficticio completo para ejecutar peseta --demo completamente offline."""

    profile_name: str
    postal_code: str
    cups: str
    current_marketer: str
    current_tariff_name: str
    qr_url: str
    current_tariff: ElectricityTariff
    hourly_consumption: list[HourlyConsumptionPoint]
    maximeter_peaks: list[MaximeterPeakPoint]
    pvpc_hourly_prices: list[HourlyPricePoint]
    fuel_demo: DemoFuelScenario | None = None
    insurance_demo: DemoInsuranceScenario | None = None
    gas_demo: DemoGasScenario | None = None


@lru_cache(maxsize=1)
def load_curated_catalog() -> CuratedCatalog:
    """Carga (cacheado) el catálogo curado TOML incluido dentro del paquete peseta-core."""
    raw = files("peseta_core.data").joinpath("cnmc_curated.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(raw)
    return CuratedCatalog.model_validate(parsed)


def load_curated_tariffs() -> list[ElectricityTariff]:
    """Devuelve una copia superficial de las tarifas del catálogo curado."""
    return list(load_curated_catalog().tariffs)


@lru_cache(maxsize=1)
def load_curated_gas_catalog() -> CuratedGasCatalog:
    """Carga (cacheado) el catálogo curado TOML de Gas Natural incluido en peseta-core."""
    raw = files("peseta_core.data").joinpath("gas_tariffs_curated.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(raw)
    return CuratedGasCatalog.model_validate(parsed)


def load_curated_gas_tariffs() -> list[GasTariff]:
    """Devuelve una copia superficial de las tarifas de gas del catálogo curado."""
    return list(load_curated_gas_catalog().tariffs)


@lru_cache(maxsize=1)
def load_demo_profile() -> DemoProfile:
    """Carga (cacheado) el perfil ficticio completo demo.json incluido en peseta-core."""
    raw = files("peseta_core.data").joinpath("demo.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)
    return DemoProfile.model_validate(parsed)


@lru_cache(maxsize=1)
def load_curated_telco_catalog() -> TelcoCatalogData:
    """Carga (cacheado) el catálogo curado de tarifas de telecomunicaciones en España."""
    raw = (
        files("peseta_core.data").joinpath("telco_catalog_curated.json").read_text(encoding="utf-8")
    )
    parsed = json.loads(raw)
    return TelcoCatalogData.model_validate(parsed)


def load_curated_telco_offers() -> list[TelcoTariffOffer]:
    """Devuelve una copia superficial de las ofertas telco del catálogo curado."""
    return list(load_curated_telco_catalog().offers)


@lru_cache(maxsize=1)
def load_ev_cpo_catalog() -> EvCpoCatalog:
    """Carga (cacheado) el catálogo curado de tarifas públicas DC de CPOs en España."""
    raw = files("peseta_core.data").joinpath("ev_cpo_catalog.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)
    return EvCpoCatalog.model_validate(parsed)


def load_ev_cpo_operators() -> list[EvCpoTariffEntry]:
    """Devuelve una copia superficial de los operadores CPO del catálogo curado EV."""
    return list(load_ev_cpo_catalog().operators)


@lru_cache(maxsize=1)
def load_curated_streaming_catalog() -> StreamingCatalogData:
    """Carga (cacheado) el catálogo curado de suscripciones de streaming/TV en España."""
    raw = (
        files("peseta_core.data")
        .joinpath("streaming_catalog_curated.json")
        .read_text(encoding="utf-8")
    )
    parsed = json.loads(raw)
    return StreamingCatalogData.model_validate(parsed)


def load_curated_streaming_services() -> list[StreamingServiceOffer]:
    """Devuelve una copia superficial de los servicios de streaming del catálogo curado."""
    return list(load_curated_streaming_catalog().services)
