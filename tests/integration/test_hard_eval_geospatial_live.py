"""Tests de integración en vivo: homónimos LATAM, rutas extremas e invariantes netos."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

pytestmark = pytest.mark.integration

BASE_URL = "http://127.0.0.1:8010"


@pytest.mark.parametrize(
    "city",
    ["Valencia", "Córdoba", "León", "Toledo", "Guadalajara", "Salamanca", "Mérida", "Trujillo"],
)
def test_live_latam_homonyms_resolve_inside_spain(city: str) -> None:
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(f"{BASE_URL}/v1/geocode", params={"q": city})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert 27.5 <= float(data["lat"]) <= 43.9, data
    assert -18.5 <= float(data["lon"]) <= 4.6, data


@pytest.mark.parametrize(
    ("origin", "destination", "must_be_200"),
    [
        ("A Coruña", "Almería", True),
        ("Palencia", "Villamuriel de Cerrato", True),
        ("Palencia", "Palencia", True),
        ("Málaga", "Logroño", True),
        ("A Coruña", "San Sebastián", True),
        ("Madrid", "Palma de Mallorca", False),
        ("Madrid", "Santa Cruz de Tenerife", False),
        ("Badajoz", "Lisboa", False),
    ],
)
def test_live_extreme_routes_never_500_and_preserve_savings_invariant(
    origin: str,
    destination: str,
    must_be_200: bool,
) -> None:
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{BASE_URL}/v1/fuel/optimize-route",
            json={
                "origin": origin,
                "destination": destination,
                "fuel_type": "G95E5",
                "liters_to_refuel": 45,
            },
        )
    assert resp.status_code < 500, resp.text
    if must_be_200:
        assert resp.status_code == 200, resp.text
        data = resp.json()
        for stop in data.get("stops", []):
            assert Decimal(str(stop["estimated_savings_eur"])) >= Decimal("0")
    else:
        assert resp.status_code in (200, 422), resp.text
