"""Tests unitarios de URLs de Google/Apple Maps, anti-SSRF, avoid=tolls y cero PII."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.ev_chargers import EvChargersFetchResult, RawEvCharger
from peseta_cli.clients.maps_resolver import resolve_short_maps_url
from peseta_cli.clients.miteco import MitecoFetchResult, MitecoStation
from peseta_cli.mcp.server import (
    find_nearby_fuel,
    optimize_fuel_route,
)
from peseta_cli.mcp.server import (
    optimize_ev_route as mcp_optimize_ev_route,
)
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import EvChargerCandidate, optimize_ev_route
from peseta_core.fuel import (
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    build_apple_maps_dir_url,
    build_apple_maps_multistop_url,
    build_google_maps_dir_url,
    build_google_maps_multistop_url,
    build_toll_notices,
    is_google_maps_url,
    is_street_address_like,
    optimize_fuel_multistop,
    optimize_fuel_stops,
    parse_google_maps_url,
    sanitize_maps_location_label,
    unwrap_google_consent_url,
)
from peseta_core.privacy import assert_no_pii

runner = CliRunner()


def _valhalla_mock(
    *,
    has_toll_when_allowed: bool = True,
) -> httpx.MockTransport:
    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        avoid = body.get("costing_options", {}).get("auto", {}).get("use_tolls") == 0
        locs = body["locations"]
        p0 = locs[0]
        p1 = locs[-1]
        lat0, lon0 = float(p0["lat"]), float(p0["lon"])
        lat1, lon1 = float(p1["lat"]), float(p1["lon"])
        toll_flag = False if avoid else has_toll_when_allowed
        # Encoded polyline with 2 points (precision 6)
        coords = [(lat0, lon0), (lat1, lon1)]

        def _enc(pts: list[tuple[float, float]]) -> str:
            out: list[str] = []
            prev_lat = 0
            prev_lon = 0
            for lat, lon in pts:
                ilat = round(lat * 1e6)
                ilon = round(lon * 1e6)
                for val in (ilat - prev_lat, ilon - prev_lon):
                    v = ~(val << 1) if val < 0 else (val << 1)
                    while v >= 0x20:
                        out.append(chr((0x20 | (v & 0x1F)) + 63))
                        v >>= 5
                    out.append(chr(v + 63))
                prev_lat, prev_lon = ilat, ilon
            return "".join(out)

        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {
                        "length": 92.4 if not avoid else 98.1,
                        "time": 3840 if not avoid else 4260,
                        "has_toll": toll_flag,
                    },
                    "legs": [
                        {
                            "shape": _enc(coords),
                            "maneuvers": [
                                {
                                    "length": 20.0,
                                    "toll": toll_flag,
                                    "street_names": ["AP-6"] if toll_flag else ["N-122"],
                                }
                            ],
                        }
                    ],
                }
            },
        )

    return httpx.MockTransport(_handler)


class _StubMiteco:
    def __init__(self, stations: list[MitecoStation] | None = None) -> None:
        self._stations = stations or [
            MitecoStation(
                station_id="SYN-1",
                rotulo="PLENERGY",
                municipality="Peñafiel",
                province="Valladolid",
                address="Ctra. N-122 km 308",
                schedule="L-D: 24H",
                lat=41.600,
                lon=-4.118,
                margen="D",
                prices={"G95E5": Decimal("1.419"), "GOA": Decimal("1.359")},
            ),
            MitecoStation(
                station_id="SYN-2",
                rotulo="REPSOL",
                municipality="Aranda de Duero",
                province="Burgos",
                address="Av. Castilla 10",
                schedule="L-D: 24H",
                lat=41.668,
                lon=-3.695,
                margen="I",
                prices={"G95E5": Decimal("1.529"), "GOA": Decimal("1.479")},
            ),
        ]

    def fetch_stations_for_corridor(
        self,
        _polyline: object,
        _fuel_type: str,
        *,
        offline: bool = False,
    ) -> MitecoFetchResult:
        del offline
        return MitecoFetchResult(
            stations=self._stations,
            source="miteco_mock",
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            degraded_mode=False,
            warnings=[],
        )


class _StubEvChargers:
    def fetch_chargers_for_corridor(
        self,
        _polyline: object,
        *,
        corridor_radius_m: int = 10_000,
        min_power_kw: int = 50,
        offline: bool = False,
    ) -> EvChargersFetchResult:
        del corridor_radius_m, min_power_kw, offline
        return EvChargersFetchResult(
            chargers=[
                RawEvCharger(
                    charger_id="EV-SYN-1",
                    name="Zunder Área Ejemplo",
                    operator="Zunder",
                    municipality="Peñafiel",
                    province="Valladolid",
                    address="N-122 km 309",
                    lat=41.602,
                    lon=-4.112,
                    max_power_kw=Decimal("180"),
                    connector_type="CCS2",
                    available_connectors=4,
                    total_connectors=4,
                    status="AVAILABLE",
                    price_eur_kwh=Decimal("0.55"),
                    price_source="reve_live",
                )
            ],
            source="reve_mock",
            data_freshness=datetime(2026, 12, 23, tzinfo=UTC),
            degraded_mode=False,
            warnings=[],
        )


def test_is_google_maps_url_positive_and_negative() -> None:
    assert is_google_maps_url("https://maps.app.goo.gl/ejemploRuta") is True
    assert is_google_maps_url("https://goo.gl/maps/ejemplo123") is True
    assert is_google_maps_url("https://www.google.com/maps/dir/Palencia/Madrid") is True
    assert is_google_maps_url("https://www.google.es/maps/place/Madrid/@40.41,-3.70,12z") is True
    assert is_google_maps_url("https://maps.google.com/?q=41.99,-4.54") is True
    assert (
        is_google_maps_url("https://consent.google.com/m?continue=https://maps.google.com") is True
    )

    assert is_google_maps_url("https://maps.apple.com/?saddr=Palencia&daddr=Madrid") is False
    assert is_google_maps_url("https://goo.gl/notmaps") is False
    assert is_google_maps_url("https://www.google.com/search?q=palencia") is False
    assert is_google_maps_url("http://maps.app.goo.gl/insecure") is False
    assert is_google_maps_url("https://maps.google.com.evil.example/maps/dir/A/B") is False
    assert is_google_maps_url("https://127.0.0.1/maps/dir/A/B") is False
    assert is_google_maps_url("file:///etc/passwd") is False
    assert is_google_maps_url("Palencia") is False
    assert is_google_maps_url("41.9951,-4.5442") is False


def test_unwrap_google_consent_url_and_open_redirect_protection() -> None:
    target = "https://www.google.com/maps/dir/Palencia/Aranda+de+Duero"
    once = f"https://consent.google.com/m?continue={quote(target, safe='')}"
    unwrapped, did = unwrap_google_consent_url(once)
    assert unwrapped == target
    assert did is True

    twice = f"https://consent.google.es/m?continue={quote(once, safe='')}"
    unwrapped2, did2 = unwrap_google_consent_url(twice)
    assert unwrapped2 == target
    assert did2 is True

    # > 3 niveles -> MapUrlParseError
    lvl3 = f"https://consent.google.com/m?continue={quote(twice, safe='')}"
    lvl4 = f"https://consent.google.com/m?continue={quote(lvl3, safe='')}"
    with pytest.raises(MapUrlParseError, match="anidadas"):
        unwrap_google_consent_url(lvl4, max_depth=3)

    # Open redirect fuera de allowlist -> MapUrlParseError
    evil = "https://consent.google.com/m?continue=https%3A%2F%2Fevil.example%2Fssrf"
    with pytest.raises(MapUrlParseError):
        unwrap_google_consent_url(evil)


def test_parse_google_maps_url_all_formats_and_no_11b1_false_positive() -> None:
    # 1. Móvil con !3d<lat>!4d<lon> (lat primero) y !2m1!11b1 (eco-routing, NO evitar peajes)
    mobile_url = (
        "https://www.google.com/maps/dir/C.+Ejemplo+Privado,+12/Aranda+de+Duero/"
        "data=!4m16!4m15!1m5!1m4!1s0x1:0x2!8m2!3d42.0101!4d-4.5302"
        "!1m5!1m4!1s0x3:0x4!8m2!3d41.6692!4d-3.6902!2m1!11b1!3e0?utm_source=mstt_0"
    )
    parsed_mob = parse_google_maps_url(mobile_url)
    assert parsed_mob.kind == "route"
    assert parsed_mob.provider == "google_maps"
    assert parsed_mob.origin == "C. Ejemplo Privado, 12"
    assert parsed_mob.destination == "Aranda de Duero"
    assert parsed_mob.origin_coords == pytest.approx((42.0101, -4.5302))
    assert parsed_mob.destination_coords == pytest.approx((41.6692, -3.6902))
    assert parsed_mob.avoid_tolls is None

    # 2. Protobuf !2m2!1b1!2b1 -> avoid_tolls=True
    tolls_pb = (
        "https://www.google.com/maps/dir/Palencia/Madrid/"
        "data=!4m14!4m13!1m5!1m1!1s0x1!2m2!1d-4.5288!2d42.0096"
        "!1m5!1m1!1s0x2!2m2!1d-3.7038!2d40.4168!2m2!1b1!2b1!3e0"
    )
    parsed_web = parse_google_maps_url(tolls_pb)
    assert parsed_web.origin_coords == pytest.approx((42.0096, -4.5288))
    assert parsed_web.destination_coords == pytest.approx((40.4168, -3.7038))
    assert parsed_web.avoid_tolls is True

    # 3. Formato oficial API (?api=1) con avoid=tolls y waypoints
    api_url = (
        "https://www.google.com/maps/dir/?api=1&origin=42.01,-4.53"
        "&destination=40.42,-3.70&waypoints=Valladolid|Segovia&avoid=highways,tolls"
    )
    parsed_api = parse_google_maps_url(api_url)
    assert parsed_api.kind == "route"
    assert parsed_api.origin_coords == pytest.approx((42.01, -4.53))
    assert parsed_api.destination_coords == pytest.approx((40.42, -3.70))
    assert parsed_api.waypoints == ["Valladolid", "Segovia"]
    assert parsed_api.avoid_tolls is True

    # dirflg=t
    dirflg_url = "https://maps.google.com/?saddr=Palencia&daddr=Madrid&dirflg=t"
    assert parse_google_maps_url(dirflg_url).avoid_tolls is True

    # 4. Móvil sin origen ("Mi ubicación" o //Destino)
    no_origin_slash = (
        "https://www.google.com/maps/dir//Aranda+de+Duero/"
        "data=!4m9!4m8!1m0!1m5!1m1!1s0x1!2m2!1d-3.6902!2d41.6692!3e0"
    )
    parsed_no_orig = parse_google_maps_url(no_origin_slash)
    assert parsed_no_orig.kind == "route"
    assert parsed_no_orig.origin is None
    assert parsed_no_orig.destination == "Aranda de Duero"
    assert parsed_no_orig.destination_coords == pytest.approx((41.6692, -3.6902))

    no_origin_lbl = "https://www.google.com/maps/dir/Mi+ubicaci%C3%B3n/Madrid"
    assert parse_google_maps_url(no_origin_lbl).origin is None

    # 5. Pin / place: !3d!4d tiene prioridad sobre @lat,lon del viewport
    place_url = (
        "https://www.google.com/maps/place/Estaci%C3%B3n+de+Atocha/@40.4000,-3.6800,15z/"
        "data=!4m6!3m5!1s0x1:0x2!8m2!3d40.4065!4d-3.6895"
    )
    parsed_place = parse_google_maps_url(place_url)
    assert parsed_place.kind == "place"
    assert parsed_place.place == "Estación de Atocha"
    assert parsed_place.place_coords == pytest.approx((40.4065, -3.6895))

    # Pin / search y ?q=lat,lon
    search_url = "https://www.google.com/maps/search/?api=1&query=41.6523,-4.7245"
    parsed_search = parse_google_maps_url(search_url)
    assert parsed_search.kind == "place"
    assert parsed_search.place_coords == pytest.approx((41.6523, -4.7245))

    q_url = "https://maps.google.com/?q=41.9951,-4.5442"
    assert parse_google_maps_url(q_url).place_coords == pytest.approx((41.9951, -4.5442))

    # Consent unwrapped end-to-end
    consent_url = f"https://consent.google.com/m?continue={quote(api_url, safe='')}"
    parsed_consent = parse_google_maps_url(consent_url)
    assert parsed_consent.consent_unwrapped is True
    assert parsed_consent.avoid_tolls is True

    # Apple Maps ruta y pin
    apple_route = parse_google_maps_url(
        "https://maps.apple.com/?saddr=Palencia&daddr=Valladolid+to:Madrid&avoid=tolls"
    )
    assert apple_route.provider == "apple_maps"
    assert apple_route.kind == "route"
    assert apple_route.waypoints == ["Valladolid"]
    assert apple_route.avoid_tolls is True

    apple_pin = parse_google_maps_url("https://maps.apple.com/?ll=42.0096,-4.5288&q=Palencia")
    assert apple_pin.kind == "place"
    assert apple_pin.place_coords == pytest.approx((42.0096, -4.5288))


def test_resolver_prefers_head_falls_back_on_405_and_blocks_ssrf() -> None:
    methods: list[str] = []

    def _chain_handler(req: httpx.Request) -> httpx.Response:
        methods.append(req.method)
        if req.url.host == "maps.app.goo.gl" and req.url.path == "/hop1":
            return httpx.Response(302, headers={"Location": "https://goo.gl/maps/hop2"})
        if req.url.host == "goo.gl" and req.url.path == "/maps/hop2":
            if req.method == "HEAD":
                return httpx.Response(405)
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://consent.google.com/m?continue="
                        "https%3A%2F%2Fwww.google.com%2Fmaps%2Fdir%2FPalencia%2FMadrid"
                    )
                },
            )
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(_chain_handler)) as client:
        resolved = resolve_short_maps_url("https://maps.app.goo.gl/hop1", http_client=client)
        assert resolved == "https://www.google.com/maps/dir/Palencia/Madrid"
        assert methods == ["HEAD", "HEAD", "GET"]

    # Bloqueo anti-SSRF en redirect Location
    for evil_target in (
        "https://evil.example/payload",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "http://www.google.com/maps/dir/Palencia/Madrid",
    ):
        with (
            httpx.Client(
                transport=httpx.MockTransport(
                    lambda _r, loc=evil_target: httpx.Response(302, headers={"Location": loc})
                )
            ) as client,
            pytest.raises(MapUrlParseError),
        ):
            resolve_short_maps_url("https://maps.app.goo.gl/bad", http_client=client)

    # Timeout -> MapUrlParseError limpio
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    with (
        httpx.Client(transport=httpx.MockTransport(_timeout)) as client,
        pytest.raises(MapUrlParseError, match="No se pudo expandir"),
    ):
        resolve_short_maps_url("https://maps.app.goo.gl/slow", http_client=client)


def test_avoid_tolls_param_in_google_and_apple_output_urls() -> None:
    o = GeoPoint(lat=42.01, lon=-4.53, label="Palencia")
    d = GeoPoint(lat=41.67, lon=-3.69, label="Aranda")
    s1 = GeoPoint(lat=41.60, lon=-4.12, label="Peñafiel")

    assert "avoid=tolls" not in build_google_maps_dir_url(o, d, s1)
    assert "avoid=tolls" in build_google_maps_dir_url(o, d, s1, avoid_tolls=True)
    assert "avoid=tolls" not in build_google_maps_multistop_url(o, d, (s1,), avoid_tolls=False)
    assert "&avoid=tolls" in build_google_maps_multistop_url(o, d, (s1,), avoid_tolls=True)

    a_off, _ = build_apple_maps_dir_url(o, d, s1, avoid_tolls=False)
    a_on, _ = build_apple_maps_dir_url(o, d, s1, avoid_tolls=True)
    assert "avoid=tolls" not in a_off
    assert a_on.endswith("&avoid=tolls")
    a_ms_on, _ = build_apple_maps_multistop_url(o, o, (s1, d), avoid_tolls=True)
    assert a_ms_on.endswith("&avoid=tolls")

    # Combustión 1 parada, multi-parada y EV con y sin avoid_tolls
    fuel_cand = StationCandidate(
        station_id="S1",
        rotulo="PLENERGY",
        municipality="Peñafiel",
        province="Valladolid",
        address="N-122",
        schedule="24H",
        lat=41.60,
        lon=-4.12,
        price_eur_l=Decimal("1.40"),
        route_progress=Decimal("0.5"),
        distance_from_origin_km=Decimal("45"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    f_off = optimize_fuel_stops(
        origin=o,
        destination=d,
        fuel_type="G95E5",
        base_distance_km=Decimal("90"),
        base_duration_min=Decimal("60"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[fuel_cand],
        avoid_tolls=False,
    )
    assert f_off.best_stop is not None
    assert "avoid=tolls" not in f_off.best_stop.google_maps_url
    assert "avoid=tolls" not in f_off.best_stop.apple_maps_url

    f_on = optimize_fuel_stops(
        origin=o,
        destination=d,
        fuel_type="G95E5",
        base_distance_km=Decimal("90"),
        base_duration_min=Decimal("60"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[fuel_cand],
        avoid_tolls=True,
        round_trip=True,
        round_trip_turnaround=d,
    )
    assert f_on.best_stop is not None
    assert "avoid=tolls" in f_on.best_stop.google_maps_url
    assert "avoid=tolls" in f_on.best_stop.apple_maps_url

    # Multi-parada combustión
    cands_ms = [
        fuel_cand.model_copy(
            update={"station_id": "M1", "distance_from_origin_km": Decimal("180"), "lat": 41.2}
        ),
        fuel_cand.model_copy(
            update={
                "station_id": "M2",
                "distance_from_origin_km": Decimal("460"),
                "lat": 40.5,
                "price_eur_l": Decimal("1.35"),
            }
        ),
    ]
    ms_res = optimize_fuel_multistop(
        origin=o,
        destination=d,
        fuel_type="G95E5",
        base_distance_km=Decimal("700"),
        base_duration_min=Decimal("420"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("60"),
        candidates=cands_ms,
        avoid_tolls=True,
    )
    assert ms_res.google_maps_itinerary_url and "avoid=tolls" in ms_res.google_maps_itinerary_url
    assert ms_res.apple_maps_itinerary_url and "avoid=tolls" in ms_res.apple_maps_itinerary_url

    # EV con avoid_tolls
    ev_cand = EvChargerCandidate(
        charger_id="EV1",
        name="Zunder Ejemplo",
        operator="Zunder",
        municipality="Peñafiel",
        province="Valladolid",
        address="N-122",
        lat=41.60,
        lon=-4.12,
        max_power_kw=Decimal("180"),
        connector_type="CCS2",
        available_connectors=4,
        total_connectors=4,
        status="AVAILABLE",
        price_eur_kwh=Decimal("0.55"),
        price_source="reve_live",
        route_progress=Decimal("0.5"),
        distance_from_origin_km=Decimal("180"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    ev_on = optimize_ev_route(
        origin=o,
        destination=d,
        base_distance_km=Decimal("360"),
        base_duration_min=Decimal("210"),
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("17"),
        potencia_max_dc_kw=Decimal("150"),
        candidates=[ev_cand],
        soc_inicial_pct=Decimal("80"),
        margen_llegada_pct=Decimal("15"),
        avoid_tolls=True,
    )
    assert ev_on.best_stop is not None
    assert "avoid=tolls" in ev_on.best_stop.google_maps_url
    assert "avoid=tolls" in ev_on.best_stop.apple_maps_url

    # Notices actualizados preservando "Evitar peajes"
    assump_ok, _ = build_toll_notices(
        avoid_tolls=True, has_toll=False, toll_km=Decimal("0"), toll_roads=[]
    )
    assert any("avoid=tolls" in a and "Evitar peajes" in a for a in assump_ok)
    assump_none, _ = build_toll_notices(
        avoid_tolls=True, has_toll=None, toll_km=None, toll_roads=[]
    )
    assert any("avoid=tolls" in a for a in assump_none)


def test_street_address_sanitization_and_zero_pii_in_sqlite(tmp_path: Path) -> None:
    assert is_street_address_like("C. Ejemplo Privado, 12") is True
    assert is_street_address_like("Calle Mayor, 4") is True
    assert is_street_address_like("Aranda de Duero") is False
    assert (
        sanitize_maps_location_label("C. Ejemplo Privado, 12", fallback="Origen (Maps)")
        == "Origen (Maps)"
    )
    assert (
        sanitize_maps_location_label("Aranda de Duero", fallback="Destino (Maps)")
        == "Aranda de Duero"
    )

    short_url = "https://maps.app.goo.gl/ejemploRutaPriv"
    expanded = (
        "https://www.google.com/maps/dir/C.+Ejemplo+Privado,+12/Aranda+de+Duero/"
        "data=!4m16!4m15!1m5!1m4!1s0x1:0x2!8m2!3d42.0101!4d-4.5302"
        "!1m5!1m4!1s0x3:0x4!8m2!3d41.6692!4d-3.6902!2m1!11b1!3e0"
    )
    db_path = tmp_path / "pii_check.db"
    db = LocalDatabase(db_path)
    geo_called = False

    def _fail_geo(_req: httpx.Request) -> httpx.Response:
        nonlocal geo_called
        geo_called = True
        return httpx.Response(500)

    with (
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(302, headers={"Location": expanded})
            )
        ) as exp_client,
        httpx.Client(transport=_valhalla_mock()) as val_client,
        httpx.Client(transport=httpx.MockTransport(_fail_geo)) as geo_client,
    ):
        fuel_bundle = run_fuel_optimization(
            maps_url=short_url,
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            include_qr=False,
            use_profile=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=val_client,
            geocoder_url="https://geo.invalid",
            geocoder_http_client=geo_client,
            expand_http_client=exp_client,
        )
        assert not geo_called, "Embedded !3d!4d coords must bypass geocoder"
        assert fuel_bundle.result.origin.label == "Origen (Maps)"
        assert fuel_bundle.result.destination.label == "Aranda de Duero"
        assert fuel_bundle.result.avoid_tolls is False
        fuel_json = fuel_bundle.result.model_dump_json()
        assert_no_pii(fuel_json)
        assert "ejemploRutaPriv" not in fuel_json
        assert "Ejemplo Privado" not in fuel_json

        # EV + inherit avoid_tolls=True from URL
        expanded_tolls = expanded.replace("!2m1!11b1!3e0", "!2m1!2b1!3e0")
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(302, headers={"Location": expanded_tolls})
            )
        ) as exp_tolls:
            ev_bundle = run_ev_route_optimization(
                maps_url=short_url,
                bateria_kwh=Decimal("60"),
                include_qr=False,
                use_profile=False,
                db=db,
                chargers_client=_StubEvChargers(),  # type: ignore[arg-type]
                valhalla_url="https://val.invalid",
                valhalla_http_client=val_client,
                geocoder_url="https://geo.invalid",
                geocoder_http_client=geo_client,
                expand_http_client=exp_tolls,
            )
        assert ev_bundle.result.avoid_tolls is True
        ev_json = ev_bundle.result.model_dump_json()
        assert_no_pii(ev_json)
        assert "Ejemplo Privado" not in ev_json
        assert "ejemploRutaPriv" not in ev_json

    raw_db = db_path.read_bytes().decode("utf-8", errors="ignore")
    assert "ejemploRutaPriv" not in raw_db
    assert "maps.app.goo.gl" not in raw_db
    assert "Ejemplo Privado" not in raw_db


def test_service_2arg_pin_mobile_no_origin_nearby_and_con_peajes_override(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "modes.db")
    pin_url = (
        "https://www.google.com/maps/place/Aranda+de+Duero/@41.66,-3.69,13z/"
        "data=!4m6!3m5!1s0x1:0x2!8m2!3d41.6692!4d-3.6902"
    )
    no_orig_tolls = (
        "https://www.google.com/maps/dir//Aranda+de+Duero/"
        "data=!4m9!4m8!1m0!1m5!1m1!1s0x1!2m2!1d-3.6902!2d41.6692!2m1!2b1!3e0"
    )
    with httpx.Client(transport=_valhalla_mock()) as val_client:
        # 2-arg with pin URLs
        b_pin = run_fuel_optimization(
            origin="42.01,-4.53",
            destination=pin_url,
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            include_qr=False,
            use_profile=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=val_client,
        )
        assert b_pin.result.destination.label == "Aranda de Duero"

        # 2-arg with origin-less mobile route + --con-peajes overriding URL !2b1
        b_override = run_fuel_optimization(
            origin="42.01,-4.53",
            destination=no_orig_tolls,
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            avoid_tolls=False,
            include_qr=False,
            use_profile=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
            valhalla_url="https://val.invalid",
            valhalla_http_client=val_client,
        )
        assert b_override.result.avoid_tolls is False

        # 1-arg origin-less mobile route without profile CP -> MapUrlParseError
        with pytest.raises(MapUrlParseError, match="Mi ubicación"):
            run_fuel_optimization(
                maps_url=no_orig_tolls,
                fuel_type="G95E5",
                use_profile=False,
                db=db,
                miteco_client=_StubMiteco(),  # type: ignore[arg-type]
                valhalla_url="https://val.invalid",
                valhalla_http_client=val_client,
            )

        # nearby fuel with pin URL (no geocoder needed)
        nb = run_nearby_fuel(
            location_query=pin_url,
            fuel_type="G95E5",
            radius_km=Decimal("20"),
            include_qr=False,
            use_profile=False,
            db=db,
            miteco_client=_StubMiteco(),  # type: ignore[arg-type]
        )
        assert nb.result.location.label == "Aranda de Duero"
        assert nb.result.candidate_count >= 1


def test_cli_and_mcp_maps_url_exit_2_on_ssrf_and_demo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli.db"))

    # Anti-SSRF -> exit 2 (human and --json, no traceback)
    for args in (
        ["ruta", "https://evil.example/maps/dir/A/B"],
        ["ruta", "http://127.0.0.1/maps/dir/A/B", "--json"],
        ["ruta", "--ev", "--bateria-kwh", "60", "https://169.254.169.254/latest", "--json"],
        ["ruta", "cerca", "https://evil.example/pin", "--json"],
        ["ruta", "https://www.google.com/maps/dir//Aranda+de+Duero", "--json"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 2, f"Expected exit 2 for {args}, got {res.exit_code}: {res.output}"
        assert "Traceback" not in res.output

    # MCP demo & conflict validation
    f_mcp = optimize_fuel_route(demo=True)
    assert f_mcp["degraded_mode"] is False
    ev_mcp = mcp_optimize_ev_route(demo=True)
    assert ev_mcp["degraded_mode"] is False
    nb_mcp = find_nearby_fuel(demo=True)
    assert nb_mcp["degraded_mode"] is False

    with pytest.raises(MapUrlParseError):
        find_nearby_fuel(
            location="Palencia",
            maps_url="https://www.google.com/maps/place/Madrid/@40.4,-3.7,12z",
        )
