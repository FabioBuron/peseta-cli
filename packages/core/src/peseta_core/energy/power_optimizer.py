"""Optimizador determinista de potencia contratada P1/P2 (RD 1955/2000)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.fiscal.rules import Territory, get_fiscal_ruleset, resolve_vat_rate, round_eur

DistributorFormat = Literal["datadis", "i_de", "edistribucion", "ufd", "eredes", "generic"]
CsvGranularity = Literal["hourly", "quarter_hourly"]
PowerAction = Literal["downsize", "upsize", "adjust", "optimal"]
PowerConfidence = Literal["exact", "orientativo"]

# Derechos regulados oficiales (RD 1955/2000, sin impuestos indirectos)
HOOKUP_RIGHTS_EUR = Decimal("9.04")
ACCESS_RIGHTS_EUR_PER_KW = Decimal("19.70")
EXTENSION_RIGHTS_EUR_PER_KW = Decimal("17.37")

DEFAULT_HOURLY_MARGIN_PCT = Decimal("15")
DEFAULT_QUARTER_HOURLY_MARGIN_PCT = Decimal("5")

_ZERO = Decimal("0")
_CENT_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")
_TWELVE = Decimal("12")
_TENTH = Decimal("10")
_ONE_TENTH_QUANT = Decimal("0.1")
_MIN_POWER_KW = Decimal("1.0")
_MAX_POWER_KW = Decimal("15.0")


class PowerOptimizationResult(BaseModel):
    """Recomendación independiente de potencia P1/P2 con costes RD 1955/2000 y payback."""

    granularity: CsvGranularity
    distributor: DistributorFormat
    safety_margin_pct: Decimal
    confidence: PowerConfidence
    current_p1_kw: Decimal
    current_p2_kw: Decimal
    observed_max_p1_kw: Decimal
    observed_max_p2_kw: Decimal
    recommended_p1_kw: Decimal
    recommended_p2_kw: Decimal
    delta_p1_kw: Decimal
    delta_p2_kw: Decimal
    action: PowerAction
    power_p1_eur_kw_year: Decimal
    power_p2_eur_kw_year: Decimal
    reference_tariff_name: str = ""
    regulated_annual_savings_eur: Decimal | None = None
    annual_savings_eur: Decimal
    hookup_fee_eur: Decimal = _CENT_ZERO
    access_rights_eur: Decimal = _CENT_ZERO
    extension_rights_eur: Decimal = _CENT_ZERO
    change_cost_tax_rate: Decimal = _CENT_ZERO
    change_cost_eur: Decimal = _CENT_ZERO
    payback_months: Decimal | None = None
    extension_exemption_note: str | None = None
    summary: str
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _ceil_to_01_kw(value: Decimal, min_kw: Decimal, max_kw: Decimal) -> Decimal:
    """Redondea hacia arriba al escalón de 0,1 kW dentro del rango [min_kw, max_kw]."""
    rounded = (value * _TENTH).to_integral_value(rounding=ROUND_CEILING) / _TENTH
    return max(min_kw, min(max_kw, rounded)).quantize(_ONE_TENTH_QUANT)


def optimize_contracted_power(
    *,
    current_p1_kw: Decimal,
    current_p2_kw: Decimal,
    observed_max_p1_kw: Decimal,
    observed_max_p2_kw: Decimal,
    power_p1_eur_kw_year: Decimal,
    power_p2_eur_kw_year: Decimal,
    granularity: CsvGranularity = "hourly",
    distributor: DistributorFormat = "generic",
    territory: Territory = "PENINSULA_BALEARES",
    reference_date: date | None = None,
    safety_margin_pct: Decimal | None = None,
    reference_tariff_name: str = "",
    regulated_power_p1_eur_kw_year: Decimal | None = None,
    regulated_power_p2_eur_kw_year: Decimal | None = None,
    min_power_kw: Decimal = _MIN_POWER_KW,
    max_power_kw: Decimal = _MAX_POWER_KW,
) -> PowerOptimizationResult:
    """Optimiza potencias contratadas P1 (punta) y P2 (valle) en múltiplos de 0,1 kW."""
    if current_p1_kw <= _ZERO or current_p2_kw <= _ZERO:
        raise ValueError("Las potencias contratadas P1 y P2 deben ser mayores que 0 kW.")
    if observed_max_p1_kw < _ZERO or observed_max_p2_kw < _ZERO:
        raise ValueError("Los picos observados de potencia P1/P2 no pueden ser negativos.")

    effective_margin = (
        safety_margin_pct
        if safety_margin_pct is not None
        else (
            DEFAULT_QUARTER_HOURLY_MARGIN_PCT
            if granularity == "quarter_hourly"
            else DEFAULT_HOURLY_MARGIN_PCT
        )
    )
    if effective_margin < _ZERO or effective_margin > Decimal("50"):
        raise ValueError("El margen de seguridad de potencia debe estar entre 0% y 50%.")

    ref_date = reference_date or date.today()
    factor = Decimal("1") + (effective_margin / _HUNDRED)
    rec_p1 = _ceil_to_01_kw(observed_max_p1_kw * factor, min_power_kw, max_power_kw)
    rec_p2 = _ceil_to_01_kw(observed_max_p2_kw * factor, min_power_kw, max_power_kw)
    curr_p1 = current_p1_kw.quantize(_ONE_TENTH_QUANT, rounding=ROUND_HALF_UP)
    curr_p2 = current_p2_kw.quantize(_ONE_TENTH_QUANT, rounding=ROUND_HALF_UP)
    # Preserve exact contracted decimals (e.g. 3.45 kW) for deltas and comparisons.
    delta_p1 = (rec_p1 - current_p1_kw).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    delta_p2 = (rec_p2 - current_p2_kw).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if rec_p1 == current_p1_kw and rec_p2 == current_p2_kw:
        action: PowerAction = "optimal"
    elif rec_p1 <= current_p1_kw and rec_p2 <= current_p2_kw:
        action = "downsize"
    elif rec_p1 >= current_p1_kw and rec_p2 >= current_p2_kw:
        action = "upsize"
    else:
        action = "adjust"

    rules = get_fiscal_ruleset(ref_date, territory)
    vat_rate = resolve_vat_rate(rules, ref_date, max(current_p1_kw, current_p2_kw))
    fee_tax_rate = (
        rules.meter_rental_tax_rate if rules.meter_rental_tax_rate is not None else vat_rate
    )

    gross_savings = (current_p1_kw - rec_p1) * power_p1_eur_kw_year + (
        current_p2_kw - rec_p2
    ) * power_p2_eur_kw_year
    annual_savings = round_eur(
        gross_savings * (Decimal("1") + rules.iee_rate) * (Decimal("1") + vat_rate)
    )
    reg_annual_savings: Decimal | None = None
    if (
        regulated_power_p1_eur_kw_year is not None
        and regulated_power_p2_eur_kw_year is not None
        and (
            regulated_power_p1_eur_kw_year != power_p1_eur_kw_year
            or regulated_power_p2_eur_kw_year != power_p2_eur_kw_year
        )
    ):
        reg_gross = (current_p1_kw - rec_p1) * regulated_power_p1_eur_kw_year + (
            current_p2_kw - rec_p2
        ) * regulated_power_p2_eur_kw_year
        reg_annual_savings = round_eur(
            reg_gross * (Decimal("1") + rules.iee_rate) * (Decimal("1") + vat_rate)
        )

    hookup_fee = _CENT_ZERO
    access_fee = _CENT_ZERO
    extension_fee = _CENT_ZERO
    change_cost = _CENT_ZERO
    extension_note: str | None = None

    if action != "optimal":
        hookup_fee = HOOKUP_RIGHTS_EUR
        kw_increase = max(_ZERO, max(rec_p1, rec_p2) - max(current_p1_kw, current_p2_kw))
        if kw_increase > _ZERO:
            access_fee = round_eur(kw_increase * ACCESS_RIGHTS_EUR_PER_KW)
            extension_fee = round_eur(kw_increase * EXTENSION_RIGHTS_EUR_PER_KW)
            extension_note = (
                "Los derechos de extensión (17,37 EUR/kW) quedan exentos si la potencia "
                "solicitada estuvo contratada en el suministro durante los últimos 3 años "
                "(RD 1955/2000)."
            )
        change_cost = round_eur(
            (hookup_fee + access_fee + extension_fee) * (Decimal("1") + fee_tax_rate)
        )

    payback_months: Decimal | None
    if annual_savings > _ZERO and change_cost > _ZERO:
        monthly_savings = annual_savings / _TWELVE
        payback_months = (change_cost / monthly_savings).quantize(
            _ONE_TENTH_QUANT, rounding=ROUND_HALF_UP
        )
    elif annual_savings > _ZERO and change_cost == _ZERO:
        payback_months = Decimal("0.0")
    else:
        payback_months = None

    confidence: PowerConfidence = "exact" if granularity == "quarter_hourly" else "orientativo"
    p_rates = f"({power_p1_eur_kw_year:.2f}/{power_p2_eur_kw_year:.2f} €/kW·año)"
    tariff_ref_txt = (
        f"{reference_tariff_name} {p_rates}"
        if reference_tariff_name
        else f"tarifa de referencia {p_rates}"
    )
    reg_note = (
        f" Equivalente en tarifa regulada PVPC: {reg_annual_savings:+.2f} EUR/año."
        if reg_annual_savings is not None
        else ""
    )
    assumptions: list[str] = [
        (
            f"Optimización P1/P2 en escalones de 0,1 kW con margen de seguridad "
            f"{effective_margin:.1f}% sobre picos observados ({granularity}, {distributor})."
        ),
        (
            f"Ahorro anual valorado con peajes/cargos de {tariff_ref_txt}, "
            f"IEE ({(rules.iee_rate * _HUNDRED):.2f}%) e impuesto indirecto "
            f"({(vat_rate * _HUNDRED):.0f}%).{reg_note}"
        ),
    ]
    warnings: list[str] = []

    if granularity == "hourly":
        assumptions.append(
            "Las medias horarias (kWh/h) suavizan picos instantáneos de 15 minutos que vigila "
            "el ICP; se aplica margen orientativo por defecto del 15%."
        )
        warnings.append(
            "Recomendación de potencia ORIENTATIVA (CSV horario sin curva cuartohoraria): "
            "los picos de 15 min ocultos pueden provocar el disparo del ICP."
        )
    else:
        assumptions.append(
            "Curva cuartohoraria (15 min) convertida a kW medios por cuarto de hora (kWh x 4) "
            "para estimación precisa de potencia P1/P2."
        )

    if extension_note is not None:
        warnings.append(extension_note)

    if action == "optimal":
        summary = (
            f"Potencia actual ({curr_p1:.1f}/{curr_p2:.1f} kW) ya óptima para los picos "
            f"observados ({observed_max_p1_kw:.2f}/{observed_max_p2_kw:.2f} kW)."
        )
    elif action == "downsize":
        pb_txt = (
            f" (amortización: {payback_months:.1f} meses)" if payback_months is not None else ""
        )
        summary = (
            f"Bajar potencia a {rec_p1:.1f}/{rec_p2:.1f} kW ahorra "
            f"{annual_savings:.2f} EUR/año; coste del cambio {change_cost:.2f} EUR{pb_txt}."
        )
    elif action == "upsize":
        summary = (
            f"Conviene subir potencia a {rec_p1:.1f}/{rec_p2:.1f} kW para evitar disparos "
            f"del ICP; coste estimado del cambio {change_cost:.2f} EUR (sin ahorro anual)."
        )
    else:
        pb_txt = (
            f" (amortización: {payback_months:.1f} meses)"
            if payback_months is not None and annual_savings > _ZERO
            else ""
        )
        summary = (
            f"Ajustar potencia a {rec_p1:.1f}/{rec_p2:.1f} kW "
            f"(impacto anual: {annual_savings:+.2f} EUR/año; "
            f"coste cambio: {change_cost:.2f} EUR){pb_txt}."
        )

    return PowerOptimizationResult(
        granularity=granularity,
        distributor=distributor,
        safety_margin_pct=effective_margin.quantize(_ONE_TENTH_QUANT, rounding=ROUND_HALF_UP),
        confidence=confidence,
        current_p1_kw=current_p1_kw,
        current_p2_kw=current_p2_kw,
        observed_max_p1_kw=observed_max_p1_kw.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
        observed_max_p2_kw=observed_max_p2_kw.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
        recommended_p1_kw=rec_p1,
        recommended_p2_kw=rec_p2,
        delta_p1_kw=delta_p1,
        delta_p2_kw=delta_p2,
        action=action,
        power_p1_eur_kw_year=power_p1_eur_kw_year,
        power_p2_eur_kw_year=power_p2_eur_kw_year,
        reference_tariff_name=reference_tariff_name,
        regulated_annual_savings_eur=reg_annual_savings,
        annual_savings_eur=annual_savings,
        hookup_fee_eur=hookup_fee,
        access_rights_eur=access_fee,
        extension_rights_eur=extension_fee,
        change_cost_tax_rate=fee_tax_rate,
        change_cost_eur=change_cost,
        payback_months=payback_months,
        extension_exemption_note=extension_note,
        summary=summary,
        assumptions=assumptions,
        warnings=warnings,
    )
