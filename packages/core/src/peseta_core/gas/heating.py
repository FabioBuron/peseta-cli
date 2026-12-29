"""Comparador determinista de coste anual y amortización de calefacción en España (Decimal)."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.electricity.errors import ElectricityError
from peseta_core.electricity.simulator import (
    CatalogSource,
    ElectricityTariff,
    simulate_bill,
)
from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.fiscal.rules import (
    Territory,
    get_fiscal_ruleset,
    round_eur,
    territory_from_postal_code,
)
from peseta_core.gas.models import (
    GasCatalogSource,
    GasError,
    GasTariff,
    infer_gas_toll,
)
from peseta_core.gas.simulator import simulate_gas_bill

ClimateZone = Literal["A", "B", "C", "D", "E"]
InsulationLevel = Literal["malo", "medio", "bueno"]
HeatingSystemId = Literal["gas", "aerotermia", "aire_aire", "electrico", "gasoleo"]
HeatingDemandSource = Literal["explicit_kwh", "estimated_cte"]

_DECIMAL_ZERO = Decimal("0")
_DECIMAL_ONE = Decimal("1")
_FOUR_DP = Decimal("0.0001")
_TWO_DP = Decimal("0.01")

CTE_HEATING_INTENSITY_KWH_M2_YEAR: dict[ClimateZone, dict[InsulationLevel, Decimal]] = {
    "A": {"malo": Decimal("45"), "medio": Decimal("28"), "bueno": Decimal("15")},
    "B": {"malo": Decimal("65"), "medio": Decimal("42"), "bueno": Decimal("22")},
    "C": {"malo": Decimal("90"), "medio": Decimal("60"), "bueno": Decimal("32")},
    "D": {"malo": Decimal("120"), "medio": Decimal("82"), "bueno": Decimal("45")},
    "E": {"malo": Decimal("155"), "medio": Decimal("108"), "bueno": Decimal("60")},
}

DEFAULT_SCOP_BY_ZONE: dict[ClimateZone, Decimal] = {
    "A": Decimal("4.00"),
    "B": Decimal("3.80"),
    "C": Decimal("3.60"),
    "D": Decimal("3.30"),
    "E": Decimal("3.00"),
}

DEFAULT_AIR_TO_AIR_SCOP_BY_ZONE: dict[ClimateZone, Decimal] = {
    "A": Decimal("4.30"),
    "B": Decimal("4.10"),
    "C": Decimal("3.90"),
    "D": Decimal("3.55"),
    "E": Decimal("3.20"),
}

DEFAULT_GAS_EFFICIENCY = Decimal("0.92")
DEFAULT_OIL_EFFICIENCY = Decimal("0.85")
HEATING_OIL_PCI_KWH_PER_LITER = Decimal("10.00")
DEFAULT_HEATING_OIL_EUR_LITER = Decimal("1.15")

_SYSTEM_NAMES: dict[HeatingSystemId, str] = {
    "gas": "Caldera de gas natural",
    "aerotermia": "Aerotermia / bomba de calor",
    "aire_aire": "Bomba de calor aire-aire (splits)",
    "electrico": "Radiadores eléctricos",
    "gasoleo": "Caldera de gasóleo C",
}

_PVPC_HEATING_TARIFF = ElectricityTariff(
    offer_id="pvpc-20td-heating",
    marketer="COR Referencia (PVPC)",
    tariff_name="PVPC 2.0TD (media periodo)",
    mode="pvpc",
    power_p1_eur_kw_year=Decimal("26.90"),
    power_p2_eur_kw_year=Decimal("0.80"),
)


class HeatingError(GasError):
    """Error tipado de dominio para la comparativa de sistemas de calefacción."""


def _fold_ascii(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw.strip().lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_climate_zone(raw: str) -> ClimateZone:
    """Normaliza la zona climática invernal CTE (A, B, C, D o E)."""
    cleaned = _fold_ascii(raw).upper()
    if cleaned in {"A", "B", "C", "D", "E"}:
        return cleaned  # type: ignore[return-value]
    raise HeatingError(
        f"Zona climática CTE no válida: {raw!r}. Valores permitidos: A, B, C, D o E."
    )


def normalize_insulation_level(raw: str) -> InsulationLevel:
    """Normaliza el nivel de aislamiento de la vivienda (malo, medio o bueno)."""
    cleaned = _fold_ascii(raw)
    mapping: dict[str, InsulationLevel] = {
        "malo": "malo",
        "bajo": "malo",
        "pobre": "malo",
        "antiguo": "malo",
        "low": "malo",
        "poor": "malo",
        "bad": "malo",
        "medio": "medio",
        "normal": "medio",
        "estandar": "medio",
        "medium": "medio",
        "average": "medio",
        "standard": "medio",
        "bueno": "bueno",
        "alto": "bueno",
        "eficiente": "bueno",
        "good": "bueno",
        "high": "bueno",
        "efficient": "bueno",
    }
    if cleaned in mapping:
        return mapping[cleaned]
    raise HeatingError(
        f"Nivel de aislamiento no válido: {raw!r}. Valores permitidos: malo, medio o bueno."
    )


def normalize_heating_system(raw: str) -> HeatingSystemId:
    """Normaliza identificadores habituales de sistemas de calefacción."""
    cleaned = _fold_ascii(raw).replace("-", "_").replace(" ", "_")
    mapping: dict[str, HeatingSystemId] = {
        "gas": "gas",
        "gas_natural": "gas",
        "natural_gas": "gas",
        "caldera_gas": "gas",
        "tur": "gas",
        "aerotermia": "aerotermia",
        "aerothermal": "aerotermia",
        "air_to_water": "aerotermia",
        "bomba_calor": "aerotermia",
        "bomba_de_calor": "aerotermia",
        "heat_pump": "aerotermia",
        "aire_aire": "aire_aire",
        "aire_a_aire": "aire_aire",
        "splits": "aire_aire",
        "split": "aire_aire",
        "splits_inverter": "aire_aire",
        "bomba_aire_aire": "aire_aire",
        "bomba_de_calor_aire_aire": "aire_aire",
        "air_to_air": "aire_aire",
        "ac": "aire_aire",
        "aire_acondicionado": "aire_aire",
        "electrico": "electrico",
        "electrica": "electrico",
        "electric": "electrico",
        "radiadores": "electrico",
        "radiators": "electrico",
        "radiador": "electrico",
        "acumuladores": "electrico",
        "gasoleo": "gasoleo",
        "gasoleo_c": "gasoleo",
        "gasoil": "gasoleo",
        "heating_oil": "gasoleo",
        "oil": "gasoleo",
        "diesel": "gasoleo",
        "fuel_oil": "gasoleo",
        "caldera_gasoleo": "gasoleo",
    }
    if cleaned in mapping:
        return mapping[cleaned]
    raise HeatingError(
        f"Sistema de calefacción no válido: {raw!r}. "
        "Valores permitidos: gas, aerotermia, aire_aire, electrico o gasoleo."
    )


def estimate_cte_thermal_demand_kwh(
    surface_m2: Decimal,
    climate_zone: ClimateZone,
    insulation: InsulationLevel,
) -> Decimal:
    """Estima la demanda térmica anual orientativa (kWh/año) según zona CTE y aislamiento."""
    if surface_m2 <= _DECIMAL_ZERO:
        raise HeatingError("La superficie (--m2) debe ser mayor que 0.")
    intensity = CTE_HEATING_INTENSITY_KWH_M2_YEAR[climate_zone][insulation]
    return (surface_m2 * intensity).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


class HeatingSystemCostBreakdown(BaseModel):
    """Desglose anual de energía, fijo, impuestos y amortización de un sistema térmico."""

    rank: int
    system_id: HeatingSystemId
    system_name: str
    efficiency_or_cop: Decimal
    final_energy_kwh: Decimal
    liters_per_year: Decimal | None = None
    tariff_label: str
    energy_annual_eur: Decimal
    fixed_annual_eur: Decimal
    taxes_annual_eur: Decimal
    total_annual_eur: Decimal
    cost_per_kwh_thermal_eur: Decimal
    annual_savings_vs_current_eur: Decimal | None = None
    payback_years: Decimal | None = None


class HeatingPaybackSummary(BaseModel):
    """Resumen de ahorro anual neto y amortización frente al sistema actual."""

    current_system: HeatingSystemId
    recommended_system: HeatingSystemId
    current_annual_eur: Decimal
    recommended_annual_eur: Decimal
    annual_savings_eur: Decimal
    switch_cost_eur: Decimal | None = None
    payback_years: Decimal | None = None
    verdict: str


class HeatingComparisonOutput(BaseModel):
    """Contrato validado de salida CLI --json y MCP para peseta gas calefaccion."""

    schema_version: str = "1.0"
    input_mode: Literal["demo", "explicit_kwh", "estimated_cte"]
    source: str
    gas_catalog_source: GasCatalogSource = "curated_fallback"
    electricity_catalog_source: CatalogSource = "curated_fallback"
    data_freshness: datetime | None = None
    degraded_mode: bool = False
    territory: Territory
    postal_code: str
    climate_zone: ClimateZone
    insulation: InsulationLevel | None = None
    surface_m2: Decimal | None = None
    thermal_demand_kwh: Decimal
    demand_source: HeatingDemandSource
    inferred_gas_toll: GasToll
    electric_offpeak_storage: bool = False
    cheapest_system: HeatingSystemCostBreakdown
    systems: list[HeatingSystemCostBreakdown]
    payback: HeatingPaybackSummary | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _split_taxes_exact(
    *,
    energy: Decimal,
    fixed: Decimal,
    taxes: Decimal,
    total: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Asegura energy + fixed + taxes == total ajustando posibles 0,01 EUR de redondeo."""
    e = round_eur(energy)
    f = round_eur(fixed)
    tot = round_eur(total)
    tx = round_eur(tot - e - f)
    if tx < _DECIMAL_ZERO:
        tx = round_eur(taxes)
    return e, f, tx, tot


def _pick_best_electricity_cost(
    *,
    system_id: HeatingSystemId,
    system_name: str,
    efficiency: Decimal,
    thermal_demand_kwh: Decimal,
    final_kwh: Decimal,
    split_p1_p2_p3: tuple[Decimal, Decimal, Decimal],
    add_p1_kw: Decimal,
    add_p2_kw: Decimal,
    tariffs: Sequence[ElectricityTariff],
    start_date: date,
    end_date: date,
    territory: Territory,
    pvpc_period_means: tuple[Decimal, Decimal, Decimal] | None,
) -> tuple[HeatingSystemCostBreakdown | None, list[str]]:
    p1_kwh = (final_kwh * split_p1_p2_p3[0]).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    p2_kwh = (final_kwh * split_p1_p2_p3[1]).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    p3_kwh = (final_kwh - p1_kwh - p2_kwh).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

    candidates: list[ElectricityTariff] = [t for t in tariffs if t.mode != "pvpc"]
    if pvpc_period_means is not None:
        candidates.append(
            _PVPC_HEATING_TARIFF.model_copy(
                update={
                    "energy_p1_eur_kwh": pvpc_period_means[0],
                    "energy_p2_eur_kwh": pvpc_period_means[1],
                    "energy_p3_eur_kwh": pvpc_period_means[2],
                }
            )
        )

    best_tuple: tuple[Decimal, str, HeatingSystemCostBreakdown] | None = None
    skipped = 0
    for tariff in candidates:
        if tariff.mode == "indexed" and (
            tariff.energy_p1_eur_kwh == _DECIMAL_ZERO
            and tariff.energy_p2_eur_kwh == _DECIMAL_ZERO
            and tariff.energy_p3_eur_kwh == _DECIMAL_ZERO
        ):
            skipped += 1
            continue
        try:
            sim = simulate_bill(
                tariff=tariff,
                start_date=start_date,
                end_date=end_date,
                contracted_power_p1_kw=add_p1_kw,
                contracted_power_p2_kw=add_p2_kw,
                territory=territory,
                consumption_p1_kwh=p1_kwh,
                consumption_p2_kwh=p2_kwh,
                consumption_p3_kwh=p3_kwh,
                meter_rental_eur=_DECIMAL_ZERO,
                include_bono_social_financing=False,
            )
        except ElectricityError:
            skipped += 1
            continue

        e, f, tx, tot = _split_taxes_exact(
            energy=sim.energy_eur,
            fixed=sim.power_eur,
            taxes=sim.iee_eur + sim.vat_eur,
            total=sim.total_eur,
        )
        cost_per_th = (tot / thermal_demand_kwh).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
        row = HeatingSystemCostBreakdown(
            rank=1,
            system_id=system_id,
            system_name=system_name,
            efficiency_or_cop=efficiency.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
            final_energy_kwh=final_kwh.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
            tariff_label=f"{tariff.marketer} — {tariff.tariff_name}",
            energy_annual_eur=e,
            fixed_annual_eur=f,
            taxes_annual_eur=tx,
            total_annual_eur=tot,
            cost_per_kwh_thermal_eur=cost_per_th,
        )
        key = (tot, tariff.offer_id)
        if best_tuple is None or key < (best_tuple[0], best_tuple[1]):
            best_tuple = (tot, tariff.offer_id, row)

    warns: list[str] = []
    if skipped > 0 and best_tuple is None:
        warns.append(f"No se pudieron simular tarifas eléctricas para {system_name}.")
    return (best_tuple[2] if best_tuple is not None else None), warns


def compare_heating_systems(
    *,
    gas_tariffs: Sequence[GasTariff],
    electricity_tariffs: Sequence[ElectricityTariff],
    thermal_demand_kwh: Decimal | None = None,
    surface_m2: Decimal | None = None,
    climate_zone: str | ClimateZone = "D",
    insulation: str | InsulationLevel = "medio",
    postal_code: str = "28013",
    current_system: str | HeatingSystemId | None = None,
    switch_cost_eur: Decimal | None = None,
    gas_efficiency: Decimal = DEFAULT_GAS_EFFICIENCY,
    scop: Decimal | None = None,
    scop_aire_aire: Decimal | None = None,
    oil_efficiency: Decimal = DEFAULT_OIL_EFFICIENCY,
    heating_oil_price_eur_l: Decimal | None = None,
    electric_offpeak_storage: bool = False,
    pvpc_period_means: tuple[Decimal, Decimal, Decimal] | None = None,
    reference_date: date | None = None,
    input_mode: Literal["demo", "explicit_kwh", "estimated_cte"] | None = None,
    source: str = "curated",
    gas_catalog_source: GasCatalogSource = "curated_fallback",
    electricity_catalog_source: CatalogSource = "curated_fallback",
    data_freshness: datetime | None = None,
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> HeatingComparisonOutput:
    """Compara coste anual y payback entre gas, aerotermia, aire-aire, eléctrico y gasóleo C."""
    zone = normalize_climate_zone(climate_zone)
    ins_level = normalize_insulation_level(insulation)
    norm_current = normalize_heating_system(current_system) if current_system is not None else None

    _max_dec = Decimal("10000000")
    for _lbl, _val in (
        ("--demanda-kwh-termicos", thermal_demand_kwh),
        ("--m2", surface_m2),
        ("--coste-cambio-eur", switch_cost_eur),
        ("--rendimiento-gas", gas_efficiency),
        ("--rendimiento-gasoleo", oil_efficiency),
        ("--scop", scop),
        ("--scop-aire-aire", scop_aire_aire),
        ("--precio-gasoleo-c", heating_oil_price_eur_l),
    ):
        if _val is not None and (not _val.is_finite() or abs(_val) > _max_dec):
            raise HeatingError(f"Valor numérico fuera de rango para {_lbl}.")

    if thermal_demand_kwh is None and surface_m2 is None:
        raise HeatingError(
            "Debes indicar la demanda térmica anual (--demanda-kwh-termicos) "
            "o la superficie (--m2)."
        )
    if thermal_demand_kwh is not None and thermal_demand_kwh <= _DECIMAL_ZERO:
        raise HeatingError("La demanda térmica anual (--demanda-kwh-termicos) debe ser > 0.")
    if surface_m2 is not None and surface_m2 <= _DECIMAL_ZERO:
        raise HeatingError("La superficie (--m2) debe ser mayor que 0.")
    if gas_efficiency <= _DECIMAL_ZERO or gas_efficiency > Decimal("1.15"):
        raise HeatingError("El rendimiento de caldera de gas debe estar entre 0 y 1,15.")
    if oil_efficiency <= _DECIMAL_ZERO or oil_efficiency > Decimal("1.05"):
        raise HeatingError("El rendimiento de caldera de gasóleo debe estar entre 0 y 1,05.")
    if switch_cost_eur is not None and switch_cost_eur < _DECIMAL_ZERO:
        raise HeatingError("El coste de cambio (--coste-cambio-eur) no puede ser negativo.")

    resolved_scop = scop if scop is not None else DEFAULT_SCOP_BY_ZONE[zone]
    if resolved_scop <= _DECIMAL_ZERO or resolved_scop > Decimal("7.0"):
        raise HeatingError("El SCOP de aerotermia debe estar entre 0 y 7,0.")

    resolved_a2a_scop = (
        scop_aire_aire if scop_aire_aire is not None else DEFAULT_AIR_TO_AIR_SCOP_BY_ZONE[zone]
    )
    if resolved_a2a_scop <= _DECIMAL_ZERO or resolved_a2a_scop > Decimal("7.0"):
        raise HeatingError("El SCOP de bomba aire-aire debe estar entre 0 y 7,0.")

    using_default_oil = heating_oil_price_eur_l is None
    oil_price = (
        heating_oil_price_eur_l
        if heating_oil_price_eur_l is not None
        else DEFAULT_HEATING_OIL_EUR_LITER
    )
    if oil_price <= _DECIMAL_ZERO:
        raise HeatingError("El precio del gasóleo C (--precio-gasoleo-c) debe ser > 0 €/L.")

    territory = territory_from_postal_code(postal_code)
    ref_day = reference_date or date(2026, 1, 1)
    start_date = date(ref_day.year, 1, 1)
    end_date = date(ref_day.year, 12, 31)

    assumptions: list[str] = [*extra_assumptions]
    warnings: list[str] = [*extra_warnings]
    if territory in ("CANARIAS", "CEUTA", "MELILLA"):
        warnings.append(
            "El gas natural canalizado (TUR) no está extendido de forma generalizada en "
            "Canarias, Ceuta o Melilla; la fila de gas se muestra solo como referencia teórica."
        )

    if thermal_demand_kwh is not None:
        demand_kwh = thermal_demand_kwh.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        demand_source: HeatingDemandSource = "explicit_kwh"
        resolved_mode: Literal["demo", "explicit_kwh", "estimated_cte"] = (
            input_mode or "explicit_kwh"
        )
        eff_insulation: InsulationLevel | None = None
        assumptions.append(f"Demanda térmica útil anual indicada: {demand_kwh:.2f} kWh/año.")
    else:
        assert surface_m2 is not None
        demand_kwh = estimate_cte_thermal_demand_kwh(surface_m2, zone, ins_level)
        demand_source = "estimated_cte"
        resolved_mode = input_mode or "estimated_cte"
        eff_insulation = ins_level
        intensity = CTE_HEATING_INTENSITY_KWH_M2_YEAR[zone][ins_level]
        assumptions.append(
            f"Demanda estimada orientativamente según CTE zona {zone} y aislamiento "
            f"'{ins_level}': {surface_m2:.0f} m² x {intensity} kWh/m²·año = "
            f"{demand_kwh:.0f} kWh/año."
        )

    systems: list[HeatingSystemCostBreakdown] = []

    # 1. Gas natural (TUR BOE vs mercado libre sobre el peaje inferido)
    gas_final_kwh = (demand_kwh / gas_efficiency).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    inferred_toll, toll_warn = infer_gas_toll(gas_final_kwh)
    if toll_warn:
        warnings.append(toll_warn)
    toll_candidates = [t for t in gas_tariffs if t.toll == inferred_toll]
    if not toll_candidates:
        raise HeatingError(f"No hay tarifas de gas disponibles para el peaje {inferred_toll}.")

    best_gas: tuple[Decimal, str, HeatingSystemCostBreakdown] | None = None
    for g_tariff in toll_candidates:
        g_sim = simulate_gas_bill(
            tariff=g_tariff,
            start_date=start_date,
            end_date=end_date,
            consumption_kwh=gas_final_kwh,
            territory=territory,
        )
        e, f, tx, tot = _split_taxes_exact(
            energy=g_sim.variable_eur,
            fixed=g_sim.fixed_eur + g_sim.meter_rental_eur,
            taxes=g_sim.ieh_eur + g_sim.vat_eur,
            total=g_sim.total_eur,
        )
        label_prefix = "TUR" if g_tariff.tariff_type == "TUR" else g_tariff.marketer
        row = HeatingSystemCostBreakdown(
            rank=1,
            system_id="gas",
            system_name=_SYSTEM_NAMES["gas"],
            efficiency_or_cop=gas_efficiency.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
            final_energy_kwh=gas_final_kwh,
            tariff_label=f"{label_prefix} — {g_tariff.tariff_name} ({inferred_toll})",
            energy_annual_eur=e,
            fixed_annual_eur=f,
            taxes_annual_eur=tx,
            total_annual_eur=tot,
            cost_per_kwh_thermal_eur=(tot / demand_kwh).quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
        )
        key = (tot, g_tariff.offer_id)
        if best_gas is None or key < (best_gas[0], best_gas[1]):
            best_gas = (tot, g_tariff.offer_id, row)
    assert best_gas is not None
    systems.append(best_gas[2])

    # 2. Aerotermia / bomba de calor
    aero_final_kwh = (demand_kwh / resolved_scop).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    aero_row, aero_warns = _pick_best_electricity_cost(
        system_id="aerotermia",
        system_name=_SYSTEM_NAMES["aerotermia"],
        efficiency=resolved_scop,
        thermal_demand_kwh=demand_kwh,
        final_kwh=aero_final_kwh,
        split_p1_p2_p3=(Decimal("0.25"), Decimal("0.35"), Decimal("0.40")),
        add_p1_kw=Decimal("1.0"),
        add_p2_kw=Decimal("1.0"),
        tariffs=electricity_tariffs,
        start_date=start_date,
        end_date=end_date,
        territory=territory,
        pvpc_period_means=pvpc_period_means,
    )
    warnings.extend(aero_warns)
    if aero_row is None:
        raise HeatingError("No hay tarifas eléctricas simulables para aerotermia.")
    systems.append(aero_row)
    assumptions.append(
        f"Aerotermia: SCOP {resolved_scop:.2f} (zona {zone}), reparto horario 25/35/40% "
        "(P1/P2/P3) y +1,0 kW P1/P2 incremental sobre la potencia actual."
    )

    # 2b. Bomba de calor aire-aire (splits inverter)
    a2a_final_kwh = (demand_kwh / resolved_a2a_scop).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    a2a_row, a2a_warns = _pick_best_electricity_cost(
        system_id="aire_aire",
        system_name=_SYSTEM_NAMES["aire_aire"],
        efficiency=resolved_a2a_scop,
        thermal_demand_kwh=demand_kwh,
        final_kwh=a2a_final_kwh,
        split_p1_p2_p3=(Decimal("0.30"), Decimal("0.35"), Decimal("0.35")),
        add_p1_kw=Decimal("0.5"),
        add_p2_kw=Decimal("0.5"),
        tariffs=electricity_tariffs,
        start_date=start_date,
        end_date=end_date,
        territory=territory,
        pvpc_period_means=pvpc_period_means,
    )
    warnings.extend(a2a_warns)
    if a2a_row is None:
        raise HeatingError("No hay tarifas eléctricas simulables para bomba aire-aire.")
    systems.append(a2a_row)
    assumptions.append(
        f"Bomba aire-aire (splits inverter): SCOP {resolved_a2a_scop:.2f} (zona {zone}), "
        "reparto 30/35/35% (P1/P2/P3), +0,5 kW P1/P2 incremental; cubre calefacción y "
        "refrigeración (sin ACS, inversión muy inferior a aerotermia aire-agua)."
    )

    # 3. Radiadores eléctricos directos o acumuladores valle P3
    if electric_offpeak_storage:
        elec_name = "Acumuladores eléctricos (valle P3)"
        elec_split = (Decimal("0.05"), Decimal("0.10"), Decimal("0.85"))
        elec_p1, elec_p2 = Decimal("0.0"), Decimal("1.5")
        assumptions.append(
            "Eléctrico con acumuladores valle P3: reparto 5/10/85% (P1/P2/P3) "
            "y +0,0 kW P1 / +1,5 kW P2."
        )
    else:
        elec_name = _SYSTEM_NAMES["electrico"]
        elec_split = (Decimal("0.30"), Decimal("0.35"), Decimal("0.35"))
        elec_p1, elec_p2 = Decimal("1.5"), Decimal("1.5")
        assumptions.append(
            "Radiadores eléctricos directos (COP 1,00): reparto 30/35/35% (P1/P2/P3) "
            "y +1,5 kW P1/P2 incremental."
        )
    elec_row, elec_warns = _pick_best_electricity_cost(
        system_id="electrico",
        system_name=elec_name,
        efficiency=Decimal("1.00"),
        thermal_demand_kwh=demand_kwh,
        final_kwh=demand_kwh,
        split_p1_p2_p3=elec_split,
        add_p1_kw=elec_p1,
        add_p2_kw=elec_p2,
        tariffs=electricity_tariffs,
        start_date=start_date,
        end_date=end_date,
        territory=territory,
        pvpc_period_means=pvpc_period_means,
    )
    warnings.extend(elec_warns)
    if elec_row is None:
        raise HeatingError("No hay tarifas eléctricas simulables para calefacción eléctrica.")
    systems.append(elec_row)

    # 4. Caldera de gasóleo C
    oil_final_kwh = (demand_kwh / oil_efficiency).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    liters = (oil_final_kwh / HEATING_OIL_PCI_KWH_PER_LITER).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    oil_total = round_eur(liters * oil_price)
    elec_rules = get_fiscal_ruleset(ref_day, territory)
    oil_base = round_eur(oil_total / (_DECIMAL_ONE + elec_rules.vat_rate))
    oil_taxes = round_eur(oil_total - oil_base)
    oil_tag = "ref." if using_default_oil else "indicado"
    systems.append(
        HeatingSystemCostBreakdown(
            rank=1,
            system_id="gasoleo",
            system_name=_SYSTEM_NAMES["gasoleo"],
            efficiency_or_cop=oil_efficiency.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
            final_energy_kwh=oil_final_kwh,
            liters_per_year=liters,
            tariff_label=f"Gasóleo C ({oil_price:.2f} €/L {oil_tag})",
            energy_annual_eur=oil_base,
            fixed_annual_eur=Decimal("0.00"),
            taxes_annual_eur=oil_taxes,
            total_annual_eur=oil_total,
            cost_per_kwh_thermal_eur=(oil_total / demand_kwh).quantize(
                _FOUR_DP, rounding=ROUND_HALF_UP
            ),
        )
    )
    if using_default_oil:
        assumptions.append(
            f"Precio orientativo de gasóleo C: {oil_price:.2f} €/L (impuestos incluidos, "
            "PCI 10 kWh/L); usa --precio-gasoleo-c para tu presupuesto real."
        )
    else:
        assumptions.append(
            f"Gasóleo C calculado a {oil_price:.2f} €/L (impuestos incluidos, PCI 10 kWh/L)."
        )

    systems.sort(key=lambda item: (item.total_annual_eur, item.system_id))

    current_row = (
        next((item for item in systems if item.system_id == norm_current), None)
        if norm_current is not None
        else None
    )
    ranked: list[HeatingSystemCostBreakdown] = []
    for idx, item in enumerate(systems, start=1):
        savings_vs_cur: Decimal | None = None
        pb_years: Decimal | None = None
        if current_row is not None:
            savings_vs_cur = round_eur(current_row.total_annual_eur - item.total_annual_eur)
            if (
                switch_cost_eur is not None
                and item.system_id != current_row.system_id
                and savings_vs_cur > _DECIMAL_ZERO
            ):
                pb_years = (switch_cost_eur / savings_vs_cur).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                )
        ranked.append(
            item.model_copy(
                update={
                    "rank": idx,
                    "annual_savings_vs_current_eur": savings_vs_cur,
                    "payback_years": pb_years,
                }
            )
        )

    cheapest = ranked[0]
    payback_summary: HeatingPaybackSummary | None = None
    if current_row is not None:
        annual_sav = round_eur(current_row.total_annual_eur - cheapest.total_annual_eur)
        if cheapest.system_id == current_row.system_id:
            verdict = (
                f"Tu sistema actual ({current_row.system_name}) ya es la opción más económica "
                f"({current_row.total_annual_eur:.2f} EUR/año)."
            )
            pb_top: Decimal | None = None
        elif switch_cost_eur is not None and annual_sav > _DECIMAL_ZERO:
            pb_top = (switch_cost_eur / annual_sav).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
            verdict = (
                f"Cambiar a {cheapest.system_name} ahorra {annual_sav:.2f} EUR/año "
                f"y amortiza {switch_cost_eur:.2f} EUR en {pb_top:.1f} años."
            )
        else:
            pb_top = None
            verdict = (
                f"Cambiar a {cheapest.system_name} ahorraría {annual_sav:.2f} EUR/año "
                "(indica coste de instalación para estimar amortización)."
            )
        payback_summary = HeatingPaybackSummary(
            current_system=current_row.system_id,
            recommended_system=cheapest.system_id,
            current_annual_eur=current_row.total_annual_eur,
            recommended_annual_eur=cheapest.total_annual_eur,
            annual_savings_eur=annual_sav,
            switch_cost_eur=round_eur(switch_cost_eur) if switch_cost_eur is not None else None,
            payback_years=pb_top,
            verdict=verdict,
        )

    return HeatingComparisonOutput(
        input_mode=resolved_mode,
        source=source,
        gas_catalog_source=gas_catalog_source,
        electricity_catalog_source=electricity_catalog_source,
        data_freshness=data_freshness,
        degraded_mode=degraded_mode,
        territory=territory,
        postal_code=postal_code,
        climate_zone=zone,
        insulation=eff_insulation,
        surface_m2=surface_m2.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        if surface_m2 is not None
        else None,
        thermal_demand_kwh=demand_kwh,
        demand_source=demand_source,
        inferred_gas_toll=inferred_toll,
        electric_offpeak_storage=electric_offpeak_storage,
        cheapest_system=cheapest,
        systems=ranked,
        payback=payback_summary,
        assumptions=assumptions,
        warnings=warnings,
    )
