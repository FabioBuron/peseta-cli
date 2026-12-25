"""Optimizador combinatorio determinista de fibra, móvil y fijo (0 <= N <= 10 líneas)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from peseta_core.telco.models import (
    STRATEGY_LABELS,
    MobileLineRequirement,
    StreamingServiceOffer,
    TelcoCatalogSource,
    TelcoCombination,
    TelcoCommitmentAnalysis,
    TelcoCommitmentRecommendation,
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
    rank_cost_by_id: dict[int, Decimal] | None = None,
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
        rank_cost = (
            rank_cost_by_id[id(offer)]
            if rank_cost_by_id is not None
            else _offer_rank_annual(offer, include_promos=include_promos)
        )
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


def _to_cents(val: Decimal) -> int:
    return int((val * 100).to_integral_exact())


def _solve_lines_lightweight(
    *,
    base_offer: TelcoTariffOffer,
    lines: Sequence[MobileLineRequirement],
    mobile_offers: Sequence[TelcoTariffOffer],
    restrict_operator: str | None,
    global_needs_5g: bool,
    include_promos: bool,
    standalone_cache: dict[
        str | None,
        tuple[list[TelcoTariffOffer | None], list[int | None], list[int]],
    ],
    rank_cost_by_id: dict[int, Decimal],
    year1_by_id: dict[int, Decimal],
    def_by_id: dict[int, Decimal],
    ext_by_id: dict[int, tuple[Decimal, int]],
    dp_plan_cache: dict[tuple[str | None, int, int, int, int, int], tuple[int, list[int]] | None],
) -> tuple[Decimal, Decimal, int, list[int], list[TelcoTariffOffer | None]] | None:
    """Asigna líneas en DP ligero con enteros/céntimos y caché de máscaras sin Pydantic."""
    n = len(lines)
    if n == 0:
        return _ZERO, _ZERO, base_offer.permanence_months, [], []

    cached_st = standalone_cache.get(restrict_operator)
    if cached_st is not None:
        standalone_best, standalone_cents, order = cached_st
    else:
        standalone_best = [
            _best_standalone_for_line(
                req,
                mobile_offers,
                global_needs_5g=global_needs_5g,
                include_promos=include_promos,
                restrict_operator=restrict_operator,
                rank_cost_by_id=rank_cost_by_id,
            )
            for req in lines
        ]
        standalone_cents = [
            _to_cents(rank_cost_by_id[id(o)]) if o is not None else None for o in standalone_best
        ]

        def _order_key(i: int) -> tuple[int, int, int]:
            val = standalone_cents[i]
            if val is None:
                return (0, -9_999_900, i)
            return (1, -val, i)

        order = sorted(range(n), key=_order_key)
        standalone_cache[restrict_operator] = (standalone_best, standalone_cents, order)

    inc_mask = 0
    if base_offer.included_mobile_lines > 0:
        base_gb = base_offer.mobile_gb
        base_unl = base_offer.is_unlimited_gb
        base_5g = base_offer.has_5g
        for i, req in enumerate(lines):
            if _line_covers(
                req=req,
                offered_gb=base_gb,
                is_unlimited=base_unl,
                has_5g=base_5g,
                global_needs_5g=global_needs_5g,
            ):
                inc_mask |= 1 << i

    ext_pair = ext_by_id.get(id(base_offer))
    if ext_pair is not None:
        ext_annual: Decimal | None = ext_pair[0]
        ext_cents = ext_pair[1]
    else:
        ext_annual = None
        ext_cents = -1
    ext_mask = 0
    if ext_annual is not None and base_offer.max_extra_lines > 0:
        ext_gb = (
            base_offer.extra_mobile_line_gb
            if base_offer.extra_mobile_line_gb is not None
            else base_offer.mobile_gb
        )
        ext_unl = (
            base_offer.extra_mobile_line_unlimited
            if base_offer.extra_mobile_line_gb is not None or base_offer.extra_mobile_line_unlimited
            else base_offer.is_unlimited_gb
        )
        base_5g = base_offer.has_5g
        for i, req in enumerate(lines):
            if _line_covers(
                req=req,
                offered_gb=ext_gb,
                is_unlimited=ext_unl,
                has_5g=base_5g,
                global_needs_5g=global_needs_5g,
            ):
                ext_mask |= 1 << i

    inc_cap = min(n, base_offer.included_mobile_lines)
    ext_cap = min(n, base_offer.max_extra_lines)
    cache_key = (restrict_operator, inc_cap, ext_cap, inc_mask, ext_mask, ext_cents)
    if cache_key in dp_plan_cache:
        cached_plan = dp_plan_cache[cache_key]
        if cached_plan is None:
            return None
        _, choices = cached_plan
    else:
        # DP exacta O(N * inc * ext) en enteros (céntimos) empaquetando 2 bits/línea:
        # 0=inc, 1=ext, 2=std
        memo: dict[int, tuple[int, int] | None] = {}

        def _dp(pos: int, inc_left: int, ext_left: int) -> tuple[int, int] | None:
            if pos == n:
                return (0, 0)
            state = (pos << 16) | (inc_left << 8) | ext_left
            if state in memo:
                return memo[state]

            idx = order[pos]
            bit = 1 << idx
            shift = pos * 2
            best: tuple[int, int] | None = None

            if inc_left > 0 and (inc_mask & bit):
                sub = _dp(pos + 1, inc_left - 1, ext_left)
                if sub is not None:
                    best = sub

            if ext_left > 0 and (ext_mask & bit) and ext_cents >= 0:
                sub = _dp(pos + 1, inc_left, ext_left - 1)
                if sub is not None:
                    cand_cost = ext_cents + sub[0]
                    if best is None or cand_cost < best[0]:
                        best = (cand_cost, sub[1] | (1 << shift))

            st_c = standalone_cents[idx]
            if st_c is not None:
                sub = _dp(pos + 1, inc_left, ext_left)
                if sub is not None:
                    cand_cost = st_c + sub[0]
                    if best is None or cand_cost < best[0]:
                        best = (cand_cost, sub[1] | (2 << shift))

            memo[state] = best
            return best

        solved = _dp(0, inc_cap, ext_cap)
        if solved is None:
            dp_plan_cache[cache_key] = None
            return None
        packed = solved[1]
        choices = [0] * n
        for pos in range(n):
            choices[order[pos]] = (packed >> (pos * 2)) & 3
        dp_plan_cache[cache_key] = (solved[0], choices)

    lines_year1 = _ZERO
    lines_def = _ZERO
    max_perm = base_offer.permanence_months
    for idx, tag in enumerate(choices):
        if tag == 1 and ext_annual is not None:
            lines_year1 += ext_annual
            lines_def += ext_annual
        elif tag == 2:
            st_offer = standalone_best[idx]
            assert st_offer is not None
            if st_offer.permanence_months > max_perm:
                max_perm = st_offer.permanence_months
            st_id = id(st_offer)
            lines_year1 += year1_by_id[st_id]
            lines_def += def_by_id[st_id]
    return lines_year1, lines_def, max_perm, choices, standalone_best


def _materialize_assignments(
    *,
    base_offer: TelcoTariffOffer | None,
    lines: Sequence[MobileLineRequirement],
    choices: Sequence[int],
    standalone_best: Sequence[TelcoTariffOffer | None],
    year1_by_id: dict[int, Decimal],
    def_by_id: dict[int, Decimal],
) -> list[TelcoLineAssignment]:
    """Construye modelos Pydantic TelcoLineAssignment solo para combinaciones ganadoras."""
    assignments: list[TelcoLineAssignment] = []
    for i, req in enumerate(lines):
        tag = choices[i]
        if tag == 0 and base_offer is not None:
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
        elif (
            tag == 1
            and base_offer is not None
            and base_offer.extra_mobile_line_eur_month is not None
        ):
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
            st_id = id(st_offer)
            assignments.append(
                TelcoLineAssignment(
                    line_index=i,
                    required_gb=req.min_gb,
                    offer_id=st_offer.offer_id,
                    operator=st_offer.operator,
                    tariff_name=st_offer.tariff_name,
                    allocation_kind="standalone_mobile",
                    monthly_eur=round_telco_eur(st_offer.monthly_eur),
                    first_year_total_eur=year1_by_id[st_id],
                    definitive_annual_eur=def_by_id[st_id],
                    offered_gb=st_offer.mobile_gb,
                    is_unlimited_gb=st_offer.is_unlimited_gb,
                )
            )
    return assignments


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


def compute_commitment_analysis(
    *,
    current_monthly_eur: Decimal,
    best_offer_monthly_eur: Decimal,
    cancellation_penalty_eur: Decimal,
    remaining_commitment_months: int | None = None,
    fixed_penalty: bool = False,
) -> TelcoCommitmentAnalysis:
    """Evalúa si conviene asumir hoy la penalización o esperar al fin de permanencia."""
    curr = round_telco_eur(current_monthly_eur)
    best_m = round_telco_eur(best_offer_monthly_eur)
    penalty = round_telco_eur(cancellation_penalty_eur)
    monthly_savings = round_telco_eur(curr - best_m)

    if fixed_penalty:
        monthly_decay: Decimal | None = _ZERO
        proration_note = (
            "Penalización tratada como importe fijo no prorrateable (--penalizacion-fija)."
        )
    elif remaining_commitment_months is not None and remaining_commitment_months > 0:
        monthly_decay = round_telco_eur(penalty / Decimal(remaining_commitment_months))
        proration_note = (
            "Estimación de prorrateo lineal por meses restantes conforme al art. 67 de la "
            f"Ley 11/2022 General de Telecomunicaciones (~{monthly_decay:.2f} EUR/mes)."
        )
    else:
        monthly_decay = None
        proration_note = (
            "Sin meses restantes indicados: se compara frente a un horizonte de 12 y 24 meses. "
            "Según el art. 67 de la Ley 11/2022 (LGTel), las penalizaciones deben ser "
            "proporcionales al tiempo restante."
        )

    break_even: Decimal | None = None
    if monthly_savings > _ZERO:
        break_even = (penalty / monthly_savings).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    switch_12m = round_telco_eur(monthly_savings * _TWELVE - penalty)
    switch_24m = round_telco_eur(monthly_savings * Decimal("24") - penalty)

    wait_12m: Decimal | None = None
    wait_24m: Decimal | None = None
    net_advantage: Decimal | None = None
    if remaining_commitment_months is not None:
        m_rem = Decimal(remaining_commitment_months)
        wait_12m = round_telco_eur(
            monthly_savings * Decimal(max(0, 12 - remaining_commitment_months))
        )
        wait_24m = round_telco_eur(
            monthly_savings * Decimal(max(0, 24 - remaining_commitment_months))
        )
        net_advantage = round_telco_eur(monthly_savings * m_rem - penalty)

    recommendation: TelcoCommitmentRecommendation
    if monthly_savings <= _ZERO:
        recommendation = "stay_current"
        summary = (
            f"Mantén tu tarifa actual ({curr:.2f} EUR/mes): la mejor oferta "
            f"({best_m:.2f} EUR/mes) no reduce tu cuota mensual."
        )
    elif remaining_commitment_months is not None:
        assert net_advantage is not None
        if net_advantage > _ZERO:
            recommendation = "switch_now"
            summary = (
                f"Cambiar hoy compensa: ahorras {monthly_savings:.2f} EUR/mes y superas la "
                f"penalización de {penalty:.2f} EUR en {break_even:.1f} meses "
                f"(+{net_advantage:.2f} EUR frente a esperar {remaining_commitment_months} m)."
            )
        else:
            recommendation = "wait_end_of_commitment"
            summary = (
                f"Conviene esperar {remaining_commitment_months} meses al fin de permanencia: "
                f"cambiar hoy supone {net_advantage:.2f} EUR respecto a esperar "
                f"(amortización: {break_even:.1f} meses)."
            )
    elif switch_12m > _ZERO:
        recommendation = "switch_now"
        summary = (
            f"Cambiar hoy amortiza la penalización de {penalty:.2f} EUR en {break_even:.1f} meses "
            f"(ahorro neto 12m: {switch_12m:+.2f} EUR)."
        )
    else:
        recommendation = "wait_end_of_commitment"
        summary = (
            f"Cambiar hoy no amortiza los {penalty:.2f} EUR en 12 meses "
            f"(amortización: {break_even:.1f} meses, neto 12m: {switch_12m:+.2f} EUR)."
        )

    return TelcoCommitmentAnalysis(
        current_monthly_eur=curr,
        best_offer_monthly_eur=best_m,
        monthly_savings_eur=monthly_savings,
        cancellation_penalty_eur=penalty,
        remaining_commitment_months=remaining_commitment_months,
        fixed_penalty=fixed_penalty,
        estimated_monthly_penalty_decay_eur=monthly_decay,
        break_even_months=break_even,
        switch_now_net_12m_eur=switch_12m,
        switch_now_net_24m_eur=switch_24m,
        wait_net_12m_eur=wait_12m,
        wait_net_24m_eur=wait_24m,
        net_advantage_switch_now_vs_wait_eur=net_advantage,
        recommendation=recommendation,
        proration_note=proration_note,
        summary=summary,
    )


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

    # Precalcular costes anuales 1er año y definitivo una sola vez por oferta.
    year1_by_id: dict[int, Decimal] = {}
    def_by_id: dict[int, Decimal] = {}
    rank_cost_by_id: dict[int, Decimal] = {}
    include_promos = request.include_promos
    for offer in (*mobile_offers, *base_offers):
        oid = id(offer)
        y1 = offer.year1_base_eur()
        df = offer.definitive_annual_base_eur()
        year1_by_id[oid] = y1
        def_by_id[oid] = df
        rank_cost_by_id[oid] = y1 if include_promos else df

    ext_by_id: dict[int, tuple[Decimal, int]] = {}
    for offer in base_offers:
        if offer.extra_mobile_line_eur_month is not None:
            ext_y = round_telco_eur(offer.extra_mobile_line_eur_month * _TWELVE)
            ext_by_id[id(offer)] = (ext_y, _to_cents(ext_y))
    standalone_cache: dict[
        str | None,
        tuple[list[TelcoTariffOffer | None], list[int | None], list[int]],
    ] = {}
    dp_plan_cache: dict[
        tuple[str | None, int, int, int, int, int], tuple[int, list[int]] | None
    ] = {}
    landline_annual_cache: dict[Decimal, Decimal] = {_ZERO: _ZERO}

    # Guardar tuplas ligeras deduplicadas por firma canónica (sin SHA1 ni Pydantic hasta el final).
    # Entrada: (sort_prefix, raw_combo_key, base_offer, landline_addon, choices, standalone_best,
    #           max_perm, forced_strategy, notes)
    _CandidateEntry = tuple[
        tuple[Decimal, int, int, str],
        tuple[object, ...],
        TelcoTariffOffer | None,
        Decimal,
        list[int],
        list[TelcoTariffOffer | None],
        int,
        TelcoStrategyKind | None,
        list[str],
    ]
    light_by_key: dict[tuple[object, ...], _CandidateEntry] = {}
    streaming_cache: dict[
        tuple[frozenset[str], Decimal], tuple[list[str], list[str], Decimal, Decimal]
    ] = {}
    evaluated = 0
    _req_streaming = request.streaming_services

    def _register_light(
        *,
        base_offer: TelcoTariffOffer | None,
        landline_addon: Decimal,
        lines_year1: Decimal,
        lines_def: Decimal,
        choices: list[int],
        standalone_best: list[TelcoTariffOffer | None],
        max_perm: int,
        forced_strategy: TelcoStrategyKind | None,
        notes: list[str] | None = None,
    ) -> None:
        nonlocal evaluated
        evaluated += 1

        if base_offer is not None:
            base_op = base_offer.operator
            multi_op = False
            for i, tag in enumerate(choices):
                if tag == 2:
                    st_o = standalone_best[i]
                    assert st_o is not None
                    if st_o.operator != base_op:
                        multi_op = True
                        break
            op_count = 2 if multi_op else 1
            primary_op_lower = base_op.lower()
        else:
            ops_seen: str | None = None
            multi_op = False
            for i, tag in enumerate(choices):
                if tag == 2:
                    st_o = standalone_best[i]
                    assert st_o is not None
                    if ops_seen is None:
                        ops_seen = st_o.operator
                    elif st_o.operator != ops_seen:
                        multi_op = True
                        break
            op_count = 2 if multi_op else (1 if ops_seen is not None else 0)
            primary_op_lower = ops_seen.lower() if ops_seen is not None else "desconocido"
        # Si hay > 2 operadores en split, solo necesitamos el conteo exacto al comparar empates
        if multi_op:
            ops_set: set[str] = {base_offer.operator} if base_offer is not None else set()
            for i, tag in enumerate(choices):
                if tag == 2:
                    st_o = standalone_best[i]
                    assert st_o is not None
                    ops_set.add(st_o.operator)
            op_count = len(ops_set)

        if op_count > 1:
            strategy: TelcoStrategyKind = "multi_operator_split"
        elif forced_strategy is not None:
            strategy = forced_strategy
        elif base_offer is not None and base_offer.kind == "convergent":
            strategy = "convergent_single"
        else:
            strategy = "unbundled_single"

        if base_offer is not None:
            b_oid = id(base_offer)
            base_year1 = year1_by_id[b_oid]
            base_def_annual = def_by_id[b_oid]
            base_id_str = base_offer.offer_id
        else:
            base_year1 = _ZERO
            base_def_annual = _ZERO
            base_id_str = "nofiber"

        landline_annual = landline_annual_cache.get(landline_addon)
        if landline_annual is None:
            landline_annual = round_telco_eur(landline_addon * _TWELVE)
            landline_annual_cache[landline_addon] = landline_annual
        if _req_streaming:
            inc_st_key = (
                (
                    frozenset(s.strip().lower() for s in base_offer.included_streaming),
                    base_offer.streaming_discount_eur_month,
                )
                if base_offer is not None
                else (frozenset(), _ZERO)
            )
            st_info = streaming_cache.get(inc_st_key)
            if st_info is None:
                st_info = _compute_streaming_cost(
                    requested_services=_req_streaming,
                    base_offer=base_offer,
                    streaming_prices=streaming_prices,
                )
                streaming_cache[inc_st_key] = st_info
            inc_st, std_st, std_st_m, st_disc_m = st_info
            streaming_annual = round_telco_eur(std_st_m * _TWELVE)
            st_key: tuple[object, ...] = (tuple(inc_st), tuple(std_st), st_disc_m)
        else:
            streaming_annual = _ZERO
            st_key = ()

        first_year_total = base_year1 + landline_annual + lines_year1 + streaming_annual
        definitive_annual = base_def_annual + landline_annual + lines_def + streaming_annual
        effective_rank = first_year_total if include_promos else definitive_annual

        std_ids = tuple(
            o.offer_id for i, o in enumerate(standalone_best) if choices[i] == 2 and o is not None
        )
        raw_key = (strategy, base_id_str, landline_addon, tuple(choices), std_ids, st_key)
        sort_prefix = (effective_rank, max_perm, op_count, primary_op_lower)
        prev = light_by_key.get(raw_key)
        if prev is None or sort_prefix < prev[0]:
            light_by_key[raw_key] = (
                sort_prefix,
                raw_key,
                base_offer,
                landline_addon,
                choices,
                standalone_best,
                max_perm,
                forced_strategy,
                notes or [],
            )

    def _materialize_entry(entry: _CandidateEntry) -> TelcoCombination:
        _, _, base_offer, landline_addon, choices, standalone_best, max_perm, forced, notes = entry
        assignments = _materialize_assignments(
            base_offer=base_offer,
            lines=request.mobile_lines,
            choices=choices,
            standalone_best=standalone_best,
            year1_by_id=year1_by_id,
            def_by_id=def_by_id,
        )
        return _finalize_combination(
            base_offer=base_offer,
            landline_addon=landline_addon,
            assignments=assignments,
            forced_strategy=forced,
            include_promos=include_promos,
            current_monthly_eur=request.current_monthly_eur,
            max_permanence_months=max_perm,
            requested_streaming=_req_streaming,
            streaming_prices=streaming_prices,
            notes=notes,
        )

    if request.min_fiber_mbps == 0:
        # Modo solo móvil: evaluar cada operador individual y mezcla libre.
        operators = sorted({o.operator for o in mobile_offers})
        for op in operators:
            picked_offers: list[TelcoTariffOffer | None] = []
            max_perm = 0
            lines_y1 = _ZERO
            lines_df = _ZERO
            feasible = True
            for req in request.mobile_lines:
                st = _best_standalone_for_line(
                    req,
                    mobile_offers,
                    global_needs_5g=request.requires_5g,
                    include_promos=include_promos,
                    restrict_operator=op,
                    rank_cost_by_id=rank_cost_by_id,
                )
                if st is None:
                    feasible = False
                    break
                if st.permanence_months > max_perm:
                    max_perm = st.permanence_months
                st_id = id(st)
                lines_y1 += year1_by_id[st_id]
                lines_df += def_by_id[st_id]
                picked_offers.append(st)
            if feasible:
                _register_light(
                    base_offer=None,
                    landline_addon=_ZERO,
                    lines_year1=lines_y1,
                    lines_def=lines_df,
                    choices=[2] * len(picked_offers),
                    standalone_best=picked_offers,
                    max_perm=max_perm,
                    forced_strategy="unbundled_single",
                    notes=["Modo solo líneas móviles (sin fibra)."],
                )

        if not request.single_operator_only:
            mixed_offers: list[TelcoTariffOffer | None] = []
            mixed_perm = 0
            mixed_y1 = _ZERO
            mixed_df = _ZERO
            mixed_ok = True
            for req in request.mobile_lines:
                st = _best_standalone_for_line(
                    req,
                    mobile_offers,
                    global_needs_5g=request.requires_5g,
                    include_promos=include_promos,
                    restrict_operator=None,
                    rank_cost_by_id=rank_cost_by_id,
                )
                if st is None:
                    mixed_ok = False
                    break
                if st.permanence_months > mixed_perm:
                    mixed_perm = st.permanence_months
                st_id = id(st)
                mixed_y1 += year1_by_id[st_id]
                mixed_df += def_by_id[st_id]
                mixed_offers.append(st)
            if mixed_ok:
                _register_light(
                    base_offer=None,
                    landline_addon=_ZERO,
                    lines_year1=mixed_y1,
                    lines_def=mixed_df,
                    choices=[2] * len(mixed_offers),
                    standalone_best=mixed_offers,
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
            same_op_solution = _solve_lines_lightweight(
                base_offer=base,
                lines=request.mobile_lines,
                mobile_offers=mobile_offers,
                restrict_operator=base.operator,
                global_needs_5g=request.requires_5g,
                include_promos=include_promos,
                standalone_cache=standalone_cache,
                rank_cost_by_id=rank_cost_by_id,
                year1_by_id=year1_by_id,
                def_by_id=def_by_id,
                ext_by_id=ext_by_id,
                dp_plan_cache=dp_plan_cache,
            )
            if same_op_solution is not None:
                l_y1, l_df, max_perm, choices, st_best = same_op_solution
                forced: TelcoStrategyKind = (
                    "convergent_single" if base.kind == "convergent" else "unbundled_single"
                )
                extra_notes = [base.notes] if base.notes else []
                _register_light(
                    base_offer=base,
                    landline_addon=landline_addon,
                    lines_year1=l_y1,
                    lines_def=l_df,
                    choices=choices,
                    standalone_best=st_best,
                    max_perm=max_perm,
                    forced_strategy=forced,
                    notes=extra_notes,
                )

            # Estrategia C: fibra o convergente base + líneas móviles independientes de cualquier
            # operador (omitida si --solo-un-operador está activo).
            if not request.single_operator_only:
                split_solution = _solve_lines_lightweight(
                    base_offer=base,
                    lines=request.mobile_lines,
                    mobile_offers=mobile_offers,
                    restrict_operator=None,
                    global_needs_5g=request.requires_5g,
                    include_promos=include_promos,
                    standalone_cache=standalone_cache,
                    rank_cost_by_id=rank_cost_by_id,
                    year1_by_id=year1_by_id,
                    def_by_id=def_by_id,
                    ext_by_id=ext_by_id,
                    dp_plan_cache=dp_plan_cache,
                )
                if split_solution is not None:
                    l_y1, l_df, max_perm, choices, st_best = split_solution
                    extra_notes = [base.notes] if base.notes else []
                    _register_light(
                        base_offer=base,
                        landline_addon=landline_addon,
                        lines_year1=l_y1,
                        lines_def=l_df,
                        choices=choices,
                        standalone_best=st_best,
                        max_perm=max_perm,
                        forced_strategy=None,
                        notes=extra_notes,
                    )

    if not light_by_key:
        raise TelcoError(
            "Ninguna combinación de fibra/móvil cumple los requisitos indicados "
            "(velocidad, GB, fijo, 5G, red física o sin permanencia)."
        )

    # Ordenar primero por tupla ligera; resolver empates exactos con combo_id SHA1 solo si existen.
    light_entries = sorted(light_by_key.values(), key=lambda e: e[0])
    # Identificar índices necesarios: top K (con margen de empate) + best_single + best_split
    k_limit = request.max_combinations
    needed_indices: set[int] = set(range(min(k_limit, len(light_entries))))
    if k_limit < len(light_entries):
        cut_prefix = light_entries[k_limit - 1][0]
        idx_tie = k_limit
        while idx_tie < len(light_entries) and light_entries[idx_tie][0] == cut_prefix:
            needed_indices.add(idx_tie)
            idx_tie += 1
    # Incluir empates de best_single (operator_count == 1) y best_split (operator_count > 1)
    best_single_prefix: tuple[Decimal, int, int, str] | None = None
    best_split_prefix: tuple[Decimal, int, int, str] | None = None
    for idx_e, ent in enumerate(light_entries):
        op_cnt = ent[0][2]
        if op_cnt == 1:
            if best_single_prefix is None:
                best_single_prefix = ent[0]
                needed_indices.add(idx_e)
            elif ent[0] == best_single_prefix:
                needed_indices.add(idx_e)
        else:
            if best_split_prefix is None:
                best_split_prefix = ent[0]
                needed_indices.add(idx_e)
            elif ent[0] == best_split_prefix:
                needed_indices.add(idx_e)

    materialized_by_id: dict[str, TelcoCombination] = {}
    for idx_e in sorted(needed_indices):
        combo = _materialize_entry(light_entries[idx_e])
        prev = materialized_by_id.get(combo.combo_id)
        if prev is None or _combo_sort_key(combo) < _combo_sort_key(prev):
            materialized_by_id[combo.combo_id] = combo

    ranked = sorted(materialized_by_id.values(), key=_combo_sort_key)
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

    commitment_analysis: TelcoCommitmentAnalysis | None = None
    if (
        request.cancellation_penalty_eur is not None
        and request.cancellation_penalty_eur > _ZERO
        and request.current_monthly_eur is not None
    ):
        best_eff_monthly = (
            best_overall.first_year_monthly_avg_eur
            if request.include_promos
            else best_overall.definitive_monthly_eur
        )
        commitment_analysis = compute_commitment_analysis(
            current_monthly_eur=request.current_monthly_eur,
            best_offer_monthly_eur=best_eff_monthly,
            cancellation_penalty_eur=request.cancellation_penalty_eur,
            remaining_commitment_months=request.remaining_commitment_months,
            fixed_penalty=request.fixed_penalty,
        )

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
    if commitment_analysis is not None:
        assumptions.append(commitment_analysis.proration_note)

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
        commitment_analysis=commitment_analysis,
        top_combinations=ranked[: request.max_combinations],
        candidate_count_evaluated=evaluated,
        assumptions=assumptions,
        warnings=warnings,
    )
