"""Pipeline híbrido local-first de extracción de facturas con Escudo PII fail-closed."""

from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from peseta_cli.ai.errors import AiPipelineError
from peseta_core.privacy.shield import (
    PiiRedactionFailedError,
    PiiShield,
    SemanticMasker,
    ShieldLayer,
    assert_shield_clean,
)

VerticalKind = Literal["luz", "gas", "telco", "seguros"]
ExtractorStage = Literal[
    "local_complete",
    "local_partial_redacted",
    "hybrid_llm_fallback",
]
ExtractionStatus = Literal["local_complete", "partial_redacted", "hybrid_complete"]

DEFAULT_LOCAL_SLM_URL = "http://127.0.0.1:11434"
DEFAULT_LOCAL_SLM_MODEL = "peseta-extract"
_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

REQUIRED_FIELDS_BY_VERTICAL: dict[VerticalKind, tuple[str, ...]] = {
    "luz": (
        "tarifa",
        "dias_facturados",
        "potencia_p1_kw",
        "potencia_p2_kw",
        "kwh_p1",
        "kwh_p2",
        "kwh_p3",
        "importe_total_eur",
    ),
    "gas": (
        "peaje",
        "dias_facturados",
        "consumo_kwh",
        "importe_total_eur",
    ),
    "telco": (
        "operador",
        "fibra_mbps",
        "lineas_moviles",
        "cuota_mensual_eur",
    ),
    "seguros": (
        "ramo",
        "aseguradora",
        "modalidad",
        "prima_anual_eur",
    ),
}

_OPTIONAL_FIELDS_BY_VERTICAL: dict[VerticalKind, tuple[str, ...]] = {
    "luz": ("bono_social", "excedentes_kwh", "territorio"),
    "gas": ("consumo_m3", "factor_conversion", "es_tur"),
    "telco": (
        "gb_movil",
        "permanencia_meses",
        "penalizacion_eur",
        "descuento_fin_meses",
        "tv_incluida",
    ),
    "seguros": ("franquicia_eur", "fecha_renovacion"),
}

_KNOWN_TELCO_OPERATORS = (
    "movistar",
    "o2",
    "vodafone",
    "lowi",
    "orange",
    "jazztel",
    "simyo",
    "masmovil",
    "másmóvil",
    "yoigo",
    "pepephone",
    "digi",
    "finetwork",
    "avatel",
    "adamo",
    "suop",
    "llamaya",
)
_KNOWN_INSURERS = (
    "mapfre",
    "mutua madrileña",
    "mutua",
    "allianz",
    "axa",
    "linea directa",
    "línea directa",
    "zurich",
    "generali",
    "reale",
    "pelayo",
    "sanitas",
    "adeslas",
    "dkv",
    "asisa",
    "santa lucía",
    "santalucía",
    "ocaso",
    "verti",
    "qualitas auto",
    "balumba",
    "fénix directo",
    "fenix directo",
)
_CNMC_URL_RE = re.compile(r"https?://comparador\.cnmc\.gob\.es/[^\s\"'<>]+", re.IGNORECASE)


def validate_local_slm_url(url: str) -> str:
    """Guardia anti-SSRF: solo permite HTTP(S) hacia loopback (127.0.0.1, localhost, ::1)."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise AiPipelineError("URL del SLM local vacía.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise AiPipelineError(
            f"Esquema no permitido en URL de SLM local ({parsed.scheme!r}); usa http o https."
        )
    if parsed.username is not None or parsed.password is not None:
        raise AiPipelineError("No se permiten credenciales incrustadas (userinfo) en SLM local.")
    raw_host = (parsed.hostname or "").strip().lower()
    if not raw_host:
        raise AiPipelineError("URL de SLM local sin host válido.")
    if raw_host not in _ALLOWED_LOOPBACK_HOSTS:
        try:
            ip_obj = ipaddress.ip_address(raw_host)
            is_loopback = ip_obj.is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise AiPipelineError(
                f"Bloqueo SSRF: el endpoint local '{raw_host}' no es loopback "
                "(permitidos únicamente 127.0.0.1, localhost o ::1)."
            )
    return cleaned


def resolve_local_slm_config(
    *,
    base_url: str | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """Resuelve y valida URL + modelo del SLM local desde argumentos o entorno."""
    raw_url = base_url or os.environ.get("PESETA_LOCAL_SLM_URL") or DEFAULT_LOCAL_SLM_URL
    validated_url = validate_local_slm_url(raw_url)
    resolved_model = (
        model or os.environ.get("PESETA_LOCAL_SLM_MODEL") or DEFAULT_LOCAL_SLM_MODEL
    ).strip()
    if not resolved_model:
        resolved_model = DEFAULT_LOCAL_SLM_MODEL
    return validated_url, resolved_model


class LocalSlmClient(Protocol):
    """Protocolo para clientes de SLM estrictamente locales (p. ej. Ollama peseta-extract)."""

    @property
    def model_name(self) -> str: ...

    def is_available(self) -> bool: ...

    def extract_invoice(self, text: str, vertical: VerticalKind) -> dict[str, Any]: ...

    def mask_pii(self, text: str) -> str: ...


class ExternalFallbackClient(Protocol):
    """Protocolo para fallback externo que SOLO recibe texto redactado y missing_fields."""

    @property
    def provider_name(self) -> str: ...

    def complete_missing_fields(
        self,
        *,
        redacted_text: str,
        vertical: VerticalKind,
        extracted_local: dict[str, Any],
        missing_fields: list[str],
    ) -> dict[str, Any]: ...


class HybridExtractionResult(BaseModel):
    """Salida estructurada auditable del pipeline híbrido local-first."""

    vertical: VerticalKind
    status: ExtractionStatus
    extractor_stage: ExtractorStage
    llm_fallback_used: bool = False
    extracted_local: dict[str, Any] = Field(default_factory=dict)
    extracted_final: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    coherence_issues: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    redacted_text: str | None = None
    pii_masked_count: int = 0
    pii_verified_clean: bool = True
    preserved_postal_codes: list[str] = Field(default_factory=list)
    layers_applied: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class NerSemanticMaskerAdapter:
    """Adapta cualquier LocalNerRedactor (Presidio/spaCy) al protocolo SemanticMasker."""

    def __init__(self, ner_redactor: Any) -> None:
        self._ner = ner_redactor

    @property
    def layer_name(self) -> ShieldLayer:
        return "layer2_ner"

    def is_available(self) -> bool:
        return bool(self._ner.is_available())

    def mask(self, text: str) -> str:
        from peseta_cli.ai.privacy import _apply_ner_spans

        spans = self._ner.detect_entities(text)
        masked, _ = _apply_ner_spans(text, spans)
        return masked


class SlmSemanticMaskerAdapter:
    """Adapta un LocalSlmClient al protocolo SemanticMasker (segunda pasada `mask_pii`)."""

    def __init__(self, slm_client: LocalSlmClient) -> None:
        self._slm = slm_client

    @property
    def layer_name(self) -> ShieldLayer:
        return "layer2_slm"

    def is_available(self) -> bool:
        return bool(self._slm.is_available())

    def mask(self, text: str) -> str:
        return self._slm.mask_pii(text)


def _strip_json_fences_local(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


class OllamaLocalSlmClient:
    """Cliente loopback para Ollama o `llama-server` OpenAI-compatible (httpx lazy)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 20.0,
        http_client: Any = None,
    ) -> None:
        self._base_url, self._model = resolve_local_slm_config(base_url=base_url, model=model)
        self._timeout = timeout_seconds
        self._http_client = http_client
        self._protocol: Literal["ollama", "openai"] | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def model_name(self) -> str:
        return self._model

    def _get_json(self, path: str, *, timeout: float) -> tuple[int, Any]:
        if self._http_client is not None:
            resp = self._http_client.get(f"{self._base_url}{path}", timeout=timeout)
            return int(resp.status_code), resp.json() if resp.status_code == 200 else None
        import httpx

        with httpx.Client(timeout=timeout, trust_env=False) as client:
            resp = client.get(f"{self._base_url}{path}")
            return int(resp.status_code), resp.json() if resp.status_code == 200 else None

    def _post_json(self, path: str, payload: dict[str, Any]) -> Any:
        if self._http_client is not None:
            resp = self._http_client.post(
                f"{self._base_url}{path}",
                json=payload,
                timeout=self._timeout,
            )
            resp.raise_for_status()
            return resp.json()
        import httpx

        with httpx.Client(timeout=self._timeout, trust_env=False) as client:
            resp = client.post(f"{self._base_url}{path}", json=payload)
            resp.raise_for_status()
            return resp.json()

    def is_available(self) -> bool:
        try:
            code, data = self._get_json("/api/tags", timeout=2.0)
            if code == 200 and isinstance(data, dict) and "models" in data:
                self._protocol = "ollama"
                models = data.get("models") or ()
                names = [str(m.get("name", "")) for m in models if isinstance(m, dict)]
                target = self._model.lower()
                return any(n.lower() == target or n.lower().startswith(f"{target}:") for n in names)
        except Exception:
            pass

        try:
            code, data = self._get_json("/v1/models", timeout=2.0)
            if code == 200 and isinstance(data, dict) and isinstance(data.get("data"), list):
                self._protocol = "openai"
                if not data["data"]:
                    return False
                # En llama-server de un solo modelo el ID puede ser la ruta del .gguf
                if len(data["data"]) == 1:
                    return True
                ids = [str(m.get("id", "")).lower() for m in data["data"] if isinstance(m, dict)]
                target = self._model.lower()
                return any(target in mid for mid in ids)
        except Exception:
            return False
        return False

    def _detect_protocol(self) -> Literal["ollama", "openai"]:
        if self._protocol is not None:
            return self._protocol
        self.is_available()
        return self._protocol or "ollama"

    def _chat(self, *, system_prompt: str, user_prompt: str, json_mode: bool) -> str:
        protocol = self._detect_protocol()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if protocol == "openai":
            payload: dict[str, Any] = {
                "model": self._model,
                "temperature": 0,
                "top_p": 1,
                "stream": False,
                "messages": messages,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            try:
                data = self._post_json("/v1/chat/completions", payload)
            except Exception as exc:
                raise AiPipelineError(
                    f"Error consultando SLM local ({self._model}): {exc}"
                ) from exc
            choices = data.get("choices") if isinstance(data, dict) else None
            first = choices[0] if isinstance(choices, list) and choices else None
            message = first.get("message") if isinstance(first, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str):
                raise AiPipelineError(f"Respuesta inesperada del SLM local ({self._model}).")
            return content

        payload = {
            "model": self._model,
            "stream": False,
            "options": {"temperature": 0, "top_p": 1},
            "messages": messages,
        }
        if json_mode:
            payload["format"] = "json"
        try:
            data = self._post_json("/api/chat", payload)
        except Exception as exc:
            raise AiPipelineError(f"Error consultando SLM local ({self._model}): {exc}") from exc
        message = data.get("message") if isinstance(data, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise AiPipelineError(f"Respuesta inesperada del SLM local ({self._model}).")
        return content

    def extract_invoice(self, text: str, vertical: VerticalKind) -> dict[str, Any]:
        # Prompt alineado literalmente con ml/dataset_gen.py (EXTRACT_SYSTEM_PROMPT)
        system_prompt = (
            "Eres un extractor estructurado de facturas españolas sin PII. "
            "Devuelve únicamente JSON válido con los campos solicitados y 'missing_fields'. "
            "Si un campo falta o está corrupto, pon null y añádelo a 'missing_fields'. "
            "Nunca inventes cifras ni incluyas datos personales."
        )
        user_prompt = (
            f"Vertical: {vertical}\n"
            f"Extrae el JSON estructurado (sin PII) de esta factura:\n\n{text}"
        )
        raw = self._chat(system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True)
        try:
            parsed = json.loads(_strip_json_fences_local(raw))
        except json.JSONDecodeError as exc:
            raise AiPipelineError(f"El SLM local no devolvió JSON válido: {exc}") from exc
        if not isinstance(parsed, dict):
            raise AiPipelineError("El SLM local debe devolver un objeto JSON.")
        return parsed

    def mask_pii(self, text: str) -> str:
        # Prompt alineado literalmente con ml/dataset_gen.py (MASK_SYSTEM_PROMPT)
        system_prompt = (
            "Eres un escudo de privacidad para facturas españolas. "
            "Sustituye todos los datos personales por placeholders exactos "
            "([CUPS], [DNI], [CIF], [IBAN], [TARJETA], [TITULAR], [DIRECCION], "
            "[TELEFONO], [EMAIL], [CONTRATO]) manteniendo intactos el resto del texto "
            "y las cifras de facturación."
        )
        user_prompt = f"Enmascara toda la PII del siguiente fragmento:\n\n{text}"
        return self._chat(system_prompt=system_prompt, user_prompt=user_prompt, json_mode=False)


def _parse_eu_float(raw: str) -> float | None:
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "")
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _search_number(text: str, patterns: tuple[str, ...]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            val = _parse_eu_float(match.group(1))
            if val is not None:
                return val
    return None


def detect_invoice_vertical(text: str) -> VerticalKind:
    """Autodetecta el vertical de factura más probable mediante palabras clave deterministas."""
    low = text.lower()
    if any(
        k in low for k in ("2.0td", "pvpc", "cups", "término de potencia", "termino de potencia")
    ):
        if any(g in low for g in ("rl.1", "rl.2", "rl.3", "gas natural", "pcs", "m3", "m³")):
            return "gas"
        return "luz"
    if any(k in low for k in ("rl.1", "rl.2", "rl.3", "gas natural", "tarifa tur", "m3", "m³")):
        return "gas"
    if any(
        k in low for k in ("fibra", "mbps", "gbps", "línea móvil", "linea movil", "permanencia")
    ):
        return "telco"
    if any(
        k in low
        for k in ("póliza", "poliza", "prima anual", "franquicia", "todo riesgo", "tomador")
    ):
        return "seguros"
    return "luz"


def extract_deterministic_local(
    text: str,
    vertical: VerticalKind,
) -> tuple[dict[str, Any], list[str]]:
    """Extrae todos los campos posibles 100% en local mediante QR CNMC y regex conservadoras."""
    extracted: dict[str, Any] = {}
    warnings: list[str] = []

    if vertical == "luz":
        qr_match = _CNMC_URL_RE.search(text)
        if qr_match:
            try:
                from peseta_core.electricity import parse_cnmc_qr

                qr = parse_cnmc_qr(qr_match.group(0))
                extracted["tarifa"] = qr.tariff_code
                extracted["dias_facturados"] = qr.billing_days
                extracted["potencia_p1_kw"] = float(qr.contracted_power_p1_kw)
                extracted["potencia_p2_kw"] = float(qr.contracted_power_p2_kw)
                extracted["kwh_p1"] = float(qr.consumption_p1_kwh)
                extracted["kwh_p2"] = float(qr.consumption_p2_kwh)
                extracted["kwh_p3"] = float(qr.consumption_p3_kwh)
                extracted["importe_total_eur"] = float(qr.billed_total_eur)
                extracted["bono_social"] = qr.bono_social_active
                extracted["territorio"] = qr.territory
            except Exception:
                warnings.append("Se detectó un enlace CNMC pero no pudo parsearse por completo.")

        if "tarifa" not in extracted and re.search(
            r"\b2\s*[.,]?\s*0\s*T\s*D\b", text, re.IGNORECASE
        ):
            extracted["tarifa"] = "2.0TD"
        if "dias_facturados" not in extracted:
            days_val = _search_number(
                text,
                (
                    r"(?:d[ií]as\s+facturados|duraci[oó]n(?:\s+del\s+periodo)?|periodo)\s*[:=]?\s*(\d{1,3})\s*d[ií]as",
                    r"\b(\d{1,3})\s*d[ií]as\b",
                ),
            )
            if days_val is not None:
                extracted["dias_facturados"] = int(days_val)
        if "potencia_p1_kw" not in extracted:
            p1 = _search_number(
                text,
                (
                    r"potencia(?:\s+contratada)?\s*P\s*1(?:\s*\(punta\))?\s*[:=]?\s*([\d.,]+)\s*k\s*W\b",
                    r"\bP\s*1\s*[:=]?\s*([\d.,]+)\s*k\s*W\b",
                ),
            )
            if p1 is not None:
                extracted["potencia_p1_kw"] = p1
        if "potencia_p2_kw" not in extracted:
            p2 = _search_number(
                text,
                (
                    r"potencia(?:\s+contratada)?\s*P\s*2(?:\s*\(valle\))?\s*[:=]?\s*([\d.,]+)\s*k\s*W\b",
                    r"\bP\s*2\s*[:=]?\s*([\d.,]+)\s*k\s*W\b",
                ),
            )
            if p2 is not None:
                extracted["potencia_p2_kw"] = p2
        for period, key in (("1", "kwh_p1"), ("2", "kwh_p2"), ("3", "kwh_p3")):
            if key not in extracted:
                kwh = _search_number(
                    text,
                    (
                        rf"(?:consumo|energ[ií]a)(?:\s+activa)?\s*P\s*{period}[^0-9\n]{{0,18}}([\d.,]+)\s*k\s*W\s*h",
                        rf"\bP\s*{period}\s*(?:punta|llano|valle)?\s*[:=]\s*([\d.,]+)\s*k\s*W\s*h",
                    ),
                )
                if kwh is not None:
                    extracted[key] = kwh
        if "importe_total_eur" not in extracted:
            total = _search_number(
                text,
                (
                    r"(?:importe\s+total(?:\s+a\s+pagar)?|total\s+factura|total\s+a\s+pagar)\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",
                    r"\btotal\s*[:=]\s*([\d.,]+)\s*(?:€|EUR)",
                ),
            )
            if total is not None:
                extracted["importe_total_eur"] = total
        if "bono_social" not in extracted:
            if re.search(r"descuento(?:\s+de)?\s+bono\s+social", text, re.IGNORECASE):
                extracted["bono_social"] = True
            elif re.search(r"financiaci[oó]n\s+del\s+bono\s+social", text, re.IGNORECASE):
                extracted["bono_social"] = False
        exced = _search_number(
            text,
            (r"excedentes?(?:\s+solares|\s+vertidos)?\s*[:=]?\s*([\d.,]+)\s*k\s*W\s*h",),
        )
        if exced is not None:
            extracted["excedentes_kwh"] = exced

    elif vertical == "gas":
        peaje_m = re.search(r"\b(RL\s*\.\s*[123])\b", text, re.IGNORECASE)
        if peaje_m:
            extracted["peaje"] = peaje_m.group(1).upper().replace(" ", "")
        if re.search(r"\btarifa\s+tur\b|\btur\s+rl", text, re.IGNORECASE):
            extracted["es_tur"] = True
        elif re.search(r"mercado\s+libre|tarifa\s+libre", text, re.IGNORECASE):
            extracted["es_tur"] = False
        days_val = _search_number(
            text,
            (
                r"(?:d[ií]as\s+facturados|periodo)\s*[:=]?\s*(\d{1,3})\s*d[ií]as",
                r"\b(\d{1,3})\s*d[ií]as\b",
            ),
        )
        if days_val is not None:
            extracted["dias_facturados"] = int(days_val)
        kwh_val = _search_number(
            text,
            (r"(?:consumo(?:\s+facturado)?|energ[ií]a)\s*[:=]?\s*([\d.,]+)\s*k\s*W\s*h",),
        )
        if kwh_val is not None:
            extracted["consumo_kwh"] = kwh_val
        m3_val = _search_number(text, (r"([\d.,]+)\s*m(?:3|³)",))
        if m3_val is not None:
            extracted["consumo_m3"] = m3_val
        pcs_val = _search_number(
            text,
            (r"(?:factor(?:\s+de)?\s+conversi[oó]n|pcs)\s*[:=]?\s*([\d.,]+)",),
        )
        if pcs_val is not None:
            extracted["factor_conversion"] = pcs_val
        total = _search_number(
            text,
            (
                r"(?:importe\s+total(?:\s+a\s+pagar)?|total\s+factura|total\s+a\s+pagar)\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",
            ),
        )
        if total is not None:
            extracted["importe_total_eur"] = total

    elif vertical == "telco":
        low = text.lower()
        for op in _KNOWN_TELCO_OPERATORS:
            if re.search(rf"\b{re.escape(op)}\b", low):
                extracted["operador"] = op.title() if op != "o2" else "O2"
                break
        gbps_val = _search_number(text, (r"fibra[^0-9\n]{0,20}([\d.,]+)\s*gbps",))
        if gbps_val is not None:
            extracted["fibra_mbps"] = round(gbps_val * 1000)
        else:
            mbps_val = _search_number(text, (r"fibra[^0-9\n]{0,20}([\d.,]+)\s*mbps",))
            if mbps_val is not None:
                extracted["fibra_mbps"] = round(mbps_val)
        lines_val = _search_number(
            text,
            (
                r"(\d+)\s*l[ií]neas?\s+m[oó]vil(?:es)?",
                r"l[ií]neas?\s+m[oó]vil(?:es)?\s*[:=]\s*(\d+)",
            ),
        )
        if lines_val is not None:
            extracted["lineas_moviles"] = int(lines_val)
        gb_val = _search_number(text, (r"(\d+)\s*GB\b",))
        if gb_val is not None:
            extracted["gb_movil"] = int(gb_val)
        cuota = _search_number(
            text,
            (
                r"(?:cuota\s+mensual|total\s+mensual|total\s+factura|importe\s+total)\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",
            ),
        )
        if cuota is not None:
            extracted["cuota_mensual_eur"] = cuota
        perm = _search_number(text, (r"permanencia\s*[:=]?\s*(\d{1,2})\s*mes",))
        if perm is not None:
            extracted["permanencia_meses"] = int(perm)
        pen = _search_number(text, (r"penalizaci[oó]n\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",))
        if pen is not None:
            extracted["penalizacion_eur"] = pen
        if re.search(r"\btv\b|televisi[oó]n|streaming", text, re.IGNORECASE):
            extracted["tv_incluida"] = True

    elif vertical == "seguros":
        low = text.lower()
        if any(
            k in low for k in ("auto", "vehículo", "vehiculo", "coche", "matrícula", "matricula")
        ):
            extracted["ramo"] = "auto"
        elif any(k in low for k in ("hogar", "vivienda", "continente", "contenido")):
            extracted["ramo"] = "hogar"
        elif any(k in low for k in ("salud", "médico", "medico", "copago")):
            extracted["ramo"] = "salud"

        for ins in _KNOWN_INSURERS:
            if re.search(rf"\b{re.escape(ins)}\b", low):
                extracted["aseguradora"] = ins.title()
                break
        if "todo riesgo con franquicia" in low or ("franquicia" in low and "todo riesgo" in low):
            extracted["modalidad"] = "todo_riesgo_franquicia"
        elif "todo riesgo" in low:
            extracted["modalidad"] = "todo_riesgo"
        elif "terceros ampliado" in low:
            extracted["modalidad"] = "terceros_ampliado"
        elif "terceros" in low:
            extracted["modalidad"] = "terceros"
        elif extracted.get("ramo") in {"hogar", "salud"}:
            extracted["modalidad"] = extracted["ramo"]

        prima = _search_number(
            text,
            (
                r"(?:prima\s+(?:anual|total)|importe\s+total|total\s+recibo)\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",
            ),
        )
        if prima is not None:
            extracted["prima_anual_eur"] = prima
        franq = _search_number(text, (r"franquicia\s*[:=]?\s*([\d.,]+)\s*(?:€|EUR)",))
        if franq is not None:
            extracted["franquicia_eur"] = franq
        date_m = re.search(
            r"(?:renovaci[oó]n|vencimiento)\s*[:=]?\s*(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})",
            text,
            re.IGNORECASE,
        )
        if date_m:
            raw_d = date_m.group(1)
            if "/" in raw_d:
                dd, mm, yyyy = raw_d.split("/")
                extracted["fecha_renovacion"] = f"{yyyy}-{mm}-{dd}"
            else:
                extracted["fecha_renovacion"] = raw_d

    return extracted, warnings


def _is_valid_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def audit_local_extraction(
    vertical: VerticalKind,
    extracted: dict[str, Any],
) -> tuple[list[str], list[str], float]:
    """Valida completitud y coherencia numérica; devuelve (missing, issues, confidence)."""
    required = REQUIRED_FIELDS_BY_VERTICAL[vertical]
    missing: list[str] = []
    issues: list[str] = []

    for field_name in required:
        val = extracted.get(field_name)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(field_name)

    if vertical == "luz":
        days = extracted.get("dias_facturados")
        if days is not None and (not _is_valid_number(days) or not (1 <= int(days) <= 400)):
            issues.append("dias_facturados fuera de rango (1..400)")
        for pkey in ("potencia_p1_kw", "potencia_p2_kw"):
            pval = extracted.get(pkey)
            if pval is not None and (not _is_valid_number(pval) or not (0 < float(pval) <= 50)):
                issues.append(f"{pkey} fuera de rango (0..50 kW)")
        for kkey in ("kwh_p1", "kwh_p2", "kwh_p3"):
            kval = extracted.get(kkey)
            if kval is not None and (not _is_valid_number(kval) or float(kval) < 0):
                issues.append(f"{kkey} negativo o inválido")
        total = extracted.get("importe_total_eur")
        if total is not None and (not _is_valid_number(total) or float(total) <= 0):
            issues.append("importe_total_eur debe ser > 0")
    elif vertical == "gas":
        peaje = extracted.get("peaje")
        if peaje is not None and str(peaje).upper() not in {"RL.1", "RL.2", "RL.3"}:
            issues.append("peaje de gas inválido (esperado RL.1, RL.2 o RL.3)")
        days = extracted.get("dias_facturados")
        if days is not None and (not _is_valid_number(days) or not (1 <= int(days) <= 400)):
            issues.append("dias_facturados fuera de rango (1..400)")
        kwh = extracted.get("consumo_kwh")
        if kwh is not None and (not _is_valid_number(kwh) or float(kwh) <= 0):
            issues.append("consumo_kwh debe ser > 0")
        m3 = extracted.get("consumo_m3")
        pcs = extracted.get("factor_conversion")
        if (
            isinstance(m3, (int, float))
            and not isinstance(m3, bool)
            and isinstance(pcs, (int, float))
            and not isinstance(pcs, bool)
            and isinstance(kwh, (int, float))
            and not isinstance(kwh, bool)
        ):
            expected_kwh = float(m3) * float(pcs)
            if expected_kwh > 0 and abs(float(kwh) - expected_kwh) / expected_kwh > 0.05:
                issues.append("consumo_kwh incoherente frente a consumo_m3 * factor_conversion")
        total = extracted.get("importe_total_eur")
        if total is not None and (not _is_valid_number(total) or float(total) <= 0):
            issues.append("importe_total_eur debe ser > 0")
    elif vertical == "telco":
        cuota = extracted.get("cuota_mensual_eur")
        if cuota is not None and (not _is_valid_number(cuota) or float(cuota) <= 0):
            issues.append("cuota_mensual_eur debe ser > 0")
        fibra = extracted.get("fibra_mbps")
        if fibra is not None and (not _is_valid_number(fibra) or float(fibra) < 0):
            issues.append("fibra_mbps inválido")
        lines = extracted.get("lineas_moviles")
        if lines is not None and (not _is_valid_number(lines) or int(lines) < 0):
            issues.append("lineas_moviles inválido")
    elif vertical == "seguros":
        prima = extracted.get("prima_anual_eur")
        if prima is not None and (not _is_valid_number(prima) or float(prima) <= 0):
            issues.append("prima_anual_eur debe ser > 0")
        if extracted.get("modalidad") == "todo_riesgo_franquicia":
            franq = extracted.get("franquicia_eur")
            if franq is None:
                if "franquicia_eur" not in missing:
                    missing.append("franquicia_eur")
            elif not _is_valid_number(franq) or float(franq) <= 0:
                issues.append("franquicia_eur debe ser > 0 para todo_riesgo_franquicia")

    present = len(required) - sum(1 for f in required if f in missing)
    completeness = present / len(required) if required else 1.0
    penalty = 0.25 * len(issues)
    confidence = round(max(0.0, min(1.0, completeness - penalty)), 4)
    return missing, issues, confidence


def _filter_allowed_fields(vertical: VerticalKind, raw: dict[str, Any]) -> dict[str, Any]:
    allowed = set(REQUIRED_FIELDS_BY_VERTICAL[vertical]) | set(
        _OPTIONAL_FIELDS_BY_VERTICAL[vertical]
    )
    return {k: v for k, v in raw.items() if k in allowed and v is not None}


class HybridInvoiceExtractor:
    """Orquestador en 3 pasos: (1) local+SLM, (2) auditoría, (3) fallback PII fail-closed."""

    def __init__(
        self,
        *,
        shield: PiiShield | None = None,
        local_slm: LocalSlmClient | None = None,
        semantic_maskers: list[SemanticMasker] | None = None,
        external_fallback: ExternalFallbackClient | None = None,
        use_slm_masker: bool | None = None,
    ) -> None:
        maskers = list(semantic_maskers or ())
        has_ner_masker = any(getattr(m, "layer_name", None) == "layer2_ner" for m in maskers)
        append_slm = (
            use_slm_masker
            if use_slm_masker is not None
            else (local_slm is not None and not has_ner_masker)
        )
        if (
            append_slm
            and local_slm is not None
            and not any(getattr(m, "layer_name", None) == "layer2_slm" for m in maskers)
        ):
            maskers.append(SlmSemanticMaskerAdapter(local_slm))
        self._shield = shield or PiiShield(semantic_maskers=maskers)
        self._local_slm = local_slm
        self._external_fallback = external_fallback

    def extract(
        self,
        raw_text: str,
        *,
        vertical: VerticalKind,
        solo_local: bool = False,
        solo_enmascarar: bool = False,
        extraer_local: bool = True,
        include_redacted_text: bool = False,
    ) -> HybridExtractionResult:
        """Ejecuta el pipeline híbrido garantizando fail-closed antes de cualquier LLM externo."""
        warnings: list[str] = []
        extracted_local: dict[str, Any] = {}

        # Paso 1: extracción local (determinista + SLM local opcional)
        if extraer_local:
            det_fields, det_warnings = extract_deterministic_local(raw_text, vertical)
            extracted_local.update(det_fields)
            warnings.extend(det_warnings)

            if self._local_slm is not None and self._local_slm.is_available():
                try:
                    slm_raw = self._local_slm.extract_invoice(raw_text, vertical)
                    slm_clean, tainted_count = self._shield.sanitize_structured_dict(slm_raw)
                    if tainted_count > 0:
                        warnings.append(
                            f"El SLM local devolvió {tainted_count} fragmento(s) con PII; "
                            "fueron bloqueados/sanitizados antes de emitir el resultado."
                        )
                    slm_fields = _filter_allowed_fields(vertical, slm_clean)
                    # Los valores deterministas ya validados prevalecen; SLM completa huecos
                    for k, v in slm_fields.items():
                        if k not in extracted_local or extracted_local[k] is None:
                            extracted_local[k] = v
                except PiiRedactionFailedError:
                    raise
                except Exception as exc:
                    warnings.append(f"SLM local no pudo completar la extracción: {exc}")

            # Sanitiza también el diccionario local antes de auditar o devolver
            extracted_local, local_tainted = self._shield.sanitize_structured_dict(extracted_local)
            if local_tainted > 0:
                warnings.append(
                    f"Se eliminaron {local_tainted} dato(s) sensible(s) de campos locales."
                )

        # Paso 2: auditoría de completitud y coherencia numérica
        missing_fields, coherence_issues, confidence = audit_local_extraction(
            vertical, extracted_local
        )
        local_is_complete = bool(extraer_local and not missing_fields and not coherence_issues)

        if local_is_complete and not include_redacted_text and not solo_enmascarar:
            assert_shield_clean(
                json.dumps(extracted_local, ensure_ascii=False),
                context="salida local completa",
            )
            return HybridExtractionResult(
                vertical=vertical,
                status="local_complete",
                extractor_stage="local_complete",
                llm_fallback_used=False,
                extracted_local=extracted_local,
                extracted_final=dict(extracted_local),
                missing_fields=[],
                coherence_issues=[],
                confidence=confidence,
                redacted_text=None,
                pii_masked_count=0,
                pii_verified_clean=True,
                layers_applied=["local_deterministic"],
                warnings=warnings,
            )

        # Paso 3: Escudo PII fail-closed obligatorio ANTES de devolver o llamar a LLM externo
        shield_res = self._shield.redact_text(
            raw_text,
            preserve_postal_code=True,
            fail_closed=True,
        )

        if local_is_complete:
            assert_shield_clean(
                json.dumps(extracted_local, ensure_ascii=False),
                context="salida local completa (con texto redactado)",
            )
            return HybridExtractionResult(
                vertical=vertical,
                status="local_complete",
                extractor_stage="local_complete",
                llm_fallback_used=False,
                extracted_local=extracted_local,
                extracted_final=dict(extracted_local),
                missing_fields=[],
                coherence_issues=[],
                confidence=confidence,
                redacted_text=shield_res.redacted_text,
                pii_masked_count=shield_res.pii_masked_count,
                pii_verified_clean=True,
                preserved_postal_codes=shield_res.preserved_postal_codes,
                layers_applied=shield_res.layers_applied,
                warnings=warnings,
            )

        # Modo --solo-enmascarar / --solo-local / MCP / sin fallback externo configurado
        if solo_enmascarar or solo_local or self._external_fallback is None:
            return HybridExtractionResult(
                vertical=vertical,
                status="partial_redacted",
                extractor_stage="local_partial_redacted",
                llm_fallback_used=False,
                extracted_local=extracted_local,
                extracted_final=dict(extracted_local),
                missing_fields=missing_fields,
                coherence_issues=coherence_issues,
                confidence=confidence,
                redacted_text=shield_res.redacted_text,
                pii_masked_count=shield_res.pii_masked_count,
                pii_verified_clean=True,
                preserved_postal_codes=shield_res.preserved_postal_codes,
                layers_applied=shield_res.layers_applied,
                warnings=warnings,
            )

        # Doble puerta fail-closed inmediatamente antes de invocar al LLM externo
        assert_shield_clean(shield_res.redacted_text, context="fallback LLM externo (texto)")
        assert_shield_clean(
            json.dumps(extracted_local, ensure_ascii=False),
            context="fallback LLM externo (extracted_local)",
        )
        fallback_raw = self._external_fallback.complete_missing_fields(
            redacted_text=shield_res.redacted_text,
            vertical=vertical,
            extracted_local=dict(extracted_local),
            missing_fields=list(missing_fields),
        )
        fallback_clean, fb_tainted = self._shield.sanitize_structured_dict(fallback_raw)
        if fb_tainted > 0:
            warnings.append(
                f"El fallback externo devolvió {fb_tainted} fragmento(s) con PII; sanitizados."
            )
        merged = dict(extracted_local)
        for k, v in _filter_allowed_fields(vertical, fallback_clean).items():
            if k in missing_fields or k not in merged or merged[k] is None:
                merged[k] = v

        final_missing, final_issues, final_conf = audit_local_extraction(vertical, merged)
        assert_shield_clean(
            json.dumps(merged, ensure_ascii=False),
            context="resultado final híbrido",
        )
        final_status: ExtractionStatus = (
            "hybrid_complete" if not final_missing and not final_issues else "partial_redacted"
        )
        return HybridExtractionResult(
            vertical=vertical,
            status=final_status,
            extractor_stage="hybrid_llm_fallback",
            llm_fallback_used=True,
            extracted_local=extracted_local,
            extracted_final=merged,
            missing_fields=final_missing,
            coherence_issues=final_issues,
            confidence=final_conf,
            redacted_text=shield_res.redacted_text,
            pii_masked_count=shield_res.pii_masked_count,
            pii_verified_clean=True,
            preserved_postal_codes=shield_res.preserved_postal_codes,
            layers_applied=shield_res.layers_applied,
            warnings=warnings,
        )


__all__ = [
    "DEFAULT_LOCAL_SLM_MODEL",
    "DEFAULT_LOCAL_SLM_URL",
    "REQUIRED_FIELDS_BY_VERTICAL",
    "ExternalFallbackClient",
    "ExtractionStatus",
    "ExtractorStage",
    "HybridExtractionResult",
    "HybridInvoiceExtractor",
    "LocalSlmClient",
    "NerSemanticMaskerAdapter",
    "OllamaLocalSlmClient",
    "SlmSemanticMaskerAdapter",
    "VerticalKind",
    "audit_local_extraction",
    "detect_invoice_vertical",
    "extract_deterministic_local",
    "resolve_local_slm_config",
    "validate_local_slm_url",
]
