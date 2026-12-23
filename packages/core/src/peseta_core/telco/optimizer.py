"""Optimizador combinatorio determinista de fibra, móvil y fijo (0 <= N <= 10 líneas)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Literal

from peseta_core.telco.models import (
    STRATEGY_LABELS,
    MobileLineRequirement,
    StreamingServiceOffer,
    TelcoCatalogSource,
    TelcoCombination,
    TelcoError,
    TelcoLineAssignment,
    TelcoNetwork,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    TelcoStrategyKind,
    TelcoTariffOffer,
    round_telco_eur,
)

_ZERO = Decimal("0.00")
_TWELVE = Decimal("12")


def _line_covers(
    *,
    req: MobileLineRequirement,
    offered_gb: int | None,
    is_unlimited: bool,
    has_5g: bool,
    global_needs_5g: bool,
) -> bool:
    if (req.needs_5g or global_needs_5g) and not has_5g:
        return False
    if is_unlimited:
        return True
    if offered_gb is None:
        return False
    return offered_gb >= req.min_gb


def _offer_rank_annual(offer: TelcoTariffOffer, *, include_promos: bool) -> Decimal:
    return offer.year1_base_eur() if include_promos else offer.definitive_annual_base_eur()


def _best_standalone_for_line(
    req: MobileLineRequirement,
    mobile_offers: Sequence[TelcoTariffOffer],
    *,
    global_needs_5g: bool,
    include_promos: bool,
    restrict_operator: str | None = None,
) -> TelcoTariffOffer | None:
    best: TelcoTariffOffer | None = None
    best_key: tuple[Decimal, int, str, str] | None = None
    for offer in mobile_offers:
        if restrict_operator is not None and offer.operator != restrict_operator:
            continue
        if not _line_covers(
            req=req,
            offered_gb=offer.mobile_gb,
            is_unlimited=offer.is_unlimited_gb,
            has_5g=offer.has_5g,
            global_needs_5g=global_needs_5g,
        ):
            continue
        rank_cost = _offer_rank_annual(offer, include_promos=include_promos)
        key = (rank_cost, offer.permanence_months, offer.operator.lower(), offer.offer_id)
        if best_key is None or key < best_key:
            best_key = key
            best = offer
    return best


def _landline_cost_if_feasible(
    base_offer: TelcoTariffOffer, *, needs_landline: bool
) -> Decimal | None:
    if not needs_landline or base_offer.includes_landline:
        return _ZERO
    if base_offer.landline_addon_eur_month is not None:
        return round_telco_eur(base_offer.landline_addon_eur_month)
    return None


def _build_combo_id(
    strategy: TelcoStrategyKind,
    fiber_offer: TelcoTariffOffer | None,
    assignments: Sequence[TelcoLineAssignment],
    landline_addon: Decimal,
    standalone_streaming: Sequence[str] = (),
    included_streaming: Sequence[str] = (),
    streaming_discount: Decimal = _ZERO,
) -> str:
    parts = [strategy, fiber_offer.offer_id if fiber_offer else "nofiber", str(landline_addon)]
    for item in assignments:
        parts.append(f"{item.line_index}:{item.allocation_kind}:{item.offer_id}")
    if standalone_streaming or included_streaming or streaming_discount > _ZERO:
        parts.append(
            f"st:{','.join(included_streaming)}|{','.join(standalone_streaming)}|{streaming_discount}"
        )
    digest = hashlib.sha1("|".join(parts).encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    return f"tc-{digest}"


def _combo_sort_key(combo: TelcoCombination) -> tuple[Decimal, int, int, str, str]:
    return (
        combo.effective_rank_annual_eur,
        combo.max_permanence_months,
        combo.operator_count,
        combo.primary_operator.lower(),
        combo.combo_id,
    )


def _compute_streaming_cost(
    *,
    requested_services: Sequence[str],
    base_offer: TelcoTariffOffer | None,
    streaming_prices: dict[str, Decimal],
) -> tuple[list[str], list[str], Decimal, Decimal]:
    """Devuelve (incluidos, sueltos, coste_mensual_suelto_neto, descuento_aplicado)."""
    if not requested_services:
        return [], [], _ZERO, _ZERO
    included_set = (
        {s.strip().lower() for s in base_offer.included_streaming} if base_offer else set()
    )
    matched_included = [s for s in requested_services if s in included_set]
    missing = [s for s in requested_services if s not in included_set]
    raw_missing_monthly = sum((streaming_prices.get(s, _ZERO) for s in missing), start=_ZERO)
    discount_cap = base_offer.streaming_discount_eur_month if base_offer is not None else _ZERO
    discount_applied = round_telco_eur(min(raw_missing_monthly, discount_cap))
    net_monthly = round_telco_eur(max(_ZERO, raw_missing_monthly - discount_applied))
    return matched_included, missing, net_monthly, discount_applied


def _finalize_combination(
    *,
    base_offer: TelcoTariffOffer | None,
    landline_addon: Decimal,
    assignments: list[TelcoLineAssignment],
    forced_strategy: TelcoStrategyKind | None,
    include_promos: bool,
    current_monthly_eur: Decimal | None,
    max_permanence_months: int | None = None,
    requested_streaming: Sequence[str] = (),
    streaming_prices: dict[str, Decimal] | None = None,
    notes: list[str] | None = None,
) -> TelcoCombination:
    ordered = sorted(assignments, key=lambda a: a.line_index)
    ops_set: set[str] = {a.operator for a in ordered}
    if base_offer is not None:
        ops_set.add(base_offer.operator)
    operators = sorted(ops_set, key=lambda s: s.lower())
    primary_operator = (
        base_offer.operator
        if base_offer is not None
        else (ordered[0].operator if ordered else "Desconocido")
    )

    if len(operators) > 1:
        strategy: TelcoStrategyKind = "multi_operator_split"
    elif forced_strategy is not None:
        strategy = forced_strategy
    elif base_offer is not None and base_offer.kind == "convergent":
        strategy = "convergent_single"
    else:
        strategy = "unbundled_single"

    base_year1 = base_offer.year1_base_eur() if base_offer is not None else _ZERO
    base_def_annual = base_offer.definitive_annual_base_eur() if base_offer is not None else _ZERO
    landline_annual = round_telco_eur(landline_addon * _TWELVE)

    included_streaming, standalone_streaming, standalone_streaming_m, streaming_discount_m = (
        _compute_streaming_cost(
            requested_services=requested_streaming,
            base_offer=base_offer,
            streaming_prices=streaming_prices or {},
        )
    )
    streaming_annual = round_telco_eur(standalone_streaming_m * _TWELVE)

    lines_year1 = sum((a.first_year_total_eur for a in ordered), start=_ZERO)
    lines_def = sum((a.definitive_annual_eur for a in ordered), start=_ZERO)

    first_year_total = round_telco_eur(
        base_year1 + landline_annual + lines_year1 + streaming_annual
    )
    definitive_annual = round_telco_eur(
        base_def_annual + landline_annual + lines_def + streaming_annual
    )
    promo_savings = max(_ZERO, round_telco_eur(definitive_annual - first_year_total))
    effective_rank = first_year_total if include_promos else definitive_annual

    max_perm = (
        max_permanence_months
        if max_permanence_months is not None
        else (base_offer.permanence_months if base_offer is not None else 0)
    )
    combo_id = _build_combo_id(
        strategy,
        base_offer,
        ordered,
        landline_addon,
        standalone_streaming=standalone_streaming,
        included_streaming=included_streaming,
        streaming_discount=streaming_discount_m,
    )
    savings_vs_current = (
        round_telco_eur(current_monthly_eur * _TWELVE - effective_rank)
        if current_monthly_eur is not None
        else None
    )

    return TelcoCombination(
        combo_id=combo_id,
        strategy=strategy,
        strategy_label=STRATEGY_LABELS[strategy],
        primary_operator=primary_operator,
        operators=operators,
        operator_count=len(operators),
        fiber_offer=base_offer,
        landline_addon_eur_month=landline_addon,
        line_assignments=ordered,
        included_streaming=included_streaming,
        standalone_streaming_services=standalone_streaming,
        standalone_streaming_eur_month=standalone_streaming_m,
        streaming_discount_applied_eur_month=streaming_discount_m,
        first_year_monthly_avg_eur=round_telco_eur(first_year_total / _TWELVE),
        first_year_total_eur=first_year_total,
        definitive_monthly_eur=round_telco_eur(definitive_annual / _TWELVE),
        definitive_annual_eur=definitive_annual,
        promo_savings_year1_eur=promo_savings,
        max_permanence_months=max_perm,
        effective_rank_annual_eur=effective_rank,
        savings_vs_current_annual_eur=savings_vs_current,
        notes=notes or [],
    )


def _solve_lines_for_base(
    *,
    base_offer: TelcoTariffOffer,
    lines: Sequence[MobileLineRequirement],
    mobile_offers: Sequence[TelcoTariffOffer],
    restrict_operator: str | None,
    global_needs_5g: bool,
    include_promos: bool,
    standalone_cache: dict[str | None, list[TelcoTariffOffer | None]] | None = None,
) -> tuple[list[TelcoLineAssignment], int] | None:
    """Asigna de forma exacta cada línea móvil a slots incluidos, extra o standalone."""
    n = len(lines)
    if n == 0:
        return [], base_offer.permanence_months

    if standalone_cache is not None and restrict_operator in standalone_cache:
        standalone_best = standalone_cache[restrict_operator]
    else:
        standalone_best = [
            _best_standalone_for_line(
                req,
                mobile_offers,
                global_needs_5g=global_needs_5g,
                include_promos=include_promos,
                restrict_operator=restrict_operator,
            )
            for req in lines
        ]
        if standalone_cache is not None:
            standalone_cache[restrict_operator] = standalone_best
    standalone_cost: list[Decimal | None] = [
        _offer_rank_annual(o, include_promos=include_promos) if o is not None else None
        for o in standalone_best
    ]

    inc_eligible = [
        base_offer.included_mobile_lines > 0
        and _line_covers(
            req=req,
            offered_gb=base_offer.mobile_gb,
            is_unlimited=base_offer.is_unlimited_gb,
            has_5g=base_offer.has_5g,
            global_needs_5g=global_needs_5g,
        )
        for req in lines
    ]
    ext_annual = (
        round_telco_eur(base_offer.extra_mobile_line_eur_month * _TWELVE)
        if base_offer.extra_mobile_line_eur_month is not None
        else None
    )
    ext_eligible = [
        base_offer.extra_mobile_line_eur_month is not None
        and base_offer.max_extra_lines > 0
        and _line_covers(
            req=req,
            offered_gb=(
                base_offer.extra_mobile_line_gb
                if base_offer.extra_mobile_line_gb is not None
                else base_offer.mobile_gb
            ),
            is_unlimited=(
                base_offer.extra_mobile_line_unlimited
                if base_offer.extra_mobile_line_gb is not None
                or base_offer.extra_mobile_line_unlimited
                else base_offer.is_unlimited_gb
            ),
            has_5g=base_offer.has_5g,
            global_needs_5g=global_needs_5g,
        )
        for req in lines
    ]

    # Exact assignment for N <= 10 using memoized DP over (pos, inc_left, ext_left).
    # Complexity: O(N * included * extra) instead of 3^N exponential DFS.
    def _neg_standalone(i: int) -> Decimal:
        val = standalone_cost[i]
        return -(val if val is not None else Decimal("99999"))

    order = sorted(
        range(n),
        key=lambda i: (0 if standalone_cost[i] is None else 1, _neg_standalone(i), i),
    )

    memo: dict[tuple[int, int, int], tuple[Decimal, tuple[str, ...]] | None] = {}

    def _dp(pos: int, inc_left: int, ext_left: int) -> tuple[Decimal, tuple[str, ...]] | None:
        if pos == n:
            return (_ZERO, ())
        state = (pos, inc_left, ext_left)
        if state in memo:
            return memo[state]

        idx = order[pos]
        best: tuple[Decimal, tuple[str, ...]] | None = None

        if inc_left > 0 and inc_eligible[idx]:
            sub = _dp(pos + 1, inc_left - 1, ext_left)
            if sub is not None:
                cand_cost = sub[0]
                if best is None or cand_cost < best[0]:
                    best = (cand_cost, ("inc", *sub[1]))

        if ext_left > 0 and ext_eligible[idx] and ext_annual is not None:
            sub = _dp(pos + 1, inc_left, ext_left - 1)
            if sub is not None:
                cand_cost = ext_annual + sub[0]
                if best is None or cand_cost < best[0]:
                    best = (cand_cost, ("ext", *sub[1]))

        st_cost = standalone_cost[idx]
        if st_cost is not None:
            sub = _dp(pos + 1, inc_left, ext_left)
            if sub is not None:
                cand_cost = st_cost + sub[0]
                if best is None or cand_cost < best[0]:
                    best = (cand_cost, ("std", *sub[1]))

        memo[state] = best
        return best

    solved = _dp(0, base_offer.included_mobile_lines, base_offer.max_extra_lines)
    if solved is None:
        return None
    _, ordered_tags = solved
    best_choice = [""] * n
    for pos, tag in enumerate(ordered_tags):
        best_choice[order[pos]] = tag

    assignments: list[TelcoLineAssignment] = []
    max_perm = base_offer.permanence_months
    for i, req in enumerate(lines):
        tag = best_choice[i]
        if tag == "inc":
            assignments.append(
                TelcoLineAssignment(
                    line_index=i,
                    required_gb=req.min_gb,
                    offer_id=base_offer.offer_id,
                    operator=base_offer.operator,
                    tariff_name=f"{base_offer.tariff_name} (línea incluida)",
                    allocation_kind="included_in_bundle",
                    monthly_eur=_ZERO,
                    first_year_total_eur=_ZERO,
                    definitive_annual_eur=_ZERO,
                    offered_gb=base_offer.mobile_gb,
                    is_unlimited_gb=base_offer.is_unlimited_gb,
                )
            )
        elif tag == "ext" and base_offer.extra_mobile_line_eur_month is not None:
            ext_m = round_telco_eur(base_offer.extra_mobile_line_eur_month)
            ext_y = round_telco_eur(ext_m * _TWELVE)
            assignments.append(
                TelcoLineAssignment(
                    line_index=i,
                    required_gb=req.min_gb,
                    offer_id=base_offer.offer_id,
                    operator=base_offer.operator,
                    tariff_name=f"{base_offer.tariff_name} (línea adicional)",
                    allocation_kind="convergent_extra_line",
                    monthly_eur=ext_m,
                    first_year_total_eur=ext_y,
                    definitive_annual_eur=ext_y,
                    offered_gb=(
                        base_offer.extra_mobile_line_gb
                        if base_offer.extra_mobile_line_gb is not None
                        else base_offer.mobile_gb
                    ),
                    is_unlimited_gb=(
                        base_offer.extra_mobile_line_unlimited
                        if base_offer.extra_mobile_line_gb is not None
                        or base_offer.extra_mobile_line_unlimited
                        else base_offer.is_unlimited_gb
                    ),
                )
            )
        else:
            st_offer = standalone_best[i]
            if st_offer is None:
                raise TelcoError(f"Sin oferta móvil independiente válida para la línea {i + 1}.")
            max_perm = max(max_perm, st_offer.permanence_months)
            assignments.append(
                TelcoLineAssignment(
                    line_index=i,
                    required_gb=req.min_gb,
                    offer_id=st_offer.offer_id,
                    operator=st_offer.operator,
                    tariff_name=st_offer.tariff_name,
                    allocation_kind="standalone_mobile",
                    monthly_eur=round_telco_eur(st_offer.monthly_eur),
                    first_year_total_eur=st_offer.year1_base_eur(),
                    definitive_annual_eur=st_offer.definitive_annual_base_eur(),
                    offered_gb=st_offer.mobile_gb,
                    is_unlimited_gb=st_offer.is_unlimited_gb,
                )
            )
    return assignments, max_perm


def _offer_matches_network_filters(
    offer: TelcoTariffOffer,
    *,
    allowed: set[TelcoNetwork],
    excluded: set[TelcoNetwork],
) -> bool:
    used = offer.effective_networks()
    if excluded and (used & excluded):
        return False
    if allowed:
        return bool(used) and used.issubset(allowed)
    return True


def optimize_telco_bundle(
    request: TelcoOptimizationRequest,
    offers: Sequence[TelcoTariffOffer],
    *,
    streaming_catalog: Sequence[StreamingServiceOffer] | None = None,
    input_mode: str = "manual",
    catalog_source: TelcoCatalogSource = "curated_fallback",
    catalog_updated_at: datetime | None = None,
    degraded_mode: bool = False,
    source_label: str = "curated:telco_catalog_curated.json",
) -> TelcoOptimizationOutput:
    """Evalúa de forma exacta y determinista todas las estrategias A/B/C para 0..10 líneas."""
    streaming_prices: dict[str, Decimal] = {}
    if request.streaming_services:
        if streaming_catalog is None:
            from peseta_core.data import load_curated_streaming_services

            streaming_catalog = load_curated_streaming_services()
        streaming_prices = {s.service_id: s.monthly_eur for s in streaming_catalog}

    allowed_networks = set(request.networks)
    if "masorange" in allowed_networks:
        allowed_networks.add("orange")
    excluded_networks = set(request.excluded_networks)
    if "masorange" in excluded_networks:
        excluded_networks.add("orange")
    excluded_historical_count = 0
    if not request.include_historical:
        active_offers = [o for o in offers if not o.is_historical]
        excluded_historical_count = len(offers) - len(active_offers)
    else:
        active_offers = list(offers)

    eligible = [
        o
        for o in active_offers
        if (not request.no_permanence_only or o.permanence_months == 0)
        and _offer_matches_network_filters(
            o,
            allowed=allowed_networks,
            excluded=excluded_networks,
        )
    ]
    mobile_offers = [o for o in eligible if o.kind == "mobile_only"]
    base_offers = [
        o
        for o in eligible
        if o.kind in {"fiber_only", "convergent"} and o.fiber_mbps >= request.min_fiber_mbps
    ]
    standalone_cache: dict[str | None, list[TelcoTariffOffer | None]] = {}

    candidates_by_id: dict[str, TelcoCombination] = {}
    evaluated = 0

    def _register(
        *,
        base_offer: TelcoTariffOffer | None,
        landline_addon: Decimal,
        assignments: list[TelcoLineAssignment],
        max_perm: int,
        forced_strategy: TelcoStrategyKind | None,
        notes: list[str] | None = None,
    ) -> None:
        nonlocal evaluated
        evaluated += 1
        combo = _finalize_combination(
            base_offer=base_offer,
            landline_addon=landline_addon,
            assignments=assignments,
            forced_strategy=forced_strategy,
            include_promos=request.include_promos,
            current_monthly_eur=request.current_monthly_eur,
            max_permanence_months=max_perm,
            requested_streaming=request.streaming_services,
            streaming_prices=streaming_prices,
            notes=notes,
        )
        prev = candidates_by_id.get(combo.combo_id)
        if prev is None or _combo_sort_key(combo) < _combo_sort_key(prev):
            candidates_by_id[combo.combo_id] = combo

    if request.min_fiber_mbps == 0:
        # Modo solo móvil: evaluar cada operador individual y mezcla libre.
        operators = sorted({o.operator for o in mobile_offers})
        for op in operators:
            picked: list[TelcoLineAssignment] = []
            max_perm = 0
            feasible = True
            for idx, req in enumerate(request.mobile_lines):
                st = _best_standalone_for_line(
                    req,
                    mobile_offers,
                    global_needs_5g=request.requires_5g,
                    include_promos=request.include_promos,
                    restrict_operator=op,
                )
                if st is None:
                    feasible = False
                    break
                max_perm = max(max_perm, st.permanence_months)
                picked.append(
                    TelcoLineAssignment(
                        line_index=idx,
                        required_gb=req.min_gb,
                        offer_id=st.offer_id,
                        operator=st.operator,
                        tariff_name=st.tariff_name,
                        allocation_kind="standalone_mobile",
                        monthly_eur=round_telco_eur(st.monthly_eur),
                        first_year_total_eur=st.year1_base_eur(),
                        definitive_annual_eur=st.definitive_annual_base_eur(),
                        offered_gb=st.mobile_gb,
                        is_unlimited_gb=st.is_unlimited_gb,
                    )
                )
            if feasible:
                _register(
                    base_offer=None,
                    landline_addon=_ZERO,
                    assignments=picked,
                    max_perm=max_perm,
                    forced_strategy="unbundled_single",
                    notes=["Modo solo líneas móviles (sin fibra)."],
                )

        if not request.single_operator_only:
            mixed_picked: list[TelcoLineAssignment] = []
            mixed_perm = 0
            mixed_ok = True
            for idx, req in enumerate(request.mobile_lines):
                st = _best_standalone_for_line(
                    req,
                    mobile_offers,
                    global_needs_5g=request.requires_5g,
                    include_promos=request.include_promos,
                    restrict_operator=None,
                )
                if st is None:
                    mixed_ok = False
                    break
                mixed_perm = max(mixed_perm, st.permanence_months)
                mixed_picked.append(
                    TelcoLineAssignment(
                        line_index=idx,
                        required_gb=req.min_gb,
                        offer_id=st.offer_id,
                        operator=st.operator,
                        tariff_name=st.tariff_name,
                        allocation_kind="standalone_mobile",
                        monthly_eur=round_telco_eur(st.monthly_eur),
                        first_year_total_eur=st.year1_base_eur(),
                        definitive_annual_eur=st.definitive_annual_base_eur(),
                        offered_gb=st.mobile_gb,
                        is_unlimited_gb=st.is_unlimited_gb,
                    )
                )
            if mixed_ok:
                _register(
                    base_offer=None,
                    landline_addon=_ZERO,
                    assignments=mixed_picked,
                    max_perm=mixed_perm,
                    forced_strategy=None,
                    notes=["Modo solo líneas móviles combinando operadores."],
                )
    else:
        for base in base_offers:
            landline_addon = _landline_cost_if_feasible(base, needs_landline=request.needs_landline)
            if landline_addon is None:
                continue

            # Estrategias A y B: operador único (convergente o suelto en el mismo operador).
            same_op_solution = _solve_lines_for_base(
                base_offer=base,
                lines=request.mobile_lines,
                mobile_offers=mobile_offers,
                restrict_operator=base.operator,
                global_needs_5g=request.requires_5g,
                include_promos=request.include_promos,
                standalone_cache=standalone_cache,
            )
            if same_op_solution is not None:
                assignments, max_perm = same_op_solution
                forced: TelcoStrategyKind = (
                    "convergent_single" if base.kind == "convergent" else "unbundled_single"
                )
                extra_notes = [base.notes] if base.notes else []
                _register(
                    base_offer=base,
                    landline_addon=landline_addon,
                    assignments=assignments,
                    max_perm=max_perm,
                    forced_strategy=forced,
                    notes=extra_notes,
                )

            # Estrategia C: fibra o convergente base + líneas móviles independientes de cualquier
            # operador (omitida si --solo-un-operador está activo).
            if not request.single_operator_only:
                split_solution = _solve_lines_for_base(
                    base_offer=base,
                    lines=request.mobile_lines,
                    mobile_offers=mobile_offers,
                    restrict_operator=None,
                    global_needs_5g=request.requires_5g,
                    include_promos=request.include_promos,
                    standalone_cache=standalone_cache,
                )
                if split_solution is not None:
                    assignments, max_perm = split_solution
                    extra_notes = [base.notes] if base.notes else []
                    _register(
                        base_offer=base,
                        landline_addon=landline_addon,
                        assignments=assignments,
                        max_perm=max_perm,
                        forced_strategy=None,
                        notes=extra_notes,
                    )

    if not candidates_by_id:
        raise TelcoError(
            "Ninguna combinación de fibra/móvil cumple los requisitos indicados "
            "(velocidad, GB, fijo, 5G, red física o sin permanencia)."
        )

    ranked = sorted(candidates_by_id.values(), key=_combo_sort_key)
    best_overall = ranked[0]
    best_single = next((c for c in ranked if c.operator_count == 1), None)
    best_split = next((c for c in ranked if c.operator_count > 1), None)

    split_delta: Decimal | None = None
    if best_single is not None and best_split is not None:
        split_delta = round_telco_eur(
            best_single.effective_rank_annual_eur - best_split.effective_rank_annual_eur
        )

    if request.current_monthly_eur is not None:
        annual_savings = max(
            _ZERO,
            round_telco_eur(
                request.current_monthly_eur * _TWELVE - best_overall.effective_rank_annual_eur
            ),
        )
    else:
        annual_savings = _ZERO

    assumptions = [
        "Todos los precios incluyen IVA (21% peninsular/Baleares) y cuota de línea.",
        (
            "Ranking ordenado por coste del 1er año con promociones."
            if request.include_promos
            else "Ranking ordenado por coste definitivo anual (sin promociones temporales)."
        ),
    ]
    if request.networks:
        assumptions.append(f"Filtro de red física aplicado (--red): {', '.join(request.networks)}.")
    if request.excluded_networks:
        assumptions.append(
            f"Redes físicas excluidas (--excluir-red): {', '.join(request.excluded_networks)}."
        )
    if request.single_operator_only:
        assumptions.append("Solo combinaciones de un único operador (--solo-un-operador).")
    if request.streaming_services:
        st_detail = ", ".join(
            f"{svc} ({streaming_prices.get(svc, _ZERO):.2f} €/mes)"
            for svc in request.streaming_services
        )
        assumptions.append(
            f"Streaming/TV incluido en comparación (--streaming): {st_detail}. "
            "Los servicios ya incluidos en un paquete convergente suman 0,00 € adicionales."
        )
    if excluded_historical_count > 0:
        assumptions.append(
            f"Excluidas {excluded_historical_count} oferta(s) histórica(s)/descatalogada(s) "
            "del ranking vigente (usa --incluir-historicas para consultarlas)."
        )
    if request.current_monthly_eur is None:
        assumptions.append(
            "Sin cuota mensual actual (--actual); el ahorro frente a tu factura "
            "se muestra a 0,00 €."
        )

    warnings: list[str] = []
    if request.include_historical and any(
        (c.fiber_offer is not None and c.fiber_offer.is_historical)
        for c in ranked[: request.max_combinations]
    ):
        warnings.append(
            "Se incluyen ofertas históricas o descatalogadas (--incluir-historicas) "
            "que pueden no estar disponibles para nuevas altas."
        )
    if catalog_source == "curated_fallback":
        warnings.append(
            "Catálogo telco de referencia local (curated_fallback); verifica cobertura exacta "
            "por dirección en el operador antes de contratar."
        )
    if degraded_mode:
        warnings.append("Modo degradado activo al consultar el catálogo telco.")

    mode_lit: Literal["demo", "manual"] = "demo" if input_mode == "demo" else "manual"
    return TelcoOptimizationOutput(
        input_mode=mode_lit,
        catalog_source=catalog_source,
        catalog_updated_at=catalog_updated_at,
        degraded_mode=degraded_mode,
        source=source_label,
        request=request,
        best_overall=best_overall,
        best_single_operator=best_single,
        best_split=best_split,
        split_vs_single_annual_delta_eur=split_delta,
        annual_savings_eur=annual_savings,
        top_combinations=ranked[: request.max_combinations],
        candidate_count_evaluated=evaluated,
        assumptions=assumptions,
        warnings=warnings,
    )
