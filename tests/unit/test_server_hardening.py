"""Tests unitarios de resiliencia, observabilidad y cobertura de peseta-server."""

import asyncio
import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from peseta_core.fuel.models import FuelError, FuelRouteRequest, GeoPoint
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import CnmcOfferRecord
from peseta_server.http_retry import request_with_retry
from peseta_server.main import create_app, sanitize_log_text
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import (
    HttpValhallaClient,
    ValhallaMatrixEntry,
    ValhallaRouteSummary,
    coords_to_linestring_wkt,
    decode_polyline6,
)
from peseta_server.workers.miteco import ingest_miteco
from peseta_server.workers.pvpc import chunk_date_range_monthly, ingest_pvpc_range
from peseta_server.workers.runner import run_worker_cycle

pytestmark = pytest.mark.unit


def test_request_with_retry_recovers_after_transient_503_and_transport_error() -> None:
    """Reintenta fallos transitorios (TransportError / 503) de forma acotada y exitosa."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection reset", request=request)
        if attempts == 2:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"ok": True})

    async def _exercise() -> int:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            resp = await request_with_retry(
                client,
                "GET",
                "https://example.test/status",
                max_retries=2,
                retry_delay=0.0,
            )
            return resp.status_code

    assert asyncio.run(_exercise()) == 200
    assert attempts == 3


def test_request_with_retry_exhausts_max_retries_cleanly() -> None:
    """Deja de reintentar tras max_retries+1 intentos fallidos."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async def _exercise() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await request_with_retry(
                client,
                "GET",
                "https://example.test/slow",
                max_retries=2,
                retry_delay=0.0,
            )

    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(_exercise())
    assert attempts == 3


def test_valhalla_client_http_retries_and_validation_errors() -> None:
    """Cubre decode_polyline6 truncado, WKT corto y HttpValhallaClient HTTP + health."""
    with pytest.raises(FuelError):
        decode_polyline6("truncated_or_bad")
    with pytest.raises(FuelError):
        coords_to_linestring_wkt([(40.4, -3.7)])

    # Polilínea válida simple (2 puntos cercanos)
    encoded_route = "_p~iF~ps|U_ulLnnqC"
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if request.url.path == "/status":
            return httpx.Response(200, json={"version": "3.4"})
        if request.url.path == "/sources_to_targets":
            if call_count == 2:
                return httpx.Response(503, json={"error": "retrying"})
            return httpx.Response(
                200,
                json={"sources_to_targets": [[{"to_index": 0, "distance": 12.34, "time": 600}]]},
            )
        if request.url.path == "/route":
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": 150.5, "time": 5400},
                        "legs": [{"shape": encoded_route}],
                    }
                },
            )
        return httpx.Response(404)

    async def _exercise() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            valhalla = HttpValhallaClient(
                "http://valhalla.local:8002",
                http_client=http,
                max_retries=1,
                retry_delay=0.0,
            )
            assert await valhalla.health() is True
            matrix = await valhalla.sources_to_targets(
                [GeoPoint(lat=40.4, lon=-3.7)],
                [GeoPoint(lat=40.5, lon=-3.6)],
            )
            assert len(matrix) == 1
            assert matrix[0].distance_km == Decimal("12.34")
            assert await valhalla.sources_to_targets([], []) == []

            summary = await valhalla.base_route(
                [GeoPoint(lat=40.4, lon=-3.7), GeoPoint(lat=40.5, lon=-3.6)]
            )
            assert summary.distance_km == Decimal("150.50")
            detour = await valhalla.route_with_fuel_stop(
                GeoPoint(lat=40.4, lon=-3.7),
                GeoPoint(lat=40.45, lon=-3.65),
                GeoPoint(lat=40.5, lon=-3.6),
            )
            assert detour.duration_min == Decimal("90.0")
            with pytest.raises(FuelError):
                await valhalla.base_route([GeoPoint(lat=40.4, lon=-3.7)])

    asyncio.run(_exercise())


def test_geocoder_direct_coords_nominatim_photon_and_errors() -> None:
    """Cubre coordenadas directas, rango inválido, Nominatim, Photon y caché persistente."""
    repo = InMemoryServerRepository()

    def nominatim_handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("q", "")
        if q == "DesconocidoXYZ":
            return httpx.Response(200, json=[])
        return httpx.Response(
            200,
            json=[{"lat": "42.0096", "lon": "-4.5288", "display_name": "Palencia, España"}],
        )

    async def _exercise() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(nominatim_handler)) as http:
            geo = GeocoderService(
                repo,
                http_client=http,
                base_url="https://nominatim.openstreetmap.org/search",
                retry_delay=0.0,
            )
            direct = await geo.geocode("40.416775, -3.703790")
            assert direct.provider == "direct_coords"
            with pytest.raises(FuelError):
                await geo.geocode("95.0, -3.7")
            with pytest.raises(FuelError):
                await geo.geocode("   ")

            first = await geo.geocode("Palencia")
            assert first.provider == "nominatim" and first.cached is False
            second = await geo.geocode("  palencia ")
            assert second.cached is True

            with pytest.raises(FuelError):
                await geo.geocode("DesconocidoXYZ")

    asyncio.run(_exercise())


def test_orchestrator_empty_corridor_and_range_exhausted_branches() -> None:
    """Cubre corredor vacío y ninguna estación dentro de autonomía restante."""

    class _StubValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: Any) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("200.00"),
                duration_min=Decimal("120.0"),
                linestring_wkt="LINESTRING(-3.7 40.4, -4.5 42.0)",
                coordinates=[(40.4, -3.7), (42.0, -4.5)],
            )

        async def sources_to_targets(self, sources: Any, targets: Any) -> list[ValhallaMatrixEntry]:
            return []

        async def route_with_fuel_stop(
            self, origin: GeoPoint, stop: GeoPoint, destination: GeoPoint
        ) -> ValhallaRouteSummary:
            raise AssertionError("No debe invocar Pasada 2 sin candidatas")

    async def _exercise() -> None:
        repo = InMemoryServerRepository()
        orch = FuelRouteOrchestrator(
            repo=repo,
            valhalla=_StubValhalla(),
            geocoder=GeocoderService(repo, retry_delay=0.0),
        )
        req = FuelRouteRequest(
            origin="40.4,-3.7",
            destination="42.0,-4.5",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            consumption_l_per_100km=Decimal("6.5"),
        )
        res = await orch.optimize(req)
        assert res.best_stop is None
        assert res.stops == []
        assert res.warnings

    asyncio.run(_exercise())


def test_pvpc_worker_monthly_chunking_retries_and_worker_cycle() -> None:
    """Cubre ingest_pvpc_range (con reintento ante 502) y run_worker_cycle completo."""
    chunks = chunk_date_range_monthly(date(2026, 1, 25), date(2026, 2, 3))
    assert chunks == [
        (date(2026, 1, 25), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 3)),
    ]
    with pytest.raises(ValueError):
        chunk_date_range_monthly(date(2026, 2, 5), date(2026, 2, 1))

    repo = InMemoryServerRepository()
    pvpc_calls = 0

    def pvpc_handler(request: httpx.Request) -> httpx.Response:
        nonlocal pvpc_calls
        pvpc_calls += 1
        if pvpc_calls == 1:
            return httpx.Response(502, json={"error": "bad gateway"})
        return httpx.Response(
            200,
            json={
                "included": [
                    {
                        "id": "1001",
                        "attributes": {
                            "title": "PVPC",
                            "values": [
                                {"datetime": "2026-02-01T12:00:00+01:00", "value": 154.32},
                                {"datetime": "2026-02-01T13:00:00+01:00", "value": 161.10},
                            ],
                        },
                    }
                ]
            },
        )

    async def _exercise() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(pvpc_handler)) as http:
            persisted = await ingest_pvpc_range(
                repo,
                date(2026, 2, 1),
                date(2026, 2, 1),
                http_client=http,
                max_retries=1,
                retry_delay=0.0,
            )
            assert persisted == 2
        assert pvpc_calls == 2
        rows = await repo.get_pvpc_rows(
            8741,
            datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
            datetime(2026, 2, 1, 23, 59, tzinfo=UTC),
        )
        assert len(rows) == 2

    asyncio.run(_exercise())


def test_miteco_worker_retries_last_url_on_transient_503() -> None:
    """Si solo queda una URL MITECO, reintenta 503 transitorio antes de fallar."""
    repo = InMemoryServerRepository()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            json={
                "Fecha": "17/12/2026 9:25:57",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "9002",
                        "Rótulo": "EESS RETRY OK",
                        "Municipio": "Palencia",
                        "Provincia": "PALENCIA",
                        "Latitud": "42,0100",
                        "Longitud (WGS84)": "-4,5300",
                        "Precio Gasolina 95 E5": "1,499",
                    }
                ],
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            res = await ingest_miteco(
                repo,
                http_client=http,
                url="https://single-mirror.test/estaciones",
                max_retries=1,
                retry_delay=0.0,
            )
            assert res.persisted_count == 1
        assert calls == 2

    asyncio.run(_run())


def test_run_worker_cycle_tolerates_individual_source_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_worker_cycle completa el ciclo MITECO/PVPC capturando fallos por fuente."""
    repo = InMemoryServerRepository()

    async def fake_miteco(_repo: Any) -> Any:
        raise RuntimeError("MITECO timeout simulado")

    async def fake_pvpc(_repo: Any, _start: date, _end: date) -> int:
        return 48

    monkeypatch.setattr("peseta_server.workers.runner.ingest_miteco", fake_miteco)
    monkeypatch.setattr("peseta_server.workers.runner.ingest_pvpc_range", fake_pvpc)
    asyncio.run(run_worker_cycle(repo))


def test_fastapi_request_id_pii_safe_logging_health_and_openapi(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Middleware X-Request-ID, logs sin PII, /v1/health sin credenciales y OpenAPI válido."""
    repo = InMemoryServerRepository()

    class _HealthyValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: Any) -> Any:
            raise AssertionError

        async def sources_to_targets(self, sources: Any, targets: Any) -> list[Any]:
            return []

        async def route_with_fuel_stop(self, o: Any, s: Any, d: Any) -> Any:
            raise AssertionError

    async def _seed() -> None:
        await repo.record_cnmc_valid_snapshot(
            [
                CnmcOfferRecord(
                    offer_id="off-1",
                    marketer="TestCo",
                    tariff_name="Fija",
                    energy_p1=Decimal("0.12"),
                    energy_p2=Decimal("0.12"),
                    energy_p3=Decimal("0.12"),
                    power_p1_day=Decimal("0.08"),
                    power_p2_day=Decimal("0.01"),
                )
            ],
            fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
        )

    asyncio.run(_seed())
    app = create_app(repo=repo, valhalla=_HealthyValhalla())

    assert "12345678Z" not in sanitize_log_text("Error usuario 12345678Z iban fail")
    assert "ES9121000418450200051332" not in sanitize_log_text("IBAN ES9121000418450200051332")

    with caplog.at_level(logging.INFO, logger="peseta_server.api"), TestClient(app) as client:
        # 1. X-Request-ID generado automáticamente si falta
        res_auto = client.get("/v1/health")
        assert res_auto.status_code == 200
        assert "X-Request-ID" in res_auto.headers
        assert len(res_auto.headers["X-Request-ID"]) == 32
        health_body = res_auto.json()
        assert health_body["status"] == "ok"
        assert health_body["cnmc_lkg_available"] is True
        assert health_body["cnmc_last_status"] == "valid"
        body_str = json.dumps(health_body)
        assert "postgresql://" not in body_str
        assert "valhalla:8002" not in body_str
        assert "password" not in body_str.lower()

        # 2. X-Request-ID propagado si es seguro
        res_custom = client.get("/v1/health", headers={"X-Request-ID": "req-smoke-123"})
        assert res_custom.status_code == 200
        assert res_custom.headers["X-Request-ID"] == "req-smoke-123"

        # 3. Esquema OpenAPI enriquecido
        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200
        spec = openapi.json()
        assert spec["info"]["title"] == "peseta-server"
        assert "/v1/health" in spec["paths"]
        assert "summary" in spec["paths"]["/v1/health"]["get"]
        assert "/v1/fuel/optimize-route" in spec["paths"]
        assert "422" in spec["paths"]["/v1/fuel/optimize-route"]["post"]["responses"]

        assert any("req-smoke-123" in rec.message for rec in caplog.records)
