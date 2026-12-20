"""Tests de integración HTTP chaos contra el servidor vivo 127.0.0.1:8010."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = "http://127.0.0.1:8010"


def test_live_concurrent_bursts_and_etag_304() -> None:
    endpoints = (
        "/v1/health",
        "/v1/electricity/tariffs",
        "/v1/gas/tariffs",
        "/v1/telco/catalog",
    )

    def _hit(ep: str) -> int:
        with httpx.Client(timeout=15.0) as client:
            r1 = client.get(f"{BASE_URL}{ep}")
            if r1.status_code != 200:
                return r1.status_code
            etag = r1.headers.get("etag")
            if etag:
                r2 = client.get(f"{BASE_URL}{ep}", headers={"If-None-Match": etag})
                assert r2.status_code == 304
            assert r1.headers.get("x-content-type-options") == "nosniff"
            return r1.status_code

    tasks = [ep for ep in endpoints for _ in range(5)]
    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(_hit, tasks))
    assert all(code == 200 for code in statuses), statuses


def test_live_fuel_rate_limit_isolated_via_trusted_proxy_ip() -> None:
    # Usa una IP de documentación RFC 5737 vía X-Forwarded-For desde loopback confiable
    # para NO agotar el cubo de 127.0.0.1 que usan otros tests de integración.
    headers = {"X-Forwarded-For": "198.51.100.250"}
    codes: list[int] = []
    retry_after: str | None = None
    with httpx.Client(timeout=10.0) as client:
        for _ in range(17):
            resp = client.post(f"{BASE_URL}/v1/fuel/optimize-route", json={}, headers=headers)
            codes.append(resp.status_code)
            if resp.status_code == 429:
                retry_after = resp.headers.get("retry-after")
        health = client.get(f"{BASE_URL}/v1/health")
    assert 429 in codes, codes
    assert retry_after is not None and int(retry_after) >= 1
    assert health.status_code == 200
