"""Tests de resiliencia CNMC LKG, DDL PostGIS y contratos FastAPI (TestClient)."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from peseta_core.fuel.models import GeoPoint
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import MitecoStationRecord, PvpcRow, load_schema_sql
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary
from peseta_server.workers.cnmc import ingest_cnmc_payload
from peseta_server.workers.miteco import MITECO_STATIONS_URLS, ingest_miteco

pytestmark = pytest.mark.unit


def _valid_cnmc_payload(count: int = 6, prefix: str = "OFF") -> dict[str, object]:
    return {
        "offers": [
            {
                "offer_id": f"{prefix}-{idx}",
                "marketer": f"Comercializadora {idx}",
                "tariff_name": f"Tarifa 2.0TD #{idx}",
                "mode": "three_periods",
                "energy_p1": f"0.1{6 + idx}0000",
                "energy_p2": f"0.1{2 + idx}0000",
                "energy_p3": f"0.0{8 + idx}0000",
                "power_p1_day": "0.085000",
                "power_p2_day": "0.015000",
            }
            for idx in range(count)
        ]
    }


class _FakeValhalla:
    async def health(self) -> bool:
        return True

    async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
        return ValhallaRouteSummary(
            distance_km=Decimal("355.0"),
            duration_min=Decimal("212.0"),
            linestring_wkt="LINESTRING(-3.703790 40.416775, -0.376288 39.469907)",
            coordinates=[(40.416775, -3.703790), (39.469907, -0.376288)],
        )

    async def sources_to_targets(
        self,
        sources: list[GeoPoint],
        targets: list[GeoPoint],
    ) -> list[ValhallaMatrixEntry]:
        return [
            ValhallaMatrixEntry(
                target_index=idx,
                distance_km=Decimal("175.0"),
                duration_min=Decimal("105.0"),
            )
            for idx in range(len(targets))
        ]

    async def route_with_fuel_stop(
        self,
        origin: GeoPoint,
        stop: GeoPoint,
        destination: GeoPoint,
    ) -> ValhallaRouteSummary:
        return ValhallaRouteSummary(
            distance_km=Decimal("355.6"),
            duration_min=Decimal("213.5"),
            linestring_wkt="LINESTRING(-3.703790 40.416775, -0.376288 39.469907)",
            coordinates=[(40.416775, -3.703790), (39.469907, -0.376288)],
        )


def test_schema_sql_contains_postgis_lkg_and_gist_index() -> None:
    """Verifica el DDL de PostgreSQL/PostGIS."""
    ddl = load_schema_sql()
    assert "CREATE EXTENSION IF NOT EXISTS postgis;" in ddl
    assert "uq_cnmc_single_lkg" in ddl
    assert "idx_fuel_stations_geog" in ddl
    assert "GEOGRAPHY(Point, 4326)" in ddl


def test_cnmc_lkg_resilience_and_fastapi_endpoints() -> None:
    """Payload corrupto CNMC registra 'rejected', conserva LKG previo y expone warnings."""
    repo = InMemoryServerRepository()
    now = datetime(2025, 2, 16, 12, 0, tzinfo=UTC)

    async def _seed() -> None:
        res_ok = await ingest_cnmc_payload(repo, _valid_cnmc_payload(6, "V1"), fetched_at=now)
        assert res_ok.status == "valid"
        assert res_ok.offer_count == 6

        # Inyectar payload corrupto / insuficiente
        res_bad = await ingest_cnmc_payload(repo, {"offers": []}, fetched_at=now)
        assert res_bad.status == "rejected"
        assert res_bad.lkg_preserved is True
        assert any("rechazada" in w for w in res_bad.warnings)

        res_partial = await ingest_cnmc_payload(
            repo,
            {"offers": [{"offer_id": "bad", "energy_p1": "-1"}]},
            min_valid_offers=5,
            fetched_at=now,
        )
        assert res_partial.status == "rejected"
        assert res_partial.lkg_preserved is True

        await repo.upsert_pvpc_rows(
            [
                PvpcRow(
                    ts_utc=datetime(2025, 2, 16, 10, 0, tzinfo=UTC),
                    geo_id=8741,
                    price_eur_kwh=Decimal("0.142000"),
                    period="P3",
                )
            ]
        )
        await repo.upsert_miteco_stations(
            [
                MitecoStationRecord(
                    station_id="A3-OK",
                    rotulo="PLENERGY MOTILLA",
                    municipality="Motilla",
                    province="Cuenca",
                    lat=39.94,
                    lon=-2.04,
                    latest_prices={"G95E5": "1.459"},
                    updated_at=now,
                )
            ],
            now.date(),
        )

    asyncio.run(_seed())

    app = create_app(repo=repo, valhalla=_FakeValhalla(), geocoder=GeocoderService(repo))
    with TestClient(app) as client:
        # 1. /v1/health debe avisar de que la última ingesta CNMC fue rejected
        health_resp = client.get("/v1/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        assert health_data["db_ok"] is True
        assert health_data["valhalla_ok"] is True
        assert any("rechazada" in w for w in health_data["warnings"])

        # 2. /v1/tariffs/cnmc sigue sirviendo las 6 ofertas LKG V1 con warnings
        cnmc_resp = client.get("/v1/tariffs/cnmc")
        assert cnmc_resp.status_code == 200
        cnmc_data = cnmc_resp.json()
        assert cnmc_data["is_lkg"] is True
        assert cnmc_data["offer_count"] == 6
        assert cnmc_data["offers"][0]["offer_id"] == "V1-0"
        assert cnmc_data["last_attempt_status"] == "rejected"
        assert any("rechazada" in w for w in cnmc_data["warnings"])

        # 3. /v1/pvpc
        pvpc_resp = client.get(
            "/v1/pvpc",
            params={"start_date": "2025-02-16", "end_date": "2025-02-16", "geo_id": 8741},
        )
        assert pvpc_resp.status_code == 200
        assert pvpc_resp.json()["count"] == 1

        # 4. /v1/geocode con coordenadas directas
        geo_resp = client.get("/v1/geocode", params={"q": "40.416775,-3.703790"})
        assert geo_resp.status_code == 200
        assert geo_resp.json()["source"] == "direct_coords"

        # 5. /v1/fuel/optimize-route (200 OK y 422 accionable en consent.google.com)
        fuel_resp = client.post(
            "/v1/fuel/optimize-route",
            json={
                "origin": "40.416775,-3.703790",
                "destination": "39.469907,-0.376288",
                "fuel_type": "G95E5",
                "liters_to_refuel": "40",
                "consumption_l_per_100km": "6.5",
                "corridor_radius_m": 20000,
            },
        )
        assert fuel_resp.status_code == 200
        fuel_data = fuel_resp.json()
        assert fuel_data["best_stop"]["station_id"] == "A3-OK"
        assert fuel_data["source"] == "postgis+valhalla"

        bad_url_resp = client.post(
            "/v1/fuel/optimize-route",
            json={"maps_url": "https://consent.google.com/m?continue=https://maps.google.com"},
        )
        assert bad_url_resp.status_code == 422
        assert "ruta reconocible" in bad_url_resp.json()["detail"]


def test_server_miteco_worker_failover_on_503() -> None:
    """El worker MITECO del servidor conmuta al espejo oficial si el primario devuelve 503."""
    repo = InMemoryServerRepository()
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "energia.serviciosmin.gob.es":
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            json={
                "Fecha": "17/12/2026 9:25:57",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "9001",
                        "Rótulo": "EESS FAILOVER",
                        "Municipio": "Madrid",
                        "Provincia": "MADRID",
                        "Dirección": "A-3 km 10",
                        "Horario": "L-D: 24H",
                        "Latitud": "40,3900",
                        "Longitud (WGS84)": "-3,6400",
                        "Precio Gasolina 95 E5": "1,479",
                    }
                ],
                "ResultadoConsulta": "OK",
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_http:
            res = await ingest_miteco(
                repo,
                http_client=async_http,
                urls=MITECO_STATIONS_URLS,
                min_stations=1,
            )
        assert res.persisted_count == 1
        assert res.fetched_at == datetime(2026, 12, 17, 8, 25, 57, tzinfo=UTC)
        assert any("failover" in w for w in res.warnings)
        assert hosts == [
            "energia.serviciosmin.gob.es",
            "sedeaplicaciones.minetur.gob.es",
        ]

    asyncio.run(_run())
