"""Reglas fiscales versionadas por fecha y territorio para Gas Natural (IEH e IVA/IGIC/IPSI)."""

import calendar
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel

from peseta_core.fiscal.rules import Territory

GasToll = Literal["RL1", "RL2", "RL3"]


class GasFiscalRuleSet(BaseModel):
    """Parámetros fiscales y regulados vigentes de gas natural en un tramo de fechas."""

    valid_from: date
    valid_to: date | None
    territory: Territory
    ieh_eur_kwh: Decimal
    vat_rate: Decimal
    meter_rental_tax_rate: Decimal | None = None
    meter_rental_eur_day: Decimal


class GasFiscalSubperiod(BaseModel):
    """Subperiodo continuo de facturación de gas con año natural y fiscalidad homogéneos."""

    start_date: date
    end_date: date
    days: int
    days_in_year: int
    rules: GasFiscalRuleSet


def _build_gas_ruleset_table() -> tuple[GasFiscalRuleSet, ...]:
    """Construye la tabla histórica de IEH, alquiler de contador e IVA/IGIC/IPSI del gas."""
    peninsula_windows: tuple[tuple[date, date | None, Decimal], ...] = (
        (date(2023, 1, 1), date(2023, 12, 31), Decimal("0.05")),
        (date(2024, 1, 1), date(2024, 3, 31), Decimal("0.10")),
        (date(2024, 4, 1), None, Decimal("0.21")),
    )
    ieh_peninsula = Decimal("0.00234")
    ieh_special = Decimal("0.00000")
    rental_day = Decimal("0.025000")

    rules: list[GasFiscalRuleSet] = []
    for valid_from, valid_to, vat_rate in peninsula_windows:
        rules.append(
            GasFiscalRuleSet(
                valid_from=valid_from,
                valid_to=valid_to,
                territory="PENINSULA_BALEARES",
                ieh_eur_kwh=ieh_peninsula,
                vat_rate=vat_rate,
                meter_rental_tax_rate=None,
                meter_rental_eur_day=rental_day,
            )
        )
        rules.append(
            GasFiscalRuleSet(
                valid_from=valid_from,
                valid_to=valid_to,
                territory="CANARIAS",
                ieh_eur_kwh=ieh_special,
                vat_rate=Decimal("0.00"),
                meter_rental_tax_rate=Decimal("0.07"),
                meter_rental_eur_day=rental_day,
            )
        )
        for territory in ("CEUTA", "MELILLA"):
            rules.append(
                GasFiscalRuleSet(
                    valid_from=valid_from,
                    valid_to=valid_to,
                    territory=territory,
                    ieh_eur_kwh=ieh_special,
                    vat_rate=Decimal("0.01"),
                    meter_rental_tax_rate=Decimal("0.04"),
                    meter_rental_eur_day=rental_day,
                )
            )
    return tuple(rules)


GAS_FISCAL_RULESETS: tuple[GasFiscalRuleSet, ...] = _build_gas_ruleset_table()


@lru_cache(maxsize=256)
def get_gas_fiscal_ruleset(target_date: date, territory: Territory) -> GasFiscalRuleSet:
    """Devuelve (cacheado) la regla fiscal de gas vigente para una fecha y territorio."""
    for rule in GAS_FISCAL_RULESETS:
        if rule.territory != territory:
            continue
        if target_date < rule.valid_from:
            continue
        if rule.valid_to is None or target_date <= rule.valid_to:
            return rule
    raise ValueError(
        f"No existen reglas fiscales de gas para {territory} en {target_date.isoformat()}."
    )


@lru_cache(maxsize=512)
def _split_gas_fiscal_subperiods_cached(
    start_date: date,
    end_date: date,
    territory: Territory,
) -> tuple[GasFiscalSubperiod, ...]:
    subperiods: list[GasFiscalSubperiod] = []
    cursor = start_date
    while cursor <= end_date:
        rules = get_gas_fiscal_ruleset(cursor, territory)
        candidates: list[date] = [end_date, date(cursor.year, 12, 31)]
        if rules.valid_to is not None:
            candidates.append(rules.valid_to)

        sub_end = min(candidates)
        days = (sub_end - cursor).days + 1
        days_in_year = 366 if calendar.isleap(cursor.year) else 365
        subperiods.append(
            GasFiscalSubperiod(
                start_date=cursor,
                end_date=sub_end,
                days=days,
                days_in_year=days_in_year,
                rules=rules,
            )
        )
        cursor = sub_end + timedelta(days=1)

    return tuple(subperiods)


def split_gas_fiscal_subperiods(
    start_date: date,
    end_date: date,
    territory: Territory,
) -> list[GasFiscalSubperiod]:
    """Divide [start_date, end_date] inclusivo en subperiodos fiscales homogéneos de gas."""
    if start_date > end_date:
        raise ValueError(
            f"Rango de fechas inválido en gas: {start_date.isoformat()} > {end_date.isoformat()}."
        )
    return list(_split_gas_fiscal_subperiods_cached(start_date, end_date, territory))
