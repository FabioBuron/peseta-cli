"""Utilidades puras de compresión de esquemas y respuestas MCP sin romper contratos."""

from __future__ import annotations

from typing import Any, Literal

DetailLevel = Literal["compact", "full"]


_CLI_FLAG_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("'peseta ruta --ev --demo'", "'optimize_ev_route(demo=True)'"),
    (
        "peseta perfil configurar --deposito-litros",
        "save_user_profile(deposito_litros=...)",
    ),
    ("--deposito-litros", "tank_capacity_l"),
    ("--nivel-inicial", "initial_fuel_pct"),
    ("--consumo", "consumption_l_per_100km"),
    ("usa --demo", "usa demo=True"),
    ("o '--demo'", "o demo=True"),
    ("o --demo", "o demo=True"),
    ("prueba '--demo'", "prueba demo=True"),
    ("en modo --demo", "con demo=True"),
    ("en modo --offline", "con offline=True"),
    ("sin --offline", "sin offline=True"),
    ("(--importe-actual / --actual)", "(current_monthly_eur)"),
    ("(--importe-actual)", "(current_eur)"),
    ("(--incluir-locales)", "(include_local_offers=True)"),
    ("(--streaming)", "(streaming)"),
    ("(--incluir-historicas)", "(include_historical=True)"),
    ("usa --incluir-historicas", "usa include_historical=True"),
    ("usa --sin-peajes", "usa avoid_tolls=True"),
    ("Usa --sin-peajes", "Usa avoid_tolls=True"),
    ("con --sin-peajes", "con avoid_tolls=True"),
    ("Modo --sin-peajes", "Modo avoid_tolls=True"),
    ("usa --verificar-desvio", "usa verify_detour=True"),
    ("`--tipo reclamacion-dgsfp`", '`document_type="reclamacion-dgsfp"`'),
    ("--tipo reclamacion-dgsfp", 'document_type="reclamacion-dgsfp"'),
    ("(--fecha-aviso)", "(notice_date)"),
    ("--fecha-aviso", "notice_date"),
    ("(--producto)", "(productos)"),
    (
        "--producto 'vida:420:180:0.40' --producto 'hogar:350:220:0.20'",
        "productos=['vida:420:180:0.40', 'hogar:350:220:0.20']",
    ),
    (
        "--producto 'hogar:350:220:0.20'",
        "productos=['hogar:350:220:0.20']",
    ),
    ("--verificar-desvio", "verify_detour=True"),
    ("--sin-peajes", "avoid_tolls=True"),
    ("--incluir-locales", "include_local_offers=True"),
    ("--importe-actual", "current_eur"),
    ("--streaming", "streaming"),
    ("--incluir-historicas", "include_historical=True"),
    ("--tipo ", "document_type "),
    ("--producto ", "productos "),
    ("--offline", "offline=True"),
    ("--demo", "demo=True"),
)


def rewrite_cli_flags_for_mcp(text: str) -> str:
    """Adapta referencias residuales a flags CLI en textos devueltos por MCP."""
    out = text
    for old, new in _CLI_FLAG_REPLACEMENTS:
        out = out.replace(old, new)
    return out


def dedupe_texts(items: list[str], *, limit: int | None = None) -> list[str]:
    """Elimina duplicados exactos conservando orden y acotando longitud opcional."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        item = raw.strip()
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
        if limit is not None and len(out) >= limit:
            break
    return out


def clean_mcp_texts(items: list[str], *, limit: int | None = None) -> list[str]:
    """Reescribe flags CLI a parámetros MCP y deduplica preservando orden."""
    return dedupe_texts([rewrite_cli_flags_for_mcp(raw) for raw in items], limit=limit)


_SCALAR_TYPE_PRECEDENCE: tuple[str, ...] = (
    "array",
    "object",
    "boolean",
    "integer",
    "number",
    "string",
)


def _collapse_to_scalar_type(types: list[str]) -> str | list[str]:
    non_null = [t for t in types if t != "null"]
    if not non_null:
        return types[0] if types else "string"
    for preferred in _SCALAR_TYPE_PRECEDENCE:
        if preferred in non_null:
            return preferred
    return non_null[0]


def compact_json_schema(
    schema: dict[str, Any],
    *,
    open_weight_scalar_types: bool = False,
) -> dict[str, Any]:
    """Compacta JSON Schema Draft 2020-12 eliminando anyOf redundantes, $defs y default:null."""
    if not isinstance(schema, dict):
        return schema

    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "default" and value is None:
            continue
        if key == "additionalProperties" and value is False:
            continue
        if open_weight_scalar_types and key == "$defs":
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {
                k: compact_json_schema(v, open_weight_scalar_types=open_weight_scalar_types)
                for k, v in value.items()
            }
            continue
        if key == "items" and isinstance(value, dict):
            out[key] = compact_json_schema(value, open_weight_scalar_types=open_weight_scalar_types)
            continue
        if key == "type" and open_weight_scalar_types and isinstance(value, list):
            out[key] = _collapse_to_scalar_type([str(t) for t in value])
            continue
        if key == "anyOf" and isinstance(value, list):
            types: list[str] = []
            merged_extras: dict[str, Any] = {}
            can_collapse = True
            for branch in value:
                if not isinstance(branch, dict) or not isinstance(branch.get("type"), str):
                    can_collapse = False
                    break
                allowed_branch_keys = {"type", "items", "additionalProperties", "enum"}
                if not set(branch.keys()).issubset(allowed_branch_keys):
                    can_collapse = False
                    break
                b_type = branch["type"]
                if b_type not in types:
                    types.append(b_type)
                for extra_k in ("items", "additionalProperties", "enum"):
                    if extra_k not in branch:
                        continue
                    extra_v = (
                        compact_json_schema(
                            branch[extra_k],
                            open_weight_scalar_types=open_weight_scalar_types,
                        )
                        if isinstance(branch[extra_k], dict)
                        else branch[extra_k]
                    )
                    if extra_k in merged_extras and merged_extras[extra_k] != extra_v:
                        can_collapse = False
                        break
                    merged_extras[extra_k] = extra_v
                if not can_collapse:
                    break
            if can_collapse and types:
                if open_weight_scalar_types:
                    out["type"] = _collapse_to_scalar_type(types)
                else:
                    out["type"] = types if len(types) > 1 else types[0]
                out.update(merged_extras)
                continue
            out[key] = [
                compact_json_schema(b, open_weight_scalar_types=open_weight_scalar_types)
                if isinstance(b, dict)
                else b
                for b in value
            ]
            continue
        out[key] = (
            compact_json_schema(value, open_weight_scalar_types=open_weight_scalar_types)
            if isinstance(value, dict)
            else value
        )
    return out


def compact_report_markdown(markdown: str) -> str:
    """Conserva resumen ejecutivo, tabla de fuentes/metadatos y descarta cabeceras vacías."""
    lines = markdown.splitlines()
    sections: list[tuple[str | None, list[str]]] = []
    current_heading: str | None = None
    current_body: list[str] = []
    in_kept_table = False
    in_metadata = False
    in_assumptions = False
    section_bullets = 0
    max_bullets_per_section = 3

    def _flush() -> None:
        if current_heading is None:
            if any(ln.strip() for ln in current_body):
                sections.append((None, list(current_body)))
        elif any(ln.strip() for ln in current_body):
            sections.append((current_heading, list(current_body)))

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# "):
            _flush()
            current_heading = line
            current_body = []
            in_kept_table = True
            in_metadata = False
            in_assumptions = False
            section_bullets = 0
            continue
        if stripped.startswith("## "):
            _flush()
            current_heading = line
            current_body = []
            in_metadata = stripped.startswith("## Metadatos")
            in_kept_table = stripped.startswith("## Resumen") or in_metadata
            in_assumptions = False
            section_bullets = 0
            continue
        if in_metadata and stripped.startswith("**Supuestos aplicados"):
            in_assumptions = True
            continue
        if in_assumptions:
            continue
        if in_kept_table:
            current_body.append(line)
            continue
        if stripped.startswith(("- ", "* ")):
            if section_bullets < max_bullets_per_section:
                current_body.append(line)
                section_bullets += 1
            continue
        if stripped.startswith(("> ", "**Ahorro", "**Total", "**Mejor", "**Recomendación")):
            current_body.append(line)
    _flush()

    out_lines: list[str] = []
    for heading, body in sections:
        if heading is not None:
            out_lines.append(heading)
        while body and not body[0].strip():
            body.pop(0)
        while body and not body[-1].strip():
            body.pop()
        out_lines.extend(body)
        out_lines.append("")

    raw = markdown.strip()
    compact = "\n".join(out_lines).strip()
    if not compact:
        return markdown
    with_footer = compact + "\n\n_(Usa detail_level='full' para el informe Markdown íntegro.)_\n"
    if len(with_footer.encode("utf-8")) < len(raw.encode("utf-8")):
        return with_footer
    if len(compact.encode("utf-8")) <= len(raw.encode("utf-8")):
        return compact
    return raw


def compact_electricity(out: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta listas largas de ofertas 2.0TD en modo compact manteniendo el esquema válido."""
    assumptions = clean_mcp_texts(list(out.assumptions))
    warnings = clean_mcp_texts(list(out.warnings))
    if detail_level == "full":
        full_report = out.report.model_copy(
            update={"warnings": clean_mcp_texts(list(out.report.warnings))}
        )
        full_out = out.model_copy(
            update={"report": full_report, "assumptions": assumptions, "warnings": warnings}
        )
        return full_out, assumptions, warnings
    trimmed_report = out.report.model_copy(
        update={
            "comparisons": list(out.report.comparisons[:3]),
            "warnings": clean_mcp_texts(list(out.report.warnings), limit=4),
        }
    )
    extra_updates: dict[str, Any] = {}
    if getattr(out, "ev_charging_simulation", None) is not None:
        extra_updates["ev_charging_simulation"] = out.ev_charging_simulation.model_copy(
            update={"assumptions": [], "warnings": []}
        )
    if getattr(out, "solar_simulation", None) is not None:
        extra_updates["solar_simulation"] = out.solar_simulation.model_copy(
            update={"assumptions": [], "warnings": []}
        )
    trimmed = out.model_copy(
        update={
            "report": trimmed_report,
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
            **extra_updates,
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def _prioritize_gas_assumptions(assumptions: list[str], *, limit: int = 4) -> list[str]:
    """Prioriza supuestos críticos (mediana de mercado libre, referencia y CP) antes de recortar."""
    key_terms = ("mediana", "sin importe", "referencia", "código postal", "cp ")
    critical = [a for a in assumptions if any(term in a.lower() for term in key_terms)]
    others = [a for a in assumptions if a not in critical]
    return dedupe_texts([*critical, *others], limit=limit)


def compact_gas(out: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta comparativas de gas en modo compact preservando best_offer y avisos de base."""
    assumptions = clean_mcp_texts(list(out.assumptions))
    warnings = clean_mcp_texts(list(out.warnings))
    if detail_level == "full":
        full_out = out.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_out, assumptions, warnings
    trimmed = out.model_copy(
        update={
            "comparisons": list(out.comparisons[:3]),
            "assumptions": _prioritize_gas_assumptions(assumptions, limit=4),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_fuel_route(res: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta paradas alternativas en compact evitando duplicar best_stop en parada única."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    if res.is_multistop:
        keep_n = max(3, int(res.stops_required or 1))
        stops = list(res.stops[:keep_n])
    elif res.best_stop is not None:
        stops = [s for s in res.stops if s.station_id != res.best_stop.station_id][:2]
    else:
        stops = list(res.stops[:3])
    trimmed = res.model_copy(
        update={
            "stops": stops,
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_nearby_fuel(res: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta gasolineras cercanas en compact evitando duplicar best_stop en stops."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = [
        w
        for w in clean_mcp_texts(list(res.warnings))
        if "múltiples paradas" not in w.lower() and "+to:" not in w.lower()
    ]
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    if res.best_stop is not None:
        stops = [s for s in res.stops if s.station_id != res.best_stop.station_id][:2]
    else:
        stops = list(res.stops[:3])
    trimmed = res.model_copy(
        update={
            "stops": stops,
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_ev_route(res: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta paradas EV candidatas en compact evitando duplicar best_stop en parada única."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    planned_len = len(res.planned_stops or [])
    if planned_len <= 1 and res.best_stop is not None:
        stops = [s for s in res.stops if s.charger_id != res.best_stop.charger_id][:2]
    else:
        keep_n = max(3, planned_len)
        stops = list(res.stops[:keep_n])
    trimmed = res.model_copy(
        update={
            "stops": stops,
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def _slim_telco_combo(combo: Any) -> Any:
    """Elimina notas duplicadas entre fiber_offer y combo en modo compact."""
    fiber_offer = getattr(combo, "fiber_offer", None)
    if fiber_offer is None:
        return combo
    combo_notes = list(getattr(combo, "notes", ()))
    fiber_notes = getattr(fiber_offer, "notes", None)
    if isinstance(fiber_notes, str) and fiber_notes and fiber_notes in combo_notes:
        return combo.model_copy(
            update={"fiber_offer": fiber_offer.model_copy(update={"notes": ""})}
        )
    return combo


def compact_telco(out: Any, *, detail_level: DetailLevel) -> tuple[Any, list[str], list[str]]:
    """Recorta combinaciones telco duplicadas en compact manteniendo esquema válido."""
    assumptions = clean_mcp_texts(list(out.assumptions))
    warnings = clean_mcp_texts(list(out.warnings))
    if detail_level == "full":
        full_out = out.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_out, assumptions, warnings
    best_id = out.best_overall.combo_id
    excluded_ids: set[str] = {best_id}
    best_single = out.best_single_operator
    if best_single is not None and best_single.combo_id == best_id:
        best_single = None
    elif best_single is not None:
        excluded_ids.add(best_single.combo_id)
    best_split = out.best_split
    if best_split is not None and best_split.combo_id == best_id:
        best_split = None
    elif best_split is not None:
        excluded_ids.add(best_split.combo_id)

    alt_limit = 0 if (best_single is not None or best_split is not None) else 2
    alt_combos = [
        _slim_telco_combo(c) for c in out.top_combinations if c.combo_id not in excluded_ids
    ][:alt_limit]
    env_assumptions = dedupe_texts(assumptions, limit=4)
    env_warnings = dedupe_texts(warnings, limit=4)
    update: dict[str, Any] = {
        "best_overall": _slim_telco_combo(out.best_overall),
        "best_single_operator": _slim_telco_combo(best_single) if best_single is not None else None,
        "best_split": _slim_telco_combo(best_split) if best_split is not None else None,
        "top_combinations": alt_combos,
        "assumptions": [],
        "warnings": [],
    }
    trimmed = out.model_copy(update=update)
    return trimmed, env_assumptions, env_warnings


def compact_insurance_audit(
    res: Any, *, detail_level: DetailLevel
) -> tuple[Any, list[str], list[str]]:
    """Recorta presupuestos y avisos repetidos de auditoría de seguros en modo compact."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    trimmed = res.model_copy(
        update={
            "comparisons": list(res.comparisons[:3]),
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_insurance_renewal(
    res: Any, *, detail_level: DetailLevel
) -> tuple[Any, list[str], list[str]]:
    """Recorta cambios secundarios en comparativa de renovación en modo compact."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    trimmed = res.model_copy(
        update={
            "coverage_changes": list(res.coverage_changes[:5]),
            "sublimit_changes": list(res.sublimit_changes[:5]),
            "exclusion_changes": list(res.exclusion_changes[:5]),
            "branch_trap_alerts": list(res.branch_trap_alerts[:5]),
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_mortgage_bonuses(
    res: Any, *, detail_level: DetailLevel
) -> tuple[Any, list[str], list[str]]:
    """Recorta supuestos y avisos de bonificaciones hipotecarias en modo compact."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    trimmed = res.model_copy(
        update={
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


def compact_mortgage_switch(
    res: Any, *, detail_level: DetailLevel
) -> tuple[Any, list[str], list[str]]:
    """Recorta filas de sensibilidad Euríbor a 5 en modo compact."""
    assumptions = clean_mcp_texts(list(res.assumptions))
    warnings = clean_mcp_texts(list(res.warnings))
    if detail_level == "full":
        full_res = res.model_copy(update={"assumptions": assumptions, "warnings": warnings})
        return full_res, assumptions, warnings
    trimmed = res.model_copy(
        update={
            "sensitivity": list(res.sensitivity[:5]),
            "assumptions": dedupe_texts(assumptions, limit=2),
            "warnings": dedupe_texts(warnings, limit=4),
        }
    )
    return trimmed, trimmed.assumptions, trimmed.warnings


_REPORT_CLI_TO_MCP: tuple[tuple[str, str], ...] = (
    (
        "peseta luz <factura-o-csv>  # o: peseta luz --kwh-p1 100 --kwh-p2 110 --kwh-p3 180",
        "simulate_electricity_20td / analyze_electricity_csv",
    ),
    (
        "peseta gas <factura-o-qr>   # o: peseta gas --kwh 450 --dias 60",
        "simulate_gas_tur / compare_heating_systems",
    ),
    ('peseta ruta "Origen" "Destino"', "optimize_fuel_route / optimize_ev_route"),
    ("peseta telco --fibra 600 --moviles 50,100", "optimize_telco_bundle"),
    (
        "peseta seguros poliza.pdf --presupuesto oferta.pdf  "
        "# o: peseta seguros baja --vencimiento 2027-06-30",
        "audit_insurance_policies / generate_cancellation_letter",
    ),
    (
        "peseta hipoteca bonificaciones --demo  # o: amortizar / cambiar",
        "analyze_mortgage_bonuses / simulate_mortgage_prepayment / compare_mortgage_switch",
    ),
)


def _rewrite_report_markdown_for_mcp(markdown: str) -> str:
    out = markdown
    for old, new in _REPORT_CLI_TO_MCP:
        out = out.replace(old, new)
    return out


def compact_report(report: Any, *, detail_level: DetailLevel) -> Any:
    """Devuelve versión compacta o íntegra de ReportJsonOutput respetando su esquema."""
    mcp_md = _rewrite_report_markdown_for_mcp(report.markdown)
    if detail_level == "full":
        return report.model_copy(update={"markdown": mcp_md})
    return report.model_copy(update={"markdown": compact_report_markdown(mcp_md)})


def summarize_electricity(out: Any) -> str:
    """Resumen en español (1-2 líneas) de la comparativa eléctrica 2.0TD."""
    best = out.report.best_offer
    if best is None:
        return f"Luz 2.0TD ({out.source}): sin ofertas evaluables."
    p_rec = out.report.power_recommendation
    deg = " [degradado]" if out.degraded_mode else ""
    extra = ""
    ev_sim = getattr(out, "ev_charging_simulation", None)
    if ev_sim is not None:
        extra += f" EV P2: {ev_sim.p2_advice}"
    sol_sim = getattr(out, "solar_simulation", None)
    if sol_sim is not None:
        extra += (
            f" Solar zona {sol_sim.solar_zone}: autoconsumo {sol_sim.self_consumption_pct:.1f}%, "
            f"ahorro est. {sol_sim.annual_savings_eur:.2f} EUR/año."
        )
    return (
        f"Luz 2.0TD{deg}: mejor '{best.marketer} {best.tariff_name}' "
        f"({best.annualized_eur:.2f} EUR/año, ahorro {best.savings_annual_eur:+.2f} EUR/año). "
        f"Potencia: contratada {p_rec.current_p1_kw}/{p_rec.current_p2_kw} kW -> "
        f"recomendada {p_rec.recommended_p1_kw}/{p_rec.recommended_p2_kw} kW.{extra} "
        f"Fuente: {out.source}."
    )


def summarize_gas(out: Any) -> str:
    """Resumen en español de la comparativa de gas natural."""
    best = out.best_offer
    deg = " [degradado]" if out.degraded_mode else ""
    if best is None:
        return f"Gas {out.current_toll}{deg}: sin ofertas evaluables. Fuente: {out.source}."
    is_median_ref = any(
        "mediana" in a.lower() or "sin importe" in a.lower() for a in out.assumptions
    )
    if is_median_ref:
        return (
            f"Gas {out.current_toll}{deg}: mejor '{best.marketer} {best.tariff_name}' "
            f"({best.annualized_eur:.2f} EUR/año, ahorro est. {best.savings_annual_eur:+.2f} "
            f"EUR/año vs mediana mercado libre; aporta current_eur para ahorro real). "
            f"Fuente: {out.source}."
        )
    return (
        f"Gas {out.current_toll}{deg}: mejor '{best.marketer} {best.tariff_name}' "
        f"({best.annualized_eur:.2f} EUR/año, ahorro {best.savings_annual_eur:+.2f} EUR/año). "
        f"Fuente: {out.source}."
    )


def summarize_fuel_route(res: Any) -> str:
    """Resumen en español de la ruta de combustible (normal o degradada sin MITECO)."""
    toll_txt = (
        "sin peaje" if res.has_toll is False else ("con peaje" if res.has_toll else "peaje n/d")
    )
    if res.degraded_mode and res.best_stop is None:
        reason = res.degraded_reason or "MITECO no disponible"
        liters = (
            f"{res.estimated_trip_liters:.1f} L est."
            if res.estimated_trip_liters is not None
            else "litros n/d"
        )
        return (
            f"Ruta degradada ({res.base_distance_km:.0f} km, {res.base_duration_min:.0f} min, "
            f"{toll_txt}, {liters}): {reason}. Sin precios inventados."
        )
    best = res.best_stop
    if best is None:
        return (
            f"Ruta {res.fuel_type} ({res.base_distance_km:.0f} km, {toll_txt}): "
            f"sin paradas candidatas. Fuente: {res.source}."
        )
    deg = " [degradado]" if res.degraded_mode else ""
    return (
        f"Ruta {res.fuel_type}{deg} ({res.base_distance_km:.0f} km, {toll_txt}, "
        f"{res.stops_required} parada/s): mejor '{best.rotulo}' ({best.municipality}) "
        f"a {best.price_eur_l:.3f} €/L, neto {best.net_cost_eur:.2f} EUR. Fuente: {res.source}."
    )


def summarize_nearby_fuel(res: Any) -> str:
    """Resumen en español de búsqueda de gasolineras cercanas."""
    best = res.best_stop
    if best is None:
        return f"Sin gasolineras {res.fuel_type} en {res.radius_km:.1f} km. Fuente: {res.source}."
    return (
        f"Top cercanas {res.fuel_type} ({res.candidate_count} en {res.radius_km:.1f} km): "
        f"#1 '{best.rotulo}' ({best.municipality}) a {best.price_eur_l:.3f} €/L, "
        f"ahorro {best.estimated_savings_eur:+.2f} EUR. Fuente: {res.source}."
    )


def summarize_ev_route(res: Any) -> str:
    """Resumen en español de ruta EV."""
    deg = " [degradado]" if res.degraded_mode else ""
    if res.degraded_mode and "chargers_unavailable" in (res.source or ""):
        return (
            f"Ruta EV{deg} ({res.base_distance_km:.0f} km, {res.base_duration_min:.0f} min, "
            f"sin cargadores DC disponibles; estimación sin paradas ni precios DC). "
            f"Fuente: {res.source}."
        )
    stops_n = len(res.planned_stops or [])
    return (
        f"Ruta EV{deg} ({res.base_distance_km:.0f} km, {res.base_duration_min:.0f} min, "
        f"{stops_n} parada/s DC). Fuente: {res.source}."
    )


def summarize_telco(out: Any) -> str:
    """Resumen en español de optimización telco."""
    best = out.best_overall
    deg = " [degradado]" if out.degraded_mode else ""
    ops = ", ".join(best.operators)
    sav = (
        f", ahorro {out.annual_savings_eur:+.2f} EUR/año"
        if out.request.current_monthly_eur is not None
        else ""
    )
    src_note = (
        f"{out.source} (catálogo local de referencia)"
        if out.catalog_source == "curated_fallback" and not out.degraded_mode
        else out.source
    )
    ca = getattr(out, "commitment_analysis", None)
    perm_note = ""
    if ca is not None:
        be_txt = f"{ca.break_even_months} m" if ca.break_even_months is not None else "n/d"
        perm_note = (
            f" Permanencia: {ca.recommendation} (break-even {be_txt}, "
            f"ventaja neta {ca.net_advantage_switch_now_vs_wait_eur:+.2f} EUR frente a esperar)."
        )
    return (
        f"Telco{deg}: #1 {best.strategy_label} ({ops}) "
        f"{best.definitive_monthly_eur:.2f} EUR/mes "
        f"({best.definitive_annual_eur:.2f} EUR/año{sav}).{perm_note} "
        f"Fuente: {src_note}."
    )


def summarize_insurance_audit(res: Any) -> str:
    """Resumen en español de auditoría de seguros."""
    return (
        f"Seguros ({res.line_of_business}): {len(res.comparisons)} alternativa/s, "
        f"ahorro máx. {res.best_annual_savings_eur:+.2f} EUR/año, "
        f"plazo art. 22 LCS {res.legal_deadlines.status}. Fuente: {res.source}."
    )


def summarize_insurance_renewal(res: Any) -> str:
    """Resumen en español de comparativa de renovación."""
    pd = res.premium_delta
    return (
        f"Renovación {res.insurer}: {pd.previous_eur:.2f} -> {pd.current_eur:.2f} EUR "
        f"({pd.delta_eur:+.2f} EUR), acción '{res.action_recommendation}'. Fuente: {res.source}."
    )


def summarize_mortgage_bonuses(res: Any) -> str:
    """Resumen en español de bonificaciones hipotecarias."""
    return (
        f"Hipoteca bonificaciones: TIN óptima {res.tin_optimal_pct:.2f}% "
        f"(cuota {res.monthly_payment_optimal_eur:.2f} EUR/mes, "
        f"ahorro est. {res.estimated_annual_savings_eur:+.2f} EUR/año). Fuente: {res.source}."
    )


def summarize_mortgage_prepayment(res: Any) -> str:
    """Resumen en español de amortización parcial."""
    return (
        f"Amortización {res.importe_amortizar_eur:.0f} EUR ({res.tipo_hipoteca}): "
        f"reducir plazo ahorra {res.reduce_term.net_savings_eur:.2f} EUR y "
        f"{res.reduce_term.months_saved} meses. Fuente: {res.source}."
    )


def summarize_mortgage_switch(res: Any) -> str:
    """Resumen en español de cambio/subrogación hipotecaria."""
    be = f"{res.break_even_months} m" if res.break_even_months is not None else "n/d"
    return (
        f"Cambio hipoteca ({res.current_modality}->{res.new_modality}): "
        f"ahorro neto vida {res.net_lifetime_savings_eur:+.2f} EUR (break-even {be}). "
        f"Fuente: {res.source}."
    )


def summarize_report(report: Any) -> str:
    """Resumen en español del informe ejecutivo."""
    partial = " (parcial)" if report.is_partial else ""
    route_sav = getattr(report, "fuel_route_savings_eur", None)
    route_note = ""
    if route_sav is not None and route_sav > 0:
        route_note = f" Ahorro puntual ruta (no anualizado): {route_sav:.2f} EUR/ruta."
    return (
        f"Informe ejecutivo{partial}: ahorro anual recurrente "
        f"{report.total_annual_savings_eur:.2f} EUR/año "
        f"({len(report.included_verticals)} verticales incluidas).{route_note}"
    )


def compact_heating(
    out: Any,
    *,
    detail_level: DetailLevel = "compact",
) -> tuple[Any, list[str], list[str]]:
    """Compacta comparativa de calefacción preservando los 5 sistemas y payback."""
    if detail_level == "full":
        return out, clean_mcp_texts(out.assumptions), clean_mcp_texts(out.warnings)
    return (
        out.model_copy(update={"assumptions": [], "warnings": []}),
        clean_mcp_texts(out.assumptions, limit=4),
        clean_mcp_texts(out.warnings, limit=4),
    )


def compact_heating_payload(out: Any) -> dict[str, Any]:
    """Serializa la comparativa de calefacción compacta sin campos ni metadatos duplicados."""
    systems_compact = [
        {
            "rank": s.rank,
            "system_id": s.system_id,
            "system_name": s.system_name,
            "tariff_label": s.tariff_label,
            "total_annual_eur": str(s.total_annual_eur),
            "cost_per_kwh_thermal_eur": str(s.cost_per_kwh_thermal_eur),
            **(
                {"annual_savings_vs_current_eur": str(s.annual_savings_vs_current_eur)}
                if s.annual_savings_vs_current_eur is not None
                else {}
            ),
            **({"payback_years": str(s.payback_years)} if s.payback_years is not None else {}),
        }
        for s in out.systems
    ]
    payload: dict[str, Any] = {
        "territory": out.territory,
        "climate_zone": out.climate_zone,
        "surface_m2": str(out.surface_m2) if out.surface_m2 is not None else None,
        "thermal_demand_kwh": str(out.thermal_demand_kwh),
        "inferred_gas_toll": out.inferred_gas_toll,
        "cheapest_system_id": out.cheapest_system.system_id,
        "cheapest_annual_eur": str(out.cheapest_system.total_annual_eur),
        "systems": systems_compact,
    }
    if out.payback is not None:
        pb = out.payback
        payload["payback"] = {
            "current_system": pb.current_system,
            "recommended_system": pb.recommended_system,
            "annual_savings_eur": str(pb.annual_savings_eur),
            **({"payback_years": str(pb.payback_years)} if pb.payback_years is not None else {}),
        }
    return {k: v for k, v in payload.items() if v is not None}


def summarize_heating(out: Any) -> str:
    """Resumen en español de la comparativa anual de calefacción."""
    best = out.cheapest_system
    base = (
        f"Calefacción ({out.thermal_demand_kwh:.0f} kWh/año, zona {out.climate_zone}): "
        f"más barata {best.system_name} ({best.total_annual_eur:.2f} EUR/año)."
    )
    if out.payback is not None and out.payback.annual_savings_eur > 0:
        pb = (
            f", payback {out.payback.payback_years:.1f} años"
            if out.payback.payback_years is not None
            else ""
        )
        base += (
            f" Ahorro vs {out.payback.current_system}: "
            f"{out.payback.annual_savings_eur:.2f} EUR/año{pb}."
        )
    return base


def compact_insurance_deductible(
    res: Any,
    *,
    detail_level: DetailLevel = "compact",
) -> tuple[Any, list[str], list[str]]:
    """Compacta escenarios de franquicia conservando break-even y filas clave."""
    if detail_level == "full":
        return res, clean_mcp_texts(res.assumptions), clean_mcp_texts(res.warnings)
    return (
        res.model_copy(update={"assumptions": [], "warnings": []}),
        clean_mcp_texts(res.assumptions, limit=3),
        clean_mcp_texts(res.warnings, limit=4),
    )


def summarize_insurance_deductible(res: Any) -> str:
    """Resumen en español de la calculadora de franquicia de seguros."""
    be = (
        f"equilibrio {res.break_even_years_no_claim:.2f} años (~{res.break_even_months_no_claim} m)"
        if res.break_even_years_no_claim is not None
        else "sin ahorro frente a sin franquicia"
    )
    return (
        f"Franquicia {res.deductible_amount_eur:.0f} EUR: ahorro "
        f"{res.annual_savings_deductible_vs_comprehensive_eur:+.2f} EUR/año ({be})."
    )
