"""Regresión geoespacial de doble pasada (autovía), geocoder cacheado y MITECO."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from peseta_core.fuel.models import FuelRouteRequest
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import MitecoStationRecord
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import HttpValhallaClient, decode_polyline6
from peseta_server.workers.miteco import ingest_miteco, parse_miteco_payload

pytestmark = pytest.mark.unit


def _encode_polyline6(coords: Sequence[tuple[float, float]]) -> str:
    """Codifica pares (lat, lon) a polyline6 de Valhalla para mocks unitarios."""
    out: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        lat_i = round(lat * 1_000_000)
        lon_i = round(lon * 1_000_000)
        for delta in (lat_i - prev_lat, lon_i - prev_lon):
            val = ~(delta << 1) if delta < 0 else (delta << 1)
            while val >= 0x20:
                out.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            out.append(chr(val + 63))
        prev_lat, prev_lon = lat_i, lon_i
    return "".join(out)


def test_highway_separated_carriageways_two_pass_regression() -> None:
    """Penaliza gasolinera barata en sentido contrario en Pasada 2 con type='break'."""

    async def _run() -> None:
        now = datetime(2025, 2, 16, 10, 0, tzinfo=UTC)
        repo = InMemoryServerRepository()

        # 6 estaciones en el corredor A-3 Madrid -> Valencia para forzar filtrado Top 5 en Pasada 1
        stations = [
            MitecoStationRecord(
                station_id="OPP-CHEAP",
                rotulo="LOW COST SENTIDO CONTRARIO",
                municipality="Honrubia",
                province="Cuenca",
                lat=39.6120,
                lon=-2.2815,
                latest_prices={"G95E5": "1.429"},
                updated_at=now,
            ),
            MitecoStationRecord(
                station_id="SAME-BEST",
                rotulo="SENTIDO MARCHA OPTIMA",
                municipality="Motilla",
                province="Cuenca",
                lat=39.5612,
                lon=-1.9124,
                latest_prices={"G95E5": "1.449"},
                updated_at=now,
            ),
            MitecoStationRecord(
                station_id="MID-1",
                rotulo="TARANCON CENTRO",
                municipality="Tarancón",
                province="Cuenca",
                lat=40.0085,
                lon=-3.0052,
                latest_prices={"G95E5": "1.489"},
                updated_at=now,
            ),
            MitecoStationRecord(
                station_id="MID-2",
                rotulo="MINGLANILLA A-3",
                municipality="Minglanilla",
                province="Cuenca",
                lat=39.5350,
                lon=-1.5950,
                latest_prices={"G95E5": "1.509"},
                updated_at=now,
            ),
            MitecoStationRecord(
                station_id="MID-3",
                rotulo="REQUENA A-3",
                municipality="Requena",
                province="Valencia",
                lat=39.4872,
                lon=-1.1023,
                latest_prices={"G95E5": "1.519"},
                updated_at=now,
            ),
            MitecoStationRecord(
                station_id="EXPENSIVE-6",
                rotulo="AREA CARA",
                municipality="Villares",
                province="Cuenca",
                lat=39.8401,
                lon=-2.5019,
                latest_prices={"G95E5": "1.699"},
                updated_at=now,
            ),
        ]
        await repo.upsert_miteco_stations(stations, now.date())

        route_shape = _encode_polyline6(
            [
                (40.416775, -3.703790),
                (40.008500, -3.005200),
                (39.840100, -2.501900),
                (39.612000, -2.281500),
                (39.561200, -1.912400),
                (39.535000, -1.595000),
                (39.487200, -1.102300),
                (39.469907, -0.376288),
            ]
        )
        assert len(decode_polyline6(route_shape)) == 8

        matrix_calls = 0
        pass2_payloads: list[dict[str, object]] = []

        def valhalla_handler(request: httpx.Request) -> httpx.Response:
            nonlocal matrix_calls
            body = json.loads(request.content.decode("utf-8"))

            if request.url.path == "/sources_to_targets":
                matrix_calls += 1
                targets = body["targets"]
                cells = [
                    {
                        "from_index": 0,
                        "to_index": idx,
                        "distance": 150.0,
                        "time": 95.0 * 60,
                    }
                    for idx in range(len(targets))
                ]
                return httpx.Response(200, json={"sources_to_targets": [cells]})

            if request.url.path == "/route":
                locs = body["locations"]
                if len(locs) == 2:
                    return httpx.Response(
                        200,
                        json={
                            "trip": {
                                "summary": {"length": 355.0, "time": 210 * 60},
                                "legs": [{"shape": route_shape}],
                            }
                        },
                    )

                pass2_payloads.append(body)
                stop = locs[1]
                # Contrato crítico: type="break", preferred_side="same" y SIN heading rígido
                assert stop["type"] == "break"
                assert stop["preferred_side"] == "same"
                assert "heading" not in stop

                # OPP-CHEAP (lat 39.6120) sufre desvío de cambio de sentido en autovía (+14.0 km)
                if abs(float(stop["lat"]) - 39.6120) < 0.001:
                    length, time_s = 369.0, 222 * 60
                # SAME-BEST (lat 39.5612) solo se desvía 0.5 km
                elif abs(float(stop["lat"]) - 39.5612) < 0.001:
                    length, time_s = 355.5, 211 * 60
                else:
                    length, time_s = 357.0, 213 * 60

                return httpx.Response(
                    200,
                    json={
                        "trip": {
                            "summary": {"length": length, "time": time_s},
                            "legs": [{"shape": route_shape}],
                        }
                    },
                )

            return httpx.Response(404)

        valhalla = HttpValhallaClient(
            "http://valhalla.local",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(valhalla_handler)),
        )
        geocoder = GeocoderService(repo)
        orchestrator = FuelRouteOrchestrator(repo=repo, valhalla=valhalla, geocoder=geocoder)

        result = await orchestrator.optimize(
            FuelRouteRequest(
                origin="40.416775,-3.703790",
                destination="39.469907,-0.376288",
                fuel_type="G95E5",
                liters_to_refuel=Decimal("45"),
                consumption_l_per_100km=Decimal("6.5"),
                corridor_radius_m=4000,
            )
        )

        assert matrix_calls == 1
        assert len(pass2_payloads) == 5
        assert result.candidate_count == 5
        assert result.best_stop is not None
        assert result.best_stop.station_id == "SAME-BEST"
        ids = [s.station_id for s in result.stops]
        assert "OPP-CHEAP" in ids
        assert ids.index("SAME-BEST") < ids.index("OPP-CHEAP")
        assert "EXPENSIVE-6" not in ids  # Filtrada por Pasada 1 (Top 5)

    asyncio.run(_run())


def test_geocoder_cache_and_miteco_parser() -> None:
    """El geocodificador cachea en geocode_cache (0 HTTP en hit) y MITECO parsea comas."""

    async def _run() -> None:
        repo = InMemoryServerRepository()
        photon_calls = 0

        def photon_handler(request: httpx.Request) -> httpx.Response:
            nonlocal photon_calls
            photon_calls += 1
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-3.70379, 40.416775]},
                            "properties": {"name": "Madrid", "country": "España"},
                        }
                    ]
                },
            )

        geocoder = GeocoderService(
            repo,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(photon_handler)),
        )
        first = await geocoder.geocode("Madrid")
        second = await geocoder.geocode("  madrid  ")
        assert first.cached is False
        assert second.cached is True
        assert photon_calls == 1

        # Test MITECO parser + worker con 1 fila válida y 1 corrupta
        miteco_payload = {
            "Fecha": "16/12/2026 12:00:00",
            "ListaEESSPrecio": [
                {
                    "IDEESS": "1001",
                    "Rótulo": "REPSOL A-3",
                    "Municipio": "Madrid",
                    "Provincia": "MADRID",
                    "Dirección": "KM 12",
                    "Horario": "L-D: 24H",
                    "Latitud": "40,391000",
                    "Longitud (WGS84)": "-3,612000",
                    "Precio Gasolina 95 E5": "1,549",
                    "Precio Gasoleo A": "1,469",
                },
                {
                    "IDEESS": "BAD",
                    "Latitud": "",
                    "Longitud (WGS84)": "-3,5",
                    "Precio Gasolina 95 E5": "1,500",
                },
            ],
        }
        parsed, skipped, warnings = parse_miteco_payload(miteco_payload)
        assert len(parsed) == 1
        assert skipped == 1
        assert parsed[0].latest_prices == {"G95E5": "1.549", "GOA": "1.469"}
        assert warnings

        mock_miteco_http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=miteco_payload))
        )
        ingest_res = await ingest_miteco(repo, http_client=mock_miteco_http, min_stations=1)
        assert ingest_res.persisted_count == 1
        assert ingest_res.skipped_count == 1

    asyncio.run(_run())


def test_photon_sends_user_agent_omits_lang_es_and_prefers_spain() -> None:
    """Regresión live: Photon rechaza UA por defecto/lang=es y filtra homónimos fuera de ES."""

    async def _run() -> None:
        repo = InMemoryServerRepository()

        def handler(request: httpx.Request) -> httpx.Response:
            assert "peseta-server" in request.headers.get("user-agent", "")
            assert request.url.params.get("lang") is None
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-90.3111, 14.6836]},
                            "properties": {
                                "name": "Palencia",
                                "country": "Guatemala",
                                "countrycode": "GT",
                            },
                        },
                        {
                            "geometry": {"coordinates": [-4.5443, 41.9952]},
                            "properties": {
                                "name": "Palencia",
                                "state": "Castilla y León",
                                "country": "España",
                                "countrycode": "ES",
                            },
                        },
                    ]
                },
            )

        geocoder = GeocoderService(
            repo,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        res = await geocoder.geocode("Palencia")
        assert abs(res.point.lat - 41.9952) < 1e-4
        assert abs(res.point.lon - (-4.5443)) < 1e-4
        assert "España" in res.display_name

        # Prioriza ciudad española ("city") frente a homónimos o centroides provinciales.
        def city_handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params.get("bbox") == "-18.5,27.5,4.5,43.8"
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-68.0004, 10.1700]},
                            "properties": {
                                "name": "Valencia",
                                "type": "city",
                                "osm_value": "city",
                                "country": "Venezuela",
                                "countrycode": "VE",
                            },
                        },
                        {
                            "geometry": {"coordinates": [-0.7973, 39.3342]},
                            "properties": {
                                "name": "València / Valencia",
                                "type": "county",
                                "osm_value": "province",
                                "country": "España",
                                "countrycode": "ES",
                            },
                        },
                        {
                            "geometry": {"coordinates": [-0.3763, 39.4697]},
                            "properties": {
                                "name": "València",
                                "type": "city",
                                "osm_value": "city",
                                "country": "España",
                                "countrycode": "ES",
                            },
                        },
                    ]
                },
            )

        geo_city = GeocoderService(
            repo,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(city_handler)),
        )
        valencia = await geo_city.geocode("Valencia")
        assert abs(valencia.point.lat - 39.4697) < 1e-4
        assert abs(valencia.point.lon - (-0.3763)) < 1e-4

    asyncio.run(_run())
