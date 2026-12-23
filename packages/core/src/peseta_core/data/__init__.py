"""Catálogos curados locales y fixtures de demostración offline."""

from peseta_core.data.loader import (
    CuratedCatalog,
    CuratedGasCatalog,
    DemoProfile,
    load_curated_catalog,
    load_curated_gas_catalog,
    load_curated_gas_tariffs,
    load_curated_streaming_catalog,
    load_curated_streaming_services,
    load_curated_tariffs,
    load_curated_telco_catalog,
    load_curated_telco_offers,
    load_demo_profile,
    load_ev_cpo_catalog,
    load_ev_cpo_operators,
)

__all__ = [
    "CuratedCatalog",
    "CuratedGasCatalog",
    "DemoProfile",
    "load_curated_catalog",
    "load_curated_gas_catalog",
    "load_curated_gas_tariffs",
    "load_curated_streaming_catalog",
    "load_curated_streaming_services",
    "load_curated_tariffs",
    "load_curated_telco_catalog",
    "load_curated_telco_offers",
    "load_demo_profile",
    "load_ev_cpo_catalog",
    "load_ev_cpo_operators",
]
