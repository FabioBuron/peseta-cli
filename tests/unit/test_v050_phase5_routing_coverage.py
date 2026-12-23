"""Tests deterministas de cobertura de rutas (EV y combustible) — Fase 5."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from peseta_cli.clients.ev_chargers import RawEvCharger
from peseta_cli.clients.miteco import MitecoFetchResult, MitecoStation
from peseta_cli.services.ev_route import (
    _project_ev_chargers_on_corridor,
    _valhalla_route_with_ev_stops,
    _verify_top_ev_candidates_with_valhalla,
    run_ev_route_optimization,
)
from peseta_cli.services.fuel import (
    _ors_geocode,
    _ors_route,
    _photon_geocode,
    _project_onto_polyline,
    _run_ors_miteco_fallback,
    _valhalla_public_route,
    _valhalla_route_with_stop,
    _ValhallaRateLimitedError,
)
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import EvChargerCandidate, EvRouteError, EvRouteRequest
from peseta_core.fuel import FuelError, FuelRouteRequest
from peseta_core.fuel.models import GeoPoint, StationCandidate

pytestmark = pytest.mark.unit


def _raw_chg(
    cid: str,
    lat: float,
    lon: float,
    *,
    operator: str = "IONITY",
    name: str = "Hub Test",
    address: str = "A-6 km 10",
    price: Decimal | None = None,
) -> RawEvCharger:
    return RawEvCharger(
        charger_id=cid,
        name=name,
        operator=operator,
        lat=lat,
        lon=lon,
        max_power_kw=Decimal("150.0"),
        price_eur_kwh=price,
        price_source="reve_live" if price is not None else "cpo_curated",
        address=address,
    )


def _cand(
    cid: str,
    lat: float,
    lon: float,
    dist_km: float,
    progress: float,
    price: str = "0.49",
    extra_km: str = "0.5",
) -> EvChargerCandidate:
    return EvChargerCandidate(
        charger_id=cid,
        name=f"Hub {cid}",
        operator="IONITY",
        lat=lat,
        lon=lon,
        distance_from_origin_km=Decimal(f"{dist_km:.1f}"),
        route_progress=progress,
        extra_km=Decimal(extra_km),
        extra_min=Decimal("2.0"),
        max_power_kw=Decimal("150.0"),
        price_eur_kwh=Decimal(price),
    )


def _mock_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ev_projection_and_valhalla_errors_and_single_stop_verify(tmp_path: Path) -> None:
    """Cubre proyección EV, errores Valhalla multi-parada y Branch-and-Bound 1 parada."""
    assert (
        _project_ev_chargers_on_corridor(
            chargers=[], polyline=[], dist_km=Decimal("100"), corridor_radius_m=5000
        )
        == []
    )
    # Polilínea de 1 punto + cargador fuera de bbox + fuera de radio
    single_res = _project_ev_chargers_on_corridor(
        chargers=[
            _raw_chg("near", 40.4201, -3.7001, price=None),
            _raw_chg("far_bbox", 43.0, -8.0),
        ],
        polyline=[(40.42, -3.70)],
        dist_km=Decimal("50"),
        corridor_radius_m=2000,
    )
    assert len(single_res) == 1
    assert single_res[0].price_source == "cpo_curated"

    # Polilínea de 2 puntos: uno dentro (>300m -> skip refine), uno sentido opuesto, uno >radius
    poly = [(40.42, -3.70), (40.42, -3.00)]
    proj = _project_ev_chargers_on_corridor(
        chargers=[
            _raw_chg("opp", 40.4212, -3.35, address="A-3 sentido contrario decreciente"),
            _raw_chg("close", 40.4199, -3.35, address="A-3 creciente", price=Decimal("0.45")),
            _raw_chg("out_rad", 40.45, -3.35),
        ],
        polyline=poly,
        dist_km=Decimal("60"),
        corridor_radius_m=1500,
    )
    assert len(proj) == 2

    # _valhalla_route_with_ev_stops: errores 400, sin trip, sin legs, ferry y red
    orig = GeoPoint(lat=40.42, lon=-3.70, label="Madrid")
    dest = GeoPoint(lat=39.47, lon=-0.38, label="Valencia")
    wp = GeoPoint(lat=40.00, lon=-2.00, label="Tarancón")
    c1 = _cand("c1", 40.05, -2.10, 140.0, 0.45, price="0.39")
    c2 = _cand("c2", 40.00, -1.90, 160.0, 0.52, price="0.49")

    for resp_fn in (
        lambda _: httpx.Response(400),
        lambda _: httpx.Response(200, json={}),
        lambda _: httpx.Response(200, json={"trip": {"summary": {}, "legs": []}}),
        lambda _: httpx.Response(
            200, json={"trip": {"summary": {"has_ferry": True}, "legs": [{}]}}
        ),
        lambda _: httpx.Response(
            200,
            json={"trip": {"summary": {}, "legs": [{"summary": {"has_ferry": True}}]}},
        ),
        lambda _: httpx.Response(503),
    ):
        with pytest.raises(FuelError):
            _valhalla_route_with_ev_stops(
                orig, [c1], dest, [wp], "https://val.invalid", _mock_client(resp_fn)
            )

    # _verify_top_ev_candidates_with_valhalla: caché hit + óptimo demostrado + error parcial + 429
    db = LocalDatabase(tmp_path / "ev_ver.db")
    req_1 = EvRouteRequest(
        origin="Madrid",
        destination="Valencia",
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("18"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
    )
    # Caché hit para c1
    key_c1 = (
        f"ev_detour:https://val.invalid:tolls=1:{orig.lat:.5f},{orig.lon:.5f}|"
        f"{c1.charger_id}|{dest.lat:.5f},{dest.lon:.5f}"
    )
    db.save_route_cache(key_c1, Decimal("351.00"), Decimal("212.0"), [])
    ver_ok, cnt_ok, proved_ok, _ = _verify_top_ev_candidates_with_valhalla(
        all_candidates=[c1, c2],
        request=req_1,
        origin_pt=orig,
        dest_pt=dest,
        wp_pts=[],
        base_dist_km=Decimal("350"),
        base_dur_min=Decimal("210"),
        safe_valhalla_url="https://val.invalid",
        is_public_fossgis=False,
        db=db,
        valhalla_http_client=_mock_client(
            lambda _: httpx.Response(
                200, json={"trip": {"summary": {"length": 355.0, "time": 12900}, "legs": [{}]}}
            )
        ),
        max_calls=5,
    )
    assert cnt_ok >= 1 and proved_ok is True and len(ver_ok) >= 1

    # Todos fallan -> warning fallback y 0 verificados
    _, cnt_fail, proved_fail, warns_fail = _verify_top_ev_candidates_with_valhalla(
        all_candidates=[c2],
        request=req_1,
        origin_pt=orig,
        dest_pt=dest,
        wp_pts=[],
        base_dist_km=Decimal("350"),
        base_dur_min=Decimal("210"),
        safe_valhalla_url="https://val.invalid",
        is_public_fossgis=False,
        db=db,
        valhalla_http_client=_mock_client(lambda _: httpx.Response(503)),
        max_calls=5,
    )
    assert cnt_fail == 0 and proved_fail is False and warns_fail

    # Primero OK, segundo HTTP 429 -> devuelve parcial con aviso 429 (c4 más caro pero menos desvío)
    calls = 0

    def _ok_then_429(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200, json={"trip": {"summary": {"length": 355.0, "time": 12900}, "legs": [{}]}}
            )
        return httpx.Response(429)

    c4 = _cand("c4", 40.02, -2.05, 150.0, 0.48, price="0.45", extra_km="0.2")
    c5 = _cand("c5", 40.04, -2.02, 152.0, 0.49, price="0.40", extra_km="30.0")
    _, cnt_part, proved_part, warns_part = _verify_top_ev_candidates_with_valhalla(
        all_candidates=[c4, c5],
        request=req_1,
        origin_pt=orig,
        dest_pt=dest,
        wp_pts=[],
        base_dist_km=Decimal("350"),
        base_dur_min=Decimal("210"),
        safe_valhalla_url="https://val.invalid",
        is_public_fossgis=False,
        db=db,
        valhalla_http_client=_mock_client(_ok_then_429),
        max_calls=5,
    )
    assert cnt_part == 1 and proved_part is False and any("429" in w for w in warns_part)


def test_run_ev_route_disabled_offline_and_zero_stop(tmp_path: Path) -> None:
    """Cubre VALHALLA_DISABLED, INVALID_EV_PARAMS, OFFLINE_NO_CACHE y ruta 0 paradas."""
    db = LocalDatabase(tmp_path / "run_ev.db")

    with pytest.raises(EvRouteError) as exc_dis:
        run_ev_route_optimization(
            origin="Madrid",
            destination="Valencia",
            bateria_kwh=Decimal("60"),
            valhalla_url="off",
            db=db,
            use_profile=False,
        )
    assert exc_dis.value.code == "VALHALLA_DISABLED"

    with pytest.raises(EvRouteError) as exc_inv:
        run_ev_route_optimization(
            origin="Madrid",
            destination="Valencia",
            bateria_kwh=Decimal("-10"),
            db=db,
            use_profile=False,
        )
    assert exc_inv.value.code == "INVALID_EV_PARAMS"

    with pytest.raises(EvRouteError) as exc_geo:
        run_ev_route_optimization(
            origin="DesconocidoXYZ",
            destination="OtroXYZ",
            bateria_kwh=Decimal("60"),
            offline=True,
            db=db,
            use_profile=False,
        )
    assert exc_geo.value.code == "OFFLINE_NO_CACHE"

    with pytest.raises(EvRouteError) as exc_rt:
        run_ev_route_optimization(
            origin="40.42,-3.70",
            destination="40.95,-4.12",
            bateria_kwh=Decimal("60"),
            offline=True,
            db=db,
            use_profile=False,
        )
    assert exc_rt.value.code == "OFFLINE_NO_CACHE"

    # Ruta corta pre-cacheada (0 paradas necesarias)
    route_key = "valhalla:https://val.invalid:40.42000,-3.70000|40.95000,-4.12000"
    db.save_route_cache(
        route_key, Decimal("90.00"), Decimal("65.0"), [(40.42, -3.70), (40.95, -4.12)]
    )
    bundle = run_ev_route_optimization(
        origin="40.42,-3.70",
        destination="40.95,-4.12",
        bateria_kwh=Decimal("77"),
        consumo_ev_kwh_100km=Decimal("18"),
        potencia_max_dc_kw=Decimal("170"),
        soc_inicial_pct=Decimal("80"),
        valhalla_url="https://val.invalid",
        offline=True,
        db=db,
        use_profile=False,
    )
    assert bundle.result.stops_required == 0
    assert "no_stop_needed" in bundle.result.source


def test_fuel_routing_photon_valhalla_ors_and_projection(tmp_path: Path) -> None:
    """Cubre proyecciones multi-segmento, Photon bbox/errores, Valhalla ferry/429 y ORS fallback."""
    # _project_onto_polyline con segmento degenerado y múltiples segmentos
    dist, prog = _project_onto_polyline(
        40.42, -3.35, [(40.42, -3.70), (40.42, -3.70), (40.42, -3.00)]
    )
    assert dist < 50.0 and 0.45 <= prog <= 0.55

    # Photon fallback a bbox si no hay countrycode='ES', y error si pool vacío
    feat_bbox = {
        "properties": {"name": "Punto ES", "state": "Madrid", "type": "city"},
        "geometry": {"coordinates": [-3.70, 40.42]},
    }
    pt = _photon_geocode(
        "Punto ES",
        "https://photon.invalid",
        _mock_client(lambda _: httpx.Response(200, json={"features": ["bad", feat_bbox]})),
    )
    assert pt.label == "Punto ES, Madrid"

    with pytest.raises(FuelError):
        _photon_geocode(
            "Lejos",
            "https://photon.invalid",
            _mock_client(
                lambda _: httpx.Response(
                    200,
                    json={
                        "features": [
                            {
                                "properties": {"countrycode": "US", "name": "Far"},
                                "geometry": {"coordinates": [-74.0, 40.7]},
                            }
                        ]
                    },
                )
            ),
        )
    with pytest.raises(FuelError):
        _photon_geocode(
            "Fallo",
            "https://photon.invalid",
            _mock_client(lambda _: httpx.Response(503)),
        )

    # _valhalla_public_route: sin trip, incompleta, ferry maneuver y sin shape
    pts = [GeoPoint(lat=40.42, lon=-3.70), GeoPoint(lat=39.47, lon=-0.38)]
    for body in (
        {},
        {"trip": {"summary": {}, "legs": []}},
        {
            "trip": {
                "summary": {},
                "legs": [{"maneuvers": ["bad", {"travel_type": "ferry"}], "shape": ""}],
            }
        },
        {"trip": {"summary": {}, "legs": [{"maneuvers": [], "shape": ""}]}},
    ):
        with pytest.raises(FuelError):
            _valhalla_public_route(
                pts,
                "https://val.invalid",
                _mock_client(lambda _, b=body: httpx.Response(200, json=b)),
            )

    # _valhalla_route_with_stop: waypoints + errores 429/400/ferry/incompleta
    st = StationCandidate(
        station_id="st-1",
        rotulo="Test",
        municipality="Tarancón",
        province="CUENCA",
        lat=40.0,
        lon=-2.0,
        fuel_type="G95E5",
        price_eur_l=Decimal("1.45"),
        distance_from_origin_km=Decimal("150.0"),
        route_progress=Decimal("0.5"),
        extra_km=Decimal("0.5"),
        extra_min=Decimal("1.0"),
    )
    wp = GeoPoint(lat=40.1, lon=-2.5)
    with pytest.raises(_ValhallaRateLimitedError):
        _valhalla_route_with_stop(
            pts[0],
            st,
            pts[1],
            [wp],
            "https://val.invalid",
            _mock_client(lambda _: httpx.Response(429)),
        )
    for fn in (
        lambda _: httpx.Response(400),
        lambda _: httpx.Response(200, json={}),
        lambda _: httpx.Response(200, json={"trip": {"summary": {}, "legs": []}}),
        lambda _: httpx.Response(
            200, json={"trip": {"summary": {"has_ferry": True}, "legs": [{}]}}
        ),
        lambda _: httpx.Response(503),
    ):
        with pytest.raises(FuelError):
            _valhalla_route_with_stop(
                pts[0], st, pts[1], [wp], "https://val.invalid", _mock_client(fn)
            )

    # _ors_geocode / _ors_route / _run_ors_miteco_fallback
    with pytest.raises(FuelError):
        _ors_geocode("X", "k", _mock_client(lambda _: httpx.Response(503)))

    def _ors_handler(req: httpx.Request) -> httpx.Response:
        if "geocode" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-3.70, 40.42]},
                            "properties": {"label": "Origen"},
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "properties": {"summary": {"distance": 100000, "duration": 3600}},
                        "geometry": {"coordinates": [[-3.70, 40.42], [-3.00, 40.42]]},
                    }
                ]
            },
        )

    assert _ors_route(pts, "k", _mock_client(_ors_handler))[0] == Decimal("100.00")

    class _FakeMiteco:
        def fetch_stations_for_corridor(self, *_: Any, **__: Any) -> MitecoFetchResult:
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="s1",
                        rotulo="Plenoil",
                        municipality="Tarancón",
                        province="CUENCA",
                        address="A-3",
                        schedule="24H",
                        margen="D",
                        lat=40.42,
                        lon=-3.35,
                        prices={"G95E5": Decimal("1.419")},
                    )
                ],
                source="miteco_provincial",
                degraded_mode=False,
                data_freshness=datetime.now(UTC),
                warnings=[],
            )

    res_ors, _ = _run_ors_miteco_fallback(
        request=FuelRouteRequest(
            origin="Madrid",
            destination="Tarancón",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
        ),
        ors_api_key="fake-key",
        db=LocalDatabase(tmp_path / "ors.db"),
        miteco_client=_FakeMiteco(),  # type: ignore[arg-type]
        ors_http_client=_mock_client(_ors_handler),
        expand_http_client=None,
        initial_warnings=[],
    )
    assert res_ors.degraded_mode is True
    assert "ors+" in res_ors.source
