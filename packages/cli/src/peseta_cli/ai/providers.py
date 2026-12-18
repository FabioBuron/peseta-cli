"""Adaptadores LLM estructurados BYOK (OpenAI/Anthropic/Gemini) y Ollama local."""

import json
import os
import re
from typing import Any, Literal, Protocol, TypeVar
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from peseta_cli.ai.errors import LlmProviderError

LlmProviderName = Literal["openai", "anthropic", "gemini", "ollama"]
ModelT = TypeVar("ModelT", bound=BaseModel)


class LlmCallUsage(BaseModel):
    """Conteo de tokens de la última invocación LLM estructurada."""

    input_tokens: int = 0
    output_tokens: int = 0


_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1"}
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_EU_DECIMAL_RE = re.compile(r"^-?(?:\d+|\d{1,3}(?:\.\d{3})+),\d{1,6}$")
_DEFAULT_MODELS: dict[LlmProviderName, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-latest",
    "gemini": "gemini-2.5-flash",
    "ollama": "qwen2.5:7b",
}


class StructuredLlmClient(Protocol):
    """Protocolo mínimo para clientes LLM con salida estructurada Pydantic v2."""

    @property
    def provider_name(self) -> str:
        """Nombre identificador del proveedor o fake de test."""
        ...

    @property
    def is_local(self) -> bool:
        """True solo si la inferencia permanece estrictamente en máquina local."""
        ...

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ModelT],
    ) -> ModelT:
        """Ejecuta extracción estructurada y devuelve una instancia validada."""
        ...


def _normalize_eu_decimal_strings(node: Any) -> Any:
    """Normaliza decimales con coma española en campos 'value' sin tocar 'source_quote'."""
    if isinstance(node, list):
        return [_normalize_eu_decimal_strings(item) for item in node]
    if isinstance(node, dict):
        updated: dict[str, Any] = {}
        for k, v in node.items():
            if k == "value" and isinstance(v, str):
                stripped = v.strip()
                if _EU_DECIMAL_RE.fullmatch(stripped) is not None:
                    updated[k] = stripped.replace(".", "").replace(",", ".")
                    continue
            updated[k] = _normalize_eu_decimal_strings(v)
        return updated
    return node


def _unwrap_overgrounded_strings(data: Any, exc: ValidationError) -> None:
    """Desempaqueta objetos {'value': str} únicamente donde el esquema espera str plano."""

    def _can_index(container: Any, key: Any) -> bool:
        return (isinstance(container, dict) and key in container) or (
            isinstance(container, list) and isinstance(key, int) and 0 <= key < len(container)
        )

    for err in exc.errors():
        if err.get("type") != "string_type":
            continue
        loc = err.get("loc", ())
        if not loc:
            continue
        cursor = data
        for part in loc[:-1]:
            if _can_index(cursor, part):
                cursor = cursor[part]
            else:
                cursor = None
                break
        if cursor is None:
            continue
        leaf = loc[-1]
        if _can_index(cursor, leaf):
            val = cursor[leaf]
            if isinstance(val, dict) and isinstance(val.get("value"), str):
                cursor[leaf] = val["value"]


def _strip_json_fences(raw_text: str) -> str:
    """Elimina bloques <think> opcionales y envoltorios Markdown alrededor del JSON."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _resolve_openai_base_url(explicit_base_url: str | None = None) -> str:
    """Resuelve la URL base para OpenAI o gateways OpenAI-compatibles."""
    raw = (
        explicit_base_url
        if explicit_base_url is not None
        else (os.environ.get("OPENAI_BASE_URL") or os.environ.get("PESETA_AI_BASE_URL") or "")
    )
    return raw.strip().rstrip("/")


def _resolve_openai_chat_url(base_url: str) -> str:
    """Construye el endpoint /chat/completions sin duplicar el sufijo."""
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        return "https://api.openai.com/v1/chat/completions"
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _resolve_timeout_seconds() -> float:
    raw = os.environ.get("PESETA_AI_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return 60.0
    try:
        val = float(raw)
    except ValueError:
        return 60.0
    return val if val > 0 else 60.0


def normalize_provider_name(raw: str) -> LlmProviderName:
    """Normaliza el nombre del proveedor LLM."""
    cleaned = raw.strip().lower()
    if cleaned in ("openai", "anthropic", "gemini", "ollama"):
        return cleaned  # type: ignore[return-value]
    raise LlmProviderError(
        f"Proveedor LLM no soportado: {raw!r}. Usa openai, anthropic, gemini u ollama."
    )


def _is_local_ollama_url(base_url: str) -> bool:
    """Determina si el endpoint Ollama apunta estrictamente a loopback local."""
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host in _LOCAL_HOSTNAMES


class HttpStructuredLlmClient:
    """Cliente HTTP ligero basado en httpx para BYOK externo y Ollama local."""

    def __init__(
        self,
        *,
        provider: LlmProviderName,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._provider = provider
        self._model = model or _DEFAULT_MODELS[provider]
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._http_client = http_client
        self.last_usage: LlmCallUsage | None = None

        if provider == "ollama":
            resolved_url = (
                base_url or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
            ).rstrip("/")
            self._base_url = resolved_url
            self._is_local = _is_local_ollama_url(resolved_url)
        elif provider == "openai":
            self._base_url = _resolve_openai_base_url(base_url)
            self._is_local = False
        else:
            self._base_url = (base_url or "").strip().rstrip("/")
            self._is_local = False

    @property
    def provider_name(self) -> str:
        """Identificador legible del proveedor y modelo activo."""
        return f"{self._provider}:{self._model}"

    @property
    def is_local(self) -> bool:
        """True únicamente para Ollama ejecutado en loopback local."""
        return self._is_local

    def _post_json(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    url, headers=headers, json=payload, timeout=self._timeout
                )
            else:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise LlmProviderError(
                    f"Respuesta inesperada de {self._provider}: no es un objeto JSON."
                )
            return data
        except httpx.HTTPError as exc:
            raise LlmProviderError(f"Error de red/HTTP llamando a {self._provider}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise LlmProviderError(f"Respuesta JSON inválida de {self._provider}: {exc}") from exc

    def _record_usage(self, data: dict[str, Any]) -> None:
        """Extrae tokens de entrada/salida si el proveedor los incluye en su respuesta."""
        if self._provider == "openai":
            usage = data.get("usage")
            if isinstance(usage, dict):
                self.last_usage = LlmCallUsage(
                    input_tokens=int(usage.get("prompt_tokens") or 0),
                    output_tokens=int(usage.get("completion_tokens") or 0),
                )
        elif self._provider == "anthropic":
            usage = data.get("usage")
            if isinstance(usage, dict):
                self.last_usage = LlmCallUsage(
                    input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0),
                )
        elif self._provider == "gemini":
            usage = data.get("usageMetadata")
            if isinstance(usage, dict):
                self.last_usage = LlmCallUsage(
                    input_tokens=int(usage.get("promptTokenCount") or 0),
                    output_tokens=int(usage.get("candidatesTokenCount") or 0),
                )
        elif self._provider == "ollama" and ("prompt_eval_count" in data or "eval_count" in data):
            self.last_usage = LlmCallUsage(
                input_tokens=int(data.get("prompt_eval_count") or 0),
                output_tokens=int(data.get("eval_count") or 0),
            )

    def _call_provider_raw_json(self, *, system_prompt: str, user_prompt: str) -> str:
        schema_prompt = f"{system_prompt}\nResponde EXCLUSIVAMENTE con un objeto JSON válido."
        if self._provider == "openai":
            if not self._api_key:
                raise LlmProviderError("Falta OPENAI_API_KEY para usar el proveedor 'openai'.")
            url = _resolve_openai_chat_url(self._base_url)
            data = self._post_json(
                url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                payload={
                    "model": self._model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": schema_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            self._record_usage(data)
            content = data["choices"][0]["message"].get("content")
            if content is None or not str(content).strip():
                raise LlmProviderError("OpenAI devolvió contenido vacío.")
            return str(content)

        if self._provider == "anthropic":
            if not self._api_key:
                raise LlmProviderError(
                    "Falta ANTHROPIC_API_KEY para usar el proveedor 'anthropic'."
                )
            url = self._base_url or "https://api.anthropic.com/v1/messages"
            data = self._post_json(
                url,
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": "2023-06-01",
                },
                payload={
                    "model": self._model,
                    "max_tokens": 4096,
                    "temperature": 0,
                    "system": schema_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
            )
            self._record_usage(data)
            blocks = data.get("content", [])
            if not isinstance(blocks, list) or not blocks:
                raise LlmProviderError("Anthropic devolvió contenido vacío.")
            return str(blocks[0]["text"])

        if self._provider == "gemini":
            if not self._api_key:
                raise LlmProviderError("Falta GEMINI_API_KEY para usar el proveedor 'gemini'.")
            url = (
                self._base_url
                or f"https://generativelanguage.googleapis.com/v1beta/models/{self._model}:generateContent"
            )
            data = self._post_json(
                f"{url}?key={self._api_key}",
                headers={},
                payload={
                    "systemInstruction": {"parts": [{"text": schema_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {
                        "temperature": 0,
                        "responseMimeType": "application/json",
                    },
                },
            )
            self._record_usage(data)
            return str(data["candidates"][0]["content"]["parts"][0]["text"])

        # Ollama local / remoto
        url = f"{self._base_url}/api/chat"
        data = self._post_json(
            url,
            headers={},
            payload={
                "model": self._model,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": schema_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        self._record_usage(data)
        return str(data["message"]["content"])

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ModelT],
    ) -> ModelT:
        """Invoca al LLM y valida estrictamente el JSON devuelto contra Pydantic v2."""
        self.last_usage = None
        try:
            raw = self._call_provider_raw_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmProviderError(
                f"Estructura inesperada en la respuesta de {self._provider}: {exc}"
            ) from exc

        cleaned = _strip_json_fences(raw)
        try:
            return response_model.model_validate_json(cleaned)
        except ValidationError as exc:
            try:
                parsed_json = json.loads(cleaned)
                normalized_json = _normalize_eu_decimal_strings(parsed_json)
                _unwrap_overgrounded_strings(normalized_json, exc)
                try:
                    return response_model.model_validate(normalized_json)
                except ValidationError as exc2:
                    _unwrap_overgrounded_strings(normalized_json, exc2)
                    return response_model.model_validate(normalized_json)
            except (json.JSONDecodeError, ValidationError):
                pass
            raise LlmProviderError(
                f"La respuesta de {self._provider} no cumple el esquema "
                f"{response_model.__name__}: {exc}"
            ) from exc


def resolve_llm_client(
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> HttpStructuredLlmClient:
    """Resuelve automáticamente el proveedor LLM BYOK u Ollama según argumentos y entorno."""
    timeout = _resolve_timeout_seconds()
    if provider is not None:
        normalized = normalize_provider_name(provider)
        key_map: dict[LlmProviderName, str | None] = {
            "openai": os.environ.get("OPENAI_API_KEY"),
            "anthropic": os.environ.get("ANTHROPIC_API_KEY"),
            "gemini": os.environ.get("GEMINI_API_KEY"),
            "ollama": None,
        }
        return HttpStructuredLlmClient(
            provider=normalized,
            model=model,
            api_key=key_map[normalized],
            base_url=base_url,
            timeout_seconds=timeout,
        )

    for cand, env_var in (
        ("openai", "OPENAI_API_KEY"),
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    ):
        api_key = os.environ.get(env_var)
        if api_key:
            return HttpStructuredLlmClient(
                provider=cand,  # type: ignore[arg-type]
                model=model,
                api_key=api_key,
                base_url=base_url,
                timeout_seconds=timeout,
            )

    if os.environ.get("OLLAMA_HOST"):
        return HttpStructuredLlmClient(
            provider="ollama",
            model=model,
            base_url=base_url,
            timeout_seconds=timeout,
        )

    raise LlmProviderError(
        "No hay proveedor LLM configurado para extraer PDFs reales. "
        "Define OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY u OLLAMA_HOST "
        "(o indica --provider / usa --demo offline)."
    )
