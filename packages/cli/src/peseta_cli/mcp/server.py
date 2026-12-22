"""Servidor MCP (FastMCP stdio) con respuestas tipadas y puerta cero-PII."""

import logging
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, cast

from fastmcp import FastMCP
from pydantic import Field

from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.services.insurance import (
    run_insurance_audit,
    run_insurance_cancellation_letter,
    run_insurance_renewal_comparison,
)
from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
from peseta_core.electricity.simulator import ElectricitySimulationOutput
from peseta_core.fuel.models import FuelRouteOptimizationResult, normalize_fuel_type
from peseta_core.gas import DEFAULT_PCS_KWH_PER_M3, GasError, GasSimulationOutput
from peseta_core.insurance import (
    CancellationLetterResult,
    DeliveryChannel,
    InsuranceAuditResult,
    InsuranceError,
    InsuranceRenewalComparisonResult,
)
from peseta_core.models.mcp import McpToolResponse
from peseta_core.telco import TelcoOptimizationOutput, normalize_telco_networks


def _configure_stderr_logging() -> None:
    """Fuerza todo el logging a stderr para no contaminar el canal JSON-RPC en stdout."""
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def simulate_electricity_20td(
    demo: bool = False,
    qr_input: str | None = None,
    datadis_hourly_path: str | None = None,
    datadis_maximeter_path: str | None = None,
    kwh_p1: float | None = None,
    kwh_p2: float | None = None,
    kwh_p3: float | None = None,
    billing_days: int = 30,
    current_bill_eur: float | None = None,
    power_p1_kw: float | None = None,
    power_p2_kw: float | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    bono_social: str | None = None,
    no_permanence_only: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Simula ofertas eléctricas 2.0TD y potencia óptima devolviendo McpToolResponse sin PII."""
    bundle = run_electricity_simulation(
        demo=demo,
        qr_input=qr_input,
        datadis_hourly_path=Path(datadis_hourly_path) if datadis_hourly_path else None,
        datadis_maximeter_path=Path(datadis_maximeter_path) if datadis_maximeter_path else None,
        kwh_p1=Decimal(str(kwh_p1)) if kwh_p1 is not None else None,
        kwh_p2=Decimal(str(kwh_p2)) if kwh_p2 is not None else None,
        kwh_p3=Decimal(str(kwh_p3)) if kwh_p3 is not None else None,
        billing_days=billing_days,
        current_bill_eur=Decimal(str(current_bill_eur)) if current_bill_eur is not None else None,
        power_p1_kw=Decimal(str(power_p1_kw)) if power_p1_kw is not None else None,
        power_p2_kw=Decimal(str(power_p2_kw)) if power_p2_kw is not None else None,
        postal_code=postal_code,
        territorio=territory,
        bono_social=bono_social,
        sin_permanencia=no_permanence_only,
        offline=offline,
    )
    out = bundle.output
    response = McpToolResponse[ElectricitySimulationOutput](
        data=out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=out.assumptions,
        warnings=out.warnings,
    )
    return response.to_safe_dict()


def optimize_fuel_route(
    demo: bool = False,
    origin: str | None = None,
    destination: str | None = None,
    waypoints: list[str] | None = None,
    maps_url: str | None = None,
    fuel_type: str = "G95E5",
    liters: float = 40.0,
    consumption_l_per_100km: float = 6.5,
    remaining_range_km: float | None = None,
    time_value_eur_h: float = 0.0,
    offline: bool = False,
) -> dict[str, Any]:
    """Optimiza paradas de repostaje en ruta devolviendo McpToolResponse sin PII."""
    normalized_fuel = normalize_fuel_type(fuel_type)
    bundle = run_fuel_optimization(
        demo=demo,
        origin=origin,
        destination=destination,
        waypoints=waypoints,
        maps_url=maps_url,
        fuel_type=normalized_fuel,
        liters_to_refuel=Decimal(str(liters)),
        consumption_l_per_100km=Decimal(str(consumption_l_per_100km)),
        remaining_range_km=(
            Decimal(str(remaining_range_km)) if remaining_range_km is not None else None
        ),
        time_value_eur_h=Decimal(str(time_value_eur_h)),
        include_qr=False,
        offline=offline,
    )
    res = bundle.result
    response = McpToolResponse[FuelRouteOptimizationResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    )
    return response.to_safe_dict()


def audit_insurance_policies(
    demo: bool = False,
    current_pdf_path: str | None = None,
    quote_pdf_paths: list[str] | None = None,
    line_of_business: str = "AUTO",
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Audita póliza actual vs 1-3 presupuestos PDF devolviendo McpToolResponse sin PII."""
    bundle = run_insurance_audit(
        demo=demo,
        current_pdf=Path(current_pdf_path) if current_pdf_path else None,
        quote_pdfs=[Path(p) for p in quote_pdf_paths] if quote_pdf_paths else None,
        line_of_business=line_of_business,
        provider=provider,
        model=model,
    )
    res = bundle.result
    response = McpToolResponse[InsuranceAuditResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    )
    return response.to_safe_dict()


def simulate_gas_tur(
    demo: bool = False,
    qr_input: str | None = None,
    kwh: float | None = None,
    m3: float | None = None,
    pcs: float = float(DEFAULT_PCS_KWH_PER_M3),
    days: int = 60,
    start_date: str | None = None,
    end_date: str | None = None,
    toll: str | None = None,
    current_eur: float | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    no_permanence_only: bool = False,
    regulated_only: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Simula Gas Natural (QR CNMC, RL.1/RL.2/RL.3, TUR BOE e IEH) en McpToolResponse sin PII."""
    try:
        parsed_start = date.fromisoformat(start_date.strip()) if start_date else None
        parsed_end = date.fromisoformat(end_date.strip()) if end_date else None
    except ValueError as exc:
        raise GasError(f"Fecha inválida en simulate_gas_tur: {exc}") from exc

    bundle = run_gas_simulation(
        demo=demo,
        qr_input=qr_input,
        kwh=Decimal(str(kwh)) if kwh is not None else None,
        m3=Decimal(str(m3)) if m3 is not None else None,
        pcs=Decimal(str(pcs)),
        days=days,
        start_date=parsed_start,
        end_date=parsed_end,
        toll=toll,
        current_eur=Decimal(str(current_eur)) if current_eur is not None else None,
        postal_code=postal_code,
        territorio=territory,
        sin_permanencia=no_permanence_only,
        solo_regulada=regulated_only,
        offline=offline,
    )
    out = bundle.output
    response = McpToolResponse[GasSimulationOutput](
        data=out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=out.assumptions,
        warnings=out.warnings,
    )
    return response.to_safe_dict()


def optimize_telco_bundle(
    demo: bool = False,
    min_fiber_mbps: int = 600,
    mobile_lines: str = "50,100",
    needs_landline: bool = False,
    requires_5g: bool = False,
    no_permanence_only: bool = False,
    include_promos: bool = False,
    networks: list[str] | None = None,
    excluded_networks: list[str] | None = None,
    single_operator_only: bool = False,
    current_monthly_eur: float | None = None,
    top_n: int = 5,
    offline: bool = False,
) -> dict[str, Any]:
    """Optimiza combinaciones de fibra, fijo y líneas móviles devolviendo McpToolResponse."""
    out = run_telco_optimization(
        demo=demo,
        min_fiber_mbps=min_fiber_mbps,
        mobile_lines=parse_mobile_lines_spec(mobile_lines) if not demo else None,
        needs_landline=needs_landline,
        requires_5g=requires_5g,
        no_permanence_only=no_permanence_only,
        include_promos=include_promos,
        networks=normalize_telco_networks(networks) if networks else None,
        excluded_networks=(
            normalize_telco_networks(excluded_networks) if excluded_networks else None
        ),
        single_operator_only=single_operator_only,
        current_monthly_eur=(
            Decimal(str(current_monthly_eur)) if current_monthly_eur is not None else None
        ),
        top_n=top_n,
        offline=offline,
    )
    response = McpToolResponse[TelcoOptimizationOutput](
        data=out,
        data_freshness=out.catalog_updated_at,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=out.assumptions,
        warnings=out.warnings,
    )
    return response.to_safe_dict()


def compare_insurance_renewals(
    demo: bool = False,
    previous_pdf: Annotated[
        str | None,
        Field(description="Ruta a la póliza anterior (.pdf o .json sin PII)."),
    ] = None,
    current_pdf: Annotated[
        str | None,
        Field(description="Ruta a la oferta/póliza de renovación (.pdf o .json sin PII)."),
    ] = None,
    line_of_business: str = "auto",
    reference_date: str | None = None,
    notice_date: str | None = None,
) -> dict[str, Any]:
    """Compara renovación (.pdf o .json) frente a la póliza anterior sin PII (art. 22 LCS)."""
    ref_dt = date.fromisoformat(reference_date.strip()) if reference_date else None
    notice_dt = date.fromisoformat(notice_date.strip()) if notice_date else None
    result = run_insurance_renewal_comparison(
        demo=demo,
        previous_pdf=Path(previous_pdf) if previous_pdf else None,
        current_pdf=Path(current_pdf) if current_pdf else None,
        line=line_of_business,
        reference_date=ref_dt,
        notice_date=notice_dt,
    )
    response = McpToolResponse[InsuranceRenewalComparisonResult](
        data=result,
        data_freshness=datetime.now(UTC),
        source=result.source,
        degraded_mode=False,
        taxes_included=True,
        assumptions=result.assumptions,
        warnings=result.warnings,
    )
    return response.to_safe_dict()


def generate_cancellation_letter(
    demo: bool = False,
    expiry_date: str | None = None,
    insurer: str = "[NOMBRE_ASEGURADORA]",
    line_of_business: str = "auto",
    reference_date: str | None = None,
    notice_date: str | None = None,
    reason: str | None = None,
    delivery_channel: str = "burofax",
) -> dict[str, Any]:
    """Genera carta formal de baja de seguro (art. 22.2/22.3 LCS) en McpToolResponse sin PII."""
    valid_channels = {"burofax", "correo_electronico_certificado", "ambos"}
    if delivery_channel not in valid_channels:
        raise InsuranceError(
            f"Canal no válido: '{delivery_channel}'. Usa: "
            "burofax, correo_electronico_certificado o ambos."
        )
    ref_dt: date | None
    if demo:
        exp_dt = date(2027, 6, 30)
        ref_dt = date(2026, 5, 1)
        eff_insurer = "[NOMBRE_ASEGURADORA]"
    else:
        if not expiry_date:
            raise InsuranceError("Indica expiry_date (YYYY-MM-DD) o demo=True.")
        exp_dt = date.fromisoformat(expiry_date.strip())
        ref_dt = date.fromisoformat(reference_date.strip()) if reference_date else None
        eff_insurer = insurer
    notice_dt = date.fromisoformat(notice_date.strip()) if notice_date else None
    result, _ = run_insurance_cancellation_letter(
        insurer=eff_insurer,
        ramo=line_of_business,
        expiry_date=exp_dt,
        reference_date=ref_dt,
        notice_date=notice_dt,
        reason=reason,
        delivery_channel=cast("DeliveryChannel", delivery_channel),
        save_to=None,
    )
    response = McpToolResponse[CancellationLetterResult](
        data=result,
        data_freshness=datetime.now(UTC),
        source="demo.json" if demo else "local:art22_lcs",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "Plazos calculados por meses naturales conforme al art. 22 de la Ley 50/1980 (LCS).",
            "Borrador orientativo sin PII real; sustituye los marcadores entre corchetes en local.",
        ],
        warnings=result.warnings,
    )
    return response.to_safe_dict()


def create_mcp_server() -> FastMCP:
    """Construye la instancia de FastMCP con todas las tools registradas."""
    server = FastMCP("peseta")
    server.tool()(simulate_electricity_20td)
    server.tool()(optimize_fuel_route)
    server.tool()(audit_insurance_policies)
    server.tool()(simulate_gas_tur)
    server.tool()(optimize_telco_bundle)
    server.tool()(compare_insurance_renewals)
    server.tool()(generate_cancellation_letter)
    return server


def run_mcp_stdio_server() -> None:
    """Arranca el servidor MCP exclusivamente sobre transporte stdio."""
    _configure_stderr_logging()
    server = create_mcp_server()
    server.run(transport="stdio", show_banner=False)
