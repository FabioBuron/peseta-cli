"""Servidor MCP (FastMCP stdio) con respuestas tipadas y puerta cero-PII."""

import logging
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastmcp import FastMCP
from pydantic import Field

from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.services.insurance import (
    run_insurance_audit,
    run_insurance_cancellation_letter,
    run_insurance_renewal_comparison,
)
from peseta_cli.services.profile import (
    configure_profile,
    reset_profile,
    set_mcp_profile_policy,
    show_profile,
)
from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
from peseta_core.electricity.simulator import ElectricitySimulationOutput
from peseta_core.ev import EvRouteOptimizationResult
from peseta_core.fuel.models import FuelRouteOptimizationResult, normalize_fuel_type
from peseta_core.gas import DEFAULT_PCS_KWH_PER_M3, GasError, GasSimulationOutput
from peseta_core.insurance import (
    VALID_CANCELLATION_DOCUMENT_TYPES,
    CancellationLetterResult,
    DeliveryChannel,
    InsuranceAuditResult,
    InsuranceError,
    InsuranceRenewalComparisonResult,
)
from peseta_core.models.mcp import McpToolResponse
from peseta_core.profile import ProfileSnapshot, ProfileValidationError
from peseta_core.telco import (
    TelcoOptimizationOutput,
    normalize_streaming_services,
    normalize_telco_networks,
)

_ProfileMode = Literal["ask", "use_saved", "always", "new"]

_MCP_INSTRUCTIONS = (
    "Servidor MCP de peseta (local-first, cero PII). "
    "Dispone de gestión de perfil local mediante get_user_profile, save_user_profile y "
    "reset_user_profile. Antes de ejecutar simulaciones reales (luz, gas o ruta) cuando exista "
    "un perfil guardado con política 'ask', la tool devolverá action_required="
    "'choose_profile_mode': pregunta al usuario si quiere usar el perfil guardado solo esta vez "
    "(profile_mode='use_saved'), siempre (profile_mode='always') o usar datos nuevos "
    "(profile_mode='new'), y vuelve a invocar la tool con esa elección."
)


def _resolve_mcp_profile_decision(
    *,
    demo: bool,
    profile_mode: str | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Determina si aplicar el perfil guardado o pedir confirmación previa al usuario."""
    if demo:
        return False, None

    snap = show_profile()
    if not snap.persisted:
        if profile_mode == "always":
            set_mcp_profile_policy("always")
        elif profile_mode == "new":
            return False, None
        return False, None

    if profile_mode == "always":
        set_mcp_profile_policy("always")
        return True, None
    if profile_mode == "use_saved":
        return True, None
    if profile_mode == "new":
        return False, None

    should_ask = profile_mode == "ask" or (
        profile_mode is None and snap.mcp_profile_policy == "ask"
    )
    if should_ask:
        envelope = McpToolResponse[dict[str, Any]](
            data={
                "action_required": "choose_profile_mode",
                "message": (
                    "Existe un perfil guardado en peseta. Pregunta al usuario si quiere usarlo "
                    "solo esta vez, siempre, o usar datos nuevos."
                ),
                "saved_profile": snap.model_dump(mode="json"),
                "options": [
                    {
                        "profile_mode": "use_saved",
                        "label": "Usar perfil guardado solo esta vez",
                    },
                    {
                        "profile_mode": "always",
                        "label": "Usar perfil guardado siempre (no volver a preguntar)",
                    },
                    {
                        "profile_mode": "new",
                        "label": "Usar datos nuevos / ignorar perfil guardado",
                    },
                ],
                "hint": (
                    "Vuelve a invocar esta tool indicando profile_mode ('use_saved', 'always' "
                    "o 'new'), o llama a save_user_profile para crear/actualizar el perfil."
                ),
            },
            data_freshness=snap.updated_at or datetime.now(UTC),
            source="profile_confirmation_required",
            degraded_mode=False,
            taxes_included=True,
            assumptions=[
                "Confirmación solicitada porque existe un perfil local con política MCP 'ask'.",
            ],
            warnings=[],
        )
        return False, envelope.to_safe_dict()

    if snap.mcp_profile_policy == "always":
        return True, None
    return False, None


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
    power_margin_pct: float | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    bono_social: str | None = None,
    no_permanence_only: bool = False,
    include_local_offers: bool = False,
    surplus_kwh: float | None = None,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: float = 0.0,
    ev_monthly_km: float = 0.0,
    ev_consumption_kwh_100km: float | None = None,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Simula ofertas eléctricas 2.0TD y potencia óptima devolviendo McpToolResponse sin PII."""
    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=demo,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
    safe_csv_path: Path | None = None
    if datadis_hourly_path:
        from peseta_core.energy import validate_safe_csv_path

        safe_csv_path = validate_safe_csv_path(Path(datadis_hourly_path))
    bundle = run_electricity_simulation(
        demo=demo,
        qr_input=qr_input,
        datadis_hourly_path=safe_csv_path,
        datadis_maximeter_path=Path(datadis_maximeter_path) if datadis_maximeter_path else None,
        kwh_p1=Decimal(str(kwh_p1)) if kwh_p1 is not None else None,
        kwh_p2=Decimal(str(kwh_p2)) if kwh_p2 is not None else None,
        kwh_p3=Decimal(str(kwh_p3)) if kwh_p3 is not None else None,
        billing_days=billing_days,
        current_bill_eur=Decimal(str(current_bill_eur)) if current_bill_eur is not None else None,
        power_p1_kw=Decimal(str(power_p1_kw)) if power_p1_kw is not None else None,
        power_p2_kw=Decimal(str(power_p2_kw)) if power_p2_kw is not None else None,
        power_margin_pct=Decimal(str(power_margin_pct)) if power_margin_pct is not None else None,
        postal_code=postal_code,
        territorio=territory,
        bono_social=bono_social,
        sin_permanencia=no_permanence_only,
        incluir_locales=include_local_offers,
        excedentes_kwh=Decimal(str(surplus_kwh)) if surplus_kwh is not None else Decimal("0"),
        bateria_virtual=virtual_battery,
        cuota_bateria_virtual_eur_mes=Decimal(str(virtual_battery_fee_eur_month)),
        km_mensuales_ev=Decimal(str(ev_monthly_km)),
        consumo_ev_kwh_100km=(
            Decimal(str(ev_consumption_kwh_100km)) if ev_consumption_kwh_100km is not None else None
        ),
        offline=offline,
        use_profile=use_profile,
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


def analyze_electricity_csv(
    csv_path: Annotated[
        str,
        Field(
            description=(
                "Ruta local a CSV horario/cuartohorario (Datadis, i-DE, e-distribución, UFD "
                "o E-REDES; <= 25 MB, sin traversal '..'). Las columnas PII/CUPS se descartan."
            )
        ),
    ],
    power_p1_kw: float | None = None,
    power_p2_kw: float | None = None,
    power_margin_pct: float | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    bono_social: str | None = None,
    current_bill_eur: float | None = None,
    surplus_kwh: float | None = None,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: float = 0.0,
    ev_monthly_km: float = 0.0,
    ev_consumption_kwh_100km: float | None = None,
    no_permanence_only: bool = False,
    include_local_offers: bool = False,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Analiza un CSV eléctrico local (cero PII/CUPS) y optimiza tarifa y potencia P1/P2."""
    from peseta_core.energy import validate_safe_csv_path

    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=False,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
    safe_csv_path = validate_safe_csv_path(Path(csv_path))
    bundle = run_electricity_simulation(
        demo=False,
        datadis_hourly_path=safe_csv_path,
        current_bill_eur=Decimal(str(current_bill_eur)) if current_bill_eur is not None else None,
        power_p1_kw=Decimal(str(power_p1_kw)) if power_p1_kw is not None else None,
        power_p2_kw=Decimal(str(power_p2_kw)) if power_p2_kw is not None else None,
        power_margin_pct=Decimal(str(power_margin_pct)) if power_margin_pct is not None else None,
        postal_code=postal_code,
        territorio=territory,
        bono_social=bono_social,
        sin_permanencia=no_permanence_only,
        incluir_locales=include_local_offers,
        excedentes_kwh=Decimal(str(surplus_kwh)) if surplus_kwh is not None else Decimal("0"),
        bateria_virtual=virtual_battery,
        cuota_bateria_virtual_eur_mes=Decimal(str(virtual_battery_fee_eur_month)),
        km_mensuales_ev=Decimal(str(ev_monthly_km)),
        consumo_ev_kwh_100km=(
            Decimal(str(ev_consumption_kwh_100km)) if ev_consumption_kwh_100km is not None else None
        ),
        offline=offline,
        use_profile=use_profile,
    )
    out = bundle.output
    return McpToolResponse[ElectricitySimulationOutput](
        data=out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=out.assumptions,
        warnings=out.warnings,
    ).to_safe_dict()


def optimize_fuel_route(
    demo: bool = False,
    origin: Annotated[
        str | None,
        Field(
            description=("Origen de la ruta (ciudad, 'lat,lon' o enlace de lugar/pin Google Maps).")
        ),
    ] = None,
    destination: Annotated[
        str | None,
        Field(
            description=(
                "Destino de la ruta (ciudad, 'lat,lon', pin Google Maps o ruta móvil sin origen)."
            )
        ),
    ] = None,
    waypoints: list[str] | None = None,
    maps_url: Annotated[
        str | None,
        Field(
            description=(
                "Enlace oficial https:// corto o largo de Google Maps / Apple Maps "
                "(con protección anti-SSRF y cero persistencia de la URL cruda)."
            )
        ),
    ] = None,
    fuel_type: str | None = None,
    liters: float | None = None,
    consumption_l_per_100km: float | None = None,
    remaining_range_km: float | None = None,
    tank_capacity_l: float | None = None,
    initial_fuel_pct: float | None = None,
    reserve_margin_pct: int | None = None,
    arrival_fuel_pct: int | None = None,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: list[str] | None = None,
    exclude_brands: list[str] | None = None,
    brand_discounts: list[str] | None = None,
    ignore_discounts: bool = False,
    round_trip: bool = False,
    avoid_tolls: Annotated[
        bool | None,
        Field(
            description=(
                "Si es True, evita autopistas de peaje (Valhalla use_tolls=0). "
                "Si es False, permite peajes anulando el perfil. Si es None, usa el perfil."
            )
        ),
    ] = None,
    time_value_eur_h: float = 0.0,
    max_stops: int | None = None,
    stop_penalty_eur: float = 2.0,
    verify_detour: Annotated[
        bool,
        Field(
            description=(
                "Si es True, verifica desvío real y sentido de calzada en Valhalla "
                "(Branch-and-Bound, máx. 5 paradas con parada temprana, preferred_side='same') "
                "reutilizando la caché SQLite."
            )
        ),
    ] = False,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Optimiza paradas de repostaje en ruta devolviendo McpToolResponse sin PII."""
    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=demo,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
    normalized_fuel = normalize_fuel_type(fuel_type) if fuel_type is not None else None
    bundle = run_fuel_optimization(
        demo=demo,
        origin=origin,
        destination=destination,
        waypoints=waypoints,
        maps_url=maps_url,
        fuel_type=normalized_fuel,
        liters_to_refuel=Decimal(str(liters)) if liters is not None else None,
        consumption_l_per_100km=(
            Decimal(str(consumption_l_per_100km)) if consumption_l_per_100km is not None else None
        ),
        remaining_range_km=(
            Decimal(str(remaining_range_km)) if remaining_range_km is not None else None
        ),
        tank_capacity_l=Decimal(str(tank_capacity_l)) if tank_capacity_l is not None else None,
        initial_fuel_pct=Decimal(str(initial_fuel_pct)) if initial_fuel_pct is not None else None,
        reserve_margin_pct=reserve_margin_pct,
        arrival_fuel_pct=arrival_fuel_pct,
        exclude_low_cost=exclude_low_cost,
        major_brands_only=major_brands_only,
        include_brands=include_brands,
        exclude_brands=exclude_brands,
        brand_discounts=brand_discounts,
        ignore_discounts=ignore_discounts,
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        time_value_eur_h=Decimal(str(time_value_eur_h)),
        max_stops=max_stops,
        stop_penalty_eur=Decimal(str(stop_penalty_eur)),
        include_qr=False,
        offline=offline,
        verify_detour=verify_detour,
        use_profile=use_profile,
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


def find_nearby_fuel(
    location: Annotated[
        str | None,
        Field(
            description=("Ciudad, 'lat,lon' o enlace oficial https:// de lugar/pin de Google Maps.")
        ),
    ] = None,
    maps_url: Annotated[
        str | None,
        Field(
            description=(
                "Alternativa explícita para pasar una URL corta/larga de lugar/pin Google Maps."
            )
        ),
    ] = None,
    demo: bool = False,
    fuel_type: str | None = None,
    liters: float | None = None,
    radius_km: float = 10.0,
    consumption_l_per_100km: float | None = None,
    one_way_detour: bool = False,
    time_value_eur_h: float = 0.0,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: list[str] | None = None,
    exclude_brands: list[str] | None = None,
    brand_discounts: list[str] | None = None,
    ignore_discounts: bool = False,
    verify_detour: bool = False,
    top_n: int = 5,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Busca y rankea gasolineras cercanas con descuentos de fidelización y desvío 2x/1x."""
    from peseta_cli.services.fuel import run_nearby_fuel
    from peseta_core.fuel import MapUrlParseError, NearbyFuelResult

    if location and maps_url and location.strip() != maps_url.strip():
        raise MapUrlParseError(
            "Los parámetros 'location' y 'maps_url' no pueden contener valores distintos."
        )
    effective_location = location or maps_url

    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=demo,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
    normalized_fuel = normalize_fuel_type(fuel_type) if fuel_type is not None else None
    bundle = run_nearby_fuel(
        location_query=effective_location,
        demo=demo,
        fuel_type=normalized_fuel,
        liters_to_refuel=Decimal(str(liters)) if liters is not None else None,
        radius_km=Decimal(str(radius_km)),
        consumption_l_per_100km=(
            Decimal(str(consumption_l_per_100km)) if consumption_l_per_100km is not None else None
        ),
        one_way_detour=one_way_detour,
        time_value_eur_h=Decimal(str(time_value_eur_h)),
        exclude_low_cost=exclude_low_cost,
        major_brands_only=major_brands_only,
        include_brands=include_brands,
        exclude_brands=exclude_brands,
        brand_discounts=brand_discounts,
        ignore_discounts=ignore_discounts,
        verify_detour=verify_detour,
        top_n=top_n,
        include_qr=False,
        offline=offline,
        use_profile=use_profile,
    )
    res = bundle.result
    return McpToolResponse[NearbyFuelResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    ).to_safe_dict()


def optimize_ev_route(
    demo: bool = False,
    origin: Annotated[
        str | None,
        Field(
            description=(
                "Origen de la ruta EV (ciudad, 'lat,lon' o enlace de lugar/pin Google Maps)."
            )
        ),
    ] = None,
    destination: Annotated[
        str | None,
        Field(
            description=("Destino EV (ciudad, 'lat,lon', pin Google Maps o ruta móvil sin origen).")
        ),
    ] = None,
    waypoints: list[str] | None = None,
    maps_url: Annotated[
        str | None,
        Field(
            description=(
                "Enlace oficial https:// corto o largo de Google Maps / Apple Maps "
                "(con protección anti-SSRF y cero persistencia de la URL cruda)."
            )
        ),
    ] = None,
    bateria_kwh: float | None = None,
    consumo_ev_kwh_100km: float | None = None,
    potencia_max_dc_kw: float | None = None,
    soc_inicial_pct: float = 80.0,
    margen_llegada_pct: int | None = None,
    valor_tiempo_eur_h: float = 0.0,
    round_trip: bool = False,
    avoid_tolls: Annotated[
        bool | None,
        Field(
            description=(
                "Si es True, evita autopistas de peaje (Valhalla use_tolls=0). "
                "Si es False, permite peajes anulando el perfil. Si es None, usa el perfil."
            )
        ),
    ] = None,
    verify_detour: Annotated[
        bool,
        Field(
            description=(
                "Si es True, verifica desvío real y sentido de calzada en Valhalla "
                "(Branch-and-Bound EV, máx. 5 paradas, preferred_side='same')."
            )
        ),
    ] = False,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Optimiza ruta EV (0, 1 o múltiples paradas DC con curva por tramos) en McpToolResponse."""
    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=demo,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
    bundle = run_ev_route_optimization(
        demo=demo,
        origin=origin,
        destination=destination,
        waypoints=waypoints,
        maps_url=maps_url,
        bateria_kwh=Decimal(str(bateria_kwh)) if bateria_kwh is not None else None,
        consumo_ev_kwh_100km=(
            Decimal(str(consumo_ev_kwh_100km)) if consumo_ev_kwh_100km is not None else None
        ),
        potencia_max_dc_kw=(
            Decimal(str(potencia_max_dc_kw)) if potencia_max_dc_kw is not None else None
        ),
        soc_inicial_pct=Decimal(str(soc_inicial_pct)),
        margen_llegada_pct=margen_llegada_pct,
        valor_tiempo_eur_h=Decimal(str(valor_tiempo_eur_h)),
        round_trip=round_trip,
        avoid_tolls=avoid_tolls,
        include_qr=False,
        offline=offline,
        verify_detour=verify_detour,
        use_profile=use_profile,
    )
    res = bundle.result
    response = McpToolResponse[EvRouteOptimizationResult](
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
    include_local_offers: bool = False,
    offline: bool = False,
    profile_mode: Annotated[
        _ProfileMode | None,
        Field(
            description=(
                "Uso de perfil guardado: 'ask', 'use_saved', 'always' o 'new'. "
                "Si se omite, aplica la política guardada (default 'ask')."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Simula Gas Natural (QR CNMC, RL.1/RL.2/RL.3, TUR BOE e IEH) en McpToolResponse sin PII."""
    use_profile, prompt_env = _resolve_mcp_profile_decision(
        demo=demo,
        profile_mode=profile_mode,
    )
    if prompt_env is not None:
        return prompt_env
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
        incluir_locales=include_local_offers,
        offline=offline,
        use_profile=use_profile,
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
    include_historical: bool = False,
    networks: list[str] | None = None,
    excluded_networks: list[str] | None = None,
    single_operator_only: bool = False,
    streaming: Annotated[
        str | list[str] | None,
        Field(
            description=(
                "Servicios de streaming/TV a incluir en la comparativa: "
                "netflix, dazn, prime, max, disney, movistar_plus."
            )
        ),
    ] = None,
    current_monthly_eur: float | None = None,
    cancellation_penalty_eur: float | None = None,
    remaining_commitment_months: int | None = None,
    fixed_penalty: bool = False,
    top_n: int = 5,
    offline: bool = False,
) -> dict[str, Any]:
    """Optimiza combinaciones de fibra, fijo, móvil, streaming y permanencia en McpToolResponse."""
    out = run_telco_optimization(
        demo=demo,
        min_fiber_mbps=min_fiber_mbps,
        mobile_lines=parse_mobile_lines_spec(mobile_lines) if not demo else None,
        needs_landline=needs_landline,
        requires_5g=requires_5g,
        no_permanence_only=no_permanence_only,
        include_promos=include_promos,
        include_historical=include_historical,
        networks=normalize_telco_networks(networks) if networks else None,
        excluded_networks=(
            normalize_telco_networks(excluded_networks) if excluded_networks else None
        ),
        single_operator_only=single_operator_only,
        streaming_services=normalize_streaming_services(streaming) if streaming else None,
        current_monthly_eur=(
            Decimal(str(current_monthly_eur)) if current_monthly_eur is not None else None
        ),
        cancellation_penalty_eur=(
            Decimal(str(cancellation_penalty_eur)) if cancellation_penalty_eur is not None else None
        ),
        remaining_commitment_months=remaining_commitment_months,
        fixed_penalty=fixed_penalty,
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
    document_type: str = "baja",
    reference_date: str | None = None,
    notice_date: str | None = None,
    reason: str | None = None,
    delivery_channel: str = "burofax",
) -> dict[str, Any]:
    """Genera borrador de baja, oposición art. 22.3 LCS o reclamación DGSFP sin PII."""
    valid_channels = {"burofax", "correo_electronico_certificado", "ambos"}
    if delivery_channel not in valid_channels:
        raise InsuranceError(
            f"Canal no válido: '{delivery_channel}'. Usa: "
            "burofax, correo_electronico_certificado o ambos."
        )
    normalized_doc = document_type.strip().lower()
    if normalized_doc not in VALID_CANCELLATION_DOCUMENT_TYPES:
        raise InsuranceError(
            f"Tipo de escrito no válido: '{document_type}'. Usa: "
            "baja, oposicion-subida o reclamacion-dgsfp."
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
    extra_warnings: list[str] = []
    if notice_dt is not None:
        effective_ref = ref_dt or date.today()
        if notice_dt > effective_ref:
            extra_warnings.append(
                f"La fecha de aviso ({notice_dt.isoformat()}) es posterior a la fecha de "
                f"referencia ({effective_ref.isoformat()}); revisa la fecha real de notificación."
            )
    result, _ = run_insurance_cancellation_letter(
        insurer=eff_insurer,
        ramo=line_of_business,
        document_type=normalized_doc,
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
        warnings=[*result.warnings, *extra_warnings],
    )
    return response.to_safe_dict()


def get_user_profile() -> dict[str, Any]:
    """Devuelve el perfil local guardado (o valores de fábrica) y la política MCP sin PII."""
    snap = show_profile()
    response = McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=snap.updated_at or datetime.now(UTC),
        source="sqlite:user_profile" if snap.persisted else "factory_defaults",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "El perfil local no almacena PII (sin CUPS, DNI, IBAN ni direcciones).",
            "mcp_profile_policy controla el comportamiento: 'ask', 'always' o 'never'.",
        ],
        warnings=[],
    )
    return response.to_safe_dict()


def save_user_profile(
    territorio: str | None = None,
    bono_social: str | None = None,
    carburante: str | None = None,
    consumo_l_100km: float | None = None,
    litros_repostaje: float | None = None,
    potencia_p1_kw: float | None = None,
    potencia_p2_kw: float | None = None,
    bateria_kwh: float | None = None,
    consumo_ev_kwh_100km: float | None = None,
    potencia_max_dc_kw: float | None = None,
    margen_llegada_pct: int | None = None,
    deposito_litros: float | None = None,
    margen_reserva_pct: int | None = None,
    excluir_low_cost: bool | None = None,
    solo_primeras_marcas: bool | None = None,
    marcas_preferidas: list[str] | None = None,
    marcas_excluidas: list[str] | None = None,
    limpiar_marcas: bool = False,
    descuentos_marca: dict[str, str] | None = None,
    limpiar_descuentos: bool = False,
    avoid_tolls: bool | None = None,
    evitar_peajes: bool | None = None,
    mcp_profile_policy: str | None = None,
) -> dict[str, Any]:
    """Guarda parcialmente preferencias del usuario y/o política MCP en SQLite local sin PII."""
    if avoid_tolls is not None and evitar_peajes is not None and avoid_tolls != evitar_peajes:
        raise ProfileValidationError(
            "Conflicto entre 'avoid_tolls' y 'evitar_peajes' con valores distintos."
        )
    eff_evitar_peajes = avoid_tolls if avoid_tolls is not None else evitar_peajes
    snap = configure_profile(
        territorio=territorio,
        bono_social=bono_social,
        carburante=carburante,
        consumo_l_100km=Decimal(str(consumo_l_100km)) if consumo_l_100km is not None else None,
        litros_repostaje=Decimal(str(litros_repostaje)) if litros_repostaje is not None else None,
        potencia_p1_kw=Decimal(str(potencia_p1_kw)) if potencia_p1_kw is not None else None,
        potencia_p2_kw=Decimal(str(potencia_p2_kw)) if potencia_p2_kw is not None else None,
        bateria_kwh=Decimal(str(bateria_kwh)) if bateria_kwh is not None else None,
        consumo_ev_kwh_100km=(
            Decimal(str(consumo_ev_kwh_100km)) if consumo_ev_kwh_100km is not None else None
        ),
        potencia_max_dc_kw=(
            Decimal(str(potencia_max_dc_kw)) if potencia_max_dc_kw is not None else None
        ),
        margen_llegada_pct=margen_llegada_pct,
        deposito_litros=Decimal(str(deposito_litros)) if deposito_litros is not None else None,
        margen_reserva_pct=margen_reserva_pct,
        excluir_low_cost=excluir_low_cost,
        solo_primeras_marcas=solo_primeras_marcas,
        marcas_preferidas=marcas_preferidas,
        marcas_excluidas=marcas_excluidas,
        limpiar_marcas=limpiar_marcas,
        descuentos_marca=descuentos_marca,
        limpiar_descuentos=limpiar_descuentos,
        evitar_peajes=eff_evitar_peajes,
        mcp_profile_policy=mcp_profile_policy,
    )
    response = McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=snap.updated_at or datetime.now(UTC),
        source="sqlite:user_profile",
        degraded_mode=False,
        taxes_included=True,
        assumptions=["Preferencias persistidas en SQLite local sin PII."],
        warnings=[],
    )
    return response.to_safe_dict()


def reset_user_profile() -> dict[str, Any]:
    """Elimina el perfil guardado en SQLite y restaura valores de fábrica y política 'ask'."""
    snap = reset_profile()
    response = McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=datetime.now(UTC),
        source="factory_defaults",
        degraded_mode=False,
        taxes_included=True,
        assumptions=["Perfil restaurado a valores de fábrica y política MCP 'ask'."],
        warnings=[],
    )
    return response.to_safe_dict()


def generate_executive_report(demo: bool = False) -> dict[str, Any]:
    """Consolida el informe ejecutivo desde SQLite `recent_analyses` (o modo demo) sin PII."""
    from peseta_cli.services.report import generate_executive_report as _build_report
    from peseta_core.reporting import ReportJsonOutput

    report = _build_report(demo=demo)
    response = McpToolResponse[ReportJsonOutput](
        data=report,
        data_freshness=datetime.now(UTC),
        source="demo.json" if demo else "sqlite:recent_analyses",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "Suma anual recurrente: luz + gas + seguros + telco (excluye ruta por viaje).",
        ],
        warnings=(
            [f"Informe parcial; faltan verticales: {', '.join(report.missing_verticals)}."]
            if report.is_partial
            else []
        ),
    )
    return response.to_safe_dict()


def analyze_mortgage_bonuses(
    demo: bool = False,
    capital_eur: float | None = None,
    plazo_meses: int | None = None,
    tin_sin_bonificar_pct: float | None = None,
    productos: list[str] | None = None,
    estado_actual: Literal["bonificada", "sin_bonificar"] = "bonificada",
) -> dict[str, Any]:
    """Evalúa bonificaciones hipotecarias (óptimo exacto 2^k) en McpToolResponse."""
    from peseta_cli.services.mortgage import run_mortgage_bonuses
    from peseta_core.mortgage import MortgageBonusAnalysisResult

    res = run_mortgage_bonuses(
        demo=demo,
        capital_eur=Decimal(str(capital_eur)) if capital_eur is not None else None,
        plazo_meses=plazo_meses,
        tin_sin_bonificar_pct=(
            Decimal(str(tin_sin_bonificar_pct)) if tin_sin_bonificar_pct is not None else None
        ),
        product_specs=productos or [],
        current_status=estado_actual,
    )
    return McpToolResponse[MortgageBonusAnalysisResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    ).to_safe_dict()


def simulate_mortgage_prepayment(
    demo: bool = False,
    capital_pendiente_eur: float | None = None,
    tin_pct: float | None = None,
    plazo_meses: int | None = None,
    importe_amortizar_eur: float | None = None,
    tipo_hipoteca: Literal["variable", "fija"] = "variable",
    anios_transcurridos: int = 3,
    comision_pct: float | None = None,
    rendimiento_alternativo_pct: float | None = None,
) -> dict[str, Any]:
    """Simula amortización parcial (cuota vs plazo, LCCI Ley 5/2019 e IRPF ahorro)."""
    from peseta_cli.services.mortgage import run_mortgage_prepayment
    from peseta_core.mortgage import MortgagePrepaymentResult

    res = run_mortgage_prepayment(
        demo=demo,
        capital_pendiente_eur=(
            Decimal(str(capital_pendiente_eur)) if capital_pendiente_eur is not None else None
        ),
        tin_pct=Decimal(str(tin_pct)) if tin_pct is not None else None,
        plazo_meses=plazo_meses,
        importe_amortizar_eur=(
            Decimal(str(importe_amortizar_eur)) if importe_amortizar_eur is not None else None
        ),
        tipo_hipoteca=tipo_hipoteca,
        anios_transcurridos=anios_transcurridos,
        comision_pct=Decimal(str(comision_pct)) if comision_pct is not None else None,
        rendimiento_alternativo_pct=(
            Decimal(str(rendimiento_alternativo_pct))
            if rendimiento_alternativo_pct is not None
            else None
        ),
    )
    return McpToolResponse[MortgagePrepaymentResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    ).to_safe_dict()


def compare_mortgage_switch(
    demo: bool = False,
    capital_pendiente_eur: float | None = None,
    plazo_meses: int | None = None,
    modalidad_actual: Literal["variable", "fija"] = "variable",
    tin_actual_pct: float | None = None,
    diferencial_actual_pct: float | None = None,
    nueva_modalidad: Literal["fija", "mixta", "variable"] = "fija",
    nuevo_tin_pct: float | None = None,
    anios_fijos: int = 0,
    nuevo_diferencial_pct: float | None = None,
    euribor_pct: float | None = None,
    anios_transcurridos: int = 3,
    tasacion_eur: float = 350.0,
    comision_cambio_pct: float | None = None,
    otros_gastos_eur: float = 0.0,
    offline: bool = False,
) -> dict[str, Any]:
    """Compara subrogación/novación hipotecaria con Euríbor 12M oficial de Banco de España."""
    from peseta_cli.services.mortgage import run_mortgage_switch
    from peseta_core.mortgage import MortgageSwitchResult

    res = run_mortgage_switch(
        demo=demo,
        capital_pendiente_eur=(
            Decimal(str(capital_pendiente_eur)) if capital_pendiente_eur is not None else None
        ),
        plazo_meses=plazo_meses,
        current_modality=modalidad_actual,
        current_tin_pct=Decimal(str(tin_actual_pct)) if tin_actual_pct is not None else None,
        current_spread_pct=(
            Decimal(str(diferencial_actual_pct)) if diferencial_actual_pct is not None else None
        ),
        new_modality=nueva_modalidad,
        new_tin_pct=Decimal(str(nuevo_tin_pct)) if nuevo_tin_pct is not None else None,
        new_fixed_years=anios_fijos,
        new_post_fixed_spread_pct=(
            Decimal(str(nuevo_diferencial_pct)) if nuevo_diferencial_pct is not None else None
        ),
        euribor_override_pct=Decimal(str(euribor_pct)) if euribor_pct is not None else None,
        anios_transcurridos=anios_transcurridos,
        appraisal_cost_eur=Decimal(str(tasacion_eur)),
        switch_fee_pct=Decimal(str(comision_cambio_pct))
        if comision_cambio_pct is not None
        else None,
        other_costs_eur=Decimal(str(otros_gastos_eur)),
        offline=offline,
    )
    return McpToolResponse[MortgageSwitchResult](
        data=res,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=res.assumptions,
        warnings=res.warnings,
    ).to_safe_dict()


def create_mcp_server() -> FastMCP:
    """Construye la instancia de FastMCP con todas las tools registradas."""
    from peseta_cli import __version__

    server = FastMCP("peseta", version=__version__, instructions=_MCP_INSTRUCTIONS)
    server.tool()(simulate_electricity_20td)
    server.tool()(analyze_electricity_csv)
    server.tool()(optimize_fuel_route)
    server.tool()(find_nearby_fuel)
    server.tool()(optimize_ev_route)
    server.tool()(audit_insurance_policies)
    server.tool()(simulate_gas_tur)
    server.tool()(optimize_telco_bundle)
    server.tool()(compare_insurance_renewals)
    server.tool()(generate_cancellation_letter)
    server.tool()(analyze_mortgage_bonuses)
    server.tool()(simulate_mortgage_prepayment)
    server.tool()(compare_mortgage_switch)
    server.tool()(generate_executive_report)
    server.tool()(get_user_profile)
    server.tool()(save_user_profile)
    server.tool()(reset_user_profile)
    return server


def run_mcp_stdio_server() -> None:
    """Arranca el servidor MCP exclusivamente sobre transporte stdio."""
    _configure_stderr_logging()
    server = create_mcp_server()
    server.run(transport="stdio", show_banner=False)
