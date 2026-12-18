"""Caché TTL acotada en memoria y utilidades de ETag para respuestas HTTP."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CachedPayload:
    """Entrada serializada lista para servir directamente desde memoria."""

    expires_at: float
    body: bytes
    etag: str


def compute_etag(body: bytes) -> str:
    """Calcula un ETag débil determinista sobre el payload JSON serializado."""
    digest = hashlib.sha256(body).hexdigest()[:16]
    return f'W/"{digest}"'


def etag_matches(if_none_match: str | None, current_etag: str) -> bool:
    """Comprueba si la cabecera If-None-Match coincide con el ETag actual."""
    if not if_none_match:
        return False
    stripped = if_none_match.strip()
    if stripped == "*":
        return True
    candidates = [token.strip() for token in stripped.split(",")]
    return current_etag in candidates


class TtlResponseCache:
    """Caché acotada FIFO+TTL para endpoints de lectura de peseta-server."""

    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max(1, max_entries)
        self._entries: dict[str, CachedPayload] = {}

    def get(self, key: str) -> CachedPayload | None:
        """Devuelve la entrada cacheada si existe y no ha expirado."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        if time.monotonic() >= entry.expires_at:
            self._entries.pop(key, None)
            return None
        return entry

    def set(self, key: str, body: bytes, ttl_seconds: float) -> CachedPayload:
        """Almacena un payload serializado con expiración monotónica acotada."""
        etag = compute_etag(body)
        if ttl_seconds <= 0:
            return CachedPayload(expires_at=0.0, body=body, etag=etag)
        if key not in self._entries and len(self._entries) >= self.max_entries:
            oldest_key = next(iter(self._entries))
            self._entries.pop(oldest_key, None)
        entry = CachedPayload(
            expires_at=time.monotonic() + ttl_seconds,
            body=body,
            etag=etag,
        )
        self._entries[key] = entry
        return entry

    def clear(self) -> None:
        """Limpia todas las entradas cacheadas."""
        self._entries.clear()
