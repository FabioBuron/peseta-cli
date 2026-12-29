"""Redactor determinista de PII española con puerta fail-closed."""

import json
import re
from collections.abc import Callable
from functools import lru_cache
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.privacy.validators import (
    is_valid_cif,
    is_valid_cups,
    is_valid_dni_nie,
    is_valid_spanish_iban,
    is_valid_spanish_plate,
    normalize_identifier,
)

PiiEntityType = Literal[
    "IBAN",
    "CUPS",
    "EMAIL",
    "DNI_NIE",
    "CIF",
    "MATRICULA",
    "TELEFONO",
]

_PROVINCE_ALT = "|".join(
    sorted(
        {
            "A",
            "AB",
            "AL",
            "AV",
            "B",
            "BA",
            "BI",
            "BU",
            "C",
            "CA",
            "CC",
            "CE",
            "CO",
            "CR",
            "CS",
            "CU",
            "GC",
            "GE",
            "GI",
            "GR",
            "GU",
            "H",
            "HU",
            "IB",
            "J",
            "L",
            "LE",
            "LO",
            "LU",
            "M",
            "MA",
            "ML",
            "MU",
            "NA",
            "O",
            "OR",
            "OU",
            "P",
            "PM",
            "PO",
            "S",
            "SA",
            "SE",
            "SG",
            "SO",
            "SS",
            "T",
            "TE",
            "TF",
            "TO",
            "V",
            "VA",
            "VI",
            "Z",
            "ZA",
        },
        key=len,
        reverse=True,
    )
)

_PATTERNS: tuple[tuple[PiiEntityType, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    (
        "IBAN",
        re.compile(r"(?<![A-Z0-9])ES(?:[\s.-]{0,8}\d){22}(?![A-Z0-9])", re.IGNORECASE),
        is_valid_spanish_iban,
    ),
    (
        "CUPS",
        re.compile(
            r"(?<![A-Z0-9])ES(?:[\s.-]{0,3}\d){16}[\s.-]{0,3}"
            r"[A-Z]{2}(?:[\s.-]{0,3}[0-9][A-Z])?(?![A-Z0-9])",
            re.IGNORECASE,
        ),
        is_valid_cups,
    ),
    (
        "EMAIL",
        re.compile(
            r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*"
            r"\s*@\s*[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9_-])"
        ),
        None,
    ),
    (
        "DNI_NIE",
        re.compile(
            r"(?:(?<![A-Z0-9])|(?<=DNI)|(?<=NIF)|(?<=NIE))"
            r"(?:[0-9XYZ](?:[ \t-]?\d){7}|[0-9]{1,2}\.\d{3}\.\d{3}"
            r"|[XYZ][ \t.-]?\d{1,4}\.\d{3}(?:\.\d{3})?)"
            r"[ \t.-]?[A-Z](?![A-Z0-9ÁÉÍÓÚÜÑ])",
            re.IGNORECASE,
        ),
        is_valid_dni_nie,
    ),
    (
        "CIF",
        re.compile(
            r"(?:(?<![A-Z0-9])|(?<=CIF))"
            r"[ABCDEFGHJNPQRSUVW](?:(?:[\s-]?\d){7}|[\s.-]?\d{2}\.\d{3}\.\d{2}[\s.-]?|\.\d{3}\.\d{4})"
            r"[\s.-]?[0-9A-J](?![A-Z0-9])",
            re.IGNORECASE,
        ),
        is_valid_cif,
    ),
    (
        "MATRICULA",
        re.compile(
            rf"(?<![A-Z0-9])(?:\d{{4}}[\s.-]?[BCDFGHJKLMNPRSTVWXYZ]{{3}}"
            rf"|(?:{_PROVINCE_ALT})[\s.-]\d{{4}}[\s.-][A-Z]{{1,2}})(?![A-Z0-9])",
            re.IGNORECASE,
        ),
        is_valid_spanish_plate,
    ),
    (
        "TELEFONO",
        re.compile(
            r"(?<![\d.,])(?:\(\s*(?:\+34|0034)\s*\)\s*|(?:\+34|0034)[\s.-]?)?"
            r"(?:[6789]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}|[6789]\d{2}[\s.-]?\d{2}[\s.-]?\d{2}[\s.-]?\d{2})"
            r"(?!\d|[.,]\d)"
        ),
        None,
    ),
)
# Equivalentes sin IGNORECASE sobre texto en mayúsculas (solo cuando len(upper) == len(text))
_PATTERNS_UPPER: tuple[tuple[PiiEntityType, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    (
        "IBAN",
        re.compile(r"(?<![A-Z0-9])ES(?:[\s.-]{0,8}\d){22}(?![A-Z0-9])"),
        is_valid_spanish_iban,
    ),
    (
        "CUPS",
        re.compile(
            r"(?<![A-Z0-9])ES(?:[\s.-]{0,3}\d){16}[\s.-]{0,3}"
            r"[A-Z]{2}(?:[\s.-]{0,3}[0-9][A-Z])?(?![A-Z0-9])"
        ),
        is_valid_cups,
    ),
    (
        "EMAIL",
        re.compile(
            r"(?<![A-Z0-9._%+-])[A-Z0-9_%+-]+(?:\.[A-Z0-9_%+-]+)*"
            r"\s*@\s*[A-Z0-9-]+(?:\.[A-Z0-9-]+)*\.[A-Z]{2,}(?![A-Z0-9_-])"
        ),
        None,
    ),
    (
        "DNI_NIE",
        re.compile(
            r"(?:(?<![A-Z0-9])|(?<=DNI)|(?<=NIF)|(?<=NIE))"
            r"(?:[0-9XYZ](?:[ \t-]?\d){7}|[0-9]{1,2}\.\d{3}\.\d{3}"
            r"|[XYZ][ \t.-]?\d{1,4}\.\d{3}(?:\.\d{3})?)"
            r"[ \t.-]?[A-Z](?![A-Z0-9ÁÉÍÓÚÜÑ])"
        ),
        is_valid_dni_nie,
    ),
    (
        "CIF",
        re.compile(
            r"(?:(?<![A-Z0-9])|(?<=CIF))"
            r"[ABCDEFGHJNPQRSUVW](?:(?:[\s-]?\d){7}|[\s.-]?\d{2}\.\d{3}\.\d{2}[\s.-]?|\.\d{3}\.\d{4})"
            r"[\s.-]?[0-9A-J](?![A-Z0-9])"
        ),
        is_valid_cif,
    ),
    (
        "MATRICULA",
        re.compile(
            rf"(?<![A-Z0-9])(?:\d{{4}}[\s.-]?[BCDFGHJKLMNPRSTVWXYZ]{{3}}"
            rf"|(?:{_PROVINCE_ALT})[\s.-]\d{{4}}[\s.-][A-Z]{{1,2}})(?![A-Z0-9])"
        ),
        is_valid_spanish_plate,
    ),
    (
        "TELEFONO",
        re.compile(
            r"(?<![\d.,])(?:\(\s*(?:\+34|0034)\s*\)\s*|(?:\+34|0034)[\s.-]?)?"
            r"(?:[6789]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}|[6789]\d{2}[\s.-]?\d{2}[\s.-]?\d{2}[\s.-]?\d{2})"
            r"(?!\d|[.,]\d)"
        ),
        None,
    ),
)
# Pre-filtros exactos (condiciones necesarias matemáticas, 0 pérdida de recall)
_ES_PRE_RE = re.compile(r"ES[\s.-]{0,8}\d")
_DIG_ALPHA_PRE_RE = re.compile(r"\d[\s.-]?[A-Z]")
_CIF_PRE_RE = re.compile(r"[ABCDEFGHJNPQRSUVW][\s.-]?\d[\s.-]?\d")
_TEL_PRE_RE = re.compile(r"[6789]\d{2}[\s.-]?\d{2}")
_NON_DIGIT_RE = re.compile(r"\D")
_ISO_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:\D|$)")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_HEX_LETTERS = frozenset("abcdefABCDEF")
_INVISIBLE_CHARS = "\u200b\u200c\u200d\u2060\ufeff\u00ad"
_INVISIBLE_TRANS = str.maketrans("", "", _INVISIBLE_CHARS)
_SPACE_RE = re.compile(r"\s+")


@lru_cache(maxsize=1)
def _load_allowlisted_sac_emails() -> frozenset[str]:
    """Carga perezosamente correos corporativos SAC verificados en `insurers_spain.json`."""
    try:
        raw = files("peseta_core.data").joinpath("insurers_spain.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return frozenset()
    allowed: set[str] = set()
    note_email_re = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
    for entry in data.get("insurers", ()):
        if not isinstance(entry, dict):
            continue
        for field in ("sac_email", "cancellation_email"):
            val = entry.get(field)
            if isinstance(val, str) and "@" in val and val != "[CANAL_NO_VERIFICADO]":
                allowed.add(val.strip().lower())
        notes_val = entry.get("notes")
        if isinstance(notes_val, str) and "@" in notes_val:
            for matched in note_email_re.findall(notes_val):
                allowed.add(matched.rstrip(".,;:").lower())
    return frozenset(allowed)


def _is_allowlisted_corporate_email(raw_value: str) -> bool:
    """Devuelve True solo si el correo coincide exactamente con un SAC verificado."""
    return raw_value.lower() in _load_allowlisted_sac_emails()


def _is_inside_sha256_hex(text: str, start: int, end: int) -> bool:
    """Evita falsos positivos de TELEFONO dentro de un digest SHA-256 hexadecimal."""
    lo = start
    hi = end
    length = len(text)
    while lo > 0 and text[lo - 1] in _HEX_CHARS:
        lo -= 1
    while hi < length and text[hi] in _HEX_CHARS:
        hi += 1
    if hi - lo != 64:
        return False
    if lo > 0 and text[lo - 1].isalnum():
        return False
    if hi < length and text[hi].isalnum():
        return False
    hex_letter_count = sum(1 for ch in text[lo:hi] if ch in _HEX_LETTERS)
    return hex_letter_count >= 8


def _strip_invisible(text: str) -> str:
    """Elimina caracteres invisibles de ancho cero o guiones suaves si están presentes."""
    if any(ch in text for ch in _INVISIBLE_CHARS):
        return text.translate(_INVISIBLE_TRANS)
    return text


class PiiLeakError(ValueError):
    """Error lanzado por la puerta fail-closed si persiste PII sin redactar."""


class PiiFinding(BaseModel):
    """Hallazgo individual de PII redactada."""

    entity_type: PiiEntityType
    placeholder: str
    start: int
    end: int


class RedactionResult(BaseModel):
    """Resultado completo de la redacción determinista de PII."""

    redacted_text: str
    findings: list[PiiFinding] = Field(default_factory=list)
    mapping: dict[str, str] = Field(default_factory=dict)

    @property
    def has_pii(self) -> bool:
        """Indica si se detectó al menos una entidad PII."""
        return len(self.findings) > 0


def _overlaps(start: int, end: int, occupied: list[tuple[int, int]]) -> bool:
    """Comprueba si el intervalo [start, end) solapa con alguno ya ocupado."""
    return any(start < occ_end and end > occ_start for occ_start, occ_end in occupied)


def _canonical_key(entity_type: PiiEntityType, raw_value: str) -> str:
    """Normaliza una entidad para asignar placeholders consistentes al repetirse."""
    if entity_type == "EMAIL":
        return _SPACE_RE.sub("", raw_value).lower()
    if entity_type == "TELEFONO":
        digits = _NON_DIGIT_RE.sub("", raw_value)
        if digits.startswith("0034") and len(digits) == 13:
            digits = digits[4:]
        elif digits.startswith("34") and len(digits) == 11:
            digits = digits[2:]
        return digits
    return normalize_identifier(raw_value)


def _iter_candidate_patterns(
    cleaned: str,
) -> tuple[
    str,
    list[tuple[PiiEntityType, re.Pattern[str], Callable[[str], bool] | None]],
]:
    """Selecciona únicamente los regexes con posibilidad matemática de coincidir."""
    upper = cleaned.upper()
    if (
        len(upper) != len(cleaned)
        or "\u0131" in cleaned
        or "\u017f" in cleaned
        or "\u212a" in cleaned
    ):
        return cleaned, list(_PATTERNS)
    active: list[tuple[PiiEntityType, re.Pattern[str], Callable[[str], bool] | None]] = []
    if "ES" in upper and _ES_PRE_RE.search(upper) is not None:
        active.append(_PATTERNS_UPPER[0])  # IBAN
        active.append(_PATTERNS_UPPER[1])  # CUPS
    if "@" in upper:
        active.append(_PATTERNS_UPPER[2])  # EMAIL
    has_dig_alpha = _DIG_ALPHA_PRE_RE.search(upper) is not None
    if has_dig_alpha:
        active.append(_PATTERNS_UPPER[3])  # DNI_NIE
    if _CIF_PRE_RE.search(upper) is not None:
        active.append(_PATTERNS_UPPER[4])  # CIF
    if has_dig_alpha:
        active.append(_PATTERNS_UPPER[5])  # MATRICULA
    if _TEL_PRE_RE.search(upper) is not None:
        active.append(_PATTERNS_UPPER[6])  # TELEFONO
    return upper, active


def redact_pii(text: str) -> RedactionResult:
    """Detecta y sustituye PII española por placeholders deterministas."""
    if not text:
        return RedactionResult(redacted_text=text)
    cleaned = _strip_invisible(text)
    scan_text, active_patterns = _iter_candidate_patterns(cleaned)
    if not active_patterns:
        return RedactionResult(redacted_text=cleaned)

    occupied: list[tuple[int, int]] = []
    raw_matches: list[tuple[int, int, PiiEntityType, str]] = []

    for entity_type, pattern, validator in active_patterns:
        for match in pattern.finditer(scan_text):
            start, end = match.span()
            if _overlaps(start, end, occupied):
                continue
            raw_value = cleaned[start:end]
            if entity_type == "EMAIL" and _is_allowlisted_corporate_email(raw_value):
                continue
            if entity_type == "DNI_NIE" and _ISO_DATE_PREFIX_RE.match(raw_value):
                continue
            if entity_type == "TELEFONO" and _is_inside_sha256_hex(cleaned, start, end):
                continue
            if validator is not None and not validator(raw_value):
                continue
            occupied.append((start, end))
            raw_matches.append((start, end, entity_type, raw_value))

    if not raw_matches:
        return RedactionResult(redacted_text=cleaned)

    raw_matches.sort(key=lambda item: item[0])

    counters: dict[PiiEntityType, int] = {}
    key_to_placeholder: dict[tuple[PiiEntityType, str], str] = {}
    mapping: dict[str, str] = {}
    findings: list[PiiFinding] = []
    chunks: list[str] = []
    cursor = 0

    for start, end, entity_type, raw_value in raw_matches:
        canon = _canonical_key(entity_type, raw_value)
        cache_key = (entity_type, canon)
        placeholder = key_to_placeholder.get(cache_key)
        if placeholder is None:
            next_idx = counters.get(entity_type, 0) + 1
            counters[entity_type] = next_idx
            placeholder = f"[{entity_type}_{next_idx}]"
            key_to_placeholder[cache_key] = placeholder
            mapping[placeholder] = raw_value

        chunks.append(cleaned[cursor:start])
        chunks.append(placeholder)
        findings.append(
            PiiFinding(
                entity_type=entity_type,
                placeholder=placeholder,
                start=start,
                end=end,
            )
        )
        cursor = end

    chunks.append(cleaned[cursor:])
    return RedactionResult(
        redacted_text="".join(chunks),
        findings=findings,
        mapping=mapping,
    )


def contains_pii(text: str) -> bool:
    """Devuelve True si el texto contiene alguna entidad PII válida sin construir copias."""
    if not text:
        return False
    cleaned = _strip_invisible(text)
    scan_text, active_patterns = _iter_candidate_patterns(cleaned)
    for entity_type, pattern, validator in active_patterns:
        for match in pattern.finditer(scan_text):
            start, end = match.span()
            raw_value = cleaned[start:end]
            if entity_type == "EMAIL" and _is_allowlisted_corporate_email(raw_value):
                continue
            if entity_type == "DNI_NIE" and _ISO_DATE_PREFIX_RE.match(raw_value):
                continue
            if entity_type == "TELEFONO" and _is_inside_sha256_hex(cleaned, start, end):
                continue
            if validator is None or validator(raw_value):
                return True
    return False


def assert_no_pii(text: str, *, context: str = "outbound payload") -> str:
    """Bloquea el texto si contiene PII sin redactar sin filtrar valores en el error."""
    if not text:
        return text
    cleaned = _strip_invisible(text)
    scan_text, active_patterns = _iter_candidate_patterns(cleaned)
    if not active_patterns:
        return text

    occupied: list[tuple[int, int]] = []
    found_types: set[PiiEntityType] = set()
    for entity_type, pattern, validator in active_patterns:
        for match in pattern.finditer(scan_text):
            start, end = match.span()
            if occupied and _overlaps(start, end, occupied):
                continue
            raw_value = cleaned[start:end]
            if validator is not None and not validator(raw_value):
                continue
            if entity_type == "EMAIL" and _is_allowlisted_corporate_email(raw_value):
                continue
            if entity_type == "DNI_NIE" and _ISO_DATE_PREFIX_RE.match(raw_value):
                continue
            if entity_type == "TELEFONO" and _is_inside_sha256_hex(cleaned, start, end):
                continue
            occupied.append((start, end))
            found_types.add(entity_type)

    if found_types:
        found_summary = ", ".join(sorted(found_types))
        raise PiiLeakError(
            f"PII detectada en {context} ({found_summary}); bloqueado por política fail-closed."
        )
    return text
