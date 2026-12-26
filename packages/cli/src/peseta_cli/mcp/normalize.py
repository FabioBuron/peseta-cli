"""Normalización tolerante de entradas LLM/español para el servidor MCP de peseta."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

ProfileMode = Literal["ask", "use_saved", "always", "new"]

_ALLOWED_FUELS: tuple[str, ...] = ("G95E5", "G98E5", "GOA", "GOA_PLUS", "GLP")
_ALLOWED_PROFILE_MODES: tuple[str, ...] = (
    "ask",
    "use_saved",
    "ignore_saved",
    "new",
    "always",
    "never",
)
_ALLOWED_TERRITORIES: tuple[str, ...] = ("peninsula", "baleares", "canarias", "ceuta", "melilla")
_ALLOWED_BONO_SOCIAL: tuple[str, ...] = ("ninguno", "vulnerable", "vulnerable_severo")

_FUEL_ALIASES_EXTRA: dict[str, str] = {
    "gasolina": "G95E5",
    "gasolina95": "G95E5",
    "sinplomo95": "G95E5",
    "sinplomo": "G95E5",
    "sp95": "G95E5",
    "g95": "G95E5",
    "g95e5": "G95E5",
    "e5": "G95E5",
    "95": "G95E5",
    "gasolina98": "G98E5",
    "sinplomo98": "G98E5",
    "sp98": "G98E5",
    "g98": "G98E5",
    "g98e5": "G98E5",
    "98": "G98E5",
    "diesel": "GOA",
    "diesela": "GOA",
    "gasoil": "GOA",
    "gasoila": "GOA",
    "gasoleo": "GOA",
    "gasoleoa": "GOA",
    "goa": "GOA",
    "diesel+": "GOA_PLUS",
    "dieselplus": "GOA_PLUS",
    "dieselpremium": "GOA_PLUS",
    "gasoil+": "GOA_PLUS",
    "gasoila+": "GOA_PLUS",
    "gasoleo+": "GOA_PLUS",
    "gasoleoa+": "GOA_PLUS",
    "goa+": "GOA_PLUS",
    "goaplus": "GOA_PLUS",
    "goa_plus": "GOA_PLUS",
    "glp": "GLP",
    "autogas": "GLP",
    "lpg": "GLP",
}

_PERCENT_WORDS: dict[str, int] = {
    "lleno": 100,
    "completo": 100,
    "full": 100,
    "trescuartos": 75,
    "3/4": 75,
    "medio": 50,
    "mitad": 50,
    "mediodeposito": 50,
    "1/2": 50,
    "cuarto": 25,
    "uncuarto": 25,
    "1/4": 25,
    "reserva": 15,
    "vacio": 0,
}

_BRAND_ALIASES: dict[str, str] = {
    "cepsa": "moeve",
    "plenoil": "plenergy",
    "eleclerc": "e.leclerc",
    "leclerc": "e.leclerc",
    "e leclerc": "e.leclerc",
    "bon area": "bonarea",
    "ballen oil": "ballenoil",
    "petro prix": "petroprix",
    "gas express": "gasexpress",
    "easy gas": "easygas",
    "fast fuel": "fast fuel",
    "low cost": "low cost",
    "family cash": "family cash",
}

_TERRITORY_ALIASES: dict[str, str] = {
    "peninsula": "peninsula",
    "peninsular": "peninsula",
    "espeninsula": "peninsula",
    "peninsulabaleares": "peninsula",
    "peninsulaybaleares": "peninsula",
    "baleares": "baleares",
    "illesbalears": "baleares",
    "islasbaleares": "baleares",
    "canarias": "canarias",
    "islascanarias": "canarias",
    "ceuta": "ceuta",
    "melilla": "melilla",
}

_BONO_ALIASES: dict[str, str] = {
    "ninguno": "ninguno",
    "no": "ninguno",
    "none": "ninguno",
    "sinbono": "ninguno",
    "vulnerable": "vulnerable",
    "vulnerablesevero": "vulnerable_severo",
    "severo": "vulnerable_severo",
}

_PROFILE_MODE_ALIASES: dict[str, ProfileMode] = {
    "ask": "ask",
    "preguntar": "ask",
    "use_saved": "use_saved",
    "usesaved": "use_saved",
    "saved": "use_saved",
    "perfil": "use_saved",
    "always": "always",
    "siempre": "always",
    "new": "new",
    "nuevo": "new",
    "ignore_saved": "new",
    "ignoresaved": "new",
    "ignore": "new",
    "never": "new",
    "nunca": "new",
}

_UNIT_SUFFIX_RE = re.compile(
    r"\s*(?:€/mes|eur/mes|€/h|eur/h|eur|€|l/100\s*km|l/100|kwh/100\s*km|kwh/100|"
    r"kwh|kw|mbps|gb|litros?|l|km|meses?|m|%)+\s*$",
    re.IGNORECASE,
)
_URL_PREFIX_RE = re.compile(r"^https?://", re.IGNORECASE)
_MAPS_DOMAIN_RE = re.compile(
    r"^(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.|maps\.)?google\.(?:com|es)/maps|"
    r"maps\.apple\.com|consent\.google\.com)\b",
    re.IGNORECASE,
)


class McpInputValidationError(ValueError):
    """Error legible y estructurado ante entradas inválidas en tools MCP."""

    def __init__(
        self,
        *,
        field: str,
        value: Any,
        message: str,
        allowed_values: list[str] | None = None,
        hint: str = "Corrige el valor y vuelve a invocar la tool.",
    ) -> None:
        super().__init__(message)
        self.field = field
        self.value = value
        self.message = message
        self.allowed_values = allowed_values
        self.hint = hint

    def to_error_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": "INVALID_INPUT",
            "field": self.field,
            "message": self.message,
            "hint": self.hint,
        }
        if self.allowed_values is not None:
            payload["allowed_values"] = self.allowed_values
        return payload


def _strip_accents_lower(raw: str) -> str:
    nfkd = unicodedata.normalize("NFKD", raw.strip().lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _compact_key(raw: str, *, keep_chars: str = "") -> str:
    clean = _strip_accents_lower(raw)
    return "".join(ch for ch in clean if ch.isalnum() or ch in keep_chars)


def _split_list_tokens(raw: list[str] | str) -> list[str]:
    entries = [raw] if isinstance(raw, str) else list(raw)
    tokens: list[str] = []
    for entry in entries:
        for part in str(entry).split(","):
            item = part.strip()
            if item:
                tokens.append(item)
    return tokens


def normalize_fuel_type(raw: str | None, *, field: str = "fuel_type") -> str | None:
    """Normaliza alias españoles de carburante al código canónico de peseta_core."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    key = _compact_key(cleaned, keep_chars="+_")
    resolved = _FUEL_ALIASES_EXTRA.get(key)
    if resolved is None:
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"Carburante no válido: {raw!r}.",
            allowed_values=list(_ALLOWED_FUELS),
            hint="Ejemplos válidos: 'G95E5' ('gasolina 95'), 'GOA' ('diésel'), 'GLP'.",
        )
    return resolved


_MULTI_DOT_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:\.\d{3}){2,}$")
_SINGLE_DOT_THOUSANDS_RE = re.compile(r"^-?\d{1,3}\.\d{3}$")
_K_SUFFIX_RE = re.compile(r"^(-?\d+(?:[.,]\d+)?)[kK]$")
_CURRENCY_RE = re.compile(r"(?:€|eur\b)", re.IGNORECASE)


def normalize_decimal(
    raw: int | float | Decimal | str | None,
    *,
    field: str,
    min_value: Decimal | None = None,
    max_value: Decimal | None = None,
    allow_thousands_dot: bool = False,
) -> Decimal | None:
    """Convierte números o strings europeos ('4,6', '180.000 €', '150k') a Decimal validado."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"Valor booleano no válido para '{field}'.",
            hint="Introduce un valor numérico.",
        )
    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, (int, float)):
        val = Decimal(str(raw))
    else:
        text = raw.strip()
        if not text:
            return None
        has_currency = bool(_CURRENCY_RE.search(text))
        text = _UNIT_SUFFIX_RE.sub("", text).strip()
        compact_text = text.replace(" ", "").replace("\u00a0", "")
        k_match = _K_SUFFIX_RE.fullmatch(compact_text)
        multiplier = Decimal("1")
        if k_match is not None:
            compact_text = k_match.group(1)
            multiplier = Decimal("1000")
        if "," in compact_text and "." in compact_text:
            # Formato español "1.234,56" -> "1234.56" si la coma va al final
            if compact_text.rfind(",") > compact_text.rfind("."):
                compact_text = compact_text.replace(".", "").replace(",", ".")
            else:
                compact_text = compact_text.replace(",", "")
        elif _MULTI_DOT_THOUSANDS_RE.fullmatch(compact_text):
            # Formato español con varios separadores de miles: "1.200.000" -> "1200000"
            compact_text = compact_text.replace(".", "")
        elif (
            (allow_thousands_dot or has_currency)
            and multiplier == Decimal("1")
            and _SINGLE_DOT_THOUSANDS_RE.fullmatch(compact_text)
        ):
            # Formato español de miles en importes/kWh/km: "180.000 €", "1.250" -> "180000", "1250"
            compact_text = compact_text.replace(".", "")
        elif "," in compact_text:
            compact_text = compact_text.replace(",", ".")
        try:
            val = Decimal(compact_text) * multiplier
        except InvalidOperation as exc:
            raise McpInputValidationError(
                field=field,
                value=raw,
                message=f"Valor numérico inválido en '{field}': {raw!r}.",
                hint="Usa un número como 4.6, '4,6' o '180.000 €'.",
            ) from exc

    if not val.is_finite() or abs(val) > Decimal("1e12"):
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"Valor numérico fuera de rango en '{field}': {raw!r}.",
            hint="Introduce un número finito y realista.",
        )
    if min_value is not None and val < min_value:
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"'{field}' debe ser >= {min_value} (recibido {val}).",
        )
    if max_value is not None and val > max_value:
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"'{field}' debe ser <= {max_value} (recibido {val}).",
        )
    return val


def normalize_number(
    raw: int | float | Decimal | str | None,
    *,
    field: str,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float | None:
    """Wrapper float sobre normalize_decimal con validación de rango."""
    dec = normalize_decimal(
        raw,
        field=field,
        min_value=Decimal(str(min_value)) if min_value is not None else None,
        max_value=Decimal(str(max_value)) if max_value is not None else None,
    )
    return float(dec) if dec is not None else None


def normalize_int(
    raw: int | float | str | None,
    *,
    field: str,
    min_value: int | None = None,
    max_value: int | None = None,
    allow_thousands_dot: bool = True,
) -> int | None:
    """Convierte enteros o strings numéricos simples ('5 meses', '1.200') a int validado."""
    dec = normalize_decimal(
        raw,
        field=field,
        min_value=Decimal(min_value) if min_value is not None else None,
        max_value=Decimal(max_value) if max_value is not None else None,
        allow_thousands_dot=allow_thousands_dot,
    )
    if dec is None:
        return None
    if dec != dec.to_integral_value():
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"'{field}' debe ser un número entero (recibido {raw!r}).",
        )
    return int(dec)


def normalize_percent_level(
    raw: int | float | Decimal | str | None,
    *,
    field: str = "initial_fuel_pct",
) -> int | None:
    """Normaliza niveles porcentuales o expresiones ('lleno', '3/4', 'medio', '80%')."""
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        word_key = _compact_key(stripped, keep_chars="/")
        if word_key in _PERCENT_WORDS:
            return _PERCENT_WORDS[word_key]
    dec = normalize_decimal(
        raw,
        field=field,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
    )
    if dec is None:
        return None
    return int(dec.to_integral_value())


def _looks_like_url(text: str) -> bool:
    s = text.strip()
    return bool(_URL_PREFIX_RE.match(s) or _MAPS_DOMAIN_RE.match(s))


def route_embedded_maps_url(
    origin: str | None,
    destination: str | None,
    maps_url: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Redirige URLs pegadas en origin/destination hacia maps_url sin saltar anti-SSRF."""
    eff_origin = origin.strip() if origin and origin.strip() else None
    eff_dest = destination.strip() if destination and destination.strip() else None
    eff_url = maps_url.strip() if maps_url and maps_url.strip() else None

    if eff_url is None:
        if eff_origin is not None and _looks_like_url(eff_origin):
            if eff_dest is None or eff_dest == eff_origin:
                eff_url = eff_origin
                eff_origin = None
                if eff_dest == eff_url:
                    eff_dest = None
        elif eff_dest is not None and _looks_like_url(eff_dest) and eff_origin is None:
            eff_url = eff_dest
            eff_dest = None
    return eff_origin, eff_dest, eff_url


def normalize_brands(
    raw: list[str] | str | None,
    *,
    field: str = "brands",
) -> list[str] | None:
    """Normaliza marcas de estaciones (minúsculas, sin tildes, alias Cepsa/Plenoil)."""
    if raw is None:
        return None
    tokens = _split_list_tokens(raw)
    if not tokens:
        return None
    out: list[str] = []
    for token in tokens:
        clean = re.sub(r"\s+", " ", _strip_accents_lower(token))
        canonical = _BRAND_ALIASES.get(clean, clean)
        if canonical and canonical not in out:
            out.append(canonical)
    return out or None


_BOOL_TRUE_VALUES: frozenset[str] = frozenset({"true", "si", "yes", "y", "1", "on", "verdadero"})
_BOOL_FALSE_VALUES: frozenset[str] = frozenset({"false", "no", "n", "0", "off", "falso"})


def normalize_bool(raw: Any, *, field: str) -> bool | None:
    """Convierte booleanos o strings relajados ('si', 'sí', 'true', 'no', '0') a bool."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        key = _strip_accents_lower(raw)
        if not key:
            return None
        if key in _BOOL_TRUE_VALUES:
            return True
        if key in _BOOL_FALSE_VALUES:
            return False
    raise McpInputValidationError(
        field=field,
        value=raw,
        message=f"Valor booleano no válido en '{field}': {raw!r}.",
        allowed_values=["true", "false"],
        hint="Usa true/false o 'si'/'no'.",
    )


def normalize_brand_discounts(
    raw: dict[str, Any] | list[str] | str | None,
) -> list[str] | None:
    """Acepta descuentos como dict, lista o cadena separada por comas normalizando alias."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        entries = [f"{k}:{v}" for k, v in raw.items() if str(k).strip()]
    elif isinstance(raw, str):
        entries = [raw]
    else:
        entries = list(raw)
    tokens: list[str] = []
    for entry in entries:
        # Preserva comas decimales europeas como 'cepsa:0,10,repsol:0,05' o 'e.leclerc:0,05'.
        for part in re.split(r",(?=\s*[^,:]+:)", str(entry)):
            item = part.strip(" ,\t\r\n")
            if item:
                tokens.append(item)
    if not tokens:
        return None
    out: list[str] = []
    for token in tokens:
        if ":" in token:
            brand, value = token.split(":", 1)
            norm_brand = _BRAND_ALIASES.get(
                re.sub(r"\s+", " ", _strip_accents_lower(brand)),
                _strip_accents_lower(brand),
            )
            out.append(f"{norm_brand}:{value.strip().replace(',', '.')}")
        else:
            out.append(token.strip())
    return out or None


def normalize_streaming(raw: list[str] | str | None) -> list[str] | None:
    """Normaliza servicios de streaming validando contra VALID_STREAMING_SERVICES."""
    if raw is None:
        return None
    from peseta_core.telco import (
        VALID_STREAMING_SERVICES,
        TelcoError,
        normalize_streaming_services,
    )

    tokens = _split_list_tokens(raw)
    if not tokens:
        return None
    try:
        return [str(s) for s in normalize_streaming_services(tokens)]
    except TelcoError as exc:
        raise McpInputValidationError(
            field="streaming",
            value=raw,
            message=str(exc),
            allowed_values=list(VALID_STREAMING_SERVICES),
            hint="Ejemplos válidos: 'netflix', 'prime', 'disney+', 'max', 'movistar+', 'dazn'.",
        ) from exc


def normalize_telco_networks(
    raw: list[str] | str | None,
    *,
    field: str = "networks",
) -> list[str] | None:
    """Normaliza redes de fibra/móvil validando contra VALID_TELCO_NETWORKS."""
    if raw is None:
        return None
    from peseta_core.telco import (
        VALID_TELCO_NETWORKS,
        TelcoError,
    )
    from peseta_core.telco import normalize_telco_networks as _core_normalize_networks

    tokens = _split_list_tokens(raw)
    if not tokens:
        return None
    try:
        return [str(n) for n in _core_normalize_networks(tokens)]
    except TelcoError as exc:
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=str(exc),
            allowed_values=list(VALID_TELCO_NETWORKS),
            hint="Ejemplos válidos: 'movistar', 'orange', 'vodafone', 'masorange', 'digi'.",
        ) from exc


def normalize_profile_mode(raw: str | None) -> ProfileMode | None:
    """Normaliza profile_mode aceptando 'ignore_saved' como alias de 'new'."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    key = _compact_key(cleaned, keep_chars="_")
    resolved = _PROFILE_MODE_ALIASES.get(key)
    if resolved is None:
        raise McpInputValidationError(
            field="profile_mode",
            value=raw,
            message=f"profile_mode inválido: {raw!r}.",
            allowed_values=list(_ALLOWED_PROFILE_MODES),
            hint="Usa 'ask', 'use_saved', 'ignore_saved' ('new') o 'always'.",
        )
    return resolved


def normalize_territory(raw: str | None, *, field: str = "territory") -> str | None:
    """Normaliza territorio fiscal (península, baleares, canarias, ceuta, melilla)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    resolved = _TERRITORY_ALIASES.get(_compact_key(cleaned))
    if resolved is None:
        raise McpInputValidationError(
            field=field,
            value=raw,
            message=f"Territorio inválido: {raw!r}.",
            allowed_values=list(_ALLOWED_TERRITORIES),
        )
    return resolved


def normalize_bono_social(raw: str | None) -> str | None:
    """Normaliza nivel de bono social eléctrico."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    resolved = _BONO_ALIASES.get(_compact_key(cleaned))
    if resolved is None:
        raise McpInputValidationError(
            field="bono_social",
            value=raw,
            message=f"Bono social inválido: {raw!r}.",
            allowed_values=list(_ALLOWED_BONO_SOCIAL),
        )
    return resolved


def format_validation_hint(field: str, value: Any, allowed: list[str]) -> str:
    """Helper breve para errores de validación de enumerados."""
    return f"Valor inválido en '{field}': {value!r}. Opciones: {', '.join(allowed)}."
