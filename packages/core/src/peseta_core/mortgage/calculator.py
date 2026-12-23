"""Motor financiero puro en Decimal para hipotecas en España (LCCI Ley 5/2019 + IRPF)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Literal

from peseta_core.fiscal.rules import round_eur
from peseta_core.mortgage.models import (
    AlternativeInvestmentComparison,
    BonusProductEvaluation,
    BonusProductInput,
    EuriborSensitivityRow,
    EuriborSnapshot,
    MortgageBonusAnalysisResult,
    MortgageError,
    MortgageModality,
    MortgagePrepaymentResult,
    MortgageSwitchResult,
    NewMortgageModality,
    PrepaymentStrategySummary,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_TWELVE = Decimal("12")
_TWELVE_HUNDRED = Decimal("1200")
_CENT = Decimal("0.01")
_MAX_BONUS_PRODUCTS = 10
_MAX_SCHEDULE_MONTHS = 1200

# Tramos estatales/autonómicos acumulados de la base imponible del ahorro IRPF (España)
_SAVINGS_IRPF_BRACKETS: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("6000"), Decimal("0.19")),
    (Decimal("50000"), Decimal("0.21")),
    (Decimal("200000"), Decimal("0.23")),
    (Decimal("300000"), Decimal("0.27")),
)
_SAVINGS_IRPF_TOP_RATE = Decimal("0.30")


def _quant_pct(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _quant_rate_3(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def compute_french_payment(
    capital_eur: Decimal,
    tin_pct: Decimal,
    months: int,
) -> Decimal:
    """Calcula la cuota mensual exacta del sistema francés de amortización."""
    if capital_eur <= _ZERO:
        raise MortgageError(
            "El capital pendiente debe ser mayor que 0 EUR.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if months <= 0 or months > 600:
        raise MortgageError(
            "El plazo debe estar entre 1 y 600 meses (50 años).",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if tin_pct < _ZERO or tin_pct > Decimal("25"):
        raise MortgageError(
            "El TIN debe estar entre 0 % y 25 %.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if tin_pct == _ZERO:
        return round_eur(capital_eur / Decimal(months))

    with localcontext() as ctx:
        ctx.prec = 50
        r = tin_pct / _TWELVE_HUNDRED
        factor = (_ONE + r) ** months
        payment = capital_eur * r * factor / (factor - _ONE)
    return round_eur(payment)


def simulate_french_schedule(
    capital_eur: Decimal,
    tin_pct: Decimal,
    months: int,
    *,
    fixed_payment: Decimal | None = None,
) -> tuple[Decimal, int, Decimal, list[Decimal]]:
    """Simula mes a mes una hipoteca francesa hasta saldo 0,00 EUR.

    Devuelve `(cuota_mensual, meses_reales, intereses_totales, intereses_por_anio)`.
    """
    payment = (
        round_eur(fixed_payment)
        if fixed_payment is not None
        else compute_french_payment(capital_eur, tin_pct, months)
    )
    if payment <= _ZERO:
        raise MortgageError(
            "La cuota mensual fija debe ser mayor que 0 EUR.",
            code="INVALID_MORTGAGE_PARAMS",
        )

    balance = round_eur(capital_eur)
    monthly_rate = tin_pct / _TWELVE_HUNDRED
    total_interest = _ZERO
    yearly_interest: list[Decimal] = []
    year_acc = _ZERO
    month = 0
    max_months = max(months * 2, _MAX_SCHEDULE_MONTHS)

    while balance > _ZERO and month < max_months:
        month += 1
        interest = round_eur(balance * monthly_rate)
        if month == 1 and fixed_payment is not None and payment <= interest:
            raise MortgageError(
                "La cuota fija no cubre los intereses mensuales iniciales.",
                code="INVALID_MORTGAGE_PARAMS",
            )
        if fixed_payment is None and month == months:
            principal = balance
        else:
            principal = payment - interest
            if principal >= balance:
                principal = balance
        balance = round_eur(balance - principal)
        total_interest += interest
        year_acc += interest
        if month % 12 == 0:
            yearly_interest.append(round_eur(year_acc))
            year_acc = _ZERO

    if year_acc > _ZERO or not yearly_interest:
        yearly_interest.append(round_eur(year_acc))

    return payment, month, round_eur(total_interest), yearly_interest


def _build_monthly_cashflows(
    capital_eur: Decimal,
    tin_pct: Decimal,
    months: int,
    *,
    monthly_extra_eur: Decimal = _ZERO,
) -> list[Decimal]:
    payment, actual_months, _, _ = simulate_french_schedule(capital_eur, tin_pct, months)
    balance = round_eur(capital_eur)
    monthly_rate = tin_pct / _TWELVE_HUNDRED
    flows: list[Decimal] = []
    for idx in range(actual_months):
        interest = round_eur(balance * monthly_rate)
        principal = balance if idx == actual_months - 1 else min(balance, payment - interest)
        balance = round_eur(balance - principal)
        flows.append(round_eur(principal + interest + monthly_extra_eur))
    return flows


def compute_orientative_tae(
    capital_eur: Decimal,
    monthly_cashflows: Sequence[Decimal],
) -> Decimal:
    """Estima la TAE orientativa por bisección en Decimal resolviendo VAN(TAE) = capital."""
    if capital_eur <= _ZERO or not monthly_cashflows:
        return Decimal("0.00")

    def _npv(annual_rate: Decimal) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 40
            if annual_rate <= _ZERO:
                return sum(monthly_cashflows, _ZERO)
            # (1 + TAE)^(1/12) - 1
            monthly_eff = ((_ONE + annual_rate).ln() / _TWELVE).exp() - _ONE
            discount = _ONE
            pv = _ZERO
            step = _ONE + monthly_eff
            for cf in monthly_cashflows:
                discount *= step
                pv += cf / discount
            return pv

    if _npv(_ZERO) <= capital_eur:
        return Decimal("0.00")

    low = _ZERO
    high = Decimal("0.30")
    while _npv(high) > capital_eur and high < Decimal("2.00"):
        high *= Decimal("2")

    with localcontext() as ctx:
        ctx.prec = 40
        for _ in range(45):
            mid = (low + high) / Decimal("2")
            if _npv(mid) > capital_eur:
                low = mid
            else:
                high = mid
    return _quant_pct(((low + high) / Decimal("2")) * _HUNDRED)


def compute_savings_irpf_tax(gross_gain_eur: Decimal) -> tuple[Decimal, Decimal]:
    """Calcula `(cuota_irpf_eur, tipo_medio_pct)` para la base imponible del ahorro (España)."""
    if gross_gain_eur <= _ZERO:
        return Decimal("0.00"), Decimal("0.00")
    tax = _ZERO
    prev_cap = _ZERO
    remaining = gross_gain_eur
    for cap, rate in _SAVINGS_IRPF_BRACKETS:
        if remaining <= _ZERO:
            break
        band_width = cap - prev_cap
        taxable = min(remaining, band_width)
        tax += taxable * rate
        remaining -= taxable
        prev_cap = cap
    if remaining > _ZERO:
        tax += remaining * _SAVINGS_IRPF_TOP_RATE
    tax_rounded = round_eur(tax)
    eff_pct = _quant_pct((tax_rounded / gross_gain_eur) * _HUNDRED)
    return tax_rounded, eff_pct


def legal_prepayment_fee_cap_pct(
    tipo_hipoteca: MortgageModality,
    anios_transcurridos: int,
) -> Decimal:
    """Devuelve el tope legal de comisión por amortización anticipada (Ley 5/2019, Art. 23)."""
    if tipo_hipoteca == "fija":
        return Decimal("2.00") if anios_transcurridos <= 10 else Decimal("1.50")
    # Variable: supuesto estándar 5 años (0,15 %); alternativa pactable en contrato 3 años (0,25 %)
    return Decimal("0.15") if anios_transcurridos <= 5 else Decimal("0.00")


def legal_switch_fee_cap_pct(
    current_modality: MortgageModality,
    new_modality: NewMortgageModality,
    anios_transcurridos: int,
) -> Decimal:
    """Devuelve el tope legal por subrogación/novación (Ley 5/2019, Art. 23.6)."""
    if current_modality == "variable" and new_modality in {"fija", "mixta"}:
        return Decimal("0.05") if anios_transcurridos <= 3 else Decimal("0.00")
    return legal_prepayment_fee_cap_pct(current_modality, anios_transcurridos)


def parse_bonus_product_spec(raw: str) -> BonusProductInput:
    """Parsea `'nombre:coste_banco:coste_mercado:dto_tin'` o `'nombre:coste_banco:dto_tin'`."""
    parts = [p.strip() for p in raw.split(":")]
    if len(parts) not in {3, 4}:
        raise MortgageError(
            f"Formato inválido para --producto {raw!r}.",
            code="INVALID_PRODUCT_SPEC",
            hint="Usa 'nombre:coste_banco:coste_mercado:dto_tin' (ej. 'vida:420:180:0.40').",
        )
    try:
        if len(parts) == 4:
            name, bank_raw, ext_raw, disc_raw = parts
            bank_cost = Decimal(bank_raw.replace(",", "."))
            ext_cost = Decimal(ext_raw.replace(",", "."))
            tin_disc = Decimal(disc_raw.replace(",", "."))
        else:
            name, bank_raw, disc_raw = parts
            bank_cost = Decimal(bank_raw.replace(",", "."))
            ext_cost = Decimal("0.00")
            tin_disc = Decimal(disc_raw.replace(",", "."))
    except InvalidOperation as exc:
        raise MortgageError(
            f"Valores numéricos inválidos en --producto {raw!r}.",
            code="INVALID_PRODUCT_SPEC",
            hint="Ejemplo: --producto 'hogar:350:220:0.20'.",
        ) from exc

    if not name:
        raise MortgageError(
            "El nombre del producto vinculado no puede estar vacío.",
            code="INVALID_PRODUCT_SPEC",
        )
    try:
        return BonusProductInput(
            name=name,
            bank_annual_cost_eur=bank_cost,
            external_annual_cost_eur=ext_cost,
            tin_discount_pct=tin_disc,
        )
    except ValueError as exc:
        raise MortgageError(str(exc), code="INVALID_PRODUCT_SPEC") from exc


def analyze_mortgage_bonuses(
    *,
    capital_eur: Decimal,
    plazo_meses: int,
    base_tin_unbonused_pct: Decimal,
    products: Sequence[BonusProductInput],
    current_status: Literal["bonificada", "sin_bonificar"] = "bonificada",
    data_freshness: datetime | None = None,
    source: str = "local:decimal_engine",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> MortgageBonusAnalysisResult:
    """Evalúa todos los subconjuntos `2^k` de productos vinculados y halla el óptimo global."""
    if not products:
        raise MortgageError(
            "Debes indicar al menos un producto vinculado (--producto) para bonificaciones.",
            code="MISSING_BONUS_PRODUCTS",
            hint="Ejemplo: --producto 'vida:420:180:0.40' --producto 'hogar:350:220:0.20'.",
        )
    if len(products) > _MAX_BONUS_PRODUCTS:
        raise MortgageError(
            f"Se admiten como máximo {_MAX_BONUS_PRODUCTS} productos vinculados por análisis.",
            code="TOO_MANY_PRODUCTS",
        )

    # Validar parámetros de la hipoteca base
    _, base_months, base_interest, base_yearly = simulate_french_schedule(
        capital_eur, base_tin_unbonused_pct, plazo_meses
    )
    years = Decimal(base_months) / _TWELVE

    def _subset_metrics(
        indices: tuple[int, ...],
    ) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
        disc_sum = sum((products[i].tin_discount_pct for i in indices), _ZERO)
        tin_s = max(_ZERO, base_tin_unbonused_pct - disc_sum)
        pmt_s, months_s, interest_s, _ = simulate_french_schedule(capital_eur, tin_s, plazo_meses)
        annual_bank_cost = sum((products[i].bank_annual_cost_eur for i in indices), _ZERO)
        annual_overcost = sum(
            (
                products[i].bank_annual_cost_eur - products[i].external_annual_cost_eur
                for i in indices
            ),
            _ZERO,
        )
        life_overcost = round_eur(annual_overcost * (Decimal(months_s) / _TWELVE))
        life_total = round_eur(interest_s + life_overcost)
        annual_total = round_eur(pmt_s * _TWELVE + annual_overcost)
        return tin_s, pmt_s, annual_bank_cost, annual_total, life_total

    all_idx = tuple(range(len(products)))
    no_idx: tuple[int, ...] = ()

    tin_all, pmt_all, bank_all, annual_all, life_all = _subset_metrics(all_idx)
    tin_none, pmt_none, bank_none, annual_none, life_none = _subset_metrics(no_idx)

    best_subset: tuple[int, ...] = no_idx
    best_metrics = (tin_none, pmt_none, bank_none, annual_none, life_none)

    total_masks = 1 << len(products)
    for mask in range(1, total_masks):
        subset = tuple(i for i in range(len(products)) if mask & (1 << i))
        metrics = _subset_metrics(subset)
        if (metrics[4], -len(subset)) < (best_metrics[4], -len(best_subset)):
            best_subset = subset
            best_metrics = metrics

    tin_opt, pmt_opt, bank_opt, annual_opt, life_opt = best_metrics
    best_idx_set = set(best_subset)

    evaluations: list[BonusProductEvaluation] = []
    for i, prod in enumerate(products):
        overcost = round_eur(prod.bank_annual_cost_eur - prod.external_annual_cost_eur)
        tin_with_p = max(_ZERO, base_tin_unbonused_pct - prod.tin_discount_pct)
        _, _, interest_with_p, yearly_with_p = simulate_french_schedule(
            capital_eur, tin_with_p, plazo_meses
        )
        y1_saved = round_eur(base_yearly[0] - yearly_with_p[0])
        y1_net = round_eur(y1_saved - overcost)
        life_saved = round_eur(base_interest - interest_with_p)
        life_net = round_eur(life_saved - overcost * years)

        switch_off_year: int | None = None
        for y_idx in range(min(len(base_yearly), len(yearly_with_p))):
            y_saved = base_yearly[y_idx] - yearly_with_p[y_idx]
            if overcost > y_saved:
                switch_off_year = y_idx + 1
                break

        verdict: Literal["COMPENSA", "NO_COMPENSA", "NEUTRO"]
        if life_net > Decimal("1.00"):
            verdict = "COMPENSA"
        elif life_net < Decimal("-1.00"):
            verdict = "NO_COMPENSA"
        else:
            verdict = "NEUTRO"

        evaluations.append(
            BonusProductEvaluation(
                name=prod.name,
                bank_annual_cost_eur=round_eur(prod.bank_annual_cost_eur),
                external_annual_cost_eur=round_eur(prod.external_annual_cost_eur),
                annual_overcost_eur=overcost,
                tin_discount_pct=_quant_pct(prod.tin_discount_pct),
                year1_interest_saved_eur=y1_saved,
                year1_net_benefit_eur=y1_net,
                lifetime_interest_saved_eur=life_saved,
                lifetime_net_benefit_eur=life_net,
                switch_off_after_year=switch_off_year,
                verdict=verdict,
                recommended_keep=i in best_idx_set,
            )
        )

    if current_status == "bonificada":
        tin_curr, pmt_curr, bank_curr, annual_curr, life_curr = (
            tin_all,
            pmt_all,
            bank_all,
            annual_all,
            life_all,
        )
    else:
        tin_curr, pmt_curr, bank_curr, annual_curr, life_curr = (
            tin_none,
            pmt_none,
            bank_none,
            annual_none,
            life_none,
        )

    tae_curr = compute_orientative_tae(
        capital_eur,
        _build_monthly_cashflows(
            capital_eur, tin_curr, plazo_meses, monthly_extra_eur=bank_curr / _TWELVE
        ),
    )
    tae_opt = compute_orientative_tae(
        capital_eur,
        _build_monthly_cashflows(
            capital_eur, tin_opt, plazo_meses, monthly_extra_eur=bank_opt / _TWELVE
        ),
    )

    life_savings = max(Decimal("0.00"), round_eur(life_curr - life_opt))
    annual_savings = max(Decimal("0.00"), round_eur(annual_curr - annual_opt))

    keep_names = [products[i].name for i in best_subset]
    drop_names = [products[i].name for i in range(len(products)) if i not in best_idx_set]
    if keep_names and drop_names:
        rec = (
            f"Mantén únicamente {', '.join(keep_names)} y prescinde de {', '.join(drop_names)} "
            f"(ahorro total estimado: {life_savings:.2f} EUR, {annual_savings:.2f} EUR/año)."
        )
    elif drop_names:
        rec = (
            f"Ninguna bonificación compensa sobre el coste de mercado; "
            f"elimina {', '.join(drop_names)} "
            f"(ahorro total estimado: {life_savings:.2f} EUR, {annual_savings:.2f} EUR/año)."
        )
    else:
        rec = (
            f"Mantén todas las bonificaciones analizadas ({', '.join(keep_names)}): "
            f"ahorro frente a no bonificar de {round_eur(life_none - life_opt):.2f} EUR totales."
        )

    warnings = list(extra_warnings)
    if sum((p.tin_discount_pct for p in products), _ZERO) > base_tin_unbonused_pct:
        warnings.append("La suma de bonificaciones supera el TIN base; el TIN se acotó a 0,00 %.")
    for ev in evaluations:
        if (
            ev.recommended_keep
            and ev.switch_off_after_year is not None
            and ev.switch_off_after_year > 1
        ):
            warnings.append(
                f"El producto '{ev.name}' compensa al principio, pero deja de compensar "
                f"aproximadamente a partir del año {ev.switch_off_after_year}."
            )

    assumptions = [
        "Evaluación global exacta sobre todos los subconjuntos (2^k) de productos vinculados.",
        "Coste neto anual de cada producto = coste banco - coste equivalente fuera del banco.",
        "TAE orientativa calculada por bisección sobre flujos mensuales incluyendo coste bancario.",
        *extra_assumptions,
    ]

    return MortgageBonusAnalysisResult(
        capital_eur=round_eur(capital_eur),
        plazo_meses=plazo_meses,
        base_tin_unbonused_pct=_quant_pct(base_tin_unbonused_pct),
        current_status=current_status,
        tin_current_pct=_quant_pct(tin_curr),
        tin_optimal_pct=_quant_pct(tin_opt),
        tae_current_pct=tae_curr,
        tae_optimal_pct=tae_opt,
        monthly_payment_current_eur=pmt_curr,
        monthly_payment_optimal_eur=pmt_opt,
        annual_total_cost_all_bonuses_eur=annual_all,
        annual_total_cost_no_bonuses_eur=annual_none,
        annual_total_cost_optimal_eur=annual_opt,
        lifetime_total_cost_all_bonuses_eur=life_all,
        lifetime_total_cost_no_bonuses_eur=life_none,
        lifetime_total_cost_optimal_eur=life_opt,
        estimated_annual_savings_eur=annual_savings,
        total_lifetime_savings_eur=life_savings,
        recommended_products=keep_names,
        drop_products=drop_names,
        products=evaluations,
        recommendation=rec,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


def simulate_mortgage_prepayment(
    *,
    capital_pendiente_eur: Decimal,
    tin_pct: Decimal,
    plazo_meses: int,
    importe_amortizar_eur: Decimal,
    tipo_hipoteca: MortgageModality = "variable",
    anios_transcurridos: int = 1,
    comision_pct: Decimal | None = None,
    rendimiento_alternativo_pct: Decimal | None = None,
    data_freshness: datetime | None = None,
    source: str = "local:decimal_engine",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> MortgagePrepaymentResult:
    """Compara amortización parcial (reducir cuota vs plazo) + alternativa tras IRPF ahorro."""
    if importe_amortizar_eur <= _ZERO or importe_amortizar_eur > capital_pendiente_eur:
        raise MortgageError(
            "El importe a amortizar debe ser > 0 y <= capital pendiente.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if anios_transcurridos < 0:
        raise MortgageError(
            "Los años transcurridos no pueden ser negativos.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if comision_pct is not None and (comision_pct < _ZERO or comision_pct > Decimal("10")):
        raise MortgageError(
            "La comisión debe estar entre 0 % y 10 %.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if rendimiento_alternativo_pct is not None and (
        rendimiento_alternativo_pct < _ZERO or rendimiento_alternativo_pct > Decimal("30")
    ):
        raise MortgageError(
            "La rentabilidad alternativa debe estar entre 0 % y 30 %.",
            code="INVALID_MORTGAGE_PARAMS",
        )

    curr_pmt, curr_months, curr_interest, _ = simulate_french_schedule(
        capital_pendiente_eur, tin_pct, plazo_meses
    )
    cap_pct = legal_prepayment_fee_cap_pct(tipo_hipoteca, anios_transcurridos)
    applied_fee_pct = _quant_pct(comision_pct if comision_pct is not None else cap_pct)
    fee_eur = round_eur(importe_amortizar_eur * applied_fee_pct / _HUNDRED)
    new_capital = round_eur(capital_pendiente_eur - importe_amortizar_eur)
    warnings = list(extra_warnings)

    if comision_pct is not None and applied_fee_pct > cap_pct:
        warnings.append(
            f"La comisión indicada ({applied_fee_pct:.2f} %) supera el tope legal estándar "
            f"de la Ley 5/2019 (LCCI Art. 23: {cap_pct:.2f} % para hipoteca {tipo_hipoteca} "
            f"con {anios_transcurridos} año(s)); verifica si existe pacto distinto o pérdida "
            "financiera acreditada."
        )

    years = max(Decimal("0.0833"), Decimal(curr_months) / _TWELVE)
    if new_capital == _ZERO:
        reduce_payment = PrepaymentStrategySummary(
            strategy="cuota",
            new_monthly_payment_eur=Decimal("0.00"),
            monthly_relief_eur=curr_pmt,
            new_remaining_months=0,
            months_saved=curr_months,
            total_interest_before_eur=curr_interest,
            total_interest_after_eur=Decimal("0.00"),
            gross_interest_saved_eur=curr_interest,
            fee_eur=fee_eur,
            net_savings_eur=round_eur(curr_interest - fee_eur),
            annualized_savings_eur=round_eur((curr_interest - fee_eur) / years),
        )
        reduce_term = reduce_payment.model_copy(update={"strategy": "plazo"})
    else:
        cuota_pmt, cuota_months, cuota_interest, _ = simulate_french_schedule(
            new_capital, tin_pct, curr_months
        )
        cuota_gross = round_eur(curr_interest - cuota_interest)
        cuota_net = round_eur(cuota_gross - fee_eur)
        reduce_payment = PrepaymentStrategySummary(
            strategy="cuota",
            new_monthly_payment_eur=cuota_pmt,
            monthly_relief_eur=round_eur(curr_pmt - cuota_pmt),
            new_remaining_months=cuota_months,
            months_saved=max(0, curr_months - cuota_months),
            total_interest_before_eur=curr_interest,
            total_interest_after_eur=cuota_interest,
            gross_interest_saved_eur=cuota_gross,
            fee_eur=fee_eur,
            net_savings_eur=cuota_net,
            annualized_savings_eur=round_eur(cuota_net / years),
        )

        # Reducir plazo manteniendo la cuota actual
        first_int = round_eur(new_capital * (tin_pct / _TWELVE_HUNDRED))
        fixed_target = curr_pmt if curr_pmt > first_int else None
        plazo_pmt, plazo_months, plazo_interest, _ = simulate_french_schedule(
            new_capital, tin_pct, curr_months, fixed_payment=fixed_target
        )
        plazo_gross = round_eur(curr_interest - plazo_interest)
        plazo_net = round_eur(plazo_gross - fee_eur)
        reduce_term = PrepaymentStrategySummary(
            strategy="plazo",
            new_monthly_payment_eur=plazo_pmt,
            monthly_relief_eur=round_eur(curr_pmt - plazo_pmt),
            new_remaining_months=plazo_months,
            months_saved=max(0, curr_months - plazo_months),
            total_interest_before_eur=curr_interest,
            total_interest_after_eur=plazo_interest,
            gross_interest_saved_eur=plazo_gross,
            fee_eur=fee_eur,
            net_savings_eur=plazo_net,
            annualized_savings_eur=round_eur(plazo_net / years),
        )

    extra_term_savings = round_eur(reduce_term.net_savings_eur - reduce_payment.net_savings_eur)
    alt_comp: AlternativeInvestmentComparison | None = None
    recommended_action: Literal["AMORTIZAR_PLAZO", "AMORTIZAR_CUOTA", "INVERTIR_ALTERNATIVA"] = (
        "AMORTIZAR_PLAZO"
        if reduce_term.net_savings_eur >= reduce_payment.net_savings_eur
        else "AMORTIZAR_CUOTA"
    )

    if rendimiento_alternativo_pct is not None:
        y1_gross = round_eur(importe_amortizar_eur * rendimiento_alternativo_pct / _HUNDRED)
        y1_tax, eff_irpf_pct = compute_savings_irpf_tax(y1_gross)
        y1_net = round_eur(y1_gross - y1_tax)
        net_yield_pct = _quant_pct(rendimiento_alternativo_pct * (_ONE - eff_irpf_pct / _HUNDRED))
        with localcontext() as ctx:
            ctx.prec = 40
            gross_factor = (
                (_ONE + rendimiento_alternativo_pct / _HUNDRED).ln()
                * (Decimal(curr_months) / _TWELVE)
            ).exp() - _ONE
            horizon_gross = round_eur(importe_amortizar_eur * gross_factor)
        horizon_tax, _ = compute_savings_irpf_tax(horizon_gross)
        horizon_net = round_eur(horizon_gross - horizon_tax)
        prefer_inv = horizon_net > reduce_term.net_savings_eur and net_yield_pct > tin_pct
        if prefer_inv:
            recommended_action = "INVERTIR_ALTERNATIVA"
            alt_summary = (
                f"Invertir al {rendimiento_alternativo_pct:.2f} % bruto "
                f"({net_yield_pct:.2f} % neto tras IRPF ahorro {eff_irpf_pct:.2f} %) "
                f"genera {horizon_net:.2f} EUR netos frente a "
                f"{reduce_term.net_savings_eur:.2f} EUR ahorrados amortizando plazo."
            )
        else:
            alt_summary = (
                f"Amortizar plazo supera a invertir al {rendimiento_alternativo_pct:.2f} % bruto "
                f"({net_yield_pct:.2f} % neto tras IRPF ahorro): ahorro seguro de "
                f"{reduce_term.net_savings_eur:.2f} EUR vs {horizon_net:.2f} EUR netos estimados."
            )
        alt_comp = AlternativeInvestmentComparison(
            gross_yield_pct=_quant_pct(rendimiento_alternativo_pct),
            effective_irpf_pct=eff_irpf_pct,
            net_yield_pct=net_yield_pct,
            year1_net_return_eur=y1_net,
            horizon_net_return_eur=horizon_net,
            prefer_investment=prefer_inv,
            summary=alt_summary,
        )

    if recommended_action == "INVERTIR_ALTERNATIVA" and alt_comp is not None:
        rec = alt_comp.summary
        est_annual = max(Decimal("0.00"), round_eur(alt_comp.horizon_net_return_eur / years))
    elif recommended_action == "AMORTIZAR_PLAZO":
        rec = (
            f"Reducir plazo ahorra {reduce_term.net_savings_eur:.2f} EUR netos "
            f"({reduce_term.months_saved} meses menos) — {extra_term_savings:+.2f} EUR extra "
            "frente a reducir cuota."
        )
        est_annual = max(Decimal("0.00"), reduce_term.annualized_savings_eur)
    else:
        rec = (
            f"Reducir cuota libera {reduce_payment.monthly_relief_eur:.2f} EUR/mes "
            f"con ahorro neto total de {reduce_payment.net_savings_eur:.2f} EUR."
        )
        est_annual = max(Decimal("0.00"), reduce_payment.annualized_savings_eur)

    assumptions = [
        (
            "Topes legales Ley 5/2019 (LCCI Art. 23): fija 2,00 % (<=10 años) / 1,50 % (>10 años); "
            "variable 0,15 % (<=5 años, alternativa pactable 0,25 % a 3 años) / 0,00 % (>5 años)."
        ),
        "IRPF del ahorro aplicado por tramos oficiales en España: 19/21/23/27/30 %.",
        *extra_assumptions,
    ]

    return MortgagePrepaymentResult(
        capital_pendiente_eur=round_eur(capital_pendiente_eur),
        tin_pct=_quant_pct(tin_pct),
        plazo_meses=curr_months,
        importe_amortizar_eur=round_eur(importe_amortizar_eur),
        tipo_hipoteca=tipo_hipoteca,
        anios_transcurridos=anios_transcurridos,
        applied_fee_pct=applied_fee_pct,
        legal_fee_cap_pct=cap_pct,
        fee_eur=fee_eur,
        current_monthly_payment_eur=curr_pmt,
        reduce_payment=reduce_payment,
        reduce_term=reduce_term,
        term_vs_payment_extra_savings_eur=extra_term_savings,
        alternative_investment=alt_comp,
        recommended_action=recommended_action,
        estimated_annual_savings_eur=est_annual,
        recommendation=rec,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


def _simulate_piecewise_loan_cashflows(
    *,
    capital_eur: Decimal,
    total_months: int,
    initial_tin_pct: Decimal,
    switch_month: int | None = None,
    post_switch_tin_pct: Decimal | None = None,
) -> tuple[Decimal, Decimal | None, list[Decimal], Decimal]:
    """Simula préstamo fijo, variable o mixto devolviendo cuotas, flujos e interés total."""
    balance = round_eur(capital_eur)
    init_pmt = compute_french_payment(balance, initial_tin_pct, total_months)
    post_pmt: Decimal | None = None
    active_pmt = init_pmt
    active_rate = initial_tin_pct / _TWELVE_HUNDRED
    flows: list[Decimal] = []
    total_interest = _ZERO

    for month in range(1, total_months + 1):
        if (
            switch_month is not None
            and post_switch_tin_pct is not None
            and month == switch_month + 1
            and balance > _ZERO
        ):
            rem = total_months - month + 1
            active_pmt = compute_french_payment(balance, post_switch_tin_pct, rem)
            post_pmt = active_pmt
            active_rate = post_switch_tin_pct / _TWELVE_HUNDRED
        if balance <= _ZERO:
            flows.append(Decimal("0.00"))
            continue
        interest = round_eur(balance * active_rate)
        principal = min(balance, active_pmt - interest)
        if month == total_months:
            principal = balance
        balance = round_eur(balance - principal)
        total_interest += interest
        flows.append(round_eur(principal + interest))

    return init_pmt, post_pmt, flows, round_eur(total_interest)


def compare_mortgage_switch(
    *,
    capital_pendiente_eur: Decimal,
    plazo_meses: int,
    current_modality: MortgageModality,
    current_tin_pct: Decimal | None = None,
    current_spread_pct: Decimal | None = None,
    new_modality: NewMortgageModality,
    new_tin_pct: Decimal,
    new_fixed_years: int = 0,
    new_post_fixed_spread_pct: Decimal | None = None,
    euribor: EuriborSnapshot | None = None,
    anios_transcurridos: int = 1,
    appraisal_cost_eur: Decimal = Decimal("350.00"),
    switch_fee_pct: Decimal | None = None,
    other_costs_eur: Decimal = Decimal("0.00"),
    data_freshness: datetime | None = None,
    source: str = "local:decimal_engine",
    degraded_mode: bool = False,
    extra_assumptions: Sequence[str] = (),
    extra_warnings: Sequence[str] = (),
) -> MortgageSwitchResult:
    """Evalúa subrogación o novación (variable/fija -> fija/mixta/variable) con sensibilidad."""
    if capital_pendiente_eur <= _ZERO:
        raise MortgageError(
            "El capital pendiente debe ser mayor que 0 EUR.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if plazo_meses <= 0 or plazo_meses > 600:
        raise MortgageError(
            "El plazo restante debe estar entre 1 y 600 meses.",
            code="INVALID_MORTGAGE_PARAMS",
        )
    if new_modality == "mixta":
        if new_fixed_years <= 0 or new_fixed_years * 12 >= plazo_meses:
            raise MortgageError(
                "En hipoteca mixta, --anios-fijos debe ser > 0 e inferior al plazo total.",
                code="INVALID_MORTGAGE_PARAMS",
            )
        if new_post_fixed_spread_pct is None or new_post_fixed_spread_pct < _ZERO:
            raise MortgageError(
                "En hipoteca mixta debes indicar --nuevo-diferencial (>= 0).",
                code="INVALID_MORTGAGE_PARAMS",
            )
    if new_modality == "variable" and new_post_fixed_spread_pct is None and euribor is None:
        raise MortgageError(
            "En cambio a hipoteca variable indica --nuevo-diferencial y referencia Euríbor.",
            code="INVALID_MORTGAGE_PARAMS",
        )

    eff_euribor = euribor.rate_pct if euribor is not None else None
    if current_modality == "variable":
        if current_spread_pct is not None and eff_euribor is not None:
            resolved_curr_tin = current_spread_pct + eff_euribor
        elif current_tin_pct is not None:
            resolved_curr_tin = current_tin_pct
        else:
            raise MortgageError(
                "Para hipoteca actual variable indica --diferencial-actual o --tin-actual.",
                code="INVALID_MORTGAGE_PARAMS",
            )
    else:
        if current_tin_pct is None:
            raise MortgageError(
                "Para hipoteca actual fija indica --tin-actual.",
                code="INVALID_MORTGAGE_PARAMS",
            )
        resolved_curr_tin = current_tin_pct

    resolved_curr_spread = current_spread_pct
    if current_modality == "variable" and resolved_curr_spread is None and eff_euribor is not None:
        resolved_curr_spread = max(_ZERO, resolved_curr_tin - eff_euribor)

    cap_pct = legal_switch_fee_cap_pct(current_modality, new_modality, anios_transcurridos)
    eff_fee_pct = _quant_pct(switch_fee_pct if switch_fee_pct is not None else cap_pct)
    switch_fee_eur = round_eur(capital_pendiente_eur * eff_fee_pct / _HUNDRED)
    total_switch_costs = round_eur(appraisal_cost_eur + switch_fee_eur + other_costs_eur)

    warnings = list(extra_warnings)
    if switch_fee_pct is not None and eff_fee_pct > cap_pct:
        warnings.append(
            f"La comisión de cambio ({eff_fee_pct:.2f} %) supera el tope legal de referencia "
            f"de la Ley 5/2019 ({cap_pct:.2f} % para {current_modality}->{new_modality} "
            f"con {anios_transcurridos} año(s))."
        )

    curr_pmt, _, curr_flows, curr_interest = _simulate_piecewise_loan_cashflows(
        capital_eur=capital_pendiente_eur,
        total_months=plazo_meses,
        initial_tin_pct=resolved_curr_tin,
    )

    switch_month = new_fixed_years * 12 if new_modality == "mixta" else None
    post_tin: Decimal | None = None
    if new_modality == "mixta" and new_post_fixed_spread_pct is not None:
        base_eu = eff_euribor if eff_euribor is not None else Decimal("0.00")
        post_tin = base_eu + new_post_fixed_spread_pct
    elif (
        new_modality == "variable"
        and new_post_fixed_spread_pct is not None
        and eff_euribor is not None
    ):
        new_tin_pct = eff_euribor + new_post_fixed_spread_pct

    new_init_pmt, new_post_pmt, new_flows, new_interest = _simulate_piecewise_loan_cashflows(
        capital_eur=capital_pendiente_eur,
        total_months=plazo_meses,
        initial_tin_pct=new_tin_pct,
        switch_month=switch_month,
        post_switch_tin_pct=post_tin,
    )

    gross_savings = round_eur(curr_interest - new_interest)
    net_savings = round_eur(gross_savings - total_switch_costs)
    monthly_savings_y1 = round_eur(curr_pmt - new_init_pmt)
    est_annual_savings = max(Decimal("0.00"), round_eur(monthly_savings_y1 * _TWELVE))

    break_even_months: int | None = None
    cum = _ZERO
    for m_idx, (c_cf, n_cf) in enumerate(zip(curr_flows, new_flows, strict=True), start=1):
        cum += c_cf - n_cf
        if cum >= total_switch_costs:
            break_even_months = m_idx
            break

    sensitivity: list[EuriborSensitivityRow] = []
    uses_euribor = eff_euribor is not None and (
        current_modality == "variable" or new_modality in {"mixta", "variable"}
    )
    if uses_euribor and eff_euribor is not None:
        for delta in (Decimal("-1.0"), Decimal("0.0"), Decimal("1.0")):
            scen_eu = max(_ZERO, eff_euribor + delta)
            scen_curr_tin = (
                scen_eu + (resolved_curr_spread if resolved_curr_spread is not None else _ZERO)
                if current_modality == "variable"
                else resolved_curr_tin
            )
            sc_curr_pmt, _, _, sc_curr_int = _simulate_piecewise_loan_cashflows(
                capital_eur=capital_pendiente_eur,
                total_months=plazo_meses,
                initial_tin_pct=scen_curr_tin,
            )
            sc_new_init = (
                scen_eu
                + (new_post_fixed_spread_pct if new_post_fixed_spread_pct is not None else _ZERO)
                if new_modality == "variable"
                else new_tin_pct
            )
            sc_post_tin = (
                scen_eu
                + (new_post_fixed_spread_pct if new_post_fixed_spread_pct is not None else _ZERO)
                if new_modality == "mixta"
                else None
            )
            sc_new_pmt, _, _, sc_new_int = _simulate_piecewise_loan_cashflows(
                capital_eur=capital_pendiente_eur,
                total_months=plazo_meses,
                initial_tin_pct=sc_new_init,
                switch_month=switch_month,
                post_switch_tin_pct=sc_post_tin,
            )
            sensitivity.append(
                EuriborSensitivityRow(
                    euribor_pct=_quant_rate_3(scen_eu),
                    current_monthly_payment_eur=sc_curr_pmt,
                    new_monthly_payment_eur=sc_new_pmt,
                    net_lifetime_savings_eur=round_eur(
                        sc_curr_int - sc_new_int - total_switch_costs
                    ),
                )
            )

    verdict: Literal["COMPENSA_CAMBIAR", "NO_COMPENSA", "NEUTRO"]
    if net_savings > Decimal("100.00"):
        verdict = "COMPENSA_CAMBIAR"
        be_txt = f"{break_even_months} meses" if break_even_months is not None else "n/d"
        rec = (
            f"Compensa cambiar a {new_modality} ({new_tin_pct:.2f} % TIN inicial): "
            f"ahorro neto estimado de {net_savings:.2f} EUR y amortización de costes en {be_txt}."
        )
    elif net_savings < Decimal("-100.00"):
        verdict = "NO_COMPENSA"
        rec = (
            f"No compensa cambiar con los datos actuales: coste neto estimado de "
            f"{net_savings:.2f} EUR incluyendo {total_switch_costs:.2f} EUR de gastos."
        )
    else:
        verdict = "NEUTRO"
        rec = (
            f"Resultado prácticamente neutro ({net_savings:+.2f} EUR netos tras "
            f"{total_switch_costs:.2f} EUR de gastos)."
        )

    assumptions = [
        (
            "Topes legales Ley 5/2019 (LCCI Art. 23.6): cambio variable->fija/mixta "
            "máx. 0,05 % (<=3 años) / 0,00 % (>3 años)."
        ),
        "Proyección constante con el Euríbor 12M de referencia más escenarios +/-1 pp.",
        *extra_assumptions,
    ]

    return MortgageSwitchResult(
        capital_pendiente_eur=round_eur(capital_pendiente_eur),
        plazo_meses=plazo_meses,
        current_modality=current_modality,
        current_tin_pct=(
            _quant_rate_3(resolved_curr_tin)
            if current_modality == "variable" and euribor is not None
            else _quant_pct(resolved_curr_tin)
        ),
        current_spread_pct=_quant_pct(resolved_curr_spread)
        if resolved_curr_spread is not None
        else None,
        new_modality=new_modality,
        new_initial_tin_pct=_quant_pct(new_tin_pct),
        new_fixed_years=new_fixed_years,
        new_post_fixed_spread_pct=(
            _quant_pct(new_post_fixed_spread_pct) if new_post_fixed_spread_pct is not None else None
        ),
        euribor=euribor,
        current_monthly_payment_eur=curr_pmt,
        new_initial_monthly_payment_eur=new_init_pmt,
        new_post_fixed_monthly_payment_eur=new_post_pmt,
        monthly_savings_year1_eur=monthly_savings_y1,
        estimated_annual_savings_eur=est_annual_savings,
        current_total_interest_eur=curr_interest,
        new_total_interest_eur=new_interest,
        gross_interest_savings_eur=gross_savings,
        appraisal_cost_eur=round_eur(appraisal_cost_eur),
        switch_fee_eur=switch_fee_eur,
        other_costs_eur=round_eur(other_costs_eur),
        total_switch_costs_eur=total_switch_costs,
        legal_switch_fee_cap_pct=cap_pct,
        net_lifetime_savings_eur=net_savings,
        break_even_months=break_even_months,
        verdict=verdict,
        recommendation=rec,
        sensitivity=sensitivity,
        data_freshness=data_freshness,
        source=source,
        degraded_mode=degraded_mode,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )


__all__ = [
    "analyze_mortgage_bonuses",
    "compare_mortgage_switch",
    "compute_french_payment",
    "compute_orientative_tae",
    "compute_savings_irpf_tax",
    "legal_prepayment_fee_cap_pct",
    "legal_switch_fee_cap_pct",
    "parse_bonus_product_spec",
    "simulate_french_schedule",
    "simulate_mortgage_prepayment",
]
