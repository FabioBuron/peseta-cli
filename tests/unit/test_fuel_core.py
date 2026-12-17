"""Tests unitarios del motor determinista de carburantes, deep links y parser de Maps."""

from decimal import Decimal

import pytest

from peseta_core.data import load_demo_profile
from peseta_core.fuel import (
    APPLE_MAPS_MULTISTOP_WARNING,
    FuelError,
    FuelRouteRequest,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    build_apple_maps_dir_url,
    build_google_maps_dir_url,
    normalize_fuel_type,
    optimize_fuel_stops,
    parse_maps_url,
)

pytestmark = pytest.mark.unit


def test_fuel_type_normalization_and_validation() -> None:
    """Normaliza alias habituales y rechaza combustibles desconocidos."""
    assert normalize_fuel_type("95") == "G95E5"
    assert normalize_fuel_type("Gasolina 95 E5") == "G95E5"
    assert normalize_fuel_type("diésel") == "GOA"
    assert normalize_fuel_type("GOA+") == "GOA_PLUS"
    assert normalize_fuel_type("autogas") == "GLP"
    with pytest.raises(FuelError):
        normalize_fuel_type("queroseno")

    with pytest.raises(ValueError):
        FuelRouteRequest(fuel_type="G95E5")


def test_optimizer_net_cost_autonomy_and_deep_links() -> None:
    """Calcula coste neto real, filtra por autonomía y genera deep links con aviso Apple."""
    origin = GeoPoint(lat=40.416775, lon=-3.703790, label="Madrid")
    dest = GeoPoint(lat=39.469907, lon=-0.376288, label="Valencia")
    cands = [
        StationCandidate(
            station_id="SAME",
            rotulo="ESTACIÓN SENTIDO MARCHA",
            municipality="Motilla",
            province="Cuenca",
            lat=39.5612,
            lon=-1.9124,
            price_eur_l=Decimal("1.449"),
            route_progress=Decimal("0.50"),
            distance_from_origin_km=Decimal("178.0"),
            extra_km=Decimal("0.6"),
            extra_min=Decimal("1.5"),
        ),
        StationCandidate(
            station_id="OPP",
            rotulo="ESTACIÓN SENTIDO CONTRARIO",
            municipality="Honrubia",
            province="Cuenca",
            lat=39.6120,
            lon=-2.2815,
            price_eur_l=Decimal("1.439"),
            route_progress=Decimal("0.43"),
            distance_from_origin_km=Decimal("155.0"),
            extra_km=Decimal("11.8"),
            extra_min=Decimal("9.5"),
        ),
        StationCandidate(
            station_id="FAR",
            rotulo="FUERA DE RANGO",
            municipality="Requena",
            province="Valencia",
            lat=39.4872,
            lon=-1.1023,
            price_eur_l=Decimal("1.350"),
            route_progress=Decimal("0.80"),
            distance_from_origin_km=Decimal("285.0"),
            extra_km=Decimal("0.5"),
            extra_min=Decimal("1.0"),
        ),
    ]

    result = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("355.0"),
        base_duration_min=Decimal("212.0"),
        liters_to_refuel=Decimal("45.0"),
        consumption_l_per_100km=Decimal("6.5"),
        remaining_range_km=Decimal("280.0"),
        candidates=cands,
    )

    assert result.best_stop is not None
    assert result.best_stop.station_id == "SAME"
    assert [s.station_id for s in result.stops] == ["SAME", "OPP"]
    assert result.best_stop.net_cost_eur < result.stops[1].net_cost_eur
    assert "waypoints=39.561200%2C-1.912400" in result.best_stop.google_maps_url
    assert "+to:39.469907%2C-0.376288" in result.best_stop.apple_maps_url
    assert APPLE_MAPS_MULTISTOP_WARNING in result.warnings

    g_url = build_google_maps_dir_url(origin, dest, GeoPoint(lat=39.5612, lon=-1.9124))
    a_url, a_warn = build_apple_maps_dir_url(origin, dest, GeoPoint(lat=39.5612, lon=-1.9124))
    assert "travelmode=driving" in g_url
    assert "maps.apple.com" in a_url
    assert a_warn == APPLE_MAPS_MULTISTOP_WARNING


def test_parse_maps_url_formats_and_actionable_errors() -> None:
    """Soporta formatos Google/Apple Maps y falla con claridad en consent/sin origen."""
    g_api = parse_maps_url(
        "https://www.google.com/maps/dir/?api=1&origin=Madrid&destination=Valencia&waypoints=Cuenca"
    )
    assert g_api.provider == "google_maps"
    assert g_api.origin == "Madrid"
    assert g_api.destination == "Valencia"
    assert g_api.waypoints == ["Cuenca"]

    g_path = parse_maps_url(
        "https://www.google.es/maps/dir/Madrid,+España/Tarancón/Valencia/@39.8,-2.1,8z/data=!3m1"
    )
    assert g_path.origin == "Madrid, España"
    assert g_path.waypoints == ["Tarancón"]
    assert g_path.destination == "Valencia"

    apple = parse_maps_url(
        "https://maps.apple.com/?saddr=Madrid&daddr=Motilla+del+Palancar+to:Valencia"
    )
    assert apple.provider == "apple_maps"
    assert apple.origin == "Madrid"
    assert apple.waypoints == ["Motilla del Palancar"]
    assert apple.destination == "Valencia"
    assert APPLE_MAPS_MULTISTOP_WARNING in apple.warnings

    # Errores accionables
    with pytest.raises(MapUrlParseError, match="--from"):
        parse_maps_url("https://consent.google.com/m?continue=https://maps.google.com")

    with pytest.raises(MapUrlParseError, match="origen"):
        parse_maps_url("https://www.google.com/maps/dir//Valencia")

    with pytest.raises(MapUrlParseError, match="--from"):
        parse_maps_url("https://maps.apple.com/?saddr=Mi+Ubicaci%C3%B3n&daddr=Valencia")

    with pytest.raises(MapUrlParseError):
        parse_maps_url("https://maps.app.goo.gl/xyz123")


def test_demo_json_fuel_scenario() -> None:
    """El escenario fuel_demo de demo.json selecciona la parada en sentido de marcha."""
    demo = load_demo_profile()
    assert demo.fuel_demo is not None
    scen = demo.fuel_demo
    res = optimize_fuel_stops(
        origin=scen.origin,
        destination=scen.destination,
        fuel_type=scen.fuel_type,
        base_distance_km=scen.base_distance_km,
        base_duration_min=scen.base_duration_min,
        liters_to_refuel=scen.liters_to_refuel,
        consumption_l_per_100km=scen.consumption_l_per_100km,
        remaining_range_km=scen.remaining_range_km,
        candidates=scen.candidates,
    )
    assert res.best_stop is not None
    assert res.best_stop.station_id == "MITECO-16001"
    assert all(s.station_id != "MITECO-46005" for s in res.stops)
