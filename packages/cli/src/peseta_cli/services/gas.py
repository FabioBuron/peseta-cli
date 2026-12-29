"""Orquestación de simulación de Gas Natural (RL.1/RL.2/RL.3, QR CNMC, TUR BOE e IEH)."""

from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, TypeAdapter

from peseta_core.cnmc import is_offer_allowed_for_location, resolve_territory_label
from peseta_core.data import load_curated_gas_catalog, load_demo_profile
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.gas import (
    DEFAULT_PCS_KWH_PER_M3,
    GasBillSimulationResult,
    GasCatalogSource,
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
    from peseta_cli.clients.cnmc import CnmcPublicClient
    from peseta_cli.clients.vps import VpsClient
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.gas.heating import HeatingComparisonOutput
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


def _apply_gas_filters(
    output: GasSimulationOutput,
    *,
    top_n: int,
    sin_permanencia: bool,
    solo_regulada: bool,
) -> GasSimulationOutput:
    if not sin_permanencia and not solo_regulada and top_n >= len(output.comparisons):
        return output
    filtered = [
        item
        for item in output.comparisons
        if (not sin_permanencia or item.permanence_months == 0)
        and (not solo_regulada or item.tariff_type == "TUR")
    ]
    re_ranked = [
        item.model_copy(update={"rank": idx}) for idx, item in enumerate(filtered, start=1)
    ]
    sliced = re_ranked[:top_n]
    return output.model_copy(
        update={
            "best_offer": sliced[0] if sliced else None,
            "comparisons": sliced,
        }
    )


def _run_demo_gas_simulation(
    *,
    top_n: int = 10,
    sin_permanencia: bool = False,
    solo_regulada: bool = False,
) -> GasSimulationBundle:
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
    filtered_out = _apply_gas_filters(
        output,
        top_n=top_n,
        sin_permanencia=sin_permanencia,
        solo_regulada=solo_regulada,
    )
    assert_no_pii(filtered_out.model_dump_json(), context="gas --demo output")
    return GasSimulationBundle(
        output=filtered_out,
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
    offline: bool = False,
    top_n: int = 10,
    sin_permanencia: bool = False,
    solo_regulada: bool = False,
    incluir_locales: bool = False,
    ai_provider: str | None = None,
    ai_model: str | None = None,
    db: LocalDatabase | None = None,
    cnmc_client: CnmcPublicClient | None = None,
    vps_client: VpsClient | None = None,
    llm_client: StructuredLlmClient | None = None,
    ner_redactor: LocalNerRedactor | None = None,
    use_profile: bool = True,
) -> GasSimulationBundle:
    """Ejecuta la simulación determinista de Gas Natural (QR CNMC, PDF, kWh, m3 o --demo)."""
    if top_n < 1:
        raise GasError("--top debe ser mayor o igual que 1.")
    if demo:
        return _run_demo_gas_simulation(
            top_n=top_n,
            sin_permanencia=sin_permanencia,
            solo_regulada=solo_regulada,
        )

    if qr_input is None and pdf_invoice_path is None and kwh is None and m3 is None:
        raise GasError(
            "Debes indicar una URL QR CNMC de gas, archivo .txt/.pdf, --kwh, --m3 o --demo."
        )

    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.profile import factory_profile_snapshot

    database = db or LocalDatabase()
    if use_profile:
        profile_snap = database.get_user_profile() if db is not None else load_profile_readonly()
    else:
        profile_snap = factory_profile_snapshot()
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
            elif profile_snap.sources["territorio"] == "fabrica":
                extra_assumptions.append(
                    f"Sin código postal ni territorio: aplicado CP {resolved_cp} "
                    "(Península, IVA 21%) por defecto."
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
            elif profile_snap.sources["territorio"] == "fabrica":
                extra_assumptions.append(
                    f"Sin código postal ni territorio: aplicado CP {resolved_cp} "
                    "(Península, IVA 21%) por defecto."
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
    active_tariffs: list[GasTariff] = catalog.tariffs
    source_label = f"{catalog.source}:{catalog.version}"
    catalog_source: GasCatalogSource = "curated_fallback"
    degraded_mode = False

    if vps_client is not None:
        active_vps: VpsClient | None = vps_client
    elif not offline and (
        os.environ.get("PESETA_API_URL", "").strip() or "peseta_cli.clients.vps" in sys.modules
    ):
        from peseta_cli.clients.vps import VpsClient

        active_vps = VpsClient.from_env()
    else:
        active_vps = None
    if active_vps is not None and not offline:
        load_local_catalog = False
        try:
            snap_id, vps_src, vps_tariffs, vps_fresh, vps_warns = active_vps.get_gas_tariffs()
            if vps_tariffs:
                payload_json = TypeAdapter(list[GasTariff]).dump_json(vps_tariffs).decode()
                database.save_catalog_cache(
                    "gas",
                    snapshot_id=snap_id,
                    catalog_source=vps_src,
                    payload_json=payload_json,
                    fetched_at=vps_fresh,
                )
                active_tariffs = vps_tariffs
                source_label = f"vps:{vps_src}:{snap_id}"
                catalog_source = vps_src
                updated_dt = vps_fresh or updated_dt
            extra_warnings.extend(vps_warns)
        except VpsRateLimitedError as exc:
            degraded_mode = True
            load_local_catalog = True
            retry_txt = (
                f" Reintenta en {exc.retry_after_seconds} s."
                if exc.retry_after_seconds is not None
                else ""
            )
            extra_warnings.append(
                f"Límite de peticiones en VPS para tarifas de gas (HTTP 429).{retry_txt} "
                "Usando caché local o catálogo curado."
            )
        except VpsUnavailableError as exc:
            degraded_mode = True
            load_local_catalog = True
            extra_warnings.append(
                f"VPS no disponible para tarifas de gas ({exc}); "
                "usando caché local o catálogo curado."
            )
        if load_local_catalog:
            cached = database.get_stale_catalog_cache("gas")
            if cached is not None:
                snap_id, _, cached_at, raw_json = cached
                active_tariffs = TypeAdapter(list[GasTariff]).validate_json(raw_json)
                source_label = f"sqlite:vps_lkg:{snap_id}"
                catalog_source = "vps_lkg"
                updated_dt = cached_at
    elif offline:
        cached = database.get_stale_catalog_cache("gas")
        if cached is not None:
            snap_id, cached_src, cached_at, raw_json = cached
            active_tariffs = TypeAdapter(list[GasTariff]).validate_json(raw_json)
            if cached_src == "cnmc_mirror":
                source_label = f"sqlite:mirror:github_cnmc_snapshot:{snap_id}"
                catalog_source = "cnmc_mirror"
                degraded_mode = True
                extra_warnings.append(
                    f"Modo offline: usando snapshot espejo diario CNMC de GitHub ({snap_id}) "
                    "en caché local."
                )
            else:
                norm_gas_src: GasCatalogSource = (
                    "cnmc_live" if cached_src == "cnmc_live" else "vps_lkg"
                )
                source_label = f"sqlite:{norm_gas_src}:{snap_id}"
                catalog_source = norm_gas_src
            updated_dt = cached_at
    else:
        from peseta_cli.clients.cnmc import CnmcPublicClient

        local_cnmc = cnmc_client or CnmcPublicClient(db=database)
        cnmc_res, cnmc_warns, cnmc_degraded = local_cnmc.fetch_gas_tariffs(offline=False)
        extra_warnings.extend(cnmc_warns)
        degraded_mode = degraded_mode or cnmc_degraded
        if cnmc_res is not None and cnmc_res.tariffs:
            active_tariffs = cnmc_res.tariffs
            source_label = cnmc_res.source
            catalog_source = cnmc_res.catalog_source
            updated_dt = cnmc_res.data_freshness or updated_dt

    user_terr_label = resolve_territory_label(
        postal_code=resolved_cp,
        territory=territorio or profile_snap.profile.territorio,
    )
    if not incluir_locales:
        kept_gas: list[GasTariff] = []
        filtered_out_local = 0
        for tariff in active_tariffs:
            if is_offer_allowed_for_location(
                is_local_only=tariff.is_local_only,
                territorial_scope=tariff.territorial_scope,
                allowed_territories=tariff.allowed_territories,
                allowed_provinces=tariff.allowed_provinces,
                postal_code=resolved_cp,
                territory_label=user_terr_label,
            ):
                kept_gas.append(tariff)
            else:
                filtered_out_local += 1
        active_tariffs = kept_gas
        if filtered_out_local > 0:
            extra_assumptions.append(
                f"Filtro territorial (CP {resolved_cp} / {user_terr_label}): "
                f"{filtered_out_local} oferta(s) local(es)/restringida(s) excluida(s) "
                "(usa --incluir-locales para incluirlas)."
            )

    assumptions = [
        f"Catálogo TUR BOE + mercado libre '{source_label}' "
        "(orden fijo + variable + IEH + contador).",
        *extra_assumptions,
    ]
    output, sims_by_offer = compare_gas_tariffs(
        consumption=consumption,
        tariffs=active_tariffs,
        baseline_tariff=baseline_tariff,
        input_mode=input_mode,
        source=source_label,
        catalog_source=catalog_source,
        catalog_updated_at=updated_dt,
        cups_masked=cups_masked,
        degraded_mode=degraded_mode,
        data_freshness=updated_dt,
        extra_assumptions=assumptions,
        extra_warnings=extra_warnings,
    )
    filtered_out = _apply_gas_filters(
        output,
        top_n=top_n,
        sin_permanencia=sin_permanencia,
        solo_regulada=solo_regulada,
    )
    if not filtered_out.comparisons:
        raise GasError(
            "Ninguna tarifa de gas cumple los filtros (--sin-permanencia / --solo-regulada)."
        )
    best_filtered_sim = (
        sims_by_offer.get(filtered_out.best_offer.offer_id)
        if filtered_out.best_offer is not None
        else None
    )
    if best_filtered_sim is not None:
        filtered_out = filtered_out.model_copy(update={"best_simulation": best_filtered_sim})

    has_qr_toll_warning = any(
        w.startswith("Posible peaje de gas desajustado en QR:") for w in filtered_out.warnings
    )
    if has_qr_toll_warning:
        deduped_warnings = [
            w for w in filtered_out.warnings if not w.startswith("Posible peaje RL mal asignado:")
        ]
        filtered_out = filtered_out.model_copy(update={"warnings": deduped_warnings})

    assert_no_pii(filtered_out.model_dump_json(), context="gas simulation output")

    gas_sav_annual = (
        max(Decimal("0.00"), filtered_out.best_offer.savings_annual_eur)
        if filtered_out.best_offer is not None
        else Decimal("0.00")
    )
    is_median_baseline = any(
        "mediana" in a.lower() or "sin importe" in a.lower() for a in filtered_out.assumptions
    )
    gas_summary_payload: dict[str, object] = {
        "territory": filtered_out.territory,
        "current_toll": filtered_out.current_toll,
        "inferred_toll": filtered_out.inferred_toll,
        "billing_days": filtered_out.billing_days,
        "total_kwh": str(filtered_out.total_kwh),
        "annualized_kwh": str(filtered_out.annualized_kwh),
        "baseline_annualized_eur": str(filtered_out.baseline_annualized_eur),
        "baseline_type": "market_median" if is_median_baseline else "actual_or_tariff",
        "best_offer_marketer": (
            filtered_out.best_offer.marketer if filtered_out.best_offer else None
        ),
        "best_offer_name": (
            filtered_out.best_offer.tariff_name if filtered_out.best_offer else None
        ),
        "best_offer_annual_eur": (
            str(filtered_out.best_offer.annualized_eur) if filtered_out.best_offer else None
        ),
        "tur_offer_annual_eur": (
            str(filtered_out.tur_offer.annualized_eur) if filtered_out.tur_offer else None
        ),
        "data_freshness": (
            filtered_out.data_freshness.isoformat() if filtered_out.data_freshness else None
        ),
    }
    baseline_note = " · ref. mediana mercado libre" if is_median_baseline else ""
    database.save_recent_analysis(
        "gas",
        source=filtered_out.source,
        degraded_mode=filtered_out.degraded_mode,
        estimated_annual_savings_eur=gas_sav_annual,
        summary_label=(
            f"Gas {filtered_out.current_toll} ({user_terr_label}, "
            f"{filtered_out.billing_days}d){baseline_note}"
        ),
        payload_json=json.dumps(gas_summary_payload, separators=(",", ":"), ensure_ascii=False),
    )

    return GasSimulationBundle(
        output=filtered_out,
        simulations_by_offer=sims_by_offer,
        scenario_label=f"Suministro Gas Natural ({filtered_out.current_toll} · CP {resolved_cp})",
    )


def run_heating_comparison(
    *,
    demo: bool = False,
    thermal_demand_kwh: Decimal | None = None,
    surface_m2: Decimal | None = None,
    climate_zone: str = "D",
    insulation: str = "medio",
    current_system: str | None = None,
    switch_cost_eur: Decimal | None = None,
    gas_efficiency: Decimal = Decimal("0.92"),
    scop: Decimal | None = None,
    scop_aire_aire: Decimal | None = None,
    oil_efficiency: Decimal = Decimal("0.85"),
    heating_oil_price_eur_l: Decimal | None = None,
    electric_offpeak_storage: bool = False,
    postal_code: str | None = None,
    territorio: str | None = None,
    incluir_locales: bool = False,
    offline: bool = False,
    db: LocalDatabase | None = None,
    cnmc_client: CnmcPublicClient | None = None,
    vps_client: VpsClient | None = None,
    use_profile: bool = True,
) -> HeatingComparisonOutput:
    """Compara sistemas de calefacción reutilizando catálogos CNMC/VPS/SQLite sin APIs nuevas."""
    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
    from peseta_cli.services.profile import load_profile_readonly
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.data import load_curated_catalog
    from peseta_core.electricity import CatalogSource, ElectricityTariff
    from peseta_core.gas import compare_heating_systems
    from peseta_core.profile import factory_profile_snapshot

    extra_assumptions: list[str] = []
    extra_warnings: list[str] = []

    gas_curated = load_curated_gas_catalog()
    elec_curated = load_curated_catalog()
    gas_tariffs: list[GasTariff] = list(gas_curated.tariffs)
    elec_tariffs: list[ElectricityTariff] = list(elec_curated.tariffs)
    gas_src: GasCatalogSource = "demo" if demo else "curated_fallback"
    elec_src: CatalogSource = "demo" if demo else "curated_fallback"
    freshness: datetime | None = _catalog_updated_at_dt(
        max(gas_curated.updated_at, elec_curated.updated_at)
    )
    degraded_mode = False
    source_parts = [f"gas:{gas_curated.source}:{gas_curated.version}"]
    elec_part = f"elec:{elec_curated.source}:{elec_curated.version}"

    if demo:
        resolved_cp = "34001"
        eff_demand = None
        eff_m2: Decimal | None = Decimal("90")
        eff_zone = "D"
        eff_ins = "medio"
        eff_cur: str | None = current_system or "gasoleo"
        eff_switch: Decimal | None = (
            switch_cost_eur if switch_cost_eur is not None else Decimal("8500")
        )
        input_mode: Literal["demo", "explicit_kwh", "estimated_cte"] = "demo"
        extra_assumptions.append(
            "Modo --demo 100% offline: vivienda tipo 90 m² en zona D (Palencia, CP 34001), "
            "aislamiento medio, gasóleo C actual y coste estimado de cambio 8.500 EUR."
        )
        source_parts = ["demo.json", f"gas:{gas_curated.source}", f"elec:{elec_curated.source}"]
        user_terr_label = resolve_territory_label(postal_code=resolved_cp, territory=None)
    else:
        database = db or LocalDatabase()
        if use_profile:
            profile_snap = (
                database.get_user_profile() if db is not None else load_profile_readonly()
            )
        else:
            profile_snap = factory_profile_snapshot()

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
            elif profile_snap.sources["territorio"] == "fabrica":
                extra_assumptions.append(
                    f"Sin código postal ni territorio: aplicado CP {resolved_cp} "
                    "(Península, IVA 21%) por defecto."
                )
        user_terr_label = resolve_territory_label(
            postal_code=resolved_cp,
            territory=territorio or profile_snap.profile.territorio,
        )

        eff_demand = thermal_demand_kwh
        eff_m2 = surface_m2
        eff_zone = climate_zone
        eff_ins = insulation
        eff_cur = current_system
        eff_switch = switch_cost_eur
        input_mode = "explicit_kwh" if thermal_demand_kwh is not None else "estimated_cte"

        if vps_client is not None:
            active_vps: VpsClient | None = vps_client
        elif not offline and (
            os.environ.get("PESETA_API_URL", "").strip() or "peseta_cli.clients.vps" in sys.modules
        ):
            from peseta_cli.clients.vps import VpsClient

            active_vps = VpsClient.from_env()
        else:
            active_vps = None
        if active_vps is not None and not offline:
            vps_gas_outcome: (
                tuple[str, GasCatalogSource, list[GasTariff], datetime | None, list[str]]
                | Exception
            )
            vps_elec_outcome: (
                tuple[str, CatalogSource, list[ElectricityTariff], datetime | None, list[str]]
                | Exception
            )

            def _fetch_vps_gas() -> tuple[
                str, GasCatalogSource, list[GasTariff], datetime | None, list[str]
            ]:
                return active_vps.get_gas_tariffs()

            def _fetch_vps_elec() -> tuple[
                str, CatalogSource, list[ElectricityTariff], datetime | None, list[str]
            ]:
                return active_vps.get_electricity_tariffs()

            with ThreadPoolExecutor(max_workers=2) as pool:
                gas_fut = pool.submit(_fetch_vps_gas)
                elec_fut = pool.submit(_fetch_vps_elec)
                try:
                    vps_gas_outcome = gas_fut.result()
                except (VpsRateLimitedError, VpsUnavailableError) as exc:
                    vps_gas_outcome = exc
                try:
                    vps_elec_outcome = elec_fut.result()
                except (VpsRateLimitedError, VpsUnavailableError) as exc:
                    vps_elec_outcome = exc

            if isinstance(vps_gas_outcome, (VpsRateLimitedError, VpsUnavailableError)):
                degraded_mode = True
                extra_warnings.append(
                    f"VPS no disponible para gas ({vps_gas_outcome}); "
                    "usando caché local o catálogo curado."
                )
            else:
                snap_id, v_src, v_gas, v_fresh, v_warns = vps_gas_outcome
                if v_gas:
                    gas_tariffs = v_gas
                    gas_src = v_src
                    source_parts = [f"gas:vps:{v_src}:{snap_id}"]
                    freshness = v_fresh or freshness
                extra_warnings.extend(v_warns)

            if isinstance(vps_elec_outcome, (VpsRateLimitedError, VpsUnavailableError)):
                degraded_mode = True
                extra_warnings.append(
                    f"VPS no disponible para luz ({vps_elec_outcome}); "
                    "usando caché local o catálogo curado."
                )
            else:
                snap_e, e_src, v_elec, e_fresh, e_warns = vps_elec_outcome
                if v_elec:
                    elec_tariffs = v_elec
                    elec_src = e_src
                    elec_part = f"elec:vps:{e_src}:{snap_e}"
                    freshness = e_fresh or freshness
                extra_warnings.extend(e_warns)
        elif offline:
            g_cached = database.get_stale_catalog_cache("gas")
            if g_cached is not None:
                snap_id, c_src, c_at, raw = g_cached
                gas_tariffs = TypeAdapter(list[GasTariff]).validate_json(raw)
                if c_src == "cnmc_mirror":
                    gas_src = "cnmc_mirror"
                    source_parts = [f"gas:sqlite:mirror:github_cnmc_snapshot:{snap_id}"]
                    degraded_mode = True
                    extra_warnings.append(
                        f"Modo offline: usando snapshot espejo diario CNMC gas ({snap_id})."
                    )
                else:
                    gas_src = "cnmc_live" if c_src == "cnmc_live" else "vps_lkg"
                    source_parts = [f"gas:sqlite:{gas_src}:{snap_id}"]
                freshness = c_at
            e_cached = database.get_stale_catalog_cache("electricity")
            if e_cached is not None:
                snap_e, c_esrc, c_eat, eraw = e_cached
                elec_tariffs = TypeAdapter(list[ElectricityTariff]).validate_json(eraw)
                if c_esrc == "cnmc_mirror":
                    elec_src = "cnmc_mirror"
                    elec_part = f"elec:sqlite:mirror:github_cnmc_snapshot:{snap_e}"
                    degraded_mode = True
                    extra_warnings.append(
                        f"Modo offline: usando snapshot espejo diario CNMC luz ({snap_e})."
                    )
                else:
                    elec_src = "cnmc_live" if c_esrc == "cnmc_live" else "vps_lkg"
                    elec_part = f"elec:sqlite:{elec_src}:{snap_e}"
                freshness = c_eat or freshness
        else:
            from peseta_cli.clients.cnmc import CnmcPublicClient

            if cnmc_client is not None:
                # Cliente inyectado: paraleliza ambas consultas y consolida en orden determinista.
                with ThreadPoolExecutor(max_workers=2) as pool:
                    cg_fut = pool.submit(cnmc_client.fetch_gas_tariffs, offline=False)
                    ce_fut = pool.submit(cnmc_client.fetch_electricity_tariffs, offline=False)
                    cg_res, cg_warns, cg_deg = cg_fut.result()
                    ce_res, ce_warns, ce_deg = ce_fut.result()
            else:
                # Cliente CNMC por defecto: descarga única de ambos catálogos sin contención SQLite.
                local_cnmc = CnmcPublicClient(db=database)
                cg_res, cg_warns, cg_deg = local_cnmc.fetch_gas_tariffs(offline=False)
                ce_res, ce_warns, ce_deg = local_cnmc.fetch_electricity_tariffs(offline=False)

            extra_warnings.extend(cg_warns)
            degraded_mode = degraded_mode or cg_deg
            if cg_res is not None and cg_res.tariffs:
                gas_tariffs = list(cg_res.tariffs)
                gas_src = cg_res.catalog_source
                source_parts = [f"gas:{cg_res.source}"]
                freshness = cg_res.data_freshness or freshness

            extra_warnings.extend(ce_warns)
            degraded_mode = degraded_mode or ce_deg
            if ce_res is not None and ce_res.tariffs:
                elec_tariffs = list(ce_res.tariffs)
                elec_src = ce_res.catalog_source
                elec_part = f"elec:{ce_res.source}"
                freshness = ce_res.data_freshness or freshness

        source_parts.append(elec_part)

    if not incluir_locales:
        gas_tariffs = [
            t
            for t in gas_tariffs
            if is_offer_allowed_for_location(
                is_local_only=t.is_local_only,
                territorial_scope=t.territorial_scope,
                allowed_territories=t.allowed_territories,
                allowed_provinces=t.allowed_provinces,
                postal_code=resolved_cp,
                territory_label=user_terr_label,
            )
        ] or list(gas_curated.tariffs)
        elec_tariffs = [
            t
            for t in elec_tariffs
            if is_offer_allowed_for_location(
                is_local_only=t.is_local_only,
                territorial_scope=t.territorial_scope,
                allowed_territories=t.allowed_territories,
                allowed_provinces=t.allowed_provinces,
                postal_code=resolved_cp,
                territory_label=user_terr_label,
            )
        ] or list(elec_curated.tariffs)

    output = compare_heating_systems(
        gas_tariffs=gas_tariffs,
        electricity_tariffs=elec_tariffs,
        thermal_demand_kwh=eff_demand,
        surface_m2=eff_m2,
        climate_zone=eff_zone,
        insulation=eff_ins,
        postal_code=resolved_cp,
        current_system=eff_cur,
        switch_cost_eur=eff_switch,
        gas_efficiency=gas_efficiency,
        scop=scop,
        scop_aire_aire=scop_aire_aire,
        oil_efficiency=oil_efficiency,
        heating_oil_price_eur_l=heating_oil_price_eur_l,
        electric_offpeak_storage=electric_offpeak_storage,
        input_mode=input_mode,
        source=" + ".join(source_parts),
        gas_catalog_source=gas_src,
        electricity_catalog_source=elec_src,
        data_freshness=freshness,
        degraded_mode=degraded_mode,
        extra_assumptions=extra_assumptions,
        extra_warnings=extra_warnings,
    )
    assert_no_pii(output.model_dump_json(), context="gas heating comparison output")
    return output
