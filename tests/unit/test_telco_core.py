"""Tests unitarios y propiedades Hypothesis del optimizador puro `peseta_core.telco`."""

from __future__ import annotations

import itertools
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from peseta_core.data import load_curated_telco_catalog, load_curated_telco_offers
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoError,
    TelcoOptimizationRequest,
    TelcoTariffOffer,
    optimize_telco_bundle,
    round_telco_eur,
)


def test_curated_telco_catalog_covers_eleven_spanish_operators() -> None:
    """El catálogo curado contiene 11 operadores y todas las modalidades base."""
    catalog = load_curated_telco_catalog()
    offers = load_curated_telco_offers()
    assert len(offers) >= 40
    operators = {o.operator for o in offers}
    expected = {
        "O2",
        "Digi",
        "Lowi",
        "Pepephone",
        "Simyo",
        "Finetwork",
        "Jazztel",
        "MásMóvil",
        "Movistar",
        "Orange",
        "Vodafone",
    }
    assert expected.issubset(operators)
    kinds = {o.kind for o in offers}
    assert kinds == {"fiber_only", "mobile_only", "convergent"}
    assert catalog.source.startswith("curated_fallback")


def test_telco_household_scenarios_and_filters() -> None:
    """Evalúa escenarios reales de hogar: 0 líneas, 2 líneas, fijo, sin permanencia y promos."""
    offers = load_curated_telco_offers()

    # 1. Hogar 600 Mbps + 2 líneas móviles (50 GB, 100 GB) pagando 68 EUR/mes
    res = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50), MobileLineRequirement(min_gb=100)],
            current_monthly_eur=Decimal("68.00"),
        ),
        offers,
    )
    assert res.best_single_operator is not None
    assert res.best_split is not None
    assert res.best_overall.definitive_monthly_eur < Decimal("35.00")
    assert res.annual_savings_eur > Decimal("350.00")
    assert len(res.best_overall.line_assignments) == 2

    # 2. Sin permanencia + fijo obligatorio -> O2 gana claramente sin permanencia
    res_noperm = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            needs_landline=True,
            no_permanence_only=True,
        ),
        offers,
    )
    assert res_noperm.best_overall.max_permanence_months == 0
    assert res_noperm.best_overall.fiber_offer is not None
    assert res_noperm.best_overall.fiber_offer.includes_landline is True
    assert res_noperm.annual_savings_eur == Decimal("0.00")

    # 3. Solo fibra (0 líneas móviles) y solo móvil (0 Mbps fibra)
    res_fiber_only = optimize_telco_bundle(
        TelcoOptimizationRequest(min_fiber_mbps=300, mobile_lines=[]),
        offers,
    )
    assert res_fiber_only.best_overall.fiber_offer is not None
    assert res_fiber_only.best_overall.line_assignments == []

    res_mobile_only = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=0,
            mobile_lines=[MobileLineRequirement(min_gb=50), MobileLineRequirement(min_gb=25)],
        ),
        offers,
    )
    assert res_mobile_only.best_overall.fiber_offer is None
    assert len(res_mobile_only.best_overall.line_assignments) == 2

    # 4. Ranking con promos reduce coste efectivo año 1 respecto al definitivo en ofertas con promo
    res_promo = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            include_promos=True,
            max_combinations=15,
        ),
        offers,
    )
    assert any(c.promo_savings_year1_eur > Decimal("0.00") for c in res_promo.top_combinations)


def test_telco_validation_bounds_and_infeasible_error() -> None:
    """Rechaza >10 líneas, 0 fibra + 0 líneas y requisitos imposibles con TelcoError."""
    with pytest.raises((TelcoError, ValidationError)):
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=10)] * 11,
        )
    with pytest.raises((TelcoError, ValidationError)):
        TelcoOptimizationRequest(min_fiber_mbps=0, mobile_lines=[])

    with pytest.raises(TelcoError):
        optimize_telco_bundle(
            TelcoOptimizationRequest(
                min_fiber_mbps=10000,
                mobile_lines=[MobileLineRequirement(min_gb=50)],
                no_permanence_only=True,
            ),
            load_curated_telco_offers(),
        )


def _mini_catalog_for_bruteforce() -> list[TelcoTariffOffer]:
    return [
        TelcoTariffOffer(
            offer_id="a-f300",
            operator="Alpha",
            tariff_name="A Fiber",
            kind="fiber_only",
            fiber_mbps=300,
            includes_landline=False,
            landline_addon_eur_month=Decimal("2.00"),
            monthly_eur=Decimal("18.00"),
            permanence_months=3,
        ),
        TelcoTariffOffer(
            offer_id="a-m20",
            operator="Alpha",
            tariff_name="A 20G",
            kind="mobile_only",
            mobile_gb=20,
            monthly_eur=Decimal("5.00"),
        ),
        TelcoTariffOffer(
            offer_id="a-m100",
            operator="Alpha",
            tariff_name="A 100G",
            kind="mobile_only",
            mobile_gb=100,
            monthly_eur=Decimal("9.00"),
        ),
        TelcoTariffOffer(
            offer_id="b-conv300",
            operator="Beta",
            tariff_name="B Conv",
            kind="convergent",
            fiber_mbps=300,
            included_mobile_lines=1,
            mobile_gb=60,
            extra_mobile_line_eur_month=Decimal("6.00"),
            extra_mobile_line_gb=60,
            max_extra_lines=2,
            includes_landline=True,
            monthly_eur=Decimal("26.00"),
        ),
        TelcoTariffOffer(
            offer_id="c-m50",
            operator="Gamma",
            tariff_name="G 50G",
            kind="mobile_only",
            mobile_gb=50,
            monthly_eur=Decimal("4.50"),
        ),
    ]


@given(
    line_gbs=st.lists(st.sampled_from([10, 20, 50, 60, 100]), min_size=1, max_size=3),
    needs_landline=st.booleans(),
)
@settings(max_examples=40, deadline=None)
def test_property_telco_exact_matches_exhaustive_bruteforce(
    line_gbs: list[int],
    needs_landline: bool,
) -> None:
    """Propiedad 1: En 1..3 líneas el optimizador coincide con fuerza bruta exhaustiva."""
    offers = _mini_catalog_for_bruteforce()
    reqs = [MobileLineRequirement(min_gb=g) for g in line_gbs]
    res = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=300,
            mobile_lines=reqs,
            needs_landline=needs_landline,
        ),
        offers,
    )

    best_bf: Decimal | None = None
    mobile_offers = [o for o in offers if o.kind == "mobile_only"]
    base_offers = [o for o in offers if o.kind in {"fiber_only", "convergent"}]
    for base in base_offers:
        if needs_landline and not base.includes_landline and base.landline_addon_eur_month is None:
            continue
        land_m = (
            Decimal("0.00")
            if (not needs_landline or base.includes_landline)
            else base.landline_addon_eur_month
        )
        assert land_m is not None
        choices_per_line: list[list[tuple[str, Decimal]]] = []
        for req in reqs:
            line_opts: list[tuple[str, Decimal]] = []
            if base.included_mobile_lines > 0 and (base.mobile_gb or 0) >= req.min_gb:
                line_opts.append(("inc", Decimal("0.00")))
            if (
                base.extra_mobile_line_eur_month is not None
                and base.max_extra_lines > 0
                and (base.extra_mobile_line_gb or 0) >= req.min_gb
            ):
                line_opts.append(("ext", base.extra_mobile_line_eur_month))
            for m in mobile_offers:
                if (m.mobile_gb or 0) >= req.min_gb:
                    line_opts.append((f"m:{m.offer_id}", m.monthly_eur))
            choices_per_line.append(line_opts)

        for combo in itertools.product(*choices_per_line):
            inc_used = sum(1 for tag, _ in combo if tag == "inc")
            ext_used = sum(1 for tag, _ in combo if tag == "ext")
            if inc_used > base.included_mobile_lines or ext_used > base.max_extra_lines:
                continue
            monthly = base.monthly_eur + land_m + sum(c for _, c in combo)
            annual = round_telco_eur(monthly * Decimal("12"))
            if best_bf is None or annual < best_bf:
                best_bf = annual

    assert best_bf is not None
    assert res.best_overall.definitive_annual_eur == best_bf


@given(
    low_gb=st.integers(min_value=5, max_value=30),
    delta_gb=st.integers(min_value=0, max_value=120),
    extra_line_gb=st.integers(min_value=5, max_value=50),
)
@settings(max_examples=40, deadline=None)
def test_property_telco_monotonicity_in_gb_and_line_count(
    low_gb: int,
    delta_gb: int,
    extra_line_gb: int,
) -> None:
    """Propiedad 2: Más GB requeridos o más líneas nunca disminuyen el coste mínimo."""
    offers = load_curated_telco_offers()
    high_gb = low_gb + delta_gb
    res_low = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=300, mobile_lines=[MobileLineRequirement(min_gb=low_gb)]
        ),
        offers,
    )
    res_high = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=300, mobile_lines=[MobileLineRequirement(min_gb=high_gb)]
        ),
        offers,
    )
    res_more = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=300,
            mobile_lines=[
                MobileLineRequirement(min_gb=high_gb),
                MobileLineRequirement(min_gb=extra_line_gb),
            ],
        ),
        offers,
    )
    assert res_low.best_overall.definitive_annual_eur <= res_high.best_overall.definitive_annual_eur
    assert (
        res_high.best_overall.definitive_annual_eur <= res_more.best_overall.definitive_annual_eur
    )


@given(
    fiber_mbps=st.sampled_from([300, 600, 1000]),
    line_gbs=st.lists(st.integers(min_value=10, max_value=150), min_size=1, max_size=4),
    include_promos=st.booleans(),
)
@settings(max_examples=35, deadline=None)
def test_property_best_overall_dominates_single_and_split(
    fiber_mbps: int,
    line_gbs: list[int],
    include_promos: bool,
) -> None:
    """Propiedad 3: best_overall <= min(best_single_operator, best_split) siempre."""
    offers = load_curated_telco_offers()
    req = TelcoOptimizationRequest(
        min_fiber_mbps=fiber_mbps,
        mobile_lines=[MobileLineRequirement(min_gb=g) for g in line_gbs],
        include_promos=include_promos,
    )
    res = optimize_telco_bundle(req, offers)
    if res.best_single_operator is not None:
        assert (
            res.best_overall.effective_rank_annual_eur
            <= res.best_single_operator.effective_rank_annual_eur
        )
    if res.best_split is not None:
        assert (
            res.best_overall.effective_rank_annual_eur <= res.best_split.effective_rank_annual_eur
        )
    if res.best_single_operator is not None and res.best_split is not None:
        assert res.split_vs_single_annual_delta_eur == round_telco_eur(
            res.best_single_operator.effective_rank_annual_eur
            - res.best_split.effective_rank_annual_eur
        )


@given(
    line_gbs=st.lists(st.sampled_from([15, 25, 50, 100]), min_size=1, max_size=4),
    needs_landline=st.booleans(),
)
@settings(max_examples=25, deadline=None)
def test_property_telco_determinism_under_catalog_permutation(
    line_gbs: list[int],
    needs_landline: bool,
) -> None:
    """Propiedad 4: Reordenar la lista de entrada de ofertas produce exactamente la misma salida."""
    offers = load_curated_telco_offers()
    req = TelcoOptimizationRequest(
        min_fiber_mbps=600,
        mobile_lines=[MobileLineRequirement(min_gb=g) for g in line_gbs],
        needs_landline=needs_landline,
    )
    a = optimize_telco_bundle(req, offers)
    b = optimize_telco_bundle(req, list(reversed(offers)))
    assert a.best_overall.combo_id == b.best_overall.combo_id
    assert a.best_overall.definitive_annual_eur == b.best_overall.definitive_annual_eur
    assert [c.combo_id for c in a.top_combinations] == [c.combo_id for c in b.top_combinations]
