"""Parser CSV multi-distribuidora sin PII y optimizador de potencia P1/P2."""

from typing import TYPE_CHECKING, Any

from peseta_core.energy.power_optimizer import (
    ACCESS_RIGHTS_EUR_PER_KW,
    DEFAULT_HOURLY_MARGIN_PCT,
    DEFAULT_QUARTER_HOURLY_MARGIN_PCT,
    EXTENSION_RIGHTS_EUR_PER_KW,
    HOOKUP_RIGHTS_EUR,
    CsvGranularity,
    DistributorFormat,
    PowerAction,
    PowerOptimizationResult,
    optimize_contracted_power,
)
from peseta_core.energy.solar_ev_sim import (
    BATTERY_ROUNDTRIP_EFFICIENCY,
    DEFAULT_CHARGER_POWER_KW,
    DEFAULT_EV_CONSUMPTION_KWH_100KM,
    DEFAULT_GASOLINE_EUR_L,
    DEFAULT_GASOLINE_L_100KM,
    DEFAULT_PUBLIC_FAST_EUR_KWH,
    SOLAR_ZONE_ANNUAL_KWH_PER_KWP,
    EvHourlyChargingSimulation,
    SolarSelfConsumptionSimulation,
    SolarZone,
    build_ev_hourly_charging_simulation,
    infer_solar_zone_from_postal_code,
    inject_ev_valley_charging_hourly,
    normalize_solar_zone,
    simulate_solar_self_consumption,
)

if TYPE_CHECKING:
    from peseta_core.energy.csv_parser import (
        MAX_DISTRIBUTOR_CSV_BYTES,
        DistributorCsvDataset,
        parse_distributor_csv,
        read_distributor_csv,
        validate_safe_csv_path,
    )

_CSV_EXPORTS = frozenset(
    {
        "MAX_DISTRIBUTOR_CSV_BYTES",
        "DistributorCsvDataset",
        "parse_distributor_csv",
        "read_distributor_csv",
        "validate_safe_csv_path",
    }
)


def __getattr__(name: str) -> Any:
    """Importa el parser CSV bajo demanda para evitar ciclos con electricity.simulator."""
    if name in _CSV_EXPORTS:
        from peseta_core.energy import csv_parser

        return getattr(csv_parser, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ACCESS_RIGHTS_EUR_PER_KW",
    "BATTERY_ROUNDTRIP_EFFICIENCY",
    "DEFAULT_CHARGER_POWER_KW",
    "DEFAULT_EV_CONSUMPTION_KWH_100KM",
    "DEFAULT_GASOLINE_EUR_L",
    "DEFAULT_GASOLINE_L_100KM",
    "DEFAULT_HOURLY_MARGIN_PCT",
    "DEFAULT_PUBLIC_FAST_EUR_KWH",
    "DEFAULT_QUARTER_HOURLY_MARGIN_PCT",
    "EXTENSION_RIGHTS_EUR_PER_KW",
    "HOOKUP_RIGHTS_EUR",
    "MAX_DISTRIBUTOR_CSV_BYTES",
    "SOLAR_ZONE_ANNUAL_KWH_PER_KWP",
    "CsvGranularity",
    "DistributorCsvDataset",
    "DistributorFormat",
    "EvHourlyChargingSimulation",
    "PowerAction",
    "PowerOptimizationResult",
    "SolarSelfConsumptionSimulation",
    "SolarZone",
    "build_ev_hourly_charging_simulation",
    "infer_solar_zone_from_postal_code",
    "inject_ev_valley_charging_hourly",
    "normalize_solar_zone",
    "optimize_contracted_power",
    "parse_distributor_csv",
    "read_distributor_csv",
    "simulate_solar_self_consumption",
    "validate_safe_csv_path",
]
