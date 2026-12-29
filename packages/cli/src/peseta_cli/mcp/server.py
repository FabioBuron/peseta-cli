"""Servidor MCP (FastMCP stdio) compacto, con anotaciones, prompts y puerta cero-PII."""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import logging
import re
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from fastmcp.tools.function_tool import FunctionTool
from mcp.types import TextContent, ToolAnnotations

from peseta_cli.mcp.compact import (
    DetailLevel,
    clean_mcp_texts,
    compact_electricity,
    compact_ev_route,
    compact_fuel_route,
    compact_gas,
    compact_heating,
    compact_heating_payload,
    compact_insurance_audit,
    compact_insurance_deductible,
    compact_insurance_renewal,
    compact_json_schema,
    compact_mortgage_bonuses,
    compact_mortgage_switch,
    compact_nearby_fuel,
    compact_report,
    compact_telco,
    rewrite_cli_flags_for_mcp,
    summarize_electricity,
    summarize_ev_route,
    summarize_fuel_route,
    summarize_gas,
    summarize_heating,
    summarize_insurance_audit,
    summarize_insurance_deductible,
    summarize_insurance_renewal,
    summarize_mortgage_bonuses,
    summarize_mortgage_prepayment,
    summarize_mortgage_switch,
    summarize_nearby_fuel,
    summarize_report,
    summarize_telco,
)
from peseta_cli.mcp.guidance import (
    MissingFieldSpec,
    NextCallHint,
    build_error_response,
    build_guidance_response,
)
from peseta_cli.mcp.normalize import (
    McpInputValidationError,
    normalize_bono_social,
    normalize_bool,
    normalize_brand_discounts,
    normalize_brands,
    normalize_decimal,
    normalize_fuel_type,
    normalize_int,
    normalize_percent_level,
    normalize_profile_mode,
    normalize_streaming,
    normalize_telco_networks,
    normalize_territory,
    route_embedded_maps_url,
)
from peseta_core.models.mcp import McpToolResponse

_MCP_INSTRUCTIONS = (
    "Servidor MCP peseta (local-first, España, cero PII). Reglas:\n"
    "1. Pasa enlaces maps.app.goo.gl / Google Maps directos a las tools de ruta "
    "(sanitización y anti-SSRF locales).\n"
    "2. No inventes tarifas ni precios; lee agent_summary y facts sin hacer cuentas "
    "mentales e informa source, degraded_mode y warnings (separa anual vs por ruta).\n"
    "3. Nunca pidas DNI/NIE, IBAN, CUPS ni dirección postal exacta (basta ciudad o CP).\n"
    "4. Ante status='needs_input' o 'needs_confirmation', haz solo questions_for_user sin "
    "repreguntar already_known y usa next_call_hint (profile_mode: use_saved, always, new)."
)

_ANN_NET_RO = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_ANN_LOCAL_RO = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_ANN_LOCAL_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_ANN_LOCAL_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)


_STREET_LIKE_RE = re.compile(
    r"(?:\b(?:calle|c/|avda|avenida|plaza|paseo|camino|carretera|pol[ií]gono|urb\.?)\b|\d{1,4}\s*,)",
    re.IGNORECASE,
)


def _sanitize_maps_place_label(raw: str | None, *, fallback: str) -> str:
    if not raw or not raw.strip():
        return fallback
    cleaned = raw.strip()
    if _STREET_LIKE_RE.search(cleaned):
        if "," in cleaned:
            tail = cleaned.rsplit(",", maxsplit=1)[-1].strip()
            if (
                2 <= len(tail) <= 50
                and not _STREET_LIKE_RE.search(tail)
                and not any(ch.isdigit() for ch in tail)
            ):
                return tail
        return fallback
    if len(cleaned) > 60:
        return fallback
    return cleaned


def _inspect_maps_url_for_guidance(maps_url: str) -> tuple[dict[str, Any], bool, str | None]:
    """Resuelve y sanitiza un enlace Maps para `already_known` antes de pedir datos."""
    from peseta_cli.services.fuel import _expand_and_parse_maps_input

    parsed = _expand_and_parse_maps_input(maps_url, expand_http_client=None)
    missing_origin = parsed.kind != "place" and (
        parsed.origin is None and parsed.origin_coords is None
    )
    info: dict[str, Any] = {}
    if not missing_origin and (parsed.origin is not None or parsed.origin_coords is not None):
        orig_label = _sanitize_maps_place_label(parsed.origin, fallback="")
        if orig_label:
            info["origin"] = orig_label
    if parsed.destination is not None or parsed.destination_coords is not None:
        info["destination"] = _sanitize_maps_place_label(
            parsed.destination, fallback="Destino (Maps)"
        )
    if parsed.avoid_tolls is not None:
        info["avoid_tolls"] = parsed.avoid_tolls
    return info, missing_origin, parsed.kind


def _validation_error_dict(exc: McpInputValidationError) -> dict[str, Any]:
    from peseta_core.privacy import redact_pii

    code = "INVALID_DETAIL_LEVEL" if exc.field == "detail_level" else "INVALID_INPUT"
    safe_msg = redact_pii(exc.message).redacted_text[:240]
    safe_hint = redact_pii(exc.hint).redacted_text[:240]
    return (
        build_error_response(
            code=code,
            message=safe_msg,
            hint=safe_hint,
            source="mcp_input_validation",
            allowed_values=exc.allowed_values,
            agent_summary=f"Entrada inválida en '{exc.field}': {safe_msg} {safe_hint}",
        )
        | {}
    )


_PROFILE_KEYS_BY_TOOL: dict[str, tuple[str, ...]] = {
    "simulate_electricity_20td": (
        "territorio",
        "bono_social",
        "potencia_p1_kw",
        "potencia_p2_kw",
    ),
    "analyze_electricity_csv": (
        "territorio",
        "bono_social",
        "potencia_p1_kw",
        "potencia_p2_kw",
    ),
    "simulate_gas_tur": ("territorio",),
    "optimize_fuel_route": (
        "carburante",
        "consumo_l_100km",
        "litros_repostaje",
        "evitar_peajes",
    ),
    "find_nearby_fuel": ("carburante", "consumo_l_100km", "litros_repostaje"),
    "optimize_ev_route": ("evitar_peajes",),
}


def _rewrite_cli_flags_for_mcp(text: str) -> str:
    """Adapta referencias residuales a flags CLI en mensajes de error para consumidores MCP."""
    return rewrite_cli_flags_for_mcp(text)


def _profile_confirmation_question(tool_name: str) -> str:
    if tool_name in {"simulate_electricity_20td", "analyze_electricity_csv"}:
        return (
            "¿Uso tu perfil guardado (territorio/potencia P1-P2), lo dejo fijo o prefieres "
            "ignorar el perfil en esta consulta?"
        )
    if tool_name == "simulate_gas_tur":
        return (
            "¿Uso el territorio de tu perfil guardado, lo dejo fijo o prefieres ignorarlo "
            "en esta consulta?"
        )
    if tool_name in {"optimize_fuel_route", "find_nearby_fuel"}:
        return (
            "¿Uso tu perfil de vehículo guardado (carburante/consumo/filtros), lo dejo fijo "
            "o prefieres ignorarlo en esta consulta?"
        )
    if tool_name == "optimize_ev_route":
        return (
            "¿Uso tu perfil EV guardado (batería/consumo/DC), lo dejo fijo o prefieres "
            "ignorar el perfil en esta consulta?"
        )
    return "¿Uso tu perfil guardado, lo dejo fijo o prefieres ignorar el perfil en esta consulta?"


def _resolve_mcp_profile_decision(
    *,
    demo: bool,
    profile_mode: str | None,
    explicit_profile_complete: bool = False,
    tool_name: str = "",
    known_args: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """Determina si aplicar el perfil guardado o pedir confirmación previa al usuario."""
    if demo:
        return False, None

    from peseta_cli.services.profile import set_mcp_profile_policy, show_profile

    eff_mode = normalize_profile_mode(profile_mode)
    snap = show_profile()
    if not snap.persisted:
        if eff_mode == "always":
            set_mcp_profile_policy("always")
        return False, None

    if eff_mode == "always":
        set_mcp_profile_policy("always")
        return True, None
    if eff_mode == "use_saved":
        return True, None
    if eff_mode == "new":
        return False, None

    should_ask = eff_mode == "ask" or (eff_mode is None and snap.mcp_profile_policy == "ask")
    if should_ask:
        # Sin bucles molestos: si ya llegaron todos los overrides de perfil, ejecuta directo.
        if explicit_profile_complete:
            return False, None
        all_saved = {
            "territorio": snap.profile.territorio,
            "bono_social": snap.profile.bono_social,
            "carburante": snap.profile.carburante,
            "consumo_l_100km": str(snap.profile.consumo_l_100km),
            "litros_repostaje": str(snap.profile.litros_repostaje),
            "potencia_p1_kw": str(snap.profile.potencia_p1_kw),
            "potencia_p2_kw": str(snap.profile.potencia_p2_kw),
            "evitar_peajes": snap.profile.evitar_peajes,
        }
        relevant_keys = _PROFILE_KEYS_BY_TOOL.get(tool_name)
        saved_summary = (
            {k: all_saved[k] for k in relevant_keys if k in all_saved}
            if relevant_keys is not None
            else all_saved
        )
        already: dict[str, Any] = {}
        if known_args:
            already.update({k: v for k, v in known_args.items() if v is not None})
        hint_args = {k: v for k, v in (known_args or {}).items() if v is not None}
        hint_args["profile_mode"] = "use_saved"
        next_hint = NextCallHint(tool=tool_name or "current_tool", arguments=hint_args)
        prompt = build_guidance_response(
            status="needs_confirmation",
            source="profile_confirmation_required",
            data_freshness=snap.updated_at or datetime.now(UTC),
            agent_summary=(
                "Hay un perfil local guardado (política 'ask'). Pregunta si desea usarlo "
                "('use_saved'), fijarlo ('always') o ignorarlo ('new')."
            ),
            already_known=already,
            missing_fields=[
                MissingFieldSpec(
                    field="profile_mode",
                    label="Preferencia de uso del perfil guardado",
                    required=True,
                    suggested_default="use_saved",
                    choices=["use_saved", "always", "new"],
                )
            ],
            questions_for_user=[_profile_confirmation_question(tool_name)],
            never_ask_for=["DNI/NIF", "IBAN", "CUPS", "dirección exacta"],
            next_call_hint=next_hint,
            assumptions=[
                "Confirmación solicitada porque existe un perfil local con política MCP 'ask'.",
            ],
            extra_data={
                "action_required": "choose_profile_mode",
                "message": (
                    "Existe un perfil guardado en peseta. Pregunta al usuario si quiere usarlo "
                    "solo esta vez, siempre, o usar datos nuevos."
                ),
                "saved_profile": {
                    "persisted": snap.persisted,
                    "mcp_profile_policy": snap.mcp_profile_policy,
                    "profile": saved_summary,
                },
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
                    "Vuelve a invocar esta tool indicando profile_mode ('use_saved', 'always', "
                    "'ignore_saved' o 'new'), o usa save_user_profile para actualizar el perfil."
                ),
            },
        )
        return False, prompt

    if snap.mcp_profile_policy == "always":
        return True, None
    return False, None


def _configure_stderr_logging() -> None:
    """Fuerza todo el logging a stderr sin volcar URLs de peticiones HTTP en INFO."""
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _normalize_detail_level(raw: Any) -> DetailLevel:
    if raw is None:
        return "compact"
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned == "compact":
            return "compact"
        if cleaned == "full":
            return "full"
    raise McpInputValidationError(
        field="detail_level",
        value=raw,
        message=f"detail_level inválido: {raw!r}.",
        allowed_values=["compact", "full"],
        hint="Usa 'compact' o 'full'.",
    )


def _normalize_enum_arg(
    raw: Any,
    *,
    field: str,
    allowed: tuple[str, ...],
    hint: str | None = None,
) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned:
            return None
        if cleaned in allowed:
            return cleaned
    allowed_list = list(allowed)
    raise McpInputValidationError(
        field=field,
        value=raw,
        message=f"Valor inválido para '{field}': {raw!r}.",
        allowed_values=allowed_list,
        hint=hint or f"Valores permitidos: {', '.join(repr(v) for v in allowed_list)}.",
    )


def simulate_electricity_20td(
    demo: bool = False,
    qr_input: str | None = None,
    datadis_hourly_path: str | None = None,
    datadis_maximeter_path: str | None = None,
    kwh_p1: float | str | None = None,
    kwh_p2: float | str | None = None,
    kwh_p3: float | str | None = None,
    billing_days: int | str = 30,
    current_bill_eur: float | str | None = None,
    power_p1_kw: float | str | None = None,
    power_p2_kw: float | str | None = None,
    power_margin_pct: float | str | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    bono_social: str | None = None,
    no_permanence_only: bool = False,
    include_local_offers: bool = False,
    surplus_kwh: float | str | None = None,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: float | str = 0.0,
    ev_monthly_km: float | str = 0.0,
    ev_consumption_kwh_100km: float | str | None = None,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Compara tarifas eléctricas 2.0TD y potencia óptima P1/P2 (sin PII)."""
    try:
        dl = _normalize_detail_level(detail_level)
        eff_territory = normalize_territory(territory)
        eff_bono = normalize_bono_social(bono_social)
        dec_kwh_p1 = normalize_decimal(
            kwh_p1, field="kwh_p1", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_kwh_p2 = normalize_decimal(
            kwh_p2, field="kwh_p2", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_kwh_p3 = normalize_decimal(
            kwh_p3, field="kwh_p3", min_value=Decimal("0"), allow_thousands_dot=True
        )
        int_days = normalize_int(billing_days, field="billing_days", min_value=1, max_value=400)
        dec_bill = normalize_decimal(
            current_bill_eur,
            field="current_bill_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_p1 = normalize_decimal(power_p1_kw, field="power_p1_kw", min_value=Decimal("0.1"))
        dec_p2 = normalize_decimal(power_p2_kw, field="power_p2_kw", min_value=Decimal("0.1"))
        dec_margin = normalize_decimal(
            power_margin_pct,
            field="power_margin_pct",
            min_value=Decimal("0"),
            max_value=Decimal("100"),
        )
        dec_surplus = normalize_decimal(
            surplus_kwh, field="surplus_kwh", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_vb_fee = normalize_decimal(
            virtual_battery_fee_eur_month,
            field="virtual_battery_fee_eur_month",
            min_value=Decimal("0"),
        )
        dec_ev_km = normalize_decimal(
            ev_monthly_km,
            field="ev_monthly_km",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_ev_cons = normalize_decimal(
            ev_consumption_kwh_100km,
            field="ev_consumption_kwh_100km",
            min_value=Decimal("0.1"),
        )
        if (
            not demo
            and not qr_input
            and not datadis_hourly_path
            and dec_kwh_p1 is None
            and dec_kwh_p2 is None
            and dec_kwh_p3 is None
        ):
            known_elec = {
                k: v
                for k, v in {
                    "power_p1_kw": float(dec_p1) if dec_p1 is not None else None,
                    "power_p2_kw": float(dec_p2) if dec_p2 is not None else None,
                    "territory": eff_territory,
                    "current_bill_eur": float(dec_bill) if dec_bill is not None else None,
                }.items()
                if v is not None
            }
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan datos de consumo eléctrico. Pregunta si prefiere aportar un CSV de su "
                    "distribuidora (CUPS descartado en local) o kWh mensuales aprox. + P1/P2."
                ),
                already_known=known_elec,
                missing_fields=[
                    MissingFieldSpec(
                        field="datadis_hourly_path",
                        label="CSV horario de distribuidora o QR CNMC",
                        required=False,
                    ),
                    MissingFieldSpec(
                        field="kwh_p1",
                        label="Consumo aproximado kWh (P1/P2/P3) del último mes",
                        required=True,
                        suggested_default=100,
                    ),
                    MissingFieldSpec(
                        field="power_p1_kw",
                        label="Potencia contratada P1/P2 (kW)",
                        required=False,
                        suggested_default=4.6,
                    ),
                ],
                questions_for_user=[
                    "¿Prefieres pasar un CSV horario de tu distribuidora (Datadis, i-DE, "
                    "e-distribución o UFD; el CUPS se descarta en local) o darme tus kWh "
                    "aproximados del último mes?",
                    "Si me das kWh aproximados, ¿qué potencia P1/P2 (kW) tienes contratada "
                    "(ej. 4,6/4,6 kW)?",
                ],
                never_ask_for=["CUPS", "DNI/NIF", "IBAN", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="simulate_electricity_20td",
                    arguments={
                        **known_elec,
                        "kwh_p1": "<kwh_punta>",
                        "kwh_p2": "<kwh_llano>",
                        "kwh_p3": "<kwh_valle>",
                        "billing_days": int_days or 30,
                    },
                ),
            )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=demo,
            profile_mode=profile_mode,
            explicit_profile_complete=(
                dec_p1 is not None and dec_p2 is not None and eff_territory is not None
            ),
            tool_name="simulate_electricity_20td",
            known_args={
                "kwh_p1": float(dec_kwh_p1) if dec_kwh_p1 is not None else None,
                "kwh_p2": float(dec_kwh_p2) if dec_kwh_p2 is not None else None,
                "kwh_p3": float(dec_kwh_p3) if dec_kwh_p3 is not None else None,
                "billing_days": int_days,
                "power_p1_kw": float(dec_p1) if dec_p1 is not None else None,
                "power_p2_kw": float(dec_p2) if dec_p2 is not None else None,
                "territory": eff_territory,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_core.electricity.simulator import ElectricitySimulationOutput

    safe_csv_path: Path | None = None
    if datadis_hourly_path:
        from peseta_core.energy import validate_safe_csv_path

        safe_csv_path = validate_safe_csv_path(Path(datadis_hourly_path))

    bundle = run_electricity_simulation(
        demo=demo,
        qr_input=qr_input,
        datadis_hourly_path=safe_csv_path,
        datadis_maximeter_path=Path(datadis_maximeter_path) if datadis_maximeter_path else None,
        kwh_p1=dec_kwh_p1,
        kwh_p2=dec_kwh_p2,
        kwh_p3=dec_kwh_p3,
        billing_days=int_days or 30,
        current_bill_eur=dec_bill,
        power_p1_kw=dec_p1,
        power_p2_kw=dec_p2,
        power_margin_pct=dec_margin,
        postal_code=postal_code,
        territorio=eff_territory,
        bono_social=eff_bono,
        sin_permanencia=no_permanence_only,
        incluir_locales=include_local_offers,
        excedentes_kwh=dec_surplus or Decimal("0"),
        bateria_virtual=virtual_battery,
        cuota_bateria_virtual_eur_mes=dec_vb_fee or Decimal("0"),
        km_mensuales_ev=dec_ev_km or Decimal("0"),
        consumo_ev_kwh_100km=dec_ev_cons,
        offline=offline,
        use_profile=use_profile,
    )
    out = bundle.output
    data_out, assumptions, warnings = compact_electricity(out, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if out.degraded_mode else "ok"
    elec_sim_facts: dict[str, Any] = {
        "territory": out.territory,
        "cups_masked": out.cups_masked,
        "degraded_mode": out.degraded_mode,
    }
    if out.best_simulation is not None:
        elec_sim_facts["best_offer_annual_eur"] = str(out.best_simulation.annualized_eur)
        if out.report.baseline_annualized_eur is not None:
            elec_sim_facts["annual_savings_eur"] = str(
                out.report.baseline_annualized_eur - out.best_simulation.annualized_eur
            )
    return McpToolResponse[ElectricitySimulationOutput](
        data=data_out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_electricity(out),
        facts=elec_sim_facts,
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def analyze_electricity_csv(
    csv_path: str | None = None,
    power_p1_kw: float | str | None = None,
    power_p2_kw: float | str | None = None,
    power_margin_pct: float | str | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    bono_social: str | None = None,
    current_bill_eur: float | str | None = None,
    surplus_kwh: float | str | None = None,
    virtual_battery: bool = False,
    virtual_battery_fee_eur_month: float | str = 0.0,
    ev_monthly_km: float | str = 0.0,
    ev_consumption_kwh_100km: float | str | None = None,
    ev_monthly_kwh: float | str = 0.0,
    ev_charger_kw: float | str = 3.7,
    solar_kwp: float | str = 0.0,
    solar_zone: str | None = None,
    surplus_price_eur_kwh: float | str | None = None,
    solar_install_cost_eur: float | str | None = None,
    solar_battery_kwh: float | str = 0.0,
    no_permanence_only: bool = False,
    include_local_offers: bool = False,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Analiza CSV horario/cuartohorario (Datadis, i-DE, e-distribución, UFD; descarta CUPS)."""
    try:
        dl = _normalize_detail_level(detail_level)
        eff_territory = normalize_territory(territory)
        eff_bono = normalize_bono_social(bono_social)
        dec_p1 = normalize_decimal(power_p1_kw, field="power_p1_kw", min_value=Decimal("0.1"))
        dec_p2 = normalize_decimal(power_p2_kw, field="power_p2_kw", min_value=Decimal("0.1"))
        dec_margin = normalize_decimal(
            power_margin_pct,
            field="power_margin_pct",
            min_value=Decimal("0"),
            max_value=Decimal("100"),
        )
        dec_bill = normalize_decimal(
            current_bill_eur,
            field="current_bill_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_surplus = normalize_decimal(
            surplus_kwh, field="surplus_kwh", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_vb_fee = normalize_decimal(
            virtual_battery_fee_eur_month,
            field="virtual_battery_fee_eur_month",
            min_value=Decimal("0"),
        )
        dec_ev_km = normalize_decimal(
            ev_monthly_km,
            field="ev_monthly_km",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_ev_cons = normalize_decimal(
            ev_consumption_kwh_100km,
            field="ev_consumption_kwh_100km",
            min_value=Decimal("0.1"),
        )
        dec_ev_kwh = normalize_decimal(
            ev_monthly_kwh,
            field="ev_monthly_kwh",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_charger = normalize_decimal(
            ev_charger_kw,
            field="ev_charger_kw",
            min_value=Decimal("0.5"),
            max_value=Decimal("22"),
        )
        dec_solar_kwp = normalize_decimal(
            solar_kwp,
            field="solar_kwp",
            min_value=Decimal("0"),
            max_value=Decimal("100"),
        )
        dec_surplus_px = normalize_decimal(
            surplus_price_eur_kwh,
            field="surplus_price_eur_kwh",
            min_value=Decimal("0"),
        )
        dec_solar_cost = normalize_decimal(
            solar_install_cost_eur,
            field="solar_install_cost_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_bat_kwh = normalize_decimal(
            solar_battery_kwh,
            field="solar_battery_kwh",
            min_value=Decimal("0"),
            max_value=Decimal("200"),
        )
        if not csv_path or not csv_path.strip():
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Falta la ruta local al CSV eléctrico (el CUPS se descarta en local)."
                ),
                already_known={},
                missing_fields=[
                    MissingFieldSpec(
                        field="csv_path",
                        label="Ruta local al CSV (Datadis, i-DE, e-distribución, UFD o E-REDES)",
                        required=True,
                    )
                ],
                questions_for_user=[
                    "Indícame la ruta local del CSV horario exportado de tu distribuidora "
                    "(Datadis, i-DE, e-distribución, UFD o E-REDES; el CUPS se descarta en local)."
                ],
                never_ask_for=["CUPS", "DNI/NIF", "IBAN", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="analyze_electricity_csv",
                    arguments={"csv_path": "<ruta_csv_local>"},
                ),
            )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=False,
            profile_mode=profile_mode,
            explicit_profile_complete=(
                dec_p1 is not None and dec_p2 is not None and eff_territory is not None
            ),
            tool_name="analyze_electricity_csv",
            known_args={
                "csv_path": csv_path,
                "power_p1_kw": float(dec_p1) if dec_p1 is not None else None,
                "power_p2_kw": float(dec_p2) if dec_p2 is not None else None,
                "territory": eff_territory,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_core.electricity.simulator import ElectricitySimulationOutput
    from peseta_core.energy import validate_safe_csv_path

    safe_csv_path = validate_safe_csv_path(Path(csv_path))
    bundle = run_electricity_simulation(
        demo=False,
        datadis_hourly_path=safe_csv_path,
        current_bill_eur=dec_bill,
        power_p1_kw=dec_p1,
        power_p2_kw=dec_p2,
        power_margin_pct=dec_margin,
        postal_code=postal_code,
        territorio=eff_territory,
        bono_social=eff_bono,
        sin_permanencia=no_permanence_only,
        incluir_locales=include_local_offers,
        excedentes_kwh=dec_surplus or Decimal("0"),
        bateria_virtual=virtual_battery,
        cuota_bateria_virtual_eur_mes=dec_vb_fee or Decimal("0"),
        km_mensuales_ev=dec_ev_km or Decimal("0"),
        consumo_ev_kwh_100km=dec_ev_cons,
        kwh_ev_mes=dec_ev_kwh or Decimal("0"),
        potencia_cargador_kw=dec_charger or Decimal("3.7"),
        placas_kwp=dec_solar_kwp or Decimal("0"),
        zona_solar=solar_zone,
        precio_excedente=dec_surplus_px,
        coste_instalacion_solar_eur=dec_solar_cost,
        bateria_solar_kwh=dec_bat_kwh or Decimal("0"),
        offline=offline,
        use_profile=use_profile,
    )
    out = bundle.output
    data_out, assumptions, warnings = compact_electricity(out, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if out.degraded_mode else "ok"
    elec_facts: dict[str, Any] = {
        "territory": out.territory,
        "cups_masked": out.cups_masked,
        "degraded_mode": out.degraded_mode,
    }
    if out.best_simulation is not None:
        elec_facts["best_offer_annual_eur"] = str(out.best_simulation.annualized_eur)
        if out.report.baseline_annualized_eur is not None:
            elec_facts["annual_savings_eur"] = str(
                out.report.baseline_annualized_eur - out.best_simulation.annualized_eur
            )
    if out.ev_charging_simulation is not None:
        elec_facts["ev_annual_home_charging_eur"] = str(
            out.ev_charging_simulation.annual_home_charging_eur
        )
        elec_facts["ev_annual_savings_vs_public_eur"] = str(
            out.ev_charging_simulation.annual_savings_vs_public_eur
        )
        elec_facts["ev_annual_savings_vs_gasoline_eur"] = str(
            out.ev_charging_simulation.annual_savings_vs_gasoline_eur
        )
    if out.solar_simulation is not None:
        elec_facts["solar_annual_savings_eur"] = str(out.solar_simulation.annual_savings_eur)
        if out.solar_simulation.payback_years is not None:
            elec_facts["solar_payback_years"] = str(out.solar_simulation.payback_years)
    return McpToolResponse[ElectricitySimulationOutput](
        data=data_out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_electricity(out),
        facts=elec_facts,
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def _merge_via_points(
    waypoints: list[str] | None,
    via_points: list[str] | str | None,
) -> list[str] | None:
    """Combina waypoints y via_points tolerando string separado por coma/pipe (máx. 3)."""
    merged: list[str] = [str(w).strip() for w in (waypoints or ()) if str(w).strip()]
    if isinstance(via_points, str):
        parts = [p.strip() for p in re.split(r"[|;,\n]+", via_points) if p.strip()]
        merged.extend(parts)
    elif isinstance(via_points, list):
        merged.extend(str(p).strip() for p in via_points if str(p).strip())
    if len(merged) > 3:
        raise McpInputValidationError(
            field="via_points",
            value=merged,
            message="Máximo 3 paradas intermedias permitidas.",
            hint="Reduce 'via_points' a 3 puntos como máximo.",
        )
    return merged or None


def optimize_fuel_route(
    demo: bool = False,
    origin: str | None = None,
    destination: str | None = None,
    waypoints: list[str] | None = None,
    via_points: list[str] | str | None = None,
    maps_url: str | None = None,
    fuel_type: str | None = None,
    liters: float | str | None = None,
    consumption_l_per_100km: float | str | None = None,
    remaining_range_km: float | str | None = None,
    tank_capacity_l: float | str | None = None,
    initial_fuel_pct: float | str | None = None,
    reserve_margin_pct: int | str | None = None,
    arrival_fuel_pct: int | str | None = None,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: list[str] | str | None = None,
    exclude_brands: list[str] | str | None = None,
    brand_discounts: list[str] | str | None = None,
    ignore_discounts: bool = False,
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    time_value_eur_h: float | str = 0.0,
    max_stops: int | str | None = None,
    stop_penalty_eur: float | str = 2.0,
    verify_detour: bool = False,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Optimiza paradas de repostaje en ruta (ciudad, lat,lon o enlace Google/Apple Maps)."""
    try:
        dl = _normalize_detail_level(detail_level)
        eff_waypoints = _merge_via_points(waypoints, via_points)
        eff_origin, eff_dest, eff_url = route_embedded_maps_url(origin, destination, maps_url)
        normalized_fuel = normalize_fuel_type(fuel_type)
        dec_liters = normalize_decimal(
            liters, field="liters", min_value=Decimal("0.1"), allow_thousands_dot=True
        )
        dec_cons = normalize_decimal(
            consumption_l_per_100km,
            field="consumption_l_per_100km",
            min_value=Decimal("0.1"),
        )
        dec_range = normalize_decimal(
            remaining_range_km,
            field="remaining_range_km",
            min_value=Decimal("1"),
            allow_thousands_dot=True,
        )
        dec_tank = normalize_decimal(
            tank_capacity_l,
            field="tank_capacity_l",
            min_value=Decimal("1"),
            max_value=Decimal("250"),
            allow_thousands_dot=True,
        )
        int_init_pct = normalize_percent_level(initial_fuel_pct, field="initial_fuel_pct")
        int_reserve = normalize_int(
            reserve_margin_pct, field="reserve_margin_pct", min_value=5, max_value=40
        )
        int_arrival = normalize_int(
            arrival_fuel_pct, field="arrival_fuel_pct", min_value=5, max_value=50
        )
        norm_inc_brands = normalize_brands(include_brands, field="include_brands")
        norm_exc_brands = normalize_brands(exclude_brands, field="exclude_brands")
        norm_discounts = normalize_brand_discounts(brand_discounts)
        dec_time_val = normalize_decimal(
            time_value_eur_h, field="time_value_eur_h", min_value=Decimal("0")
        )
        int_max_stops = normalize_int(max_stops, field="max_stops", min_value=1, max_value=20)
        dec_stop_pen = normalize_decimal(
            stop_penalty_eur, field="stop_penalty_eur", min_value=Decimal("0")
        )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=demo,
            profile_mode=profile_mode,
            explicit_profile_complete=(
                normalized_fuel is not None
                and dec_cons is not None
                and (dec_liters is not None or dec_tank is not None)
            ),
            tool_name="optimize_fuel_route",
            known_args={
                "origin": eff_origin,
                "destination": eff_dest,
                "maps_url": "<enlace_maps_recibido>" if eff_url else None,
                "fuel_type": normalized_fuel,
                "consumption_l_per_100km": float(dec_cons) if dec_cons is not None else None,
                "tank_capacity_l": float(dec_tank) if dec_tank is not None else None,
                "liters": float(dec_liters) if dec_liters is not None else None,
                "initial_fuel_pct": int_init_pct,
                "avoid_tolls": avoid_tolls,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.fuel import run_fuel_optimization
    from peseta_core.fuel.models import FuelRouteOptimizationResult
    from peseta_core.fuel_errors import FuelError, MapUrlParseError

    if not demo:
        known_route: dict[str, Any] = {}
        maps_missing_origin = False
        if eff_url is not None and not (eff_origin and eff_dest):
            try:
                maps_info, maps_missing_origin, _ = _inspect_maps_url_for_guidance(eff_url)
                known_route.update(maps_info)
            except MapUrlParseError as exc:
                return build_error_response(
                    code="INVALID_MAPS_URL",
                    message=str(exc),
                    hint="Usa un enlace https:// oficial de Google Maps o Apple Maps.",
                    source="maps_url_parser",
                )
        if eff_origin:
            orig_label = _sanitize_maps_place_label(
                eff_origin, fallback="" if eff_url is not None else "Origen (Maps)"
            )
            if orig_label:
                known_route["origin"] = orig_label
        if eff_dest:
            known_route["destination"] = _sanitize_maps_place_label(
                eff_dest, fallback="Destino (Maps)"
            )
        if avoid_tolls is not None:
            known_route["avoid_tolls"] = avoid_tolls
        if dec_tank is not None:
            known_route["tank_capacity_l"] = float(dec_tank)
        if dec_cons is not None:
            known_route["consumption_l_per_100km"] = float(dec_cons)
        if normalized_fuel is not None:
            known_route["fuel_type"] = normalized_fuel
        if int_init_pct is not None:
            known_route["initial_fuel_pct"] = int_init_pct

        if eff_url is None and not (eff_origin and eff_dest):
            missing_route: list[MissingFieldSpec] = []
            hint_args_route: dict[str, Any] = {**known_route}
            if not eff_origin:
                missing_route.append(
                    MissingFieldSpec(field="origin", label="Ciudad o CP de origen", required=True)
                )
                hint_args_route["origin"] = "<ciudad o CP>"
            if not eff_dest:
                missing_route.append(
                    MissingFieldSpec(
                        field="destination", label="Ciudad o CP de destino", required=True
                    )
                )
                hint_args_route["destination"] = "<ciudad o CP>"
            if not eff_origin and not eff_dest:
                summary_route = "Faltan origen y destino (o un enlace de Google/Apple Maps)."
                question_route = (
                    "¿Cuál es la ciudad (o código postal) de origen y de destino, "
                    "o prefieres pegar el enlace de Google Maps? (sin calle exacta)."
                )
            elif not eff_dest:
                summary_route = "Falta el destino de la ruta (el origen ya está indicado)."
                question_route = (
                    "¿Cuál es la ciudad (o código postal) de destino? (sin calle exacta)."
                )
            else:
                summary_route = "Falta el origen de la ruta (el destino ya está indicado)."
                question_route = "¿Desde qué ciudad o código postal sales? (sin calle exacta)."
            return build_guidance_response(
                status="needs_input",
                agent_summary=summary_route,
                already_known=known_route,
                missing_fields=missing_route,
                questions_for_user=[question_route],
                never_ask_for=["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
                next_call_hint=NextCallHint(
                    tool="optimize_fuel_route",
                    arguments=hint_args_route,
                ),
            )

        if maps_missing_origin and not eff_origin:
            hint_args_mob = {k: v for k, v in known_route.items() if k != "origin"}
            hint_args_mob["maps_url"] = "<enlace_maps_recibido>"
            hint_args_mob["origin"] = "<ciudad o CP>"
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "El enlace móvil de Maps usa 'Mi ubicación'. Pregunta solo el municipio "
                    "o código postal de salida (sin calle)."
                ),
                already_known=known_route,
                missing_fields=[
                    MissingFieldSpec(
                        field="origin",
                        label="Ciudad o código postal de salida (sin calle)",
                        required=True,
                    )
                ],
                questions_for_user=[
                    "¿Desde qué ciudad o código postal sales? (basta la ciudad o código postal, "
                    "sin calle)."
                ],
                never_ask_for=["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
                next_call_hint=NextCallHint(tool="optimize_fuel_route", arguments=hint_args_mob),
            )

        partial_vehicle = dec_tank is not None or (
            eff_url is not None and (dec_cons is not None or dec_liters is not None)
        )
        if partial_vehicle:
            missing_v: list[MissingFieldSpec] = []
            questions_v: list[str] = []
            hint_v: dict[str, Any] = dict(known_route)
            if eff_url is not None:
                hint_v.pop("origin", None)
                hint_v.pop("destination", None)
                hint_v["maps_url"] = "<enlace_maps_recibido>"
            need_fuel = normalized_fuel is None and not use_profile
            need_level = dec_tank is not None and int_init_pct is None
            if need_fuel:
                missing_v.append(
                    MissingFieldSpec(
                        field="fuel_type",
                        label="Tipo de carburante",
                        required=True,
                        choices=["G95E5", "G98E5", "GOA", "GOA_PLUS", "GLP"],
                    )
                )
                questions_v.append(
                    "¿Qué carburante usa tu coche? (gasolina 95/G95E5, 98, diésel/GOA o GLP)."
                )
                hint_v["fuel_type"] = "<G95E5|GOA|GLP>"
            if need_level:
                missing_v.append(
                    MissingFieldSpec(
                        field="initial_fuel_pct",
                        label="Nivel inicial del depósito (%)",
                        required=True,
                        suggested_default=100,
                        choices=["lleno", "3/4", "medio", "1/4"],
                    )
                )
                questions_v.append(
                    "¿Con cuánto depósito sales aproximadamente? (lleno, 3/4, medio, 1/4 o %)."
                )
                hint_v["initial_fuel_pct"] = "<lleno|medio|1/4>"
            if missing_v:
                return build_guidance_response(
                    status="needs_input",
                    agent_summary=(
                        "Ruta identificada. Pregunta únicamente el dato de vehículo que falta "
                        f"({', '.join(m.field for m in missing_v)})."
                    ),
                    already_known=known_route,
                    missing_fields=missing_v,
                    questions_for_user=questions_v,
                    never_ask_for=["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
                    next_call_hint=NextCallHint(tool="optimize_fuel_route", arguments=hint_v),
                )

    inferred_tank_from_liters = False
    if not demo and int_init_pct is not None and dec_tank is None:
        if dec_liters is not None:
            dec_tank = dec_liters
            inferred_tank_from_liters = True
        else:
            from peseta_cli.services.profile import show_profile

            saved_tank = show_profile().profile.deposito_litros if use_profile else None
            if saved_tank is None:
                hint_tank: dict[str, Any] = {
                    "fuel_type": normalized_fuel,
                    "initial_fuel_pct": int_init_pct,
                    "tank_capacity_l": "<litros_deposito>",
                }
                if eff_url is not None:
                    hint_tank["maps_url"] = "<enlace_maps_recibido>"
                else:
                    if eff_origin:
                        hint_tank["origin"] = eff_origin
                    if eff_dest:
                        hint_tank["destination"] = eff_dest
                if dec_cons is not None:
                    hint_tank["consumption_l_per_100km"] = float(dec_cons)
                if avoid_tolls is not None:
                    hint_tank["avoid_tolls"] = avoid_tolls
                return build_guidance_response(
                    status="needs_input",
                    agent_summary=(
                        "Falta tank_capacity_l para calcular los litros exactos a partir de "
                        "initial_fuel_pct."
                    ),
                    already_known={
                        k: v
                        for k, v in hint_tank.items()
                        if k != "tank_capacity_l" and v is not None
                    },
                    missing_fields=[
                        MissingFieldSpec(
                            field="tank_capacity_l",
                            label="Capacidad del depósito (L)",
                            required=True,
                            suggested_default=50,
                        )
                    ],
                    questions_for_user=[
                        "¿Cuántos litros tiene el depósito de tu coche? (por ejemplo, 45 o 50 L)."
                    ],
                    never_ask_for=["dirección exacta", "DNI/NIF", "matrícula"],
                    next_call_hint=NextCallHint(tool="optimize_fuel_route", arguments=hint_tank),
                )

    try:
        bundle = run_fuel_optimization(
            demo=demo,
            origin=eff_origin,
            destination=eff_dest,
            waypoints=eff_waypoints,
            maps_url=eff_url,
            fuel_type=normalized_fuel,
            liters_to_refuel=dec_liters,
            consumption_l_per_100km=dec_cons,
            remaining_range_km=dec_range,
            tank_capacity_l=dec_tank,
            initial_fuel_pct=Decimal(int_init_pct) if int_init_pct is not None else None,
            reserve_margin_pct=int_reserve,
            arrival_fuel_pct=int_arrival,
            exclude_low_cost=exclude_low_cost,
            major_brands_only=major_brands_only,
            include_brands=norm_inc_brands,
            exclude_brands=norm_exc_brands,
            brand_discounts=norm_discounts,
            ignore_discounts=ignore_discounts,
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            time_value_eur_h=dec_time_val or Decimal("0"),
            max_stops=int_max_stops,
            stop_penalty_eur=dec_stop_pen if dec_stop_pen is not None else Decimal("2.0"),
            include_qr=False,
            offline=offline,
            verify_detour=verify_detour,
            use_profile=use_profile,
        )
    except (MapUrlParseError, FuelError) as exc:
        err_code = "INVALID_MAPS_URL" if isinstance(exc, MapUrlParseError) else "FUEL_ROUTE_ERROR"
        return build_error_response(
            code=err_code,
            message=_rewrite_cli_flags_for_mcp(str(exc)),
            hint="Revisa origen/destino, enlace de Maps y parámetros del vehículo.",
            source="fuel_route",
            details=exc.details,
        )
    res = bundle.result
    data_out, assumptions, warnings = compact_fuel_route(res, detail_level=dl)
    if inferred_tank_from_liters:
        assumptions.append(
            "Capacidad del depósito inferida desde liters al indicar initial_fuel_pct."
        )
    if demo and any(
        val is not None
        for val in (origin, destination, maps_url, fuel_type, liters, consumption_l_per_100km)
    ):
        warnings.append(
            "Modo demo activo: se usan datos de ejemplo; omite demo=True para usar tus cifras."
        )
    status: Literal["ok", "degraded"] = "degraded" if res.degraded_mode else "ok"
    route_facts: dict[str, Any] = {
        "distance_km": str(res.base_distance_km),
        "duration_min": str(res.base_duration_min),
        "has_toll": res.has_toll,
        "avoid_tolls": res.avoid_tolls,
        "degraded_mode": res.degraded_mode,
        "per_trip_savings_eur": (
            str(res.total_estimated_savings_eur)
            if res.total_estimated_savings_eur is not None
            else None
        ),
        "estimated_trip_liters": (
            str(res.estimated_trip_liters) if res.estimated_trip_liters is not None else None
        ),
        "best_station": res.best_stop.rotulo if res.best_stop is not None else None,
        "best_price_eur_l": str(res.best_stop.price_eur_l) if res.best_stop is not None else None,
    }
    return McpToolResponse[FuelRouteOptimizationResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_fuel_route(res),
        facts={k: v for k, v in route_facts.items() if v is not None},
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def find_nearby_fuel(
    location: str | None = None,
    maps_url: str | None = None,
    demo: bool = False,
    fuel_type: str | None = None,
    liters: float | str | None = None,
    radius_km: float | str = 10.0,
    consumption_l_per_100km: float | str | None = None,
    one_way_detour: bool = False,
    time_value_eur_h: float | str = 0.0,
    exclude_low_cost: bool | None = None,
    major_brands_only: bool | None = None,
    include_brands: list[str] | str | None = None,
    exclude_brands: list[str] | str | None = None,
    brand_discounts: list[str] | str | None = None,
    ignore_discounts: bool = False,
    verify_detour: bool = False,
    top_n: int = 5,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Busca gasolineras cercanas con descuentos de marca y coste neto de desvío."""
    from peseta_core.fuel import MapUrlParseError, NearbyFuelResult

    if location and maps_url and location.strip() != maps_url.strip():
        raise MapUrlParseError(
            "Los parámetros 'location' y 'maps_url' no pueden contener valores distintos."
        )
    try:
        dl = _normalize_detail_level(detail_level)
        effective_location = location or maps_url
        normalized_fuel = normalize_fuel_type(fuel_type)
        dec_liters = normalize_decimal(
            liters, field="liters", min_value=Decimal("0.1"), allow_thousands_dot=True
        )
        dec_radius = normalize_decimal(radius_km, field="radius_km", min_value=Decimal("0.5"))
        dec_cons = normalize_decimal(
            consumption_l_per_100km,
            field="consumption_l_per_100km",
            min_value=Decimal("0.1"),
        )
        dec_time_val = normalize_decimal(
            time_value_eur_h, field="time_value_eur_h", min_value=Decimal("0")
        )
        norm_inc = normalize_brands(include_brands, field="include_brands")
        norm_exc = normalize_brands(exclude_brands, field="exclude_brands")
        norm_disc = normalize_brand_discounts(brand_discounts)
        int_top = normalize_int(top_n, field="top_n", min_value=1, max_value=25)
        if not demo and not (effective_location and effective_location.strip()):
            return build_guidance_response(
                status="needs_input",
                agent_summary="Falta la ubicación para buscar gasolineras cercanas (ciudad o CP).",
                already_known={
                    k: v
                    for k, v in {
                        "fuel_type": normalized_fuel,
                        "radius_km": float(dec_radius) if dec_radius is not None else 10.0,
                    }.items()
                    if v is not None
                },
                missing_fields=[
                    MissingFieldSpec(
                        field="location",
                        label="Ciudad, código postal o enlace de lugar Google Maps (sin calle)",
                        required=True,
                    )
                ],
                questions_for_user=[
                    "¿En qué ciudad o código postal quieres buscar gasolineras? "
                    "(basta el municipio o CP, sin calle)."
                ],
                never_ask_for=["dirección exacta", "calle y número", "DNI/NIF"],
                next_call_hint=NextCallHint(
                    tool="find_nearby_fuel",
                    arguments={
                        "location": "<ciudad o CP>",
                        **({"fuel_type": normalized_fuel} if normalized_fuel else {}),
                    },
                ),
            )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=demo,
            profile_mode=profile_mode,
            explicit_profile_complete=(normalized_fuel is not None),
            tool_name="find_nearby_fuel",
            known_args={
                "location": effective_location,
                "fuel_type": normalized_fuel,
                "radius_km": float(dec_radius) if dec_radius is not None else 10.0,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)
    except MapUrlParseError as exc:
        return build_error_response(
            code="INVALID_MAPS_URL",
            message=str(exc),
            hint="Pasa solo 'location' o 'maps_url' con un enlace oficial Google/Apple Maps.",
            source="maps_url_parser",
        )

    from peseta_cli.services.fuel import run_nearby_fuel
    from peseta_core.fuel_errors import FuelError

    try:
        bundle = run_nearby_fuel(
            location_query=effective_location,
            demo=demo,
            fuel_type=normalized_fuel,
            liters_to_refuel=dec_liters,
            radius_km=dec_radius or Decimal("10"),
            consumption_l_per_100km=dec_cons,
            one_way_detour=one_way_detour,
            time_value_eur_h=dec_time_val or Decimal("0"),
            exclude_low_cost=exclude_low_cost,
            major_brands_only=major_brands_only,
            include_brands=norm_inc,
            exclude_brands=norm_exc,
            brand_discounts=norm_disc,
            ignore_discounts=ignore_discounts,
            verify_detour=verify_detour,
            top_n=int_top or 5,
            include_qr=False,
            offline=offline,
            use_profile=use_profile,
        )
    except MapUrlParseError as exc:
        return build_error_response(
            code="INVALID_MAPS_URL",
            message=_rewrite_cli_flags_for_mcp(str(exc)),
            hint="Pasa solo 'location' o 'maps_url' con un enlace oficial Google/Apple Maps.",
            source="maps_url_parser",
        )
    except FuelError as exc:
        return build_error_response(
            code="MITECO_UNAVAILABLE" if exc.details else "NEARBY_FUEL_ERROR",
            message=_rewrite_cli_flags_for_mcp(str(exc)),
            hint="Reintenta más tarde o comprueba la ubicación solicitada.",
            source="miteco_fuel",
            details=exc.details,
        )
    res = bundle.result
    data_out, assumptions, warnings = compact_nearby_fuel(res, detail_level=dl)
    if demo and any(
        val is not None
        for val in (
            location,
            maps_url,
            fuel_type,
            liters,
            consumption_l_per_100km,
            brand_discounts,
        )
    ):
        warnings.append(
            "Modo demo activo: se usan datos de ejemplo; omite demo=True para usar tus cifras."
        )
    status: Literal["ok", "degraded"] = "degraded" if res.degraded_mode else "ok"
    nearby_facts: dict[str, Any] = {
        "fuel_type": res.fuel_type,
        "candidate_count": res.candidate_count,
        "best_station": res.best_stop.rotulo if res.best_stop is not None else None,
        "best_price_eur_l": str(res.best_stop.price_eur_l) if res.best_stop is not None else None,
        "per_fill_savings_eur": (
            str(res.best_stop.estimated_savings_eur) if res.best_stop is not None else None
        ),
        "degraded_mode": res.degraded_mode,
    }
    return McpToolResponse[NearbyFuelResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_nearby_fuel(res),
        facts={k: v for k, v in nearby_facts.items() if v is not None},
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def optimize_ev_route(
    demo: bool = False,
    origin: str | None = None,
    destination: str | None = None,
    waypoints: list[str] | None = None,
    via_points: list[str] | str | None = None,
    maps_url: str | None = None,
    bateria_kwh: float | str | None = None,
    consumo_ev_kwh_100km: float | str | None = None,
    potencia_max_dc_kw: float | str | None = None,
    soc_inicial_pct: float | str = 80.0,
    margen_llegada_pct: int | str | None = None,
    valor_tiempo_eur_h: float | str = 0.0,
    round_trip: bool = False,
    avoid_tolls: bool | None = None,
    verify_detour: bool = False,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Optimiza ruta eléctrica EV (paradas DC con curva de carga y enlaces Maps)."""
    try:
        dl = _normalize_detail_level(detail_level)
        eff_waypoints = _merge_via_points(waypoints, via_points)
        eff_origin, eff_dest, eff_url = route_embedded_maps_url(origin, destination, maps_url)
        dec_bat = normalize_decimal(
            bateria_kwh, field="bateria_kwh", min_value=Decimal("5"), allow_thousands_dot=True
        )
        dec_cons = normalize_decimal(
            consumo_ev_kwh_100km, field="consumo_ev_kwh_100km", min_value=Decimal("1")
        )
        dec_dc = normalize_decimal(
            potencia_max_dc_kw, field="potencia_max_dc_kw", min_value=Decimal("3")
        )
        int_soc = normalize_percent_level(soc_inicial_pct, field="soc_inicial_pct")
        int_margin = normalize_int(
            margen_llegada_pct, field="margen_llegada_pct", min_value=5, max_value=50
        )
        dec_time_val = normalize_decimal(
            valor_tiempo_eur_h, field="valor_tiempo_eur_h", min_value=Decimal("0")
        )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=demo,
            profile_mode=profile_mode,
            explicit_profile_complete=(
                dec_bat is not None and dec_cons is not None and dec_dc is not None
            ),
            tool_name="optimize_ev_route",
            known_args={
                "origin": eff_origin,
                "destination": eff_dest,
                "maps_url": "<enlace_maps_recibido>" if eff_url else None,
                "bateria_kwh": float(dec_bat) if dec_bat is not None else None,
                "consumo_ev_kwh_100km": float(dec_cons) if dec_cons is not None else None,
                "potencia_max_dc_kw": float(dec_dc) if dec_dc is not None else None,
                "soc_inicial_pct": int_soc if int_soc is not None else 80,
                "avoid_tolls": avoid_tolls,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.ev_route import run_ev_route_optimization
    from peseta_core.ev import EvRouteError, EvRouteOptimizationResult
    from peseta_core.fuel_errors import FuelError, MapUrlParseError

    if not demo:
        known_ev: dict[str, Any] = {}
        ev_missing_origin = False
        if eff_url is not None and not (eff_origin and eff_dest):
            try:
                maps_info, ev_missing_origin, _ = _inspect_maps_url_for_guidance(eff_url)
                known_ev.update(maps_info)
            except MapUrlParseError as exc:
                return build_error_response(
                    code="INVALID_MAPS_URL",
                    message=str(exc),
                    hint="Usa un enlace https:// oficial de Google Maps o Apple Maps.",
                    source="maps_url_parser",
                )
        if eff_origin:
            orig_label = _sanitize_maps_place_label(
                eff_origin, fallback="" if eff_url is not None else "Origen (Maps)"
            )
            if orig_label:
                known_ev["origin"] = orig_label
        if eff_dest:
            known_ev["destination"] = _sanitize_maps_place_label(
                eff_dest, fallback="Destino (Maps)"
            )
        if dec_bat is not None:
            known_ev["bateria_kwh"] = float(dec_bat)
        if dec_cons is not None:
            known_ev["consumo_ev_kwh_100km"] = float(dec_cons)
        if eff_url is None and not (eff_origin and eff_dest):
            return build_guidance_response(
                status="needs_input",
                agent_summary="Faltan origen y destino (o enlace Maps) para la ruta EV.",
                already_known=known_ev,
                missing_fields=[
                    MissingFieldSpec(field="origin", label="Ciudad o CP de origen", required=True),
                    MissingFieldSpec(
                        field="destination", label="Ciudad o CP de destino", required=True
                    ),
                ],
                questions_for_user=[
                    "¿Cuál es la ciudad (o CP) de salida y destino, o enlace de Google Maps?",
                    *(
                        []
                        if dec_bat is not None
                        else [
                            "¿Qué batería útil (kWh) y consumo medio (kWh/100km) tiene tu EV? "
                            "(ej. 60 kWh, 17 kWh/100km)."
                        ]
                    ),
                ],
                never_ask_for=["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
                next_call_hint=NextCallHint(
                    tool="optimize_ev_route",
                    arguments={
                        **known_ev,
                        "origin": "<ciudad o CP>",
                        "destination": "<ciudad o CP>",
                        "bateria_kwh": float(dec_bat) if dec_bat is not None else "<bateria_kwh>",
                    },
                ),
            )
        if ev_missing_origin and not eff_origin:
            return build_guidance_response(
                status="needs_input",
                agent_summary="El enlace móvil EV usa 'Mi ubicación'; pide solo ciudad o CP.",
                already_known=known_ev,
                missing_fields=[
                    MissingFieldSpec(
                        field="origin", label="Ciudad o CP de salida (sin calle)", required=True
                    )
                ],
                questions_for_user=[
                    "¿Desde qué ciudad o código postal sales? (basta ciudad o CP, sin calle)."
                ],
                never_ask_for=["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
                next_call_hint=NextCallHint(
                    tool="optimize_ev_route",
                    arguments={**known_ev, "maps_url": "<enlace_maps_recibido>", "origin": "<CP>"},
                ),
            )
        if dec_bat is None:
            from peseta_cli.services.profile import load_profile_readonly

            prof_bat = load_profile_readonly().profile.bateria_kwh if use_profile else None
            if prof_bat is None:
                return build_guidance_response(
                    status="needs_input",
                    agent_summary="Falta la batería útil (kWh) para calcular paradas EV.",
                    already_known=known_ev,
                    missing_fields=[
                        MissingFieldSpec(
                            field="bateria_kwh",
                            label="Batería útil (kWh)",
                            required=True,
                            suggested_default=60,
                        ),
                        MissingFieldSpec(
                            field="consumo_ev_kwh_100km",
                            label="Consumo medio (kWh/100km)",
                            required=False,
                            suggested_default=17,
                        ),
                    ],
                    questions_for_user=[
                        "¿Cuántos kWh útiles de batería tiene tu EV (ej. 60 kWh) y qué consumo "
                        "medio aproximado (ej. 17 kWh/100km)?",
                        "¿Con qué porcentaje de carga sales aproximadamente (ej. 80%)?",
                    ],
                    never_ask_for=["dirección exacta", "DNI/NIF", "matrícula"],
                    next_call_hint=NextCallHint(
                        tool="optimize_ev_route",
                        arguments={
                            **{
                                k: v
                                for k, v in known_ev.items()
                                if not (eff_url is not None and k in {"origin", "destination"})
                            },
                            **({"maps_url": "<enlace_maps_recibido>"} if eff_url else {}),
                            "bateria_kwh": "<kWh>",
                            "consumo_ev_kwh_100km": 17.0,
                            "soc_inicial_pct": int_soc if int_soc is not None else 80,
                        },
                    ),
                )

    try:
        bundle = run_ev_route_optimization(
            demo=demo,
            origin=eff_origin,
            destination=eff_dest,
            waypoints=eff_waypoints,
            maps_url=eff_url,
            bateria_kwh=dec_bat,
            consumo_ev_kwh_100km=dec_cons,
            potencia_max_dc_kw=dec_dc,
            soc_inicial_pct=Decimal(int_soc if int_soc is not None else 80),
            margen_llegada_pct=int_margin,
            valor_tiempo_eur_h=dec_time_val or Decimal("0"),
            round_trip=round_trip,
            avoid_tolls=avoid_tolls,
            include_qr=False,
            offline=offline,
            verify_detour=verify_detour,
            use_profile=use_profile,
        )
    except (MapUrlParseError, FuelError, EvRouteError) as exc:
        err_code = (
            "INVALID_MAPS_URL"
            if isinstance(exc, MapUrlParseError)
            else (getattr(exc, "code", None) or "EV_ROUTE_ERROR")
        )
        return build_error_response(
            code=err_code,
            message=_rewrite_cli_flags_for_mcp(str(exc)),
            hint=_rewrite_cli_flags_for_mcp(
                getattr(exc, "hint", None)
                or "Revisa origen/destino, batería útil (kWh) y enlace de Maps."
            ),
            source="ev_route",
            details=getattr(exc, "details", None),
        )
    res = bundle.result
    data_out, assumptions, warnings = compact_ev_route(res, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if res.degraded_mode else "ok"
    return McpToolResponse[EvRouteOptimizationResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_ev_route(res),
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def audit_insurance_policies(
    demo: bool = False,
    current_pdf_path: str | None = None,
    quote_pdf_paths: list[str] | None = None,
    line_of_business: str = "AUTO",
    provider: str | None = None,
    model: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Audita póliza PDF actual frente a 1-3 presupuestos con citas y art. 22 LCS."""
    try:
        dl = _normalize_detail_level(detail_level)
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    if not demo and (not current_pdf_path or not quote_pdf_paths):
        return build_guidance_response(
            status="needs_input",
            agent_summary="Faltan rutas PDF de la póliza actual y/o presupuestos a comparar.",
            already_known={
                "line_of_business": line_of_business,
                **({"current_pdf_path": "<pdf_recibido>"} if current_pdf_path else {}),
                **({"quotes_count": len(quote_pdf_paths)} if quote_pdf_paths else {}),
            },
            missing_fields=[
                MissingFieldSpec(field="current_pdf_path", label="PDF de póliza actual"),
                MissingFieldSpec(
                    field="quote_pdf_paths", label="1 a 3 PDFs de presupuestos alternativos"
                ),
            ],
            questions_for_user=[
                "Indícame la ruta local al PDF de tu póliza actual y de 1 a 3 presupuestos "
                "alternativos (o usa demo=True para probar el ejemplo)."
            ],
            never_ask_for=["DNI/NIF", "IBAN", "matrícula", "datos médicos"],
            next_call_hint=NextCallHint(
                tool="audit_insurance_policies",
                arguments={
                    "current_pdf_path": "<ruta_poliza.pdf>",
                    "quote_pdf_paths": ["<presupuesto_1.pdf>"],
                    "line_of_business": line_of_business,
                },
            ),
        )

    from peseta_cli.services.insurance import run_insurance_audit
    from peseta_core.insurance import InsuranceAuditResult

    bundle = run_insurance_audit(
        demo=demo,
        current_pdf=Path(current_pdf_path) if current_pdf_path else None,
        quote_pdfs=[Path(p) for p in quote_pdf_paths] if quote_pdf_paths else None,
        line_of_business=line_of_business,
        provider=provider,
        model=model,
    )
    res = bundle.result
    data_out, assumptions, warnings = compact_insurance_audit(res, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if res.degraded_mode else "ok"
    return McpToolResponse[InsuranceAuditResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_insurance_audit(res),
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def simulate_gas_tur(
    demo: bool = False,
    qr_input: str | None = None,
    kwh: float | str | None = None,
    m3: float | str | None = None,
    pcs: float | str = 11.7,
    days: int | str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    toll: str | None = None,
    current_eur: float | str | None = None,
    postal_code: str | None = None,
    territory: str | None = None,
    no_permanence_only: bool = False,
    regulated_only: bool = False,
    include_local_offers: bool = False,
    offline: bool = False,
    profile_mode: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Simula tarifas de Gas Natural (QR CNMC, RL.1/RL.2/RL.3, TUR BOE e IEH)."""
    from peseta_core.gas import GasError, GasSimulationOutput

    try:
        dl = _normalize_detail_level(detail_level)
        eff_territory = normalize_territory(territory)
        dec_kwh = normalize_decimal(
            kwh, field="kwh", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_m3 = normalize_decimal(m3, field="m3", min_value=Decimal("0"), allow_thousands_dot=True)
        dec_pcs = normalize_decimal(pcs, field="pcs", min_value=Decimal("0.1"))
        int_days = normalize_int(days, field="days", min_value=1, max_value=400)
        dec_cur = normalize_decimal(
            current_eur, field="current_eur", min_value=Decimal("0"), allow_thousands_dot=True
        )
        if not demo and not qr_input and dec_kwh is None and dec_m3 is None:
            return build_guidance_response(
                status="needs_input",
                agent_summary=("Faltan datos de consumo de gas (kWh, m³ o URL QR CNMC de gas)."),
                already_known={
                    k: v
                    for k, v in {
                        "toll": toll,
                        "days": int_days,
                        "territory": eff_territory,
                    }.items()
                    if v is not None
                },
                missing_fields=[
                    MissingFieldSpec(
                        field="kwh",
                        label="Consumo del periodo en kWh (o m³)",
                        required=True,
                        suggested_default=450,
                    ),
                    MissingFieldSpec(
                        field="toll",
                        label="Peaje de acceso (RL1/RL2/RL3)",
                        required=False,
                        choices=["RL1", "RL2", "RL3"],
                    ),
                ],
                questions_for_user=[
                    "¿Cuántos kWh (o m³) consumiste en tu última factura de gas y de cuántos "
                    "días fue? (también sirve la URL del QR CNMC de gas).",
                    "¿Sabes si tu peaje es RL1 (solo cocina/agua caliente), RL2 (calefacción) "
                    "o RL3?",
                ],
                never_ask_for=["CUPS", "DNI/NIF", "IBAN", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="simulate_gas_tur",
                    arguments={
                        "kwh": "<kWh>",
                        "days": int_days if int_days is not None else "<dias_factura>",
                        "toll": toll or "<RL1|RL2>",
                    },
                ),
            )
        use_profile, prompt_dict = _resolve_mcp_profile_decision(
            demo=demo,
            profile_mode=profile_mode,
            explicit_profile_complete=(eff_territory is not None),
            tool_name="simulate_gas_tur",
            known_args={
                "kwh": float(dec_kwh) if dec_kwh is not None else None,
                "m3": float(dec_m3) if dec_m3 is not None else None,
                "days": int_days,
                "toll": toll,
                "territory": eff_territory,
            },
        )
        if prompt_dict is not None:
            return prompt_dict
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    try:
        parsed_start = date.fromisoformat(start_date.strip()) if start_date else None
        parsed_end = date.fromisoformat(end_date.strip()) if end_date else None
    except ValueError as exc:
        raise GasError(f"Fecha inválida en simulate_gas_tur: {exc}") from exc

    from peseta_cli.services.gas import run_gas_simulation

    bundle = run_gas_simulation(
        demo=demo,
        qr_input=qr_input,
        kwh=dec_kwh,
        m3=dec_m3,
        pcs=dec_pcs or Decimal("11.7"),
        days=int_days or 60,
        start_date=parsed_start,
        end_date=parsed_end,
        toll=toll,
        current_eur=dec_cur,
        postal_code=postal_code,
        territorio=eff_territory,
        sin_permanencia=no_permanence_only,
        solo_regulada=regulated_only,
        incluir_locales=include_local_offers,
        offline=offline,
        use_profile=use_profile,
    )
    out = bundle.output
    data_out, assumptions, warnings = compact_gas(out, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if out.degraded_mode else "ok"
    gas_facts: dict[str, Any] = {
        "territory": out.territory,
        "inferred_toll": out.inferred_toll,
        "degraded_mode": out.degraded_mode,
    }
    if out.best_simulation is not None:
        gas_facts["best_offer_annual_eur"] = str(out.best_simulation.annualized_eur)
        if out.baseline_annualized_eur is not None:
            gas_facts["annual_savings_eur"] = str(
                out.baseline_annualized_eur - out.best_simulation.annualized_eur
            )
    return McpToolResponse[GasSimulationOutput](
        data=data_out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_gas(out),
        facts=gas_facts,
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def compare_heating_systems(
    demo: bool = False,
    thermal_demand_kwh: float | str | None = None,
    surface_m2: float | str | None = None,
    climate_zone: str = "D",
    insulation: str = "medio",
    current_system: str | None = None,
    switch_cost_eur: float | str | None = None,
    scop: float | str | None = None,
    scop_aire_aire: float | str | None = None,
    heating_oil_price_eur_l: float | str | None = None,
    electric_offpeak_storage: bool = False,
    postal_code: str | None = None,
    territory: str | None = None,
    offline: bool = False,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Compara calefacción (gas, aerotermia, aire_aire, eléctrico, gasóleo C)."""
    from peseta_core.gas import HeatingComparisonOutput

    try:
        dl = _normalize_detail_level(detail_level)
        eff_territory = normalize_territory(territory)
        dec_demand = normalize_decimal(
            thermal_demand_kwh,
            field="thermal_demand_kwh",
            min_value=Decimal("0.01"),
            allow_thousands_dot=True,
        )
        dec_m2 = normalize_decimal(
            surface_m2,
            field="surface_m2",
            min_value=Decimal("1"),
            allow_thousands_dot=True,
        )
        dec_switch = normalize_decimal(
            switch_cost_eur,
            field="switch_cost_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_scop = normalize_decimal(scop, field="scop", min_value=Decimal("0.5"))
        dec_scop_a2a = normalize_decimal(
            scop_aire_aire, field="scop_aire_aire", min_value=Decimal("0.5")
        )
        dec_oil = normalize_decimal(
            heating_oil_price_eur_l,
            field="heating_oil_price_eur_l",
            min_value=Decimal("0.01"),
        )
        if not demo and dec_demand is None and dec_m2 is None:
            known: dict[str, Any] = {"climate_zone": climate_zone, "insulation": insulation}
            if current_system:
                known["current_system"] = current_system
            if eff_territory:
                known["territory"] = eff_territory
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Falta la demanda térmica anual (kWh) o la superficie (m²) para comparar "
                    "sistemas de calefacción."
                ),
                already_known=known,
                missing_fields=[
                    MissingFieldSpec(
                        field="surface_m2",
                        label="Superficie calefactada (m²)",
                        required=True,
                        suggested_default=90,
                    ),
                    MissingFieldSpec(
                        field="thermal_demand_kwh",
                        label="Demanda térmica anual útil (kWh/año, opcional si indicas m²)",
                        required=False,
                    ),
                ],
                questions_for_user=[
                    "¿Cuántos m² calefactas (o qué demanda térmica anual en kWh conoces) y "
                    "cuál es tu zona climática CTE (A-E)?"
                ],
                never_ask_for=["CUPS", "DNI/NIF", "IBAN", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="compare_heating_systems",
                    arguments={
                        **known,
                        "surface_m2": "<m2>",
                    },
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.gas import run_heating_comparison

    out = run_heating_comparison(
        demo=demo,
        thermal_demand_kwh=dec_demand,
        surface_m2=dec_m2,
        climate_zone=climate_zone,
        insulation=insulation,
        current_system=current_system,
        switch_cost_eur=dec_switch,
        scop=dec_scop,
        scop_aire_aire=dec_scop_a2a,
        heating_oil_price_eur_l=dec_oil,
        electric_offpeak_storage=electric_offpeak_storage,
        postal_code=postal_code,
        territorio=eff_territory,
        offline=offline,
    )
    data_out, assumptions, warnings = compact_heating(out, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if out.degraded_mode else "ok"
    heating_facts: dict[str, Any] = {
        "cheapest_system": out.cheapest_system.system_id,
        "cheapest_annual_eur": str(out.cheapest_system.total_annual_eur),
        "climate_zone": out.climate_zone,
        "degraded_mode": out.degraded_mode,
    }
    if out.payback is not None:
        heating_facts["annual_savings_eur"] = str(out.payback.annual_savings_eur)
        if out.payback.payback_years is not None:
            heating_facts["payback_years"] = str(out.payback.payback_years)
    if dl == "compact":
        return McpToolResponse[dict[str, Any]](
            data=compact_heating_payload(data_out),
            data_freshness=out.data_freshness,
            source=out.source,
            degraded_mode=out.degraded_mode,
            taxes_included=True,
            assumptions=assumptions,
            warnings=warnings,
            status=status,
            agent_summary=summarize_heating(out),
            facts=heating_facts,
            detail_level=dl,
        ).to_safe_dict(exclude_none=True)
    return McpToolResponse[HeatingComparisonOutput](
        data=data_out,
        data_freshness=out.data_freshness,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_heating(out),
        facts=heating_facts,
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def optimize_telco_bundle(
    demo: bool = False,
    min_fiber_mbps: int | str | None = None,
    mobile_lines: str | list[int | str] | None = None,
    needs_landline: bool = False,
    requires_5g: bool = False,
    no_permanence_only: bool = False,
    include_promos: bool = False,
    include_historical: bool = False,
    networks: list[str] | str | None = None,
    excluded_networks: list[str] | str | None = None,
    single_operator_only: bool = False,
    streaming: str | list[str] | None = None,
    current_monthly_eur: float | str | None = None,
    cancellation_penalty_eur: float | str | None = None,
    remaining_commitment_months: int | str | None = None,
    fixed_penalty: bool = False,
    top_n: int = 5,
    offline: bool = False,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Optimiza fibra, fijo, móvil, streaming y cálculo de permanencia en España."""
    try:
        dl = _normalize_detail_level(detail_level)
        int_fiber = normalize_int(min_fiber_mbps, field="min_fiber_mbps", min_value=0)
        norm_nets = normalize_telco_networks(networks, field="networks")
        norm_exc_nets = normalize_telco_networks(excluded_networks, field="excluded_networks")
        norm_stream = normalize_streaming(streaming)
        dec_cur = normalize_decimal(
            current_monthly_eur,
            field="current_monthly_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        dec_pen = normalize_decimal(
            cancellation_penalty_eur,
            field="cancellation_penalty_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        int_rem = normalize_int(
            remaining_commitment_months,
            field="remaining_commitment_months",
            min_value=0,
            max_value=60,
        )
        int_top = normalize_int(top_n, field="top_n", min_value=1, max_value=20)
        norm_mobile_lines: str | None = None
        if isinstance(mobile_lines, list):
            if not mobile_lines:
                raise McpInputValidationError(
                    field="mobile_lines",
                    value=mobile_lines,
                    message="'mobile_lines' no puede ser una lista vacía.",
                    hint="Ejemplo: '50,25' o [50, 25].",
                )
            parts: list[str] = []
            for item in mobile_lines:
                if isinstance(item, bool):
                    raise McpInputValidationError(
                        field="mobile_lines",
                        value=mobile_lines,
                        message="Valor booleano no válido en 'mobile_lines'.",
                        hint="Ejemplo: '50,25' o [50, 25].",
                    )
                token = str(item).strip()
                if not token:
                    raise McpInputValidationError(
                        field="mobile_lines",
                        value=mobile_lines,
                        message="Elemento vacío en 'mobile_lines'.",
                        hint="Ejemplo: '50,25' o [50, 25].",
                    )
                parts.append(token)
            norm_mobile_lines = ",".join(parts)
        elif isinstance(mobile_lines, str):
            norm_mobile_lines = mobile_lines.strip() or None
        elif mobile_lines is not None:
            raise McpInputValidationError(
                field="mobile_lines",
                value=mobile_lines,
                message="'mobile_lines' debe ser texto o lista de GB.",
                hint="Ejemplo: '50,25' o [50, 25].",
            )
        if (
            not demo
            and int_fiber is None
            and norm_mobile_lines is None
            and not needs_landline
            and not norm_stream
            and dec_cur is None
            and dec_pen is None
            and int_rem is None
        ):
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan datos mínimos de fibra, líneas móviles o cuota actual para "
                    "optimizar tu tarifa telco."
                ),
                already_known={},
                missing_fields=[
                    MissingFieldSpec(field="min_fiber_mbps", label="Fibra mínima (Mbps)"),
                    MissingFieldSpec(
                        field="mobile_lines", label="GB por línea móvil (ej. '50,25')"
                    ),
                    MissingFieldSpec(
                        field="current_monthly_eur",
                        label="Cuota mensual actual (EUR/mes)",
                        required=False,
                    ),
                ],
                questions_for_user=[
                    "¿Qué velocidad de fibra necesitas (o solo móvil)?",
                    "¿Cuántas líneas móviles y cuántos GB por línea (ej. 50,25)?",
                    "¿Cuánto pagas al mes ahora (opcional, para calcular ahorro)?",
                ],
                never_ask_for=["DNI/NIF", "IBAN", "número de teléfono", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="optimize_telco_bundle",
                    arguments={"min_fiber_mbps": 600, "mobile_lines": "50,25"},
                ),
            )
        if not demo and (dec_pen is not None or int_rem is not None) and dec_cur is None:
            known_telco: dict[str, Any] = {}
            if int_fiber is not None:
                known_telco["min_fiber_mbps"] = int_fiber
            if norm_mobile_lines is not None:
                known_telco["mobile_lines"] = norm_mobile_lines
            if needs_landline:
                known_telco["needs_landline"] = needs_landline
            if norm_stream:
                known_telco["streaming"] = norm_stream
            if dec_pen is not None:
                known_telco["cancellation_penalty_eur"] = float(dec_pen)
            if int_rem is not None:
                known_telco["remaining_commitment_months"] = int_rem
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Has indicado permanencia/penalización pero falta tu cuota mensual actual "
                    "(EUR/mes) para calcular si compensa cambiar hoy o esperar."
                ),
                already_known=known_telco,
                missing_fields=[
                    MissingFieldSpec(
                        field="current_monthly_eur",
                        label="Cuota mensual actual total (EUR/mes, IVA incluido)",
                        required=True,
                        suggested_default=70,
                    )
                ],
                questions_for_user=[
                    "¿Cuánto pagas ahora en total al mes (EUR/mes con IVA) por tu tarifa actual "
                    "para poder calcular si compensa pagar la penalización?"
                ],
                never_ask_for=["DNI/NIF", "IBAN", "número de teléfono", "dirección exacta"],
                next_call_hint=NextCallHint(
                    tool="optimize_telco_bundle",
                    arguments={**known_telco, "current_monthly_eur": "<eur_mes>"},
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
    from peseta_core.telco import TelcoOptimizationOutput

    out = run_telco_optimization(
        demo=demo,
        min_fiber_mbps=int_fiber if int_fiber is not None else 600,
        mobile_lines=(
            parse_mobile_lines_spec(norm_mobile_lines if norm_mobile_lines else "50,100")
            if not demo
            else None
        ),
        needs_landline=needs_landline,
        requires_5g=requires_5g,
        no_permanence_only=no_permanence_only,
        include_promos=include_promos,
        include_historical=include_historical,
        networks=cast("Any", norm_nets),
        excluded_networks=cast("Any", norm_exc_nets),
        single_operator_only=single_operator_only,
        streaming_services=cast("Any", norm_stream),
        current_monthly_eur=dec_cur,
        cancellation_penalty_eur=dec_pen,
        remaining_commitment_months=int_rem,
        fixed_penalty=fixed_penalty,
        top_n=int_top or 5,
        offline=offline,
    )
    data_out, assumptions, warnings = compact_telco(out, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if out.degraded_mode else "ok"
    telco_facts: dict[str, Any] = {
        "best_operators": list(out.best_overall.operators),
        "best_monthly_eur": str(out.best_overall.definitive_monthly_eur),
        "annual_savings_eur": (
            str(out.annual_savings_eur) if out.annual_savings_eur is not None else None
        ),
        "catalog_source": out.catalog_source,
        "degraded_mode": out.degraded_mode,
    }
    if out.commitment_analysis is not None:
        ca = out.commitment_analysis
        telco_facts["recommendation"] = ca.recommendation
        telco_facts["break_even_months"] = (
            str(ca.break_even_months) if ca.break_even_months is not None else None
        )
        telco_facts["net_advantage_switch_now_vs_wait_eur"] = str(
            ca.net_advantage_switch_now_vs_wait_eur
        )
    return McpToolResponse[TelcoOptimizationOutput](
        data=data_out,
        data_freshness=out.catalog_updated_at,
        source=out.source,
        degraded_mode=out.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_telco(out),
        facts={k: v for k, v in telco_facts.items() if v is not None},
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def analyze_insurance_deductible(
    demo: bool = False,
    comprehensive_premium_eur: float | str | None = None,
    deductible_premium_eur: float | str | None = None,
    deductible_amount_eur: float | str | None = None,
    third_party_premium_eur: float | str | None = None,
    vehicle_market_value_eur: float | str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Compara todo riesgo, franquicia y terceros (equilibrio y escenarios 1/3/5 años)."""
    from peseta_core.insurance import InsuranceDeductibleAnalysisResult

    try:
        dl = _normalize_detail_level(detail_level)
        dec_comp = normalize_decimal(
            comprehensive_premium_eur,
            field="comprehensive_premium_eur",
            min_value=Decimal("0.01"),
            allow_thousands_dot=True,
        )
        dec_ded_p = normalize_decimal(
            deductible_premium_eur,
            field="deductible_premium_eur",
            min_value=Decimal("0.01"),
            allow_thousands_dot=True,
        )
        dec_ded_a = normalize_decimal(
            deductible_amount_eur,
            field="deductible_amount_eur",
            min_value=Decimal("0.01"),
            allow_thousands_dot=True,
        )
        dec_tp = normalize_decimal(
            third_party_premium_eur,
            field="third_party_premium_eur",
            min_value=Decimal("0.01"),
            allow_thousands_dot=True,
        )
        dec_val = normalize_decimal(
            vehicle_market_value_eur,
            field="vehicle_market_value_eur",
            min_value=Decimal("1"),
            allow_thousands_dot=True,
        )
        if not demo and (dec_comp is None or dec_ded_p is None or dec_ded_a is None):
            known = {
                k: v
                for k, v in {
                    "comprehensive_premium_eur": float(dec_comp) if dec_comp else None,
                    "deductible_premium_eur": float(dec_ded_p) if dec_ded_p else None,
                    "deductible_amount_eur": float(dec_ded_a) if dec_ded_a else None,
                    "third_party_premium_eur": float(dec_tp) if dec_tp else None,
                    "vehicle_market_value_eur": float(dec_val) if dec_val else None,
                }.items()
                if v is not None
            }
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan primas de todo riesgo (sin/con franquicia) o importe de franquicia."
                ),
                already_known=known,
                missing_fields=[
                    MissingFieldSpec(
                        field="comprehensive_premium_eur",
                        label="Prima anual todo riesgo sin franquicia (EUR)",
                    ),
                    MissingFieldSpec(
                        field="deductible_premium_eur",
                        label="Prima anual todo riesgo con franquicia (EUR)",
                    ),
                    MissingFieldSpec(
                        field="deductible_amount_eur",
                        label="Franquicia por parte culpable (EUR)",
                    ),
                ],
                questions_for_user=[
                    "¿Qué primas anuales te han presupuestado para todo riesgo sin franquicia, "
                    "con franquicia y qué importe de franquicia tiene (opcional: terceros y valor "
                    "venal)?"
                ],
                never_ask_for=["matrícula", "DNI/NIF", "IBAN", "número de póliza"],
                next_call_hint=NextCallHint(
                    tool="analyze_insurance_deductible",
                    arguments={
                        **known,
                        "comprehensive_premium_eur": "<eur>",
                        "deductible_premium_eur": "<eur>",
                        "deductible_amount_eur": "<eur>",
                    },
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.insurance import run_insurance_deductible_analysis

    res = run_insurance_deductible_analysis(
        demo=demo,
        comprehensive_premium_eur=dec_comp,
        deductible_premium_eur=dec_ded_p,
        deductible_amount_eur=dec_ded_a,
        third_party_premium_eur=dec_tp,
        vehicle_market_value_eur=dec_val,
    )
    data_out, assumptions, warnings = compact_insurance_deductible(res, detail_level=dl)
    ded_facts: dict[str, Any] = {
        "annual_savings_deductible_eur": str(res.annual_savings_deductible_vs_comprehensive_eur),
        "annual_savings_third_party_eur": str(res.annual_savings_third_party_vs_comprehensive_eur),
        "break_even_months": res.break_even_months_no_claim,
        "high_premium_to_value_alert": res.high_premium_to_value_alert,
    }
    return McpToolResponse[InsuranceDeductibleAnalysisResult](
        data=data_out,
        data_freshness=datetime.now(UTC),
        source=res.source,
        degraded_mode=False,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status="ok",
        agent_summary=summarize_insurance_deductible(res),
        facts={k: v for k, v in ded_facts.items() if v is not None},
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def compare_insurance_renewals(
    demo: bool = False,
    previous_pdf: str | None = None,
    current_pdf: str | None = None,
    line_of_business: str = "auto",
    reference_date: str | None = None,
    notice_date: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Compara renovación (.pdf/.json) frente a la póliza anterior (art. 22 LCS)."""
    try:
        dl = _normalize_detail_level(detail_level)
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    if not demo and (not previous_pdf or not current_pdf):
        return build_guidance_response(
            status="needs_input",
            agent_summary="Faltan las rutas de la póliza anterior y de renovación (.pdf o .json).",
            already_known={"line_of_business": line_of_business},
            missing_fields=[
                MissingFieldSpec(field="previous_pdf", label="Póliza anterior (.pdf o .json)"),
                MissingFieldSpec(
                    field="current_pdf", label="Propuesta o recibo de renovación (.pdf o .json)"
                ),
            ],
            questions_for_user=[
                "Indícame las rutas locales a la póliza anterior y a la renovación (.pdf o .json) "
                "para detectar subidas y recortes bajo el art. 22 LCS."
            ],
            never_ask_for=["DNI/NIF", "IBAN", "matrícula", "datos médicos"],
            next_call_hint=NextCallHint(
                tool="compare_insurance_renewals",
                arguments={
                    "previous_pdf": "<anterior.pdf>",
                    "current_pdf": "<renovacion.pdf>",
                    "line_of_business": line_of_business,
                },
            ),
        )

    from peseta_cli.services.insurance import run_insurance_renewal_comparison
    from peseta_core.insurance import InsuranceRenewalComparisonResult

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
    data_out, assumptions, warnings = compact_insurance_renewal(result, detail_level=dl)
    return McpToolResponse[InsuranceRenewalComparisonResult](
        data=data_out,
        data_freshness=datetime.now(UTC),
        source=result.source,
        degraded_mode=False,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status="ok",
        agent_summary=summarize_insurance_renewal(result),
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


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
    from peseta_cli.services.insurance import run_insurance_cancellation_letter
    from peseta_core.insurance import (
        VALID_CANCELLATION_DOCUMENT_TYPES,
        CancellationLetterResult,
        DeliveryChannel,
        InsuranceError,
    )

    valid_channels = {"burofax", "correo_electronico_certificado", "ambos"}
    if delivery_channel not in valid_channels:
        raise InsuranceError(
            f"Canal no válido: '{delivery_channel}'. Usa: "
            "burofax, correo_electronico_certificado o ambos."
        )
    normalized_doc = document_type.strip().lower().replace("_", "-")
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
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Falta la fecha de vencimiento (YYYY-MM-DD) para calcular el plazo art. 22 LCS."
                ),
                already_known={
                    "insurer": insurer,
                    "line_of_business": line_of_business,
                    "document_type": normalized_doc,
                    "delivery_channel": delivery_channel,
                },
                missing_fields=[
                    MissingFieldSpec(
                        field="expiry_date",
                        label="Fecha de vencimiento de la póliza (YYYY-MM-DD)",
                        required=True,
                    )
                ],
                questions_for_user=[
                    "¿Cuál es la fecha de vencimiento de tu póliza (YYYY-MM-DD) para calcular el "
                    "plazo legal de baja/oposición (art. 22 LCS)?",
                    "¿Con qué aseguradora la tienes contratada? (si quieres, puedo dejar el "
                    "marcador sin datos personales).",
                ],
                never_ask_for=["DNI/NIF completo (solo marcador local)", "IBAN", "datos médicos"],
                next_call_hint=NextCallHint(
                    tool="generate_cancellation_letter",
                    arguments={
                        "expiry_date": "<YYYY-MM-DD>",
                        "insurer": insurer,
                        "line_of_business": line_of_business,
                        "document_type": normalized_doc,
                    },
                ),
            )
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
    if (
        not demo
        and not result.insurer_directory_matched
        and eff_insurer.strip() != "[NOMBRE_ASEGURADORA]"
    ):
        extra_warnings.append(
            f"La aseguradora '{eff_insurer.strip()}' no coincide con el directorio SAC verificado; "
            "verifica manualmente el canal oficial de notificaciones antes de enviar el escrito."
        )
    warnings = clean_mcp_texts([*result.warnings, *extra_warnings])
    cleaned_checklist = clean_mcp_texts(list(result.checklist))
    data_out = result.model_copy(update={"warnings": warnings, "checklist": cleaned_checklist})
    return McpToolResponse[CancellationLetterResult](
        data=data_out,
        data_freshness=datetime.now(UTC),
        source="demo.json" if demo else "local:art22_lcs",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "Plazos calculados por meses naturales conforme al art. 22 de la Ley 50/1980 (LCS).",
            "Borrador orientativo sin PII real; sustituye los marcadores entre corchetes en local.",
        ],
        warnings=warnings,
        status="ok",
        agent_summary=(
            f"Escrito '{normalized_doc}' ({result.insurer}): "
            f"plazo {result.legal_deadlines.status} "
            f"(límite {result.legal_deadlines.policyholder_cancel_deadline.isoformat()})."
        ),
    ).to_safe_dict(exclude_none=True)


def get_user_profile() -> dict[str, Any]:
    """Devuelve preferencias locales guardadas (o fábrica) y política MCP sin PII."""
    from peseta_cli.services.profile import show_profile
    from peseta_core.profile import ProfileSnapshot

    snap = show_profile()
    state = "guardado" if snap.persisted else "fábrica"
    return McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=snap.updated_at or datetime.now(UTC),
        source="sqlite:user_profile" if snap.persisted else "factory_defaults",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "Sin PII (no guarda CUPS, DNI, IBAN ni direcciones).",
            "mcp_profile_policy: 'ask', 'always' o 'never'.",
        ],
        warnings=[],
        status="ok",
        agent_summary=(
            f"Perfil ({state}, política MCP '{snap.mcp_profile_policy}'): "
            f"{snap.profile.territorio}, {snap.profile.carburante}, "
            f"{snap.profile.consumo_l_100km} L/100km, P1/P2 "
            f"{snap.profile.potencia_p1_kw}/{snap.profile.potencia_p2_kw} kW."
        ),
    ).to_safe_dict(exclude_none=True)


def save_user_profile(
    territorio: str | None = None,
    bono_social: str | None = None,
    carburante: str | None = None,
    consumo_l_100km: float | str | None = None,
    litros_repostaje: float | str | None = None,
    potencia_p1_kw: float | str | None = None,
    potencia_p2_kw: float | str | None = None,
    bateria_kwh: float | str | None = None,
    consumo_ev_kwh_100km: float | str | None = None,
    potencia_max_dc_kw: float | str | None = None,
    margen_llegada_pct: int | None = None,
    deposito_litros: float | str | None = None,
    margen_reserva_pct: int | None = None,
    excluir_low_cost: bool | None = None,
    solo_primeras_marcas: bool | None = None,
    marcas_preferidas: list[str] | str | None = None,
    marcas_excluidas: list[str] | str | None = None,
    limpiar_marcas: bool = False,
    descuentos_marca: dict[str, str] | None = None,
    limpiar_descuentos: bool = False,
    avoid_tolls: bool | None = None,
    evitar_peajes: bool | None = None,
    mcp_profile_policy: str | None = None,
) -> dict[str, Any]:
    """Guarda preferencias locales y/o política MCP en SQLite sin PII."""
    from peseta_cli.services.profile import configure_profile
    from peseta_core.profile import ProfileSnapshot, ProfileValidationError

    try:
        eff_terr = normalize_territory(territorio, field="territorio")
        eff_bono = normalize_bono_social(bono_social)
        norm_fuel = normalize_fuel_type(carburante, field="carburante")
        eff_fuel = "GOA+" if norm_fuel == "GOA_PLUS" else norm_fuel
        dec_cons = normalize_decimal(
            consumo_l_100km, field="consumo_l_100km", min_value=Decimal("0.1")
        )
        dec_litros = normalize_decimal(
            litros_repostaje, field="litros_repostaje", min_value=Decimal("0.1")
        )
        dec_p1 = normalize_decimal(potencia_p1_kw, field="potencia_p1_kw", min_value=Decimal("0.1"))
        dec_p2 = normalize_decimal(potencia_p2_kw, field="potencia_p2_kw", min_value=Decimal("0.1"))
        dec_bat = normalize_decimal(
            bateria_kwh, field="bateria_kwh", min_value=Decimal("5"), allow_thousands_dot=True
        )
        dec_ev_cons = normalize_decimal(
            consumo_ev_kwh_100km, field="consumo_ev_kwh_100km", min_value=Decimal("1")
        )
        dec_dc = normalize_decimal(
            potencia_max_dc_kw, field="potencia_max_dc_kw", min_value=Decimal("3")
        )
        int_ev_m = normalize_int(
            margen_llegada_pct, field="margen_llegada_pct", min_value=5, max_value=50
        )
        dec_dep = normalize_decimal(
            deposito_litros, field="deposito_litros", min_value=Decimal("1")
        )
        int_res = normalize_int(
            margen_reserva_pct, field="margen_reserva_pct", min_value=5, max_value=40
        )
        norm_pref = normalize_brands(marcas_preferidas, field="marcas_preferidas")
        norm_excl = normalize_brands(marcas_excluidas, field="marcas_excluidas")
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    if avoid_tolls is not None and evitar_peajes is not None and avoid_tolls != evitar_peajes:
        raise ProfileValidationError(
            "Conflicto entre 'avoid_tolls' y 'evitar_peajes' con valores distintos."
        )
    eff_evitar_peajes = avoid_tolls if avoid_tolls is not None else evitar_peajes
    snap = configure_profile(
        territorio=eff_terr,
        bono_social=eff_bono,
        carburante=eff_fuel,
        consumo_l_100km=dec_cons,
        litros_repostaje=dec_litros,
        potencia_p1_kw=dec_p1,
        potencia_p2_kw=dec_p2,
        bateria_kwh=dec_bat,
        consumo_ev_kwh_100km=dec_ev_cons,
        potencia_max_dc_kw=dec_dc,
        margen_llegada_pct=int_ev_m,
        deposito_litros=dec_dep,
        margen_reserva_pct=int_res,
        excluir_low_cost=excluir_low_cost,
        solo_primeras_marcas=solo_primeras_marcas,
        marcas_preferidas=norm_pref,
        marcas_excluidas=norm_excl,
        limpiar_marcas=limpiar_marcas,
        descuentos_marca=descuentos_marca,
        limpiar_descuentos=limpiar_descuentos,
        evitar_peajes=eff_evitar_peajes,
        mcp_profile_policy=mcp_profile_policy,
    )
    return McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=snap.updated_at or datetime.now(UTC),
        source="sqlite:user_profile",
        degraded_mode=False,
        taxes_included=True,
        assumptions=["Preferencias persistidas en SQLite local sin PII."],
        warnings=[],
        status="ok",
        agent_summary=(
            f"Perfil guardado (política MCP '{snap.mcp_profile_policy}'): "
            f"{snap.profile.territorio}, {snap.profile.carburante}, "
            f"{snap.profile.consumo_l_100km} L/100km."
        ),
    ).to_safe_dict(exclude_none=True)


def reset_user_profile() -> dict[str, Any]:
    """Restaura perfil de fábrica y política MCP 'ask' en SQLite local."""
    from peseta_cli.services.profile import reset_profile
    from peseta_core.profile import ProfileSnapshot

    snap = reset_profile()
    return McpToolResponse[ProfileSnapshot](
        data=snap,
        data_freshness=datetime.now(UTC),
        source="factory_defaults",
        degraded_mode=False,
        taxes_included=True,
        assumptions=["Perfil restaurado a valores de fábrica y política MCP 'ask'."],
        warnings=[],
        status="ok",
        agent_summary="Perfil restablecido a valores de fábrica (política MCP 'ask').",
    ).to_safe_dict(exclude_none=True)


def generate_executive_report(
    demo: bool = False,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Consolida informe ejecutivo anual desde SQLite (o demo=True) sin PII."""
    try:
        dl = _normalize_detail_level(detail_level)
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.report import generate_executive_report as _build_report
    from peseta_core.reporting import ReportJsonOutput

    report = _build_report(demo=demo)
    data_out = compact_report(report, detail_level=dl)
    warnings: list[str] = []
    if report.is_partial:
        warnings.append(
            f"Informe parcial; faltan verticales: {', '.join(report.missing_verticals)}."
        )
    if not demo and "Nota de fiabilidad:" in report.markdown:
        warnings.append(
            "El total incluye estimaciones marcadas como Degradado, Fallback o Referencia; "
            "no las presentes como ahorro real verificado sin advertirlo."
        )
    return McpToolResponse[ReportJsonOutput](
        data=data_out,
        data_freshness=datetime.now(UTC),
        source="demo.json" if demo else "sqlite:recent_analyses",
        degraded_mode=False,
        taxes_included=True,
        assumptions=[
            "Suma anual recurrente: luz + gas + seguros + telco + hipoteca (excluye ruta).",
        ],
        warnings=warnings,
        status="ok",
        agent_summary=summarize_report(report),
        facts={
            "annual_savings_eur": str(report.total_annual_savings_eur),
            "per_trip_savings_eur": str(report.fuel_route_savings_eur),
            "included_verticals": list(report.included_verticals),
            "is_partial": report.is_partial,
        },
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def analyze_mortgage_bonuses(
    demo: bool = False,
    capital_eur: float | str | None = None,
    plazo_meses: int | str | None = None,
    tin_sin_bonificar_pct: float | str | None = None,
    productos: list[str] | None = None,
    estado_actual: str | None = None,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Evalúa bonificaciones (productos: ['nombre:coste_banco:coste_libre:dto_tin'])."""
    try:
        dl = _normalize_detail_level(detail_level)
        norm_estado = _normalize_enum_arg(
            estado_actual,
            field="estado_actual",
            allowed=("bonificada", "sin_bonificar"),
        )
        dec_cap = normalize_decimal(
            capital_eur,
            field="capital_eur",
            min_value=Decimal("1000"),
            allow_thousands_dot=True,
        )
        int_plazo = normalize_int(plazo_meses, field="plazo_meses", min_value=12, max_value=600)
        dec_tin = normalize_decimal(
            tin_sin_bonificar_pct,
            field="tin_sin_bonificar_pct",
            min_value=Decimal("0"),
            max_value=Decimal("20"),
        )
        if not demo and (dec_cap is None or int_plazo is None or dec_tin is None):
            known_mb = {
                k: v
                for k, v in {
                    "capital_eur": float(dec_cap) if dec_cap is not None else None,
                    "plazo_meses": int_plazo,
                    "tin_sin_bonificar_pct": float(dec_tin) if dec_tin is not None else None,
                    "estado_actual": norm_estado,
                }.items()
                if v is not None
            }
            missing_mb: list[MissingFieldSpec] = []
            if dec_cap is None:
                missing_mb.append(
                    MissingFieldSpec(
                        field="capital_eur",
                        label="Capital pendiente (EUR)",
                        suggested_default=150000,
                    )
                )
            if int_plazo is None:
                missing_mb.append(
                    MissingFieldSpec(
                        field="plazo_meses",
                        label="Plazo restante (meses)",
                        suggested_default=240,
                    )
                )
            if dec_tin is None:
                missing_mb.append(
                    MissingFieldSpec(
                        field="tin_sin_bonificar_pct",
                        label="TIN sin bonificar (%)",
                        suggested_default=3.2,
                    )
                )
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan datos de la hipoteca para evaluar bonificaciones "
                    f"({', '.join(m.field for m in missing_mb)})."
                ),
                already_known=known_mb,
                missing_fields=missing_mb,
                questions_for_user=[
                    "¿Qué capital pendiente (ej. 150.000 €), plazo restante en meses (ej. 240) "
                    "y TIN sin bonificar (ej. 3,20%) tienes?",
                    "¿Qué productos bonificados quieres evaluar (ej. nómina, seguro hogar/vida "
                    "con su coste anual y descuento en TIN)?",
                ],
                never_ask_for=["DNI/NIF", "IBAN", "dirección de la vivienda", "número de préstamo"],
                next_call_hint=NextCallHint(
                    tool="analyze_mortgage_bonuses",
                    arguments={
                        **known_mb,
                        "capital_eur": float(dec_cap) if dec_cap is not None else "<capital_eur>",
                        "plazo_meses": int_plazo if int_plazo is not None else "<plazo_meses>",
                        "tin_sin_bonificar_pct": (
                            float(dec_tin) if dec_tin is not None else "<tin_pct>"
                        ),
                    },
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.mortgage import run_mortgage_bonuses
    from peseta_core.mortgage import MortgageBonusAnalysisResult

    res = run_mortgage_bonuses(
        demo=demo,
        capital_eur=dec_cap,
        plazo_meses=int_plazo,
        tin_sin_bonificar_pct=dec_tin,
        product_specs=productos or [],
        current_status=cast("Literal['bonificada', 'sin_bonificar']", norm_estado or "bonificada"),
    )
    data_out, assumptions, warnings = compact_mortgage_bonuses(res, detail_level=dl)
    return McpToolResponse[MortgageBonusAnalysisResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status="ok",
        agent_summary=summarize_mortgage_bonuses(res),
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def simulate_mortgage_prepayment(
    demo: bool = False,
    capital_pendiente_eur: float | str | None = None,
    tin_pct: float | str | None = None,
    diferencial_pct: float | str | None = None,
    euribor_override_pct: float | str | None = None,
    plazo_meses: int | str | None = None,
    importe_amortizar_eur: float | str | None = None,
    tipo_hipoteca: str | None = None,
    anios_transcurridos: int | str = 3,
    comision_pct: float | str | None = None,
    rendimiento_alternativo_pct: float | str | None = None,
    offline: bool = False,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Simula amortización parcial (cuota vs plazo, LCCI 5/2019 e IRPF)."""
    try:
        dl = _normalize_detail_level(detail_level)
        norm_tipo_hip = _normalize_enum_arg(
            tipo_hipoteca,
            field="tipo_hipoteca",
            allowed=("variable", "fija"),
        )
        dec_cap = normalize_decimal(
            capital_pendiente_eur,
            field="capital_pendiente_eur",
            min_value=Decimal("1000"),
            allow_thousands_dot=True,
        )
        dec_tin = normalize_decimal(
            tin_pct, field="tin_pct", min_value=Decimal("0"), max_value=Decimal("20")
        )
        dec_dif = normalize_decimal(
            diferencial_pct,
            field="diferencial_pct",
            min_value=Decimal("0"),
            max_value=Decimal("10"),
        )
        dec_eur_ovr = normalize_decimal(
            euribor_override_pct,
            field="euribor_override_pct",
            min_value=Decimal("-2"),
            max_value=Decimal("15"),
        )
        int_plazo = normalize_int(plazo_meses, field="plazo_meses", min_value=1, max_value=600)
        dec_imp = normalize_decimal(
            importe_amortizar_eur,
            field="importe_amortizar_eur",
            min_value=Decimal("100"),
            allow_thousands_dot=True,
        )
        int_anios = normalize_int(
            anios_transcurridos, field="anios_transcurridos", min_value=0, max_value=50
        )
        dec_com = normalize_decimal(
            comision_pct, field="comision_pct", min_value=Decimal("0"), max_value=Decimal("5")
        )
        dec_rend = normalize_decimal(
            rendimiento_alternativo_pct,
            field="rendimiento_alternativo_pct",
            min_value=Decimal("0"),
            max_value=Decimal("25"),
        )
        if not demo and (
            dec_cap is None
            or (dec_tin is None and dec_dif is None)
            or int_plazo is None
            or dec_imp is None
        ):
            known_mp = {
                k: v
                for k, v in {
                    "capital_pendiente_eur": float(dec_cap) if dec_cap is not None else None,
                    "tin_pct": float(dec_tin) if dec_tin is not None else None,
                    "diferencial_pct": float(dec_dif) if dec_dif is not None else None,
                    "plazo_meses": int_plazo,
                    "importe_amortizar_eur": float(dec_imp) if dec_imp is not None else None,
                    "tipo_hipoteca": norm_tipo_hip,
                }.items()
                if v is not None
            }
            missing_mp: list[MissingFieldSpec] = []
            if dec_cap is None:
                missing_mp.append(
                    MissingFieldSpec(
                        field="capital_pendiente_eur",
                        label="Capital pendiente (EUR)",
                        suggested_default=140000,
                    )
                )
            if dec_tin is None and dec_dif is None:
                missing_mp.append(
                    MissingFieldSpec(
                        field="tin_pct",
                        label="TIN actual (%) o diferencial_pct si es variable",
                        suggested_default=3.0,
                    )
                )
            if int_plazo is None:
                missing_mp.append(
                    MissingFieldSpec(
                        field="plazo_meses", label="Plazo restante (meses)", suggested_default=240
                    )
                )
            if dec_imp is None:
                missing_mp.append(
                    MissingFieldSpec(
                        field="importe_amortizar_eur",
                        label="Importe a amortizar (EUR)",
                        suggested_default=10000,
                    )
                )
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan datos para simular amortización parcial "
                    f"({', '.join(m.field for m in missing_mp)})."
                ),
                already_known=known_mp,
                missing_fields=missing_mp,
                questions_for_user=[
                    "¿Cuál es el capital pendiente (ej. 140.000 €), TIN actual (ej. 3,0%), "
                    "plazo restante (meses, ej. 240) e importe a amortizar (ej. 10.000 €)?"
                ],
                never_ask_for=["DNI/NIF", "IBAN", "dirección de la vivienda", "número de préstamo"],
                next_call_hint=NextCallHint(
                    tool="simulate_mortgage_prepayment",
                    arguments={
                        **known_mp,
                        "capital_pendiente_eur": (
                            float(dec_cap) if dec_cap is not None else "<capital_eur>"
                        ),
                        "tin_pct": float(dec_tin) if dec_tin is not None else "<tin_pct>",
                        "plazo_meses": int_plazo if int_plazo is not None else "<plazo_meses>",
                        "importe_amortizar_eur": (
                            float(dec_imp) if dec_imp is not None else "<importe_eur>"
                        ),
                    },
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.mortgage import run_mortgage_prepayment
    from peseta_core.mortgage import MortgagePrepaymentResult

    res = run_mortgage_prepayment(
        demo=demo,
        capital_pendiente_eur=dec_cap,
        tin_pct=dec_tin,
        diferencial_pct=dec_dif,
        euribor_override_pct=dec_eur_ovr,
        plazo_meses=int_plazo,
        importe_amortizar_eur=dec_imp,
        tipo_hipoteca=cast("Literal['variable', 'fija']", norm_tipo_hip or "variable"),
        anios_transcurridos=int_anios if int_anios is not None else 3,
        comision_pct=dec_com,
        rendimiento_alternativo_pct=dec_rend,
        offline=offline,
    )
    assumptions = clean_mcp_texts(list(res.assumptions), limit=2 if dl == "compact" else None)
    warnings = clean_mcp_texts(list(res.warnings), limit=4 if dl == "compact" else None)
    if demo and any(
        val is not None
        for val in (capital_pendiente_eur, tin_pct, plazo_meses, importe_amortizar_eur)
    ):
        warnings.append(
            "Modo demo activo: se usan datos de ejemplo; omite demo=True para usar tus cifras."
        )
    data_out = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
    return McpToolResponse[MortgagePrepaymentResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status="degraded" if res.degraded_mode else "ok",
        agent_summary=summarize_mortgage_prepayment(res),
        facts={
            "recommended_action": res.recommended_action,
            "annual_savings_eur": str(res.estimated_annual_savings_eur),
            "reduce_term_net_savings_eur": str(res.reduce_term.net_savings_eur),
            "reduce_term_months_saved": res.reduce_term.months_saved,
            "reduce_payment_net_savings_eur": str(res.reduce_payment.net_savings_eur),
        },
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


def compare_mortgage_switch(
    demo: bool = False,
    capital_pendiente_eur: float | str | None = None,
    plazo_meses: int | str | None = None,
    modalidad_actual: str | None = None,
    tin_actual_pct: float | str | None = None,
    diferencial_actual_pct: float | str | None = None,
    nueva_modalidad: str | None = None,
    nuevo_tin_pct: float | str | None = None,
    anios_fijos: int | str = 0,
    nuevo_diferencial_pct: float | str | None = None,
    euribor_pct: float | str | None = None,
    anios_transcurridos: int | str = 3,
    tasacion_eur: float | str = 350.0,
    comision_cambio_pct: float | str | None = None,
    otros_gastos_eur: float | str = 0.0,
    offline: bool = False,
    detail_level: str = "compact",
) -> dict[str, Any]:
    """Compara subrogación o novación hipotecaria con Euríbor 12M oficial (BdE)."""
    try:
        dl = _normalize_detail_level(detail_level)
        norm_mod_actual = _normalize_enum_arg(
            modalidad_actual,
            field="modalidad_actual",
            allowed=("variable", "fija"),
        )
        norm_mod_nueva = _normalize_enum_arg(
            nueva_modalidad,
            field="nueva_modalidad",
            allowed=("fija", "mixta", "variable"),
        )
        dec_cap = normalize_decimal(
            capital_pendiente_eur,
            field="capital_pendiente_eur",
            min_value=Decimal("1000"),
            allow_thousands_dot=True,
        )
        int_plazo = normalize_int(plazo_meses, field="plazo_meses", min_value=12, max_value=600)
        dec_tin_act = normalize_decimal(
            tin_actual_pct, field="tin_actual_pct", min_value=Decimal("0"), max_value=Decimal("20")
        )
        dec_dif_act = normalize_decimal(
            diferencial_actual_pct,
            field="diferencial_actual_pct",
            min_value=Decimal("0"),
            max_value=Decimal("10"),
        )
        dec_new_tin = normalize_decimal(
            nuevo_tin_pct, field="nuevo_tin_pct", min_value=Decimal("0"), max_value=Decimal("20")
        )
        int_fijos = normalize_int(anios_fijos, field="anios_fijos", min_value=0, max_value=40)
        dec_new_dif = normalize_decimal(
            nuevo_diferencial_pct,
            field="nuevo_diferencial_pct",
            min_value=Decimal("0"),
            max_value=Decimal("10"),
        )
        dec_eur = normalize_decimal(
            euribor_pct, field="euribor_pct", min_value=Decimal("-2"), max_value=Decimal("15")
        )
        int_anios = normalize_int(
            anios_transcurridos, field="anios_transcurridos", min_value=0, max_value=50
        )
        dec_tas = normalize_decimal(
            tasacion_eur, field="tasacion_eur", min_value=Decimal("0"), allow_thousands_dot=True
        )
        dec_com = normalize_decimal(
            comision_cambio_pct,
            field="comision_cambio_pct",
            min_value=Decimal("0"),
            max_value=Decimal("5"),
        )
        dec_otros = normalize_decimal(
            otros_gastos_eur,
            field="otros_gastos_eur",
            min_value=Decimal("0"),
            allow_thousands_dot=True,
        )
        if not demo and (dec_cap is None or int_plazo is None):
            known_ms = {
                k: v
                for k, v in {
                    "capital_pendiente_eur": float(dec_cap) if dec_cap is not None else None,
                    "plazo_meses": int_plazo,
                    "modalidad_actual": norm_mod_actual,
                    "nueva_modalidad": norm_mod_nueva,
                }.items()
                if v is not None
            }
            return build_guidance_response(
                status="needs_input",
                agent_summary=(
                    "Faltan capital pendiente y/o plazo restante para comparar cambio hipotecario."
                ),
                already_known=known_ms,
                missing_fields=[
                    MissingFieldSpec(
                        field="capital_pendiente_eur",
                        label="Capital pendiente (EUR)",
                        suggested_default=150000,
                    ),
                    MissingFieldSpec(
                        field="plazo_meses", label="Plazo restante (meses)", suggested_default=240
                    ),
                ],
                questions_for_user=[
                    "¿Qué capital pendiente (ej. 150.000 €) y plazo restante (ej. 240 meses) "
                    "tienes?",
                    "¿Qué tipo actual (variable/fija, diferencial o TIN) y qué nueva oferta "
                    "quieres comparar?",
                ],
                never_ask_for=["DNI/NIF", "IBAN", "dirección de la vivienda", "número de préstamo"],
                next_call_hint=NextCallHint(
                    tool="compare_mortgage_switch",
                    arguments={
                        **known_ms,
                        "capital_pendiente_eur": (
                            float(dec_cap) if dec_cap is not None else "<capital_eur>"
                        ),
                        "plazo_meses": int_plazo if int_plazo is not None else "<plazo_meses>",
                    },
                ),
            )
    except McpInputValidationError as exc:
        return _validation_error_dict(exc)

    from peseta_cli.services.mortgage import run_mortgage_switch
    from peseta_core.mortgage import MortgageSwitchResult

    res = run_mortgage_switch(
        demo=demo,
        capital_pendiente_eur=dec_cap,
        plazo_meses=int_plazo,
        current_modality=cast("Literal['variable', 'fija']", norm_mod_actual or "variable"),
        current_tin_pct=dec_tin_act,
        current_spread_pct=dec_dif_act,
        new_modality=cast("Literal['fija', 'mixta', 'variable']", norm_mod_nueva or "fija"),
        new_tin_pct=dec_new_tin,
        new_fixed_years=int_fijos if int_fijos is not None else 0,
        new_post_fixed_spread_pct=dec_new_dif,
        euribor_override_pct=dec_eur,
        anios_transcurridos=int_anios if int_anios is not None else 3,
        appraisal_cost_eur=dec_tas if dec_tas is not None else Decimal("350"),
        switch_fee_pct=dec_com,
        other_costs_eur=dec_otros or Decimal("0"),
        offline=offline,
    )
    data_out, assumptions, warnings = compact_mortgage_switch(res, detail_level=dl)
    status: Literal["ok", "degraded"] = "degraded" if res.degraded_mode else "ok"
    return McpToolResponse[MortgageSwitchResult](
        data=data_out,
        data_freshness=res.data_freshness,
        source=res.source,
        degraded_mode=res.degraded_mode,
        taxes_included=True,
        assumptions=assumptions,
        warnings=warnings,
        status=status,
        agent_summary=summarize_mortgage_switch(res),
        detail_level=dl,
    ).to_safe_dict(exclude_none=True)


_MCP_PARAM_ALIASES: dict[str, str] = {
    "territory": "territorio",
    "territorio": "territory",
    "fuel": "fuel_type",
    "carburante": "fuel_type",
    "litros": "liters",
    "consumo": "consumption_l_per_100km",
    "avoid_toll": "avoid_tolls",
    "descuentos": "brand_discounts",
    "discounts": "brand_discounts",
    "aislamiento": "insulation",
    "sistema_actual": "current_system",
    "zona_climatica": "climate_zone",
}

_TOOL_COERCION_META: dict[str, dict[str, Any]] = {}


def _is_bool_annotation(annotation: Any) -> bool:
    import types
    from typing import Union, get_args, get_origin

    if annotation is bool:
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        return len(non_none) == 1 and non_none[0] is bool
    if isinstance(annotation, str):
        stripped = annotation.replace(" ", "")
        return stripped in {"bool", "bool|None", "None|bool"}
    return False


def _is_str_only_annotation(annotation: Any) -> bool:
    import types
    from typing import Union, get_args, get_origin

    if annotation is str:
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        return bool(non_none) and all(a is str for a in non_none)
    if isinstance(annotation, str):
        stripped = annotation.replace(" ", "")
        return stripped in {"str", "str|None", "None|str"}
    return False


def _json_error_tool_result(payload: dict[str, Any]) -> ToolResult:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return ToolResult(content=[TextContent(type="text", text=text)], is_error=True)


class _CompactFunctionTool(FunctionTool):
    """Omite title/_meta, emite esquemas escalares y normaliza entradas open-weight sin trazas."""

    def to_mcp_tool(self, **overrides: Any) -> Any:
        overrides.setdefault("title", None)
        overrides.setdefault("_meta", None)
        return super().to_mcp_tool(**overrides)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        import difflib

        from pydantic import ValidationError

        meta = _TOOL_COERCION_META.get(self.name)
        if not meta:
            return await super().run(arguments)

        sig_params: dict[str, inspect.Parameter] = meta["sig_params"]
        bool_params: set[str] = meta["bool_params"]
        discount_params: set[str] = meta["discount_params"]
        non_str_params: set[str] = meta["non_str_params"]
        expected_fields = sorted(sig_params.keys())

        raw_args = dict(arguments or {})
        cleaned: dict[str, Any] = {}
        for key, value in raw_args.items():
            target = key
            if target not in sig_params:
                alias = _MCP_PARAM_ALIASES.get(key.lower())
                if alias and alias in sig_params and alias not in raw_args and alias not in cleaned:
                    target = alias
            cleaned[target] = value

        unknown = sorted(k for k in cleaned if k not in sig_params)
        if unknown:
            suggestions: dict[str, str] = {}
            for bad in unknown:
                match = difflib.get_close_matches(bad, expected_fields, n=1, cutoff=0.55)
                if match:
                    suggestions[bad] = match[0]
            hint = (
                f"Campos esperados: {', '.join(expected_fields)}."
                if expected_fields
                else "Esta tool no acepta argumentos."
            )
            if suggestions:
                sug_txt = ", ".join(f"{k}->{v}" for k, v in suggestions.items())
                hint = f"¿Quisiste decir {sug_txt}? {hint}"
            return _json_error_tool_result(
                build_error_response(
                    code="INVALID_INPUT",
                    message=f"Parámetro(s) desconocido(s) en '{self.name}': {', '.join(unknown)}.",
                    hint=hint,
                    source=self.name,
                    details={
                        "unknown_fields": unknown,
                        "expected_fields": expected_fields,
                        **({"suggestions": suggestions} if suggestions else {}),
                    },
                )
            )

        try:
            for key in list(cleaned.keys()):
                val = cleaned[key]
                param = sig_params[key]
                if key in discount_params and isinstance(val, dict):
                    cleaned[key] = [f"{bk}:{bv}" for bk, bv in val.items() if str(bk).strip()]
                    continue
                if key in bool_params:
                    norm_b = normalize_bool(val, field=key)
                    if norm_b is None:
                        if isinstance(param.default, bool):
                            cleaned[key] = param.default
                        else:
                            cleaned[key] = None
                    else:
                        cleaned[key] = norm_b
                    continue
                if (
                    val is None
                    and param.default is not inspect.Parameter.empty
                    and param.default is not None
                ):
                    cleaned.pop(key, None)
                    continue
                if isinstance(val, str) and not val.strip() and key in non_str_params:
                    if param.default is inspect.Parameter.empty or param.default is None:
                        cleaned[key] = None
                    else:
                        cleaned.pop(key, None)
        except McpInputValidationError as exc:
            return _json_error_tool_result(_validation_error_dict(exc))

        try:
            return await super().run(cleaned)
        except McpInputValidationError as exc:
            return _json_error_tool_result(_validation_error_dict(exc))
        except ValidationError as exc:
            compact_errs = [
                {
                    "field": ".".join(str(p) for p in err.get("loc", ())),
                    "message": str(err.get("msg", "Valor inválido.")),
                }
                for err in exc.errors()
            ]
            first_field = compact_errs[0]["field"] if compact_errs else self.name
            first_msg = compact_errs[0]["message"] if compact_errs else "Valor inválido."
            return _json_error_tool_result(
                build_error_response(
                    code="INVALID_INPUT",
                    message=f"Entrada inválida en '{first_field}': {first_msg}",
                    hint=f"Campos esperados: {', '.join(expected_fields)}.",
                    source=self.name,
                    details={"expected_fields": expected_fields, "errors": compact_errs},
                )
            )
        except Exception as exc:
            err_txt = str(exc)
            if "validation error" in err_txt.lower() and "pydantic" in err_txt.lower():
                clean_txt = re.sub(
                    r"\s*For further information visit https?://\S+",
                    "",
                    err_txt,
                ).strip()[:240]
                return _json_error_tool_result(
                    build_error_response(
                        code="INVALID_INPUT",
                        message=f"Entrada inválida en '{self.name}': {clean_txt}",
                        hint=f"Campos esperados: {', '.join(expected_fields)}.",
                        source=self.name,
                        details={"expected_fields": expected_fields},
                    )
                )
            raise


def _register_compact_tool(
    server: FastMCP,
    fn: Any,
    *,
    annotations: ToolAnnotations,
) -> None:
    sig = inspect.signature(fn)
    bool_params = {name for name, p in sig.parameters.items() if _is_bool_annotation(p.annotation)}
    discount_params = {name for name in sig.parameters if name == "brand_discounts"}
    non_str_params = {
        name for name, p in sig.parameters.items() if not _is_str_only_annotation(p.annotation)
    }
    _TOOL_COERCION_META[fn.__name__] = {
        "sig_params": dict(sig.parameters),
        "bool_params": bool_params,
        "discount_params": discount_params,
        "non_str_params": non_str_params,
    }

    @functools.wraps(fn)
    def _adapter(*args: Any, **kwargs: Any) -> ToolResult:
        try:
            res = fn(*args, **kwargs)
        except Exception as exc:
            from peseta_core.fuel_errors import FuelError, MapUrlParseError
            from peseta_core.gas import GasError
            from peseta_core.insurance import InsuranceError
            from peseta_core.profile import ProfileValidationError
            from peseta_core.telco import TelcoError

            if isinstance(
                exc,
                (
                    MapUrlParseError,
                    FuelError,
                    ProfileValidationError,
                    InsuranceError,
                    GasError,
                    TelcoError,
                    ValueError,
                ),
            ):
                err_code = (
                    "INVALID_MAPS_URL" if isinstance(exc, MapUrlParseError) else "DOMAIN_ERROR"
                )
                msg = _rewrite_cli_flags_for_mcp(str(exc))
                hint = "Corrige los parámetros y vuelve a invocar la tool."
                allowed: list[str] | None = None
                if fn.__name__ == "generate_cancellation_letter":
                    if "Tipo de escrito no válido" in msg:
                        err_code = "INVALID_INPUT"
                        allowed = ["baja", "oposicion-subida", "reclamacion-dgsfp"]
                    elif "Canal no válido" in msg:
                        err_code = "INVALID_INPUT"
                        allowed = ["burofax", "correo_electronico_certificado", "ambos"]
                elif fn.__name__ == "analyze_mortgage_bonuses" and (
                    "productos" in msg.lower()
                    or "formato inválido" in msg.lower()
                    or "valores numéricos inválidos" in msg.lower()
                ):
                    hint = (
                        "Usa formato 'nombre:coste_banco:coste_libre:dto_tin', p. ej. "
                        "productos=['hogar:350:220:0.20', 'vida:420:180:0.40']."
                    )
                res = build_error_response(
                    code=err_code,
                    message=msg,
                    hint=hint,
                    source=fn.__name__,
                    allowed_values=allowed,
                    details=getattr(exc, "details", None),
                )
            else:
                raise
        is_err = isinstance(res, dict) and res.get("status") == "error"
        text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
        return ToolResult(content=[TextContent(type="text", text=text)], is_error=is_err)

    _adapter.__signature__ = sig.replace(return_annotation=ToolResult)  # type: ignore[attr-defined]
    base_tool = FunctionTool.from_function(_adapter, annotations=annotations, output_schema=None)
    tool = _CompactFunctionTool.model_construct(**base_tool.__dict__)
    tool.parameters = compact_json_schema(base_tool.parameters, open_weight_scalar_types=True)
    server.add_tool(tool)


def _register_prompts(server: FastMCP) -> None:
    @server.prompt(
        name="planificar_ruta",
        description="Optimiza repostaje o recarga EV con enlace Maps o ciudades.",
    )
    def planificar_ruta(
        origen: str = "",
        destino: str = "",
        maps_url: str = "",
        tipo: str = "",
    ) -> str:
        t_low = tipo.strip().lower()
        if t_low == "ev":
            tool_hint = "`optimize_ev_route`"
        elif t_low in {
            "combustion",
            "combustión",
            "combustible",
            "carburante",
            "coche",
            "fuel",
            "gasolina",
            "diesel",
            "diésel",
            "glp",
        }:
            tool_hint = "`optimize_fuel_route`"
        else:
            tool_hint = "`optimize_fuel_route` (combustión) o `optimize_ev_route` (eléctrico)"
        parts = []
        if maps_url:
            parts.append(f"maps_url='{maps_url}'")
        if origen:
            parts.append(f"origin='{origen}'")
        if destino:
            parts.append(f"destination='{destino}'")
        ctx = ", ".join(parts) or "pide origen/destino (solo ciudad o CP) o enlace de Google Maps"
        return (
            f"Optimiza esta ruta usando {tool_hint} ({ctx}). "
            "No pidas dirección exacta ni DNI. Si la tool devuelve status='needs_input' o "
            "'needs_confirmation', haz únicamente las questions_for_user. "
            "Muestra siempre source, peajes, degraded_mode y warnings sin inventar precios."
        )

    @server.prompt(
        name="optimizar_luz",
        description="Analiza CSV de distribuidora, QR CNMC o kWh mensuales en tarifa 2.0TD.",
    )
    def optimizar_luz(entrada: str = "") -> str:
        target = f"entrada='{entrada}'" if entrada else "sin entrada todavía"
        return (
            f"Optimiza la tarifa eléctrica 2.0TD ({target}) con `analyze_electricity_csv` "
            "(si hay CSV local) o `simulate_electricity_20td`. "
            "Nunca pidas CUPS completo, DNI ni IBAN; aclara que el CUPS del CSV se descarta "
            "en local. Ante status='needs_input', pregunta solo lo indicado en questions_for_user."
        )

    @server.prompt(
        name="optimizar_telco",
        description="Compara fibra, móvil, fijo, streaming y permanencia sin inventar tarifas.",
    )
    def optimizar_telco(
        fibra_mbps: str = "",
        lineas: str = "",
        streaming: str = "",
    ) -> str:
        args_list: list[str] = []
        if fibra_mbps.strip():
            args_list.append(f"min_fiber_mbps={fibra_mbps.strip()}")
        if lineas.strip():
            args_list.append(f"mobile_lines='{lineas.strip()}'")
        if streaming.strip():
            args_list.append(f"streaming='{streaming.strip()}'")
        args_txt = f" ({', '.join(args_list)})" if args_list else ""
        return (
            f"Ejecuta `optimize_telco_bundle`{args_txt}. "
            "Si el usuario no especificó fibra/líneas, pídelas solo si cambia la recomendación. "
            "Si menciona permanencia o penalización, pide su cuota mensual actual "
            "antes de recomendar cambio y cita source y warnings."
        )

    @server.prompt(
        name="revisar_hipoteca",
        description="Guía para evaluar bonificaciones, amortización parcial o cambio hipotecario.",
    )
    def revisar_hipoteca(objetivo: str = "bonificaciones") -> str:
        obj = objetivo.strip().lower()
        tool_map = {
            "amortizar": "simulate_mortgage_prepayment",
            "cambiar": "compare_mortgage_switch",
            "subrogacion": "compare_mortgage_switch",
        }
        tool_name = tool_map.get(obj, "analyze_mortgage_bonuses")
        return (
            f"Usa `{tool_name}` para analizar la hipoteca del usuario (objetivo: {objetivo}). "
            "Si faltan capital, plazo o TIN, deja que la tool devuelva needs_input y haz "
            "solo las preguntas necesarias sin pedir DNI ni IBAN."
        )

    @server.prompt(
        name="auditoria_hogar",
        description="Auditoría integral multi-vertical cerrada con generate_executive_report.",
    )
    def auditoria_hogar() -> str:
        return (
            "Realiza una auditoría de gastos del hogar en España usando peseta: "
            "1) Revisa `get_user_profile`. "
            "2) Propón revisar Luz 2.0TD, Gas TUR, Telco, Seguros e Hipoteca según los datos "
            "disponibles (sin pedir nunca DNI, IBAN, CUPS ni dirección postal). "
            "3) Cierra con `generate_executive_report` resumiendo ahorro anual recurrente, "
            "fuentes y avisos."
        )


def create_mcp_server() -> FastMCP:
    """Construye la instancia de FastMCP con las 19 tools anotadas y 5 prompts."""
    from peseta_cli import __version__

    server = FastMCP("peseta", version=__version__, instructions=_MCP_INSTRUCTIONS)
    _register_compact_tool(server, simulate_electricity_20td, annotations=_ANN_NET_RO)
    _register_compact_tool(server, analyze_electricity_csv, annotations=_ANN_NET_RO)
    _register_compact_tool(server, optimize_fuel_route, annotations=_ANN_NET_RO)
    _register_compact_tool(server, find_nearby_fuel, annotations=_ANN_NET_RO)
    _register_compact_tool(server, optimize_ev_route, annotations=_ANN_NET_RO)
    _register_compact_tool(server, audit_insurance_policies, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, simulate_gas_tur, annotations=_ANN_NET_RO)
    _register_compact_tool(server, compare_heating_systems, annotations=_ANN_NET_RO)
    _register_compact_tool(server, optimize_telco_bundle, annotations=_ANN_NET_RO)
    _register_compact_tool(server, compare_insurance_renewals, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, analyze_insurance_deductible, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, generate_cancellation_letter, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, analyze_mortgage_bonuses, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, simulate_mortgage_prepayment, annotations=_ANN_NET_RO)
    _register_compact_tool(server, compare_mortgage_switch, annotations=_ANN_NET_RO)
    _register_compact_tool(server, generate_executive_report, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, get_user_profile, annotations=_ANN_LOCAL_RO)
    _register_compact_tool(server, save_user_profile, annotations=_ANN_LOCAL_WRITE)
    _register_compact_tool(server, reset_user_profile, annotations=_ANN_LOCAL_DESTRUCTIVE)
    _register_prompts(server)
    return server


def _stderr_showwarning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: Any = None,
    line: str | None = None,
) -> None:
    """Redirige cualquier warning de librerías estrictamente a stderr (stdout puro)."""
    import warnings

    target = sys.stderr if file is None or file is sys.stdout else file
    target.write(warnings.formatwarning(message, category, filename, lineno, line))
    target.flush()


def run_mcp_stdio_server() -> None:
    """Arranca el servidor MCP exclusivamente sobre transporte stdio."""
    import signal
    import warnings

    _configure_stderr_logging()
    prev_showwarning = warnings.showwarning
    warnings.showwarning = _stderr_showwarning

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    prev_sigterm = None
    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        prev_sigterm = None

    try:
        server = create_mcp_server()
        server.run(transport="stdio", show_banner=False)
    except (BrokenPipeError, EOFError, KeyboardInterrupt):
        return
    finally:
        warnings.showwarning = prev_showwarning
        if prev_sigterm is not None:
            with contextlib.suppress(ValueError):
                signal.signal(signal.SIGTERM, prev_sigterm)
