"""Normalización, clasificación y filtrado de marcas de gasolineras (Rótulo oficial MITECO)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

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


__all__ = [
    "BRAND_FILTER_ASSUMPTION",
    "LOW_COST_BRANDS",
    "MAJOR_BRANDS",
    "BrandFilterResult",
    "FuelBrandConflictError",
    "FuelBrandFilter",
    "apply_brand_filter",
    "canonicalize_brand_name",
    "classify_rotulo",
    "normalize_rotulo",
    "parse_brand_inputs",
    "validate_brand_filter",
]
