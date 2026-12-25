"""Excepciones ligeras del cliente VPS sin dependencias de terceros."""

from __future__ import annotations


class VpsUnavailableError(RuntimeError):
    """Error lanzado cuando el VPS no responde o devuelve fallo de servidor."""


class VpsRateLimitedError(VpsUnavailableError):
    """Error lanzado cuando el VPS responde HTTP 429 (límite de peticiones)."""

    status_code: int = 429

    def __init__(
        self,
        message: str | None = None,
        *,
        retry_after_seconds: int | None = None,
        path: str = "",
        detail: str | None = None,
    ) -> None:
        self.status_code = 429
        self.retry_after_seconds = retry_after_seconds
        self.path = path
        self.detail = detail
        if message is None:
            if retry_after_seconds is not None:
                message = (
                    f"Límite de peticiones alcanzado (HTTP 429). "
                    f"Reintenta en {retry_after_seconds} segundos."
                )
            else:
                message = "Límite de peticiones alcanzado (HTTP 429)."
        super().__init__(message)


__all__ = ["VpsRateLimitedError", "VpsUnavailableError"]
