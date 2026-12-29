"""Pipeline de privacidad PII de 2 capas fail-closed (determinista + NER local)."""

import os
import re
import unicodedata
from collections.abc import Mapping
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from peseta_cli.ai.errors import NerUnavailableError
from peseta_core.privacy import assert_no_pii, redact_pii

NerEntityType = Literal["PERSONA", "DIRECCION"]

_EXISTING_PLACEHOLDER_RE = re.compile(
    r"\[(?:IBAN|CUPS|EMAIL|DNI_NIE|CIF|MATRICULA|TELEFONO|TARJETA|CONTRATO|"
    r"TITULAR|PERSONA|DIRECCION|ORGANIZACION_PERSONAL)_\d+\]"
)
_SPANISH_SPACY_CANDIDATES = ("es_core_news_md", "es_core_news_lg", "es_core_news_sm")
_STREET_HINT_RE = re.compile(
    r"(?<!\w)(?:C/|Calle|Avda\.?|Avenida|Paseo|Pº|Plaza|Pza\.?|Urb\.?|Urbanizaci[oó]n|"
    r"Camino|Ronda|Traves[ií]a|Carretera)[ \t]+[A-ZÁÉÍÓÚÑ0-9]"
    r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9 \t.,ºª/-]{3,70}",
)
_DOMAIN_NON_PII_TERMS = frozenset(
    {
        "auto",
        "capital",
        "carretera",
        "cobertura",
        "consumo",
        "contenido",
        "continente",
        "copago",
        "cuadro",
        "danos",
        "direccion",
        "domicilio",
        "energia",
        "espana",
        "factura",
        "fecha",
        "franquicia",
        "garantia",
        "general",
        "hogar",
        "hospitalizacion",
        "importe",
        "lunas",
        "matricula",
        "medico",
        "numero",
        "p1",
        "p2",
        "p3",
        "peaje",
        "poliza",
        "potencia",
        "prima",
        "producto",
        "pvpc",
        "rotura",
        "salud",
        "solicitante",
        "sublimite",
        "subtramo",
        "tarifa",
        "telefono",
        "titular",
        "tomador",
        "total",
        "tur",
    }
)


def _is_non_pii_domain_span(snippet: str) -> bool:
    """Filtra falsos positivos de spaCy cuando todo el fragmento son términos del dominio."""
    decomposed = unicodedata.normalize("NFKD", snippet.strip().lower())
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", ascii_text) if tok]
    return bool(tokens) and all(tok in _DOMAIN_NON_PII_TERMS for tok in tokens)


class NerEntitySpan(BaseModel):
    """Entidad nominal o dirección detectada en la Capa 2 NER local."""

    entity_type: NerEntityType
    start: int
    end: int
    score: float = 1.0


class LocalNerRedactor(Protocol):
    """Contrato común para detectores NER locales (Presidio/spaCy o mocks de test)."""

    def is_available(self) -> bool:
        """Indica si el motor NER local y su modelo en español están disponibles."""
        ...

    def unavailable_reason(self) -> str:
        """Describe de forma accionable por qué el NER local no está listo."""
        ...

    def detect_entities(self, text: str) -> list[NerEntitySpan]:
        """Detecta intervalos (start, end) de personas y direcciones postales libres."""
        ...


class PresidioSpacyNerRedactor:
    """Detector NER local basado en Presidio + modelo español de spaCy bajo demanda."""

    def __init__(self, model_name: str | None = None) -> None:
        self._requested_model = model_name or os.environ.get("PESETA_SPACY_MODEL")
        self._analyzer: Any = None
        self._resolved_model: str | None = None
        self._probe_error: str | None = None
        self._probed = False

    def _probe(self) -> None:
        if self._probed:
            return
        self._probed = True
        try:
            import presidio_analyzer  # noqa: F401
            import spacy
            from presidio_analyzer.nlp_engine import NlpEngineProvider
        except ImportError:
            self._probe_error = (
                "Faltan paquetes de peseta[ai] ('presidio-analyzer' y 'spacy'). "
                'Instala con uv pip install "peseta[ai]".'
            )
            return

        candidates = (
            (self._requested_model,) if self._requested_model else _SPANISH_SPACY_CANDIDATES
        )
        selected: str | None = None
        for cand in candidates:
            if cand and spacy.util.is_package(cand):
                selected = cand
                break

        if selected is None:
            self._probe_error = (
                "No se encontró ningún modelo spaCy en español "
                f"({', '.join(_SPANISH_SPACY_CANDIDATES)})."
            )
            return

        provider = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "es", "model_name": selected}],
            }
        )
        nlp_engine = provider.create_engine()
        from presidio_analyzer import AnalyzerEngine

        self._analyzer = AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=["es"])
        self._resolved_model = selected

    def is_available(self) -> bool:
        """Comprueba si Presidio y un modelo español de spaCy están cargados."""
        self._probe()
        return self._analyzer is not None

    def unavailable_reason(self) -> str:
        """Devuelve la razón por la que Presidio/spaCy no puede ejecutarse."""
        self._probe()
        return self._probe_error or "Motor NER local no disponible."

    def detect_entities(self, text: str) -> list[NerEntitySpan]:
        """Analiza el texto con Presidio en español y refuerzo de vías postales."""
        if not self.is_available():
            raise NerUnavailableError(self.unavailable_reason())

        results = self._analyzer.analyze(
            text=text,
            language="es",
            entities=["PERSON", "LOCATION"],
        )
        spans: list[NerEntitySpan] = []
        for item in results:
            snippet = text[int(item.start) : int(item.end)]
            if _is_non_pii_domain_span(snippet):
                continue
            entity_type: NerEntityType = "PERSONA" if item.entity_type == "PERSON" else "DIRECCION"
            spans.append(
                NerEntitySpan(
                    entity_type=entity_type,
                    start=int(item.start),
                    end=int(item.end),
                    score=float(item.score),
                )
            )
        for match in _STREET_HINT_RE.finditer(text):
            spans.append(
                NerEntitySpan(
                    entity_type="DIRECCION",
                    start=match.start(),
                    end=match.end(),
                    score=0.95,
                )
            )
        return spans


class TwoLayerRedactionResult(BaseModel):
    """Resultado completo del pipeline de privacidad de 2 capas."""

    redacted_text: str
    layer1_findings_count: int
    layer2_findings_count: int
    ner_applied: bool
    warnings: list[str] = Field(default_factory=list)


def _apply_ner_spans(text: str, spans: list[NerEntitySpan]) -> tuple[str, int]:
    """Sustituye spans de NER sin solapar ni tocar placeholders ya generados."""
    if not text or not spans:
        return text, 0

    occupied: list[tuple[int, int]] = [
        (m.start(), m.end()) for m in _EXISTING_PLACEHOLDER_RE.finditer(text)
    ]
    sorted_spans = sorted(
        spans,
        key=lambda item: (item.start, -(item.end - item.start), -item.score),
    )

    accepted: list[NerEntitySpan] = []
    for span in sorted_spans:
        if span.start < 0 or span.end > len(text) or span.start >= span.end:
            continue
        if any(span.start < occ_end and span.end > occ_start for occ_start, occ_end in occupied):
            continue
        snippet = text[span.start : span.end].strip()
        if not snippet:
            continue
        occupied.append((span.start, span.end))
        accepted.append(span)

    accepted.sort(key=lambda item: item.start)

    counters: dict[NerEntityType, int] = {}
    key_to_placeholder: dict[tuple[NerEntityType, str], str] = {}
    chunks: list[str] = []
    cursor = 0

    for span in accepted:
        raw_val = text[span.start : span.end].strip()
        cache_key = (span.entity_type, " ".join(raw_val.lower().split()))
        placeholder = key_to_placeholder.get(cache_key)
        if placeholder is None:
            next_idx = counters.get(span.entity_type, 0) + 1
            counters[span.entity_type] = next_idx
            placeholder = f"[{span.entity_type}_{next_idx}]"
            key_to_placeholder[cache_key] = placeholder

        chunks.append(text[cursor : span.start])
        chunks.append(placeholder)
        cursor = span.end

    chunks.append(text[cursor:])
    return "".join(chunks), len(accepted)


def redact_document_two_layer(
    text: str,
    *,
    allow_external_llm: bool,
    ner_redactor: LocalNerRedactor | None = None,
) -> TwoLayerRedactionResult:
    """Aplica redacción determinista + NER local con puerta fail-closed final."""
    layer1 = redact_pii(text)
    current_text = layer1.redacted_text
    warnings: list[str] = []
    redactor: LocalNerRedactor = ner_redactor or PresidioSpacyNerRedactor()

    ner_applied = False
    layer2_count = 0
    if redactor.is_available():
        ner_spans = redactor.detect_entities(current_text)
        current_text, layer2_count = _apply_ner_spans(current_text, ner_spans)
        ner_applied = True
    else:
        reason = redactor.unavailable_reason()
        if allow_external_llm:
            raise NerUnavailableError(reason)
        warnings.append(
            f"NER local no disponible en modo Ollama local ({reason}); se mantiene solo Capa 1."
        )

    assert_no_pii(current_text, context="outbound LLM payload")
    return TwoLayerRedactionResult(
        redacted_text=current_text,
        layer1_findings_count=len(layer1.findings),
        layer2_findings_count=layer2_count,
        ner_applied=ner_applied,
        warnings=warnings,
    )


def redact_pages_two_layer(
    pages: Mapping[int, str],
    *,
    allow_external_llm: bool,
    ner_redactor: LocalNerRedactor | None = None,
) -> tuple[dict[int, str], list[str]]:
    """Redacta todas las páginas de un documento en 2 capas antes de llamar al LLM."""
    redacted_pages: dict[int, str] = {}
    warnings: list[str] = []
    redactor: LocalNerRedactor = ner_redactor or PresidioSpacyNerRedactor()

    for page_num in sorted(pages):
        res = redact_document_two_layer(
            pages[page_num],
            allow_external_llm=allow_external_llm,
            ner_redactor=redactor,
        )
        redacted_pages[page_num] = res.redacted_text
        warnings.extend(res.warnings)

    return redacted_pages, list(dict.fromkeys(warnings))
