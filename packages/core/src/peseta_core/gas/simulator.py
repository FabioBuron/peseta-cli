"""Simulador determinista al céntimo para Gas Natural (TUR y mercado libre)."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from peseta_core.fiscal.gas_rules import split_gas_fiscal_subperiods
from peseta_core.fiscal.rules import Territory, round_eur, territory_from_postal_code
from peseta_core.gas.models import (
    GasBillSimulationResult,
    GasCatalogSource,
    GasConsumptionInput,
    GasError,
    GasSimulationOutput,
    GasSubperiodBreakdown,
    GasTariff,
    GasTariffComparisonItem,
    infer_gas_toll,
)

_DECIMAL_ZERO = Decimal("0")
_DAYS_365 = Decimal("365")
_CENT = Decimal("0.01")


def simulate_gas_bill(
    *,
    tariff: GasTariff,
    start_date: date,
    end_date: date,
    consumption_kwh: Decimal,
    territory: Territory = "PENINSULA_BALEARES",
    meter_rental_eur: Decimal | None = None,
) -> GasBillSimulationResult:
    """Simula una factura de gas con orden legal (fijo + variable + IEH + contador + IVA)."""
    if start_date > end_date:
        raise GasError(
            f"Periodo inválido en simulación de gas: {start_date.isoformat()} > "
            f"{end_date.isoformat()}."
        )
    if consumption_kwh < _DECIMAL_ZERO:
        raise GasError("El consumo de gas en kWh no puede ser negativo.")

    total_days = (end_date - start_date).days + 1
    warnings: list[str] = []
    if territory != "PENINSULA_BALEARES":
        warnings.append(
            f"Simulación de gas en territorio {territory} aplicando régimen fiscal especial "
            "(sin IEH general, IGIC/IPSI)."
        )

    subperiods = split_gas_fiscal_subperiods(start_date, end_date, territory)
    breakdowns: list[GasSubperiodBreakdown] = []

    kwh_acc = _DECIMAL_ZERO
    fixed_acc = _DECIMAL_ZERO
    variable_acc = _DECIMAL_ZERO
    ieh_acc = _DECIMAL_ZERO
    rental_acc = _DECIMAL_ZERO
    vat_acc = _DECIMAL_ZERO
    total_acc = _DECIMAL_ZERO

    for sub in subperiods:
        sub_kwh = (consumption_kwh * Decimal(sub.days) / Decimal(total_days)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )

        # 1. Término fijo (tarifa diaria o mensual * 12 / días del año)
        if tariff.fixed_eur_day is not None:
            raw_fixed = tariff.fixed_eur_day * Decimal(sub.days)
        else:
            assert tariff.fixed_eur_month is not None
            raw_fixed = (
                tariff.fixed_eur_month
                * Decimal("12")
                * Decimal(sub.days)
                / Decimal(sub.days_in_year)
            )
        sub_fixed = round_eur(raw_fixed)

        # 2. Término variable
        sub_var = round_eur(sub_kwh * tariff.variable_eur_kwh)

        # 3. Impuesto Especial sobre Hidrocarburos (IEH)
        sub_ieh = round_eur(sub_kwh * sub.rules.ieh_eur_kwh)

        # 4. Alquiler de contador regulado
        if meter_rental_eur is not None:
            raw_rental = meter_rental_eur * Decimal(sub.days) / Decimal(total_days)
        else:
            raw_rental = Decimal(sub.days) * sub.rules.meter_rental_eur_day
        sub_rental = round_eur(raw_rental)

        # 5. IVA / IGIC / IPSI sobre base (fijo + variable + IEH) y alquiler
        rental_tax_rate = (
            sub.rules.meter_rental_tax_rate
            if sub.rules.meter_rental_tax_rate is not None
            else sub.rules.vat_rate
        )
        sub_vat = round_eur(
            (sub_fixed + sub_var + sub_ieh) * sub.rules.vat_rate + sub_rental * rental_tax_rate
        )
        sub_total = sub_fixed + sub_var + sub_ieh + sub_rental + sub_vat

        breakdowns.append(
            GasSubperiodBreakdown(
                start_date=sub.start_date,
                end_date=sub.end_date,
                days=sub.days,
                days_in_year=sub.days_in_year,
                kwh=sub_kwh,
                fixed_eur=sub_fixed,
                variable_eur=sub_var,
                ieh_eur=sub_ieh,
                meter_rental_eur=sub_rental,
                vat_rate=sub.rules.vat_rate,
                meter_rental_tax_rate=rental_tax_rate,
                vat_eur=sub_vat,
                subtotal_eur=sub_total,
            )
        )

        kwh_acc += sub_kwh
        fixed_acc += sub_fixed
        variable_acc += sub_var
        ieh_acc += sub_ieh
        rental_acc += sub_rental
        vat_acc += sub_vat
        total_acc += sub_total

    annualized = round_eur(total_acc * _DAYS_365 / Decimal(total_days))

    return GasBillSimulationResult(
        tariff_id=tariff.offer_id,
        marketer=tariff.marketer,
        tariff_name=tariff.tariff_name,
        tariff_type=tariff.tariff_type,
        toll=tariff.toll,
        start_date=start_date,
        end_date=end_date,
        billing_days=total_days,
        territory=territory,
        total_kwh=consumption_kwh.quantize(_CENT, rounding=ROUND_HALF_UP),
        fixed_eur=fixed_acc,
        variable_eur=variable_acc,
        ieh_eur=ieh_acc,
        meter_rental_eur=rental_acc,
        vat_eur=vat_acc,
        total_eur=total_acc,
        annualized_eur=annualized,
        permanence_months=tariff.permanence_months,
        subperiods=breakdowns,
        warnings=warnings,
    )


def compare_gas_tariffs(
    *,
    consumption: GasConsumptionInput,
    tariffs: Sequence[GasTariff],
    input_mode: Literal["demo", "kwh", "m3", "qr", "pdf_ai"],
    source: str,
    catalog_source: GasCatalogSource = "curated_fallback",
    catalog_updated_at: datetime | None = None,
    cups_masked: str | None = None,
    baseline_tariff: GasTariff | None = None,
    degraded_mode: bool = False,
    data_freshness: datetime | None = None,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> tuple[GasSimulationOutput, dict[str, GasBillSimulationResult]]:
    """Compara el consumo de gas contra TUR y ofertas de mercado libre del peaje activo."""
    territory = territory_from_postal_code(consumption.postal_code)
    total_kwh = consumption.resolved_kwh
    billing_days = (consumption.end_date - consumption.start_date).days + 1
    annualized_kwh = (total_kwh * _DAYS_365 / Decimal(billing_days)).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )

    inferred_toll, high_vol_warning = infer_gas_toll(annualized_kwh)
    active_toll = consumption.current_toll or inferred_toll
    toll_mismatch = (
        consumption.current_toll is not None and consumption.current_toll != inferred_toll
    )

    warnings: list[str] = list(extra_warnings)
    assumptions: list[str] = list(extra_assumptions)

    if high_vol_warning:
        warnings.append(high_vol_warning)
    if toll_mismatch:
        warnings.append(
            f"Posible peaje RL mal asignado: tu consumo anual proyectado (~{annualized_kwh:.0f} "
            f"kWh/año) corresponde a {inferred_toll}, pero el peaje indicado es {active_toll}."
        )
    if consumption.consumption_m3 is not None:
        assumptions.append(
            f"Conversión de volumen aplicada: {consumption.consumption_m3} m3 x "
            f"{consumption.pcs_kwh_per_m3} kWh/m3 = {total_kwh:.2f} kWh."
        )

    toll_tariffs = [t for t in tariffs if t.toll == active_toll]
    if not toll_tariffs:
        raise GasError(f"No hay tarifas configuradas para el peaje {active_toll}.")

    simulations_by_offer: dict[str, GasBillSimulationResult] = {}
    for tariff in toll_tariffs:
        sim = simulate_gas_bill(
            tariff=tariff,
            start_date=consumption.start_date,
            end_date=consumption.end_date,
            consumption_kwh=total_kwh,
            territory=territory,
            meter_rental_eur=consumption.meter_rental_eur,
        )
        simulations_by_offer[tariff.offer_id] = sim
        warnings.extend(sim.warnings)

    if consumption.current_bill_eur is not None:
        baseline_total = round_eur(consumption.current_bill_eur)
        baseline_annualized = round_eur(baseline_total * _DAYS_365 / Decimal(billing_days))
        if input_mode == "qr":
            assumptions.append(
                f"Importe base actual tomado directamente del QR CNMC: {baseline_total:.2f} EUR."
            )
        else:
            assumptions.append(
                f"Importe base actual tomado del usuario (--importe-actual): "
                f"{baseline_total:.2f} EUR."
            )
    elif baseline_tariff is not None:
        baseline_sim = simulate_gas_bill(
            tariff=baseline_tariff,
            start_date=consumption.start_date,
            end_date=consumption.end_date,
            consumption_kwh=total_kwh,
            territory=territory,
            meter_rental_eur=consumption.meter_rental_eur,
        )
        simulations_by_offer[baseline_tariff.offer_id] = baseline_sim
        baseline_total = baseline_sim.total_eur
        baseline_annualized = baseline_sim.annualized_eur
        assumptions.append(
            f"Referencia base simulada con tarifa actual '{baseline_tariff.marketer} - "
            f"{baseline_tariff.tariff_name}'."
        )
    else:
        # Sin importe actual ni tarifa previa: usar mediana de mercado libre (>=3 ofertas)
        # para evitar que outliers extremos distorsionen el ahorro estimado.
        free_market_sims = [
            s for s in simulations_by_offer.values() if s.tariff_type == "FREE_MARKET"
        ]
        if len(free_market_sims) >= 3:
            sorted_free = sorted(free_market_sims, key=lambda item: item.total_eur)
            ref_sim = sorted_free[len(sorted_free) // 2]
            ref_desc = (
                "Sin importe actual (--importe-actual); referencia base tomada de la mediana de "
                f"mercado libre '{ref_sim.marketer} - {ref_sim.tariff_name}'."
            )
        else:
            ref_sim = (
                max(free_market_sims, key=lambda item: item.total_eur)
                if free_market_sims
                else max(simulations_by_offer.values(), key=lambda item: item.total_eur)
            )
            ref_desc = (
                "Sin importe actual (--importe-actual); referencia base tomada de tarifa de "
                f"mercado libre '{ref_sim.marketer} - {ref_sim.tariff_name}'."
            )
        baseline_total = ref_sim.total_eur
        baseline_annualized = ref_sim.annualized_eur
        assumptions.append(ref_desc)

    ordered = sorted(
        (simulations_by_offer[t.offer_id] for t in toll_tariffs),
        key=lambda item: (item.annualized_eur, item.tariff_id),
    )

    comparisons: list[GasTariffComparisonItem] = []
    for idx, sim in enumerate(ordered, start=1):
        comparisons.append(
            GasTariffComparisonItem(
                rank=idx,
                offer_id=sim.tariff_id,
                marketer=sim.marketer,
                tariff_name=sim.tariff_name,
                tariff_type=sim.tariff_type,
                toll=sim.toll,
                simulated_total_eur=sim.total_eur,
                annualized_eur=sim.annualized_eur,
                savings_period_eur=round_eur(baseline_total - sim.total_eur),
                savings_annual_eur=round_eur(baseline_annualized - sim.annualized_eur),
                permanence_months=sim.permanence_months,
            )
        )

    best_offer = comparisons[0] if comparisons else None
    tur_offer = next((c for c in comparisons if c.tariff_type == "TUR"), None)
    best_sim = simulations_by_offer.get(best_offer.offer_id) if best_offer is not None else None

    is_annual_projection = billing_days < 360
    projection_note = (
        f"Proyección anual estimada linealmente desde un periodo de {billing_days} días."
        if is_annual_projection
        else None
    )

    output = GasSimulationOutput(
        input_mode=input_mode,
        source=source,
        catalog_source=catalog_source,
        catalog_updated_at=catalog_updated_at,
        degraded_mode=degraded_mode,
        data_freshness=data_freshness,
        cups_masked=cups_masked,
        territory=territory,
        start_date=consumption.start_date,
        end_date=consumption.end_date,
        billing_days=billing_days,
        total_kwh=total_kwh,
        annualized_kwh=annualized_kwh,
        current_toll=active_toll,
        inferred_toll=inferred_toll,
        toll_mismatch=toll_mismatch,
        is_annual_projection=is_annual_projection,
        projection_note=projection_note,
        baseline_total_eur=baseline_total,
        baseline_annualized_eur=baseline_annualized,
        best_offer=best_offer,
        tur_offer=tur_offer,
        comparisons=comparisons,
        best_simulation=best_sim,
        assumptions=list(dict.fromkeys(assumptions)),
        warnings=list(dict.fromkeys(warnings)),
    )
    return output, simulations_by_offer
