"""Resolutor seguro anti-SSRF de enlaces acortados de Google Maps."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urljoin

from peseta_cli import __version__
from peseta_core.fuel.models import MapUrlParseError
from peseta_core.maps_url import (
    is_allowed_maps_host,
    is_consent_maps_host,
    validate_maps_url_security,
)

if TYPE_CHECKING:
    import httpx

DEFAULT_MAX_REDIRECT_HOPS = 5


def resolve_short_maps_url(
    url: str,
    *,
    http_client: httpx.Client | None = None,
    max_hops: int = DEFAULT_MAX_REDIRECT_HOPS,
) -> str:
    """Expande enlaces acortados validando esquema HTTPS y allowlist en CADA salto Location."""
    parsed = validate_maps_url_security(url, allow_shorteners=True, allow_consent=True)
    host = (parsed.hostname or "").lower().rstrip(".")
    current = url.strip()

    if is_allowed_maps_host(host) or is_consent_maps_host(host):
        return current

    import httpx

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=8.0)
    try:
        for _ in range(max_hops):
            resp = client.get(
                current,
                follow_redirects=False,
                headers={
                    "User-Agent": f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"
                },
            )
            if not (resp.is_redirect and "location" in resp.headers):
                raise MapUrlParseError(
                    f"El enlace acortado {url!r} no devolvió redirección a Maps "
                    f"(HTTP {resp.status_code}); indica la ruta manualmente con --from y --to."
                )

            raw_location = str(resp.headers["location"]).strip()
            candidate = urljoin(current, raw_location)
            next_parsed = validate_maps_url_security(
                candidate,
                allow_shorteners=True,
                allow_consent=True,
            )
            next_host = (next_parsed.hostname or "").lower().rstrip(".")
            if is_consent_maps_host(next_host) or is_allowed_maps_host(next_host):
                return candidate
            current = candidate
    except httpx.HTTPError as exc:
        raise MapUrlParseError(
            f"No se pudo expandir el enlace corto {url!r}: {exc}. "
            "Indica la ruta manualmente con --from y --to."
        ) from exc
    finally:
        if owns_client:
            client.close()

    raise MapUrlParseError(
        f"Se superó el máximo de {max_hops} redirecciones resolviendo {url!r}; "
        "indica la ruta manualmente con --from y --to."
    )
