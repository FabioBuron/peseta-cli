"""Orquestación de simulación de Gas Natural (RL.1/RL.2/RL.3, TUR BOE e IEH)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from peseta_core.data import load_curated_gas_catalog, load_demo_profile
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.gas import (
    DEFAULT_PCS_KWH_PER_M3,
    GasBillSimulationResult,
    GasConsumptionInput,
    GasError,
    GasSimulationOutput,
    GasTariff,
    compare_gas_tariffs,
    normalize_gas_toll,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import normalize_profile_territory, profile_territory_to_postal_code

if TYPE_CHECKING:
    from peseta_cli.storage.db import LocalDatabase


class GasSimulationBundle(BaseModel):
    """Paquete completo de simulación de gas natural con desgloses por oferta."""

    output: GasSimulationOutput
    simulations_by_offer: dict[str, GasBillSimulationResult]
    scenario_label: str


def _run_demo_gas_simulation() -> GasSimulationBundle:
    """Ejecuta la simulación completa de Gas Natural 100% offline sobre demo.json."""
    demo = load_demo_profile()
    scenario = demo.gas_demo
    if scenario is None:
        raise GasError("demo.json no contiene el bloque gas_demo.")

    catalog = load_curated_gas_catalog()
    consumption = GasConsumptionInput(
        start_date=scenario.start_date,
        end_date=scenario.end_date,
        consumption_kwh=scenario.consumption_kwh,
        consumption_m3=scenario.consumption_m3,
        pcs_kwh_per_m3=scenario.pcs_kwh_per_m3,
        current_toll=scenario.current_toll,
        postal_code=scenario.postal_code,
    )
    assumptions = [
        f"Modo --demo 100% offline sobre escenario '{scenario.scenario_name}'.",
        f"Catálogo curado de gas '{catalog.source}' ({catalog.boe_quarter}).",
        "Orden legal: término fijo + variable + IEH (0,00234 €/kWh) + contador + IVA.",
    ]
    output, sims_by_offer = compare_gas_tariffs(
        consumption=consumption,
        tariffs=catalog.tariffs,
        baseline_tariff=scenario.current_tariff,
        input_mode="demo",
        source=f"demo.json + {catalog.source}:{catalog.version}",
        degraded_mode=False,
        data_freshness=datetime(
            catalog.updated_at.year,
            catalog.updated_at.month,
            catalog.updated_at.day,
            tzinfo=UTC,
        ),
        extra_assumptions=assumptions,
    )
    assert_no_pii(output.model_dump_json(), context="gas --demo output")
    return GasSimulationBundle(
        output=output,
        simulations_by_offer=sims_by_offer,
        scenario_label=scenario.scenario_name,
    )


def _resolve_period(
    *,
    days: int,
    start_date: date | None,
    end_date: date | None,
) -> tuple[date, date]:
    if days < 1:
        raise GasError("El número de días del periodo (--days) debe ser mayor o igual que 1.")
    if start_date is not None and end_date is not None:
        return start_date, end_date
    if start_date is not None:
        return start_date, start_date + timedelta(days=days - 1)
    resolved_end = end_date if end_date is not None else datetime.now(MADRID_TZ).date()
    return resolved_end - timedelta(days=days - 1), resolved_end


def run_gas_simulation(
    *,
    demo: bool = False,
    kwh: Decimal | None = None,
    m3: Decimal | None = None,
    pcs: Decimal = DEFAULT_PCS_KWH_PER_M3,
    days: int = 60,
    start_date: date | None = None,
    end_date: date | None = None,
    toll: str | None = None,
    current_eur: Decimal | None = None,
    postal_code: str | None = None,
    territorio: str | None = None,
    baseline_tariff: GasTariff | None = None,
    db: LocalDatabase | None = None,
) -> GasSimulationBundle:
    """Ejecuta la simulación determinista de Gas Natural (RL.1/RL.2/RL.3, TUR y libre)."""
    if demo:
        return _run_demo_gas_simulation()

    if kwh is None and m3 is None:
        raise GasError("Debes indicar --demo, --kwh o --m3 para simular Gas Natural.")

    from peseta_cli.services.profile import load_profile_readonly

    profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    extra_assumptions: list[str] = []
    if postal_code is not None:
        resolved_cp = postal_code
    elif territorio is not None:
        resolved_cp = profile_territory_to_postal_code(normalize_profile_territory(territorio))
    else:
        resolved_cp = profile_territory_to_postal_code(profile_snap.profile.territorio)
        if profile_snap.sources["territorio"] == "perfil":
            extra_assumptions.append(
                f"Territorio '{profile_snap.profile.territorio}' aplicado desde peseta perfil."
            )

    resolved_start, resolved_end = _resolve_period(
        days=days,
        start_date=start_date,
        end_date=end_date,
    )
    normalized_toll = normalize_gas_toll(toll) if toll is not None else None
    input_mode: Literal["demo", "kwh", "m3"] = "kwh" if kwh is not None else "m3"

    consumption = GasConsumptionInput(
        start_date=resolved_start,
        end_date=resolved_end,
        consumption_kwh=kwh,
        consumption_m3=m3,
        pcs_kwh_per_m3=pcs,
        current_toll=normalized_toll,
        current_bill_eur=current_eur,
        postal_code=resolved_cp,
    )
    catalog = load_curated_gas_catalog()
    assumptions = [
        f"Catálogo curado TUR BOE + mercado libre '{catalog.source}' ({catalog.boe_quarter}).",
        "Orden legal: término fijo + variable + IEH (0,00234 €/kWh Península/Bal.) + contador.",
        *extra_assumptions,
    ]
    output, sims_by_offer = compare_gas_tariffs(
        consumption=consumption,
        tariffs=catalog.tariffs,
        baseline_tariff=baseline_tariff,
        input_mode=input_mode,
        source=f"{catalog.source}:{catalog.version}",
        degraded_mode=False,
        data_freshness=datetime(
            catalog.updated_at.year,
            catalog.updated_at.month,
            catalog.updated_at.day,
            tzinfo=UTC,
        ),
        extra_assumptions=assumptions,
    )
    assert_no_pii(output.model_dump_json(), context="gas simulation output")
    return GasSimulationBundle(
        output=output,
        simulations_by_offer=sims_by_offer,
        scenario_label=f"Suministro Gas Natural ({output.current_toll} · CP {resolved_cp})",
    )
