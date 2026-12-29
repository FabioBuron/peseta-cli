"""Escudo PII fail-closed reforzado para facturas españolas (Capa 1 + Capa 2)."""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from peseta_core.privacy.redactor import (
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    redact_pii,
)

ShieldEntityType = Literal[
    "IBAN",
    "CUPS",
    "EMAIL",
    "DNI_NIE",
    "CIF",
    "MATRICULA",
    "TELEFONO",
    "TARJETA",
    "CONTRATO",
    "TITULAR",
    "DIRECCION",
    "PERSONA",
    "ORGANIZACION_PERSONAL",
]
ShieldLayer = Literal["layer1_regex", "layer2_ner", "layer2_slm"]

_NON_DIGIT_RE = re.compile(r"\D")
_INVISIBLE_CHARS = "\u200b\u200c\u200d\u2060\ufeff\u00ad"
_INVISIBLE_TRANS = str.maketrans("", "", _INVISIBLE_CHARS)
_PLACEHOLDER_TOKEN_RE = re.compile(
    r"\[(?:IBAN|CUPS|EMAIL|DNI_NIE|CIF|MATRICULA|TELEFONO|TARJETA|CONTRATO|"
    r"TITULAR|DIRECCION|PERSONA|ORGANIZACION_PERSONAL)(?:_\d+)?\]"
)

# Candidato de tarjeta bancaria (13..19 dígitos con espacios/guiones), validado con Luhn
_CARD_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\d[\s-]?){12,18}\d(?![A-Za-z0-9])")

# CUPS con etiqueta explícita (atrapa CUPS sintéticos o con letra de control dañada por OCR)
_LABELED_CUPS_RE = re.compile(
    r"(?i)(?P<label>\bCUPS\s*[:#-]?\s*)"
    r"(?P<val>(?!\[CUPS(?:_\d+)?\])"
    r"ES[ \t.-]?\d(?:[ \t.-]?\d){15}[ \t.-]?[A-Z0-9]{2,4}(?![A-Z0-9]))"
)
_EXISTING_CUPS_PH_RE = re.compile(r"\[CUPS_(\d+)\]")

# Referencias de contrato, póliza, cliente o mandato SEPA (preserva etiqueta)
_LABELED_CONTRACT_RE = re.compile(
    r"(?i)(?P<label>"
    r"(?:n[º°.]?\s*(?:de\s+)?|ref(?:erencia)?\.?\s*(?:de\s+)?)?"
    r"(?:contrato|p[oó]liza|mandato(?:\s+sepa)?|sepa|referencia\s+sepa|"
    r"cuenta\s+contrato|id\.?\s*cliente|n[º°.]?\s*cliente)"
    r"\s*[:#]\s*)"
    r"(?P<val>(?!\[(?:CONTRATO|CUPS|IBAN|DNI_NIE|CIF|TITULAR|DIRECCION|PERSONA)(?:_\d+)?\])"
    r"[A-Z0-9][A-Z0-9./-]{4,36})"
)
_BARE_SEPA_MANDATE_RE = re.compile(
    r"(?i)(?P<label>\b(?:mandato\s+sepa|ref(?:erencia)?\s+mandato)\s+)"
    r"(?P<val>(?!\[CONTRATO(?:_\d+)?\])[A-Z0-9][A-Z0-9./-]{5,36})"
)

# Líneas de titular / cliente / tomador / asegurado (preserva etiqueta, corta ante otro campo)
_INLINE_STOP_TAIL = (
    r"(?=\s*(?:\||;|(?:\\r)?\\n|\r?\n|$)"
    r"|\s{2,}(?:DNI|NIF|NIE|CIF|CUPS|IBAN|Tel[eé]f?\.?|Email|Correo|"
    r"Domicilio|Direcci[oó]n|C\.?P\.?|N[º°.]?\s*(?:de\s+)?(?:contrato|p[oó]liza)|"
    r"Mandato|Fecha|Periodo|Per[ií]odo|Factura)\b"
    r"|,\s*(?:DNI|NIF|NIE|CIF|CUPS|IBAN|Tel[eé]f?\.?|Email|Correo)\s*[:#])"
)
_LABELED_HOLDER_RE = re.compile(
    r"(?im)(?P<label>\b(?:"
    r"titular(?:\s+del\s+(?:contrato|suministro|servicio|recibo))?"
    r"|nombre\s+y\s+apellidos"
    r"|tomador(?:\s+del\s+seguro)?"
    r"|(?<!inmueble )(?<!bien )asegurado(?:\s+principal)?"
    r"|pagador"
    r"|raz[oó]n\s+social\s+del\s+cliente"
    r"|destinatario"
    r"|cliente"
    r")\s*:(?:\s|(?:\\r)?\\n)*)"
    r"(?P<val>(?:(?!(?:\\r)?\\n)[^\r\n|;]){2,90}?)" + _INLINE_STOP_TAIL
)

# Direcciones postales con etiqueta
_LABELED_ADDRESS_RE = re.compile(
    r"(?im)(?P<label>\b(?:"
    r"domicilio(?:\s+de\s+suministro|\s+fiscal|\s+del\s+riesgo|\s+postal)?"
    r"|direcci[oó]n(?:\s+de\s+suministro|\s+postal|\s+de\s+env[ií]o|\s+del\s+riesgo)?"
    r"|punto\s+de\s+suministro"
    r"|inmueble\s+asegurado"
    r")\s*:(?:\s|(?:\\r)?\\n)*)"
    r"(?P<val>(?:(?!(?:\\r)?\\n)[^\r\n|;]){4,140}?)" + _INLINE_STOP_TAIL
)

# Direcciones postales españolas sin etiqueta (conservadoras para evitar falsos positivos)
_UNLABELED_STREET_RE = re.compile(
    r"(?<!\w)(?<!\ben\s)(?<!\bEN\s)"
    r"(?:C/|Calle|Avda\.?|Avenida|Pza\.?|Plaza|Paseo|P[º°]|Urb\.?|Urbanizaci[oó]n|"
    r"Camino|Ronda|Traves[ií]a|Ctra\.?|Carretera|Glorieta|Bulevar)"
    r"[ \t]+[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9][^\r\n|;]{3,115}?"
    r"(?=\s*(?:\||;|\r?\n|$)"
    r"|\s{2,}(?:DNI|NIF|NIE|CIF|CUPS|IBAN|Tel[eé]f?\.?|Email|Correo|"
    r"Titular|Cliente|Fecha|Importe|Total|Potencia|Consumo|Factura|Tarifa)\b)",
    re.IGNORECASE,
)

# Patrón de piso/puerta/portal suelto (solo si contiene dígito + indicador claro)
_FLOOR_DOOR_RE = re.compile(
    r"(?i)\b(?:piso|portal|esc(?:alera)?\.?|puerta|pta\.?|bajo)\s*"
    r"(?:\d{1,3}[º°ª]?|[A-Z])\s*(?:[A-Z]|izq(?:da\.?)?|dcha\.?|ext\.?|int\.?|ctr\.?)?\b"
)

# Código postal español genérico (01000..52999)
_SPANISH_CP_RE = re.compile(r"\b((?:0[1-9]|[1-4]\d|5[0-2])\d{3})\b")

# Términos de dominio que NO deben tratarse como dirección cuando no tienen número
_NON_ADDRESS_DOMAIN_PHRASES = (
    "asistencia en carretera",
    "ayuda en carretera",
    "seguridad vial",
    "servicio en carretera",
)

# Placeholders considerados seguros dentro de campos etiquetados
_SAFE_HOLDER_PREFIXES = (
    "[TITULAR",
    "[PERSONA",
    "[ORGANIZACION_PERSONAL",
    "[CIF",
    "[DNI_NIE",
    "[REDACTED",
)
_SAFE_ADDRESS_PREFIXES = ("[DIRECCION",)
_SAFE_CONTRACT_PREFIXES = ("[CONTRATO",)


class PiiRedactionFailedError(PiiLeakError):
    """Error fail-closed: el Escudo PII no pudo garantizar 0 datos privados."""


class ShieldFinding(BaseModel):
    """Registro de entidad redactada (sin almacenar jamás el valor privado original)."""

    entity_type: ShieldEntityType
    placeholder: str
    layer: ShieldLayer
    count: int = 1


class ShieldSpan(BaseModel):
    """Span interno [start, end) para redacción textual o visual (bounding boxes)."""

    entity_type: ShieldEntityType
    start: int
    end: int
    reason: str


class ShieldResult(BaseModel):
    """Resultado auditable del Escudo PII fail-closed."""

    redacted_text: str
    findings: list[ShieldFinding] = Field(default_factory=list)
    pii_masked_count: int = 0
    layers_applied: list[str] = Field(default_factory=list)
    verified_clean: bool = False
    preserved_postal_codes: list[str] = Field(default_factory=list)


class SemanticMasker(Protocol):
    """Protocolo ligero para enchufar Capa 2 (NER Presidio/spaCy o SLM local `mask_pii`)."""

    @property
    def layer_name(self) -> ShieldLayer:
        """Identificador de capa ('layer2_ner' o 'layer2_slm')."""
        ...

    def is_available(self) -> bool:
        """Indica si el motor semántico local está listo para ejecutarse."""
        ...

    def mask(self, text: str) -> str:
        """Devuelve el texto con entidades semánticas sustituidas por placeholders."""
        ...


def is_valid_luhn_card(raw_value: str) -> bool:
    """Valida un número de tarjeta bancaria (13..19 dígitos) con el algoritmo de Luhn."""
    digits = _NON_DIGIT_RE.sub("", raw_value)
    if not (13 <= len(digits) <= 19):
        return False
    # Descarta secuencias triviales repetidas (ej. 0000000000000000)
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        num = int(ch)
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def _strip_invisible(text: str) -> str:
    if any(ch in text for ch in _INVISIBLE_CHARS):
        return text.translate(_INVISIBLE_TRANS)
    return text


def _is_already_placeholder(val: str, prefixes: tuple[str, ...]) -> bool:
    stripped = val.strip()
    return any(stripped.startswith(prefix) for prefix in prefixes)


def _extract_valid_spanish_cp(address_text: str) -> str | None:
    # Solo extrae un CP si parece independiente (no parte de teléfono/CUPS/número largo)
    matches = _SPANISH_CP_RE.findall(address_text)
    if not matches:
        return None
    return str(matches[-1])


def _is_likely_street_address(candidate: str) -> bool:
    low = candidate.strip().lower()
    if not low or low.startswith("[direccion"):
        return False
    if any(phrase in low for phrase in _NON_ADDRESS_DOMAIN_PHRASES):
        return False
    # Descarta frases puramente descriptivas de seguro/tarifa sin dígito ni coma
    if low.startswith("carretera") and not re.search(r"\d|,|\bkm\b|\bn[º°]\b", low):
        return False
    if re.search(r"\b(?:tarifa|kw|kwh|eur|€)\b", low) and not re.search(
        r"\d+[º°ª]?|,|\bpiso\b|\bportal\b|\bcp\b", low
    ):
        return False
    return len(candidate.strip()) >= 6


def _is_contract_token_sensitive(val: str) -> bool:
    cleaned = val.strip()
    if _is_already_placeholder(cleaned, _SAFE_CONTRACT_PREFIXES):
        return False
    if _PLACEHOLDER_TOKEN_RE.fullmatch(cleaned) is not None:
        return False
    # Requiere al menos un dígito para no enmascarar palabras como "indefinido" / "anual"
    return len(cleaned) >= 5 and any(ch.isdigit() for ch in cleaned)


def _is_holder_value_sensitive(val: str) -> bool:
    cleaned = val.strip().rstrip(".,;:")
    if not cleaned:
        return False
    if _is_already_placeholder(cleaned, _SAFE_HOLDER_PREFIXES):
        return False
    if _PLACEHOLDER_TOKEN_RE.fullmatch(cleaned) is not None:
        return False
    # Descarta valores genéricos de formulario/etiqueta sin nombre real
    if cleaned.lower() in {"n/d", "na", "ninguno", "desconocido", "particular", "no consta"}:
        return False
    return any(ch.isalpha() for ch in cleaned)


def _is_address_value_sensitive(val: str) -> bool:
    cleaned = val.strip().rstrip(".,;:")
    if not cleaned:
        return False
    if _is_already_placeholder(cleaned, _SAFE_ADDRESS_PREFIXES):
        return False
    # Permite `[DIRECCION_1] (CP 28013)` o `[DIRECCION_1] CP 28013`
    without_cp = re.sub(r"^\s*\[DIRECCION_\d+\](?:\s*\(?\s*CP\s+\d{5}\s*\)?)?\s*$", "", cleaned)
    if without_cp == "":
        return False
    return any(ch.isalpha() for ch in cleaned)


def _collect_existing_placeholders(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _PLACEHOLDER_TOKEN_RE.finditer(text)]


def _overlaps(start: int, end: int, occupied: list[tuple[int, int]]) -> bool:
    return any(start < occ_end and end > occ_start for occ_start, occ_end in occupied)


def _apply_layer1_shield_rules(
    text: str,
    *,
    preserve_postal_code: bool,
) -> tuple[str, list[ShieldFinding], list[str]]:
    """Aplica reglas reforzadas Capa 1 (tarjeta Luhn, contrato, titular, dirección)."""
    findings: list[ShieldFinding] = []
    preserved_cps: list[str] = []
    current = text

    def _record(entity_type: ShieldEntityType, placeholder: str, count: int = 1) -> None:
        if count <= 0:
            return
        findings.append(
            ShieldFinding(
                entity_type=entity_type,
                placeholder=placeholder,
                layer="layer1_regex",
                count=count,
            )
        )

    # 1. Tarjetas bancarias (Luhn)
    card_idx = 0
    card_cache: dict[str, str] = {}

    def _replace_card(match: re.Match[str]) -> str:
        nonlocal card_idx
        raw = match.group(0)
        if not is_valid_luhn_card(raw):
            return raw
        # Ignora valores que caen dentro de un placeholder o tienen punto decimal
        key = _NON_DIGIT_RE.sub("", raw)
        ph = card_cache.get(key)
        if ph is None:
            card_idx += 1
            ph = f"[TARJETA_{card_idx}]"
            card_cache[key] = ph
        _record("TARJETA", ph)
        return ph

    current = _CARD_CANDIDATE_RE.sub(_replace_card, current)

    # 1b. CUPS con etiqueta explícita que haya fallado checksum (OCR/sintético)
    existing_cups_nums = [int(m.group(1)) for m in _EXISTING_CUPS_PH_RE.finditer(current)]
    cups_idx = max(existing_cups_nums, default=0)
    cups_cache: dict[str, str] = {}

    def _replace_labeled_cups(match: re.Match[str]) -> str:
        nonlocal cups_idx
        label = match.group("label")
        val = match.group("val")
        key = re.sub(r"[\s.-]+", "", val).upper()
        ph = cups_cache.get(key)
        if ph is None:
            cups_idx += 1
            ph = f"[CUPS_{cups_idx}]"
            cups_cache[key] = ph
        _record("CUPS", ph)
        return f"{label}{ph}"

    current = _LABELED_CUPS_RE.sub(_replace_labeled_cups, current)

    # 2. Contratos / pólizas / mandatos SEPA
    contract_idx = 0
    contract_cache: dict[str, str] = {}

    def _replace_contract(match: re.Match[str]) -> str:
        nonlocal contract_idx
        label = match.group("label")
        val = match.group("val")
        if not _is_contract_token_sensitive(val):
            return match.group(0)
        key = val.strip().upper()
        ph = contract_cache.get(key)
        if ph is None:
            contract_idx += 1
            ph = f"[CONTRATO_{contract_idx}]"
            contract_cache[key] = ph
        _record("CONTRATO", ph)
        return f"{label}{ph}"

    current = _LABELED_CONTRACT_RE.sub(_replace_contract, current)
    current = _BARE_SEPA_MANDATE_RE.sub(_replace_contract, current)

    # 3. Líneas de titular / cliente / tomador / asegurado
    holder_idx = 0
    holder_cache: dict[str, str] = {}

    def _replace_holder(match: re.Match[str]) -> str:
        nonlocal holder_idx
        label = match.group("label")
        val = match.group("val")
        if not _is_holder_value_sensitive(val):
            return match.group(0)
        # Conserva separador final si existía
        stripped = val.strip()
        key = " ".join(stripped.lower().split())
        ph = holder_cache.get(key)
        if ph is None:
            holder_idx += 1
            ph = f"[TITULAR_{holder_idx}]"
            holder_cache[key] = ph
        _record("TITULAR", ph)
        return f"{label}{ph}"

    current = _LABELED_HOLDER_RE.sub(_replace_holder, current)

    # 4. Direcciones postales etiquetadas
    addr_idx = 0
    addr_cache: dict[str, str] = {}

    def _mask_address_value(val: str) -> str:
        nonlocal addr_idx
        stripped = val.strip()
        cp = _extract_valid_spanish_cp(stripped) if preserve_postal_code else None
        key = " ".join(stripped.lower().split())
        ph = addr_cache.get(key)
        if ph is None:
            addr_idx += 1
            ph = f"[DIRECCION_{addr_idx}]"
            addr_cache[key] = ph
        _record("DIRECCION", ph)
        if cp is not None:
            if cp not in preserved_cps:
                preserved_cps.append(cp)
            return f"{ph} (CP {cp})"
        return ph

    def _replace_labeled_address(match: re.Match[str]) -> str:
        label = match.group("label")
        val = match.group("val")
        if not _is_address_value_sensitive(val):
            return match.group(0)
        return f"{label}{_mask_address_value(val)}"

    current = _LABELED_ADDRESS_RE.sub(_replace_labeled_address, current)

    # 5. Direcciones postales españolas sin etiqueta
    occupied = _collect_existing_placeholders(current)
    replacements: list[tuple[int, int, str]] = []
    for match in _UNLABELED_STREET_RE.finditer(current):
        start, end = match.span()
        if _overlaps(start, end, occupied):
            continue
        snippet = match.group(0)
        if not _is_likely_street_address(snippet):
            continue
        # No enmascarar si solo es un placeholder ya procesado
        if _PLACEHOLDER_TOKEN_RE.search(snippet) and len(snippet.strip()) <= 18:
            continue
        occupied.append((start, end))
        replacements.append((start, end, _mask_address_value(snippet)))

    if replacements:
        replacements.sort(key=lambda item: item[0])
        chunks: list[str] = []
        cursor = 0
        for start, end, repl in replacements:
            chunks.append(current[cursor:start])
            chunks.append(repl)
            cursor = end
        chunks.append(current[cursor:])
        current = "".join(chunks)

    # 6. Piso/puerta/portal residual suelto (ej. "Piso 3º B" en línea siguiente)
    def _replace_floor_door(match: re.Match[str]) -> str:
        raw = match.group(0)
        if _is_already_placeholder(raw, _SAFE_ADDRESS_PREFIXES):
            return raw
        return _mask_address_value(raw)

    current = _FLOOR_DOOR_RE.sub(_replace_floor_door, current)

    return current, findings, preserved_cps


def find_shield_spans(text: str) -> list[ShieldSpan]:
    """Localiza spans [start, end) sensibles para redacción visual (OCR bounding boxes)."""
    if not text:
        return []
    cleaned = _strip_invisible(text)
    spans: list[ShieldSpan] = []

    base_res = redact_pii(cleaned)
    for f in base_res.findings:
        spans.append(
            ShieldSpan(
                entity_type=f.entity_type,
                start=f.start,
                end=f.end,
                reason=f.entity_type,
            )
        )

    for match in _CARD_CANDIDATE_RE.finditer(cleaned):
        if is_valid_luhn_card(match.group(0)):
            spans.append(
                ShieldSpan(
                    entity_type="TARJETA",
                    start=match.start(),
                    end=match.end(),
                    reason="TARJETA",
                )
            )

    for match in _LABELED_CUPS_RE.finditer(cleaned):
        spans.append(
            ShieldSpan(
                entity_type="CUPS",
                start=match.start("val"),
                end=match.end("val"),
                reason="CUPS_ETIQUETADO",
            )
        )

    for pattern in (_LABELED_CONTRACT_RE, _BARE_SEPA_MANDATE_RE):
        for match in pattern.finditer(cleaned):
            val = match.group("val")
            if _is_contract_token_sensitive(val):
                spans.append(
                    ShieldSpan(
                        entity_type="CONTRATO",
                        start=match.start("val"),
                        end=match.end("val"),
                        reason="CONTRATO",
                    )
                )

    for match in _LABELED_HOLDER_RE.finditer(cleaned):
        val = match.group("val")
        if _is_holder_value_sensitive(val):
            spans.append(
                ShieldSpan(
                    entity_type="TITULAR",
                    start=match.start("val"),
                    end=match.end("val"),
                    reason="TITULAR",
                )
            )

    for match in _LABELED_ADDRESS_RE.finditer(cleaned):
        val = match.group("val")
        if _is_address_value_sensitive(val):
            spans.append(
                ShieldSpan(
                    entity_type="DIRECCION",
                    start=match.start("val"),
                    end=match.end("val"),
                    reason="DIRECCION",
                )
            )

    for match in _UNLABELED_STREET_RE.finditer(cleaned):
        snippet = match.group(0)
        if _is_likely_street_address(snippet):
            spans.append(
                ShieldSpan(
                    entity_type="DIRECCION",
                    start=match.start(),
                    end=match.end(),
                    reason="DIRECCION",
                )
            )

    for match in _FLOOR_DOOR_RE.finditer(cleaned):
        spans.append(
            ShieldSpan(
                entity_type="DIRECCION",
                start=match.start(),
                end=match.end(),
                reason="DIRECCION",
            )
        )

    spans.sort(key=lambda s: (s.start, s.end))
    return spans


def find_shield_residuals(text: str) -> list[str]:
    """Devuelve tipos de residuos PII detectados tras la redacción (lista vacía = limpio)."""
    if not text:
        return []
    cleaned = _strip_invisible(text)
    residuals: list[str] = []

    if contains_pii(cleaned):
        residuals.append("PII_CORE")

    for match in _CARD_CANDIDATE_RE.finditer(cleaned):
        if is_valid_luhn_card(match.group(0)):
            residuals.append("TARJETA")
            break

    if _LABELED_CUPS_RE.search(cleaned):
        residuals.append("CUPS_ETIQUETADO")

    for pattern in (_LABELED_CONTRACT_RE, _BARE_SEPA_MANDATE_RE):
        if any(_is_contract_token_sensitive(m.group("val")) for m in pattern.finditer(cleaned)):
            residuals.append("CONTRATO")
            break

    if any(
        _is_holder_value_sensitive(m.group("val")) for m in _LABELED_HOLDER_RE.finditer(cleaned)
    ):
        residuals.append("TITULAR")

    if any(
        _is_address_value_sensitive(m.group("val")) for m in _LABELED_ADDRESS_RE.finditer(cleaned)
    ):
        residuals.append("DIRECCION_ETIQUETADA")

    occupied = _collect_existing_placeholders(cleaned)
    for match in _UNLABELED_STREET_RE.finditer(cleaned):
        if _overlaps(match.start(), match.end(), occupied):
            continue
        if _is_likely_street_address(match.group(0)):
            residuals.append("DIRECCION_POSTAL")
            break

    return list(dict.fromkeys(residuals))


def assert_shield_clean(text: str, *, context: str = "salida protegida") -> None:
    """Puerta fail-closed: lanza PiiRedactionFailedError si persiste cualquier PII."""
    try:
        assert_no_pii(text, context=context)
    except PiiLeakError as exc:
        raise PiiRedactionFailedError(
            f"Bloqueo fail-closed del Escudo PII en {context}: {exc}"
        ) from exc

    residuals = find_shield_residuals(text)
    if residuals:
        summary = ", ".join(residuals)
        raise PiiRedactionFailedError(
            f"Bloqueo fail-closed del Escudo PII en {context}: "
            f"persisten patrones sensibles sin enmascarar ({summary})."
        )


def _placeholders_preserved(before: str, after: str) -> bool:
    """Verifica que la Capa 2 no corrompa ni elimine placeholders creados por Capa 1."""
    before_tokens = _PLACEHOLDER_TOKEN_RE.findall(before)
    if not before_tokens:
        return True
    after_tokens = _PLACEHOLDER_TOKEN_RE.findall(after)
    return all(after_tokens.count(tok) >= before_tokens.count(tok) for tok in set(before_tokens))


class PiiShield:
    """Escudo PII fail-closed de 2 capas reutilizable por CLI, MCP y pipeline híbrido."""

    def __init__(self, *, semantic_maskers: list[SemanticMasker] | None = None) -> None:
        self._semantic_maskers = list(semantic_maskers or ())

    def redact_text(
        self,
        text: str,
        *,
        preserve_postal_code: bool = True,
        fail_closed: bool = True,
        apply_semantic_maskers: bool = True,
    ) -> ShieldResult:
        """Ejecuta Capa 1 + Capa 2 opcional y verifica 0 residuos en modo fail-closed."""
        if not text:
            return ShieldResult(
                redacted_text=text,
                layers_applied=["layer1_regex"],
                verified_clean=True,
            )

        cleaned = _strip_invisible(text)
        findings: list[ShieldFinding] = []
        layers_applied: list[str] = []
        current = cleaned

        pre_maskers: list[SemanticMasker] = []
        post_maskers: list[SemanticMasker] = []
        if apply_semantic_maskers:
            for masker in self._semantic_maskers:
                if bool(getattr(masker, "runs_before_layer1", False)):
                    pre_maskers.append(masker)
                else:
                    post_maskers.append(masker)

        # Enmascaradores neuronales (ej. ONNX BETO/ALBERT) se ejecutan primero sobre texto crudo
        for masker in pre_maskers:
            if not masker.is_available():
                continue
            masked_candidate = masker.mask(current)
            if masked_candidate != current:
                added_count = max(
                    1,
                    len(_PLACEHOLDER_TOKEN_RE.findall(masked_candidate))
                    - len(_PLACEHOLDER_TOKEN_RE.findall(current)),
                )
                findings.append(
                    ShieldFinding(
                        entity_type="PERSONA",
                        placeholder=f"[{masker.layer_name}]",
                        layer=masker.layer_name,
                        count=added_count,
                    )
                )
            current = masked_candidate
            if masker.layer_name not in layers_applied:
                layers_applied.append(masker.layer_name)

        # Capa 1 determinista actúa siempre después como red de seguridad fail-closed
        base = redact_pii(current)
        counts_by_ph: dict[tuple[ShieldEntityType, str], int] = {}
        for f in base.findings:
            key = (f.entity_type, f.placeholder)
            counts_by_ph[key] = counts_by_ph.get(key, 0) + 1
        for (entity_type, placeholder), cnt in counts_by_ph.items():
            findings.append(
                ShieldFinding(
                    entity_type=entity_type,
                    placeholder=placeholder,
                    layer="layer1_regex",
                    count=cnt,
                )
            )

        current, extra_findings, preserved_cps = _apply_layer1_shield_rules(
            base.redacted_text,
            preserve_postal_code=preserve_postal_code,
        )
        findings.extend(extra_findings)
        layers_applied.append("layer1_regex")

        for masker in post_maskers:
            if not masker.is_available():
                continue
            masked_candidate = masker.mask(current)
            if not _placeholders_preserved(current, masked_candidate):
                raise PiiRedactionFailedError(
                    f"La capa {masker.layer_name} alteró placeholders previos de Capa 1."
                )
            if masked_candidate != current:
                added_count = max(
                    1,
                    len(_PLACEHOLDER_TOKEN_RE.findall(masked_candidate))
                    - len(_PLACEHOLDER_TOKEN_RE.findall(current)),
                )
                findings.append(
                    ShieldFinding(
                        entity_type="PERSONA",
                        placeholder=f"[{masker.layer_name}]",
                        layer=masker.layer_name,
                        count=added_count,
                    )
                )
            current = masked_candidate
            if masker.layer_name not in layers_applied:
                layers_applied.append(masker.layer_name)

        total_masked = sum(f.count for f in findings)
        verified = False
        if fail_closed:
            assert_shield_clean(current, context="PiiShield.redact_text")
            verified = True
        else:
            verified = not find_shield_residuals(current)

        return ShieldResult(
            redacted_text=current,
            findings=findings,
            pii_masked_count=total_masked,
            layers_applied=layers_applied,
            verified_clean=verified,
            preserved_postal_codes=preserved_cps,
        )

    def sanitize_structured_dict(
        self,
        payload: dict[str, Any],
        *,
        drop_tainted_values: bool = True,
        text_fields: frozenset[str] = frozenset({"notes", "observaciones", "warnings"}),
    ) -> tuple[dict[str, Any], int]:
        """Sanitiza recursivamente un diccionario JSON (p. ej. salida de SLM local)."""
        removed_or_masked = 0

        def _walk(node: Any, field_name: str = "") -> Any:
            nonlocal removed_or_masked
            if isinstance(node, dict):
                out: dict[str, Any] = {}
                for k, v in node.items():
                    key_str = str(k)
                    if find_shield_residuals(key_str):
                        raise PiiRedactionFailedError(
                            "Bloqueo fail-closed: una clave JSON de salida contiene PII."
                        )
                    out[key_str] = _walk(v, key_str)
                return out
            if isinstance(node, list):
                return [_walk(item, field_name) for item in node]
            if isinstance(node, str):
                # Usa Capa 1 determinista + assert_shield_clean sin invocar recursivamente el SLM
                res = self.redact_text(
                    node,
                    preserve_postal_code=False,
                    fail_closed=True,
                    apply_semantic_maskers=False,
                )
                if res.pii_masked_count > 0:
                    removed_or_masked += res.pii_masked_count
                    if drop_tainted_values and field_name not in text_fields:
                        return None
                    return res.redacted_text
                return node
            return node

        sanitized = _walk(payload)
        if not isinstance(sanitized, dict):
            raise PiiRedactionFailedError("Salida estructurada inválida tras sanitización.")
        serialized = json.dumps(sanitized, ensure_ascii=False)
        assert_shield_clean(serialized, context="JSON estructurado sanitizado")
        return sanitized, removed_or_masked


__all__ = [
    "PiiRedactionFailedError",
    "PiiShield",
    "SemanticMasker",
    "ShieldEntityType",
    "ShieldFinding",
    "ShieldLayer",
    "ShieldResult",
    "ShieldSpan",
    "assert_shield_clean",
    "find_shield_residuals",
    "find_shield_spans",
    "is_valid_luhn_card",
]
