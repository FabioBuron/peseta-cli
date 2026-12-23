"""Tests unitarios de EV routing (core, catálogo CPO, REVE/Overpass, CLI, perfil y MCP)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.ev_chargers import (
    EvChargersClient,
    parse_overpass_payload,
    parse_reve_locations_payload,
)
from peseta_cli.mcp.server import (
    create_mcp_server,
    save_user_profile,
)
from peseta_cli.mcp.server import (
    optimize_ev_route as mcp_optimize_ev_route,
)
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.profile import configure_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import load_ev_cpo_catalog, load_ev_cpo_operators
from peseta_core.ev import (
    DC_CURVE_FACTOR_0_TO_60,
    DC_CURVE_FACTOR_TO_80,
    EvChargerCandidate,
    EvRouteError,
    EvRouteOptimizationResult,
    EvRouteRequest,
    compute_dc_charging_metrics,
    optimize_ev_route,
)
from peseta_core.fuel import APPLE_MAPS_MULTISTOP_WARNING, GeoPoint
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit
runner = CliRunner()


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    """Codifica pares (lat, lon) en polilínea6 de Valhalla para tests deterministas."""
    out: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        ilat = round(lat * 1_000_000)
        ilon = round(lon * 1_000_000)
        for val in (ilat - prev_lat, ilon - prev_lon):
            v = ~(val << 1) if val < 0 else (val << 1)
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(out)


def _sample_reve_payload() -> dict[str, object]:
    return {
        "data": [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "status": "AVAILABLE",
                "name": "Tesla Supercharger Atalaya",
                "address": "Autovía A-3 km 175",
                "city": "Atalaya del Cañavate",
                "state": "Cuenca",
                "owner": {"name": "Tesla Spain SLU"},
                "coordinates": {"latitude": "39.5208", "longitude": "-2.2535"},
                "evses": [
                    {
                        "evse_id": "ES*TES*E001",
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 250000,
                                "tariffs": [
                                    {
                                        "human": ["0.53 EUR/kWh"],
                                        "tariff": {
                                            "currency": "EUR",
                                            "elements": [
                                                {
                                                    "price_components": [
                                                        {
                                                            "type": "ENERGY",
                                                            "price": 0.53,
                                                            "vat": 21.0,
                                                        }
                                                    ],
                                                    "restrictions": None,
                                                }
                                            ],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "status": "AVAILABLE",
                "name": "Endesa X Way Motilla",
                "address": "Autovía A-3 km 206",
                "city": "Motilla del Palancar",
                "state": "Cuenca",
                "owner": {"name": "ENDESA X WAY, S.L."},
                "coordinates": {"latitude": "39.5612", "longitude": "-1.9124"},
                "evses": [
                    {
                        "evse_id": "ES*END*E001",
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 150000,
                                "tariffs": [],
                            }
                        ],
                    }
                ],
            },
            {
                "id": "33333333-3333-3333-3333-333333333333",
                "status": "AVAILABLE",
                "name": "Lento AC 22 kW ignorado",
                "owner": {"name": "Iberdrola"},
                "coordinates": {"latitude": "39.6000", "longitude": "-2.1000"},
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {"standard": "IEC_62196_T2", "max_electric_power": 22000, "tariffs": []}
                        ],
                    }
                ],
            },
        ],
        "pagination": {"page": 1, "per_page": 25, "next": None, "total_count": 3},
    }


def _sample_overpass_payload() -> dict[str, object]:
    return {
        "elements": [
            {
                "type": "node",
                "id": 9001,
                "lat": 39.6120,
                "lon": -2.2815,
                "tags": {
                    "amenity": "charging_station",
                    "name": "Zunder Honrubia",
                    "operator": "Zunder",
                    "socket:type2_combo": "4",
                    "socket:type2_combo:output": "180 kW",
                    "addr:city": "Honrubia",
                },
            },
            {
                "type": "way",
                "id": 9002,
                "center": {"lat": 39.5670, "lon": -1.2055},
                "tags": {
                    "amenity": "charging_station",
                    "operator": "Wenea",
                    "socket:type2_combo": "2",
                    "socket:type2_combo:output": "50 kW",
                    "addr:city": "Utiel",
                },
            },
            {
                "type": "node",
                "id": 9003,
                "lat": 39.55,
                "lon": -1.5,
                "tags": {
                    "amenity": "charging_station",
                    "operator": "SlowNet",
                    "socket:type2_combo": "1",
                    "socket:type2_combo:output": "22 kW",
                },
            },
        ]
    }


def test_ev_cpo_catalog_schema_all_8_operators_and_matching() -> None:
    """Valida el catálogo CPO curado, sus 8 operadores + genérico, tramos de potencia y alias."""
    catalog = load_ev_cpo_catalog()
    operators = load_ev_cpo_operators()
    cpo_ids = {op.cpo_id for op in operators}
    expected = {
        "tesla",
        "zunder",
        "ionity",
        "iberdrola",
        "endesa_x_way",
        "wenea",
        "repsol",
        "edp",
        "generic_es",
    }
    assert expected.issubset(cpo_ids)
    assert len(operators) >= 9

    for op in operators:
        assert op.price_source == "cpo_curated"
        assert op.price_50kw_eur_kwh > Decimal("0")
        assert op.price_150kw_plus_eur_kwh > Decimal("0")
        assert op.verified_at.isoformat() == "2026-12-23"
        assert op.source_url.startswith("https://")

    # Matching por alias y diferenciación 50 kW vs >=150 kW
    op_rep_50, p_rep_50 = catalog.match_operator("REPSOL SOLUCIONES ENERGÉTICAS SA", Decimal("50"))
    op_rep_150, p_rep_150 = catalog.match_operator("Repsol Waylet", Decimal("150"))
    assert op_rep_50.cpo_id == "repsol"
    assert op_rep_150.cpo_id == "repsol"
    assert p_rep_50 < p_rep_150

    op_ib, p_ib = catalog.match_operator("Iberdrola | bp pulse", Decimal("180"))
    assert op_ib.cpo_id == "iberdrola"
    assert p_ib == op_ib.price_150kw_plus_eur_kwh

    op_tesla, _ = catalog.match_operator("Tesla Spain SLU", Decimal("250"))
    assert op_tesla.cpo_id == "tesla"

    op_unk, p_unk = catalog.match_operator("Operador Inventado XYZ", Decimal("150"))
    assert op_unk.cpo_id == "generic_es"
    assert p_unk == op_unk.price_150kw_plus_eur_kwh


def test_dc_charging_curve_factor_math_under_and_over_80_pct() -> None:
    """Verifica la curva DC en 4 tramos: 0-60% (0.85), 60-80% (0.60), 80-95% (0.30), 95-100%."""
    # 150 kW coche / 250 kW cargador, 20% -> 70% en 60 kWh:
    # 24 kWh @ 127.5 kW (0.188235 h) + 6 kWh @ 90.0 kW (0.066667 h) = 15.3 min, 117.7 kW, 0.78
    kwh, mins, eff_kw, factor = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("20"),
        target_soc_pct=Decimal("70"),
        charger_power_kw=Decimal("250"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh == Decimal("30.00")
    assert eff_kw == Decimal("117.7")
    assert factor == Decimal("0.78")
    assert mins == Decimal("15.3")

    # Tramo 15% -> 90% en 60 kWh:
    # 27 kWh @ 127.5 kW + 12 kWh @ 90.0 kW + 6 kWh @ 45.0 kW = 28.7 min, 94.1 kW, 0.63
    kwh_hi, mins_hi, eff_hi, factor_hi = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("15"),
        target_soc_pct=Decimal("90"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh_hi == Decimal("45.00")
    assert mins_hi == Decimal("28.7")
    assert eff_hi == Decimal("94.1")
    assert factor_hi == Decimal("0.63")

    # target <= arrival devuelve 0 kWh y 0.0 min
    z_kwh, z_min, z_eff, z_factor = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("50"),
        target_soc_pct=Decimal("50"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("150"),
    )
    assert z_kwh == Decimal("0.00")
    assert z_min == Decimal("0.0")
    assert z_eff == Decimal("127.5")
    assert z_factor == DC_CURVE_FACTOR_0_TO_60


def test_ev_optimizer_zero_stop_needed_no_error() -> None:
    """Trayecto corto donde sobra batería devuelve stops_required=0 sin error y con comparativa."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=40.9429, lon=-4.1088, label="Segovia")

    res = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("92.0"),
        base_duration_min=Decimal("65.0"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        candidates=[],
    )
    assert res.stops_required == 0
    assert res.best_stop is None
    assert res.stops == []
    assert res.arrival_soc_without_stop_pct > Decimal("50")
    assert res.total_trip_duration_min == Decimal("65.0")
    assert res.combustion_comparison.ev_fast_charge_kwh == Decimal("0.00")
    assert res.combustion_comparison.ev_total_trip_cost_eur < (
        res.combustion_comparison.combustion_total_trip_cost_eur
    )
    assert res.combustion_comparison.ev_savings_eur > Decimal("0")
    assert_no_pii(res.model_dump_json(), context="test 0-stop")


def test_ev_optimizer_one_stop_ranking_taper_time_value_and_combustion() -> None:
    """Evalúa 1 parada, filtrado de inalcanzables, valor del tiempo y comparativa combustión."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia")
    cands = [
        EvChargerCandidate(
            charger_id="FAST-TESLA",
            name="Tesla Atalaya",
            operator="Tesla Spain SLU",
            municipality="Atalaya",
            province="Cuenca",
            lat=39.5208,
            lon=-2.2535,
            max_power_kw=Decimal("250"),
            price_eur_kwh=Decimal("0.53"),
            price_source="reve_live",
            route_progress=Decimal("0.49"),
            distance_from_origin_km=Decimal("174.0"),
            extra_km=Decimal("0.80"),
            extra_min=Decimal("2.5"),
        ),
        EvChargerCandidate(
            charger_id="SLOW-CHEAP",
            name="Wenea 50 kW pueblo",
            operator="Wenea",
            municipality="Utiel",
            province="Valencia",
            lat=39.5670,
            lon=-1.2055,
            max_power_kw=Decimal("50"),
            price_eur_kwh=Decimal("0.49"),
            price_source="cpo_curated",
            route_progress=Decimal("0.52"),
            distance_from_origin_km=Decimal("185.0"),
            extra_km=Decimal("2.00"),
            extra_min=Decimal("4.0"),
        ),
        EvChargerCandidate(
            charger_id="TOO-FAR",
            name="Fuera de alcance",
            operator="IONITY",
            lat=39.48,
            lon=-0.80,
            max_power_kw=Decimal("350"),
            price_eur_kwh=Decimal("0.30"),
            price_source="cpo_curated",
            route_progress=Decimal("0.92"),
            distance_from_origin_km=Decimal("325.0"),
            extra_km=Decimal("0.50"),
            extra_min=Decimal("1.0"),
        ),
    ]

    # Sin valor de tiempo, el más barato por kWh (49 cts) puede competir con 53 cts
    res_cost = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("355.0"),
        base_duration_min=Decimal("212.0"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("0.00"),
        candidates=cands,
    )
    assert res_cost.stops_required == 1
    assert len(res_cost.stops) == 2
    assert all(s.charger_id != "TOO-FAR" for s in res_cost.stops)
    assert APPLE_MAPS_MULTISTOP_WARNING in res_cost.warnings
    assert res_cost.best_stop is not None
    assert res_cost.best_stop.total_stop_min == (
        res_cost.best_stop.charging_min + res_cost.best_stop.extra_min
    )
    assert res_cost.best_stop.net_cost_eur == (
        res_cost.best_stop.charge_cost_eur
        + res_cost.best_stop.detour_energy_cost_eur
        + res_cost.best_stop.time_penalty_eur
    )
    assert "waypoints=" in res_cost.best_stop.google_maps_url
    assert "+to:" in res_cost.best_stop.apple_maps_url

    # Con valor del tiempo alto (25 EUR/h), el cargador 250 kW gana claramente al de 50 kW
    res_time = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("355.0"),
        base_duration_min=Decimal("212.0"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("25.00"),
        candidates=cands,
    )
    assert res_time.best_stop is not None
    assert res_time.best_stop.charger_id == "FAST-TESLA"
    assert res_time.best_stop.time_penalty_eur > Decimal("0")
    assert res_time.combustion_comparison.ev_total_trip_cost_eur > Decimal("0")

    # Caso que obliga a cargar por encima del 80% (hasta ~88%) para alcanzar el destino
    res_taper = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("410.0"),
        base_duration_min=Decimal("245.0"),
        bateria_kwh=Decimal("55"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        candidates=[
            EvChargerCandidate(
                charger_id="MID-TAPER",
                name="Cargador km 180",
                operator="Iberdrola",
                lat=39.52,
                lon=-2.25,
                max_power_kw=Decimal("150"),
                price_eur_kwh=Decimal("0.60"),
                price_source="cpo_curated",
                route_progress=Decimal("0.44"),
                distance_from_origin_km=Decimal("180.0"),
                extra_km=Decimal("0.50"),
                extra_min=Decimal("2.0"),
            )
        ],
    )
    assert res_taper.best_stop is not None
    assert res_taper.best_stop.target_soc_pct > Decimal("80")
    assert res_taper.best_stop.curve_factor < DC_CURVE_FACTOR_TO_80
    assert any("80%" in w for w in res_taper.warnings)


def test_ev_optimizer_impossible_battery_and_invalid_inputs() -> None:
    """20 kWh en 700 km o sin cargador alcanzable lanza EvRouteError estructurado con hint."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=43.3623, lon=-8.4115, label="A Coruña")

    with pytest.raises(EvRouteError) as exc_info:
        optimize_ev_route(
            origin=origin,
            destination=dest,
            base_distance_km=Decimal("700.0"),
            base_duration_min=Decimal("390.0"),
            bateria_kwh=Decimal("20"),
            consumo_ev_kwh_100km=Decimal("17.0"),
            potencia_max_dc_kw=Decimal("50"),
            soc_inicial_pct=Decimal("80"),
            margen_llegada_pct=Decimal("15"),
            candidates=[],
        )
    assert exc_info.value.code == "INSUFFICIENT_BATTERY"
    assert "700.0 km" in str(exc_info.value)
    assert exc_info.value.hint

    # Ningún cargador alcanzable (candidato a 350 km con batería que solo llega a 240 km)
    with pytest.raises(EvRouteError) as exc_no_chg:
        optimize_ev_route(
            origin=origin,
            destination=dest,
            base_distance_km=Decimal("350.0"),
            base_duration_min=Decimal("210.0"),
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("17.0"),
            potencia_max_dc_kw=Decimal("150"),
            candidates=[
                EvChargerCandidate(
                    charger_id="UNREACHABLE",
                    name="Demasiado lejos",
                    operator="Zunder",
                    lat=39.5,
                    lon=-1.0,
                    max_power_kw=Decimal("150"),
                    price_eur_kwh=Decimal("0.70"),
                    route_progress=Decimal("0.95"),
                    distance_from_origin_km=Decimal("330.0"),
                    extra_km=Decimal("0.5"),
                    extra_min=Decimal("1.0"),
                )
            ],
        )
    assert exc_no_chg.value.code == "NO_REACHABLE_CHARGER"

    # Parámetros inválidos
    with pytest.raises(EvRouteError) as exc_inv:
        optimize_ev_route(
            origin=origin,
            destination=dest,
            base_distance_km=Decimal("0"),
            base_duration_min=Decimal("10"),
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("17"),
            potencia_max_dc_kw=Decimal("150"),
            candidates=[],
        )
    assert exc_inv.value.code == "INVALID_EV_PARAMS"

    with pytest.raises(ValueError, match="origin"):
        EvRouteRequest(
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("17"),
            potencia_max_dc_kw=Decimal("150"),
        )


def test_ev_chargers_client_reve_overpass_cache_stale_and_offline(tmp_path: Path) -> None:
    """Prueba REVE primario, caché SQLite 24h, fallback Overpass, caché stale y modo offline."""
    db = LocalDatabase(tmp_path / "ev_client.db")
    polyline = [(40.4168, -3.7038), (39.5208, -2.2535), (39.4699, -0.3763)]
    t0 = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)

    # 1) Parseadores directos
    parsed_reve = parse_reve_locations_payload(_sample_reve_payload())
    assert len(parsed_reve) == 2
    by_id = {c.name: c for c in parsed_reve}
    assert by_id["Tesla Supercharger Atalaya"].price_source == "reve_live"
    assert by_id["Tesla Supercharger Atalaya"].price_eur_kwh == Decimal("0.53")
    assert by_id["Endesa X Way Motilla"].price_source == "cpo_curated"
    assert by_id["Endesa X Way Motilla"].price_eur_kwh == Decimal("0.57")

    parsed_osm = parse_overpass_payload(_sample_overpass_payload())
    assert len(parsed_osm) == 2
    assert all(c.price_source == "cpo_curated" for c in parsed_osm)

    # 2) REVE live -> guarda en cache_ev_chargers
    calls: list[str] = []

    def reve_ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert "peseta-cli/" in request.headers.get("User-Agent", "")
        return httpx.Response(200, json=_sample_reve_payload())

    with httpx.Client(transport=httpx.MockTransport(reve_ok_handler)) as hc:
        client = EvChargersClient(db=db, http_client=hc)
        res1 = client.fetch_chargers_for_corridor(polyline, now_utc=t0)
    assert res1.source == "reve_live"
    assert res1.degraded_mode is False
    assert len(res1.chargers) == 2
    assert len(calls) >= 1

    # 3) Hit de caché fresca (< 24h): cero llamadas HTTP
    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("No debería haber llamado a la red con caché vigente")

    with httpx.Client(transport=httpx.MockTransport(fail_handler)) as hc:
        client = EvChargersClient(db=db, http_client=hc)
        res2 = client.fetch_chargers_for_corridor(polyline, now_utc=t0 + timedelta(hours=3))
    assert res2.source == "reve_live:cache"
    assert res2.degraded_mode is False
    assert len(res2.chargers) == 2

    # 4) Caché caducada (>24h) + REVE falla -> fallback Overpass
    def reve_fail_overpass_ok(request: httpx.Request) -> httpx.Response:
        if "mapareve.es" in str(request.url):
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json=_sample_overpass_payload())

    with httpx.Client(transport=httpx.MockTransport(reve_fail_overpass_ok)) as hc:
        client = EvChargersClient(db=db, http_client=hc)
        res3 = client.fetch_chargers_for_corridor(polyline, now_utc=t0 + timedelta(hours=30))
    assert res3.source == "overpass_live"
    assert res3.degraded_mode is True
    assert len(res3.chargers) == 2
    assert any("Overpass" in w for w in res3.warnings)

    # 5) Ambos REVE y Overpass fallan -> devuelve stale cache degradada
    def all_fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    with httpx.Client(transport=httpx.MockTransport(all_fail)) as hc:
        client = EvChargersClient(db=db, http_client=hc)
        res4 = client.fetch_chargers_for_corridor(polyline, now_utc=t0 + timedelta(hours=72))
    assert res4.source.endswith(":stale_cache")
    assert res4.degraded_mode is True
    assert len(res4.chargers) == 2

    # 6) Modo offline con caché stale vs sin caché
    client_off = EvChargersClient(db=db)
    res5 = client_off.fetch_chargers_for_corridor(
        polyline, offline=True, now_utc=t0 + timedelta(hours=72)
    )
    assert res5.source.endswith(":stale_cache")
    assert res5.degraded_mode is True

    empty_db = LocalDatabase(tmp_path / "empty.db")
    with pytest.raises(EvRouteError) as exc_off:
        EvChargersClient(db=empty_db).fetch_chargers_for_corridor(polyline, offline=True)
    assert exc_off.value.code == "OFFLINE_NO_CACHE"


def test_ev_service_valhalla_bb_detour_profile_precedence_and_recent_analyses(
    tmp_path: Path,
) -> None:
    """Verifica servicio EV con Valhalla + Photon + REVE mock, B&B --verificar-desvio y SQLite."""
    db = LocalDatabase(tmp_path / "ev_service.db")
    configure_profile(
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        margen_llegada_pct=15,
        db=db,
    )

    poly_coords = [
        (40.4168, -3.7038),
        (39.9500, -2.9500),
        (39.5208, -2.2535),
        (39.5612, -1.9124),
        (39.4699, -0.3763),
    ]
    encoded = _encode_polyline6(poly_coords)
    detour_calls: list[dict[str, object]] = []

    def valhalla_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        locs = body["locations"]
        if len(locs) == 2:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": 355.0, "time": 12720.0, "has_ferry": False},
                        "legs": [
                            {"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}
                        ],
                    }
                },
            )
        # Detour verification call
        detour_calls.append(locs[1])
        assert locs[1]["type"] == "break"
        assert locs[1]["preferred_side"] == "same"
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 355.9, "time": 12840.0, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}],
                }
            },
        )

    def photon_handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("q", "").lower()
        if "madrid" in q:
            coords = [-3.7038, 40.4168]
            name = "Madrid"
        else:
            coords = [-0.3763, 39.4699]
            name = "Valencia"
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "geometry": {"coordinates": coords},
                        "properties": {"countrycode": "ES", "name": name},
                    }
                ]
            },
        )

    def reve_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_sample_reve_payload())

    with (
        httpx.Client(transport=httpx.MockTransport(valhalla_handler)) as val_hc,
        httpx.Client(transport=httpx.MockTransport(photon_handler)) as geo_hc,
        httpx.Client(transport=httpx.MockTransport(reve_handler)) as reve_hc,
    ):
        ev_client = EvChargersClient(db=db, http_client=reve_hc)
        bundle = run_ev_route_optimization(
            origin="Madrid",
            destination="Valencia",
            verify_detour=True,
            include_qr=False,
            db=db,
            chargers_client=ev_client,
            valhalla_url="https://valhalla.test.local",
            valhalla_http_client=val_hc,
            geocoder_url="https://photon.test.local/api",
            geocoder_http_client=geo_hc,
        )

    res = bundle.result
    assert res.stops_required == 1
    assert res.best_stop is not None
    assert res.best_stop.operator == "Tesla Spain SLU"
    assert res.best_stop.extra_km == Decimal("0.90")
    assert res.best_stop.extra_min == Decimal("2.0")
    assert len(detour_calls) == 1  # Branch-and-Bound demostró óptimo en la 1ª parada
    assert any("óptimo global demostrado" in a for a in res.assumptions)
    assert_no_pii(res.model_dump_json(), context="ev service verified")

    # Persistencia en recent_analyses (vertical 'ruta', cero PII)
    recent = db.get_recent_analyses()
    assert "ruta" in recent
    assert "EV" in recent["ruta"]["summary_label"]
    saved_payload = json.loads(recent["ruta"]["payload_json"])
    assert saved_payload["mode"] == "ev"
    assert saved_payload["savings_basis"] == "per_trip_ev_vs_combustion"

    # Precedencia: sin batería en CLI ni en perfil -> EvRouteError accionable
    empty_db = LocalDatabase(tmp_path / "no_batt.db")
    with pytest.raises(EvRouteError) as exc_miss:
        run_ev_route_optimization(
            origin="40.4168,-3.7038",
            destination="39.4699,-0.3763",
            db=empty_db,
        )
    assert exc_miss.value.code == "MISSING_EV_BATTERY"


def test_cli_ev_demo_human_json_errors_profile_and_describe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prueba CLI `peseta ruta --ev --demo`, `--json`, errores, `perfil` EV y `describe`."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_ev.db"))

    # 1) Human --ev --demo --comparar-combustion --sin-qr
    r_hum = runner.invoke(app, ["ruta", "--ev", "--demo", "--comparar-combustion", "--sin-qr"])
    assert r_hum.exit_code == 0, r_hum.output
    assert "Demo EV" in r_hum.output
    assert "Comparativa EV vs Combustión" in r_hum.output
    assert "Parada EV óptima" in r_hum.output

    # 2) Strict --json
    r_json = runner.invoke(app, ["ruta", "--ev", "--demo", "--json"])
    assert r_json.exit_code == 0, r_json.output
    parsed = EvRouteOptimizationResult.model_validate_json(r_json.stdout)
    assert parsed.stops_required == 1
    assert parsed.best_stop is not None
    assert parsed.combustion_comparison.ev_savings_eur > Decimal("0")
    assert_no_pii(r_json.stdout, context="cli ev --demo --json")

    # 3) Demo con batería grande -> 0 paradas necesarias sin error
    r_zero = runner.invoke(
        app,
        [
            "ruta",
            "--ev",
            "--demo",
            "--bateria-kwh",
            "100",
            "--consumo-ev",
            "14",
            "--soc-inicial",
            "90",
            "--json",
        ],
    )
    assert r_zero.exit_code == 0, r_zero.output
    parsed_zero = EvRouteOptimizationResult.model_validate_json(r_zero.stdout)
    assert parsed_zero.stops_required == 0
    assert parsed_zero.best_stop is None

    # 4) Batería insuficiente -> exit code 1, JSON error limpio, sin traceback
    r_err = runner.invoke(
        app,
        ["ruta", "--ev", "--demo", "--bateria-kwh", "20", "--consumo-ev", "25", "--json"],
    )
    assert r_err.exit_code == 1
    assert "Traceback" not in r_err.output
    assert "INSUFFICIENT_BATTERY" in r_err.output

    # 5) Perfil EV configurar + mostrar
    r_cfg = runner.invoke(
        app,
        [
            "perfil",
            "configurar",
            "--bateria-kwh",
            "64",
            "--consumo-ev",
            "16.5",
            "--potencia-dc",
            "135",
            "--margen-llegada",
            "20",
            "--json",
        ],
    )
    assert r_cfg.exit_code == 0, r_cfg.output
    cfg_data = json.loads(r_cfg.stdout)
    assert cfg_data["profile"]["bateria_kwh"] == "64"
    assert cfg_data["profile"]["consumo_ev_kwh_100km"] == "16.5"
    assert cfg_data["profile"]["potencia_max_dc_kw"] == "135"
    assert cfg_data["profile"]["margen_llegada_pct"] == 20

    r_show = runner.invoke(app, ["perfil", "mostrar"])
    assert r_show.exit_code == 0, r_show.output
    assert "64 kWh" in r_show.output
    assert "16.5 kWh/100km" in r_show.output
    assert "135 kW" in r_show.output
    assert "20 %" in r_show.output

    # 6) Describe incluye flags EV en ruta y perfil
    r_desc_ruta = runner.invoke(app, ["describe", "ruta", "--json"])
    assert r_desc_ruta.exit_code == 0
    ruta_flags = {f for p in json.loads(r_desc_ruta.stdout)["parameters"] for f in p["flags"]}
    assert {"--ev", "--bateria-kwh", "--consumo-ev", "--potencia-dc", "--soc-inicial"}.issubset(
        ruta_flags
    )

    r_desc_perfil = runner.invoke(app, ["describe", "perfil", "--json"])
    assert r_desc_perfil.exit_code == 0
    perfil_flags = {f for p in json.loads(r_desc_perfil.stdout)["parameters"] for f in p["flags"]}
    assert {"--bateria-kwh", "--consumo-ev", "--potencia-dc", "--margen-llegada"}.issubset(
        perfil_flags
    )


def test_mcp_optimize_ev_route_and_save_user_profile_ev_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica tool MCP `optimize_ev_route`, registro en FastMCP y campos EV en perfil."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_ev.db"))

    # Registro en FastMCP
    server = create_mcp_server()
    assert server is not None

    # Demo EV MCP
    demo_resp = mcp_optimize_ev_route(demo=True)
    assert demo_resp["source"] == "demo_ev (offline)"
    assert demo_resp["data"]["stops_required"] == 1
    assert demo_resp["data"]["best_stop"] is not None
    assert_no_pii(json.dumps(demo_resp), context="mcp optimize_ev_route demo")

    # save_user_profile con campos EV
    saved = save_user_profile(
        bateria_kwh=77.0,
        consumo_ev_kwh_100km=18.2,
        potencia_max_dc_kw=175.0,
        margen_llegada_pct=18,
    )
    assert saved["data"]["profile"]["bateria_kwh"] == "77.0"
    assert saved["data"]["profile"]["consumo_ev_kwh_100km"] == "18.2"
    assert saved["data"]["profile"]["potencia_max_dc_kw"] == "175.0"
    assert saved["data"]["profile"]["margen_llegada_pct"] == 18
    assert_no_pii(json.dumps(saved), context="mcp save_user_profile ev")

    # Con perfil persistido y política 'ask', optimize_ev_route sin demo pide confirmación
    prompt_resp = mcp_optimize_ev_route(origin="Madrid", destination="Valencia")
    assert prompt_resp["source"] == "profile_confirmation_required"
    assert prompt_resp["data"]["action_required"] == "choose_profile_mode"


def test_cli_cold_start_has_no_heavy_top_level_imports() -> None:
    """Importar peseta_cli.cli no debe cargar httpx, pydantic, sqlite3 ni textual."""
    code = (
        "import sys; import peseta_cli.cli; "
        "bad = [m for m in ('httpx', 'pydantic', 'sqlite3', 'textual', 'fastmcp') "
        "if m in sys.modules]; print(','.join(bad))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.stdout.strip() == ""
