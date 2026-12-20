"""Tests unitarios del endurecimiento HTTP/ASGI y manifiestos HTTPS de Coolify."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app
from peseta_server.security import (
    SlidingWindowRateLimiter,
    extract_client_ip,
    parse_trusted_proxy_networks,
)

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
INFRA_DIR = ROOT_DIR / "infra"


class _HealthyValhalla:
    async def health(self) -> bool:
        return True

    async def base_route(self, points: Any) -> Any:
        raise AssertionError("No debería invocarse en este test")

    async def sources_to_targets(self, sources: Any, targets: Any) -> Any:
        raise AssertionError("No debería invocarse en este test")

    async def route_with_fuel_stop(self, origin: Any, stop: Any, destination: Any) -> Any:
        raise AssertionError("No debería invocarse en este test")


def test_extract_client_ip_trusts_only_configured_proxies() -> None:
    allow_all, nets = parse_trusted_proxy_networks("127.0.0.1,10.0.1.0/24")
    assert allow_all is False

    # Desde proxy fiable (coolify-proxy en 10.0.1.5): toma la IP cliente real más a la derecha.
    ip = extract_client_ip(
        "10.0.1.5",
        {"x-forwarded-for": "1.2.3.4, 88.12.34.56, 10.0.1.5"},
        allow_all=allow_all,
        trusted_networks=nets,
    )
    assert ip == "88.12.34.56"

    # Spoofing desde IP pública NO confiable: ignora X-Forwarded-For.
    spoofed = extract_client_ip(
        "203.0.113.10",
        {"x-forwarded-for": "198.51.100.99", "x-real-ip": "198.51.100.99"},
        allow_all=allow_all,
        trusted_networks=nets,
    )
    assert spoofed == "203.0.113.10"

    # Fallback a X-Real-IP si no hay XFF y el origen es confiable.
    real_ip = extract_client_ip(
        "127.0.0.1",
        {"x-real-ip": "80.30.20.10"},
        allow_all=allow_all,
        trusted_networks=nets,
    )
    assert real_ip == "80.30.20.10"


def test_sliding_window_rate_limiter_enforces_and_recovers() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=3)
    assert limiter.check("ip1", limit=2, window_seconds=60.0, now=100.0) == (True, 0)
    assert limiter.check("ip1", limit=2, window_seconds=60.0, now=110.0) == (True, 0)
    allowed, retry_after = limiter.check("ip1", limit=2, window_seconds=60.0, now=120.0)
    assert allowed is False
    assert retry_after == 40

    # Tras expirar la primera entrada, recupera capacidad.
    assert limiter.check("ip1", limit=2, window_seconds=60.0, now=161.0) == (True, 0)

    # Cota máxima de claves ante inundación de IPs aleatorias.
    for i in range(10):
        limiter.check(f"flood-{i}", limit=5, window_seconds=60.0, now=200.0)
    assert len(limiter._buckets) <= 3


def test_security_headers_and_cache_control_preserved() -> None:
    app = create_app(
        repo=InMemoryServerRepository(),
        valhalla=_HealthyValhalla(),
        cache_ttl_seconds=30.0,
        rate_limit_enabled=False,
    )
    with TestClient(app) as client:
        resp = client.get("/v1/telco/catalog")
        assert resp.status_code == 200
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert "geolocation=()" in resp.headers["permissions-policy"]
        assert "max-age=30" in resp.headers["cache-control"]

        # Error 404 sin Cache-Control de ruta -> inyecta no-store.
        not_found = client.get("/v1/no-existe")
        assert not_found.status_code == 404
        assert not_found.headers["cache-control"] == "no-store"
        assert not_found.headers["x-content-type-options"] == "nosniff"


def test_rate_limit_differentiated_buckets_and_429() -> None:
    app = create_app(
        repo=InMemoryServerRepository(),
        valhalla=_HealthyValhalla(),
        fuel_rate_limit_per_min=1,
        geocode_rate_limit_per_min=1,
        read_rate_limit_per_min=3,
        forwarded_allow_ips="127.0.0.1,testclient",
    )
    with TestClient(app) as client:
        # Bucket fuel saturado tras 1 petición (aunque sea 422 de validación).
        r1 = client.post("/v1/fuel/optimize-route", json={})
        assert r1.status_code == 422
        r2 = client.post("/v1/fuel/optimize-route", json={})
        assert r2.status_code == 429
        assert int(r2.headers["retry-after"]) >= 1
        assert r2.json()["error"] == "rate_limit_exceeded"
        assert r2.headers["x-content-type-options"] == "nosniff"

        # El bucket read sigue disponible independientemente del de fuel.
        assert client.get("/v1/health").status_code == 200
        assert client.get("/v1/health").status_code == 200
        assert client.get("/v1/health").status_code == 200
        r_read_blocked = client.get("/v1/health")
        assert r_read_blocked.status_code == 429
        assert r_read_blocked.headers["retry-after"]


def test_body_size_limit_content_length_and_streaming() -> None:
    app = create_app(
        repo=InMemoryServerRepository(),
        valhalla=_HealthyValhalla(),
        max_body_bytes=128,
        rate_limit_enabled=False,
    )
    with TestClient(app) as client:
        oversized = "x" * 200
        r_cl = client.post(
            "/v1/fuel/optimize-route",
            content=oversized,
            headers={"content-type": "application/json"},
        )
        assert r_cl.status_code == 413
        assert r_cl.json()["error"] == "payload_too_large"
        assert r_cl.json()["max_bytes"] == 128
        assert r_cl.headers["x-content-type-options"] == "nosniff"

        bad_cl = client.post(
            "/v1/fuel/optimize-route",
            content="{}",
            headers={"content-length": "no-es-numero"},
        )
        assert bad_cl.status_code == 400


@pytest.mark.anyio
async def test_body_size_limit_chunked_without_content_length() -> None:
    from peseta_server.security import BodySizeLimitMiddleware

    messages: list[dict[str, Any]] = []

    async def _echo_app(scope: Any, receive: Any, send: Any) -> None:
        while True:
            msg = await receive()
            if not msg.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = BodySizeLimitMiddleware(_echo_app, max_bytes=32)

    chunks = [b"a" * 20, b"b" * 20]

    async def _stream() -> AsyncIterator[dict[str, Any]]:
        for idx, data in enumerate(chunks):
            yield {"type": "http.request", "body": data, "more_body": idx + 1 < len(chunks)}

    gen = _stream()

    async def _receive() -> dict[str, Any]:
        return await anext(gen)

    async def _send(msg: dict[str, Any]) -> None:
        messages.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/v1/fuel/optimize-route", "headers": []}
    await mw(scope, _receive, _send)
    assert messages[0]["status"] == 413


def test_cors_and_trusted_host_opt_in() -> None:
    app = create_app(
        repo=InMemoryServerRepository(),
        valhalla=_HealthyValhalla(),
        cors_origins=["https://app.peseta.example"],
        allowed_hosts=["api.peseta.example", "testserver"],
        rate_limit_enabled=False,
    )
    with TestClient(app, base_url="http://api.peseta.example") as client:
        ok = client.get("/v1/health", headers={"Origin": "https://app.peseta.example"})
        assert ok.status_code == 200
        assert ok.headers.get("access-control-allow-origin") == "https://app.peseta.example"

        denied_origin = client.get("/v1/health", headers={"Origin": "https://evil.example"})
        assert denied_origin.status_code == 200
        assert "access-control-allow-origin" not in denied_origin.headers

        bad_host = client.get("/v1/health", headers={"Host": "evil.example"})
        assert bad_host.status_code == 400


def test_coolify_https_override_and_traefik_dynamic_manifests() -> None:
    override_path = INFRA_DIR / "docker-compose.coolify-https.yml"
    override = yaml.safe_load(override_path.read_text(encoding="utf-8"))
    assert set(override["services"].keys()) == {"api"}
    api_svc = override["services"]["api"]
    assert "coolify" in api_svc["networks"]
    assert override["networks"]["coolify"]["external"] is True
    labels = "\n".join(str(lbl) for lbl in api_svc["labels"])
    assert "traefik.enable=true" in labels
    assert "certresolver=letsencrypt" in labels
    assert "ratelimit" in labels
    assert "contentTypeNosniff=true" in labels

    dynamic_path = INFRA_DIR / "coolify-traefik-dynamic.example.yaml"
    dynamic = yaml.safe_load(dynamic_path.read_text(encoding="utf-8"))
    assert "peseta-https" in dynamic["http"]["routers"]
    assert dynamic["http"]["routers"]["peseta-https"]["tls"]["certResolver"] == "letsencrypt"
    assert "peseta-ratelimit" in dynamic["http"]["middlewares"]
    assert "peseta-security-headers" in dynamic["http"]["middlewares"]
