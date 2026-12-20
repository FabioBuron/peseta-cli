"""Tests unitarios dirigidos para elevar cobertura en gas QR, seguridad, API, CNMC y SQLite."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from peseta_cli.storage.db import LocalDatabase, mask_cups
from peseta_core.fuel.models import FuelError, FuelRouteRequest, MapUrlParseError
from peseta_core.gas.qr import (
    GasQrParseError,
    _mask_cups_value,
    _mask_sensitive_code,
    parse_cnmc_gas_qr,
)
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import CorridorStation
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary
from peseta_server.security import (
    SlidingWindowRateLimiter,
    extract_client_ip,
    parse_csv_env,
    parse_trusted_proxy_networks,
)
from peseta_server.workers.cnmc import (
    _extract_gas_management_fee,
    _parse_dec_safe,
    _resolve_marketer_name,
    parse_cnmc_public_electricity_offers,
    parse_cnmc_public_gas_offers,
)

pytestmark = pytest.mark.unit


def _valid_cups(digits16: str = "0217010000000001") -> str:
    alphabet = "TRWAGMYFPDXBNJZSQVHLCKE"
    q, r = divmod(int(digits16) % 529, 23)
    return f"ES{digits16}{alphabet[q]}{alphabet[r]}"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "https://comparador.cnmc.gob.es/QRE?" + "a=" + "x" * 4200,
        "https://comparador.cnmc.gob.es/QRE?cups=abc\n",
        "http://comparador.cnmc.gob.es/QRE?cups=abc",
        "https://user@comparador.cnmc.gob.es/QRE?cups=abc",
        "https://evil.example/QRE?cups=abc",
        "https://comparador.cnmc.gob.es/QRE",
        "https://comparador.cnmc.gob.es/QRE?pP1=4.6&cfP1=100",
        "https://comparador.cnmc.gob.es/QRE?tarifa=2.0TD&cp=28001",
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&cp=28001&iniF=2026-01-01&finF=2026-01-31&peaje=RL4&cf=100",
        "https://comparador.cnmc.gob.es/QRE?cp=28001&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&cp=abc&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&cp=28001&iniF=2026-02-01&finF=2026-01-01&cf=100",
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&cp=28001&iniF=2026-01-01&finF=2026-01-31&m3=10&pcs=0",
    ],
)
def test_gas_qr_error_branches(bad_url: str) -> None:
    with pytest.raises(GasQrParseError):
        parse_cnmc_gas_qr(bad_url)


def test_gas_qr_short_masks_and_optional_warnings() -> None:
    assert _mask_cups_value("ES1234") == "***"
    assert _mask_sensitive_code("1234") == "***"
    inv = parse_cnmc_gas_qr(
        f"https://comparador.cnmc.gob.es/QRE?cups={_valid_cups()}&cp=35001"
        "&iniF=2026-01-01&finF=2026-01-31&cf=20000&peaje=&imp="
    )
    assert inv.territory == "CANARIAS"
    assert inv.warnings


def test_server_security_edge_branches() -> None:
    assert parse_csv_env(None) == []
    assert parse_csv_env(" a , , b ") == ["a", "b"]
    allow_all, nets = parse_trusted_proxy_networks("*, invalid-cidr, ::1")
    assert allow_all is True
    assert nets

    allow_default, default_nets = parse_trusted_proxy_networks("")
    assert allow_default is False
    assert default_nets

    assert extract_client_ip(None, {}) == "unknown"
    assert (
        extract_client_ip("[fe80::1%eth0]", {}, allow_all=False, trusted_networks=()) == "fe80::1"
    )
    assert (
        extract_client_ip(
            "10.0.1.5",
            {"x-forwarded-for": "10.0.1.9"},
            allow_all=False,
            trusted_networks=default_nets,
        )
        == "10.0.1.9"
    )

    limiter = SlidingWindowRateLimiter(max_keys=2)
    assert limiter.check("k", limit=0, window_seconds=10.0, now=1.0) == (False, 10)
    assert limiter.check("a", limit=5, window_seconds=10.0, now=1.0) == (True, 0)
    assert limiter.check("b", limit=5, window_seconds=10.0, now=2.0) == (True, 0)
    # Fuerza _evict_expired
    assert limiter.check("c", limit=5, window_seconds=10.0, now=20.0) == (True, 0)

    class _SlowValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: Any) -> ValhallaRouteSummary:
            await asyncio.sleep(0.2)
            return ValhallaRouteSummary(
                distance_km=Decimal("10"),
                duration_min=Decimal("10"),
                linestring_wkt="LINESTRING(-3.7 40.4, -3.6 40.5)",
                coordinates=[(40.4, -3.7), (40.5, -3.6)],
            )

        async def sources_to_targets(self, s: Any, t: Any) -> list[ValhallaMatrixEntry]:
            return []

        async def route_with_fuel_stop(self, o: Any, st: Any, d: Any) -> ValhallaRouteSummary:
            raise AssertionError("No alcanzado")

    app = create_app(
        repo=InMemoryServerRepository(),
        valhalla=_SlowValhalla(),
        rate_limit_enabled=True,
        route_timeout_sec=0.02,
    )
    with TestClient(app) as client:
        assert client.options("/v1/health").status_code in (200, 405)
        assert client.get("/docs").status_code == 200
        neg_cl = client.post(
            "/v1/fuel/optimize-route",
            content="{}",
            headers={"content-length": "-5"},
        )
        assert neg_cl.status_code == 400
        timeout_resp = client.post(
            "/v1/fuel/optimize-route",
            json={"origin": "40.416,-3.703", "destination": "40.5,-3.6"},
        )
        assert timeout_resp.status_code == 504
        assert client.get("/v1/pvpc?start_date=2026-12-20&end_date=2026-12-19").status_code == 422
        assert client.get("/v1/gas/tariffs?peaje=RL99").status_code == 422


def test_optimizer_matrix_fallback_and_redirect_limit() -> None:
    class _Repo(InMemoryServerRepository):
        async def query_corridor_stations(
            self,
            linestring_wkt: str,
            fuel_type: str,
            corridor_radius_m: int,
            route_distance_km: Decimal,
            *,
            limit: int = 30,
        ) -> tuple[list[CorridorStation], Decimal, datetime | None]:
            return (
                [
                    CorridorStation(
                        station_id="s1",
                        rotulo="LOW",
                        municipality="Palencia",
                        province="PALENCIA",
                        address="",
                        schedule="24H",
                        lat=42.01,
                        lon=-4.52,
                        price_eur_l=Decimal("1.45"),
                        route_progress=Decimal("0.5"),
                        distance_from_origin_km=Decimal("20.0"),
                    )
                ],
                Decimal("1.55"),
                datetime(2026, 12, 20, tzinfo=UTC),
            )

    class _ErrMatrixValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: Any) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("0.00"),
                duration_min=Decimal("0.0"),
                linestring_wkt="LINESTRING(-4.52 42.01, -4.52 42.01)",
                coordinates=[(42.01, -4.52), (42.01, -4.52)],
            )

        async def sources_to_targets(self, s: Any, t: Any) -> list[ValhallaMatrixEntry]:
            raise FuelError("matrix limit")

        async def route_with_fuel_stop(self, o: Any, st: Any, d: Any) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("2.00"),
                duration_min=Decimal("3.0"),
                linestring_wkt="LINESTRING(-4.52 42.01, -4.52 42.01)",
                coordinates=[(42.01, -4.52), (42.01, -4.52)],
            )

    async def _run() -> None:
        repo = _Repo()
        orch = FuelRouteOrchestrator(
            repo=repo,
            valhalla=_ErrMatrixValhalla(),
            geocoder=GeocoderService(repo),
        )
        res = await orch.optimize(FuelRouteRequest(origin="42.01,-4.52", destination="42.01,-4.52"))
        assert any("0 km" in w for w in res.warnings)
        assert any("Matriz rápida" in w for w in res.warnings)

        # Redirect loop (>5 saltos) en _resolve_maps_url
        def _loop_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "https://maps.app.goo.gl/next"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(_loop_handler)) as cl:
            orch2 = FuelRouteOrchestrator(
                repo=repo,
                valhalla=_ErrMatrixValhalla(),
                geocoder=GeocoderService(repo),
                http_client=cl,
            )
            with pytest.raises(MapUrlParseError, match="Demasiadas redirecciones"):
                await orch2._resolve_maps_url("https://maps.app.goo.gl/start")

    asyncio.run(_run())


def test_cnmc_helpers_and_db_edge_branches(tmp_path: Path) -> None:
    assert _parse_dec_safe(True) is None
    assert _parse_dec_safe("   ") is None
    assert _parse_dec_safe("nope") is None
    assert _resolve_marketer_name({"webOferta": "https://luzverde.es/oferta"}) == "Luzverde"
    assert _resolve_marketer_name({}) == "Comercializadora CNMC"
    assert _extract_gas_management_fee("Gestión de compra demo: 3,50 €/mes") is not None
    assert parse_cnmc_public_electricity_offers("no-lista") == []
    assert parse_cnmc_public_gas_offers("no-lista")

    assert mask_cups("ES12") == "***"
    db = LocalDatabase(tmp_path / "edges.db")
    assert db.save_hourly_consumption(1, []) == 0
    assert db.save_maximeter_peaks(1, []) == 0
    assert db.upsert_pvpc_prices(8741, []) == 0

    with db._connection() as conn:
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('bad_ts','s1','cnmc_live','no-es-fecha','{}')"
        )
    assert db.get_cached_catalog("bad_ts") is None
    with db._connection() as conn:
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('bad_ts2','s1','cnmc_live','no-es-fecha','{}')"
        )
    assert db.get_stale_catalog_cache("bad_ts2") is None


def test_extra_edge_coverage_core_and_server() -> None:
    from peseta_core.electricity.calendar import local_hour_to_utc
    from peseta_core.insurance.grounding import verify_grounding
    from peseta_core.insurance.legal import subtract_calendar_months
    from peseta_core.insurance.models import InsuranceError
    from peseta_core.privacy import contains_pii, redact_pii
    from peseta_server.workers.runner import should_refresh_daily_tariffs

    with pytest.raises(ValueError):
        local_hour_to_utc(date(2026, 5, 1), 25)
    with pytest.raises(ValueError):
        local_hour_to_utc(date(2026, 5, 1), 10, fold=2)

    assert verify_grounding({1: "hola"}, [("f", "   ", 1)]).failed_count == 1
    assert verify_grounding({1: "hola"}, [("f", "cita", 99)]).failed_count == 1

    with pytest.raises(InsuranceError):
        subtract_calendar_months(date(2026, 1, 1), -1)
    with pytest.raises(InsuranceError):
        subtract_calendar_months(date(1, 1, 1), 12)

    assert redact_pii("").redacted_text == ""
    assert contains_pii("") is False

    # Worker runner refresh edge cases
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
            datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
            stale_hours=24,
        )
        is True
    )
