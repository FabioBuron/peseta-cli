"""Tablas fiscales versionadas por rango de fechas y territorio."""

from peseta_core.fiscal.gas_rules import (
    GAS_FISCAL_RULESETS,
    GasFiscalRuleSet,
    GasFiscalSubperiod,
    GasToll,
    get_gas_fiscal_ruleset,
    split_gas_fiscal_subperiods,
)
from peseta_core.fiscal.rules import (
    CENT,
    FISCAL_RULESETS,
    OMIE_2024_PREV_MONTH_EUR_MWH,
    FiscalRuleSet,
    FiscalSubperiod,
    Territory,
    get_fiscal_ruleset,
    resolve_vat_rate,
    round_eur,
    split_fiscal_subperiods,
    territory_from_postal_code,
)

__all__ = [
    "CENT",
    "FISCAL_RULESETS",
    "GAS_FISCAL_RULESETS",
    "OMIE_2024_PREV_MONTH_EUR_MWH",
    "FiscalRuleSet",
    "FiscalSubperiod",
    "GasFiscalRuleSet",
    "GasFiscalSubperiod",
    "GasToll",
    "Territory",
    "get_fiscal_ruleset",
    "get_gas_fiscal_ruleset",
    "resolve_vat_rate",
    "round_eur",
    "split_fiscal_subperiods",
    "split_gas_fiscal_subperiods",
    "territory_from_postal_code",
]
