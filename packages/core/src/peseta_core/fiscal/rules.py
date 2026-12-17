"""Reglas fiscales versionadas por fecha y territorio para facturación eléctrica 2.0TD."""

import calendar
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel

CENT = Decimal("0.01")

Territory = Literal["PENINSULA_BALEARES", "CANARIAS", "CEUTA", "MELILLA"]

_POSTAL_CODE_RE = re.compile(r"^\d{5}$")

# Promedios mensuales históricos OMIE en España (EUR/MWh) del mes anterior durante 2024
# usados para determinar el umbral de 45 EUR/MWh del RDL 8/2023.
OMIE_2024_PREV_MONTH_EUR_MWH: dict[tuple[int, int], Decimal] = {
    (2024, 1): Decimal("72.17"),  # Dic 2023 -> > 45 (IVA 10%)
    (2024, 2): Decimal("74.10"),  # Ene 2024 -> > 45 (IVA 10%)
    (2024, 3): Decimal("40.00"),  # Feb 2024 -> <= 45 (IVA 21%)
    (2024, 4): Decimal("20.31"),  # Mar 2024 -> <= 45 (IVA 21%)
    (2024, 5): Decimal("13.67"),  # Abr 2024 -> <= 45 (IVA 21%)
    (2024, 6): Decimal("30.40"),  # May 2024 -> <= 45 (IVA 21%)
    (2024, 7): Decimal("56.08"),  # Jun 2024 -> > 45 (IVA 10%)
    (2024, 8): Decimal("72.31"),  # Jul 2024 -> > 45 (IVA 10%)
    (2024, 9): Decimal("91.05"),  # Ago 2024 -> > 45 (IVA 10%)
    (2024, 10): Decimal("72.62"),  # Sep 2024 -> > 45 (IVA 10%)
    (2024, 11): Decimal("68.54"),  # Oct 2024 -> > 45 (IVA 10%)
    (2024, 12): Decimal("104.43"),  # Nov 2024 -> > 45 (IVA 10%)
}

_OMIE_IVA_21_CUTOFF_2024 = date(2024, 6, 30)
_OMIE_IVA_10_CUTOFF_2024 = date(2024, 2, 29)


def round_eur(amount: Decimal) -> Decimal:
    """Redondea al céntimo de euro según criterio comercial estándar (ROUND_HALF_UP)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def territory_from_postal_code(postal_code: str) -> Territory:
    """Mapea un código postal español de 5 dígitos a su territorio fiscal."""
    cleaned = postal_code.strip()
    if _POSTAL_CODE_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Código postal español inválido: {postal_code!r}")

    prefix = cleaned[:2]
    if prefix in {"35", "38"}:
        return "CANARIAS"
    if prefix == "51":
        return "CEUTA"
    if prefix == "52":
        return "MELILLA"
    return "PENINSULA_BALEARES"


class FiscalRuleSet(BaseModel):
    """Conjunto de parámetros fiscales y regulados vigentes en un rango de fechas."""

    valid_from: date
    valid_to: date | None
    territory: Territory
    iee_rate: Decimal
    iee_min_eur_mwh: Decimal
    vat_rate: Decimal
    vat_fallback_rate: Decimal | None = None
    vat_max_power_kw: Decimal | None = None
    vat_omie_threshold_eur_mwh: Decimal | None = None
    meter_rental_tax_rate: Decimal | None = None
    bono_social_eur_day: Decimal
    pvpc_margin_eur_kw_year: Decimal
    meter_rental_eur_day: Decimal


class FiscalSubperiod(BaseModel):
    """Subperiodo continuo de facturación con año natural y regla fiscal constantes."""

    start_date: date
    end_date: date
    days: int
    days_in_year: int
    rules: FiscalRuleSet


def _build_ruleset_table() -> tuple[FiscalRuleSet, ...]:
    """Construye la tabla histórica unificada de reglas fiscales por tramo y territorio."""
    windows: tuple[
        tuple[
            date,
            date | None,
            Decimal,
            Decimal,
            Decimal,
            Decimal | None,
            Decimal | None,
            Decimal | None,
            Decimal,
        ],
        ...,
    ] = (
        # (valid_from, valid_to, iee_rate, iee_min, vat_rate, vat_fb, vat_max_kw, omie_thr, bs)
        (
            date(2023, 1, 1),
            date(2023, 12, 31),
            Decimal("0.005"),
            Decimal("1.00"),
            Decimal("0.05"),
            Decimal("0.21"),
            Decimal("10"),
            None,
            Decimal("0.006282"),
        ),
        (
            date(2024, 1, 1),
            date(2024, 3, 31),
            Decimal("0.025"),
            Decimal("1.00"),
            Decimal("0.10"),
            Decimal("0.21"),
            Decimal("10"),
            Decimal("45"),
            Decimal("0.006282"),
        ),
        (
            date(2024, 4, 1),
            date(2024, 6, 30),
            Decimal("0.038"),
            Decimal("1.00"),
            Decimal("0.10"),
            Decimal("0.21"),
            Decimal("10"),
            Decimal("45"),
            Decimal("0.006282"),
        ),
        (
            date(2024, 7, 1),
            date(2024, 12, 31),
            Decimal("0.0511269632"),
            Decimal("1.00"),
            Decimal("0.10"),
            Decimal("0.21"),
            Decimal("10"),
            Decimal("45"),
            Decimal("0.006282"),
        ),
        (
            date(2025, 1, 1),
            None,
            Decimal("0.0511269632"),
            Decimal("1.00"),
            Decimal("0.21"),
            None,
            None,
            None,
            Decimal("0.012742"),
        ),
    )

    rules: list[FiscalRuleSet] = []
    margin = Decimal("3.113")
    rental = Decimal("0.026630")

    for valid_from, valid_to, iee, iee_min, vat, vat_fb, vat_kw, omie_thr, bs in windows:
        rules.append(
            FiscalRuleSet(
                valid_from=valid_from,
                valid_to=valid_to,
                territory="PENINSULA_BALEARES",
                iee_rate=iee,
                iee_min_eur_mwh=iee_min,
                vat_rate=vat,
                vat_fallback_rate=vat_fb,
                vat_max_power_kw=vat_kw,
                vat_omie_threshold_eur_mwh=omie_thr,
                bono_social_eur_day=bs,
                pvpc_margin_eur_kw_year=margin,
                meter_rental_eur_day=rental,
            )
        )
        rules.append(
            FiscalRuleSet(
                valid_from=valid_from,
                valid_to=valid_to,
                territory="CANARIAS",
                iee_rate=iee,
                iee_min_eur_mwh=iee_min,
                vat_rate=Decimal("0.00"),
                vat_fallback_rate=Decimal("0.03"),
                vat_max_power_kw=Decimal("10"),
                vat_omie_threshold_eur_mwh=None,
                meter_rental_tax_rate=Decimal("0.07"),
                bono_social_eur_day=bs,
                pvpc_margin_eur_kw_year=margin,
                meter_rental_eur_day=rental,
            )
        )
        for territory in ("CEUTA", "MELILLA"):
            rules.append(
                FiscalRuleSet(
                    valid_from=valid_from,
                    valid_to=valid_to,
                    territory=territory,
                    iee_rate=iee,
                    iee_min_eur_mwh=iee_min,
                    vat_rate=Decimal("0.01"),
                    vat_fallback_rate=None,
                    vat_max_power_kw=None,
                    vat_omie_threshold_eur_mwh=None,
                    meter_rental_tax_rate=Decimal("0.04"),
                    bono_social_eur_day=bs,
                    pvpc_margin_eur_kw_year=margin,
                    meter_rental_eur_day=rental,
                )
            )

    return tuple(rules)


FISCAL_RULESETS: tuple[FiscalRuleSet, ...] = _build_ruleset_table()


@lru_cache(maxsize=256)
def get_fiscal_ruleset(target_date: date, territory: Territory) -> FiscalRuleSet:
    """Obtiene (cacheado) la regla fiscal vigente para una fecha y territorio dados."""
    for rule in FISCAL_RULESETS:
        if rule.territory != territory:
            continue
        if target_date < rule.valid_from:
            continue
        if rule.valid_to is None or target_date <= rule.valid_to:
            return rule
    raise ValueError(
        f"No existen reglas fiscales configuradas para {territory} en {target_date.isoformat()}."
    )


def resolve_vat_rate(
    rules: FiscalRuleSet,
    target_date: date,
    max_contracted_power_kw: Decimal,
    *,
    omie_prev_month_eur_mwh: Decimal | None = None,
    bono_social_severe: bool = False,
) -> Decimal:
    """Resuelve el tipo impositivo indirecto efectivo (IVA/IGIC/IPSI) aplicable."""
    fallback = rules.vat_fallback_rate if rules.vat_fallback_rate is not None else rules.vat_rate

    if rules.vat_max_power_kw is not None and max_contracted_power_kw > rules.vat_max_power_kw:
        return fallback

    if rules.vat_omie_threshold_eur_mwh is not None:
        if bono_social_severe:
            return rules.vat_rate
        omie = (
            omie_prev_month_eur_mwh
            if omie_prev_month_eur_mwh is not None
            else OMIE_2024_PREV_MONTH_EUR_MWH.get((target_date.year, target_date.month))
        )
        if omie is not None and omie <= rules.vat_omie_threshold_eur_mwh:
            return fallback

    return rules.vat_rate


def _next_omie_regime_end(cursor: date, rules: FiscalRuleSet) -> date | None:
    """Devuelve el fin del tramo OMIE 2024 actual cuando cambia la regla mensual."""
    if rules.vat_omie_threshold_eur_mwh is None or cursor.year != 2024:
        return None
    if cursor <= _OMIE_IVA_10_CUTOFF_2024:
        return _OMIE_IVA_10_CUTOFF_2024
    if cursor <= _OMIE_IVA_21_CUTOFF_2024:
        return _OMIE_IVA_21_CUTOFF_2024
    return date(2024, 12, 31)


@lru_cache(maxsize=512)
def _split_fiscal_subperiods_cached(
    start_date: date,
    end_date: date,
    territory: Territory,
) -> tuple[FiscalSubperiod, ...]:
    subperiods: list[FiscalSubperiod] = []
    cursor = start_date

    while cursor <= end_date:
        rules = get_fiscal_ruleset(cursor, territory)
        candidates: list[date] = [end_date, date(cursor.year, 12, 31)]
        if rules.valid_to is not None:
            candidates.append(rules.valid_to)
        omie_end = _next_omie_regime_end(cursor, rules)
        if omie_end is not None:
            candidates.append(omie_end)

        sub_end = min(candidates)
        days = (sub_end - cursor).days + 1
        days_in_year = 366 if calendar.isleap(cursor.year) else 365
        subperiods.append(
            FiscalSubperiod(
                start_date=cursor,
                end_date=sub_end,
                days=days,
                days_in_year=days_in_year,
                rules=rules,
            )
        )
        cursor = sub_end + timedelta(days=1)

    return tuple(subperiods)


def split_fiscal_subperiods(
    start_date: date,
    end_date: date,
    territory: Territory,
) -> list[FiscalSubperiod]:
    """Divide [start_date, end_date] inclusivo en subperiodos fiscales homogéneos."""
    if start_date > end_date:
        raise ValueError(
            f"Rango de fechas inválido: {start_date.isoformat()} > {end_date.isoformat()}."
        )
    return list(_split_fiscal_subperiods_cached(start_date, end_date, territory))
