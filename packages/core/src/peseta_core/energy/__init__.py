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
    "DEFAULT_HOURLY_MARGIN_PCT",
    "DEFAULT_QUARTER_HOURLY_MARGIN_PCT",
    "EXTENSION_RIGHTS_EUR_PER_KW",
    "HOOKUP_RIGHTS_EUR",
    "MAX_DISTRIBUTOR_CSV_BYTES",
    "CsvGranularity",
    "DistributorCsvDataset",
    "DistributorFormat",
    "PowerAction",
    "PowerOptimizationResult",
    "optimize_contracted_power",
    "parse_distributor_csv",
    "read_distributor_csv",
    "validate_safe_csv_path",
]
