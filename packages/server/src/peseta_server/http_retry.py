"""Utilidades HTTP asíncronas con timeouts explícitos y reintentos acotados."""

import asyncio
from typing import Any

import httpx

DEFAULT_HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)
TRANSIENT_STATUS_CODES = frozenset({502, 503, 504})


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_retries: int = 2,
    retry_delay: float = 0.2,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    timeout: httpx.Timeout | float | None = None,
) -> httpx.Response:
    """Ejecuta una petición HTTP con hasta `max_retries` reintentos ante fallos transitorios."""
    attempts = max(0, max_retries) + 1
    last_exc: Exception | None = None

    for attempt in range(attempts):
        try:
            kwargs: dict[str, Any] = {}
            if headers is not None:
                kwargs["headers"] = headers
            if params is not None:
                kwargs["params"] = params
            if json is not None:
                kwargs["json"] = json
            if timeout is not None:
                kwargs["timeout"] = timeout

            response = await client.request(method, url, **kwargs)
            if response.status_code in TRANSIENT_STATUS_CODES and attempt + 1 < attempts:
                if retry_delay > 0:
                    await asyncio.sleep(retry_delay * (attempt + 1))
                continue
            return response
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                if retry_delay > 0:
                    await asyncio.sleep(retry_delay * (attempt + 1))
                continue
            raise

    assert last_exc is not None
    raise last_exc
