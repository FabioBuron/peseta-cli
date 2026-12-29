"""Simulador determinista 2.0TD al céntimo y recomendador de potencia óptima."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import (
    MADRID_TZ,
    classify_power_period,
    is_all_day_p3,
)
from peseta_core.electricity.errors import ElectricityError
from peseta_core.electricity.qr import CnmcQrInvoice
from peseta_core.energy.power_optimizer import PowerOptimizationResult
from peseta_core.energy.solar_ev_sim import (
    EvHourlyChargingSimulation,
    SolarSelfConsumptionSimulation,
)
from peseta_core.fiscal.rules import (
    FiscalSubperiod,
    Territory,
    get_fiscal_ruleset,
    resolve_vat_rate,
    round_eur,
    split_fiscal_subperiods,
)

TariffPricingMode = Literal["fixed_24h", "three_periods", "indexed", "pvpc"]
PowerConfidence = Literal["exact", "orientativo"]
CatalogSource = Literal["cnmc_live", "cnmc_mirror", "vps_lkg", "curated_fallback", "demo"]

DEFAULT_SURPLUS_COMPENSATION_EUR_KWH = Decimal("0.05")
_DECIMAL_ZERO = Decimal("0")
_CENT_ZERO = Decimal("0.00")
_DAYS_365 = Decimal("365")
_TENTH = Decimal("10")


class ElectricityTariff(BaseModel):
    """Definición de tarifa eléctrica 2.0TD para simulación determinista."""

    offer_id: str
    marketer: str
    tariff_name: str
    mode: TariffPricingMode
    power_p1_eur_kw_year: Decimal
    power_p2_eur_kw_year: Decimal
    energy_p1_eur_kwh: Decimal = _DECIMAL_ZERO
    energy_p2_eur_kwh: Decimal = _DECIMAL_ZERO
    energy_p3_eur_kwh: Decimal = _DECIMAL_ZERO
    indexed_fee_eur_month: Decimal = _DECIMAL_ZERO
    permanence_months: int = Field(default=0, ge=0)
    valid_from: date | None = None
    conditions: str = ""
    notes: str = ""
    is_local_only: bool = False
    territorial_scope: str = "nacional"
    allowed_territories: list[str] = Field(default_factory=list)
    allowed_provinces: list[str] = Field(default_factory=list)
    surplus_compensation_eur_kwh: Decimal | None = None


class HourlyConsumptionPoint(BaseModel):
    """Registro de consumo eléctrico horario en kWh."""

    ts_utc: datetime
    kwh: Decimal


class HourlyPricePoint(BaseModel):
    """Precio horario de energía eléctrica en EUR/kWh."""

    ts_utc: datetime
    price_eur_kwh: Decimal


class MaximeterPeakPoint(BaseModel):
    """Registro cuartohorario de potencia máxima demandada (kW)."""

    ts_utc: datetime
    peak_kw: Decimal


class SubperiodBreakdown(BaseModel):
    """Desglose fiscal exacto de un subperiodo continuo de facturación."""

    start_date: date
    end_date: date
    days: int
    days_in_year: int
    power_eur: Decimal
    energy_eur: Decimal
    surplus_kwh: Decimal = _CENT_ZERO
    surplus_compensation_eur: Decimal = _CENT_ZERO
    virtual_battery_fee_eur: Decimal = _CENT_ZERO
    virtual_battery_applied_eur: Decimal = _CENT_ZERO
    virtual_battery_wallet_credit_eur: Decimal = _CENT_ZERO
    bono_social_financing_eur: Decimal
    bono_social_discount_eur: Decimal
    iee_rate: Decimal
    iee_eur: Decimal
    meter_rental_eur: Decimal
    vat_rate: Decimal
    meter_rental_tax_rate: Decimal
    vat_eur: Decimal
    subtotal_eur: Decimal


class BillSimulationResult(BaseModel):
    """Resultado completo de la simulación determinista de una factura 2.0TD."""

    tariff_id: str
    marketer: str
    tariff_name: str
    mode: TariffPricingMode
    start_date: date
    end_date: date
    billing_days: int
    territory: Territory
    total_kwh: Decimal
    power_eur: Decimal
    energy_eur: Decimal
    surplus_kwh: Decimal = _CENT_ZERO
    surplus_compensation_eur: Decimal = _CENT_ZERO
    virtual_battery_fee_eur: Decimal = _CENT_ZERO
    virtual_battery_applied_eur: Decimal = _CENT_ZERO
    virtual_battery_wallet_credit_eur: Decimal = _CENT_ZERO
    bono_social_financing_eur: Decimal
    bono_social_discount_eur: Decimal
    iee_eur: Decimal
    meter_rental_eur: Decimal
    vat_eur: Decimal
    total_eur: Decimal
    annualized_eur: Decimal
    subperiods: list[SubperiodBreakdown]
    warnings: list[str] = Field(default_factory=list)


class PowerRecommendation(BaseModel):
    """Recomendación de potencia contratada en múltiplos de 0,1 kW."""

    current_p1_kw: Decimal
    current_p2_kw: Decimal
    recommended_p1_kw: Decimal
    recommended_p2_kw: Decimal
    observed_max_p1_kw: Decimal
    observed_max_p2_kw: Decimal
    confidence: PowerConfidence
    estimated_annual_savings_eur: Decimal
    warnings: list[str] = Field(default_factory=list)


class TariffComparisonItem(BaseModel):
    """Resultado resumido de una oferta simulada frente a la factura base."""

    rank: int
    offer_id: str
    marketer: str
    tariff_name: str
    mode: TariffPricingMode
    simulated_total_eur: Decimal
    annualized_eur: Decimal
    savings_period_eur: Decimal
    savings_annual_eur: Decimal
    permanence_months: int = 0


class SimulationReport(BaseModel):
    """Informe comparativo de tarifas y potencia óptima para un suministro 2.0TD."""

    baseline_total_eur: Decimal
    baseline_annualized_eur: Decimal
    best_offer: TariffComparisonItem | None
    comparisons: list[TariffComparisonItem]
    power_recommendation: PowerRecommendation
    warnings: list[str] = Field(default_factory=list)


class ElectricitySimulationOutput(BaseModel):
    """Contrato completo validado para la salida JSON del comando CLI."""

    schema_version: str = "1.0"
    input_mode: Literal[
        "demo",
        "qr",
        "datadis",
        "qr+datadis",
        "pdf_ai",
        "pdf_ai+datadis",
        "manual",
    ]
    source: str
    catalog_source: CatalogSource = "curated_fallback"
    catalog_updated_at: datetime | None = None
    degraded_mode: bool = False
    data_freshness: datetime | None = None
    cups_masked: str | None = None
    territory: Territory
    ree_geo_id: int | None = None
    start_date: date
    end_date: date
    billing_days: int
    is_annual_projection: bool
    projection_note: str | None = None
    virtual_battery_enabled: bool = False
    ev_home_charging_kwh: Decimal = _CENT_ZERO
    ev_charging_simulation: EvHourlyChargingSimulation | None = None
    solar_simulation: SolarSelfConsumptionSimulation | None = None
    baseline_simulation: BillSimulationResult | None = None
    best_simulation: BillSimulationResult | None = None
    report: SimulationReport
    power_optimization: PowerOptimizationResult | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _to_utc_key(dt: datetime) -> datetime:
    """Normaliza un datetime timezone-aware a UTC para cruces horarios exactos."""
    if dt.tzinfo is UTC:
        return dt
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ElectricityError("Todos los instantes horarios deben ser timezone-aware.")
    return dt.astimezone(UTC)


class _SubperiodHourlyAgg:
    """Pre-agregación horaria exacta en Decimal por subperiodo fiscal."""

    __slots__ = ("obs_p1_max", "obs_p2_max", "p1_kwh", "p2_kwh", "p3_kwh", "points", "total_kwh")

    def __init__(self, keep_points: bool) -> None:
        self.p1_kwh = _DECIMAL_ZERO
        self.p2_kwh = _DECIMAL_ZERO
        self.p3_kwh = _DECIMAL_ZERO
        self.total_kwh = _DECIMAL_ZERO
        self.obs_p1_max = _DECIMAL_ZERO
        self.obs_p2_max = _DECIMAL_ZERO
        self.points: list[tuple[datetime, Decimal]] | None = [] if keep_points else None


def _preaggregate_hourly_by_subperiod(
    *,
    hourly_consumption: Sequence[HourlyConsumptionPoint],
    subperiods: Sequence[FiscalSubperiod],
    keep_points: bool,
    track_power_peaks: bool = False,
) -> tuple[list[_SubperiodHourlyAgg], Decimal, Decimal]:
    """Convierte y clasifica toda la curva horaria una sola vez en Decimal exacto."""
    n_subs = len(subperiods)
    aggs = [_SubperiodHourlyAgg(keep_points=keep_points) for _ in range(n_subs)]
    ranges = [(sub.start_date, sub.end_date) for sub in subperiods]
    day_p3_cache: dict[date, bool] = {}
    obs_p1 = _DECIMAL_ZERO
    obs_p2 = _DECIMAL_ZERO

    # Fast path cuando hay un único subperiodo fiscal (caso habitual en un año o factura normal)
    single_sub = n_subs == 1
    single_start, single_end = ranges[0] if single_sub else (date.min, date.max)
    single_agg = aggs[0] if single_sub else None

    for point in hourly_consumption:
        utc_dt = _to_utc_key(point.ts_utc)
        local_dt = utc_dt.astimezone(MADRID_TZ)
        local_day = local_dt.date()
        is_p3 = day_p3_cache.get(local_day)
        if is_p3 is None:
            is_p3 = is_all_day_p3(local_day)
            day_p3_cache[local_day] = is_p3
        hour = local_dt.hour
        kwh = point.kwh

        if track_power_peaks:
            # classify_power_period: P2 en días all-day P3 o 00-08h, P1 resto (08-24h)
            if is_p3 or hour < 8:
                if kwh > obs_p2:
                    obs_p2 = kwh
            elif kwh > obs_p1:
                obs_p1 = kwh

        if single_sub:
            if single_start <= local_day <= single_end:
                assert single_agg is not None
                single_agg.total_kwh += kwh
                if is_p3 or hour < 8:
                    single_agg.p3_kwh += kwh
                elif (10 <= hour < 14) or (18 <= hour < 22):
                    single_agg.p1_kwh += kwh
                else:
                    single_agg.p2_kwh += kwh
                if single_agg.points is not None:
                    single_agg.points.append((utc_dt, kwh))
            continue

        for idx, (s_start, s_end) in enumerate(ranges):
            if s_start <= local_day <= s_end:
                agg = aggs[idx]
                agg.total_kwh += kwh
                if is_p3 or hour < 8:
                    agg.p3_kwh += kwh
                elif (10 <= hour < 14) or (18 <= hour < 22):
                    agg.p1_kwh += kwh
                else:
                    agg.p2_kwh += kwh
                if agg.points is not None:
                    agg.points.append((utc_dt, kwh))
                break

    return aggs, obs_p1, obs_p2


def _compute_hourly_energy_preagg(
    *,
    tariff: ElectricityTariff,
    agg: _SubperiodHourlyAgg,
    price_map: dict[datetime, Decimal] | None,
) -> tuple[Decimal, Decimal]:
    """Calcula energía exacta en O(1) para tarifas fijas/TOU o por precio horario si indexada."""
    if tariff.mode in ("pvpc", "indexed"):
        energy_total = _DECIMAL_ZERO
        assert agg.points is not None
        for utc_dt, kwh in agg.points:
            if price_map is None or utc_dt not in price_map:
                raise ElectricityError(
                    f"Falta precio horario para {utc_dt.isoformat()} en tarifa {tariff.offer_id}."
                )
            energy_total += kwh * price_map[utc_dt]
        return energy_total, agg.total_kwh
    energy_total = (
        agg.p1_kwh * tariff.energy_p1_eur_kwh
        + agg.p2_kwh * tariff.energy_p2_eur_kwh
        + agg.p3_kwh * tariff.energy_p3_eur_kwh
    )
    return energy_total, agg.total_kwh


def _compute_hourly_energy(
    *,
    tariff: ElectricityTariff,
    sub_start: date,
    sub_end: date,
    hourly_consumption: Sequence[HourlyConsumptionPoint],
    price_map: dict[datetime, Decimal] | None,
) -> tuple[Decimal, Decimal]:
    """Calcula energía y kWh totales de un subperiodo a partir de curva horaria."""
    energy_total = _DECIMAL_ZERO
    kwh_total = _DECIMAL_ZERO
    is_indexed = tariff.mode in ("pvpc", "indexed")
    p1_price = tariff.energy_p1_eur_kwh
    p2_price = tariff.energy_p2_eur_kwh
    p3_price = tariff.energy_p3_eur_kwh

    for point in hourly_consumption:
        utc_dt = _to_utc_key(point.ts_utc)
        local_dt = utc_dt.astimezone(MADRID_TZ)
        local_day = local_dt.date()
        if not (sub_start <= local_day <= sub_end):
            continue

        kwh_total += point.kwh
        if is_indexed:
            if price_map is None or utc_dt not in price_map:
                raise ElectricityError(
                    f"Falta precio horario para {utc_dt.isoformat()} en tarifa {tariff.offer_id}."
                )
            unit_price = price_map[utc_dt]
        elif is_all_day_p3(local_day):
            unit_price = p3_price
        else:
            hour = local_dt.hour
            if hour < 8:
                unit_price = p3_price
            elif (10 <= hour < 14) or (18 <= hour < 22):
                unit_price = p1_price
            else:
                unit_price = p2_price
        energy_total += point.kwh * unit_price

    return energy_total, kwh_total


def _compute_aggregated_energy(
    *,
    tariff: ElectricityTariff,
    sub_days: int,
    total_days: int,
    p1_kwh: Decimal,
    p2_kwh: Decimal,
    p3_kwh: Decimal,
    warnings: list[str],
) -> tuple[Decimal, Decimal]:
    """Calcula energía de un subperiodo prorrateando consumos agregados P1/P2/P3."""
    ratio = Decimal(sub_days) / Decimal(total_days)
    sub_p1 = p1_kwh * ratio
    sub_p2 = p2_kwh * ratio
    sub_p3 = p3_kwh * ratio
    sub_kwh = sub_p1 + sub_p2 + sub_p3

    if tariff.mode in ("pvpc", "indexed") and (
        tariff.energy_p1_eur_kwh == _DECIMAL_ZERO
        and tariff.energy_p2_eur_kwh == _DECIMAL_ZERO
        and tariff.energy_p3_eur_kwh == _DECIMAL_ZERO
        and sub_kwh > _DECIMAL_ZERO
    ):
        raise ElectricityError(
            f"La tarifa {tariff.offer_id} ({tariff.mode}) requiere curva horaria de precios "
            "o precios medios por periodo."
        )

    if tariff.mode == "pvpc":
        msg = "PVPC simulado con precios medios por periodo al no disponer de curva horaria."
        if msg not in warnings:
            warnings.append(msg)
    elif tariff.mode == "indexed":
        msg = (
            f"Tarifa indexada '{tariff.offer_id}' simulada con precios medios de referencia "
            "por periodo al no disponer de curva horaria."
        )
        if msg not in warnings:
            warnings.append(msg)

    energy_eur = (
        sub_p1 * tariff.energy_p1_eur_kwh
        + sub_p2 * tariff.energy_p2_eur_kwh
        + sub_p3 * tariff.energy_p3_eur_kwh
    )
    return energy_eur, sub_kwh


def _simulate_bill_impl(
    *,
    tariff: ElectricityTariff,
    start_date: date,
    end_date: date,
    contracted_power_p1_kw: Decimal,
    contracted_power_p2_kw: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    consumption_p1_kwh: Decimal | None = None,
    consumption_p2_kwh: Decimal | None = None,
    consumption_p3_kwh: Decimal | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
    meter_rental_eur: Decimal | None = None,
    include_bono_social_financing: bool = True,
    bono_social_active: bool = False,
    bono_social_discount_rate: Decimal = Decimal("0.00"),
    bono_social_severe: bool = False,
    omie_prev_month_eur_mwh: Decimal | None = None,
    include_pvpc_margin: bool = True,
    surplus_kwh: Decimal = _DECIMAL_ZERO,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: Decimal = _DECIMAL_ZERO,
    subperiods_pre: Sequence[FiscalSubperiod] | None = None,
    price_map_pre: dict[datetime, Decimal] | None = None,
    hourly_aggs_pre: Sequence[_SubperiodHourlyAgg] | None = None,
) -> BillSimulationResult:
    """Núcleo de simulación 2.0TD reutilizando subperiodos y pre-agregación horaria."""
    if start_date > end_date:
        raise ElectricityError(
            f"Periodo inválido: {start_date.isoformat()} > {end_date.isoformat()}."
        )
    if surplus_kwh < _DECIMAL_ZERO:
        raise ElectricityError("Los excedentes solares (--excedentes-kwh) no pueden ser negativos.")
    if virtual_battery_fee_eur_month < _DECIMAL_ZERO:
        raise ElectricityError(
            "La cuota de batería virtual (--cuota-bateria-virtual) no puede ser negativa."
        )

    total_days = (end_date - start_date).days + 1
    warnings: list[str] = []
    if territory != "PENINSULA_BALEARES":
        warnings.append(
            f"Simulación en territorio {territory} aplicando régimen fiscal especial IGIC/IPSI."
        )

    if price_map_pre is not None:
        price_map: dict[datetime, Decimal] | None = price_map_pre
    elif hourly_prices is not None:
        price_map = {_to_utc_key(p.ts_utc): p.price_eur_kwh for p in hourly_prices}
    else:
        price_map = None

    use_hourly = hourly_consumption is not None or hourly_aggs_pre is not None
    if not use_hourly and (
        consumption_p1_kwh is None or consumption_p2_kwh is None or consumption_p3_kwh is None
    ):
        raise ElectricityError(
            "Debe proporcionarse curva horaria o los consumos agregados P1, P2 y P3."
        )

    subperiods = (
        subperiods_pre
        if subperiods_pre is not None
        else split_fiscal_subperiods(start_date, end_date, territory)
    )
    if hourly_aggs_pre is not None:
        hourly_aggs: Sequence[_SubperiodHourlyAgg] | None = hourly_aggs_pre
    elif hourly_consumption is not None:
        hourly_aggs, _, _ = _preaggregate_hourly_by_subperiod(
            hourly_consumption=hourly_consumption,
            subperiods=subperiods,
            keep_points=tariff.mode in ("pvpc", "indexed"),
        )
    else:
        hourly_aggs = None

    breakdowns: list[SubperiodBreakdown] = []

    total_kwh_acc = _DECIMAL_ZERO
    power_acc = _DECIMAL_ZERO
    energy_acc = _DECIMAL_ZERO
    surplus_kwh_acc = _CENT_ZERO
    surplus_comp_acc = _CENT_ZERO
    vb_fee_acc = _CENT_ZERO
    vb_applied_acc = _CENT_ZERO
    vb_wallet_acc = _CENT_ZERO
    bs_fin_acc = _DECIMAL_ZERO
    bs_disc_acc = _DECIMAL_ZERO
    iee_acc = _DECIMAL_ZERO
    rental_acc = _DECIMAL_ZERO
    vat_acc = _DECIMAL_ZERO
    total_acc = _DECIMAL_ZERO
    surplus_capped = False
    surplus_rate = (
        tariff.surplus_compensation_eur_kwh
        if tariff.surplus_compensation_eur_kwh is not None
        else DEFAULT_SURPLUS_COMPENSATION_EUR_KWH
    )

    max_power = max(contracted_power_p1_kw, contracted_power_p2_kw)

    for sub_idx, sub in enumerate(subperiods):
        year_frac = Decimal(sub.days) / Decimal(sub.days_in_year)

        # 1. Término de potencia (+ margen comercialización PVPC en P1 si aplica)
        raw_power = (
            contracted_power_p1_kw * tariff.power_p1_eur_kw_year * year_frac
            + contracted_power_p2_kw * tariff.power_p2_eur_kw_year * year_frac
        )
        if tariff.mode == "pvpc" and include_pvpc_margin:
            raw_power += contracted_power_p1_kw * sub.rules.pvpc_margin_eur_kw_year * year_frac
        sub_power = round_eur(raw_power)

        # 2. Término de energía (+ cuota de gestión mensual en tarifas indexadas)
        if hourly_aggs is not None:
            raw_energy, sub_kwh = _compute_hourly_energy_preagg(
                tariff=tariff,
                agg=hourly_aggs[sub_idx],
                price_map=price_map,
            )
        else:
            assert consumption_p1_kwh is not None
            assert consumption_p2_kwh is not None
            assert consumption_p3_kwh is not None
            raw_energy, sub_kwh = _compute_aggregated_energy(
                tariff=tariff,
                sub_days=sub.days,
                total_days=total_days,
                p1_kwh=consumption_p1_kwh,
                p2_kwh=consumption_p2_kwh,
                p3_kwh=consumption_p3_kwh,
                warnings=warnings,
            )
        if tariff.mode == "indexed" and tariff.indexed_fee_eur_month > _DECIMAL_ZERO:
            raw_energy += tariff.indexed_fee_eur_month * Decimal("12") * year_frac
        sub_energy_before_surplus = round_eur(raw_energy)

        # 2b. Compensación simplificada de excedentes (RD 244/2019): tope estricto en energía
        sub_surplus_kwh_raw = surplus_kwh * Decimal(sub.days) / Decimal(total_days)
        sub_surplus_kwh = round_eur(sub_surplus_kwh_raw)
        raw_credit = _CENT_ZERO
        if sub_surplus_kwh_raw > _DECIMAL_ZERO and surplus_rate > _DECIMAL_ZERO:
            raw_credit = round_eur(sub_surplus_kwh_raw * surplus_rate)
            max_credit = max(_CENT_ZERO, sub_energy_before_surplus)
            if raw_credit > max_credit:
                surplus_capped = True
            sub_surplus_comp = min(raw_credit, max_credit)
            sub_energy = max(_CENT_ZERO, sub_energy_before_surplus - sub_surplus_comp)
        else:
            sub_surplus_comp = _CENT_ZERO
            sub_energy = sub_energy_before_surplus

        # 3. Financiación y descuento de bono social (RD 897/2017: solo PVPC)
        sub_bs_fin = (
            round_eur(Decimal(sub.days) * sub.rules.bono_social_eur_day)
            if include_bono_social_financing
            else _DECIMAL_ZERO
        )
        applies_bs_discount = (
            tariff.mode == "pvpc"
            and bono_social_active
            and bono_social_discount_rate > _DECIMAL_ZERO
        )
        if applies_bs_discount:
            discount_base = max(_DECIMAL_ZERO, sub_power + sub_energy)
            sub_bs_disc = round_eur(discount_base * bono_social_discount_rate)
        else:
            sub_bs_disc = _DECIMAL_ZERO

        # 4. Impuesto Especial sobre la Electricidad (IEE)
        iee_base = max(_DECIMAL_ZERO, sub_power + sub_energy + sub_bs_fin - sub_bs_disc)
        sub_mwh = sub_kwh / Decimal("1000")
        if iee_base > _DECIMAL_ZERO:
            sub_iee = round_eur(
                max(iee_base * sub.rules.iee_rate, sub_mwh * sub.rules.iee_min_eur_mwh)
            )
        else:
            sub_iee = _DECIMAL_ZERO

        # 5. Alquiler del equipo de medida
        if meter_rental_eur is not None:
            raw_rental = meter_rental_eur * Decimal(sub.days) / Decimal(total_days)
        else:
            raw_rental = Decimal(sub.days) * sub.rules.meter_rental_eur_day
        sub_rental = round_eur(raw_rental)

        # 6. Cuota batería virtual (ex-IVA) + IVA/IGIC/IPSI sobre base eléctrica+IEE, alquiler y BV
        sub_vb_fee = _CENT_ZERO
        if (
            virtual_battery
            and tariff.mode != "pvpc"
            and virtual_battery_fee_eur_month > _DECIMAL_ZERO
        ):
            sub_vb_fee = round_eur(virtual_battery_fee_eur_month * Decimal("12") * year_frac)
        vat_rate = resolve_vat_rate(
            sub.rules,
            sub.start_date,
            max_power,
            omie_prev_month_eur_mwh=omie_prev_month_eur_mwh,
            bono_social_severe=(bono_social_severe and tariff.mode == "pvpc"),
        )
        rental_tax_rate = (
            sub.rules.meter_rental_tax_rate
            if sub.rules.meter_rental_tax_rate is not None
            else vat_rate
        )
        sub_vat = round_eur(
            (iee_base + sub_iee) * vat_rate + (sub_rental + sub_vb_fee) * rental_tax_rate
        )
        sub_total = iee_base + sub_iee + sub_rental + sub_vb_fee + sub_vat

        # 7. Aplicación de saldo sobrante de batería virtual comercial (separada de RD 244/2019)
        sub_vb_applied = _CENT_ZERO
        sub_vb_wallet = _CENT_ZERO
        if virtual_battery and tariff.mode != "pvpc":
            leftover_credit = max(_CENT_ZERO, raw_credit - sub_surplus_comp)
            sub_vb_applied = min(leftover_credit, max(_CENT_ZERO, sub_total))
            sub_vb_wallet = round_eur(leftover_credit - sub_vb_applied)
            sub_total = max(_CENT_ZERO, round_eur(sub_total - sub_vb_applied))

        breakdowns.append(
            SubperiodBreakdown(
                start_date=sub.start_date,
                end_date=sub.end_date,
                days=sub.days,
                days_in_year=sub.days_in_year,
                power_eur=sub_power,
                energy_eur=sub_energy,
                surplus_kwh=sub_surplus_kwh,
                surplus_compensation_eur=sub_surplus_comp,
                virtual_battery_fee_eur=sub_vb_fee,
                virtual_battery_applied_eur=sub_vb_applied,
                virtual_battery_wallet_credit_eur=sub_vb_wallet,
                bono_social_financing_eur=sub_bs_fin,
                bono_social_discount_eur=sub_bs_disc,
                iee_rate=sub.rules.iee_rate,
                iee_eur=sub_iee,
                meter_rental_eur=sub_rental,
                vat_rate=vat_rate,
                meter_rental_tax_rate=rental_tax_rate,
                vat_eur=sub_vat,
                subtotal_eur=sub_total,
            )
        )

        total_kwh_acc += sub_kwh
        power_acc += sub_power
        energy_acc += sub_energy
        surplus_kwh_acc += sub_surplus_kwh
        surplus_comp_acc += sub_surplus_comp
        vb_fee_acc += sub_vb_fee
        vb_applied_acc += sub_vb_applied
        vb_wallet_acc += sub_vb_wallet
        bs_fin_acc += sub_bs_fin
        bs_disc_acc += sub_bs_disc
        iee_acc += sub_iee
        rental_acc += sub_rental
        vat_acc += sub_vat
        total_acc += sub_total

    annualized = round_eur(total_acc * _DAYS_365 / Decimal(total_days))
    annualized_kwh = total_kwh_acc * _DAYS_365 / Decimal(total_days)
    if tariff.mode == "pvpc" and bono_social_active and bono_social_discount_rate > _DECIMAL_ZERO:
        bs_msg = (
            "Descuento del bono social aplicado solo sobre potencia y energía "
            "(nunca sobre la línea de financiación obligatoria)."
        )
        if bs_msg not in warnings:
            warnings.append(bs_msg)
        if annualized_kwh > Decimal("1587"):
            cap_msg = (
                f"Consumo anualizado ({annualized_kwh:.0f} kWh/año) superior al límite base "
                "del bono social RD 897/2017 (1.587 / 2.222 / 2.698 / 4.761 kWh/año según "
                "unidad familiar); el exceso se factura sin descuento."
            )
            if cap_msg not in warnings:
                warnings.append(cap_msg)

    if virtual_battery and tariff.mode == "pvpc":
        pvpc_vb_msg = (
            "La tarifa regulada PVPC no admite batería virtual comercial; se aplica únicamente "
            "el tope legal RD 244/2019 sobre el término de energía."
        )
        if pvpc_vb_msg not in warnings:
            warnings.append(pvpc_vb_msg)

    if surplus_kwh > _DECIMAL_ZERO:
        if surplus_rate == _DECIMAL_ZERO:
            no_comp_msg = (
                f"La tarifa '{tariff.offer_id}' no admite compensación de excedentes solares "
                "(0,00 EUR/kWh)."
            )
            if no_comp_msg not in warnings:
                warnings.append(no_comp_msg)
        elif surplus_capped and not (virtual_battery and tariff.mode != "pvpc"):
            cap_surplus_msg = (
                "Tope legal RD 244/2019 aplicado: la compensación de excedentes se ha limitado "
                "al término de energía (energía neta = 0,00 EUR; potencia y alquiler intactos)."
            )
            if cap_surplus_msg not in warnings:
                warnings.append(cap_surplus_msg)

    return BillSimulationResult(
        tariff_id=tariff.offer_id,
        marketer=tariff.marketer,
        tariff_name=tariff.tariff_name,
        mode=tariff.mode,
        start_date=start_date,
        end_date=end_date,
        billing_days=total_days,
        territory=territory,
        total_kwh=total_kwh_acc,
        power_eur=power_acc,
        energy_eur=energy_acc,
        surplus_kwh=surplus_kwh_acc,
        surplus_compensation_eur=surplus_comp_acc,
        virtual_battery_fee_eur=vb_fee_acc,
        virtual_battery_applied_eur=vb_applied_acc,
        virtual_battery_wallet_credit_eur=vb_wallet_acc,
        bono_social_financing_eur=bs_fin_acc,
        bono_social_discount_eur=bs_disc_acc,
        iee_eur=iee_acc,
        meter_rental_eur=rental_acc,
        vat_eur=vat_acc,
        total_eur=total_acc,
        annualized_eur=annualized,
        subperiods=breakdowns,
        warnings=warnings,
    )


def simulate_bill(
    *,
    tariff: ElectricityTariff,
    start_date: date,
    end_date: date,
    contracted_power_p1_kw: Decimal,
    contracted_power_p2_kw: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    consumption_p1_kwh: Decimal | None = None,
    consumption_p2_kwh: Decimal | None = None,
    consumption_p3_kwh: Decimal | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
    meter_rental_eur: Decimal | None = None,
    include_bono_social_financing: bool = True,
    bono_social_active: bool = False,
    bono_social_discount_rate: Decimal = Decimal("0.00"),
    bono_social_severe: bool = False,
    omie_prev_month_eur_mwh: Decimal | None = None,
    include_pvpc_margin: bool = True,
    surplus_kwh: Decimal = _DECIMAL_ZERO,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: Decimal = _DECIMAL_ZERO,
) -> BillSimulationResult:
    """Simula una factura 2.0TD siguiendo el orden legal exacto y reglas fiscales por fecha."""
    return _simulate_bill_impl(
        tariff=tariff,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=contracted_power_p1_kw,
        contracted_power_p2_kw=contracted_power_p2_kw,
        territory=territory,
        consumption_p1_kwh=consumption_p1_kwh,
        consumption_p2_kwh=consumption_p2_kwh,
        consumption_p3_kwh=consumption_p3_kwh,
        hourly_consumption=hourly_consumption,
        hourly_prices=hourly_prices,
        meter_rental_eur=meter_rental_eur,
        include_bono_social_financing=include_bono_social_financing,
        bono_social_active=bono_social_active,
        bono_social_discount_rate=bono_social_discount_rate,
        bono_social_severe=bono_social_severe,
        omie_prev_month_eur_mwh=omie_prev_month_eur_mwh,
        include_pvpc_margin=include_pvpc_margin,
        surplus_kwh=surplus_kwh,
        virtual_battery=virtual_battery,
        virtual_battery_fee_eur_month=virtual_battery_fee_eur_month,
    )


def simulate_qr_invoice(
    invoice: CnmcQrInvoice,
    tariff: ElectricityTariff,
    *,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
    include_bono_social_financing: bool = True,
    include_pvpc_margin: bool = True,
    omie_prev_month_eur_mwh: Decimal | None = None,
) -> BillSimulationResult:
    """Simula un QR CNMC sin utilizar su importe total para validar el cuadre."""
    result = simulate_bill(
        tariff=tariff,
        start_date=invoice.start_date,
        end_date=invoice.end_date,
        contracted_power_p1_kw=invoice.contracted_power_p1_kw,
        contracted_power_p2_kw=invoice.contracted_power_p2_kw,
        territory=invoice.territory,
        consumption_p1_kwh=invoice.consumption_p1_kwh,
        consumption_p2_kwh=invoice.consumption_p2_kwh,
        consumption_p3_kwh=invoice.consumption_p3_kwh,
        hourly_consumption=hourly_consumption,
        hourly_prices=hourly_prices,
        meter_rental_eur=invoice.meter_rental_eur,
        include_bono_social_financing=include_bono_social_financing,
        bono_social_active=invoice.bono_social_active,
        bono_social_discount_rate=invoice.bono_social_discount_rate,
        bono_social_severe=invoice.bono_social_severe,
        omie_prev_month_eur_mwh=omie_prev_month_eur_mwh,
        include_pvpc_margin=include_pvpc_margin,
    )
    merged_warnings = list(dict.fromkeys([*invoice.warnings, *result.warnings]))
    return result.model_copy(update={"warnings": merged_warnings})


def _ceil_to_01_kw(value: Decimal, min_kw: Decimal, max_kw: Decimal) -> Decimal:
    """Redondea hacia arriba al múltiplo de 0,1 kW más cercano dentro del rango permitido."""
    rounded = (value * _TENTH).to_integral_value(rounding=ROUND_CEILING) / _TENTH
    return max(min_kw, min(max_kw, rounded))


def _recommend_optimal_power_impl(
    *,
    current_p1_kw: Decimal,
    current_p2_kw: Decimal,
    power_p1_eur_kw_year: Decimal,
    power_p2_eur_kw_year: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    reference_date: date | None = None,
    maximeter_peaks: Sequence[MaximeterPeakPoint] | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    precomputed_hourly_peaks: tuple[Decimal, Decimal] | None = None,
    safety_margin_kw: Decimal = Decimal("0.2"),
    min_power_kw: Decimal = Decimal("1.0"),
    max_power_kw: Decimal = Decimal("15.0"),
) -> PowerRecommendation:
    """Calcula la potencia óptima 2.0TD; solo firme si hay picos de maxímetro."""
    ref_date = reference_date or date.today()
    warnings: list[str] = []

    if maximeter_peaks:
        p1_peaks = [p.peak_kw for p in maximeter_peaks if classify_power_period(p.ts_utc) == "P1"]
        p2_peaks = [p.peak_kw for p in maximeter_peaks if classify_power_period(p.ts_utc) == "P2"]
        obs_p1 = max(p1_peaks, default=_DECIMAL_ZERO)
        obs_p2 = max(p2_peaks, default=_DECIMAL_ZERO)
        rec_p1 = _ceil_to_01_kw(obs_p1 + safety_margin_kw, min_power_kw, max_power_kw)
        rec_p2 = _ceil_to_01_kw(obs_p2 + safety_margin_kw, min_power_kw, max_power_kw)
        confidence: PowerConfidence = "exact"
    elif hourly_consumption or precomputed_hourly_peaks is not None:
        if precomputed_hourly_peaks is not None:
            obs_p1, obs_p2 = precomputed_hourly_peaks
        else:
            assert hourly_consumption is not None
            p1_hours = [
                h.kwh for h in hourly_consumption if classify_power_period(h.ts_utc) == "P1"
            ]
            p2_hours = [
                h.kwh for h in hourly_consumption if classify_power_period(h.ts_utc) == "P2"
            ]
            obs_p1 = max(p1_hours, default=_DECIMAL_ZERO)
            obs_p2 = max(p2_hours, default=_DECIMAL_ZERO)
        rec_p1 = _ceil_to_01_kw(obs_p1 + safety_margin_kw, min_power_kw, max_power_kw)
        rec_p2 = _ceil_to_01_kw(obs_p2 + safety_margin_kw, min_power_kw, max_power_kw)
        confidence = "orientativo"
        warnings.append(
            "Recomendación de potencia ORIENTATIVA (solo consumo horario en kWh, sin CSV de "
            "maxímetro): los picos cuartohorarios ocultos pueden provocar el disparo del ICP."
        )
    else:
        obs_p1 = current_p1_kw
        obs_p2 = current_p2_kw
        rec_p1 = current_p1_kw
        rec_p2 = current_p2_kw
        confidence = "orientativo"
        warnings.append(
            "Recomendación de potencia ORIENTATIVA (sin datos de maxímetro ni curva horaria): "
            "se mantiene la potencia actual para evitar disparos del ICP."
        )

    rules = get_fiscal_ruleset(ref_date, territory)
    vat_rate = resolve_vat_rate(rules, ref_date, max(current_p1_kw, current_p2_kw))
    gross_savings = (current_p1_kw - rec_p1) * power_p1_eur_kw_year + (
        current_p2_kw - rec_p2
    ) * power_p2_eur_kw_year
    taxed_savings = round_eur(
        gross_savings * (Decimal("1") + rules.iee_rate) * (Decimal("1") + vat_rate)
    )

    return PowerRecommendation(
        current_p1_kw=current_p1_kw,
        current_p2_kw=current_p2_kw,
        recommended_p1_kw=rec_p1,
        recommended_p2_kw=rec_p2,
        observed_max_p1_kw=obs_p1,
        observed_max_p2_kw=obs_p2,
        confidence=confidence,
        estimated_annual_savings_eur=taxed_savings,
        warnings=warnings,
    )


def recommend_optimal_power(
    *,
    current_p1_kw: Decimal,
    current_p2_kw: Decimal,
    power_p1_eur_kw_year: Decimal,
    power_p2_eur_kw_year: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    reference_date: date | None = None,
    maximeter_peaks: Sequence[MaximeterPeakPoint] | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    safety_margin_kw: Decimal = Decimal("0.2"),
    min_power_kw: Decimal = Decimal("1.0"),
    max_power_kw: Decimal = Decimal("15.0"),
) -> PowerRecommendation:
    """Calcula la potencia óptima 2.0TD; solo firme si hay picos de maxímetro."""
    return _recommend_optimal_power_impl(
        current_p1_kw=current_p1_kw,
        current_p2_kw=current_p2_kw,
        power_p1_eur_kw_year=power_p1_eur_kw_year,
        power_p2_eur_kw_year=power_p2_eur_kw_year,
        territory=territory,
        reference_date=reference_date,
        maximeter_peaks=maximeter_peaks,
        hourly_consumption=hourly_consumption,
        safety_margin_kw=safety_margin_kw,
        min_power_kw=min_power_kw,
        max_power_kw=max_power_kw,
    )


def compare_tariffs_with_simulations(
    *,
    baseline_total_eur: Decimal,
    tariffs: Sequence[ElectricityTariff],
    start_date: date,
    end_date: date,
    contracted_power_p1_kw: Decimal,
    contracted_power_p2_kw: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    consumption_p1_kwh: Decimal | None = None,
    consumption_p2_kwh: Decimal | None = None,
    consumption_p3_kwh: Decimal | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
    maximeter_peaks: Sequence[MaximeterPeakPoint] | None = None,
    meter_rental_eur: Decimal | None = None,
    bono_social_active: bool = False,
    bono_social_discount_rate: Decimal = Decimal("0.00"),
    bono_social_severe: bool = False,
    surplus_kwh: Decimal = _DECIMAL_ZERO,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: Decimal = _DECIMAL_ZERO,
) -> tuple[SimulationReport, list[BillSimulationResult]]:
    """Simula todas las tarifas en una pasada y devuelve `(report, sims_ordenadas)`."""
    billing_days = (end_date - start_date).days + 1
    baseline_annualized = round_eur(baseline_total_eur * _DAYS_365 / Decimal(billing_days))

    subperiods_pre = split_fiscal_subperiods(start_date, end_date, territory)
    price_map_pre: dict[datetime, Decimal] | None = (
        {_to_utc_key(p.ts_utc): p.price_eur_kwh for p in hourly_prices}
        if hourly_prices is not None
        else None
    )
    hourly_aggs_pre: list[_SubperiodHourlyAgg] | None = None
    precomputed_peaks: tuple[Decimal, Decimal] | None = None
    if hourly_consumption is not None:
        needs_indexed_points = any(t.mode in ("pvpc", "indexed") for t in tariffs)
        track_peaks = not bool(maximeter_peaks)
        hourly_aggs_pre, obs_p1, obs_p2 = _preaggregate_hourly_by_subperiod(
            hourly_consumption=hourly_consumption,
            subperiods=subperiods_pre,
            keep_points=needs_indexed_points,
            track_power_peaks=track_peaks,
        )
        if track_peaks and hourly_consumption:
            precomputed_peaks = (obs_p1, obs_p2)

    simulated_entries: list[tuple[BillSimulationResult, int, int]] = []
    warnings: list[str] = []

    for orig_idx, tariff in enumerate(tariffs):
        try:
            res = _simulate_bill_impl(
                tariff=tariff,
                start_date=start_date,
                end_date=end_date,
                contracted_power_p1_kw=contracted_power_p1_kw,
                contracted_power_p2_kw=contracted_power_p2_kw,
                territory=territory,
                consumption_p1_kwh=consumption_p1_kwh,
                consumption_p2_kwh=consumption_p2_kwh,
                consumption_p3_kwh=consumption_p3_kwh,
                hourly_consumption=hourly_consumption,
                hourly_prices=hourly_prices,
                meter_rental_eur=meter_rental_eur,
                bono_social_active=bono_social_active,
                bono_social_discount_rate=bono_social_discount_rate,
                bono_social_severe=bono_social_severe,
                surplus_kwh=surplus_kwh,
                virtual_battery=virtual_battery,
                virtual_battery_fee_eur_month=virtual_battery_fee_eur_month,
                subperiods_pre=subperiods_pre,
                price_map_pre=price_map_pre,
                hourly_aggs_pre=hourly_aggs_pre,
            )
            simulated_entries.append((res, tariff.permanence_months, orig_idx))
            for msg in res.warnings:
                if msg not in warnings:
                    warnings.append(msg)
        except ElectricityError as exc:
            warnings.append(f"Tarifa '{tariff.offer_id}' omitida en comparativa: {exc}")

    simulated_entries.sort(key=lambda entry: (entry[0].total_eur, entry[0].tariff_id, entry[2]))
    ordered_simulations = [entry[0] for entry in simulated_entries]

    comparisons = [
        TariffComparisonItem(
            rank=idx,
            offer_id=res.tariff_id,
            marketer=res.marketer,
            tariff_name=res.tariff_name,
            mode=res.mode,
            simulated_total_eur=res.total_eur,
            annualized_eur=res.annualized_eur,
            savings_period_eur=round_eur(baseline_total_eur - res.total_eur),
            savings_annual_eur=round_eur(baseline_annualized - res.annualized_eur),
            permanence_months=perm_months,
        )
        for idx, (res, perm_months, _) in enumerate(simulated_entries, start=1)
    ]

    ref_tariff = tariffs[0] if tariffs else None
    power_rec = _recommend_optimal_power_impl(
        current_p1_kw=contracted_power_p1_kw,
        current_p2_kw=contracted_power_p2_kw,
        power_p1_eur_kw_year=ref_tariff.power_p1_eur_kw_year if ref_tariff else Decimal("27.0"),
        power_p2_eur_kw_year=ref_tariff.power_p2_eur_kw_year if ref_tariff else Decimal("1.5"),
        territory=territory,
        reference_date=end_date,
        maximeter_peaks=maximeter_peaks,
        hourly_consumption=hourly_consumption,
        precomputed_hourly_peaks=precomputed_peaks,
    )
    for msg in power_rec.warnings:
        if msg not in warnings:
            warnings.append(msg)

    if bono_social_active and bono_social_discount_rate > _DECIMAL_ZERO:
        pvpc_only_msg = (
            "Bono social eléctrico (RD 897/2017): el descuento de consumidor vulnerable aplica "
            "exclusivamente a la tarifa regulada PVPC; las ofertas de mercado libre mantienen "
            "únicamente la financiación obligatoria."
        )
        if pvpc_only_msg not in warnings:
            warnings.append(pvpc_only_msg)

    report = SimulationReport(
        baseline_total_eur=round_eur(baseline_total_eur),
        baseline_annualized_eur=baseline_annualized,
        best_offer=comparisons[0] if comparisons else None,
        comparisons=comparisons,
        power_recommendation=power_rec,
        warnings=warnings,
    )
    return report, ordered_simulations


def compare_tariffs(
    *,
    baseline_total_eur: Decimal,
    tariffs: Sequence[ElectricityTariff],
    start_date: date,
    end_date: date,
    contracted_power_p1_kw: Decimal,
    contracted_power_p2_kw: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    consumption_p1_kwh: Decimal | None = None,
    consumption_p2_kwh: Decimal | None = None,
    consumption_p3_kwh: Decimal | None = None,
    hourly_consumption: Sequence[HourlyConsumptionPoint] | None = None,
    hourly_prices: Sequence[HourlyPricePoint] | None = None,
    maximeter_peaks: Sequence[MaximeterPeakPoint] | None = None,
    meter_rental_eur: Decimal | None = None,
    bono_social_active: bool = False,
    bono_social_discount_rate: Decimal = Decimal("0.00"),
    bono_social_severe: bool = False,
    surplus_kwh: Decimal = _DECIMAL_ZERO,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: Decimal = _DECIMAL_ZERO,
) -> SimulationReport:
    """Simula todas las tarifas aplicables y genera el ranking de ahorro anual."""
    report, _ = compare_tariffs_with_simulations(
        baseline_total_eur=baseline_total_eur,
        tariffs=tariffs,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=contracted_power_p1_kw,
        contracted_power_p2_kw=contracted_power_p2_kw,
        territory=territory,
        consumption_p1_kwh=consumption_p1_kwh,
        consumption_p2_kwh=consumption_p2_kwh,
        consumption_p3_kwh=consumption_p3_kwh,
        hourly_consumption=hourly_consumption,
        hourly_prices=hourly_prices,
        maximeter_peaks=maximeter_peaks,
        meter_rental_eur=meter_rental_eur,
        bono_social_active=bono_social_active,
        bono_social_discount_rate=bono_social_discount_rate,
        bono_social_severe=bono_social_severe,
        surplus_kwh=surplus_kwh,
        virtual_battery=virtual_battery,
        virtual_battery_fee_eur_month=virtual_battery_fee_eur_month,
    )
    return report
