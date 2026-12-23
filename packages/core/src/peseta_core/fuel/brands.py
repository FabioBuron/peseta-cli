"""Normalización, clasificación y filtrado de marcas de gasolineras (Rótulo oficial MITECO)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from peseta_core.fuel_errors import FuelError

if TYPE_CHECKING:
    from peseta_core.fuel.models import StationCandidate

BRAND_FILTER_ASSUMPTION = (
    "El filtrado de marcas se basa en el campo 'Rótulo' oficial de MITECO y responde a "
    "preferencias de aditivación, servicio o fidelización del usuario (todo carburante "
    "comercializado en España cumple la normativa europea EN 228 / EN 590)."
)

# 25 marcas low-cost / desatendidas / hipermercados (lista canónica ordenada).
LOW_COST_BRANDS: frozenset[str] = frozenset(
    {
        "ALCAMPO",
        "AUTONET&OIL",
        "BALLENOIL",
        "BEROIL",
        "BONAREA",
        "CARREFOUR",
        "COSTCO",
        "E.LECLERC",
        "EASYGAS",
        "EROSKI",
        "ESCLATOIL",
        "FAMILY CASH",
        "FARRUCO",
        "FAST FUEL",
        "GASEXPRESS",
        "GM OIL",
        "LOW COST",
        "MAKRO",
        "NAFTE",
        "PETROCAT DIRECTE",
        "PETROPRIX",
        "PLENERGY",
        "PLENOIL",
        "SIMPLY",
        "STAROIL",
    }
)

# 11 primeras marcas tradicionales (lista blanca ordenada).
MAJOR_BRANDS: frozenset[str] = frozenset(
    {
        "AVIA",
        "BP",
        "CAMPSA",
        "CEPSA",
        "DISA",
        "GALP",
        "MOEVE",
        "PETRONOR",
        "Q8",
        "REPSOL",
        "SHELL",
    }
)

# Grupos canónicos para alias comerciales bidireccionales.
_BRAND_CANONICAL_GROUP: dict[str, str] = {
    "CEPSA": "MOEVE",
    "MOEVE": "MOEVE",
    "PLENOIL": "PLENERGY",
    "PLENERGY": "PLENERGY",
    "CARREFOUR EXPRESS": "CARREFOUR",
    "CARREFOUR MARKET": "CARREFOUR",
    "BON AREA": "BONAREA",
    "E LECLERC": "E.LECLERC",
    "ELECLERC": "E.LECLERC",
    "LECLERC": "E.LECLERC",
    "GMOIL": "GM OIL",
    "AUTONET OIL": "AUTONET&OIL",
    "AUTONETOIL": "AUTONET&OIL",
    "FASTFUEL": "FAST FUEL",
    "LOWCOST": "LOW COST",
    "FAMILYCASH": "FAMILY CASH",
    "GAS EXPRESS": "GASEXPRESS",
    "EASY GAS": "EASYGAS",
    "ESCLAT OIL": "ESCLATOIL",
    "STAR OIL": "STAROIL",
    "BALLEN OIL": "BALLENOIL",
    "PETRO PRIX": "PETROPRIX",
}

# Patrones por límite de palabra/frase (sin subcadenas ingenuas para BP/Q8 ni PETROCAT atendida).
_BRAND_MATCH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Frases largas o específicas primero
    ("PETROCAT DIRECTE", re.compile(r"\bPETROCAT\s+DIRECTE\b")),
    ("FAMILY CASH", re.compile(r"\bFAMILY\s*CASH\b")),
    ("FAST FUEL", re.compile(r"\bFAST\s*FUEL\b")),
    ("LOW COST", re.compile(r"\bLOW\s*COST\b")),
    ("GM OIL", re.compile(r"\bGM\s*OIL\b")),
    ("AUTONET&OIL", re.compile(r"\bAUTONET\s*OIL\b")),
    ("E.LECLERC", re.compile(r"\bE\s+LECLERC\b|\bELECLERC\b|\bLECLERC\b")),
    ("CARREFOUR", re.compile(r"\bCARREFOUR\b")),
    ("BONAREA", re.compile(r"\bBON\s*AREA\b")),
    ("GASEXPRESS", re.compile(r"\bGAS\s*EXPRESS\b")),
    ("EASYGAS", re.compile(r"\bEASY\s*GAS\b")),
    ("ESCLATOIL", re.compile(r"\bESCLAT\s*OIL\b")),
    ("STAROIL", re.compile(r"\bSTAR\s*OIL\b")),
    ("BALLENOIL", re.compile(r"\bBALLEN\s*OIL\b")),
    ("PETROPRIX", re.compile(r"\bPETRO\s*PRIX\b")),
    ("PLENERGY", re.compile(r"\b(?:PLENERGY|PLENOIL)\b")),
    ("ALCAMPO", re.compile(r"\bALCAMPO\b")),
    ("BEROIL", re.compile(r"\bBEROIL\b")),
    ("COSTCO", re.compile(r"\bCOSTCO\b")),
    ("EROSKI", re.compile(r"\bEROSKI\b")),
    ("FARRUCO", re.compile(r"\bFARRUCO\b")),
    ("MAKRO", re.compile(r"\bMAKRO\b")),
    ("NAFTE", re.compile(r"\bNAFTE\b")),
    ("SIMPLY", re.compile(r"\bSIMPLY\b")),
    # Primeras marcas (con límites estrictos)
    ("MOEVE", re.compile(r"\b(?:MOEVE|CEPSA)\b")),
    ("REPSOL", re.compile(r"\bREPSOL\b")),
    ("CAMPSA", re.compile(r"\bCAMPSA\b")),
    ("PETRONOR", re.compile(r"\bPETRONOR\b")),
    ("BP", re.compile(r"\bBP\b")),
    ("GALP", re.compile(r"\bGALP\b")),
    ("SHELL", re.compile(r"\bSHELL\b")),
    ("DISA", re.compile(r"\bDISA\b")),
    ("AVIA", re.compile(r"\bAVIA\b")),
    ("Q8", re.compile(r"\bQ8\b")),
)

_CANONICAL_LOW_COST_GROUPS: frozenset[str] = frozenset(
    _BRAND_CANONICAL_GROUP.get(b, b) for b in LOW_COST_BRANDS
)
_CANONICAL_MAJOR_GROUPS: frozenset[str] = frozenset(
    _BRAND_CANONICAL_GROUP.get(b, b) for b in MAJOR_BRANDS
)


class FuelBrandConflictError(FuelError):
    """Error de validación por contradicción directa entre filtros de marca."""


class FuelBrandFilter(BaseModel):
    """Filtros de marca aplicables a las estaciones de servicio MITECO."""

    exclude_low_cost: bool = False
    major_brands_only: bool = False
    include_brands: list[str] = Field(default_factory=list)
    exclude_brands: list[str] = Field(default_factory=list)

    @property
    def is_active(self) -> bool:
        return bool(
            self.exclude_low_cost
            or self.major_brands_only
            or self.include_brands
            or self.exclude_brands
        )

    def summary_label(self) -> str | None:
        """Resumen legible y compacto del filtro de marcas activo."""
        parts: list[str] = []
        if self.major_brands_only:
            parts.append("solo primeras marcas")
        elif self.exclude_low_cost:
            parts.append("sin low-cost")
        if self.include_brands:
            parts.append(f"marcas={','.join(self.include_brands)}")
        if self.exclude_brands:
            parts.append(f"excluir={','.join(self.exclude_brands)}")
        return "; ".join(parts) if parts else None


@dataclass(frozen=True)
class BrandFilterResult:
    """Resultado de aplicar un filtro de marcas sobre estaciones candidatas."""

    kept: list[StationCandidate]
    excluded_count: int
    total_before: int
    active_summary: str | None = None


def normalize_rotulo(raw: str) -> str:
    """Normaliza un rótulo o nombre de marca (mayúsculas, sin tildes ni signos)."""
    nfkd = unicodedata.normalize("NFKD", raw.strip().upper())
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    spaced = re.sub(r"[^A-Z0-9]+", " ", ascii_only)
    return re.sub(r"\s+", " ", spaced).strip()


def canonicalize_brand_name(raw: str) -> str:
    """Resuelve alias comerciales reales al nombre canónico de marca en mayúsculas."""
    norm = normalize_rotulo(raw)
    if not norm:
        return ""
    if norm in _BRAND_CANONICAL_GROUP:
        return _BRAND_CANONICAL_GROUP[norm]
    compact = norm.replace(" ", "")
    for alias, canon in _BRAND_CANONICAL_GROUP.items():
        if compact == alias.replace(" ", ""):
            return canon
    for canon, pat in _BRAND_MATCH_PATTERNS:
        if pat.fullmatch(norm):
            return canon
    return norm


def parse_brand_inputs(values: Sequence[str] | None) -> list[str]:
    """Parsea flags repetibles o listas separadas por comas, normalizando y deduplicando."""
    if not values:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for entry in values:
        for part in entry.split(","):
            canon = canonicalize_brand_name(part)
            if canon and canon not in seen:
                seen.add(canon)
                result.append(canon)
    return result


def classify_rotulo(rotulo: str) -> tuple[tuple[str, ...], bool, bool]:
    """Clasifica un rótulo MITECO: `(marcas_canonicas, es_low_cost, es_primera_marca)`."""
    norm = normalize_rotulo(rotulo)
    if not norm:
        return (), False, False
    matched: list[str] = []
    for canon, pat in _BRAND_MATCH_PATTERNS:
        if pat.search(norm) and canon not in matched:
            matched.append(canon)
    is_low = any(m in _CANONICAL_LOW_COST_GROUPS for m in matched)
    is_major = any(m in _CANONICAL_MAJOR_GROUPS for m in matched)
    return tuple(matched), is_low, is_major


def validate_brand_filter(brand_filter: FuelBrandFilter) -> FuelBrandFilter:
    """Valida y normaliza un `FuelBrandFilter`, rechazando contradicciones directas."""
    inc = parse_brand_inputs(brand_filter.include_brands)
    exc = parse_brand_inputs(brand_filter.exclude_brands)

    overlap = [b for b in inc if b in exc]
    if overlap:
        raise FuelBrandConflictError(
            f"Contradicción de filtros de marca: {', '.join(overlap)} figura a la vez en "
            "--marca y --excluir-marca."
        )

    if brand_filter.exclude_low_cost:
        bad_low = [b for b in inc if b in _CANONICAL_LOW_COST_GROUPS]
        if bad_low:
            raise FuelBrandConflictError(
                f"Contradicción de filtros de marca: --sin-low-cost es incompatible con "
                f"--marca {','.join(bad_low)}."
            )

    if brand_filter.major_brands_only:
        non_major = [b for b in inc if b not in _CANONICAL_MAJOR_GROUPS]
        if non_major:
            raise FuelBrandConflictError(
                f"Contradicción de filtros de marca: --solo-primeras-marcas es incompatible con "
                f"--marca {','.join(non_major)}."
            )

    return FuelBrandFilter(
        exclude_low_cost=brand_filter.exclude_low_cost,
        major_brands_only=brand_filter.major_brands_only,
        include_brands=inc,
        exclude_brands=exc,
    )


def _matches_brand_token(rotulo_norm: str, matched_canon: tuple[str, ...], token: str) -> bool:
    if token in matched_canon:
        return True
    token_norm = normalize_rotulo(token)
    if not token_norm:
        return False
    return bool(re.search(rf"\b{re.escape(token_norm)}\b", rotulo_norm))


def apply_brand_filter(
    candidates: Sequence[StationCandidate],
    brand_filter: FuelBrandFilter,
) -> BrandFilterResult:
    """Filtra estaciones candidatas según los criterios validados de marca."""
    validated = validate_brand_filter(brand_filter)
    total = len(candidates)
    if not validated.is_active:
        return BrandFilterResult(
            kept=list(candidates),
            excluded_count=0,
            total_before=total,
            active_summary=None,
        )

    kept: list[StationCandidate] = []
    for cand in candidates:
        rot_norm = normalize_rotulo(cand.rotulo)
        matched_canon, is_low, is_major = classify_rotulo(cand.rotulo)
        if validated.major_brands_only and not is_major:
            continue
        if validated.exclude_low_cost and is_low:
            continue
        if validated.include_brands and not any(
            _matches_brand_token(rot_norm, matched_canon, tok) for tok in validated.include_brands
        ):
            continue
        if validated.exclude_brands and any(
            _matches_brand_token(rot_norm, matched_canon, tok) for tok in validated.exclude_brands
        ):
            continue
        kept.append(cand)

    return BrandFilterResult(
        kept=kept,
        excluded_count=total - len(kept),
        total_before=total,
        active_summary=validated.summary_label(),
    )


_DISCOUNT_PRICE_QUANT = Decimal("0.001")
_MIN_EFFECTIVE_PRICE = Decimal("0.010")
_MAX_EUR_L_DISCOUNT = Decimal("5.00")
_HUNDRED_DEC = Decimal("100")

# Alias de programas de fidelización reales en España -> marcas canónicas MITECO.
LOYALTY_PROGRAM_BRANDS: dict[str, tuple[str, ...]] = {
    "WAYLET": ("REPSOL", "CAMPSA", "PETRONOR"),
    "MOEVE GOW": ("MOEVE",),
    "CEPSA GOW": ("MOEVE",),
    "GOW": ("MOEVE",),
    "MI BP": ("BP",),
    "MIBP": ("BP",),
    "CARREFOUR": ("CARREFOUR",),
    "CHEQUEAHORRO": ("CARREFOUR",),
    "CLUB GALP": ("GALP",),
    "MUNDO GALP": ("GALP",),
    "SHELL CLUBSMART": ("SHELL",),
    "CLUBSMART": ("SHELL",),
}


class FuelDiscountValidationError(FuelBrandConflictError):
    """Error de validación (exit 2) en descuentos de fidelización por marca."""


@dataclass(frozen=True)
class BrandDiscountRule:
    """Regla compilada de descuento por programa de fidelización o marca."""

    raw_key: str
    raw_value: str
    target_brands: tuple[str, ...]
    kind: Literal["eur_l", "pct"]
    amount: Decimal


def _format_eur_l_discount(amount: Decimal) -> str:
    txt = f"{amount:.3f}"
    return txt[:-1] if txt.endswith("0") else txt


def _format_pct_discount(amount: Decimal) -> str:
    normalized = format(amount.normalize(), "f")
    return f"{normalized}%"


def _resolve_discount_target_brands(raw_key: str) -> tuple[str, ...]:
    norm_key = normalize_rotulo(raw_key)
    if not norm_key:
        raise FuelDiscountValidationError(
            f"Clave de descuento vacía o inválida: {raw_key!r}. Usa formato 'marca:valor'."
        )
    if norm_key in LOYALTY_PROGRAM_BRANDS:
        return LOYALTY_PROGRAM_BRANDS[norm_key]
    canon = canonicalize_brand_name(raw_key)
    return (canon or norm_key,)


def _parse_single_discount_value(
    raw_key: str, raw_val: str
) -> tuple[Literal["eur_l", "pct"], Decimal, str]:
    cleaned = raw_val.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        raise FuelDiscountValidationError(
            f"Descuento vacío para '{raw_key}'. Usa €/L (ej. 0.10) o porcentaje (ej. 8%)."
        )
    if cleaned.endswith("%"):
        num_str = cleaned[:-1].strip()
        try:
            pct = Decimal(num_str)
        except InvalidOperation as exc:
            raise FuelDiscountValidationError(
                f"Porcentaje de descuento inválido para '{raw_key}': {raw_val!r}."
            ) from exc
        if pct <= Decimal("0") or pct >= _HUNDRED_DEC:
            raise FuelDiscountValidationError(
                f"El porcentaje de descuento para '{raw_key}' debe ser > 0% y < 100% "
                f"(recibido: {raw_val!r})."
            )
        return "pct", pct, _format_pct_discount(pct)

    try:
        eur_l = Decimal(cleaned)
    except InvalidOperation as exc:
        raise FuelDiscountValidationError(
            f"Importe de descuento inválido para '{raw_key}': {raw_val!r}. "
            "Usa formato 'clave:0.10' o 'clave:8%'."
        ) from exc
    if eur_l <= Decimal("0") or eur_l > _MAX_EUR_L_DISCOUNT:
        raise FuelDiscountValidationError(
            f"El descuento €/L para '{raw_key}' debe estar entre > 0 y 5.00 €/L "
            f"(recibido: {raw_val!r})."
        )
    return "eur_l", eur_l, _format_eur_l_discount(eur_l)


def parse_brand_discounts(
    raw_items: Sequence[str] | Mapping[str, str] | None,
) -> dict[str, str]:
    """Parsea y valida descuentos de fidelización (`clave:valor`, €/L o %, coma decimal)."""
    if not raw_items:
        return {}
    result: dict[str, str] = {}
    if isinstance(raw_items, Mapping):
        pairs = list(raw_items.items())
    else:
        pairs = []
        for entry in raw_items:
            if not entry or not entry.strip():
                continue
            # Evita partir decimales españoles (ej. 'waylet:0,08,carrefour:8%').
            for chunk in re.split(r",(?=\s*[^,:]+:)", entry):
                part = chunk.strip()
                if not part:
                    continue
                if ":" not in part:
                    raise FuelDiscountValidationError(
                        f"Formato de descuento inválido: {part!r}. "
                        "Usa 'programa_o_marca:valor' (ej. 'waylet:0.10' o 'carrefour:8%')."
                    )
                k, v = part.split(":", 1)
                pairs.append((k, v))

    for raw_k, raw_v in pairs:
        key_clean = re.sub(r"\s+", "-", raw_k.strip().lower()).strip("-")
        if not key_clean:
            raise FuelDiscountValidationError(
                f"Clave de descuento vacía: '{raw_k}:{raw_v}'. Usa formato 'marca:valor'."
            )
        _resolve_discount_target_brands(key_clean)
        _, _, norm_val = _parse_single_discount_value(key_clean, str(raw_v))
        result[key_clean] = norm_val
    return result


def compile_brand_discounts(discounts: Mapping[str, str]) -> list[BrandDiscountRule]:
    """Compila un diccionario validado de descuentos en reglas evaluables."""
    normalized = parse_brand_discounts(discounts)
    rules: list[BrandDiscountRule] = []
    for key, val in normalized.items():
        targets = _resolve_discount_target_brands(key)
        kind, amount, norm_val = _parse_single_discount_value(key, val)
        rules.append(
            BrandDiscountRule(
                raw_key=key,
                raw_value=norm_val,
                target_brands=targets,
                kind=kind,
                amount=amount,
            )
        )
    return rules


def compute_effective_price(
    rotulo: str,
    pump_price_eur_l: Decimal,
    rules: Sequence[BrandDiscountRule],
) -> tuple[Decimal, Decimal, Decimal]:
    """Devuelve `(precio_poste, descuento_aplicado, precio_efectivo)` con suelo 0.010 €/L."""
    pump = pump_price_eur_l.quantize(_DISCOUNT_PRICE_QUANT, rounding=ROUND_HALF_UP)
    if not rules:
        return pump, Decimal("0.000"), pump
    rot_norm = normalize_rotulo(rotulo)
    matched_canon, _, _ = classify_rotulo(rotulo)
    best_discount = Decimal("0.000")
    for rule in rules:
        if any(_matches_brand_token(rot_norm, matched_canon, tok) for tok in rule.target_brands):
            if rule.kind == "pct":
                disc = (pump * rule.amount / _HUNDRED_DEC).quantize(
                    _DISCOUNT_PRICE_QUANT, rounding=ROUND_HALF_UP
                )
            else:
                disc = rule.amount.quantize(_DISCOUNT_PRICE_QUANT, rounding=ROUND_HALF_UP)
            if disc > best_discount:
                best_discount = disc
    effective = max(_MIN_EFFECTIVE_PRICE, pump - best_discount).quantize(
        _DISCOUNT_PRICE_QUANT, rounding=ROUND_HALF_UP
    )
    actual_discount = max(Decimal("0.000"), pump - effective).quantize(
        _DISCOUNT_PRICE_QUANT, rounding=ROUND_HALF_UP
    )
    return pump, actual_discount, effective


def apply_discounts_to_candidates(
    candidates: Sequence[StationCandidate],
    discounts: Mapping[str, str] | None,
) -> tuple[list[StationCandidate], list[str]]:
    """Aplica descuentos de fidelización a las estaciones candidatas y devuelve notas."""
    if not discounts:
        return list(candidates), []
    rules = compile_brand_discounts(discounts)
    if not rules:
        return list(candidates), []
    updated: list[StationCandidate] = []
    affected = 0
    for cand in candidates:
        base_pump = cand.pump_price_eur_l if cand.pump_price_eur_l is not None else cand.price_eur_l
        pump, disc, eff = compute_effective_price(cand.rotulo, base_pump, rules)
        if disc > Decimal("0"):
            affected += 1
        updated.append(
            cand.model_copy(
                update={
                    "pump_price_eur_l": pump,
                    "discount_applied_eur_l": disc,
                    "price_eur_l": eff,
                }
            )
        )
    summary = ", ".join(f"{r.raw_key}:{r.raw_value}" for r in rules)
    notes = [
        f"Descuentos de fidelización aplicados ({summary}; {affected}/{len(candidates)} "
        "estación(es) beneficiada(s)): el ranking usa el precio efectivo tras descuento "
        "(suelo 0.010 EUR/L)."
    ]
    return updated, notes


__all__ = [
    "BRAND_FILTER_ASSUMPTION",
    "LOW_COST_BRANDS",
    "LOYALTY_PROGRAM_BRANDS",
    "MAJOR_BRANDS",
    "BrandDiscountRule",
    "BrandFilterResult",
    "FuelBrandConflictError",
    "FuelBrandFilter",
    "FuelDiscountValidationError",
    "apply_brand_filter",
    "apply_discounts_to_candidates",
    "canonicalize_brand_name",
    "classify_rotulo",
    "compile_brand_discounts",
    "compute_effective_price",
    "normalize_rotulo",
    "parse_brand_discounts",
    "parse_brand_inputs",
    "validate_brand_filter",
]
