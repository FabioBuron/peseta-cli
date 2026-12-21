"""Validadores deterministas con checksum para identificadores españoles."""

import re

DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
_CIF_CONTROL_LETTERS = "JABCDEFGHI"
_CIF_LETTER_ONLY = frozenset({"P", "Q", "R", "S", "W", "N"})
_CIF_DIGIT_ONLY = frozenset({"A", "B", "E", "H"})
_CIF_ALLOWED_TYPES = frozenset("ABCDEFGHJNPQRSUVW")

_DNI_NIE_RE = re.compile(r"^([0-9XYZ])([0-9]{7})([A-Z])$")
_CIF_RE = re.compile(r"^([ABCDEFGHJNPQRSUVW])([0-9]{7})([0-9A-J])$")
_SPANISH_IBAN_RE = re.compile(r"^ES([0-9]{22})$")
_CUPS_RE = re.compile(r"^ES([0-9]{16})([A-Z]{2})(?:[0-9][A-Z])?$")
_MODERN_PLATE_RE = re.compile(r"^[0-9]{4}[BCDFGHJKLMNPRSTVWXYZ]{3}$")
_PROVINCIAL_PLATE_RE = re.compile(r"^([A-Z]{1,2})([0-9]{4})([A-Z]{1,2})$")
_NORM_SEP_RE = re.compile(r"[\s.-]+")
_INVISIBLE_CHARS = "\u200b\u200c\u200d\u2060\ufeff\u00ad"
_INVISIBLE_TRANS = str.maketrans("", "", _INVISIBLE_CHARS)
_NON_PLATE_UNIT_TOKENS: frozenset[str] = frozenset(
    {
        "kwh",
        "mwh",
        "gwh",
        "twh",
        "kwp",
        "mwp",
        "khz",
        "mhz",
        "ghz",
        "rpm",
        "ppm",
        "bps",
        "dbm",
        "kgy",
        "glp",
        "pcs",
        "gbp",
        "chf",
        "jpy",
        "pln",
        "czk",
        "dkk",
        "brl",
        "cny",
        "std",
        "utc",
        "cet",
        "pdf",
        "csv",
        "xml",
        "txt",
    }
)

SPANISH_PROVINCE_PREFIXES = frozenset(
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
    }
)


def normalize_identifier(value: str) -> str:
    """Normaliza caracteres invisibles, separadores OCR y mayúsculas de un identificador."""
    if any(c in value for c in _INVISIBLE_CHARS):
        cleaned = value.translate(_INVISIBLE_TRANS)
    else:
        cleaned = value
    return _NORM_SEP_RE.sub("", cleaned.strip().upper())


def is_valid_dni_nie(value: str) -> bool:
    """Valida DNI o NIE español comprobando la letra de control módulo 23."""
    norm = normalize_identifier(value)
    match = _DNI_NIE_RE.fullmatch(norm)
    if match is None:
        return False
    prefix, digits, letter = match.groups()
    nie_map = {"X": "0", "Y": "1", "Z": "2"}
    number = int(f"{nie_map.get(prefix, prefix)}{digits}")
    return letter == DNI_LETTERS[number % 23]


def is_valid_cif(value: str) -> bool:
    """Valida CIF español mediante suma ponderada y dígito/letra de control."""
    norm = normalize_identifier(value)
    match = _CIF_RE.fullmatch(norm)
    if match is None:
        return False
    entity_type, body, control = match.groups()
    if entity_type not in _CIF_ALLOWED_TYPES:
        return False

    even_sum = sum(int(body[idx]) for idx in (1, 3, 5))
    odd_sum = 0
    for idx in (0, 2, 4, 6):
        doubled = int(body[idx]) * 2
        odd_sum += (doubled // 10) + (doubled % 10)

    total = even_sum + odd_sum
    control_digit = (10 - (total % 10)) % 10
    control_letter = _CIF_CONTROL_LETTERS[control_digit]

    if entity_type in _CIF_LETTER_ONLY:
        return control == control_letter
    if entity_type in _CIF_DIGIT_ONLY:
        return control == str(control_digit)
    return control in {str(control_digit), control_letter}


def is_valid_spanish_iban(value: str) -> bool:
    """Valida un IBAN español (ES + 22 dígitos) según ISO 7064 módulo 97."""
    norm = normalize_identifier(value)
    if _SPANISH_IBAN_RE.fullmatch(norm) is None:
        return False
    rearranged = f"{norm[4:]}{norm[:4]}"
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    return int(numeric) % 97 == 1


def is_valid_cups(value: str) -> bool:
    """Valida un CUPS español (ES + 16 dígitos + 2 letras mod 529 + sufijo opcional)."""
    norm = normalize_identifier(value)
    match = _CUPS_RE.fullmatch(norm)
    if match is None:
        return False
    digits16, control_letters = match.groups()
    rem = int(digits16) % 529
    expected = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    return control_letters == expected


def is_valid_spanish_plate(value: str) -> bool:
    """Valida matrícula española en formato moderno (0000 BBB) o provincial."""
    norm = normalize_identifier(value)
    if _MODERN_PLATE_RE.fullmatch(norm) is not None:
        return norm[4:].lower() not in _NON_PLATE_UNIT_TOKENS
    match = _PROVINCIAL_PLATE_RE.fullmatch(norm)
    if match is None:
        return False
    province, _, _ = match.groups()
    return province in SPANISH_PROVINCE_PREFIXES
