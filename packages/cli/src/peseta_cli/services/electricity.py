"""Orquestación de simulación eléctrica 2.0TD para CLI y TUI."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, TypeAdapter

from peseta_core.cnmc import is_offer_allowed_for_location, resolve_territory_label
from peseta_core.data import load_curated_catalog, load_demo_profile
from peseta_core.electricity import (
    DEFAULT_SURPLUS_COMPENSATION_EUR_KWH,
    MADRID_TZ,
    BillSimulationResult,
    CatalogSource,
    CnmcQrInvoice,
    DatadisMaximeterDataset,
    ElectricityError,
    ElectricitySimulationOutput,
    ElectricityTariff,
    HourlyConsumptionPoint,
    HourlyPricePoint,
    classify_energy_period,
    parse_cnmc_qr,
    read_datadis_maximeter_csv,
    simulate_bill,
)
from peseta_core.electricity.simulator import compare_tariffs_with_simulations
from peseta_core.energy import (
    DEFAULT_CHARGER_POWER_KW,
    DEFAULT_EV_CONSUMPTION_KWH_100KM,
    CsvGranularity,
    DistributorCsvDataset,
    DistributorFormat,
    EvHourlyChargingSimulation,
    SolarSelfConsumptionSimulation,
    build_ev_hourly_charging_simulation,
    inject_ev_valley_charging_hourly,
    optimize_contracted_power,
    read_distributor_csv,
    simulate_solar_self_consumption,
)
from peseta_core.fiscal import round_eur, territory_from_postal_code
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import (
    normalize_bono_social,
    normalize_profile_territory,
    profile_bono_social_params,
    profile_territory_to_postal_code,
)

if TYPE_CHECKING:
    from peseta_cli.ai.privacy import LocalNerRedactor
    from peseta_cli.ai.providers import StructuredLlmClient
    from peseta_cli.clients.cnmc import CnmcPublicClient
    from peseta_cli.clients.ree import PvpcFetchResult, ReePvpcClient
    from peseta_cli.clients.vps import VpsClient
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.insurance import InvoicePdfExtracted

_PVPC_REGULATED_TARIFF = ElectricityTariff(
    offer_id="pvpc-20td",
    marketer="COR Referencia (PVPC)",
    tariff_name="PVPC 2.0TD",
    mode="pvpc",
    power_p1_eur_kw_year=Decimal("26.90"),
    power_p2_eur_kw_year=Decimal("0.80"),
    notes="Tarifa regulada PVPC (peajes/cargos BOE + precio horario OMIE/REE).",
)


class ElectricitySimulationBundle(BaseModel):
    """Paquete completo con la salida JSON validada y los desgloses para la TUI."""

    output: ElectricitySimulationOutput
    simulations_by_offer: dict[str, BillSimulationResult]
    profile_label: str


def _load_qr_url(qr_input: str) -> str:
    """Acepta una URL directa del QR CNMC o la ruta a un fichero .txt."""
    cleaned = qr_input.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    path = Path(cleaned)
    if not path.is_file():
        raise ElectricityError(f"No se encontró el archivo QR CNMC: {qr_input}")
    return path.read_text(encoding="utf-8").strip()


def _mean_pvpc_by_period(prices: list[HourlyPricePoint]) -> tuple[Decimal, Decimal, Decimal]:
    """Calcula el precio medio PVPC en P1, P2 y P3 cuando no hay curva horaria."""
    buckets: dict[str, list[Decimal]] = {"P1": [], "P2": [], "P3": []}
    for point in prices:
        period = classify_energy_period(point.ts_utc)
        buckets[period].append(point.price_eur_kwh)

    def _avg(vals: list[Decimal]) -> Decimal:
        if not vals:
            return Decimal("0")
        return (sum(vals, Decimal("0")) / Decimal(len(vals))).quantize(Decimal("0.000001"))

    return _avg(buckets["P1"]), _avg(buckets["P2"]), _avg(buckets["P3"])


def _run_demo_simulation() -> ElectricitySimulationBundle:
    """Ejecuta la simulación completa 100% offline sobre demo.json."""
    from peseta_cli.storage.db import mask_cups

    demo = load_demo_profile()
    curated = load_curated_catalog()
    qr_demo = parse_cnmc_qr(demo.qr_url)

    local_days = [pt.ts_utc.astimezone(MADRID_TZ).date() for pt in demo.hourly_consumption]
    start_date = min(local_days)
    end_date = max(local_days)
    billing_days = (end_date - start_date).days + 1

    baseline_sim = simulate_bill(
        tariff=demo.current_tariff,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=qr_demo.contracted_power_p1_kw,
        contracted_power_p2_kw=qr_demo.contracted_power_p2_kw,
        territory=qr_demo.territory,
        hourly_consumption=demo.hourly_consumption,
    )

    tariffs: list[ElectricityTariff] = [_PVPC_REGULATED_TARIFF, *curated.tariffs]
    report, demo_sims = compare_tariffs_with_simulations(
        baseline_total_eur=baseline_sim.total_eur,
        tariffs=tariffs,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=qr_demo.contracted_power_p1_kw,
        contracted_power_p2_kw=qr_demo.contracted_power_p2_kw,
        territory=qr_demo.territory,
        hourly_consumption=demo.hourly_consumption,
        hourly_prices=demo.pvpc_hourly_prices,
        maximeter_peaks=demo.maximeter_peaks,
    )

    simulations_by_offer: dict[str, BillSimulationResult] = {
        demo.current_tariff.offer_id: baseline_sim,
    }
    for sim in demo_sims:
        simulations_by_offer.setdefault(sim.tariff_id, sim)

    best_sim = demo_sims[0] if demo_sims else None
    assumptions = [
        f"Modo --demo 100% offline sobre perfil ficticio '{demo.profile_name}'.",
        f"Catálogo curado CNMC versión {curated.version} ({len(curated.tariffs)} ofertas) + PVPC.",
        "Potencia óptima exacta calculada con maxímetro demo (+0,2 kW margen de seguridad).",
        "Ahorro anual proyectado linealmente (total_periodo * 365 / 7 días).",
    ]
    warnings = list(dict.fromkeys(report.warnings))

    output = ElectricitySimulationOutput(
        input_mode="demo",
        source=f"demo.json + {curated.source}:{curated.version}",
        catalog_source="demo",
        catalog_updated_at=datetime(
            curated.updated_at.year,
            curated.updated_at.month,
            curated.updated_at.day,
            tzinfo=UTC,
        ),
        degraded_mode=False,
        data_freshness=datetime(
            curated.updated_at.year,
            curated.updated_at.month,
            curated.updated_at.day,
            tzinfo=UTC,
        ),
        cups_masked=mask_cups(demo.cups),
        territory=qr_demo.territory,
        ree_geo_id=8741,
        start_date=start_date,
        end_date=end_date,
        billing_days=billing_days,
        is_annual_projection=True,
        projection_note=(
            f"Proyección anual estimada desde una ventana de {billing_days} días (modo --demo)."
        ),
        baseline_simulation=baseline_sim,
        best_simulation=best_sim,
        report=report,
        assumptions=assumptions,
        warnings=warnings,
    )
    assert_no_pii(output.model_dump_json(), context="electricity --demo output")
    return ElectricitySimulationBundle(
        output=output,
        simulations_by_offer=simulations_by_offer,
        profile_label=f"{demo.profile_name} ({output.cups_masked})",
    )


def _persist_private_inputs(
    *,
    db: LocalDatabase,
    cups: str | None,
    postal_code: str,
    territory: Literal["PENINSULA_BALEARES", "CANARIAS", "CEUTA", "MELILLA"],
    p1_kw: Decimal,
    p2_kw: Decimal,
    qr_invoice: CnmcQrInvoice | None,
    hourly_points: Sequence[HourlyConsumptionPoint] | None,
    maximeter_ds: DatadisMaximeterDataset | None,
) -> None:
    """Guarda datos privados en SQLite local sin almacenar nunca CUPS en claro."""
    if cups is None:
        return
    supply_id = db.upsert_supply(
        cups=cups,
        postal_code=postal_code,
        territory=territory,
        contracted_p1_kw=p1_kw,
        contracted_p2_kw=p2_kw,
    )
    if hourly_points is not None:
        db.save_hourly_consumption(supply_id, list(hourly_points))
    if maximeter_ds is not None:
        db.save_maximeter_peaks(supply_id, maximeter_ds.peaks)
    if qr_invoice is not None:
        sanitized_qr = qr_invoice.model_copy(update={"cups": qr_invoice.cups_masked})
        db.save_parsed_invoice(
            supply_id=supply_id,
            ini_date=qr_invoice.start_date,
            fin_date=qr_invoice.end_date,
            total_eur=qr_invoice.billed_total_eur,
            source_type="qr_cnmc",
            payload_json=sanitized_qr.model_dump_json(),
        )


def run_electricity_simulation(
    *,
    demo: bool = False,
    qr_input: str | None = None,
    pdf_invoice_path: Path | None = None,
    datadis_hourly_path: Path | None = None,
    datadis_maximeter_path: Path | None = None,
    kwh_p1: Decimal | None = None,
    kwh_p2: Decimal | None = None,
    kwh_p3: Decimal | None = None,
    billing_days: int = 30,
    current_bill_eur: Decimal | None = None,
    power_p1_kw: Decimal | None = None,
    power_p2_kw: Decimal | None = None,
    power_margin_pct: Decimal | None = None,
    postal_code: str | None = None,
    territorio: str | None = None,
    bono_social: str | None = None,
    offline: bool = False,
    top_n: int = 10,
    sin_permanencia: bool = False,
    solo_regulada: bool = False,
    incluir_locales: bool = False,
    excedentes_kwh: Decimal = Decimal("0"),
    bateria_virtual: bool = False,
    cuota_bateria_virtual_eur_mes: Decimal = Decimal("0.00"),
    km_mensuales_ev: Decimal = Decimal("0"),
    consumo_ev_kwh_100km: Decimal | None = None,
    kwh_ev_mes: Decimal = Decimal("0"),
    potencia_cargador_kw: Decimal = DEFAULT_CHARGER_POWER_KW,
    placas_kwp: Decimal = Decimal("0"),
    zona_solar: str | None = None,
    precio_excedente: Decimal | None = None,
    coste_instalacion_solar_eur: Decimal | None = None,
    bateria_solar_kwh: Decimal = Decimal("0"),
    ai_provider: str | None = None,
    ai_model: str | None = None,
    db: LocalDatabase | None = None,
    ree_client: ReePvpcClient | None = None,
    cnmc_client: CnmcPublicClient | None = None,
    vps_client: VpsClient | None = None,
    llm_client: StructuredLlmClient | None = None,
    ner_redactor: LocalNerRedactor | None = None,
    use_profile: bool = True,
) -> ElectricitySimulationBundle:
    """Ejecuta simulación 2.0TD desde --demo, QR, PDF sin QR, CSV Datadis o consumo manual."""
    if top_n < 1:
        raise ElectricityError("--top debe ser mayor o igual que 1.")
    if demo:
        bundle = _run_demo_simulation()
        if (
            not sin_permanencia
            and not solo_regulada
            and top_n >= len(bundle.output.report.comparisons)
        ):
            return bundle
        rep = bundle.output.report
        filtered = [
            item
            for item in rep.comparisons
            if (not sin_permanencia or item.permanence_months == 0)
            and (not solo_regulada or item.mode == "pvpc")
        ]
        re_ranked = [
            item.model_copy(update={"rank": idx}) for idx, item in enumerate(filtered, start=1)
        ]
        sliced = re_ranked[:top_n]
        new_best = sliced[0] if sliced else None
        new_rep = rep.model_copy(update={"best_offer": new_best, "comparisons": sliced})
        new_best_sim = (
            bundle.simulations_by_offer.get(new_best.offer_id) if new_best is not None else None
        )
        new_out = bundle.output.model_copy(
            update={"report": new_rep, "best_simulation": new_best_sim}
        )
        return bundle.model_copy(update={"output": new_out})

    has_manual_kwh = (
        kwh_p1 is not None
        or kwh_p2 is not None
        or kwh_p3 is not None
        or km_mensuales_ev > Decimal("0")
        or kwh_ev_mes > Decimal("0")
    )
    if (
        qr_input is None
        and datadis_hourly_path is None
        and pdf_invoice_path is None
        and not has_manual_kwh
    ):
        raise ElectricityError(
            "Debes indicar demo, entrada (QR, PDF o CSV Datadis) o consumo manual "
            "(kwh_p1/kwh_p2/kwh_p3 / --kwh-p1/--kwh-p2/--kwh-p3)."
        )
    if billing_days < 1:
        raise ElectricityError("El número de días del periodo (--dias) debe ser >= 1.")
    for lbl, val in (("kwh_p1", kwh_p1), ("kwh_p2", kwh_p2), ("kwh_p3", kwh_p3)):
        if val is not None and val < Decimal("0"):
            raise ElectricityError(f"El consumo {lbl} no puede ser negativo.")
    if current_bill_eur is not None and current_bill_eur < Decimal("0"):
        raise ElectricityError("El importe actual de factura no puede ser negativo.")
    if excedentes_kwh < Decimal("0"):
        raise ElectricityError("Los excedentes solares (--excedentes-kwh) no pueden ser negativos.")
    if cuota_bateria_virtual_eur_mes < Decimal("0"):
        raise ElectricityError(
            "La cuota de batería virtual (--cuota-bateria-virtual) no puede ser negativa."
        )
    if km_mensuales_ev < Decimal("0"):
        raise ElectricityError("Los km mensuales EV (--km-mensuales-ev) no pueden ser negativos.")
    if kwh_ev_mes < Decimal("0"):
        raise ElectricityError("Los kWh mensuales EV (--kwh-ev-mes) no pueden ser negativos.")
    if potencia_cargador_kw < Decimal("0.5") or potencia_cargador_kw > Decimal("22"):
        raise ElectricityError(
            "La potencia del cargador EV (--potencia-cargador-kw) debe estar entre 0,5 y 22 kW."
        )
    if placas_kwp < Decimal("0") or placas_kwp > Decimal("100"):
        raise ElectricityError("La potencia solar (--placas-kwp) debe estar entre 0 y 100 kWp.")
    if bateria_solar_kwh < Decimal("0") or bateria_solar_kwh > Decimal("200"):
        raise ElectricityError("La batería solar (--bateria-kwh) debe estar entre 0 y 200 kWh.")
    if precio_excedente is not None and precio_excedente < Decimal("0"):
        raise ElectricityError("El precio de excedente (--precio-excedente) no puede ser negativo.")
    if coste_instalacion_solar_eur is not None and coste_instalacion_solar_eur < Decimal("0"):
        raise ElectricityError(
            "El coste de instalación (--coste-instalacion-eur) no puede ser negativo."
        )
    if placas_kwp > Decimal("0") and datadis_hourly_path is None:
        raise ElectricityError(
            "La simulación solar horaria (--placas-kwp) requiere una curva horaria (--csv)."
        )
    if consumo_ev_kwh_100km is not None and consumo_ev_kwh_100km <= Decimal("0"):
        raise ElectricityError("El consumo EV (--consumo-ev) debe ser mayor que 0 kWh/100km.")
    if power_margin_pct is not None and (
        power_margin_pct < Decimal("0") or power_margin_pct > Decimal("50")
    ):
        raise ElectricityError(
            "El margen de potencia (--margen-potencia-pct) debe estar entre 0% y 50%."
        )

    from peseta_cli.services.profile import load_profile_readonly
    from peseta_core.profile import factory_profile_snapshot

    if use_profile:
        profile_snap = db.get_user_profile() if db is not None else load_profile_readonly()
    else:
        profile_snap = factory_profile_snapshot()
    cli_bono_override = normalize_bono_social(bono_social) if bono_social is not None else None
    cli_territory_name = normalize_profile_territory(territorio) if territorio is not None else None
    cli_territory_cp = (
        profile_territory_to_postal_code(cli_territory_name)
        if cli_territory_name is not None
        else None
    )

    qr_invoice = parse_cnmc_qr(_load_qr_url(qr_input)) if qr_input is not None else None
    pdf_invoice: InvoicePdfExtracted | None = None
    pdf_ai_warnings: list[str] = []
    pdf_ai_source: str | None = None

    if qr_invoice is None and pdf_invoice_path is not None:
        from peseta_cli.ai.extractors import extract_invoice_from_pdf
        from peseta_cli.ai.providers import resolve_llm_client

        active_llm: StructuredLlmClient = llm_client or resolve_llm_client(
            provider=ai_provider,
            model=ai_model,
        )
        pdf_invoice, _, redaction_warnings = extract_invoice_from_pdf(
            pdf_invoice_path,
            llm_client=active_llm,
            ner_redactor=ner_redactor,
        )
        pdf_ai_source = active_llm.provider_name
        pdf_ai_warnings.append(
            f"Factura eléctrica extraída desde PDF sin QR usando peseta[ai] ({pdf_ai_source}) "
            "con grounding verificado por página."
        )
        pdf_ai_warnings.extend(redaction_warnings)
        pdf_ai_warnings.extend(pdf_invoice.warnings)
    elif qr_invoice is not None and pdf_invoice_path is not None:
        pdf_ai_warnings.append(
            "Se aportaron --qr y --pdf; se prioriza el QR oficial CNMC determinista (0 EUR)."
        )

    hourly_ds: DistributorCsvDataset | None = (
        read_distributor_csv(datadis_hourly_path) if datadis_hourly_path is not None else None
    )
    maximeter_ds = (
        read_datadis_maximeter_csv(datadis_maximeter_path)
        if datadis_maximeter_path is not None
        else None
    )

    input_mode: Literal[
        "demo",
        "qr",
        "datadis",
        "qr+datadis",
        "pdf_ai",
        "pdf_ai+datadis",
        "manual",
    ]
    if qr_invoice is not None and hourly_ds is not None:
        input_mode = "qr+datadis"
    elif qr_invoice is not None:
        input_mode = "qr"
    elif pdf_invoice is not None and hourly_ds is not None:
        input_mode = "pdf_ai+datadis"
    elif pdf_invoice is not None:
        input_mode = "pdf_ai"
    elif hourly_ds is not None:
        input_mode = "datadis"
    else:
        input_mode = "manual"

    assumptions: list[str] = []
    warnings: list[str] = list(pdf_ai_warnings)

    if postal_code is not None:
        resolved_cp = postal_code
        explicit_cp: str | None = postal_code
        territory = territory_from_postal_code(resolved_cp)
    elif cli_territory_cp is not None:
        resolved_cp = cli_territory_cp
        explicit_cp = None
        territory = territory_from_postal_code(resolved_cp)
    elif qr_invoice is not None:
        resolved_cp = qr_invoice.postal_code
        explicit_cp = qr_invoice.postal_code
        territory = qr_invoice.territory
    elif pdf_invoice is not None and pdf_invoice.postal_code is not None:
        resolved_cp = pdf_invoice.postal_code.value
        explicit_cp = pdf_invoice.postal_code.value
        territory = territory_from_postal_code(resolved_cp)
    else:
        resolved_cp = profile_territory_to_postal_code(profile_snap.profile.territorio)
        explicit_cp = None
        territory = territory_from_postal_code(resolved_cp)
        if profile_snap.sources["territorio"] == "perfil":
            assumptions.append(
                f"Territorio '{profile_snap.profile.territorio}' aplicado desde peseta perfil."
            )

    # Cero PII desde --csv: nunca se extrae ni persiste CUPS procedente del CSV de distribuidora.
    resolved_cups = qr_invoice.cups if qr_invoice is not None else None
    if resolved_cups is None and maximeter_ds is not None:
        resolved_cups = maximeter_ds.cups
    from peseta_cli.storage.db import LocalDatabase, mask_cups

    cups_masked = mask_cups(resolved_cups) if resolved_cups else None

    if qr_invoice is not None:
        p1_kw = power_p1_kw if power_p1_kw is not None else qr_invoice.contracted_power_p1_kw
        p2_kw = power_p2_kw if power_p2_kw is not None else qr_invoice.contracted_power_p2_kw
        warnings.extend(qr_invoice.warnings)
    elif pdf_invoice is not None:
        p1_kw = power_p1_kw if power_p1_kw is not None else pdf_invoice.contracted_power_p1_kw.value
        p2_kw = power_p2_kw if power_p2_kw is not None else pdf_invoice.contracted_power_p2_kw.value
    else:
        p1_kw = power_p1_kw if power_p1_kw is not None else profile_snap.profile.potencia_p1_kw
        p2_kw = power_p2_kw if power_p2_kw is not None else profile_snap.profile.potencia_p2_kw
        if power_p1_kw is None or power_p2_kw is None:
            origin_lbl = (
                "peseta perfil"
                if (
                    profile_snap.sources["potencia_p1_kw"] == "perfil"
                    or profile_snap.sources["potencia_p2_kw"] == "perfil"
                )
                else "valor de fábrica"
            )
            assumptions.append(
                f"Potencia contratada no indicada; se aplica P1={p1_kw} kW / P2={p2_kw} kW "
                f"({origin_lbl})."
            )

    invoice_start = (
        qr_invoice.start_date
        if qr_invoice is not None
        else (pdf_invoice.start_date.value if pdf_invoice is not None else None)
    )
    invoice_end = (
        qr_invoice.end_date
        if qr_invoice is not None
        else (pdf_invoice.end_date.value if pdf_invoice is not None else None)
    )
    invoice_billed_total = (
        qr_invoice.billed_total_eur
        if qr_invoice is not None
        else (pdf_invoice.billed_total_eur.value if pdf_invoice is not None else None)
    )
    invoice_p1_kwh = (
        qr_invoice.consumption_p1_kwh
        if qr_invoice is not None
        else (
            pdf_invoice.consumption_p1_kwh.value
            if pdf_invoice is not None
            else (kwh_p1 or Decimal("0") if input_mode == "manual" else None)
        )
    )
    invoice_p2_kwh = (
        qr_invoice.consumption_p2_kwh
        if qr_invoice is not None
        else (
            pdf_invoice.consumption_p2_kwh.value
            if pdf_invoice is not None
            else (kwh_p2 or Decimal("0") if input_mode == "manual" else None)
        )
    )
    invoice_p3_kwh = (
        qr_invoice.consumption_p3_kwh
        if qr_invoice is not None
        else (
            pdf_invoice.consumption_p3_kwh.value
            if pdf_invoice is not None
            else (kwh_p3 or Decimal("0") if input_mode == "manual" else None)
        )
    )
    invoice_meter_rental = (
        qr_invoice.meter_rental_eur
        if qr_invoice is not None
        else (
            pdf_invoice.meter_rental_eur.value
            if pdf_invoice is not None and pdf_invoice.meter_rental_eur is not None
            else None
        )
    )
    if cli_bono_override is not None:
        invoice_bs_active, invoice_bs_discount, invoice_bs_severe = profile_bono_social_params(
            cli_bono_override
        )
    elif qr_invoice is not None and qr_invoice.bono_social_active:
        invoice_bs_active = qr_invoice.bono_social_active
        invoice_bs_discount = qr_invoice.bono_social_discount_rate
        invoice_bs_severe = qr_invoice.bono_social_severe
    elif pdf_invoice is not None and pdf_invoice.bono_social_active:
        invoice_bs_active = True
        invoice_bs_discount = Decimal("0.25")
        invoice_bs_severe = False
    elif profile_snap.profile.bono_social != "ninguno":
        invoice_bs_active, invoice_bs_discount, invoice_bs_severe = profile_bono_social_params(
            profile_snap.profile.bono_social
        )
        assumptions.append(
            f"Bono social '{profile_snap.profile.bono_social}' aplicado desde peseta perfil."
        )
    else:
        invoice_bs_active = False
        invoice_bs_discount = Decimal("0.00")
        invoice_bs_severe = False

    if hourly_ds is not None:
        start_date = hourly_ds.start_date
        end_date = hourly_ds.end_date
        warnings.extend(hourly_ds.warnings)
        if hourly_ds.pii_columns_discarded:
            assumptions.append(
                "Columnas PII descartadas en lectura local sin persistir: "
                f"{', '.join(hourly_ds.pii_columns_discarded)}."
            )
        assumptions.append(
            f"CSV distribuidora ({hourly_ds.distributor}, {hourly_ds.granularity}): "
            f"P1={hourly_ds.kwh_p1:.2f} kWh, P2={hourly_ds.kwh_p2:.2f} kWh, "
            f"P3={hourly_ds.kwh_p3:.2f} kWh (calendario 2.0TD con fines de semana y "
            "festivos nacionales fijos en P3)."
        )
        if hourly_ds.dst_days_handled:
            dst_list = ", ".join(hourly_ds.dst_days_handled)
            assumptions.append(f"Días con cambio horario DST normalizados: {dst_list}.")
        if (
            invoice_start is not None
            and invoice_end is not None
            and (start_date, end_date) != (invoice_start, invoice_end)
        ):
            warnings.append(
                "El periodo del CSV horario difiere de la factura; se simula sobre "
                "las fechas del CSV horario."
            )
    elif invoice_start is not None and invoice_end is not None:
        start_date = invoice_start
        end_date = invoice_end
    else:
        end_date = datetime.now(MADRID_TZ).date()
        start_date = end_date - timedelta(days=billing_days - 1)
        assumptions.append(
            f"Simulación manual de {billing_days} días ({start_date.isoformat()} .. "
            f"{end_date.isoformat()})."
        )

    if maximeter_ds is not None:
        warnings.extend(maximeter_ds.warnings)

    billing_days = (end_date - start_date).days + 1
    is_annual_projection = billing_days < 360
    projection_note = (
        f"Proyección anual estimada linealmente desde un periodo de {billing_days} días."
        if is_annual_projection
        else None
    )

    ev_home_charging_kwh = Decimal("0.00")
    effective_hourly_points = list(hourly_ds.points) if hourly_ds is not None else None
    ev_projected_p2_kw: Decimal | None = None
    ev_inject_warnings: list[str] = []
    ev_monthly_kwh_eff = Decimal("0.00")
    ev_monthly_km_eff = Decimal("0.00")
    resolved_ev_cons = DEFAULT_EV_CONSUMPTION_KWH_100KM
    if km_mensuales_ev > Decimal("0") or kwh_ev_mes > Decimal("0"):
        if consumo_ev_kwh_100km is not None:
            resolved_ev_cons = consumo_ev_kwh_100km
            ev_cons_src = "CLI"
        elif profile_snap.profile.consumo_ev_kwh_100km is not None:
            resolved_ev_cons = profile_snap.profile.consumo_ev_kwh_100km
            ev_cons_src = "perfil"
        else:
            resolved_ev_cons = DEFAULT_EV_CONSUMPTION_KWH_100KM
            ev_cons_src = "fábrica"
        if kwh_ev_mes > Decimal("0"):
            ev_monthly_kwh_eff = kwh_ev_mes
            ev_monthly_km_eff = (kwh_ev_mes * Decimal("100") / resolved_ev_cons).quantize(
                Decimal("0.01")
            )
        else:
            ev_monthly_km_eff = km_mensuales_ev
            ev_monthly_kwh_eff = round_eur(km_mensuales_ev * (resolved_ev_cons / Decimal("100")))
        if effective_hourly_points is not None and hourly_ds is not None:
            base_obs_p2 = (
                maximeter_ds.max_p2_kw if maximeter_ds is not None else hourly_ds.observed_max_p2_kw
            )
            (
                effective_hourly_points,
                ev_home_charging_kwh,
                ev_projected_p2_kw,
                ev_inject_warnings,
            ) = inject_ev_valley_charging_hourly(
                effective_hourly_points,
                monthly_ev_kwh=ev_monthly_kwh_eff,
                charger_power_kw=potencia_cargador_kw,
                baseline_max_p2_kw=base_obs_p2,
            )
            warnings.extend(ev_inject_warnings)
        else:
            ev_home_charging_kwh = round_eur(
                ev_monthly_kwh_eff * (Decimal(billing_days) / Decimal("30"))
            )
            invoice_p3_kwh = (invoice_p3_kwh or Decimal("0")) + ev_home_charging_kwh
        assumptions.append(
            f"Recarga doméstica EV en P3 valle: +{ev_home_charging_kwh:.2f} kWh en {billing_days} "
            f"días (~{ev_monthly_km_eff:.0f} km/mes x {resolved_ev_cons:.1f} kWh/100km, origen: "
            f"{ev_cons_src})."
        )
    if bateria_virtual:
        assumptions.append(
            "Batería virtual comercial: cuota mensual ex-IVA gravada al tipo general de servicios "
            "y excedentes sobrantes valorados al precio de excedentes de cada tarifa aplicados "
            "como descuento sobre el total de factura hasta 0,00 EUR."
        )

    database = db or LocalDatabase()
    _persist_private_inputs(
        db=database,
        cups=resolved_cups,
        postal_code=resolved_cp,
        territory=territory,
        p1_kw=p1_kw,
        p2_kw=p2_kw,
        qr_invoice=qr_invoice,
        hourly_points=hourly_ds.points if hourly_ds is not None else None,
        maximeter_ds=maximeter_ds,
    )

    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError
    from peseta_cli.clients.ree import PvpcFetchResult, ReePvpcClient, resolve_ree_geo

    explicit_terr_for_ree = (
        cli_territory_name
        if cli_territory_name is not None
        else (
            profile_snap.profile.territorio
            if (postal_code is None and qr_invoice is None and pdf_invoice is None)
            else None
        )
    )
    geo_id, geo_limit = resolve_ree_geo(
        territory=territory,
        postal_code=resolved_cp,
        explicit_territory=explicit_terr_for_ree,
    )
    assumptions.append(f"Precio PVPC consultado con REE geo_id={geo_id} ({geo_limit}).")
    if vps_client is not None:
        active_vps: VpsClient | None = vps_client
    elif not offline and (
        os.environ.get("PESETA_API_URL", "").strip() or "peseta_cli.clients.vps" in sys.modules
    ):
        from peseta_cli.clients.vps import VpsClient

        active_vps = VpsClient.from_env()
    else:
        active_vps = None
    degraded_mode = False
    pvpc_fetch: PvpcFetchResult | None = None

    curated = load_curated_catalog()
    market_tariffs: list[ElectricityTariff] = curated.tariffs
    cnmc_source_label = f"{curated.source}:{curated.version}"
    catalog_source: CatalogSource = "curated_fallback"
    catalog_updated_at: datetime | None = datetime(
        curated.updated_at.year,
        curated.updated_at.month,
        curated.updated_at.day,
        tzinfo=UTC,
    )

    if active_vps is not None and not offline:
        vps_pvpc_outcome: tuple[list[HourlyPricePoint], datetime | None, list[str]] | Exception
        vps_elec_outcome: (
            tuple[str, CatalogSource, list[ElectricityTariff], datetime | None, list[str]]
            | Exception
        )

        def _fetch_vps_pvpc() -> tuple[list[HourlyPricePoint], datetime | None, list[str]]:
            return active_vps.get_pvpc(start_date, end_date, geo_id=geo_id)

        def _fetch_vps_elec() -> tuple[
            str, CatalogSource, list[ElectricityTariff], datetime | None, list[str]
        ]:
            return active_vps.get_electricity_tariffs()

        with ThreadPoolExecutor(max_workers=2) as pool:
            pvpc_fut = pool.submit(_fetch_vps_pvpc)
            elec_fut = pool.submit(_fetch_vps_elec)
            try:
                vps_pvpc_outcome = pvpc_fut.result()
            except (VpsRateLimitedError, VpsUnavailableError) as exc:
                vps_pvpc_outcome = exc
            try:
                vps_elec_outcome = elec_fut.result()
            except (VpsRateLimitedError, VpsUnavailableError) as exc:
                vps_elec_outcome = exc

        if isinstance(vps_pvpc_outcome, VpsRateLimitedError):
            degraded_mode = True
            retry_txt = (
                f" Reintenta en {vps_pvpc_outcome.retry_after_seconds} s."
                if vps_pvpc_outcome.retry_after_seconds is not None
                else ""
            )
            warnings.append(
                f"Límite de peticiones en VPS para PVPC (HTTP 429).{retry_txt} "
                "Degradando a apidatos.ree.es / caché SQLite."
            )
        elif isinstance(vps_pvpc_outcome, VpsUnavailableError):
            degraded_mode = True
            warnings.append(
                f"VPS no disponible para PVPC ({vps_pvpc_outcome}); "
                "degradando a apidatos.ree.es / caché SQLite."
            )
        else:
            vps_prices, vps_fresh, vps_warnings = vps_pvpc_outcome
            if vps_prices:
                database.upsert_pvpc_prices(geo_id, vps_prices, fetched_at=vps_fresh)
                pvpc_fetch = PvpcFetchResult(
                    prices=vps_prices,
                    source="vps:/v1/pvpc",
                    degraded_mode=False,
                    data_freshness=vps_fresh,
                    warnings=vps_warnings,
                )
            else:
                warnings.extend(vps_warnings)

        if pvpc_fetch is None:
            client = ree_client or ReePvpcClient(db=database)
            pvpc_fetch = client.fetch_pvpc(
                start_date,
                end_date,
                territory=territory,
                postal_code=resolved_cp,
                explicit_territory=explicit_terr_for_ree,
                offline=offline,
            )
            degraded_mode = degraded_mode or pvpc_fetch.degraded_mode

        warnings.extend(pvpc_fetch.warnings)

        load_local_catalog = False
        if isinstance(vps_elec_outcome, VpsRateLimitedError):
            degraded_mode = True
            load_local_catalog = True
            retry_txt = (
                f" Reintenta en {vps_elec_outcome.retry_after_seconds} s."
                if vps_elec_outcome.retry_after_seconds is not None
                else ""
            )
            warnings.append(
                f"Límite de peticiones en VPS para tarifas CNMC (HTTP 429).{retry_txt} "
                "Usando caché local o catálogo curado."
            )
        elif isinstance(vps_elec_outcome, VpsUnavailableError):
            degraded_mode = True
            load_local_catalog = True
            warnings.append(
                f"VPS no disponible para tarifas CNMC ({vps_elec_outcome}); "
                "usando caché local o catálogo curado."
            )
        else:
            snap_id, vps_cat_src, vps_tariffs, cnmc_fresh, cnmc_warnings = vps_elec_outcome
            if vps_tariffs:
                tariff_json = TypeAdapter(list[ElectricityTariff]).dump_json(vps_tariffs).decode()
                database.save_cnmc_lkg_snapshot(snap_id, tariff_json, fetched_at=cnmc_fresh)
                database.save_catalog_cache(
                    "electricity",
                    snapshot_id=snap_id,
                    catalog_source=vps_cat_src,
                    payload_json=tariff_json,
                    fetched_at=cnmc_fresh,
                )
                market_tariffs = vps_tariffs
                cnmc_source_label = (
                    f"vps:cnmc_lkg:{snap_id}"
                    if vps_cat_src == "vps_lkg"
                    else f"vps:{vps_cat_src}:{snap_id}"
                )
                catalog_source = vps_cat_src
                catalog_updated_at = cnmc_fresh or catalog_updated_at
            warnings.extend(cnmc_warnings)

        if load_local_catalog:
            cached_cat = database.get_stale_catalog_cache("electricity")
            if cached_cat is not None:
                snap_id, _, cached_at, raw_lkg_json = cached_cat
                market_tariffs = TypeAdapter(list[ElectricityTariff]).validate_json(raw_lkg_json)
                cnmc_source_label = f"sqlite:vps_lkg:{snap_id}"
                catalog_source = "vps_lkg"
                catalog_updated_at = cached_at
            else:
                cached_lkg = database.get_active_cnmc_lkg()
                if cached_lkg is not None:
                    snap_id, cached_at, raw_lkg_json = cached_lkg
                    market_tariffs = TypeAdapter(list[ElectricityTariff]).validate_json(
                        raw_lkg_json
                    )
                    cnmc_source_label = f"sqlite:cnmc_lkg:{snap_id}"
                    catalog_source = "vps_lkg"
                    catalog_updated_at = cached_at
    elif offline:
        client = ree_client or ReePvpcClient(db=database)
        pvpc_fetch = client.fetch_pvpc(
            start_date,
            end_date,
            territory=territory,
            postal_code=resolved_cp,
            explicit_territory=explicit_terr_for_ree,
            offline=True,
        )
        degraded_mode = degraded_mode or pvpc_fetch.degraded_mode
        warnings.extend(pvpc_fetch.warnings)

        cached_cat = database.get_stale_catalog_cache("electricity")
        if cached_cat is not None:
            snap_id, cached_src, cached_at, raw_lkg_json = cached_cat
            market_tariffs = TypeAdapter(list[ElectricityTariff]).validate_json(raw_lkg_json)
            if cached_src == "cnmc_mirror":
                cnmc_source_label = f"sqlite:mirror:github_cnmc_snapshot:{snap_id}"
                catalog_source = "cnmc_mirror"
                degraded_mode = True
                warnings.append(
                    f"Modo offline: usando snapshot espejo diario CNMC de GitHub ({snap_id}) "
                    "en caché local."
                )
            else:
                norm_cat_src: CatalogSource = (
                    "cnmc_live" if cached_src == "cnmc_live" else "vps_lkg"
                )
                cnmc_source_label = f"sqlite:{norm_cat_src}:{snap_id}"
                catalog_source = norm_cat_src
            catalog_updated_at = cached_at
        else:
            cached_lkg = database.get_active_cnmc_lkg()
            if cached_lkg is not None:
                snap_id, cached_at, raw_lkg_json = cached_lkg
                market_tariffs = TypeAdapter(list[ElectricityTariff]).validate_json(raw_lkg_json)
                cnmc_source_label = f"sqlite:cnmc_lkg:{snap_id}"
                catalog_source = "vps_lkg"
                catalog_updated_at = cached_at
    else:
        from peseta_cli.clients.cnmc import CnmcPublicClient

        # Ejecuta red de REE y CNMC en paralelo evitando escrituras SQLite concurrentes.
        local_ree_for_db = ree_client or ReePvpcClient(db=database)
        local_cnmc_for_db = cnmc_client or CnmcPublicClient(db=database)
        ree_worker = ree_client if ree_client is not None else ReePvpcClient(db=None)
        cnmc_worker = cnmc_client if cnmc_client is not None else CnmcPublicClient(db=None)
        fetch_now = datetime.now(UTC)

        need_ree_http = ree_client is not None
        if ree_client is None:
            pvpc_cached_check = local_ree_for_db.fetch_pvpc(
                start_date,
                end_date,
                territory=territory,
                postal_code=resolved_cp,
                explicit_territory=explicit_terr_for_ree,
                offline=True,
                now_utc=fetch_now,
            )
            if not pvpc_cached_check.degraded_mode:
                pvpc_fetch = pvpc_cached_check
            else:
                need_ree_http = True

        cnmc_prefetched: tuple[Any, list[str], bool] | None = None
        need_cnmc_http = cnmc_client is not None
        if cnmc_client is None:
            fresh_cnmc = local_cnmc_for_db._load_fresh_electricity(fetch_now)
            if fresh_cnmc is not None:
                cnmc_prefetched = (
                    fresh_cnmc,
                    list(fresh_cnmc.warnings),
                    fresh_cnmc.degraded_mode,
                )
            else:
                need_cnmc_http = True

        def _fetch_ree_worker() -> PvpcFetchResult:
            return ree_worker.fetch_pvpc(
                start_date,
                end_date,
                territory=territory,
                postal_code=resolved_cp,
                explicit_territory=explicit_terr_for_ree,
                offline=False,
                now_utc=fetch_now,
            )

        def _fetch_cnmc_worker() -> tuple[Any, list[str], bool]:
            return cnmc_worker.fetch_electricity_tariffs(offline=False, now_utc=fetch_now)

        if need_ree_http and need_cnmc_http:
            with ThreadPoolExecutor(max_workers=2) as pool:
                ree_fut = pool.submit(_fetch_ree_worker)
                cnmc_fut = pool.submit(_fetch_cnmc_worker)
                pvpc_fetch = ree_fut.result()
                cnmc_res, cnmc_warns, cnmc_degraded = cnmc_fut.result()
        else:
            if need_ree_http:
                pvpc_fetch = _fetch_ree_worker()
            if need_cnmc_http:
                cnmc_res, cnmc_warns, cnmc_degraded = _fetch_cnmc_worker()
            else:
                assert cnmc_prefetched is not None
                cnmc_res, cnmc_warns, cnmc_degraded = cnmc_prefetched

        assert pvpc_fetch is not None
        if ree_client is None and need_ree_http:
            if (
                pvpc_fetch.source in {"apidatos.ree.es", "mirror:github_pvpc_snapshot"}
                and pvpc_fetch.prices
            ):
                pvpc_fresh_dt = pvpc_fetch.data_freshness or fetch_now
                database.upsert_pvpc_prices(
                    geo_id,
                    pvpc_fetch.prices,
                    fetched_at=pvpc_fresh_dt,
                )
                database.save_catalog_cache(
                    f"pvpc_meta:{geo_id}",
                    snapshot_id=f"pvpc-{pvpc_fresh_dt.date().isoformat()}",
                    catalog_source=(
                        "ree_mirror" if pvpc_fetch.source.startswith("mirror:") else "ree_live"
                    ),
                    payload_json="{}",
                    fetched_at=pvpc_fresh_dt,
                )
            elif pvpc_fetch.degraded_mode:
                stale_map = {pt.ts_utc: pt for pt in pvpc_fetch.prices}
                reason = (
                    pvpc_fetch.warnings[0]
                    if pvpc_fetch.warnings
                    else "Error al consultar apidatos.ree.es."
                )
                pvpc_fetch = local_ree_for_db._fallback_from_stale(
                    geo_id=geo_id,
                    geo_limit=geo_limit,
                    start_date=start_date,
                    end_date=end_date,
                    cached_map=stale_map,
                    reason=reason,
                )

        if cnmc_client is None and need_cnmc_http:
            if cnmc_res is not None and cnmc_res.tariffs:
                is_mirror_src = cnmc_res.source.startswith("mirror:")
                cat_fetched_at = (
                    cnmc_res.data_freshness
                    if is_mirror_src and cnmc_res.data_freshness
                    else fetch_now
                )
                if is_mirror_src:
                    tail_snap = cnmc_res.source.rsplit(":", 1)[-1].strip()
                    snap_id = tail_snap or f"cnmc-{cat_fetched_at.date().isoformat()}"
                    stored_cat_src = "cnmc_mirror"
                else:
                    madrid_day = fetch_now.astimezone(MADRID_TZ).date()
                    snap_id = f"cnmc-{madrid_day.isoformat()}"
                    stored_cat_src = "cnmc_live"
                if len(cnmc_res.tariffs) >= 5:
                    elec_json = (
                        TypeAdapter(list[ElectricityTariff])
                        .dump_json(cnmc_res.tariffs, exclude_none=True, exclude_defaults=True)
                        .decode("utf-8")
                    )
                    database.save_catalog_cache(
                        "electricity",
                        snapshot_id=snap_id,
                        catalog_source=stored_cat_src,
                        payload_json=elec_json,
                        fetched_at=cat_fetched_at,
                    )
            elif cnmc_degraded:
                warn = cnmc_warns[0] if cnmc_warns else "API pública CNMC no disponible."
                stale_cnmc = local_cnmc_for_db._load_stale_electricity(warning=warn)
                if stale_cnmc is not None:
                    cnmc_res = stale_cnmc
                    cnmc_warns = stale_cnmc.warnings

        degraded_mode = degraded_mode or pvpc_fetch.degraded_mode
        warnings.extend(pvpc_fetch.warnings)
        warnings.extend(cnmc_warns)
        degraded_mode = degraded_mode or cnmc_degraded
        if cnmc_res is not None and cnmc_res.tariffs:
            market_tariffs = cnmc_res.tariffs
            cnmc_source_label = cnmc_res.source
            catalog_source = cnmc_res.catalog_source
            catalog_updated_at = cnmc_res.data_freshness or catalog_updated_at

    user_terr_label = resolve_territory_label(
        postal_code=resolved_cp,
        territory=explicit_terr_for_ree or territory,
    )
    if not incluir_locales:
        kept_market: list[ElectricityTariff] = []
        filtered_out_local = 0
        for tariff in market_tariffs:
            if is_offer_allowed_for_location(
                is_local_only=tariff.is_local_only,
                territorial_scope=tariff.territorial_scope,
                allowed_territories=tariff.allowed_territories,
                allowed_provinces=tariff.allowed_provinces,
                postal_code=resolved_cp,
                territory_label=user_terr_label,
            ):
                kept_market.append(tariff)
            else:
                filtered_out_local += 1
        market_tariffs = kept_market
        if filtered_out_local > 0:
            assumptions.append(
                f"Filtro territorial (CP {resolved_cp} / {user_terr_label}): "
                f"{filtered_out_local} oferta(s) local(es)/restringida(s) excluida(s) "
                "(usa --incluir-locales para incluirlas)."
            )

    tariffs_to_compare: list[ElectricityTariff] = []
    hourly_prices: list[HourlyPricePoint] | None = None

    if hourly_ds is not None:
        if pvpc_fetch.prices:
            hourly_prices = pvpc_fetch.prices
            tariffs_to_compare.append(_PVPC_REGULATED_TARIFF)
        else:
            degraded_mode = True
            warnings.append(
                "No se pudo simular PVPC horario al no disponer de precios de REE ni caché."
            )
        tariffs_to_compare.extend(market_tariffs)
    else:
        if pvpc_fetch.prices:
            avg_p1, avg_p2, avg_p3 = _mean_pvpc_by_period(pvpc_fetch.prices)
            tariffs_to_compare.append(
                _PVPC_REGULATED_TARIFF.model_copy(
                    update={
                        "energy_p1_eur_kwh": avg_p1,
                        "energy_p2_eur_kwh": avg_p2,
                        "energy_p3_eur_kwh": avg_p3,
                    }
                )
            )
            warnings.append(
                "PVPC estimado con promedios horarios oficiales del periodo al no disponer de "
                "curva horaria Datadis."
            )
        else:
            degraded_mode = True
        tariffs_to_compare.extend(market_tariffs)

    baseline_sim: BillSimulationResult | None = None
    has_invoice_data = qr_invoice is not None or pdf_invoice is not None
    has_aggregated_kwh = has_invoice_data or input_mode == "manual"
    invoice_label = "QR CNMC" if qr_invoice is not None else f"PDF AI ({pdf_ai_source})"
    ev_overrides_bill = ev_home_charging_kwh > Decimal("0") and (
        has_invoice_data or current_bill_eur is not None
    )
    if has_invoice_data and hourly_ds is None and not ev_overrides_bill:
        assert invoice_billed_total is not None
        baseline_total = invoice_billed_total
        assumptions.append(
            f"Importe base tomado directamente de la factura {invoice_label}; las ofertas de "
            "mercado libre provienen del catálogo curado local."
        )
    elif (
        has_invoice_data
        and invoice_billed_total is not None
        and invoice_start is not None
        and invoice_end is not None
        and (start_date, end_date) == (invoice_start, invoice_end)
        and not ev_overrides_bill
    ):
        baseline_total = invoice_billed_total
        assumptions.append(
            f"Importe base tomado de la factura {invoice_label} y consumo simulado "
            "con curva Datadis."
        )
    elif current_bill_eur is not None and not ev_overrides_bill:
        baseline_total = round_eur(current_bill_eur)
        assumptions.append("Importe base indicado manualmente mediante --importe-actual.")
    else:
        if ev_overrides_bill:
            orig_ref = (
                invoice_billed_total
                if has_invoice_data and invoice_billed_total is not None
                else current_bill_eur
            )
            orig_note = f" ({orig_ref:.2f} EUR)" if orig_ref is not None else ""
            warnings.append(
                f"El importe base aportado{orig_note} no incluye los "
                f"+{ev_home_charging_kwh:.2f} kWh de recarga EV doméstica; se recalcula la base "
                "con la tarifa de referencia incluyendo el EV para comparar en igualdad de "
                "condiciones."
            )
        ref_tariff = tariffs_to_compare[0]
        baseline_sim = simulate_bill(
            tariff=ref_tariff,
            start_date=start_date,
            end_date=end_date,
            contracted_power_p1_kw=p1_kw,
            contracted_power_p2_kw=p2_kw,
            territory=territory,
            hourly_consumption=effective_hourly_points,
            hourly_prices=hourly_prices,
            consumption_p1_kwh=invoice_p1_kwh if has_aggregated_kwh else None,
            consumption_p2_kwh=invoice_p2_kwh if has_aggregated_kwh else None,
            consumption_p3_kwh=invoice_p3_kwh if has_aggregated_kwh else None,
            bono_social_active=invoice_bs_active,
            bono_social_discount_rate=invoice_bs_discount,
            bono_social_severe=invoice_bs_severe,
            surplus_kwh=excedentes_kwh,
            virtual_battery=bateria_virtual,
            virtual_battery_fee_eur_month=cuota_bateria_virtual_eur_mes,
        )
        baseline_total = round_eur(baseline_sim.total_eur)
        assumptions.append(
            "Sin importe de factura comparable para el periodo; "
            f"referencia base '{ref_tariff.offer_id}'."
        )

    tariffs_to_compare = [
        t
        for t in tariffs_to_compare
        if (not sin_permanencia or t.permanence_months == 0)
        and (not solo_regulada or t.mode == "pvpc")
    ]
    if not tariffs_to_compare:
        raise ElectricityError(
            "Ninguna tarifa eléctrica disponible cumple los filtros "
            "(--sin-permanencia / --solo-regulada)."
        )

    effective_maximeter_peaks = (
        maximeter_ds.peaks
        if maximeter_ds is not None
        else (
            hourly_ds.quarter_hourly_peaks if hourly_ds and hourly_ds.quarter_hourly_peaks else None
        )
    )
    report, ordered_sims = compare_tariffs_with_simulations(
        baseline_total_eur=baseline_total,
        tariffs=tariffs_to_compare,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=p1_kw,
        contracted_power_p2_kw=p2_kw,
        territory=territory,
        consumption_p1_kwh=(invoice_p1_kwh if (has_aggregated_kwh and not hourly_ds) else None),
        consumption_p2_kwh=(invoice_p2_kwh if (has_aggregated_kwh and not hourly_ds) else None),
        consumption_p3_kwh=(invoice_p3_kwh if (has_aggregated_kwh and not hourly_ds) else None),
        hourly_consumption=effective_hourly_points,
        hourly_prices=hourly_prices,
        maximeter_peaks=effective_maximeter_peaks,
        meter_rental_eur=invoice_meter_rental,
        bono_social_active=invoice_bs_active,
        bono_social_discount_rate=invoice_bs_discount,
        bono_social_severe=invoice_bs_severe,
        surplus_kwh=excedentes_kwh,
        virtual_battery=bateria_virtual,
        virtual_battery_fee_eur_month=cuota_bateria_virtual_eur_mes,
    )
    simulations_by_offer: dict[str, BillSimulationResult] = {}
    for sim in ordered_sims:
        simulations_by_offer.setdefault(sim.tariff_id, sim)
    best_sim = ordered_sims[0] if ordered_sims else None
    if len(report.comparisons) > top_n:
        report = report.model_copy(update={"comparisons": report.comparisons[:top_n]})

    power_optimization = None
    if hourly_ds is not None or maximeter_ds is not None:
        ref_power_tariff = next(
            (
                t
                for t in tariffs_to_compare
                if best_sim is not None
                and t.offer_id == best_sim.tariff_id
                and t.marketer == best_sim.marketer
                and t.tariff_name == best_sim.tariff_name
                and t.mode == best_sim.mode
            ),
            tariffs_to_compare[0],
        )
        opt_granularity: CsvGranularity
        opt_distributor: DistributorFormat
        if maximeter_ds is not None:
            opt_granularity = "quarter_hourly"
            opt_distributor = "datadis"
            opt_obs_p1 = maximeter_ds.max_p1_kw
            opt_obs_p2 = maximeter_ds.max_p2_kw
        else:
            assert hourly_ds is not None
            opt_granularity = hourly_ds.granularity
            opt_distributor = hourly_ds.distributor
            opt_obs_p1 = hourly_ds.observed_max_p1_kw
            opt_obs_p2 = hourly_ds.observed_max_p2_kw
        if ev_projected_p2_kw is not None and ev_monthly_kwh_eff > Decimal("0"):
            opt_obs_p2 = max(opt_obs_p2, ev_projected_p2_kw)
            assumptions.append(
                "La optimización de potencia P2 incorpora el pico nocturno EV simulado "
                f"({ev_projected_p2_kw:.2f} kW)."
            )
        power_optimization = optimize_contracted_power(
            current_p1_kw=p1_kw,
            current_p2_kw=p2_kw,
            observed_max_p1_kw=opt_obs_p1,
            observed_max_p2_kw=opt_obs_p2,
            power_p1_eur_kw_year=ref_power_tariff.power_p1_eur_kw_year,
            power_p2_eur_kw_year=ref_power_tariff.power_p2_eur_kw_year,
            granularity=opt_granularity,
            distributor=opt_distributor,
            territory=territory,
            reference_date=end_date,
            safety_margin_pct=power_margin_pct,
            reference_tariff_name=f"{ref_power_tariff.marketer} — {ref_power_tariff.tariff_name}",
            regulated_power_p1_eur_kw_year=_PVPC_REGULATED_TARIFF.power_p1_eur_kw_year,
            regulated_power_p2_eur_kw_year=_PVPC_REGULATED_TARIFF.power_p2_eur_kw_year,
        )
        synced_power_rec = report.power_recommendation.model_copy(
            update={
                "recommended_p1_kw": power_optimization.recommended_p1_kw,
                "recommended_p2_kw": power_optimization.recommended_p2_kw,
                "observed_max_p1_kw": power_optimization.observed_max_p1_kw,
                "observed_max_p2_kw": power_optimization.observed_max_p2_kw,
                "confidence": power_optimization.confidence,
                "estimated_annual_savings_eur": power_optimization.annual_savings_eur,
                "warnings": list(power_optimization.warnings),
            }
        )
        report = report.model_copy(update={"power_recommendation": synced_power_rec})
        assumptions.extend(power_optimization.assumptions)

    best_tariff_for_sim = (
        next(
            (
                t
                for t in tariffs_to_compare
                if best_sim is not None
                and t.offer_id == best_sim.tariff_id
                and t.marketer == best_sim.marketer
                and t.tariff_name == best_sim.tariff_name
                and t.mode == best_sim.mode
            ),
            None,
        )
        or tariffs_to_compare[0]
    )
    ev_charging_sim: EvHourlyChargingSimulation | None = None
    if (
        hourly_ds is not None
        and ev_monthly_kwh_eff > Decimal("0")
        and ev_projected_p2_kw is not None
    ):
        ev_p3_rate = best_tariff_for_sim.energy_p3_eur_kwh
        if best_tariff_for_sim.mode == "pvpc" and hourly_prices:
            _, _, ev_p3_rate = _mean_pvpc_by_period(hourly_prices)
        base_obs_p2 = (
            maximeter_ds.max_p2_kw if maximeter_ds is not None else hourly_ds.observed_max_p2_kw
        )
        ev_charging_sim = build_ev_hourly_charging_simulation(
            monthly_ev_kwh=ev_monthly_kwh_eff,
            period_ev_kwh=ev_home_charging_kwh,
            monthly_ev_km=ev_monthly_km_eff,
            consumption_kwh_per_100km=resolved_ev_cons,
            charger_power_kw=potencia_cargador_kw,
            contracted_p1_kw=p1_kw,
            contracted_p2_kw=p2_kw,
            baseline_max_p2_kw=base_obs_p2,
            projected_max_p2_kw=ev_projected_p2_kw,
            p3_energy_eur_kwh=ev_p3_rate,
            p2_power_eur_kw_year=best_tariff_for_sim.power_p2_eur_kw_year,
            territory=territory,
            reference_date=end_date,
            extra_warnings=ev_inject_warnings,
        )
    solar_sim: SolarSelfConsumptionSimulation | None = None
    if hourly_ds is not None and placas_kwp > Decimal("0") and effective_hourly_points is not None:
        solar_sim = simulate_solar_self_consumption(
            effective_hourly_points,
            installed_kwp=placas_kwp,
            tariff=best_tariff_for_sim,
            territory=territory,
            postal_code=resolved_cp,
            solar_zone=zona_solar,
            surplus_price_eur_kwh=precio_excedente,
            install_cost_eur=coste_instalacion_solar_eur,
            battery_kwh=bateria_solar_kwh,
            virtual_battery=bateria_virtual,
            virtual_battery_fee_eur_month=cuota_bateria_virtual_eur_mes,
            hourly_prices=hourly_prices if best_tariff_for_sim.mode == "pvpc" else None,
        )
        assumptions.extend(solar_sim.assumptions)
        warnings.extend(solar_sim.warnings)
    if excedentes_kwh > Decimal("0") and best_sim is not None:
        best_tariff_obj = next(
            (t for t in tariffs_to_compare if t.offer_id == best_sim.tariff_id), None
        )
        applied_rate = (
            best_tariff_obj.surplus_compensation_eur_kwh
            if (
                best_tariff_obj is not None
                and best_tariff_obj.surplus_compensation_eur_kwh is not None
            )
            else DEFAULT_SURPLUS_COMPENSATION_EUR_KWH
        )
        rate_origin = (
            "tarifa CNMC"
            if (
                best_tariff_obj is not None
                and best_tariff_obj.surplus_compensation_eur_kwh is not None
            )
            else "referencia conservadora"
        )
        raw_val = round_eur(excedentes_kwh * applied_rate)
        cap_note = (
            f" (tope legal RD 244/2019 aplicado: limitado a "
            f"{best_sim.surplus_compensation_eur:.2f} EUR sobre término de energía)"
            if raw_val > best_sim.surplus_compensation_eur
            else ""
        )
        assumptions.append(
            f"Autoconsumo solar RD 244/2019: {excedentes_kwh:.2f} kWh de excedentes "
            f"a {applied_rate:.4f} EUR/kWh ({rate_origin}), valor bruto {raw_val:.2f} EUR, "
            f"compensación aplicada -{best_sim.surplus_compensation_eur:.2f} EUR{cap_note}."
        )
        if bateria_virtual and best_sim.mode != "pvpc":
            assumptions.append(
                f"Batería virtual comercial: cuota {best_sim.virtual_battery_fee_eur:.2f} EUR "
                f"(IVA incl.), crédito extra aplicado -{best_sim.virtual_battery_applied_eur:.2f} "
                f"EUR, hucha acumulada {best_sim.virtual_battery_wallet_credit_eur:.2f} EUR."
            )
    if invoice_bs_active and invoice_bs_discount > Decimal("0"):
        assumptions.append(
            "Bono social eléctrico (RD 897/2017): el descuento de consumidor vulnerable aplica "
            "exclusivamente a la tarifa regulada PVPC; las ofertas de mercado libre mantienen "
            "únicamente la financiación obligatoria."
        )

    _pvpc_detailed_warning = (
        "PVPC estimado con promedios horarios oficiales del periodo al no disponer de "
        "curva horaria Datadis."
    )
    _pvpc_generic_warning = (
        "PVPC simulado con precios medios por periodo al no disponer de curva horaria."
    )
    _old_hourly_warn = (
        "Recomendación de potencia ORIENTATIVA (solo consumo horario en kWh, sin CSV de "
        "maxímetro): los picos cuartohorarios ocultos pueden provocar el disparo del ICP."
    )
    filtered_report_warnings = [
        w
        for w in report.warnings
        if not (_pvpc_detailed_warning in warnings and w == _pvpc_generic_warning)
        and not (power_optimization is not None and w == _old_hourly_warn)
    ]
    all_warnings = list(dict.fromkeys([*warnings, *filtered_report_warnings]))
    data_freshness = pvpc_fetch.data_freshness or datetime(
        curated.updated_at.year,
        curated.updated_at.month,
        curated.updated_at.day,
        tzinfo=UTC,
    )

    territory_labels = {
        "PENINSULA_BALEARES": "Baleares" if geo_id == 8743 else "Península/Baleares",
        "CANARIAS": "Canarias",
        "CEUTA": "Ceuta",
        "MELILLA": "Melilla",
    }
    label_target = cups_masked or explicit_cp or territory_labels.get(territory, territory)

    output = ElectricitySimulationOutput(
        input_mode=input_mode,
        source=f"{cnmc_source_label} + ree:{pvpc_fetch.source}",
        catalog_source=catalog_source,
        catalog_updated_at=catalog_updated_at,
        degraded_mode=degraded_mode,
        data_freshness=data_freshness,
        cups_masked=cups_masked,
        territory=territory,
        ree_geo_id=geo_id,
        start_date=start_date,
        end_date=end_date,
        billing_days=billing_days,
        is_annual_projection=is_annual_projection,
        projection_note=projection_note,
        virtual_battery_enabled=bateria_virtual,
        ev_home_charging_kwh=ev_home_charging_kwh,
        ev_charging_simulation=ev_charging_sim,
        solar_simulation=solar_sim,
        baseline_simulation=baseline_sim,
        best_simulation=best_sim,
        report=report,
        power_optimization=power_optimization,
        assumptions=assumptions,
        warnings=all_warnings,
    )
    assert_no_pii(output.model_dump_json(), context="electricity simulation output")

    tariff_sav_annual = (
        max(Decimal("0.00"), report.best_offer.savings_annual_eur)
        if report.best_offer is not None
        else Decimal("0.00")
    )
    power_sav_annual = max(
        Decimal("0.00"), report.power_recommendation.estimated_annual_savings_eur
    )
    combined_sav_annual = tariff_sav_annual + power_sav_annual
    summary_payload = {
        "territory": territory,
        "ree_geo_id": geo_id,
        "billing_days": billing_days,
        "baseline_annualized_eur": str(report.baseline_annualized_eur),
        "best_offer_marketer": report.best_offer.marketer if report.best_offer else None,
        "best_offer_name": report.best_offer.tariff_name if report.best_offer else None,
        "best_offer_annual_eur": str(report.best_offer.annualized_eur)
        if report.best_offer
        else None,
        "tariff_savings_annual_eur": str(tariff_sav_annual),
        "power_savings_annual_eur": str(power_sav_annual),
        "power_confidence": report.power_recommendation.confidence,
        "surplus_kwh": str(best_sim.surplus_kwh) if best_sim is not None else "0.00",
        "surplus_compensation_eur": (
            str(best_sim.surplus_compensation_eur) if best_sim is not None else "0.00"
        ),
        "data_freshness": data_freshness.isoformat() if data_freshness else None,
    }
    database.save_recent_analysis(
        "luz",
        source=output.source,
        degraded_mode=output.degraded_mode,
        estimated_annual_savings_eur=combined_sav_annual,
        summary_label=(
            f"Luz 2.0TD ({territory_labels.get(territory, territory)}, "
            f"geo_id={geo_id}, {billing_days}d)"
        ),
        payload_json=json.dumps(summary_payload, separators=(",", ":"), ensure_ascii=False),
    )

    return ElectricitySimulationBundle(
        output=output,
        simulations_by_offer=simulations_by_offer,
        profile_label=f"Suministro 2.0TD ({label_target})",
    )
