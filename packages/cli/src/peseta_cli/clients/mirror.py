"""Cliente compartido seguro para descargar snapshots diarios desde GitHub Releases."""

from __future__ import annotations

import json
import os
import zlib
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

if TYPE_CHECKING:
    import httpx

GITHUB_DATA_RELEASE_BASE = (
    "https://github.com/FabioBuron/peseta-cli/releases/download/data-miteco-latest"
)
MITECO_MIRROR_URL = f"{GITHUB_DATA_RELEASE_BASE}/miteco_snapshot.json.gz"
PVPC_MIRROR_URL = f"{GITHUB_DATA_RELEASE_BASE}/pvpc_snapshot.json.gz"
CNMC_MIRROR_URL = f"{GITHUB_DATA_RELEASE_BASE}/cnmc_snapshot.json.gz"
BDE_MIRROR_URL = f"{GITHUB_DATA_RELEASE_BASE}/bde_euribor_snapshot.json"

MIRROR_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_DISABLE_MIRROR_VALUES = frozenset({"1", "true", "yes", "si", "sí"})


def is_mirror_disabled(*, disable_mirror: bool = False) -> bool:
    """True si los espejos GitHub de datos están desactivados por flag o PESETA_DISABLE_MIRROR."""
    if disable_mirror:
        return True
    return os.environ.get("PESETA_DISABLE_MIRROR", "").strip().lower() in _DISABLE_MIRROR_VALUES


def validate_mirror_url(url: str) -> str:
    """Allowlist estricta HTTPS para la descarga de snapshots diarios en GitHub Releases."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(f"URL de espejo rechazada (solo https://): {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL de espejo rechazada: no se permiten credenciales userinfo.")
    if parsed.port is not None and parsed.port != 443:
        raise ValueError(f"URL de espejo rechazada (puerto no permitido): {parsed.port}.")
    host = (parsed.hostname or "").strip().lower()
    if host not in MIRROR_ALLOWED_HOSTS:
        raise ValueError(f"Host de espejo no permitido: {host!r}.")
    return url.strip()


def download_mirror_json(
    url: str,
    *,
    gzipped: bool,
    max_compressed_bytes: int,
    max_decompressed_bytes: int,
    timeout_seconds: float = 10.0,
    max_redirects: int = 5,
    user_agent: str,
    http_client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Descarga un JSON (opcionalmente gzip) desde GitHub Releases con límites anti-SSRF/zip."""
    import httpx

    try:
        current_url = validate_mirror_url(url)
    except ValueError:
        return None

    owns_client = http_client is None
    client = (
        http_client
        if http_client is not None
        else httpx.Client(timeout=timeout_seconds, follow_redirects=False)
    )
    try:
        headers = {
            "Accept": (
                "application/octet-stream, application/gzip, */*"
                if gzipped
                else "application/json, */*"
            ),
            "User-Agent": user_agent,
        }
        for hop in range(max_redirects + 1):
            with client.stream(
                "GET",
                current_url,
                headers=headers,
                follow_redirects=False,
                timeout=timeout_seconds,
            ) as resp:
                if resp.status_code in {301, 302, 303, 307, 308}:
                    if hop >= max_redirects:
                        return None
                    location = resp.headers.get("Location")
                    if not location:
                        return None
                    next_url = urljoin(current_url, location.strip())
                    current_url = validate_mirror_url(next_url)
                    continue
                resp.raise_for_status()
                content_length = resp.headers.get("Content-Length")
                byte_cap = max_compressed_bytes if gzipped else max_decompressed_bytes
                if content_length:
                    try:
                        if int(content_length) > byte_cap:
                            return None
                    except ValueError:
                        pass

                if gzipped:
                    total_compressed = 0
                    total_decompressed = 0
                    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    out_chunks: list[bytes] = []
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        total_compressed += len(chunk)
                        if total_compressed > max_compressed_bytes:
                            return None
                        rem_budget = max_decompressed_bytes - total_decompressed + 1
                        decoded = decompressor.decompress(chunk, max_length=rem_budget)
                        total_decompressed += len(decoded)
                        if (
                            total_decompressed > max_decompressed_bytes
                            or decompressor.unconsumed_tail
                        ):
                            return None
                        out_chunks.append(decoded)
                    tail = decompressor.flush(max_decompressed_bytes - total_decompressed + 1)
                    total_decompressed += len(tail)
                    if total_decompressed > max_decompressed_bytes:
                        return None
                    out_chunks.append(tail)
                    raw_text = b"".join(out_chunks).decode("utf-8")
                else:
                    total_bytes = 0
                    raw_chunks: list[bytes] = []
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        total_bytes += len(chunk)
                        if total_bytes > max_decompressed_bytes:
                            return None
                        raw_chunks.append(chunk)
                    raw_text = b"".join(raw_chunks).decode("utf-8")

                loaded = json.loads(raw_text)
                if not isinstance(loaded, dict):
                    return None
                return loaded
        return None
    except (httpx.HTTPError, ValueError, TypeError, zlib.error, UnicodeDecodeError):
        return None
    finally:
        if owns_client:
            client.close()


__all__ = [
    "BDE_MIRROR_URL",
    "CNMC_MIRROR_URL",
    "GITHUB_DATA_RELEASE_BASE",
    "MIRROR_ALLOWED_HOSTS",
    "MITECO_MIRROR_URL",
    "PVPC_MIRROR_URL",
    "download_mirror_json",
    "is_mirror_disabled",
    "validate_mirror_url",
]
