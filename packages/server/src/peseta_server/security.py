"""Endurecimiento HTTP/ASGI para exponer peseta-server tras reverse proxy HTTPS."""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import time
from collections import OrderedDict, deque
from collections.abc import Mapping, Sequence
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("peseta_server.security")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

DEFAULT_FORWARDED_ALLOW_IPS = "127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12"
DEFAULT_MAX_BODY_BYTES = 65536
DEFAULT_FUEL_RATE_LIMIT_PER_MIN = 15
DEFAULT_GEOCODE_RATE_LIMIT_PER_MIN = 30
DEFAULT_READ_RATE_LIMIT_PER_MIN = 120
DEFAULT_ROUTE_TIMEOUT_SEC = 25.0


def parse_csv_env(raw: str | None) -> list[str]:
    """Convierte una variable de entorno separada por comas en lista limpia."""
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def parse_trusted_proxy_networks(raw: str | None) -> tuple[bool, list[IPNetwork]]:
    """Parsea IPs/CIDRs de proxies de confianza; '*' requiere opt-in explícito."""
    tokens = parse_csv_env(raw)
    if not tokens:
        tokens = parse_csv_env(DEFAULT_FORWARDED_ALLOW_IPS)

    allow_all = False
    networks: list[IPNetwork] = []
    for token in tokens:
        if token == "*":
            allow_all = True
            continue
        try:
            if "/" in token:
                networks.append(ipaddress.ip_network(token, strict=False))
            else:
                addr = ipaddress.ip_address(token)
                prefix = 32 if isinstance(addr, ipaddress.IPv4Address) else 128
                networks.append(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))
        except ValueError:
            logger.warning("Entrada inválida ignorada en PESETA_FORWARDED_ALLOW_IPS: %r", token)
    return allow_all, networks


def _parse_ip(raw: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not raw:
        return None
    candidate = raw.strip().strip("[]")
    if not candidate:
        return None
    if "%" in candidate:
        candidate = candidate.split("%", maxsplit=1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_trusted_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_all: bool,
    trusted_networks: Sequence[IPNetwork],
) -> bool:
    if allow_all:
        return True
    return any(addr in net for net in trusted_networks)


def extract_client_ip(
    direct_host: str | None,
    headers: Mapping[str, str],
    *,
    allow_all: bool = False,
    trusted_networks: Sequence[IPNetwork] = (),
) -> str:
    """Extrae la IP real del cliente confiando en X-Forwarded-For solo tras proxy fiable."""
    direct_addr = _parse_ip(direct_host)
    if direct_addr is None:
        return (direct_host or "unknown").strip() or "unknown"

    if not _is_trusted_ip(direct_addr, allow_all=allow_all, trusted_networks=trusted_networks):
        return str(direct_addr)

    lowered = {k.lower(): v for k, v in headers.items()}
    xff = lowered.get("x-forwarded-for", "")
    if xff:
        parsed_chain = [addr for part in xff.split(",") if (addr := _parse_ip(part)) is not None]
        if parsed_chain:
            for addr in reversed(parsed_chain):
                if not _is_trusted_ip(addr, allow_all=allow_all, trusted_networks=trusted_networks):
                    return str(addr)
            return str(parsed_chain[0])

    x_real = _parse_ip(lowered.get("x-real-ip"))
    if x_real is not None:
        return str(x_real)

    return str(direct_addr)


class SlidingWindowRateLimiter:
    """Limitador por ventana deslizante en memoria con cota máxima de claves."""

    def __init__(self, *, max_keys: int = 10_000) -> None:
        self.max_keys = max(1, max_keys)
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def _evict_expired(self, now: float, window_seconds: float) -> None:
        cutoff = now - window_seconds
        expired_keys: list[str] = []
        for key, timestamps in self._buckets.items():
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                expired_keys.append(key)
        for key in expired_keys:
            self._buckets.pop(key, None)

    def check(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 60.0,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Comprueba si la petición entra en la cuota y devuelve (permitida, retry_after_s)."""
        if limit <= 0:
            return False, max(1, math.ceil(window_seconds))

        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds

        timestamps = self._buckets.get(key)
        if timestamps is None:
            if len(self._buckets) >= self.max_keys:
                self._evict_expired(current, window_seconds)
            while len(self._buckets) >= self.max_keys:
                self._buckets.popitem(last=False)
            timestamps = deque()
            self._buckets[key] = timestamps
        else:
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            self._buckets.move_to_end(key)

        if len(timestamps) >= limit:
            oldest = timestamps[0]
            retry_after = max(1, math.ceil(oldest + window_seconds - current))
            return False, retry_after

        timestamps.append(current)
        return True, 0


async def _send_json_response(
    send: Send,
    *,
    status_code: int,
    payload: dict[str, Any],
    extra_headers: Sequence[tuple[bytes, bytes]] = (),
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *extra_headers,
    ]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _PayloadTooLargeError(Exception):
    """Señal interna al superar el límite máximo de bytes en streaming."""


class BodySizeLimitMiddleware:
    """Middleware ASGI puro que rechaza cuerpos > max_bytes con HTTP 413."""

    def __init__(self, app: ASGIApp, *, max_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max(1, max_bytes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        raw_cl = headers.get("content-length")
        if raw_cl is not None:
            try:
                content_length = int(raw_cl.strip())
            except ValueError:
                await _send_json_response(
                    send,
                    status_code=400,
                    payload={
                        "error": "invalid_content_length",
                        "detail": "Content-Length inválido.",
                    },
                )
                return
            if content_length < 0:
                await _send_json_response(
                    send,
                    status_code=400,
                    payload={
                        "error": "invalid_content_length",
                        "detail": "Content-Length negativo.",
                    },
                )
                return
            if content_length > self.max_bytes:
                await _send_json_response(
                    send,
                    status_code=413,
                    payload={
                        "error": "payload_too_large",
                        "detail": (
                            f"El cuerpo de la petición supera el máximo permitido "
                            f"({self.max_bytes} bytes)."
                        ),
                        "max_bytes": self.max_bytes,
                    },
                )
                return

        received_bytes = 0
        response_started = False

        async def _limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > self.max_bytes:
                    raise _PayloadTooLargeError()
            return message

        async def _tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except _PayloadTooLargeError:
            if not response_started:
                await _send_json_response(
                    send,
                    status_code=413,
                    payload={
                        "error": "payload_too_large",
                        "detail": (
                            f"El cuerpo de la petición supera el máximo permitido "
                            f"({self.max_bytes} bytes)."
                        ),
                        "max_bytes": self.max_bytes,
                    },
                )


class SecurityHeadersMiddleware:
    """Inyecta cabeceras de seguridad estándar preservando Cache-Control explícito."""

    _STATIC_HEADERS: tuple[tuple[bytes, bytes], ...] = (
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    )

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for key, val in self._STATIC_HEADERS:
                    if key not in present:
                        headers.append((key, val))
                if b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


class RateLimitMiddleware:
    """Middleware ASGI de rate limiting por IP real y coste de endpoint."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: SlidingWindowRateLimiter | None = None,
        forwarded_allow_ips: str = DEFAULT_FORWARDED_ALLOW_IPS,
        fuel_limit_per_min: int = DEFAULT_FUEL_RATE_LIMIT_PER_MIN,
        geocode_limit_per_min: int = DEFAULT_GEOCODE_RATE_LIMIT_PER_MIN,
        read_limit_per_min: int = DEFAULT_READ_RATE_LIMIT_PER_MIN,
        window_seconds: float = 60.0,
    ) -> None:
        self.app = app
        self.limiter = limiter or SlidingWindowRateLimiter()
        self.allow_all, self.trusted_networks = parse_trusted_proxy_networks(forwarded_allow_ips)
        self.fuel_limit_per_min = fuel_limit_per_min
        self.geocode_limit_per_min = geocode_limit_per_min
        self.read_limit_per_min = read_limit_per_min
        self.window_seconds = window_seconds

    def _classify(self, method: str, path: str) -> tuple[str, int] | None:
        if method == "OPTIONS":
            return None
        if method == "POST" and path == "/v1/fuel/optimize-route":
            return ("fuel_route", self.fuel_limit_per_min)
        if path == "/v1/geocode":
            return ("geocode", self.geocode_limit_per_min)
        if path.startswith("/v1/"):
            return ("read", self.read_limit_per_min)
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        classification = self._classify(method, path)
        if classification is None:
            await self.app(scope, receive, send)
            return

        bucket, limit = classification
        client = scope.get("client")
        direct_host = client[0] if client else None
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        client_ip = extract_client_ip(
            direct_host,
            headers,
            allow_all=self.allow_all,
            trusted_networks=self.trusted_networks,
        )
        allowed, retry_after = self.limiter.check(
            f"{bucket}:{client_ip}",
            limit=limit,
            window_seconds=self.window_seconds,
        )
        if not allowed:
            await _send_json_response(
                send,
                status_code=429,
                payload={
                    "error": "rate_limit_exceeded",
                    "detail": (
                        f"Límite de peticiones excedido para '{bucket}'. "
                        f"Reintenta en {retry_after} s."
                    ),
                    "retry_after_seconds": retry_after,
                },
                extra_headers=((b"retry-after", str(retry_after).encode("ascii")),),
            )
            return

        await self.app(scope, receive, send)
