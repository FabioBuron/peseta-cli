"""Generador determinista de informes ejecutivos en Markdown sin PII."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from peseta_core.electricity.simulator import ElectricitySimulationOutput
from peseta_core.fuel.models import FuelRouteOptimizationResult
from peseta_core.gas.models import GasSimulationOutput
from peseta_core.insurance.models import InsuranceAuditResult
from peseta_core.insurance.renewal import InsuranceRenewalComparisonResult
from peseta_core.mortgage.models import MortgageOutputPayload
from peseta_core.privacy import assert_no_pii
from peseta_core.telco import TelcoOptimizationOutput

_TERRITORY_LABELS: dict[str, str] = {
    "PENINSULA_BALEARES": "Península/Baleares",
    "CANARIAS": "Canarias",
    "CEUTA": "Ceuta",
    "MELILLA": "Melilla",
}


def _fmt_territory(territory: str) -> str:
    return _TERRITORY_LABELS.get(territory, territory)


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "N/D"
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _electricity_savings_parts(
    electricity: ElectricitySimulationOutput | None,
) -> tuple[Decimal, Decimal]:
    if electricity is None:
        return Decimal("0.00"), Decimal("0.00")
    rep = electricity.report
    tariff_sav = rep.best_offer.savings_annual_eur if rep.best_offer else Decimal("0.00")
    power_sav = rep.power_recommendation.estimated_annual_savings_eur
    return max(Decimal("0.00"), tariff_sav), max(Decimal("0.00"), power_sav)


def _electricity_savings(electricity: ElectricitySimulationOutput | None) -> Decimal:
    tariff_sav, power_sav = _electricity_savings_parts(electricity)
    return tariff_sav + power_sav


def _gas_savings(gas: GasSimulationOutput | None) -> Decimal:
    if gas is None or gas.best_offer is None:
        return Decimal("0.00")
    return max(Decimal("0.00"), gas.best_offer.savings_annual_eur)


def _insurance_savings(insurance: InsuranceAuditResult | None) -> Decimal:
    if insurance is None:
        return Decimal("0.00")
    return max(Decimal("0.00"), insurance.best_annual_savings_eur)


def _fuel_savings(fuel: FuelRouteOptimizationResult | None) -> Decimal:
    if fuel is None or fuel.best_stop is None:
        return Decimal("0.00")
    return max(Decimal("0.00"), fuel.best_stop.estimated_savings_eur)


def _render_electricity_section(out: ElectricitySimulationOutput) -> list[str]:
    rep = out.report
    lines = [
        "## 1. Electricidad 2.0TD",
        "",
        f"- **Periodo analizado:** {out.start_date.isoformat()} .. {out.end_date.isoformat()} "
        f"({out.billing_days} días · {_fmt_territory(out.territory)})",
        f"- **Suministro (enmascarado):** `{out.cups_masked or 'N/D'}` · Modo: `{out.input_mode}`",
        f"- **Gasto base:** {rep.baseline_total_eur:.2f} EUR "
        f"(anualizado: **{rep.baseline_annualized_eur:.2f} EUR/año**)",
    ]
    power = rep.power_recommendation
    lines.append(
        f"- **Potencia contratada:** {power.current_p1_kw}/{power.current_p2_kw} kW → "
        f"**{power.recommended_p1_kw}/{power.recommended_p2_kw} kW** "
        f"(confianza: `{power.confidence}`, ahorro estimado: "
        f"{power.estimated_annual_savings_eur:+.2f} EUR/año)"
    )
    if out.projection_note:
        lines.append(f"- **Proyección:** {out.projection_note}")

    lines.extend(
        [
            "",
            (
                "| # | Comercializadora | Tarifa | Modalidad | Periodo (EUR) | "
                "Anual (EUR) | Ahorro/año |"
            ),
            "| ---: | :--- | :--- | :--- | ---: | ---: | ---: |",
        ]
    )
    for item in rep.comparisons[:5]:
        lines.append(
            f"| {item.rank} | {item.marketer} | {item.tariff_name} | `{item.mode}` | "
            f"{item.simulated_total_eur:.2f} | {item.annualized_eur:.2f} | "
            f"{item.savings_annual_eur:+.2f} EUR |"
        )

    if out.best_simulation is not None:
        sim = out.best_simulation
        lines.extend(
            [
                "",
                f"**Desglose fiscal mejor oferta ({sim.marketer} — {sim.tariff_name}):** "
                f"Potencia `{sim.power_eur:.2f} EUR` · Energía `{sim.energy_eur:.2f} EUR` "
                f"({sim.total_kwh:.2f} kWh) · "
                f"Bono Social `{sim.bono_social_financing_eur:.2f} EUR` "
                f"(dto. `-{sim.bono_social_discount_eur:.2f} EUR`) · IEE `{sim.iee_eur:.2f} EUR` · "
                f"Contador `{sim.meter_rental_eur:.2f} EUR` · IVA/Imp `{sim.vat_eur:.2f} EUR` · "
                f"**Total `{sim.total_eur:.2f} EUR`**",
            ]
        )

    if out.warnings:
        lines.append("")
        lines.append("**Alertas eléctricas / ICP:**")
        for warn in out.warnings:
            lines.append(f"- ⚠️ {warn}")

    lines.append("")
    return lines


def _render_gas_section(out: GasSimulationOutput) -> list[str]:
    lines = [
        "## 2. Gas Natural",
        "",
        f"- **Periodo analizado:** {out.start_date.isoformat()} .. {out.end_date.isoformat()} "
        f"({out.billing_days} días · {_fmt_territory(out.territory)})",
        f"- **Consumo:** {out.total_kwh:.2f} kWh (proyección anual: ~{out.annualized_kwh:.0f} "
        "kWh/año)",
        f"- **Peaje:** `{out.current_toll}` (inferido por consumo: `{out.inferred_toll}`"
        f"{' — ⚠️ Revisar peaje' if out.toll_mismatch else ''})",
        f"- **Gasto base:** {out.baseline_total_eur:.2f} EUR "
        f"(anualizado: **{out.baseline_annualized_eur:.2f} EUR/año**)",
    ]
    if out.tur_offer is not None:
        lines.append(
            f"- **Referencia regulada TUR BOE:** {out.tur_offer.tariff_name} → "
            f"**{out.tur_offer.annualized_eur:.2f} EUR/año** "
            f"(ahorro: {out.tur_offer.savings_annual_eur:+.2f} EUR/año)"
        )

    lines.extend(
        [
            "",
            "| # | Comercializadora | Tarifa | Tipo | Periodo (EUR) | Anual (EUR) | Ahorro/año |",
            "| ---: | :--- | :--- | :--- | ---: | ---: | ---: |",
        ]
    )
    for item in out.comparisons[:5]:
        tipo = "TUR BOE" if item.tariff_type == "TUR" else "Libre"
        lines.append(
            f"| {item.rank} | {item.marketer} | {item.tariff_name} | {tipo} | "
            f"{item.simulated_total_eur:.2f} | {item.annualized_eur:.2f} | "
            f"{item.savings_annual_eur:+.2f} EUR |"
        )

    if out.best_simulation is not None:
        sim = out.best_simulation
        lines.extend(
            [
                "",
                f"**Desglose fiscal mejor oferta ({sim.marketer} — {sim.tariff_name}):** "
                f"Fijo `{sim.fixed_eur:.2f} EUR` · Variable `{sim.variable_eur:.2f} EUR` · "
                f"IEH `{sim.ieh_eur:.2f} EUR` · Contador `{sim.meter_rental_eur:.2f} EUR` · "
                f"IVA/Imp `{sim.vat_eur:.2f} EUR` · **Total `{sim.total_eur:.2f} EUR`**",
            ]
        )

    if out.warnings:
        lines.append("")
        lines.append("**Alertas de gas natural:**")
        for warn in out.warnings:
            lines.append(f"- ⚠️ {warn}")

    lines.append("")
    return lines


def _render_fuel_section(res: FuelRouteOptimizationResult) -> list[str]:
    orig = res.origin.label or f"{res.origin.lat:.4f},{res.origin.lon:.4f}"
    dest = res.destination.label or f"{res.destination.lat:.4f},{res.destination.lon:.4f}"
    avg_part = (
        f" · Media corredor: {res.corridor_avg_price_eur_l:.3f} EUR/L"
        if res.corridor_avg_price_eur_l is not None
        else ""
    )
    lines = [
        "## 3. Carburantes en Ruta",
        "",
        f"- **Ruta:** {orig} → {dest} ({res.base_distance_km} km · {res.base_duration_min} min)",
        f"- **Vehículo / Repostaje:** `{res.fuel_type}` · {res.liters_to_refuel} L · "
        f"Consumo {res.consumption_l_per_100km} L/100km{avg_part}",
    ]
    if res.degraded_reason:
        lines.append(f"- **Modo degradado:** {res.degraded_reason}")
    if res.remaining_range_km is not None:
        lines.append(f"- **Autonomía declarada:** {res.remaining_range_km:.1f} km")

    lines.extend(
        [
            "",
            "| # | Estación | Municipio | Precio €/L | Desvío real | Coste neto | Ahorro |",
            "| ---: | :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    for stop in res.stops[:5]:
        lines.append(
            f"| {stop.rank} | {stop.rotulo} | {stop.municipality} | {stop.price_eur_l:.3f} | "
            f"+{stop.extra_km:.1f} km / +{stop.extra_min:.1f} min | "
            f"{stop.net_cost_eur:.2f} EUR | {stop.estimated_savings_eur:+.2f} EUR |"
        )

    if res.best_stop is not None:
        best = res.best_stop
        lines.extend(
            [
                "",
                f"- **Parada óptima:** {best.rotulo} ({best.municipality}) — "
                f"Coste neto **{best.net_cost_eur:.2f} EUR** "
                f"(ahorro **{best.estimated_savings_eur:+.2f} EUR**)",
                f"- **Google Maps:** {best.google_maps_url}",
                f"- **Apple Maps:** {best.apple_maps_url}",
            ]
        )

    if res.warnings:
        lines.append("")
        lines.append("**Alertas de ruta / autovía:**")
        for warn in res.warnings:
            lines.append(f"- ⚠️ {warn}")

    lines.append("")
    return lines


def _render_insurance_section(res: InsuranceAuditResult) -> list[str]:
    curr = res.current_policy.particular_conditions
    dl = res.legal_deadlines
    lines = [
        "## 4. Seguros y Preaviso Legal (art. 22 Ley 50/1980)",
        "",
        f"- **Ramo:** `{res.line_of_business}` · **Póliza actual:** {curr.insurer} — "
        f"{curr.product_name} (**{curr.annual_premium_eur.value:.2f} EUR/año**, "
        f"pág. {curr.annual_premium_eur.page_number})",
        f"- **Vencimiento:** {dl.expiry_date.isoformat()} · **Límite baja tomador (1 mes):** "
        f"**{dl.policyholder_cancel_deadline.isoformat()}** (`{dl.status}`, "
        f"{dl.days_until_cancel_deadline} d) · Límite aseguradora (2 meses): "
        f"{dl.insurer_notice_deadline.isoformat()}",
        f"- **Grounding verificado:** {'100% verificado' if res.grounding_verified else 'Fallido'}",
        "",
        "| # | Aseguradora | Producto | Prima/año | Ahorro/año | Franquicia | Estado |",
        "| ---: | :--- | :--- | ---: | ---: | ---: | :--- |",
    ]
    for item in res.comparisons:
        ded_str = (
            f"{item.general_deductible_eur:.2f} EUR"
            if item.general_deductible_eur is not None
            else "—"
        )
        state = "⚠️ TRAMPA COBERTURA" if item.has_coverage_trap else "Equivalente / Mejora"
        lines.append(
            f"| {item.rank} | {item.insurer} | {item.product_name} | "
            f"{item.annual_premium_eur:.2f} EUR | {item.annual_savings_eur:+.2f} EUR | "
            f"{ded_str} | {state} |"
        )

    for item in res.comparisons:
        if item.coverage_alerts or item.high_severity_exclusions:
            lines.append("")
            lines.append(f"**Alertas y exclusiones en {item.insurer} ({item.product_name}):**")
            for alert in item.coverage_alerts:
                lines.append(f"- ⚠️ {alert}")
            for exc in item.high_severity_exclusions:
                lines.append(f'- 🔴 Exclusión alta (pág. {exc.page_number}): "{exc.source_quote}"')

    if res.warnings:
        lines.append("")
        lines.append("**Avisos de auditoría:**")
        for warn in res.warnings:
            lines.append(f"- ⚠️ {warn}")

    lines.append("")
    return lines


def _telco_savings(telco: TelcoOptimizationOutput | None) -> Decimal:
    if telco is None:
        return Decimal("0.00")
    return max(Decimal("0.00"), telco.annual_savings_eur)


def _mortgage_savings(mortgage: MortgageOutputPayload | None) -> Decimal:
    if mortgage is None:
        return Decimal("0.00")
    return max(Decimal("0.00"), mortgage.estimated_annual_savings_eur)


def _render_mortgage_section(mortgage: MortgageOutputPayload) -> list[str]:
    return [
        "## Hipoteca (bonificaciones / amortización / cambio)",
        "",
        f"- **Análisis:** `{mortgage.analysis_type}`",
        f"- **Ahorro anual estimado:** `{mortgage.estimated_annual_savings_eur:.2f} EUR/año`",
        f"- **Recomendación:** {mortgage.recommendation}",
        "",
    ]


def _render_telco_section(telco: TelcoOptimizationOutput) -> list[str]:
    best = telco.best_overall
    lines: list[str] = [
        "## Telecomunicaciones (fibra + móvil + fijo)",
        "",
        f"- **Mejor combinación:** {best.strategy_label} ({', '.join(best.operators)})",
        f"- **Coste definitivo:** `{best.definitive_monthly_eur:.2f} EUR/mes` "
        f"(`{best.definitive_annual_eur:.2f} EUR/año`)",
        f"- **1er año (con promos):** `{best.first_year_total_eur:.2f} EUR/año` · "
        f"Permanencia máx.: `{best.max_permanence_months}` meses",
        f"- **Catálogo:** `{telco.catalog_source}`",
    ]
    if telco.best_single_operator is not None and telco.best_split is not None:
        delta = telco.split_vs_single_annual_delta_eur or Decimal("0.00")
        lines.append(
            f"- **Operador único vs multioperador:** "
            f"`{telco.best_single_operator.effective_rank_annual_eur:.2f}` vs "
            f"`{telco.best_split.effective_rank_annual_eur:.2f}` EUR/año (Δ `{delta:+.2f} EUR/año`)"
        )
    lines.append("")
    return lines


def _render_insurance_renewal_section(
    renewal: InsuranceRenewalComparisonResult,
) -> list[str]:
    pd = renewal.premium_delta
    pct = f" ({pd.delta_pct:+.2f}%)" if pd.delta_pct is not None else ""
    lines = [
        "## Renovación de seguro (interanual)",
        "",
        f"- **Aseguradora:** {renewal.insurer} ({renewal.line_of_business})",
        f"- **Prima anual:** `{pd.previous_eur:.2f}` -> `{pd.current_eur:.2f}` EUR "
        f"(Δ `{pd.delta_eur:+.2f}` EUR{pct})",
        f"- **Límite baja (art. 22 LCS):** "
        f"`{renewal.legal_deadlines.policyholder_cancel_deadline}` "
        f"(`{renewal.legal_deadlines.status}`)",
        f"- **Recomendación:** `{renewal.action_recommendation}` — {renewal.recommendation_reason}",
        "",
    ]
    return lines


def render_markdown_report(
    *,
    electricity: ElectricitySimulationOutput | None = None,
    gas: GasSimulationOutput | None = None,
    fuel: FuelRouteOptimizationResult | None = None,
    insurance: InsuranceAuditResult | None = None,
    telco: TelcoOptimizationOutput | None = None,
    mortgage: MortgageOutputPayload | None = None,
    insurance_renewal: InsuranceRenewalComparisonResult | None = None,
    title: str = "Informe Ejecutivo — peseta",
    generated_at: datetime | None = None,
) -> str:
    """Genera un informe ejecutivo en Markdown consolidado, verificado contra PII."""
    if (
        electricity is None
        and gas is None
        and fuel is None
        and insurance is None
        and telco is None
        and mortgage is None
        and insurance_renewal is None
    ):
        raise ValueError("Debes aportar al menos una vertical para generar el informe Markdown.")

    ts = (generated_at or datetime.now(UTC)).astimezone(UTC)
    elec_sav = _electricity_savings(electricity)
    gas_sav = _gas_savings(gas)
    ins_sav = _insurance_savings(insurance)
    telco_sav = _telco_savings(telco)
    mortgage_sav = _mortgage_savings(mortgage)
    fuel_sav = _fuel_savings(fuel)
    total_annual = elec_sav + gas_sav + ins_sav + telco_sav + mortgage_sav

    lines: list[str] = [
        f"# {title}",
        "",
        f"> Generado el `{ts.strftime('%Y-%m-%d %H:%M UTC')}` · Impuestos incluidos: **Sí** · "
        "Garantía cero-PII aplicada.",
        "",
        "## Resumen global de ahorro estimado",
        "",
        "| Vertical | Ahorro estimado | Unidad | Desglose | Estado |",
        "| :--- | ---: | :--- | :--- | :--- |",
    ]
    annual_parts: list[str] = []
    if electricity is not None:
        tariff_sav, power_sav = _electricity_savings_parts(electricity)
        conf = electricity.report.power_recommendation.confidence
        elec_detail = f"Tarifa `{tariff_sav:.2f}` + Potencia ({conf}) `{power_sav:.2f}`"
        annual_parts.extend([f"{tariff_sav:.2f}", f"{power_sav:.2f}"])
        lines.append(
            f"| Electricidad 2.0TD | **{elec_sav:.2f}** | EUR/año | {elec_detail} | "
            f"{'Degradado' if electricity.degraded_mode else 'OK'} |"
        )
    if gas is not None:
        gas_detail = (
            f"Mejor oferta: {gas.best_offer.tariff_name} ({gas.current_toll})"
            if gas.best_offer is not None
            else "—"
        )
        annual_parts.append(f"{gas_sav:.2f}")
        lines.append(
            f"| Gas Natural | **{gas_sav:.2f}** | EUR/año | {gas_detail} | "
            f"{'Degradado' if gas.degraded_mode else 'OK'} |"
        )
    if insurance is not None:
        best_q = insurance.best_quote
        trap_note = (
            ", alerta cobertura" if (best_q is not None and best_q.has_coverage_trap) else ""
        )
        ins_detail = f"Mejor presupuesto bruto ({insurance.line_of_business}{trap_note})"
        annual_parts.append(f"{ins_sav:.2f}")
        lines.append(
            f"| Seguros | **{ins_sav:.2f}** | EUR/año | {ins_detail} | "
            f"{'Degradado' if insurance.degraded_mode else 'OK'} |"
        )
    if telco is not None:
        best_t = telco.best_overall
        telco_detail = f"{best_t.strategy_label} ({', '.join(best_t.operators)})"
        annual_parts.append(f"{telco_sav:.2f}")
        lines.append(
            f"| Telecomunicaciones | **{telco_sav:.2f}** | EUR/año | {telco_detail} | "
            f"{'Degradado' if telco.degraded_mode else 'OK'} |"
        )
    if mortgage is not None:
        annual_parts.append(f"{mortgage_sav:.2f}")
        lines.append(
            f"| Hipoteca | **{mortgage_sav:.2f}** | EUR/año | "
            f"Análisis `{mortgage.analysis_type}` | "
            f"{'Degradado' if mortgage.degraded_mode else 'OK'} |"
        )
    if fuel is not None:
        lines.append(
            f"| Carburantes en ruta | **{fuel_sav:.2f}** | EUR/ruta | "
            "Parada óptima vs media corredor (no anualizado) | "
            f"{'Degradado' if fuel.degraded_mode else 'OK'} |"
        )
    total_expr = " + ".join(f"`{part}`" for part in annual_parts) if annual_parts else "—"
    lines.append(
        f"| **Total ahorro anual recurrente** | **{total_annual:.2f}** | **EUR/año** | "
        f"{total_expr} | — |"
    )
    lines.append("")

    if electricity is not None:
        lines.extend(_render_electricity_section(electricity))
    if gas is not None:
        lines.extend(_render_gas_section(gas))
    if fuel is not None:
        lines.extend(_render_fuel_section(fuel))
    if insurance is not None:
        lines.extend(_render_insurance_section(insurance))
    if insurance_renewal is not None:
        lines.extend(_render_insurance_renewal_section(insurance_renewal))
    if telco is not None:
        lines.extend(_render_telco_section(telco))
    if mortgage is not None:
        lines.extend(_render_mortgage_section(mortgage))

    lines.extend(
        [
            "## Metadatos de frescura, fuentes y supuestos",
            "",
            "| Vertical | Fuente | Frescura | Modo degradado |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    assumptions: list[str] = []
    if electricity is not None:
        lines.append(
            f"| Electricidad | `{electricity.source}` | "
            f"{_fmt_dt(electricity.data_freshness)} | {electricity.degraded_mode} |"
        )
        assumptions.extend(electricity.assumptions)
    if gas is not None:
        lines.append(
            f"| Gas Natural | `{gas.source}` | {_fmt_dt(gas.data_freshness)} | "
            f"{gas.degraded_mode} |"
        )
        assumptions.extend(gas.assumptions)
    if fuel is not None:
        lines.append(
            f"| Carburantes | `{fuel.source}` | {_fmt_dt(fuel.data_freshness)} | "
            f"{fuel.degraded_mode} |"
        )
        assumptions.extend(fuel.assumptions)
    if insurance is not None:
        lines.append(
            f"| Seguros | `{insurance.source}` | {_fmt_dt(insurance.data_freshness)} | "
            f"{insurance.degraded_mode} |"
        )
        assumptions.extend(insurance.assumptions)
    if telco is not None:
        lines.append(
            f"| Telecomunicaciones | `{telco.source}` | "
            f"{_fmt_dt(telco.catalog_updated_at)} | {telco.degraded_mode} |"
        )
        assumptions.extend(telco.assumptions)
    if mortgage is not None:
        lines.append(
            f"| Hipoteca | `{mortgage.source}` | "
            f"{_fmt_dt(mortgage.data_freshness)} | {mortgage.degraded_mode} |"
        )
        assumptions.extend(mortgage.assumptions)

    if assumptions:
        lines.extend(["", "**Supuestos aplicados:**"])
        for item in dict.fromkeys(assumptions):
            lines.append(f"- {item}")

    markdown = "\n".join(lines).rstrip() + "\n"
    assert_no_pii(markdown, context="Markdown executive report")
    return markdown


class ReportJsonOutput(BaseModel):
    """Contrato JSON estructurado emitido por `peseta informe --json`."""

    schema_version: str = "1.0"
    format: Literal["markdown"] = "markdown"
    demo: bool = True
    is_partial: bool = False
    included_verticals: list[str] = Field(default_factory=list)
    missing_verticals: list[str] = Field(default_factory=list)
    saved_to: str | None = None
    total_annual_savings_eur: Decimal
    electricity_savings_eur: Decimal
    gas_savings_eur: Decimal
    insurance_savings_eur: Decimal
    telco_savings_eur: Decimal = Decimal("0.00")
    mortgage_savings_eur: Decimal = Decimal("0.00")
    fuel_route_savings_eur: Decimal
    markdown: str


ALL_REPORT_VERTICALS: tuple[str, ...] = ("luz", "gas", "ruta", "telco", "seguros", "hipoteca")

_VERTICAL_LABELS: dict[str, str] = {
    "luz": "Electricidad 2.0TD",
    "gas": "Gas Natural",
    "ruta": "Carburantes en ruta",
    "telco": "Telecomunicaciones",
    "seguros": "Seguros",
    "hipoteca": "Hipoteca",
}

_VERTICAL_NEXT_CMD: dict[str, str] = {
    "luz": "peseta luz <factura-o-csv>  # o: peseta luz --kwh-p1 100 --kwh-p2 110 --kwh-p3 180",
    "gas": "peseta gas <factura-o-qr>   # o: peseta gas --kwh 450 --dias 60",
    "ruta": 'peseta ruta "Origen" "Destino"',
    "telco": "peseta telco --fibra 600 --moviles 50,100",
    "seguros": (
        "peseta seguros poliza.pdf --presupuesto oferta.pdf  "
        "# o: peseta seguros baja --vencimiento 2027-06-30"
    ),
    "hipoteca": "peseta hipoteca bonificaciones --demo  # o: amortizar / cambiar",
}


def render_recent_analyses_report(
    analyses: dict[str, dict[str, Any]],
    *,
    title: str = "Informe Ejecutivo — peseta",
    generated_at: datetime | None = None,
) -> tuple[str, ReportJsonOutput]:
    """Consolida últimas ejecuciones persistidas en SQLite `recent_analyses` sin PII."""
    if not analyses:
        raise ValueError("No hay análisis recientes guardados para generar el informe.")

    ts = (generated_at or datetime.now(UTC)).astimezone(UTC)
    included = [v for v in ALL_REPORT_VERTICALS if v in analyses]
    missing = [v for v in ALL_REPORT_VERTICALS if v not in analyses]
    is_partial = len(missing) > 0

    def _sav(key: str) -> Decimal:
        entry = analyses.get(key)
        if entry is None:
            return Decimal("0.00")
        raw = entry.get("estimated_annual_savings_eur", Decimal("0.00"))
        val = raw if isinstance(raw, Decimal) else Decimal(str(raw))
        return max(Decimal("0.00"), val)

    elec_sav = _sav("luz")
    gas_sav = _sav("gas")
    ins_sav = _sav("seguros")
    telco_sav = _sav("telco")
    mortgage_sav = _sav("hipoteca")
    fuel_sav = _sav("ruta")
    total_annual = elec_sav + gas_sav + ins_sav + telco_sav + mortgage_sav

    status_badge = "PARCIAL" if is_partial else "COMPLETO"
    lines: list[str] = [
        f"# {title}",
        "",
        f"> Generado el `{ts.strftime('%Y-%m-%d %H:%M UTC')}` · Estado: **{status_badge}** "
        f"({len(included)}/{len(ALL_REPORT_VERTICALS)} verticales) · "
        "Impuestos incluidos: **Sí** · Garantía cero-PII aplicada.",
        "",
        "## Resumen global de ahorro estimado",
        "",
        "| Vertical | Ahorro estimado | Unidad | Detalle | Estado |",
        "| :--- | ---: | :--- | :--- | :--- |",
    ]

    def _entry_state(entry: dict[str, object], summary: str) -> str:
        if bool(entry.get("degraded_mode")):
            return "Degradado"
        src_low = str(entry.get("source") or "").lower()
        if "fallback" in src_low or "curated" in src_low:
            return "Fallback"
        sum_low = summary.lower()
        if "mediana" in sum_low or "ref." in sum_low:
            return "Referencia"
        return "OK"

    caveat_states: list[str] = []
    for v in ("luz", "gas", "seguros", "telco", "hipoteca"):
        entry = analyses.get(v)
        if entry is None:
            continue
        amount = _sav(v)
        summary = str(entry.get("summary_label") or _VERTICAL_LABELS[v])
        state = _entry_state(entry, summary)
        if state in {"Degradado", "Fallback", "Referencia"}:
            caveat_states.append(f"{_VERTICAL_LABELS[v]} ({state})")
        lines.append(
            f"| {_VERTICAL_LABELS[v]} | **{amount:.2f}** | EUR/año | {summary} | {state} |"
        )

    if "ruta" in analyses:
        entry = analyses["ruta"]
        summary = str(entry.get("summary_label") or "Ahorro puntual por ruta (no anualizado)")
        state = _entry_state(entry, summary)
        lines.append(
            f"| {_VERTICAL_LABELS['ruta']} | **{fuel_sav:.2f}** | EUR/ruta | "
            f"{summary} (no anualizado) | {state} |"
        )

    lines.append(
        f"| **Total ahorro anual recurrente** | **{total_annual:.2f}** | **EUR/año** | "
        "Suma de verticales recurrentes (luz + gas + seguros + telco + hipoteca; sin ruta) | — |"
    )
    lines.append("")
    if caveat_states:
        lines.append(
            "> **Nota de fiabilidad:** el total agrega estimaciones marcadas como "
            f"{', '.join(caveat_states)}. Revisa la tabla *Metadatos de frescura y fuentes* "
            "antes de tratar el agregado como ahorro real verificado."
        )
        lines.append("")

    if missing:
        lines.extend(
            [
                "## Verticales pendientes",
                "",
                "Ejecuta los siguientes comandos para completar tu informe consolidado:",
                "",
            ]
        )
        for v in missing:
            lines.append(f"- **{_VERTICAL_LABELS[v]}** (`{v}`): `{_VERTICAL_NEXT_CMD[v]}`")
        lines.append("")

    lines.extend(
        [
            "## Metadatos de frescura y fuentes",
            "",
            "| Vertical | Fuente | Ejecutado | Modo degradado |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for v in included:
        entry = analyses[v]
        executed_at = entry.get("executed_at")
        exec_dt = executed_at if isinstance(executed_at, datetime) else None
        source = str(entry.get("source") or "N/D")
        degraded = bool(entry.get("degraded_mode"))
        lines.append(f"| {_VERTICAL_LABELS[v]} | `{source}` | {_fmt_dt(exec_dt)} | {degraded} |")

    markdown = "\n".join(lines).rstrip() + "\n"
    assert_no_pii(markdown, context="Markdown real executive report")

    payload = ReportJsonOutput(
        demo=False,
        is_partial=is_partial,
        included_verticals=included,
        missing_verticals=missing,
        total_annual_savings_eur=total_annual,
        electricity_savings_eur=elec_sav,
        gas_savings_eur=gas_sav,
        insurance_savings_eur=ins_sav,
        telco_savings_eur=telco_sav,
        mortgage_savings_eur=mortgage_sav,
        fuel_route_savings_eur=fuel_sav,
        markdown=markdown,
    )
    assert_no_pii(payload.model_dump_json(), context="JSON real executive report")
    return markdown, payload
