"""Orquestación local-first de `peseta hipoteca` (bonificaciones, amortizar, cambiar)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from peseta_cli.clients.bde import BdeEuriborClient, curated_euribor_snapshot
from peseta_core.mortgage import (
    BonusProductInput,
    EuriborSnapshot,
    MortgageBonusAnalysisResult,
    MortgageError,
    MortgageModality,
    MortgagePrepaymentResult,
    MortgageSwitchResult,
    NewMortgageModality,
    analyze_mortgage_bonuses,
    compare_mortgage_switch,
    parse_bonus_product_spec,
    simulate_mortgage_prepayment,
)
from peseta_core.privacy import assert_no_pii

if TYPE_CHECKING:
    from peseta_cli.storage.db import LocalDatabase


def _persist_recent_mortgage_analysis(
    db: LocalDatabase,
    *,
    analysis_type: str,
    estimated_annual_savings_eur: Decimal,
    source: str,
    degraded_mode: bool,
    summary_label: str,
    payload: dict[str, object],
) -> None:
    db.save_recent_analysis(
        "hipoteca",
        source=source,
        degraded_mode=degraded_mode,
        estimated_annual_savings_eur=estimated_annual_savings_eur,
        summary_label=summary_label,
        payload_json=json.dumps(
            {"analysis_type": analysis_type, **payload},
            separators=(",", ":"),
            ensure_ascii=False,
        ),
    )


def run_mortgage_bonuses(
    *,
    demo: bool = False,
    capital_eur: Decimal | None = None,
    plazo_meses: int | None = None,
    tin_sin_bonificar_pct: Decimal | None = None,
    product_specs: Sequence[str] = (),
    products: Sequence[BonusProductInput] = (),
    current_status: Literal["bonificada", "sin_bonificar"] = "bonificada",
    db: LocalDatabase | None = None,
) -> MortgageBonusAnalysisResult:
    """Ejecuta análisis exacto de bonificaciones hipotecarias (0 PII)."""
    if demo:
        eff_capital = Decimal("180000")
        eff_plazo = 300
        eff_tin = Decimal("3.60")
        eff_products: list[BonusProductInput] = [
            BonusProductInput(
                name="Nomina",
                bank_annual_cost_eur=Decimal("0"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.30"),
            ),
            BonusProductInput(
                name="Seguro Hogar",
                bank_annual_cost_eur=Decimal("360"),
                external_annual_cost_eur=Decimal("220"),
                tin_discount_pct=Decimal("0.20"),
            ),
            BonusProductInput(
                name="Seguro Vida",
                bank_annual_cost_eur=Decimal("490"),
                external_annual_cost_eur=Decimal("180"),
                tin_discount_pct=Decimal("0.30"),
            ),
            BonusProductInput(
                name="Alarma",
                bank_annual_cost_eur=Decimal("540"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.20"),
            ),
        ]
        res = analyze_mortgage_bonuses(
            capital_eur=eff_capital,
            plazo_meses=eff_plazo,
            base_tin_unbonused_pct=eff_tin,
            products=eff_products,
            current_status="bonificada",
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            source="demo_hipoteca (offline)",
            degraded_mode=False,
            extra_assumptions=["Escenario --demo hipoteca bonificaciones 100% offline."],
        )
        assert_no_pii(res.model_dump_json(), context="mortgage bonificaciones demo")
        return res

    if capital_eur is None or plazo_meses is None or tin_sin_bonificar_pct is None:
        raise MortgageError(
            "Faltan --capital, --plazo-meses o --tin-sin-bonificar.",
            code="MISSING_MORTGAGE_PARAMS",
            hint=(
                "Ejemplo: 'peseta hipoteca bonificaciones --capital 180000 --plazo-meses 300 "
                "--tin-sin-bonificar 3.6 --producto \"vida:490:180:0.30\"' o '--demo'."
            ),
        )
    parsed_products = list(products)
    for spec in product_specs:
        parsed_products.append(parse_bonus_product_spec(spec))

    res = analyze_mortgage_bonuses(
        capital_eur=capital_eur,
        plazo_meses=plazo_meses,
        base_tin_unbonused_pct=tin_sin_bonificar_pct,
        products=parsed_products,
        current_status=current_status,
        data_freshness=datetime.now(UTC),
    )
    assert_no_pii(res.model_dump_json(), context="mortgage bonificaciones output")

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    _persist_recent_mortgage_analysis(
        database,
        analysis_type="bonificaciones",
        estimated_annual_savings_eur=res.estimated_annual_savings_eur,
        source=res.source,
        degraded_mode=res.degraded_mode,
        summary_label=(
            f"Hipoteca bonificaciones ({res.capital_eur:.0f} EUR, "
            f"TIN {res.tin_current_pct:.2f}% -> {res.tin_optimal_pct:.2f}%)"
        ),
        payload={
            "capital_eur": str(res.capital_eur),
            "tin_optimal_pct": str(res.tin_optimal_pct),
            "estimated_annual_savings_eur": str(res.estimated_annual_savings_eur),
            "total_lifetime_savings_eur": str(res.total_lifetime_savings_eur),
        },
    )
    return res


def run_mortgage_prepayment(
    *,
    demo: bool = False,
    capital_pendiente_eur: Decimal | None = None,
    tin_pct: Decimal | None = None,
    diferencial_pct: Decimal | None = None,
    euribor_override_pct: Decimal | None = None,
    plazo_meses: int | None = None,
    importe_amortizar_eur: Decimal | None = None,
    tipo_hipoteca: MortgageModality = "variable",
    anios_transcurridos: int = 3,
    comision_pct: Decimal | None = None,
    rendimiento_alternativo_pct: Decimal | None = None,
    offline: bool = False,
    db: LocalDatabase | None = None,
    bde_client: BdeEuriborClient | None = None,
) -> MortgagePrepaymentResult:
    """Ejecuta simulación de amortización parcial anticipada (cuota vs plazo + IRPF)."""
    if demo:
        res = simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("150000"),
            tin_pct=Decimal("3.40"),
            plazo_meses=240,
            importe_amortizar_eur=Decimal("10000"),
            tipo_hipoteca="variable",
            anios_transcurridos=3,
            rendimiento_alternativo_pct=Decimal("3.00"),
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            source="demo_hipoteca (offline)",
            degraded_mode=False,
            extra_assumptions=["Escenario --demo hipoteca amortizar 100% offline."],
        )
        assert_no_pii(res.model_dump_json(), context="mortgage amortizar demo")
        return res

    if capital_pendiente_eur is None or plazo_meses is None or importe_amortizar_eur is None:
        raise MortgageError(
            "Faltan --capital, --plazo-meses o --importe.",
            code="MISSING_MORTGAGE_PARAMS",
            hint=(
                "Ejemplo: 'peseta hipoteca amortizar --capital 150000 --tin 3.4 "
                "--plazo-meses 240 --importe 10000' o '--diferencial 0.80' o '--demo'."
            ),
        )
    if tin_pct is None and diferencial_pct is None:
        raise MortgageError(
            "Debes indicar --tin o, para hipotecas variables, --diferencial.",
            code="MISSING_MORTGAGE_PARAMS",
            hint=(
                "Ejemplo: 'peseta hipoteca amortizar --capital 150000 --diferencial 0.80 "
                "--plazo-meses 240 --importe 10000' (usa Euríbor 12M BdE/espejo/referencia)."
            ),
        )

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    data_fresh: datetime | None = datetime.now(UTC)
    src = "local:decimal_engine"
    degraded = False
    extra_assumptions: list[str] = []
    extra_warnings: list[str] = []

    if tin_pct is not None:
        eff_tin = tin_pct
    else:
        assert diferencial_pct is not None
        if tipo_hipoteca != "variable":
            raise MortgageError(
                "--diferencial solo aplica a hipotecas variables (--tipo variable).",
                code="INVALID_MORTGAGE_PARAMS",
                hint="Usa '--tipo variable' junto con '--diferencial', o indica '--tin'.",
            )
        if euribor_override_pct is not None:
            now_dt = datetime.now(UTC)
            eur_rate = euribor_override_pct
            data_fresh = now_dt
            src = "local:decimal_engine+user_euribor"
            eff_tin = (eur_rate + diferencial_pct).quantize(Decimal("0.001"))
            extra_assumptions.append(
                f"TIN calculado: Euríbor indicado ({eur_rate:.3f} %) + diferencial "
                f"({diferencial_pct:.3f} %) = {eff_tin:.3f} %."
            )
        else:
            client = bde_client or BdeEuriborClient(db=database)
            eur_snap, data_fresh, degraded, bde_warns = client.fetch_euribor_12m(offline=offline)
            eur_rate = eur_snap.rate_pct
            src = f"local:{eur_snap.source}"
            extra_warnings.extend(bde_warns)
            eff_tin = (eur_rate + diferencial_pct).quantize(Decimal("0.001"))
            extra_assumptions.append(
                f"TIN calculado: Euríbor 12M ({eur_rate:.3f} %, {eur_snap.reference_period}, "
                f"fuente {eur_snap.source}) + diferencial ({diferencial_pct:.3f} %) = "
                f"{eff_tin:.3f} %."
            )

    res = simulate_mortgage_prepayment(
        capital_pendiente_eur=capital_pendiente_eur,
        tin_pct=eff_tin,
        plazo_meses=plazo_meses,
        importe_amortizar_eur=importe_amortizar_eur,
        tipo_hipoteca=tipo_hipoteca,
        anios_transcurridos=anios_transcurridos,
        comision_pct=comision_pct,
        rendimiento_alternativo_pct=rendimiento_alternativo_pct,
        data_freshness=data_fresh,
        source=src,
        degraded_mode=degraded,
        extra_assumptions=extra_assumptions,
        extra_warnings=extra_warnings,
    )
    assert_no_pii(res.model_dump_json(), context="mortgage amortizar output")

    _persist_recent_mortgage_analysis(
        database,
        analysis_type="amortizar",
        estimated_annual_savings_eur=res.estimated_annual_savings_eur,
        source=res.source,
        degraded_mode=res.degraded_mode,
        summary_label=(
            f"Hipoteca amortizar {res.importe_amortizar_eur:.0f} EUR "
            f"({res.recommended_action}, -{res.reduce_term.months_saved} meses)"
        ),
        payload={
            "capital_pendiente_eur": str(res.capital_pendiente_eur),
            "importe_amortizar_eur": str(res.importe_amortizar_eur),
            "recommended_action": res.recommended_action,
            "net_savings_term_eur": str(res.reduce_term.net_savings_eur),
        },
    )
    return res


def run_mortgage_switch(
    *,
    demo: bool = False,
    capital_pendiente_eur: Decimal | None = None,
    plazo_meses: int | None = None,
    current_modality: MortgageModality = "variable",
    current_tin_pct: Decimal | None = None,
    current_spread_pct: Decimal | None = None,
    new_modality: NewMortgageModality = "fija",
    new_tin_pct: Decimal | None = None,
    new_fixed_years: int = 0,
    new_post_fixed_spread_pct: Decimal | None = None,
    euribor_override_pct: Decimal | None = None,
    anios_transcurridos: int = 3,
    appraisal_cost_eur: Decimal = Decimal("350.00"),
    switch_fee_pct: Decimal | None = None,
    other_costs_eur: Decimal = Decimal("0.00"),
    offline: bool = False,
    db: LocalDatabase | None = None,
    bde_client: BdeEuriborClient | None = None,
) -> MortgageSwitchResult:
    """Ejecuta comparativa de subrogación/novación con Euríbor 12M oficial de BdE."""
    if demo:
        cur = curated_euribor_snapshot()
        res = compare_mortgage_switch(
            capital_pendiente_eur=Decimal("160000"),
            plazo_meses=264,
            current_modality="variable",
            current_spread_pct=Decimal("0.99"),
            new_modality="fija",
            new_tin_pct=Decimal("2.75"),
            euribor=cur,
            anios_transcurridos=3,
            appraisal_cost_eur=Decimal("350.00"),
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            source="demo_hipoteca (offline)",
            degraded_mode=False,
            extra_assumptions=["Escenario --demo hipoteca cambiar 100% offline."],
        )
        assert_no_pii(res.model_dump_json(), context="mortgage cambiar demo")
        return res

    if capital_pendiente_eur is None or plazo_meses is None or new_tin_pct is None:
        raise MortgageError(
            "Faltan --capital, --plazo-meses o --nuevo-tin.",
            code="MISSING_MORTGAGE_PARAMS",
            hint=(
                "Ejemplo: 'peseta hipoteca cambiar --capital 160000 --plazo-meses 264 "
                "--diferencial-actual 0.99 --nueva-modalidad fija --nuevo-tin 2.75' o '--demo'."
            ),
        )

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    needs_euribor = current_modality == "variable" or new_modality in {"mixta", "variable"}
    euribor_snap: EuriborSnapshot | None = None
    data_fresh: datetime | None = datetime.now(UTC)
    src = "local:decimal_engine"
    degraded = False
    warnings: list[str] = []

    if euribor_override_pct is not None:
        now_dt = datetime.now(UTC)
        euribor_snap = EuriborSnapshot(
            rate_pct=euribor_override_pct,
            reference_period="override",
            source="user_override",
            verified_at=now_dt.date(),
            source_url="",
        )
        src = "local:decimal_engine+user_euribor"
        data_fresh = now_dt
    elif needs_euribor:
        client = bde_client or BdeEuriborClient(db=database)
        euribor_snap, data_fresh, degraded, bde_warns = client.fetch_euribor_12m(offline=offline)
        src = f"local:{euribor_snap.source}"
        warnings.extend(bde_warns)

    res = compare_mortgage_switch(
        capital_pendiente_eur=capital_pendiente_eur,
        plazo_meses=plazo_meses,
        current_modality=current_modality,
        current_tin_pct=current_tin_pct,
        current_spread_pct=current_spread_pct,
        new_modality=new_modality,
        new_tin_pct=new_tin_pct,
        new_fixed_years=new_fixed_years,
        new_post_fixed_spread_pct=new_post_fixed_spread_pct,
        euribor=euribor_snap,
        anios_transcurridos=anios_transcurridos,
        appraisal_cost_eur=appraisal_cost_eur,
        switch_fee_pct=switch_fee_pct,
        other_costs_eur=other_costs_eur,
        data_freshness=data_fresh,
        source=src,
        degraded_mode=degraded,
        extra_warnings=warnings,
    )
    assert_no_pii(res.model_dump_json(), context="mortgage cambiar output")

    _persist_recent_mortgage_analysis(
        database,
        analysis_type="cambiar",
        estimated_annual_savings_eur=res.estimated_annual_savings_eur,
        source=res.source,
        degraded_mode=res.degraded_mode,
        summary_label=(
            f"Hipoteca cambiar {res.current_modality}->{res.new_modality} "
            f"({res.verdict}, neto {res.net_lifetime_savings_eur:+.2f} EUR)"
        ),
        payload={
            "capital_pendiente_eur": str(res.capital_pendiente_eur),
            "current_modality": res.current_modality,
            "new_modality": res.new_modality,
            "verdict": res.verdict,
            "net_lifetime_savings_eur": str(res.net_lifetime_savings_eur),
            "break_even_months": res.break_even_months,
        },
    )
    return res


__all__ = [
    "run_mortgage_bonuses",
    "run_mortgage_prepayment",
    "run_mortgage_switch",
]
