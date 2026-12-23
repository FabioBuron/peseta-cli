"""Resolutor seguro anti-SSRF de enlaces acortados de Google Maps."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urljoin

from peseta_cli import __version__
from peseta_core.fuel.maps_url import unwrap_google_consent_url
from peseta_core.fuel.models import MapUrlParseError
from peseta_core.maps_url import (
    is_allowed_maps_host,
    is_consent_maps_host,
    validate_maps_url_security,
)

if TYPE_CHECKING:
    import httpx

DEFAULT_MAX_REDIRECT_HOPS = 5
_HEAD_FALLBACK_STATUSES = frozenset({403, 405, 501})


def _maybe_unwrap_consent(candidate: str) -> tuple[str, bool]:
    """Desenvuelve `consent.google.*` si incluye `continue=`; si no, la devuelve intacta."""
    parsed = validate_maps_url_security(candidate, allow_shorteners=True, allow_consent=True)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not is_consent_maps_host(host):
        return candidate, False
    params = parse_qs(parsed.query, keep_blank_values=True)
    if not (params.get("continue") or [""])[0].strip():
        return candidate, False
    unwrapped, _ = unwrap_google_consent_url(candidate, max_depth=3)
    return unwrapped, True


def _fetch_redirect_hop(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
) -> tuple[int, bool, str | None]:
    """Prioriza HEAD; si el servidor responde 403/405/501 usa GET en streaming sin leer cuerpo."""
    resp = client.head(url, follow_redirects=False, headers=headers)
    if resp.status_code in _HEAD_FALLBACK_STATUSES:
        with client.stream("GET", url, follow_redirects=False, headers=headers) as get_resp:
            loc = (
                str(get_resp.headers["location"]).strip()
                if "location" in get_resp.headers
                else None
            )
            return get_resp.status_code, get_resp.is_redirect, loc
    loc = str(resp.headers["location"]).strip() if "location" in resp.headers else None
    return resp.status_code, resp.is_redirect, loc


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

    if is_consent_maps_host(host):
        unwrapped, did_unwrap = _maybe_unwrap_consent(current)
        if not did_unwrap:
            return current
        current = unwrapped
        parsed = validate_maps_url_security(current, allow_shorteners=True, allow_consent=True)
        host = (parsed.hostname or "").lower().rstrip(".")

    if is_allowed_maps_host(host):
        return current

    import httpx

    headers = {
        "User-Agent": f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"
    }
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=8.0)
    try:
        for _ in range(max_hops):
            status_code, is_redirect, raw_location = _fetch_redirect_hop(client, current, headers)
            if not (is_redirect and raw_location):
                raise MapUrlParseError(
                    f"El enlace acortado no devolvió redirección a Maps "
                    f"(HTTP {status_code}); indica origen y destino manualmente."
                )

            candidate = urljoin(current, raw_location)
            next_parsed = validate_maps_url_security(
                candidate,
                allow_shorteners=True,
                allow_consent=True,
            )
            next_host = (next_parsed.hostname or "").lower().rstrip(".")
            if is_consent_maps_host(next_host):
                unwrapped, did_unwrap = _maybe_unwrap_consent(candidate)
                if not did_unwrap:
                    return candidate
                candidate = unwrapped
                next_parsed = validate_maps_url_security(
                    candidate,
                    allow_shorteners=True,
                    allow_consent=True,
                )
                next_host = (next_parsed.hostname or "").lower().rstrip(".")
            if is_allowed_maps_host(next_host):
                return candidate
            current = candidate
    except httpx.HTTPError as exc:
        raise MapUrlParseError(
            f"No se pudo expandir el enlace corto de Maps: {exc}. "
            "Indica origen y destino manualmente."
        ) from exc
    finally:
        if owns_client:
            client.close()

    raise MapUrlParseError(
        f"Se superó el máximo de {max_hops} redirecciones resolviendo el enlace de Maps; "
        "indica origen y destino manualmente."
    )
