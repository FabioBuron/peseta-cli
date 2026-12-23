"""Tests de Fase 2 EV v2: curva 4 tramos, multi-parada DP, tiling dinámico y sanitización."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.ev_chargers import (
    EvChargersClient,
    RawEvCharger,
    _build_corridor_tiles,
    _filter_corridor_chargers,
    _ReveRateLimitedError,
    parse_reve_locations_payload,
)
from peseta_cli.services.ev_route import _project_ev_chargers_on_corridor, run_ev_route_optimization
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import (
    DC_CURVE_FACTOR_0_TO_60,
    DC_CURVE_FACTOR_60_TO_80,
    DC_CURVE_FACTOR_80_TO_95,
    DC_CURVE_FACTOR_95_TO_100,
    EvChargerCandidate,
    EvRouteOptimizationResult,
    compute_dc_charging_metrics,
    optimize_ev_route,
)
from peseta_core.ev.optimizer import _deduplicate_ev_candidates
from peseta_core.fuel import GeoPoint
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit
runner = CliRunner()


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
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


def _cand(
    cid: str,
    km: float,
    *,
    base_km: float = 930.0,
    kw: str = "150",
    price: str = "0.52",
    extra_km: str = "0.80",
    extra_min: str = "2.0",
    lat: float | None = None,
    lon: float = -4.5,
    operator: str = "Tesla",
    price_source: str = "reve_live",
) -> EvChargerCandidate:
    prog = min(1.0, max(0.0, km / base_km))
    use_lat = lat if lat is not None else round(43.36 - prog * 6.8, 5)
    return EvChargerCandidate(
        charger_id=cid,
        name=f"{operator} {km:.0f}km",
        operator=operator,
        municipality=f"Nodo{km:.0f}",
        province="ES",
        lat=use_lat,
        lon=lon,
        max_power_kw=Decimal(kw),
        price_eur_kwh=Decimal(price),
        price_source="reve_live" if price_source == "reve_live" else "cpo_curated",
        route_progress=Decimal(f"{prog:.4f}"),
        distance_from_origin_km=Decimal(f"{km:.1f}"),
        extra_km=Decimal(extra_km),
        extra_min=Decimal(extra_min),
    )


def test_piecewise_4_band_dc_charging_curve_exact_boundaries() -> None:
    """Valida los 4 tramos exactos de curva DC: 0-60%, 60-80%, 80-95% y 95-100%."""
    # Banda 1: 10% -> 55% (todo en 0-60% @ 0.85)
    kwh1, min1, eff1, f1 = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("10"),
        target_soc_pct=Decimal("55"),
        charger_power_kw=Decimal("250"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh1 == Decimal("27.00")
    assert eff1 == Decimal("127.5")
    assert f1 == DC_CURVE_FACTOR_0_TO_60
    assert min1 == Decimal("12.7")

    # Banda 2: 60% -> 80% (todo en 60-80% @ 0.60)
    kwh2, min2, eff2, f2 = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("60"),
        target_soc_pct=Decimal("80"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh2 == Decimal("12.00")
    assert eff2 == Decimal("90.0")
    assert f2 == DC_CURVE_FACTOR_60_TO_80
    assert min2 == Decimal("8.0")

    # Banda 3+4: 80% -> 98% (9 kWh @ 45 kW = 12 min + 1.8 kWh @ 18 kW = 6 min = 18.0 min)
    kwh3, min3, eff3, f3 = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("80"),
        target_soc_pct=Decimal("98"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh3 == Decimal("10.80")
    assert min3 == Decimal("18.0")
    assert eff3 == Decimal("36.0")
    assert f3 == Decimal("0.24")
    assert DC_CURVE_FACTOR_95_TO_100 < f3 < DC_CURVE_FACTOR_80_TO_95

    # Mixto banda 1+2: 20% -> 75% (24 kWh @ 127.5 + 9 kWh @ 90.0 = 17.3 min)
    kwh4, min4, _, _ = compute_dc_charging_metrics(
        bateria_kwh=Decimal("60"),
        arrival_soc_pct=Decimal("20"),
        target_soc_pct=Decimal("75"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("150"),
    )
    assert kwh4 == Decimal("33.00")
    assert min4 == Decimal("17.3")


def test_multistop_mandatory_corridor_930km_50kwh_invariants() -> None:
    """Ruta 930 km con batería 50 kWh genera >= 4 paradas y cumple todos los invariantes."""
    origin = GeoPoint(lat=43.3623, lon=-8.4115, label="A Coruña")
    dest = GeoPoint(lat=36.5271, lon=-6.2886, label="Cádiz")
    cands = [
        _cand("C-120", 120.0, price="0.54"),
        _cand("C-200", 200.0, price="0.50", kw="250"),
        _cand("C-340", 340.0, price="0.58"),
        _cand("C-410", 410.0, price="0.48", kw="250"),
        _cand("C-550", 550.0, price="0.56"),
        _cand("C-620", 620.0, price="0.49", kw="250"),
        _cand("C-760", 760.0, price="0.52", kw="180"),
        _cand("C-820", 820.0, price="0.55"),
    ]
    res = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("930.0"),
        base_duration_min=Decimal("560.0"),
        bateria_kwh=Decimal("50"),
        consumo_ev_kwh_100km=Decimal("17.5"),
        potencia_max_dc_kw=Decimal("130"),
        soc_inicial_pct=Decimal("90"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("12.00"),
        candidates=cands,
    )
    assert res.stops_required >= 4
    assert len(res.planned_stops) == res.stops_required
    assert res.best_stop == res.planned_stops[0]
    assert res.stops == res.planned_stops
    assert res.final_destination_soc_pct >= res.margen_llegada_pct

    prev_km = Decimal("0")
    for idx, stop in enumerate(res.planned_stops, start=1):
        assert stop.rank == idx
        assert stop.distance_from_origin_km > prev_km
        assert stop.arrival_soc_pct >= Decimal("10.0")
        assert stop.target_soc_pct <= Decimal("95.0")
        prev_km = stop.distance_from_origin_km

    assert res.total_energy_added_kwh == sum(
        (s.energy_added_kwh for s in res.planned_stops), Decimal("0.00")
    )
    assert res.total_charging_min == sum(
        (s.charging_min for s in res.planned_stops), Decimal("0.0")
    )
    assert res.total_detour_km == sum((s.extra_km for s in res.planned_stops), Decimal("0.00"))
    assert res.total_detour_min == sum((s.extra_min for s in res.planned_stops), Decimal("0.0"))
    assert res.total_net_cost_eur == sum(
        (s.net_cost_eur for s in res.planned_stops), Decimal("0.00")
    )
    assert res.total_trip_duration_min == (
        res.base_duration_min + res.total_charging_min + res.total_detour_min
    )
    assert res.google_maps_itinerary_url is not None
    assert "%7C" in res.google_maps_itinerary_url or "|" in res.google_maps_itinerary_url
    assert res.apple_maps_itinerary_url is not None
    assert res.apple_maps_itinerary_url.count("+to:") == res.stops_required
    assert_no_pii(res.model_dump_json(), context="multistop 930km")


def test_taper_splitting_prefers_two_fast_stops_over_one_slow_90pct_stop() -> None:
    """Con valor del tiempo alto, el DP prefiere 2 paradas rápidas <=75% sobre 1 parada al ~91%."""
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=43.2630, lon=-2.9350, label="Destino")
    base_km = 465.0
    cands = [
        _cand(
            "FAST-1",
            155.0,
            base_km=base_km,
            kw="250",
            price="0.55",
            extra_km="0.40",
            extra_min="1.0",
            operator="IONITY",
        ),
        _cand(
            "MID-ONLY",
            220.0,
            base_km=base_km,
            kw="150",
            price="0.55",
            extra_km="0.40",
            extra_min="1.0",
            operator="Repsol",
        ),
        _cand(
            "FAST-2",
            310.0,
            base_km=base_km,
            kw="250",
            price="0.55",
            extra_km="0.40",
            extra_min="1.0",
            operator="Tesla",
        ),
    ]
    # 1 sola parada forzada (MID-ONLY): llega ~12%, sale ~91% (taper fuerte)
    only_one = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal(str(base_km)),
        base_duration_min=Decimal("270.0"),
        bateria_kwh=Decimal("55"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("25.00"),
        candidates=[cands[1]],
    )
    assert only_one.stops_required == 1
    assert only_one.best_stop is not None
    assert only_one.best_stop.target_soc_pct > Decimal("88")

    # Con los 3 cargadores y valor_tiempo=25 EUR/h, divide en 2 paradas rápidas <=75%
    res_split = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal(str(base_km)),
        base_duration_min=Decimal("270.0"),
        bateria_kwh=Decimal("55"),
        consumo_ev_kwh_100km=Decimal("17.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("25.00"),
        candidates=cands,
    )
    assert res_split.stops_required == 2
    assert all(s.target_soc_pct <= Decimal("75") for s in res_split.planned_stops)
    assert res_split.total_charging_min < only_one.total_charging_min
    assert res_split.total_net_cost_eur < only_one.total_net_cost_eur


def test_corridor_tiling_dynamic_and_stratified_rural_retention() -> None:
    """950 km produce >=10 cajas y retención estratificada conserva cargadores rurales."""
    # Polilínea ~950 km norte-sur (8.55° lat ≈ 950 km)
    long_poly = [(43.5 - i * 0.05, -5.0) for i in range(172)]
    tiles = _build_corridor_tiles(long_poly, corridor_radius_m=5000)
    assert 10 <= len(tiles) <= 14

    # 150 cargadores urbanos cerca del origen + 3 rurales en medio del corredor
    urban = [
        RawEvCharger(
            charger_id=f"URB-{i}",
            name=f"Urbano {i}",
            operator="Iberdrola",
            lat=43.48 + (i % 10) * 0.001,
            lon=-5.0 + (i % 5) * 0.001,
            max_power_kw=Decimal("150"),
        )
        for i in range(150)
    ]
    rural = [
        RawEvCharger(
            charger_id="RURAL-1",
            name="Rural 1",
            operator="Zunder",
            lat=40.5,
            lon=-5.0,
            max_power_kw=Decimal("180"),
        ),
        RawEvCharger(
            charger_id="RURAL-2",
            name="Rural 2",
            operator="Tesla",
            lat=38.5,
            lon=-5.0,
            max_power_kw=Decimal("250"),
        ),
        RawEvCharger(
            charger_id="RURAL-3",
            name="Rural 3",
            operator="IONITY",
            lat=36.5,
            lon=-5.0,
            max_power_kw=Decimal("350"),
        ),
    ]
    retained = _filter_corridor_chargers(
        [*urban, *rural],
        long_poly,
        corridor_radius_m=5000,
        max_count=100,
    )
    retained_ids = {c.charger_id for c in retained}
    assert len(retained) == 100
    assert {"RURAL-1", "RURAL-2", "RURAL-3"}.issubset(retained_ids)


def test_reve_sanitization_dedup_and_http_429_abort(tmp_path: Path) -> None:
    """Ignora kW absurdos (>600 kW), precios >2.50, deduplica y corta lote ante HTTP 429."""
    payload = {
        "data": [
            {
                "id": "bad-kw-1",
                "status": "AVAILABLE",
                "name": "Basura 50 MW",
                "owner": {"name": "Ghost"},
                "coordinates": {"latitude": "40.0", "longitude": "-3.5"},
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 50_000_000,
                                "tariffs": [],
                            }
                        ],
                    }
                ],
            },
            {
                "id": "bad-price-1",
                "status": "AVAILABLE",
                "name": "Zunder Outlier",
                "owner": {"name": "Zunder"},
                "coordinates": {"latitude": "40.1", "longitude": "-3.5"},
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 180_000,
                                "tariffs": [{"human": ["12.50 EUR/kWh"]}],
                            }
                        ],
                    }
                ],
            },
        ]
    }
    parsed = parse_reve_locations_payload(payload)
    assert len(parsed) == 1
    assert parsed[0].charger_id == "REVE-bad-price-1"
    assert parsed[0].price_source == "cpo_curated"
    assert parsed[0].price_eur_kwh < Decimal("2.50")

    # Deduplicación colocalizada (mismo operador a < 80 m)
    dup_a = _cand("DUP-A", 100.0, lat=40.0000, lon=-3.5000, kw="150", price_source="cpo_curated")
    dup_b = _cand("DUP-B", 100.0, lat=40.0003, lon=-3.5002, kw="250", price_source="reve_live")
    other_op = _cand("OTHER", 100.0, lat=40.0002, lon=-3.5001, operator="IONITY", price="0.69")
    deduped = _deduplicate_ev_candidates([dup_a, dup_b, other_op])
    assert {c.charger_id for c in deduped} == {"DUP-B", "OTHER"}

    # Proyección también deduplica
    projected = _project_ev_chargers_on_corridor(
        chargers=[
            RawEvCharger(
                charger_id="P1",
                name="Tesla A",
                operator="Tesla",
                lat=40.0000,
                lon=-3.5000,
                max_power_kw=Decimal("150"),
                price_eur_kwh=Decimal("0.55"),
                price_source="cpo_curated",
            ),
            RawEvCharger(
                charger_id="P2",
                name="Tesla B",
                operator="Tesla",
                lat=40.0002,
                lon=-3.5001,
                max_power_kw=Decimal("250"),
                price_eur_kwh=Decimal("0.53"),
                price_source="reve_live",
            ),
        ],
        polyline=[(40.5, -3.5), (39.5, -3.5)],
        dist_km=Decimal("111"),
        corridor_radius_m=5000,
    )
    assert len(projected) == 1
    assert projected[0].charger_id == "P2"

    # HTTP 429 corta inmediatamente sin disparar más cajas REVE
    db = LocalDatabase(tmp_path / "rl.db")
    reve_hits = 0

    def handler_429(request: httpx.Request) -> httpx.Response:
        nonlocal reve_hits
        if "mapareve.es" in str(request.url):
            reve_hits += 1
            return httpx.Response(429, text="Too Many Requests")
        return httpx.Response(200, json={"elements": []})

    long_poly = [(43.5 - i * 0.08, -5.0) for i in range(100)]
    with httpx.Client(transport=httpx.MockTransport(handler_429)) as hc:
        res = EvChargersClient(db=db, http_client=hc).fetch_chargers_for_corridor(
            long_poly, now_utc=datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
        )
    assert reve_hits == 1
    assert res.degraded_mode is True
    assert any("HTTP 429" in w for w in res.warnings)


def test_multistop_valhalla_verify_detour_and_cache(tmp_path: Path) -> None:
    """--verificar-desvio en itinerario multi-parada usa 1 llamada Valhalla y la cachea."""
    db = LocalDatabase(tmp_path / "multi_val.db")
    poly = [(43.36, -8.41), (41.0, -7.2), (38.9, -6.7), (36.53, -6.29)]
    encoded = _encode_polyline6(poly)
    valhalla_multi_calls = 0

    def val_handler(request: httpx.Request) -> httpx.Response:
        nonlocal valhalla_multi_calls
        body = json.loads(request.content.decode("utf-8"))
        locs = body["locations"]
        if len(locs) == 2:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": 600.0, "time": 21600.0, "has_ferry": False},
                        "legs": [
                            {"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}
                        ],
                    }
                },
            )
        valhalla_multi_calls += 1
        assert len(locs) == 4
        assert locs[1]["type"] == "break" and locs[1]["preferred_side"] == "same"
        assert locs[2]["type"] == "break" and locs[2]["preferred_side"] == "same"
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 604.0, "time": 22020.0, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}],
                }
            },
        )

    reve_payload = {
        "data": [
            {
                "id": "stop-a",
                "status": "AVAILABLE",
                "name": "Stop A",
                "owner": {"name": "Tesla"},
                "coordinates": {"latitude": "41.5", "longitude": "-7.4"},
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 250000,
                                "tariffs": [{"human": ["0.53 EUR/kWh"]}],
                            }
                        ],
                    }
                ],
            },
            {
                "id": "stop-b",
                "status": "AVAILABLE",
                "name": "Stop B",
                "owner": {"name": "Zunder"},
                "coordinates": {"latitude": "39.0", "longitude": "-6.7"},
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 180000,
                                "tariffs": [{"human": ["0.55 EUR/kWh"]}],
                            }
                        ],
                    }
                ],
            },
        ]
    }

    with (
        httpx.Client(transport=httpx.MockTransport(val_handler)) as val_hc,
        httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=reve_payload))
        ) as reve_hc,
    ):
        ev_client = EvChargersClient(db=db, http_client=reve_hc)
        b1 = run_ev_route_optimization(
            origin="43.36,-8.41",
            destination="36.53,-6.29",
            bateria_kwh=Decimal("55"),
            consumo_ev_kwh_100km=Decimal("18.0"),
            potencia_max_dc_kw=Decimal("150"),
            soc_inicial_pct=Decimal("90"),
            margen_llegada_pct=15,
            verify_detour=True,
            include_qr=False,
            db=db,
            chargers_client=ev_client,
            valhalla_url="https://valhalla.test.local",
            valhalla_http_client=val_hc,
        )
        # Segunda ejecución reutiliza caché SQLite del desvío multi-parada
        b2 = run_ev_route_optimization(
            origin="43.36,-8.41",
            destination="36.53,-6.29",
            bateria_kwh=Decimal("55"),
            consumo_ev_kwh_100km=Decimal("18.0"),
            potencia_max_dc_kw=Decimal("150"),
            soc_inicial_pct=Decimal("90"),
            margen_llegada_pct=15,
            verify_detour=True,
            include_qr=False,
            db=db,
            chargers_client=ev_client,
            valhalla_url="https://valhalla.test.local",
            valhalla_http_client=val_hc,
        )

    assert b1.result.stops_required == 2
    assert b1.result.total_detour_km == Decimal("4.00")
    assert b1.result.total_detour_min == Decimal("7.0")
    assert valhalla_multi_calls == 1
    assert b2.result.total_detour_km == Decimal("4.00")
    assert_no_pii(b1.result.model_dump_json(), context="multistop valhalla")


def test_cli_multistop_ev_human_and_json_rendering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica tabla Rich y JSON multi-parada cuando --demo evita el taper >80%."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_multi.db"))

    # Madrid -> Valencia 355 km con 40 kWh @ 18 kWh/100km: el DP evita cargar al >93% en 2 paradas
    # y elige 3 paradas rápidas <= 60% SoC (más barato y más rápido).
    r_hum = runner.invoke(
        app,
        [
            "ruta",
            "--ev",
            "--demo",
            "--bateria-kwh",
            "40",
            "--consumo-ev",
            "18",
            "--soc-inicial",
            "80",
            "--margen-llegada",
            "20",
            "--sin-qr",
        ],
    )
    assert r_hum.exit_code == 0, r_hum.output
    assert "Itinerario EV óptimo (3 paradas DC)" in r_hum.output
    assert "Totales itinerario (3 paradas):" in r_hum.output
    assert_no_pii(r_hum.output, context="cli multistop human")

    r_json = runner.invoke(
        app,
        [
            "ruta",
            "--ev",
            "--demo",
            "--bateria-kwh",
            "40",
            "--consumo-ev",
            "18",
            "--soc-inicial",
            "80",
            "--margen-llegada",
            "20",
            "--json",
        ],
    )
    assert r_json.exit_code == 0, r_json.output
    parsed = EvRouteOptimizationResult.model_validate_json(r_json.stdout)
    assert parsed.stops_required == 3
    assert len(parsed.planned_stops) == 3
    assert all(s.target_soc_pct <= Decimal("80.0") for s in parsed.planned_stops)
    assert parsed.final_destination_soc_pct >= Decimal("20.0")
    assert_no_pii(r_json.stdout, context="cli multistop json")


def test_benchmark_regressions_photon_province_and_taper_warning_threshold() -> None:
    """Regresiones del benchmark 30 rutas: 'Castellón' provincia y umbral aviso taper >=80.5%."""
    from peseta_cli.services.fuel import _photon_feature_score

    # Paraje 'Castellón' (locality en Granada) vs provincia 'Castelló / Castellón'
    locality_granada = {
        "properties": {"name": "Castellón", "type": "locality", "osm_value": "locality"}
    }
    province_castellon = {
        "properties": {"name": "Castelló / Castellón", "type": "county", "osm_value": "province"}
    }
    score_loc = _photon_feature_score(
        locality_granada, "castellon", prefers_admin=False, original_index=3
    )
    score_prov = _photon_feature_score(
        province_castellon, "castellon", prefers_admin=False, original_index=9
    )
    assert score_prov < score_loc

    # Y una ciudad real 'Madrid' sigue ganando a 'Comunidad de Madrid'
    city_madrid = {"properties": {"name": "Madrid", "type": "city", "osm_value": "city"}}
    state_madrid = {
        "properties": {"name": "Comunidad de Madrid", "type": "state", "osm_value": "state"}
    }
    assert _photon_feature_score(
        city_madrid, "madrid", prefers_admin=False, original_index=1
    ) < _photon_feature_score(state_madrid, "madrid", prefers_admin=False, original_index=0)

    # Cargar hasta 80.2% (se imprime como 80%) NO debe emitir aviso "por encima del 80%"
    origin = GeoPoint(lat=40.0, lon=-3.5, label="O")
    dest = GeoPoint(lat=42.0, lon=-3.5, label="D")
    # 50 kWh, 16 kWh/100km, soc_init=80% (40 kWh), margen=15% (7.5 kWh), base=363.1 km
    # Parada km 160 -> llega 14.4 kWh (28.8%), salida 203.1 km = 32.50 kWh + 7.5 = 40.0 kWh = 80.0%
    # Con extra_km=1.2 km -> leg2 = 203.7 km = 32.592 kWh + 7.5 = 40.092 kWh = 80.18% (~80%)
    res_80 = optimize_ev_route(
        origin=origin,
        destination=dest,
        base_distance_km=Decimal("363.1"),
        base_duration_min=Decimal("220.0"),
        bateria_kwh=Decimal("50"),
        consumo_ev_kwh_100km=Decimal("16.0"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        candidates=[_cand("EDGE-80", 160.0, base_km=363.1, extra_km="1.20", extra_min="2.0")],
    )
    assert res_80.best_stop is not None
    assert Decimal("80.0") < res_80.best_stop.target_soc_pct < Decimal("80.5")
    assert not any("por encima del 80%" in w for w in res_80.warnings)


def test_corridor_tiling_scales_by_distance_not_vertex_density() -> None:
    """~260 km con 3.000 vértices concentrados en destino produce 4 cajas equilibradas, no 14."""
    # 500 puntos interurbanos cubriendo ~250 km (42.66 -> 40.41 lat, ~2.25° > 1.2°)
    interurban = [(42.66 - i * (2.25 / 499), -4.5) for i in range(500)]
    # 2.500 puntos urbanos densos en los últimos ~10 km (40.41 -> 40.32 lat)
    urban_tail = [(40.41 - (i + 1) * (0.09 / 2500), -4.5) for i in range(2500)]
    poly = interurban + urban_tail
    assert len(poly) == 3000

    tiles = _build_corridor_tiles(poly, corridor_radius_m=5000)
    assert len(tiles) == 4
    # Las 3 primeras cajas deben ser interurbanas (~65 km cada una), no apilarse en el extremo sur
    for sw_lat, _sw_lon, ne_lat, _ne_lon in tiles[:3]:
        assert sw_lat > 40.8
        assert (ne_lat - sw_lat) >= 0.45
    # La cuarta caja cubre el tramo final incluyendo los últimos 10 km urbanos
    assert tiles[3][0] < 40.32


def test_reve_parallel_fetch_deterministic_and_aborts_on_429() -> None:
    """_fetch_from_reve(max_workers=4) fusiona en orden determinista y corta ante HTTP 429."""
    tiles = [
        (42.0, -4.6, 42.6, -4.4),
        (41.4, -4.6, 42.0, -4.4),
        (40.8, -4.6, 41.4, -4.4),
        (40.2, -4.6, 40.8, -4.4),
    ]

    def _loc(loc_id: str, name: str, lat: float) -> dict[str, object]:
        return {
            "id": loc_id,
            "status": "AVAILABLE",
            "name": name,
            "owner": {"name": "Zunder"},
            "coordinates": {"latitude": str(lat), "longitude": "-4.5"},
            "evses": [
                {
                    "status": "AVAILABLE",
                    "connectors": [
                        {
                            "standard": "IEC_62196_T2_COMBO",
                            "max_electric_power": 180_000,
                            "tariffs": [{"human": ["0.55 EUR/kWh"]}],
                        }
                    ],
                }
            ],
        }

    # 1) Merge determinista aunque la caja 0 responda más tarde que la caja 3
    def ordered_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sw_lat = float(body["latitude_sw"])
        if sw_lat >= 41.9:
            time.sleep(0.05)
            return httpx.Response(200, json={"data": [_loc("SHARED", "Tile0", 42.2)]})
        if sw_lat >= 41.3:
            return httpx.Response(200, json={"data": [_loc("T1", "Tile1", 41.6)]})
        if sw_lat >= 40.7:
            return httpx.Response(200, json={"data": [_loc("T2", "Tile2", 41.0)]})
        return httpx.Response(200, json={"data": [_loc("SHARED", "Tile3", 40.4)]})

    with httpx.Client(transport=httpx.MockTransport(ordered_handler)) as hc:
        chargers = EvChargersClient()._fetch_from_reve(
            tiles,
            min_power_kw=50,
            client=hc,
            max_workers=4,
        )
    by_id = {c.charger_id: c for c in chargers}
    assert set(by_id.keys()) == {"REVE-SHARED", "REVE-T1", "REVE-T2"}
    # La caja 3 siempre gana al fusionar en orden 0..3 aunque haya terminado antes
    assert by_id["REVE-SHARED"].name == "Tile3"

    # 2) HTTP 429 en la primera caja activa stop_event y aborta las cajas pendientes
    lock = threading.Lock()
    hits = 0

    def rl_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hits
        del request
        with lock:
            hits += 1
        return httpx.Response(429, text="Too Many Requests")

    many_tiles = [(36.0 + i * 0.5, -4.6, 36.5 + i * 0.5, -4.4) for i in range(12)]
    with (
        httpx.Client(transport=httpx.MockTransport(rl_handler)) as hc,
        pytest.raises(_ReveRateLimitedError),
    ):
        EvChargersClient()._fetch_from_reve(
            many_tiles,
            min_power_kw=50,
            client=hc,
            max_workers=2,
        )
    assert hits < len(many_tiles)
