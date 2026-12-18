"""Orquestación de simulación de Gas Natural (RL.1/RL.2/RL.3, QR CNMC, TUR BOE e IEH)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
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
    parse_cnmc_gas_qr,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import normalize_profile_territory, profile_territory_to_postal_code

if TYPE_CHECKING:
    from peseta_cli.ai.privacy import LocalNerRedactor
    from peseta_cli.ai.providers import StructuredLlmClient
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.insurance import GasInvoicePdfExtracted


class GasSimulationBundle(BaseModel):
    """Paquete completo de simulación de gas natural con desgloses por oferta."""

    output: GasSimulationOutput
    simulations_by_offer: dict[str, GasBillSimulationResult]
    scenario_label: str


def _load_gas_qr_url(qr_input: str) -> str:
    """Acepta una URL directa del QR CNMC de gas o la ruta a un fichero .txt."""
    cleaned = qr_input.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    path = Path(cleaned)
    if not path.is_file():
        raise GasError(f"No se encontró el archivo QR CNMC de gas: {qr_input}")
    return path.read_text(encoding="utf-8").strip()


def _catalog_updated_at_dt(updated_at: date) -> datetime:
    return datetime(updated_at.year, updated_at.month, updated_at.day, tzinfo=UTC)


def _run_demo_gas_simulation() -> GasSimulationBundle:
    """Ejecuta la simulación completa de Gas Natural 100% offline sobre demo.json."""
    demo = load_demo_profile()
    scenario = demo.gas_demo
    if scenario is None:
        raise GasError("demo.json no contiene el bloque gas_demo.")

    catalog = load_curated_gas_catalog()
    updated_dt = _catalog_updated_at_dt(catalog.updated_at)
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
        catalog_source="demo",
        catalog_updated_at=updated_dt,
        degraded_mode=False,
        data_freshness=updated_dt,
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
    qr_input: str | None = None,
    pdf_invoice_path: Path | None = None,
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
    ai_provider: str | None = None,
    ai_model: str | None = None,
    db: LocalDatabase | None = None,
    llm_client: StructuredLlmClient | None = None,
    ner_redactor: LocalNerRedactor | None = None,
) -> GasSimulationBundle:
    """Ejecuta la simulación determinista de Gas Natural (QR CNMC, PDF, kWh, m3 o --demo)."""
    if demo:
        return _run_demo_gas_simulation()

    if qr_input is None and pdf_invoice_path is None and kwh is None and m3 is None:
        raise GasError(
            "Debes indicar una URL QR CNMC de gas, archivo .txt/.pdf, --kwh, --m3 o --demo."
        )

    from peseta_cli.services.profile import load_profile_readonly

    profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    extra_assumptions: list[str] = []
    extra_warnings: list[str] = []

    qr_invoice = parse_cnmc_gas_qr(_load_gas_qr_url(qr_input)) if qr_input is not None else None
    pdf_invoice: GasInvoicePdfExtracted | None = None
    pdf_ai_source: str | None = None

    if qr_invoice is None and pdf_invoice_path is not None:
        from peseta_cli.ai.extractors import extract_gas_invoice_from_pdf
        from peseta_cli.ai.providers import resolve_llm_client

        active_llm: StructuredLlmClient = llm_client or resolve_llm_client(
            provider=ai_provider,
            model=ai_model,
        )
        pdf_invoice, _, redaction_warnings = extract_gas_invoice_from_pdf(
            pdf_invoice_path,
            llm_client=active_llm,
            ner_redactor=ner_redactor,
        )
        pdf_ai_source = active_llm.provider_name
        extra_warnings.append(
            f"Factura de gas extraída desde PDF sin QR usando peseta[ai] ({pdf_ai_source}) "
            "con grounding verificado por página."
        )
        extra_warnings.extend(redaction_warnings)
        extra_warnings.extend(pdf_invoice.warnings)

    cups_masked: str | None = None
    meter_rental: Decimal | None = None

    if qr_invoice is not None:
        cups_masked = qr_invoice.cups_masked
        extra_warnings.extend(qr_invoice.warnings)
        if postal_code is not None:
            resolved_cp = postal_code
        elif territorio is not None:
            resolved_cp = profile_territory_to_postal_code(normalize_profile_territory(territorio))
        else:
            resolved_cp = qr_invoice.postal_code
        resolved_start = start_date or qr_invoice.start_date
        resolved_end = end_date or qr_invoice.end_date
        resolved_kwh: Decimal | None = kwh if kwh is not None else qr_invoice.consumption_kwh
        resolved_m3: Decimal | None = None if resolved_kwh is not None else m3
        resolved_toll = normalize_gas_toll(toll) if toll is not None else qr_invoice.declared_toll
        resolved_current_eur = (
            current_eur if current_eur is not None else qr_invoice.billed_total_eur
        )
        meter_rental = qr_invoice.meter_rental_eur
        input_mode: Literal["demo", "kwh", "m3", "qr", "pdf_ai"] = "qr"
        extra_assumptions.append(
            f"Datos extraídos del QR oficial CNMC de gas ({resolved_start.isoformat()} .. "
            f"{resolved_end.isoformat()}, suministro {cups_masked})."
        )
    elif pdf_invoice is not None:
        if postal_code is not None:
            resolved_cp = postal_code
        elif territorio is not None:
            resolved_cp = profile_territory_to_postal_code(normalize_profile_territory(territorio))
        elif pdf_invoice.postal_code is not None:
            resolved_cp = pdf_invoice.postal_code.value
        else:
            resolved_cp = profile_territory_to_postal_code(profile_snap.profile.territorio)
            if profile_snap.sources["territorio"] == "perfil":
                extra_assumptions.append(
                    f"Territorio '{profile_snap.profile.territorio}' aplicado desde peseta perfil."
                )
        resolved_start = start_date or pdf_invoice.start_date.value
        resolved_end = end_date or pdf_invoice.end_date.value
        resolved_kwh = kwh if kwh is not None else pdf_invoice.consumption_kwh.value
        resolved_m3 = None
        resolved_toll = normalize_gas_toll(toll) if toll is not None else pdf_invoice.declared_toll
        resolved_current_eur = (
            current_eur
            if current_eur is not None
            else (pdf_invoice.billed_total_eur.value if pdf_invoice.billed_total_eur else None)
        )
        meter_rental = (
            pdf_invoice.meter_rental_eur.value if pdf_invoice.meter_rental_eur is not None else None
        )
        input_mode = "pdf_ai"
    else:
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
        resolved_kwh = kwh
        resolved_m3 = m3
        resolved_toll = normalize_gas_toll(toll) if toll is not None else None
        resolved_current_eur = current_eur
        input_mode = "kwh" if kwh is not None else "m3"

    consumption = GasConsumptionInput(
        start_date=resolved_start,
        end_date=resolved_end,
        consumption_kwh=resolved_kwh,
        consumption_m3=resolved_m3,
        pcs_kwh_per_m3=pcs,
        current_toll=resolved_toll,
        current_bill_eur=resolved_current_eur,
        postal_code=resolved_cp,
        meter_rental_eur=meter_rental,
    )
    catalog = load_curated_gas_catalog()
    updated_dt = _catalog_updated_at_dt(catalog.updated_at)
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
        catalog_source="curated_fallback",
        catalog_updated_at=updated_dt,
        cups_masked=cups_masked,
        degraded_mode=False,
        data_freshness=updated_dt,
        extra_assumptions=assumptions,
        extra_warnings=extra_warnings,
    )
    assert_no_pii(output.model_dump_json(), context="gas simulation output")
    return GasSimulationBundle(
        output=output,
        simulations_by_offer=sims_by_offer,
        scenario_label=f"Suministro Gas Natural ({output.current_toll} · CP {resolved_cp})",
    )
