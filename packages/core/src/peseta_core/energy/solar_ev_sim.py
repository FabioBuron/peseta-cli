"""Simulador horario local (Decimal, offline) de carga EV valle P3 y autoconsumo solar CTE."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import MADRID_TZ, classify_energy_period, is_all_day_p3
from peseta_core.electricity.errors import ElectricityError
from peseta_core.fiscal.rules import Territory, get_fiscal_ruleset, round_eur

if TYPE_CHECKING:
    from peseta_core.electricity.simulator import (
        ElectricityTariff,
        HourlyConsumptionPoint,
        HourlyPricePoint,
    )

SolarZone = Literal["I", "II", "III", "IV", "V"]

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_DAYS_365 = Decimal("365")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")
_ONE_DP = Decimal("0.1")

DEFAULT_CHARGER_POWER_KW = Decimal("3.7")
DEFAULT_EV_CONSUMPTION_KWH_100KM = Decimal("17.0")
DEFAULT_PUBLIC_FAST_EUR_KWH = Decimal("0.55")
DEFAULT_GASOLINE_EUR_L = Decimal("1.55")
DEFAULT_GASOLINE_L_100KM = Decimal("6.5")
DEFAULT_SURPLUS_EUR_KWH = Decimal("0.07")
BATTERY_ROUNDTRIP_EFFICIENCY = Decimal("0.90")

# Producción anual orientativa (kWh/kWp·año) por zona climática solar CTE DB-HE4 España.
SOLAR_ZONE_ANNUAL_KWH_PER_KWP: dict[SolarZone, Decimal] = {
    "I": Decimal("1150"),
    "II": Decimal("1320"),
    "III": Decimal("1480"),
    "IV": Decimal("1620"),
    "V": Decimal("1760"),
}

# Pesos mensuales deterministas (suma exacta = 1.000).
_MONTHLY_SOLAR_WEIGHTS: dict[int, Decimal] = {
    1: Decimal("0.048"),
    2: Decimal("0.058"),
    3: Decimal("0.082"),
    4: Decimal("0.095"),
    5: Decimal("0.112"),
    6: Decimal("0.120"),
    7: Decimal("0.126"),
    8: Decimal("0.114"),
    9: Decimal("0.088"),
    10: Decimal("0.068"),
    11: Decimal("0.047"),
    12: Decimal("0.042"),
}

_DAYS_IN_MONTH: dict[int, int] = {
    1: 31,
    2: 28,
    3: 31,
    4: 30,
    5: 31,
    6: 30,
    7: 31,
    8: 31,
    9: 30,
    10: 31,
    11: 30,
    12: 31,
}

# Curvas horarias normalizadas (hora local Madrid, suma exacta = 1.000 por estación).
_WINTER_HOURLY_WEIGHTS: dict[int, Decimal] = {
    8: Decimal("0.025"),
    9: Decimal("0.065"),
    10: Decimal("0.110"),
    11: Decimal("0.145"),
    12: Decimal("0.165"),
    13: Decimal("0.165"),
    14: Decimal("0.140"),
    15: Decimal("0.105"),
    16: Decimal("0.055"),
    17: Decimal("0.025"),
}
_SHOULDER_HOURLY_WEIGHTS: dict[int, Decimal] = {
    7: Decimal("0.015"),
    8: Decimal("0.040"),
    9: Decimal("0.075"),
    10: Decimal("0.105"),
    11: Decimal("0.125"),
    12: Decimal("0.140"),
    13: Decimal("0.140"),
    14: Decimal("0.120"),
    15: Decimal("0.100"),
    16: Decimal("0.070"),
    17: Decimal("0.040"),
    18: Decimal("0.020"),
    19: Decimal("0.010"),
}
_SUMMER_HOURLY_WEIGHTS: dict[int, Decimal] = {
    6: Decimal("0.010"),
    7: Decimal("0.025"),
    8: Decimal("0.050"),
    9: Decimal("0.075"),
    10: Decimal("0.095"),
    11: Decimal("0.110"),
    12: Decimal("0.120"),
    13: Decimal("0.120"),
    14: Decimal("0.110"),
    15: Decimal("0.095"),
    16: Decimal("0.075"),
    17: Decimal("0.055"),
    18: Decimal("0.035"),
    19: Decimal("0.015"),
    20: Decimal("0.010"),
}

# Mapeo orientativo prefijo CP (01..52) -> zona solar CTE DB-HE4 España.
_CP_PREFIX_TO_SOLAR_ZONE: dict[str, SolarZone] = {
    "01": "II",  # Álava
    "02": "IV",  # Albacete
    "03": "V",  # Alicante
    "04": "V",  # Almería
    "05": "IV",  # Ávila
    "06": "V",  # Badajoz
    "07": "IV",  # Baleares
    "08": "III",  # Barcelona
    "09": "II",  # Burgos
    "10": "IV",  # Cáceres
    "11": "V",  # Cádiz
    "12": "IV",  # Castellón
    "13": "IV",  # Ciudad Real
    "14": "V",  # Córdoba
    "15": "I",  # A Coruña
    "16": "IV",  # Cuenca
    "17": "III",  # Girona
    "18": "V",  # Granada
    "19": "IV",  # Guadalajara
    "20": "I",  # Gipuzkoa
    "21": "V",  # Huelva
    "22": "III",  # Huesca
    "23": "V",  # Jaén
    "24": "II",  # León
    "25": "III",  # Lleida
    "26": "III",  # La Rioja
    "27": "I",  # Lugo
    "28": "IV",  # Madrid
    "29": "V",  # Málaga
    "30": "V",  # Murcia
    "31": "II",  # Navarra
    "32": "II",  # Ourense
    "33": "I",  # Asturias
    "34": "III",  # Palencia
    "35": "V",  # Las Palmas
    "36": "II",  # Pontevedra
    "37": "III",  # Salamanca
    "38": "V",  # S.C. Tenerife
    "39": "I",  # Cantabria
    "40": "IV",  # Segovia
    "41": "V",  # Sevilla
    "42": "III",  # Soria
    "43": "IV",  # Tarragona
    "44": "III",  # Teruel
    "45": "IV",  # Toledo
    "46": "IV",  # Valencia
    "47": "III",  # Valladolid
    "48": "I",  # Bizkaia
    "49": "III",  # Zamora
    "50": "III",  # Zaragoza
    "51": "V",  # Ceuta
    "52": "V",  # Melilla
}


def normalize_solar_zone(raw: str) -> SolarZone:
    """Normaliza zona solar CTE España (I, II, III, IV o V)."""
    cleaned = raw.strip().upper().replace("ZONA", "").strip()
    aliases: dict[str, SolarZone] = {
        "I": "I",
        "1": "I",
        "II": "II",
        "2": "II",
        "III": "III",
        "3": "III",
        "IV": "IV",
        "4": "IV",
        "V": "V",
        "5": "V",
    }
    if cleaned in aliases:
        return aliases[cleaned]
    raise ElectricityError(
        f"Zona solar CTE no válida: {raw!r}. Valores permitidos: I, II, III, IV o V."
    )


def infer_solar_zone_from_postal_code(postal_code: str) -> SolarZone:
    """Infiere orientativamente la zona solar CTE DB-HE4 desde un CP español."""
    cleaned = postal_code.strip()
    if len(cleaned) >= 2 and cleaned[:2] in _CP_PREFIX_TO_SOLAR_ZONE:
        return _CP_PREFIX_TO_SOLAR_ZONE[cleaned[:2]]
    return "III"


def _hourly_weights_for_month(month: int) -> dict[int, Decimal]:
    if month in (11, 12, 1, 2):
        return _WINTER_HOURLY_WEIGHTS
    if month in (5, 6, 7, 8):
        return _SUMMER_HOURLY_WEIGHTS
    return _SHOULDER_HOURLY_WEIGHTS


def _ceil_tenth_kw(value: Decimal) -> Decimal:
    return (value * Decimal("10")).to_integral_value(rounding=ROUND_CEILING) / Decimal("10")


class EvHourlyChargingSimulation(BaseModel):
    """Impacto real en valle P3 y pico de potencia P2 al cargar un EV sobre el CSV."""

    monthly_ev_kwh: Decimal
    period_ev_kwh: Decimal
    monthly_ev_km: Decimal
    consumption_kwh_per_100km: Decimal
    charger_power_kw: Decimal
    contracted_p1_kw: Decimal
    contracted_p2_kw: Decimal
    baseline_max_p2_kw: Decimal
    projected_max_p2_kw: Decimal
    fits_current_p2: bool
    recommended_p2_kw: Decimal
    p2_increase_kw: Decimal
    p2_upgrade_annual_cost_eur: Decimal
    p1_impact_kw: Decimal = Decimal("0.00")
    p2_advice: str
    home_p3_eur_per_100km: Decimal
    public_fast_eur_per_100km: Decimal
    gasoline_eur_per_100km: Decimal
    annual_home_charging_eur: Decimal
    annual_savings_vs_public_eur: Decimal
    annual_savings_vs_gasoline_eur: Decimal
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SolarSelfConsumptionSimulation(BaseModel):
    """Estimación horaria local de autoconsumo solar CTE sobre curva real CSV."""

    installed_kwp: Decimal
    solar_zone: SolarZone
    solar_zone_source: Literal["explicit", "postal_code"]
    battery_kwh: Decimal = Decimal("0.00")
    virtual_battery_enabled: bool = False
    surplus_price_eur_kwh: Decimal
    billing_days: int
    kwh_generated_period: Decimal
    kwh_direct_self_consumption: Decimal
    kwh_battery_discharged: Decimal = Decimal("0.00")
    kwh_surplus_exported: Decimal
    kwh_grid_import_after: Decimal
    self_consumption_pct: Decimal
    solar_coverage_pct: Decimal
    direct_savings_period_eur: Decimal
    surplus_compensation_period_eur: Decimal
    total_savings_period_eur: Decimal
    annual_savings_eur: Decimal
    install_cost_eur: Decimal | None = None
    payback_years: Decimal | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def inject_ev_valley_charging_hourly(
    hourly_points: Sequence[HourlyConsumptionPoint],
    *,
    monthly_ev_kwh: Decimal,
    charger_power_kw: Decimal = DEFAULT_CHARGER_POWER_KW,
    baseline_max_p2_kw: Decimal | None = None,
) -> tuple[list[HourlyConsumptionPoint], Decimal, Decimal, list[str]]:
    """Inyecta carga EV nocturna P3 (00:00-08:00) respetando potencia de cargador."""
    _max_dec = Decimal("10000000")
    if (
        not monthly_ev_kwh.is_finite()
        or abs(monthly_ev_kwh) > _max_dec
        or not charger_power_kw.is_finite()
        or abs(charger_power_kw) > _max_dec
    ):
        raise ElectricityError("Los parámetros numéricos de carga EV deben ser finitos y válidos.")
    if monthly_ev_kwh < _ZERO:
        raise ElectricityError("Los kWh mensuales de EV no pueden ser negativos.")
    if charger_power_kw < Decimal("0.5") or charger_power_kw > Decimal("22"):
        raise ElectricityError("La potencia del cargador EV debe estar entre 0,5 y 22 kW.")
    if not hourly_points or monthly_ev_kwh == _ZERO:
        base_p2 = baseline_max_p2_kw if baseline_max_p2_kw is not None else _ZERO
        return list(hourly_points), _ZERO, base_p2.quantize(_TWO_DP, rounding=ROUND_HALF_UP), []

    updated = list(hourly_points)
    by_day: dict[date, list[int]] = defaultdict(list)
    for idx, pt in enumerate(updated):
        local_dt = pt.ts_utc.astimezone(MADRID_TZ)
        if 0 <= local_dt.hour < 8:
            by_day[local_dt.date()].append(idx)

    daily_target_kwh = monthly_ev_kwh / Decimal("30")
    total_added = _ZERO
    capped_days = 0
    warnings: list[str] = []

    for day in sorted(by_day):
        night_idxs = by_day[day]
        # Llena primero las horas valle con menor consumo base para minimizar el pico P2.
        ordered = sorted(night_idxs, key=lambda i: (updated[i].kwh, i))
        remaining = daily_target_kwh
        for idx in ordered:
            if remaining <= _ZERO:
                break
            add = min(remaining, charger_power_kw)
            pt = updated[idx]
            updated[idx] = pt.model_copy(update={"kwh": pt.kwh + add})
            total_added += add
            remaining -= add
        if remaining > Decimal("0.01"):
            capped_days += 1

    if not by_day:
        warnings.append(
            "El CSV no contiene horas nocturnas P3 (00:00-08:00); no se pudo inyectar carga EV."
        )
    elif capped_days > 0:
        warnings.append(
            f"En {capped_days} día(s) la demanda diaria EV ({daily_target_kwh:.2f} kWh) "
            f"superó la capacidad nocturna a {charger_power_kw:.1f} kW; se acotó a 8 h valle."
        )

    observed_p2_after = _ZERO
    for pt in updated:
        local_dt = pt.ts_utc.astimezone(MADRID_TZ)
        if (is_all_day_p3(local_dt.date()) or local_dt.hour < 8) and pt.kwh > observed_p2_after:
            observed_p2_after = pt.kwh
    base_p2 = baseline_max_p2_kw if baseline_max_p2_kw is not None else _ZERO
    projected_p2 = max(base_p2, observed_p2_after).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    return updated, round_eur(total_added), projected_p2, warnings


def build_ev_hourly_charging_simulation(
    *,
    monthly_ev_kwh: Decimal,
    period_ev_kwh: Decimal,
    monthly_ev_km: Decimal,
    consumption_kwh_per_100km: Decimal,
    charger_power_kw: Decimal,
    contracted_p1_kw: Decimal,
    contracted_p2_kw: Decimal,
    baseline_max_p2_kw: Decimal,
    projected_max_p2_kw: Decimal,
    p3_energy_eur_kwh: Decimal,
    p2_power_eur_kw_year: Decimal,
    territory: Territory,
    reference_date: date,
    public_fast_eur_kwh: Decimal = DEFAULT_PUBLIC_FAST_EUR_KWH,
    gasoline_eur_l: Decimal = DEFAULT_GASOLINE_EUR_L,
    gasoline_l_100km: Decimal = DEFAULT_GASOLINE_L_100KM,
    extra_warnings: Sequence[str] = (),
) -> EvHourlyChargingSimulation:
    """Construye el diagnóstico de impacto en P2 y comparativa €/100km de carga EV."""
    rules = get_fiscal_ruleset(reference_date, territory)
    tax_mult = (_ONE + rules.iee_rate) * (_ONE + rules.vat_rate)

    fits_p2 = projected_max_p2_kw <= contracted_p2_kw
    if fits_p2:
        rec_p2 = contracted_p2_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        p2_inc = Decimal("0.00")
        p2_upgrade_cost = Decimal("0.00")
        p2_advice = (
            f"Cabe en tu P2 actual ({contracted_p2_kw:.2f} kW >= pico est. "
            f"{projected_max_p2_kw:.2f} kW) sin tocar P1."
        )
    else:
        # Margen mínimo de seguridad de 0,2 kW al subir P2 para no disparar ICP.
        rec_p2 = _ceil_tenth_kw(projected_max_p2_kw + Decimal("0.2")).quantize(
            _TWO_DP, rounding=ROUND_HALF_UP
        )
        p2_inc = (rec_p2 - contracted_p2_kw).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        p2_upgrade_cost = round_eur(p2_inc * p2_power_eur_kw_year * tax_mult)
        p2_advice = (
            f"Conviene subir P2 en +{p2_inc:.2f} kW (hasta {rec_p2:.2f} kW, "
            f"~{p2_upgrade_cost:.2f} EUR/año imp. incl.) sin tocar P1."
        )

    eff_p3_taxed = p3_energy_eur_kwh * tax_mult
    home_per_100 = (consumption_kwh_per_100km * eff_p3_taxed).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    public_per_100 = (consumption_kwh_per_100km * public_fast_eur_kwh).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    gas_per_100 = (gasoline_l_100km * gasoline_eur_l).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

    annual_km = monthly_ev_km * Decimal("12")
    annual_home = round_eur(monthly_ev_kwh * Decimal("12") * eff_p3_taxed)
    annual_public = round_eur((annual_km / _HUNDRED) * public_per_100)
    annual_gas = round_eur((annual_km / _HUNDRED) * gas_per_100)

    assumptions = [
        f"Carga EV simulada en valle P3 (00:00-08:00) a {charger_power_kw:.1f} kW "
        "rellenando primero las horas de menor consumo base.",
        f"P1 queda intacta (impacto 0,00 kW). Comparativa ref.: carga rápida pública "
        f"{public_fast_eur_kwh:.2f} €/kWh, gasolina {gasoline_eur_l:.2f} €/L "
        f"({gasoline_l_100km:.1f} L/100 km).",
    ]
    warnings = list(extra_warnings)
    if not fits_p2:
        warnings.append(
            f"El cargador ({charger_power_kw:.1f} kW) eleva el pico horario P2 estimado a "
            f"{projected_max_p2_kw:.2f} kW por encima de tu P2 contratada "
            f"({contracted_p2_kw:.2f} kW)."
        )

    return EvHourlyChargingSimulation(
        monthly_ev_kwh=monthly_ev_kwh.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        period_ev_kwh=period_ev_kwh.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        monthly_ev_km=monthly_ev_km.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        consumption_kwh_per_100km=consumption_kwh_per_100km.quantize(
            _ONE_DP, rounding=ROUND_HALF_UP
        ),
        charger_power_kw=charger_power_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        contracted_p1_kw=contracted_p1_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        contracted_p2_kw=contracted_p2_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        baseline_max_p2_kw=baseline_max_p2_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        projected_max_p2_kw=projected_max_p2_kw.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        fits_current_p2=fits_p2,
        recommended_p2_kw=rec_p2,
        p2_increase_kw=p2_inc,
        p2_upgrade_annual_cost_eur=p2_upgrade_cost,
        p1_impact_kw=Decimal("0.00"),
        p2_advice=p2_advice,
        home_p3_eur_per_100km=home_per_100,
        public_fast_eur_per_100km=public_per_100,
        gasoline_eur_per_100km=gas_per_100,
        annual_home_charging_eur=annual_home,
        annual_savings_vs_public_eur=round_eur(annual_public - annual_home),
        annual_savings_vs_gasoline_eur=round_eur(annual_gas - annual_home),
        assumptions=assumptions,
        warnings=warnings,
    )


def _hourly_unit_price(
    pt: HourlyConsumptionPoint,
    tariff: ElectricityTariff,
    price_map: dict[datetime, Decimal] | None,
) -> Decimal:
    utc_key = pt.ts_utc.astimezone(MADRID_TZ)
    utc_dt = pt.ts_utc
    if price_map is not None and utc_dt in price_map:
        return price_map[utc_dt]
    period = classify_energy_period(utc_key)
    if period == "P1":
        return tariff.energy_p1_eur_kwh
    if period == "P2":
        return tariff.energy_p2_eur_kwh
    return tariff.energy_p3_eur_kwh


def simulate_solar_self_consumption(
    hourly_points: Sequence[HourlyConsumptionPoint],
    *,
    installed_kwp: Decimal,
    tariff: ElectricityTariff,
    territory: Territory,
    postal_code: str = "28013",
    solar_zone: str | None = None,
    surplus_price_eur_kwh: Decimal | None = None,
    install_cost_eur: Decimal | None = None,
    battery_kwh: Decimal = _ZERO,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: Decimal = _ZERO,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
) -> SolarSelfConsumptionSimulation:
    """Cruza hora a hora una curva solar CTE determinista contra el CSV real."""
    _max_dec = Decimal("10000000")
    for _lbl, _val in (
        ("--placas-kwp", installed_kwp),
        ("--bateria-kwh", battery_kwh),
        ("--coste-instalacion-eur", install_cost_eur),
        ("--precio-excedente", surplus_price_eur_kwh),
    ):
        if _val is not None and (not _val.is_finite() or abs(_val) > _max_dec):
            raise ElectricityError(f"Valor numérico fuera de rango para {_lbl}.")
    if not hourly_points:
        raise ElectricityError("La simulación solar horaria requiere al menos un punto CSV.")
    if installed_kwp <= _ZERO or installed_kwp > Decimal("100"):
        raise ElectricityError("La potencia solar (--placas-kwp) debe estar entre 0 y 100 kWp.")
    if battery_kwh < _ZERO or battery_kwh > Decimal("200"):
        raise ElectricityError("La batería solar (--bateria-kwh) debe estar entre 0 y 200 kWh.")
    if install_cost_eur is not None and install_cost_eur < _ZERO:
        raise ElectricityError("El coste de instalación solar no puede ser negativo.")

    if solar_zone is not None:
        zone = normalize_solar_zone(solar_zone)
        zone_source: Literal["explicit", "postal_code"] = "explicit"
    else:
        zone = infer_solar_zone_from_postal_code(postal_code)
        zone_source = "postal_code"

    if surplus_price_eur_kwh is not None:
        if surplus_price_eur_kwh < _ZERO:
            raise ElectricityError("El precio de excedente no puede ser negativo.")
        eff_surplus_price = surplus_price_eur_kwh
        surplus_src = "indicado"
    elif tariff.surplus_compensation_eur_kwh is not None:
        eff_surplus_price = tariff.surplus_compensation_eur_kwh
        surplus_src = "tarifa"
    else:
        eff_surplus_price = DEFAULT_SURPLUS_EUR_KWH
        surplus_src = "referencia"

    price_map: dict[datetime, Decimal] | None = None
    if hourly_prices:
        price_map = {p.ts_utc: p.price_eur_kwh for p in hourly_prices}

    annual_kwh_per_kwp = SOLAR_ZONE_ANNUAL_KWH_PER_KWP[zone]
    ordered_points = sorted(hourly_points, key=lambda p: p.ts_utc)
    local_days = {p.ts_utc.astimezone(MADRID_TZ).date() for p in ordered_points}
    billing_days = max(1, (max(local_days) - min(local_days)).days + 1)
    end_day = max(local_days)

    rules = get_fiscal_ruleset(end_day, territory)
    tax_mult = (_ONE + rules.iee_rate) * (_ONE + rules.vat_rate)

    soc_kwh = _ZERO
    max_soc = battery_kwh
    sqrt_eff = Decimal(str(round(math.sqrt(float(BATTERY_ROUNDTRIP_EFFICIENCY)), 6)))

    total_load = _ZERO
    total_gen = _ZERO
    direct_sc = _ZERO
    bat_discharged = _ZERO
    exported = _ZERO
    grid_import_after = _ZERO
    direct_savings_raw = _ZERO
    base_energy_raw = _ZERO

    for pt in ordered_points:
        local_dt = pt.ts_utc.astimezone(MADRID_TZ)
        month = local_dt.month
        day_gen = (
            installed_kwp
            * annual_kwh_per_kwp
            * _MONTHLY_SOLAR_WEIGHTS[month]
            / Decimal(_DAYS_IN_MONTH[month])
        )
        h_weight = _hourly_weights_for_month(month).get(local_dt.hour, _ZERO)
        gen = day_gen * h_weight
        load = pt.kwh
        unit_price = _hourly_unit_price(pt, tariff, price_map)

        total_load += load
        total_gen += gen
        base_energy_raw += load * unit_price

        direct = min(load, gen)
        direct_sc += direct
        rem_load = load - direct
        rem_gen = gen - direct

        if max_soc > _ZERO:
            if rem_gen > _ZERO:
                headroom = max_soc - soc_kwh
                stored = min(rem_gen * sqrt_eff, headroom)
                used_gen = stored / sqrt_eff if sqrt_eff > _ZERO else _ZERO
                soc_kwh += stored
                rem_gen -= used_gen
            elif rem_load > _ZERO and soc_kwh > _ZERO:
                deliverable = soc_kwh * sqrt_eff
                delivered = min(rem_load, deliverable)
                soc_kwh -= delivered / sqrt_eff if sqrt_eff > _ZERO else _ZERO
                bat_discharged += delivered
                rem_load -= delivered
                direct_savings_raw += delivered * unit_price

        direct_savings_raw += direct * unit_price
        exported += rem_gen
        grid_import_after += rem_load

    grid_energy_after_raw = max(_ZERO, base_energy_raw - direct_savings_raw)
    raw_surplus_eur = round_eur(exported * eff_surplus_price)
    if virtual_battery and tariff.mode != "pvpc":
        vb_fee_period = round_eur(
            virtual_battery_fee_eur_month * Decimal(billing_days) / Decimal("30")
        )
        surplus_comp_raw = max(_ZERO, raw_surplus_eur - vb_fee_period)
    else:
        # Tope legal RD 244/2019: la compensación no puede exceder el término de energía.
        surplus_comp_raw = min(raw_surplus_eur, round_eur(grid_energy_after_raw))

    direct_savings_eur = round_eur(direct_savings_raw * tax_mult)
    surplus_comp_eur = round_eur(surplus_comp_raw * tax_mult)
    total_savings_period = round_eur(direct_savings_eur + surplus_comp_eur)
    annual_savings = round_eur(total_savings_period * _DAYS_365 / Decimal(billing_days))

    total_self_consumed = direct_sc + bat_discharged
    sc_pct = (
        (total_self_consumed * _HUNDRED / total_gen).quantize(_ONE_DP, rounding=ROUND_HALF_UP)
        if total_gen > _ZERO
        else Decimal("0.0")
    )
    cov_pct = (
        (total_self_consumed * _HUNDRED / total_load).quantize(_ONE_DP, rounding=ROUND_HALF_UP)
        if total_load > _ZERO
        else Decimal("0.0")
    )

    payback: Decimal | None = None
    if install_cost_eur is not None and annual_savings > _ZERO:
        payback = (install_cost_eur / annual_savings).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

    assumptions = [
        f"Curva solar determinista orientativa CTE DB-HE4 zona {zone} "
        f"({annual_kwh_per_kwp} kWh/kWp·año, origen: {zone_source}) sin APIs externas ni sombras.",
        f"Excedentes valorados a {eff_surplus_price:.4f} €/kWh ({surplus_src}); "
        + (
            "batería virtual comercial activa."
            if (virtual_battery and tariff.mode != "pvpc")
            else "tope RD 244/2019 sobre término de energía."
        ),
    ]
    warnings: list[str] = []
    if billing_days < 360:
        warnings.append(
            f"Ahorro solar anualizado linealmente desde {billing_days} día(s) del CSV; "
            "para máxima precisión usa un CSV de 12 meses."
        )
    if virtual_battery and tariff.mode == "pvpc":
        warnings.append(
            "La batería virtual no aplica en tarifa regulada PVPC; se aplicó tope RD 244/2019."
        )

    return SolarSelfConsumptionSimulation(
        installed_kwp=installed_kwp.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        solar_zone=zone,
        solar_zone_source=zone_source,
        battery_kwh=battery_kwh.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        virtual_battery_enabled=bool(virtual_battery and tariff.mode != "pvpc"),
        surplus_price_eur_kwh=eff_surplus_price.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
        billing_days=billing_days,
        kwh_generated_period=total_gen.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        kwh_direct_self_consumption=direct_sc.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        kwh_battery_discharged=bat_discharged.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        kwh_surplus_exported=exported.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        kwh_grid_import_after=grid_import_after.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
        self_consumption_pct=sc_pct,
        solar_coverage_pct=cov_pct,
        direct_savings_period_eur=direct_savings_eur,
        surplus_compensation_period_eur=surplus_comp_eur,
        total_savings_period_eur=total_savings_period,
        annual_savings_eur=annual_savings,
        install_cost_eur=round_eur(install_cost_eur) if install_cost_eur is not None else None,
        payback_years=payback,
        assumptions=assumptions,
        warnings=warnings,
    )
