"""Tests unitarios de regresión Hard Eval I: CNMC live quirks, geocoder fallback y SSRF."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import httpx
import pytest

from peseta_core.fuel_errors import MapUrlParseError
from peseta_core.maps_url import parse_maps_route_url, validate_maps_url_security
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.workers.cnmc import (
    parse_cnmc_public_electricity_offers,
    parse_cnmc_public_gas_offers,
)

pytestmark = pytest.mark.unit


def _make_elec_period(
    *,
    p1: float,
    p2: float,
    e1: float,
    e2: float,
    e3: float,
    fecha_hasta: str | None = None,
) -> dict[str, object]:
    return {
        "fechaHasta": fecha_hasta,
        "preciofijo": 0.750941,
        "franjasElectricidad": [
            {"refParams": "1HORAPUNTA", "precio": {"potencia": p1}},
            {"refParams": "2HORAVALLE", "precio": {"potencia": p2}},
            {"refParams": "3HORAPUNTA", "precio": {"energia": e1}},
            {"refParams": "4HORALLANO", "precio": {"energia": e2}},
            {"refParams": "5HORAVALLE", "precio": {"energia": e3}},
        ],
    }


def test_cnmc_electricity_skips_expired_period_and_clones_and_flags_conditions() -> None:
    raw = [
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "nombreOferta": "clon Plan Estrella Dúo",
            "nombreMarca": "Demo",
            "electricidad": {"tipoPlanElectricidad": "Fijo", "potenciaContratadaMaxima": 15},
            "periodos": [_make_elec_period(p1=30, p2=10, e1=0.14, e2=0.14, e3=0.14)],
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "nombreOferta": "TARIFA HOGAR TEST",
            "nombreMarca": "DemoLuz",
            "serviciosObligatorios": True,
            "territorio": "07***",
            "electricidad": {
                "tipoPlanElectricidad": "Fijo",
                "potenciaContratadaMaxima": 15,
                "energiaVerde": True,
            },
            "periodos": [
                _make_elec_period(
                    p1=99.0,
                    p2=99.0,
                    e1=0.99,
                    e2=0.99,
                    e3=0.99,
                    fecha_hasta="2023-06-06T22:00:00.000+00:00",
                ),
                _make_elec_period(
                    p1=36.5,
                    p2=18.25,
                    e1=0.15,
                    e2=0.12,
                    e3=0.09,
                    fecha_hasta=None,
                ),
            ],
        },
    ]

    parsed = parse_cnmc_public_electricity_offers(raw, reference_date=date(2026, 12, 20))
    assert len(parsed) == 1
    offer = parsed[0]
    assert offer.tariff_name == "TARIFA HOGAR TEST"
    assert offer.energy_p1 == Decimal("0.150000")
    assert offer.power_p1_day == Decimal("0.100000")
    assert offer.conditions_json["servicios_obligatorios"] is True
    assert offer.conditions_json["territorio"] == "07***"
    assert "servicios obligatorios" in str(offer.conditions_json["notes"]).lower()
    assert "territorial" in str(offer.conditions_json["notes"]).lower()


def test_cnmc_gas_includes_daily_management_surcharge_and_flags() -> None:
    raw = [
        {
            "tipoOferta": "Gas",
            "estado": "activa",
            "nombreOferta": "Gas a precio de coste RL1",
            "nombreMarca": "DemoGas",
            "serviciosObligatorios": True,
            "territorio": "28***",
            "descripcion": (
                "Tarifa RL.1: Menos de 5.000kWh anuales.\n"
                "Término fijo: 5,167 €/mes\n"
                "Consumo de gas: 0,072465 €/kWh\n"
                "Gestión de compra DemoGas: 0,15€/día"
            ),
            "gas": {"tipoPlanGas": "Indexado", "consumoGasMinimo": 0, "consumoGasMaximo": 5000},
        }
    ]
    parsed = parse_cnmc_public_gas_offers(raw, [], reference_date=date(2026, 12, 20))
    free = [o for o in parsed if o.tariff_type == "FREE_MARKET"]
    assert len(free) == 1
    offer = free[0]
    # 5.167 + 0.15 * 30.4375 = 9.732625 €/mes
    assert offer.fixed_eur_month == Decimal("9.732625")
    assert "gestión de compra" in str(offer.conditions_json["notes"]).lower()
    assert offer.conditions_json["servicios_obligatorios"] is True
    assert "territorial" in str(offer.conditions_json["notes"]).lower()


def test_geocoder_uses_nominatim_fallback_even_with_shared_http_client() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.host, request.url.params.get("countrycodes", "")))
        if "photon.komoot.io" in request.url.host:
            return httpx.Response(503, text="Service Temporarily Unavailable")
        cc = request.url.params.get("countrycodes", "")
        if cc == "es":
            return httpx.Response(200, json=[])
        return httpx.Response(
            200,
            json=[{"lat": "38.7223", "lon": "-9.1393", "display_name": "Lisboa, Portugal"}],
        )

    async def _run() -> None:
        repo = InMemoryServerRepository()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as shared:
            geo = GeocoderService(repo, http_client=shared, retry_delay=0.0, max_retries=0)
            res = await geo.geocode("Lisboa")
            assert res.provider == "nominatim"
            assert abs(res.point.lat - 38.7223) < 0.001

    asyncio.run(_run())
    assert calls[0][0] == "photon.komoot.io"
    assert ("nominatim.openstreetmap.org", "es") in calls
    assert ("nominatim.openstreetmap.org", "es,pt,ad,fr") in calls


@pytest.mark.parametrize(
    "evil_url",
    [
        "https://2130706433/maps/dir/A/B",
        "https://0x7f000001/maps/dir/A/B",
        "https://0177.0.0.1/maps/dir/A/B",
        "https://127.1/maps/dir/A/B",
        "https://[::1]/maps/dir/A/B",
        "https://[::ffff:127.0.0.1]/maps/dir/A/B",
        "https://169.254.169.254/latest/meta-data",
    ],
)
def test_maps_url_obfuscated_ips_hit_explicit_anti_ssrf_error(evil_url: str) -> None:
    with pytest.raises(MapUrlParseError, match="anti-SSRF"):
        validate_maps_url_security(evil_url)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://maps.google.com@127.0.0.1/maps/dir/A/B",
        r"https://maps.google.com\@evil.com/maps/dir/A/B",
        "http://maps.google.com/maps/dir/Palencia/Madrid",
        "file:///etc/passwd",
        "https://maps.google.com.evil.com/maps/dir/A/B",
        "https://maps.google.com:8443/maps/dir/A/B",
        "https://www.google.com/maps/dir/A/B?" + ("x=" + "a" * 100000),
    ],
)
def test_maps_url_adversarial_vectors_are_blocked(bad_url: str) -> None:
    with pytest.raises(MapUrlParseError):
        parse_maps_route_url(bad_url)


def test_orchestrator_handles_long_route_above_valhalla_400km_matrix_limit() -> None:
    from datetime import UTC, datetime

    from peseta_core.fuel.models import FuelRouteRequest, GeoPoint
    from peseta_server.db.repository import CorridorStation
    from peseta_server.routing.optimizer import FuelRouteOrchestrator
    from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary

    class _LongRouteRepo(InMemoryServerRepository):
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
                        station_id="far-1",
                        rotulo="LOWCOST SUR",
                        municipality="Almería",
                        province="ALMERÍA",
                        address="A-7 km 440",
                        schedule="L-D: 24H",
                        lat=36.84,
                        lon=-2.46,
                        price_eur_l=Decimal("1.429"),
                        route_progress=Decimal("0.90"),
                        distance_from_origin_km=Decimal("980.00"),
                    ),
                    CorridorStation(
                        station_id="near-1",
                        rotulo="ESTACION NORTE",
                        municipality="Lugo",
                        province="LUGO",
                        address="A-6 km 500",
                        schedule="L-D: 24H",
                        lat=43.01,
                        lon=-7.55,
                        price_eur_l=Decimal("1.499"),
                        route_progress=Decimal("0.10"),
                        distance_from_origin_km=Decimal("95.00"),
                    ),
                ],
                Decimal("1.559"),
                datetime(2026, 12, 20, tzinfo=UTC),
            )

    class _LongRouteValhalla:
        def __init__(self) -> None:
            self.matrix_target_count: list[int] = []

        async def health(self) -> bool:
            return True

        async def base_route(self, points: object) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("1080.00"),
                duration_min=Decimal("620.0"),
                linestring_wkt="LINESTRING(-8.41 43.36, -2.46 36.83)",
                coordinates=[(43.36, -8.41), (36.83, -2.46)],
            )

        async def sources_to_targets(
            self,
            sources: list[GeoPoint],
            targets: list[GeoPoint],
        ) -> list[ValhallaMatrixEntry]:
            self.matrix_target_count.append(len(targets))
            return [
                ValhallaMatrixEntry(
                    target_index=0, distance_km=Decimal("97.00"), duration_min=Decimal("62.0")
                )
            ]

        async def route_with_fuel_stop(
            self,
            origin: GeoPoint,
            stop: GeoPoint,
            destination: GeoPoint,
        ) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("1082.00"),
                duration_min=Decimal("623.0"),
                linestring_wkt="LINESTRING(-8.41 43.36, -2.46 36.83)",
                coordinates=[(43.36, -8.41), (36.83, -2.46)],
            )

    async def _run() -> None:
        valhalla = _LongRouteValhalla()
        repo = _LongRouteRepo()
        orch = FuelRouteOrchestrator(
            repo=repo,
            valhalla=valhalla,
            geocoder=GeocoderService(repo),
        )
        res = await orch.optimize(
            FuelRouteRequest(
                origin="43.3623,-8.4115",
                destination="36.8340,-2.4637",
                fuel_type="G95E5",
                liters_to_refuel=Decimal("45"),
            )
        )
        assert valhalla.matrix_target_count == [1]  # solo la estación <= 350 km
        assert res.best_stop is not None
        assert res.best_stop.station_id == "far-1"
        assert any("350 km" in w for w in res.warnings)

    asyncio.run(_run())
