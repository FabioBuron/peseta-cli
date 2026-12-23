"""Tests unitarios completos para multi-parada combustión DP, marcas y perfil SQLite v9."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

from peseta_cli.cli import _print_fuel_summary, app
from peseta_cli.clients.miteco import MitecoClient, MitecoFetchResult, MitecoStation
from peseta_cli.mcp.server import get_user_profile, optimize_fuel_route, save_user_profile
from peseta_cli.services.fuel import FuelOptimizationBundle, run_fuel_optimization
from peseta_cli.services.profile import configure_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui import PesetaApp
from peseta_core.fuel import (
    LOW_COST_BRANDS,
    MAJOR_BRANDS,
    FuelBrandConflictError,
    FuelBrandFilter,
    FuelError,
    FuelRouteOptimizationResult,
    GeoPoint,
    StationCandidate,
    apply_brand_filter,
    canonicalize_brand_name,
    classify_rotulo,
    normalize_rotulo,
    optimize_fuel_multistop,
    optimize_fuel_stops,
    validate_brand_filter,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.profile import PROFILE_FIELDS, ProfileSnapshot, UserProfile

pytestmark = pytest.mark.unit
runner = CliRunner()


def _st(
    station_id: str,
    rotulo: str,
    km: str,
    price: str,
    *,
    extra_km: str = "0.50",
    extra_min: str = "2.0",
    base_km: float = 900.0,
    municipality: str = "Localidad",
) -> StationCandidate:
    km_d = Decimal(km)
    prog = min(Decimal("1"), max(Decimal("0"), km_d / Decimal(str(base_km)))).quantize(
        Decimal("0.0001")
    )
    return StationCandidate(
        station_id=station_id,
        rotulo=rotulo,
        municipality=municipality,
        province="Provincia",
        address="Autovía A-4",
        schedule="24H",
        lat=36.7 + float(prog) * 6.5,
        lon=-4.4 + float(prog) * 1.5,
        price_eur_l=Decimal(price),
        route_progress=prog,
        distance_from_origin_km=km_d,
        extra_km=Decimal(extra_km),
        extra_min=Decimal(extra_min),
    )


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    out: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        lat_i = round(lat * 1_000_000)
        lon_i = round(lon * 1_000_000)
        for val in (lat_i - prev_lat, lon_i - prev_lon):
            v = ~(val << 1) if val < 0 else (val << 1)
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev_lat, prev_lon = lat_i, lon_i
    return "".join(out)


# ---------------------------------------------------------------------------
# Gas Station Problem DP
# ---------------------------------------------------------------------------


def test_multistop_zero_stops_shows_optional_alternatives() -> None:
    """Con depósito inicial suficiente y margen de llegada, devuelve 0 paradas + opcionales."""
    res = optimize_fuel_multistop(
        origin=GeoPoint(lat=40.4, lon=-3.7, label="Madrid"),
        destination=GeoPoint(lat=41.0, lon=-4.1, label="Segovia"),
        fuel_type="G95E5",
        base_distance_km=Decimal("90.00"),
        base_duration_min=Decimal("65.0"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        initial_fuel_pct=Decimal("80"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        candidates=[
            _st("S1", "REPSOL", "40", "1.550", base_km=90.0),
            _st("S2", "PETROPRIX", "55", "1.420", base_km=90.0),
        ],
    )
    assert res.is_multistop is False
    assert res.stops_required == 0
    assert res.total_liters_filled == Decimal("0.000")
    assert res.total_trip_net_cost_eur == Decimal("0.00")
    assert res.final_fuel_pct is not None and res.final_fuel_pct > Decimal("60")
    assert len(res.stops) == 2
    assert res.best_stop is not None and res.best_stop.rotulo == "PETROPRIX"


def test_legacy_single_stop_mode_remains_backward_compatible() -> None:
    """Sin depósito configurado mantiene exactamente el comportamiento legacy de 1 parada."""
    res = optimize_fuel_stops(
        origin=GeoPoint(lat=40.4, lon=-3.7, label="O"),
        destination=GeoPoint(lat=39.4, lon=-0.4, label="D"),
        fuel_type="G95E5",
        base_distance_km=Decimal("350.00"),
        base_duration_min=Decimal("210.0"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[
            _st("A", "MOEVE", "100", "1.600", extra_km="0.40", base_km=350.0),
            _st("B", "PLENERGY", "150", "1.450", extra_km="0.60", base_km=350.0),
        ],
    )
    assert res.is_multistop is False
    assert res.stops_required == 1
    assert res.tank_capacity_l is None
    assert res.total_liters_filled == Decimal("40")
    assert res.best_stop is not None and res.best_stop.station_id == "B"
    assert res.total_trip_net_cost_eur == res.best_stop.net_cost_eur


def test_malaga_bilbao_dp_optimal_refuel_strategies_and_exact_decimals() -> None:
    """Valida estrategia Khuller: echa lo justo si la 2.ª es más barata, llena si es más cara."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")

    # Caso A: 1.ª cara (1.70), 2.ª muy barata (1.35), 3.ª media (1.50)
    # 45 L, 6.8 L/100km, 40% inicio (18 L), 15% reserva (6.75 L), 15% llegada (6.75 L)
    # Alcance inicial hasta reserva: (18 - 6.75) / 0.068 = 165.4 km
    cands_expensive_first = [
        _st("ST1", "REPSOL", "120", "1.700", extra_km="0.00", extra_min="0.0", municipality="Jaén"),
        _st(
            "ST2",
            "PETROPRIX",
            "420",
            "1.350",
            extra_km="0.00",
            extra_min="0.0",
            municipality="Madrid",
        ),
        _st(
            "ST3",
            "MOEVE",
            "720",
            "1.500",
            extra_km="0.00",
            extra_min="0.0",
            municipality="Burgos",
        ),
    ]
    res_a = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("900.00"),
        base_duration_min=Decimal("520.0"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        candidates=cands_expensive_first,
    )
    assert res_a.is_multistop is True
    assert res_a.stops_required == 2
    assert [s.station_id for s in res_a.stops] == ["ST1", "ST2"]
    # En ST1 (cara) llega con ~9.84 L y solo echa lo justo para llegar a ST2 con 15% (6.75 L)
    assert res_a.stops[0].arrival_fuel_pct is not None
    assert res_a.stops[0].departure_fuel_pct is not None
    assert res_a.stops[0].departure_fuel_pct < Decimal("65")
    assert res_a.stops[1].arrival_fuel_pct is not None
    assert abs(res_a.stops[1].arrival_fuel_pct - Decimal("15.0")) <= Decimal("0.2")
    # Suma exacta Decimal de litros y costes
    assert sum((s.liters_filled or Decimal("0") for s in res_a.stops), Decimal("0")) == (
        res_a.total_liters_filled
    )
    assert sum((s.refuel_cost_eur for s in res_a.stops), Decimal("0.00")) == (
        res_a.total_trip_fuel_cost_eur
    )
    assert sum((s.net_cost_eur for s in res_a.stops), Decimal("0.00")) == (
        res_a.total_trip_net_cost_eur
    )
    assert res_a.google_maps_itinerary_url is not None
    assert "waypoints=" in res_a.google_maps_itinerary_url
    assert res_a.apple_maps_itinerary_url is not None
    assert "+to:" in res_a.apple_maps_itinerary_url

    # Caso B: 1.ª barata (1.35), 2.ª más cara (1.68) -> debe llenar 100% en ST1
    cands_cheap_first = [
        _st("C1", "PLENERGY", "120", "1.350", extra_km="0.00", extra_min="0.0"),
        _st("C2", "REPSOL", "520", "1.680", extra_km="0.00", extra_min="0.0"),
    ]
    res_b = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("900.00"),
        base_duration_min=Decimal("520.0"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        candidates=cands_cheap_first,
    )
    assert res_b.stops_required == 2
    assert res_b.stops[0].departure_fuel_pct == Decimal("100.0")
    assert res_b.final_fuel_pct is not None and res_b.final_fuel_pct >= Decimal("14.9")
    assert res_b.total_trip_fuel_cost_eur < res_a.total_trip_fuel_cost_eur


def test_glp_long_route_multistop_and_impossible_leg() -> None:
    """GLP 38 L / 8.5 L/100km en 900 km requiere 2-3 paradas; depósito mínimo falla con km."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")
    glp_stations = [
        _st(f"GLP-{i}", "REPSOL", str(km), price, extra_km="0.40")
        for i, (km, price) in enumerate(
            [
                (120, "0.950"),
                (300, "0.920"),
                (510, "0.890"),
                (700, "0.940"),
                (820, "0.960"),
            ]
        )
    ]
    res = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("900.00"),
        base_duration_min=Decimal("530.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        candidates=glp_stations,
    )
    assert res.is_multistop is True
    # 38 L * 0.85 / 8.5 = 380 km max usable leg; inicio 60% = 201 km.
    # Estaciones en 120/300/510/700 -> 510+380=890 < 900, luego 4 paradas es óptimo exacto.
    assert res.stops_required == 4
    for stop in res.stops:
        assert stop.arrival_fuel_pct is not None and stop.arrival_fuel_pct >= Decimal("14.5")
        assert stop.departure_fuel_pct is not None and stop.departure_fuel_pct <= Decimal("100.0")

    # Tramo imposible -> FuelError limpio indicando km aproximado + filtro descartado
    with pytest.raises(FuelError, match=r"km \d+"):
        optimize_fuel_multistop(
            origin=origin,
            destination=dest,
            fuel_type="GLP",
            base_distance_km=Decimal("900.00"),
            base_duration_min=Decimal("530.0"),
            tank_capacity_l=Decimal("20"),
            consumption_l_per_100km=Decimal("10.0"),
            initial_fuel_pct=Decimal("40"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            candidates=[_st("FAR", "REPSOL", "600", "0.950")],
            brand_filter_applied="solo primeras marcas",
            stations_excluded_by_brand=12,
        )


def test_time_value_avoids_marginal_extra_stop() -> None:
    """Con valor_tiempo alto (penalización 5 min/parada), evita una parada extra por céntimos."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="O")
    dest = GeoPoint(lat=41.50, lon=-3.70, label="D")
    # 500 km, 50 L, 6.0 L/100km, 80% inicial (40 L). Total viaje 30 L, llegada 10 L (20% >= 15%).
    # Con 50% inicial (25 L), se necesita 1 parada (30+7.5-25 = 12.5 L).
    # ST1 sola en km 200 (1.500 EUR/L); ST2 en km 280 (1.490 EUR/L, ahorra solo ~0.12 EUR)
    cands = [
        _st("S1", "REPSOL", "200", "1.500", extra_km="0.20", extra_min="1.0", base_km=500.0),
        _st("S2", "REPSOL", "280", "1.490", extra_km="0.20", extra_min="1.0", base_km=500.0),
    ]
    res_no_vt = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("500.00"),
        base_duration_min=Decimal("300.0"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        initial_fuel_pct=Decimal("50"),
        time_value_eur_h=Decimal("0.00"),
        candidates=cands,
    )
    res_vt = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("500.00"),
        base_duration_min=Decimal("300.0"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        initial_fuel_pct=Decimal("50"),
        time_value_eur_h=Decimal("30.00"),
        candidates=cands,
    )
    # Con 30 EUR/h, 5 min + desvío cuesta ~3 EUR/parada -> estrictamente 1 sola parada
    assert res_no_vt.stops_required >= 1
    assert res_vt.stops_required == 1


# ---------------------------------------------------------------------------
# Filtros de marca y normalización
# ---------------------------------------------------------------------------


def test_brand_normalization_aliases_and_safe_boundaries() -> None:
    """Valida normalización sucia, alias CEPSA/MOEVE, PLENOIL/PLENERGY y límites de palabra."""
    assert len(LOW_COST_BRANDS) == 25
    assert len(MAJOR_BRANDS) == 11
    assert normalize_rotulo("  Bon Àrea — Estación  ") == "BON AREA ESTACION"
    assert canonicalize_brand_name("cepsa") == "MOEVE"
    assert canonicalize_brand_name("moeve") == "MOEVE"
    assert canonicalize_brand_name("plenoil") == "PLENERGY"
    assert canonicalize_brand_name("plenergy") == "PLENERGY"
    assert canonicalize_brand_name("E.Leclerc") == "E.LECLERC"

    assert classify_rotulo("CEPSA AUTOPISTA")[0] == ("MOEVE",)
    assert classify_rotulo("CEPSA AUTOPISTA")[2] is True
    assert classify_rotulo("PLENOIL S.L.")[0] == ("PLENERGY",)
    assert classify_rotulo("PLENOIL S.L.")[1] is True
    assert classify_rotulo("CARREFOUR EXPRESS")[1] is True
    assert classify_rotulo("BON ÀREA")[1] is True
    assert classify_rotulo("PETROCAT DIRECTE")[1] is True
    assert classify_rotulo("PETROCAT")[1] is False  # Atendida: no low-cost
    # Sin falsos positivos de subcadena para BP/Q8
    assert classify_rotulo("SUBPRODUCTOS GASOLINA")[2] is False
    assert classify_rotulo("ESTACION EQ85")[2] is False
    assert classify_rotulo("E.S. BP ALCORCON")[2] is True


def test_brand_filter_modes_conflicts_and_empty_error() -> None:
    """Cubre --sin-low-cost, --solo-primeras-marcas, --marca/--excluir-marca y conflictos."""
    cands = [
        _st("1", "PETROPRIX", "50", "1.399"),
        _st("2", "PLENOIL", "80", "1.409"),
        _st("3", "CARREFOUR EXPRESS", "90", "1.419"),
        _st("4", "REPSOL", "110", "1.559"),
        _st("5", "CEPSA", "130", "1.569"),
        _st("6", "MOEVE", "150", "1.579"),
        _st("7", "PETROCAT", "170", "1.529"),
    ]
    no_lc = apply_brand_filter(cands, FuelBrandFilter(exclude_low_cost=True))
    assert {c.rotulo for c in no_lc.kept} == {"REPSOL", "CEPSA", "MOEVE", "PETROCAT"}
    assert no_lc.excluded_count == 3

    majors = apply_brand_filter(cands, FuelBrandFilter(major_brands_only=True))
    assert {c.rotulo for c in majors.kept} == {"REPSOL", "CEPSA", "MOEVE"}
    assert majors.excluded_count == 4

    by_alias = apply_brand_filter(cands, FuelBrandFilter(include_brands=["repsol", "moeve"]))
    assert {c.rotulo for c in by_alias.kept} == {"REPSOL", "CEPSA", "MOEVE"}

    excl = apply_brand_filter(cands, FuelBrandFilter(exclude_brands=["plenergy", "petroprix"]))
    assert {c.station_id for c in excl.kept} == {"3", "4", "5", "6", "7"}

    # Conflictos directos
    with pytest.raises(FuelBrandConflictError):
        validate_brand_filter(FuelBrandFilter(exclude_low_cost=True, include_brands=["petroprix"]))
    with pytest.raises(FuelBrandConflictError):
        validate_brand_filter(FuelBrandFilter(major_brands_only=True, include_brands=["ballenoil"]))
    with pytest.raises(FuelBrandConflictError):
        validate_brand_filter(FuelBrandFilter(include_brands=["cepsa"], exclude_brands=["moeve"]))

    # CLI exit 2 en contradicción
    bad_cli = runner.invoke(
        app,
        [
            "ruta",
            "Madrid",
            "Valencia",
            "--sin-low-cost",
            "--marca",
            "petroprix",
            "--json",
        ],
    )
    assert bad_cli.exit_code == 2
    assert "CONFLICTING_BRAND_FILTERS" in bad_cli.stderr or "CONFLICTING_BRAND_FILTERS" in (
        bad_cli.output
    )


def test_multistop_verify_detour_single_call_cache_and_empty_brand_error(
    tmp_path: Path,
) -> None:
    """--verificar-desvio multi-parada hace 1 llamada Valhalla, cachea y maneja 0 tras filtro."""
    db = LocalDatabase(tmp_path / "ms_verify.db")
    poly = [(36.72 + i * 0.08, -4.42 + i * 0.02) for i in range(82)]
    encoded = _encode_polyline6(poly)
    val_calls = 0

    def val_handler(request: httpx.Request) -> httpx.Response:
        nonlocal val_calls
        val_calls += 1
        body = json.loads(request.content.decode("utf-8"))
        locs = body["locations"]
        length = 910.0 if len(locs) > 2 else 900.0
        time_s = 31800.0 if len(locs) > 2 else 31200.0
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": length, "time": time_s, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}],
                }
            },
        )

    class _FakeMiteco(MitecoClient):
        def fetch_stations(
            self, *, offline: bool = False, now_utc: datetime | None = None
        ) -> MitecoFetchResult:
            del offline, now_utc
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="M1",
                        rotulo="PETROPRIX",
                        municipality="Bailén",
                        province="Jaén",
                        address="A-4",
                        schedule="24H",
                        lat=poly[12][0],
                        lon=poly[12][1],
                        prices={"G95E5": Decimal("1.410")},
                    ),
                    MitecoStation(
                        station_id="M2",
                        rotulo="PLENOIL",
                        municipality="Madrid",
                        province="Madrid",
                        address="A-1",
                        schedule="24H",
                        lat=poly[45][0],
                        lon=poly[45][1],
                        prices={"G95E5": Decimal("1.390")},
                    ),
                ],
                source="miteco_fake",
                degraded_mode=False,
                data_freshness=datetime(2026, 12, 23, 8, 0, tzinfo=UTC),
            )

        def fetch_stations_for_corridor(
            self,
            polyline: Any,
            fuel_type: Any,
            *,
            offline: bool = False,
            now_utc: datetime | None = None,
        ) -> MitecoFetchResult:
            del polyline, fuel_type
            return self.fetch_stations(offline=offline, now_utc=now_utc)

    with httpx.Client(transport=httpx.MockTransport(val_handler)) as val_hc:
        b1 = run_fuel_optimization(
            origin=f"{poly[0][0]},{poly[0][1]}",
            destination=f"{poly[-1][0]},{poly[-1][1]}",
            fuel_type="G95E5",
            tank_capacity_l=Decimal("45"),
            consumption_l_per_100km=Decimal("6.8"),
            initial_fuel_pct=Decimal("40"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            verify_detour=True,
            include_qr=False,
            db=db,
            valhalla_url="https://valhalla.test",
            valhalla_http_client=val_hc,
            miteco_client=_FakeMiteco(db=db),
            use_profile=False,
        )
        assert b1.result.is_multistop is True
        assert b1.result.stops_required == 2
        assert val_calls == 2  # 1 base + 1 multi-parada
        assert sum((s.extra_km for s in b1.result.stops), Decimal("0.00")) == Decimal("10.00")

        # Segunda ejecución usa caché SQLite (0 nuevas llamadas Valhalla)
        b2 = run_fuel_optimization(
            origin=f"{poly[0][0]},{poly[0][1]}",
            destination=f"{poly[-1][0]},{poly[-1][1]}",
            fuel_type="G95E5",
            tank_capacity_l=Decimal("45"),
            consumption_l_per_100km=Decimal("6.8"),
            initial_fuel_pct=Decimal("40"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            verify_detour=True,
            include_qr=False,
            db=db,
            valhalla_url="https://valhalla.test",
            valhalla_http_client=val_hc,
            miteco_client=_FakeMiteco(db=db),
            use_profile=False,
        )
        assert val_calls == 2
        assert b2.result.stops_required == 2

        # Filtro que descarta TODAS -> error limpio con conteo
        with pytest.raises(FuelError, match="2 estación"):
            run_fuel_optimization(
                origin=f"{poly[0][0]},{poly[0][1]}",
                destination=f"{poly[-1][0]},{poly[-1][1]}",
                fuel_type="G95E5",
                tank_capacity_l=Decimal("45"),
                consumption_l_per_100km=Decimal("6.8"),
                initial_fuel_pct=Decimal("40"),
                major_brands_only=True,
                include_qr=False,
                db=db,
                valhalla_url="https://valhalla.test",
                valhalla_http_client=val_hc,
                miteco_client=_FakeMiteco(db=db),
                use_profile=False,
            )


# ---------------------------------------------------------------------------
# Migración SQLite v8 -> v9, perfil, CLI 80 cols, TUI Pilot, MCP y privacidad
# ---------------------------------------------------------------------------


def test_sqlite_v8_to_v9_migration_profile_cli_override_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Migra BD v8 -> v9 de forma atómica, hereda/anula perfil en CLI y responde en MCP."""
    db_file = tmp_path / "v8.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_file))
    with sqlite3.connect(db_file) as c:
        c.execute(
            """
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                territorio TEXT,
                bono_social TEXT,
                carburante TEXT,
                consumo_l_100km TEXT,
                litros_repostaje TEXT,
                potencia_p1_kw TEXT,
                potencia_p2_kw TEXT,
                bateria_kwh TEXT,
                consumo_ev_kwh_100km TEXT,
                potencia_max_dc_kw TEXT,
                margen_llegada_pct INTEGER,
                mcp_profile_policy TEXT NOT NULL DEFAULT 'ask',
                updated_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            "INSERT INTO user_profile VALUES "
            "(1, 'canarias', 'ninguno', 'G95E5', '6.2', '40', '4.6', '4.6', "
            "NULL, NULL, NULL, 15, 'always', '2026-12-20T00:00:00+00:00')"
        )
        c.execute("PRAGMA user_version = 8")

    db = LocalDatabase(db_file)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert len(PROFILE_FIELDS) == 19
    snap_init = db.get_user_profile()
    assert snap_init.profile.territorio == "canarias"
    assert snap_init.profile.deposito_litros is None
    assert snap_init.profile.excluir_low_cost is False

    # Configurar por CLI y verificar persistencia
    res_cfg = runner.invoke(
        app,
        [
            "perfil",
            "configurar",
            "--deposito-litros",
            "45",
            "--margen-reserva-pct",
            "18",
            "--sin-low-cost",
            "--marca",
            "repsol,cepsa",
            "--json",
        ],
    )
    assert res_cfg.exit_code == 0, res_cfg.output
    snap_cfg = ProfileSnapshot.model_validate_json(res_cfg.stdout)
    assert snap_cfg.profile.deposito_litros == Decimal("45")
    assert snap_cfg.profile.margen_reserva_pct == 18
    assert snap_cfg.profile.excluir_low_cost is True
    assert snap_cfg.profile.marcas_preferidas == ["REPSOL", "MOEVE"]
    assert_no_pii(res_cfg.stdout, context="profile v9 json")

    # MCP save/get/optimize
    save_out = save_user_profile(
        deposito_litros=48.0,
        excluir_low_cost=True,
        solo_primeras_marcas=False,
        marcas_preferidas=["repsol"],
        mcp_profile_policy="always",
    )
    assert Decimal(save_out["data"]["profile"]["deposito_litros"]) == Decimal("48")
    got = get_user_profile()
    assert got["data"]["profile"]["excluir_low_cost"] is True
    mcp_fuel = optimize_fuel_route(demo=True, exclude_low_cost=False)
    assert mcp_fuel["data"]["brand_filter_applied"] is None
    assert_no_pii(json.dumps(mcp_fuel, ensure_ascii=False), context="mcp fuel")

    # Limpiar marcas desde CLI
    res_clr = runner.invoke(app, ["perfil", "configurar", "--limpiar-marcas", "--json"])
    assert res_clr.exit_code == 0, res_clr.output
    snap_clr = ProfileSnapshot.model_validate_json(res_clr.stdout)
    assert snap_clr.profile.excluir_low_cost is False
    assert snap_clr.profile.marcas_preferidas == []
    assert snap_clr.profile.deposito_litros == Decimal("48")

    # Validar UserProfile rechaza contradicciones
    with pytest.raises(ValueError, match="Contradicción"):
        UserProfile(excluir_low_cost=True, marcas_preferidas=["petroprix"])


def test_rich_80_col_multistop_no_ellipsis_and_tui_pilot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Renderiza multi-parada en 80 cols sin '…' y valida TUI Perfil/Ruta en 3 tamaños."""
    import asyncio

    db_file = tmp_path / "tui_v9.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_file))
    configure_profile(
        deposito_litros=Decimal("45"),
        margen_reserva_pct=15,
        excluir_low_cost=True,
        marcas_preferidas=["repsol"],
    )

    res = optimize_fuel_multistop(
        origin=GeoPoint(lat=36.72, lon=-4.42, label="Málaga"),
        destination=GeoPoint(lat=43.26, lon=-2.93, label="Bilbao"),
        fuel_type="G95E5",
        base_distance_km=Decimal("900.00"),
        base_duration_min=Decimal("520.0"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        brand_filter_applied="sin low-cost",
        stations_excluded_by_brand=42,
        candidates=[
            _st("P1", "REPSOL", "120", "1.650", municipality="Jaén"),
            _st("P2", "MOEVE", "450", "1.480", municipality="Madrid"),
        ],
    )
    bundle = FuelOptimizationBundle(
        result=res,
        scenario_label="Málaga → Bilbao",
        all_candidates=[],
        qr_unicode=None,
    )
    # Comprobar sin truncamiento '…' en ancho 80
    rec_console = Console(width=80, record=True, force_terminal=False)
    monkeypatch.setattr("rich.console.Console", lambda *a, **k: rec_console)
    _print_fuel_summary(bundle)
    rendered = rec_console.export_text()
    assert "Itinerario óptimo (2 paradas)" in rendered
    assert "Filtro marcas: sin low-cost" in rendered
    assert "…" not in rendered
    assert_no_pii(rendered, context="rich 80 col fuel multistop")

    # TUI Pilot en 80x24, 100x30 y 120x36
    async def _run_pilot(size: tuple[int, int]) -> None:
        tui_app = PesetaApp(demo=False, fuel_bundle=bundle, initial_tab="tab-profile")
        async with tui_app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.press("6")
            await pilot.pause()
            assert tui_app.query_one("#profile-deposito").value == "45"  # type: ignore[attr-defined]
            assert tui_app.query_one("#profile-brand-mode").value == "no_low_cost"  # type: ignore[attr-defined]
            await pilot.press("2")
            await pilot.pause()
            await pilot.press("q")

    for sz in ((80, 24), (100, 30), (120, 36)):
        asyncio.run(_run_pilot(sz))


def test_p2_1_rich_80_col_all_three_tables_padding_and_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-1: 0/1/N paradas en 80 cols sin '…', con '+km'/'km/m' y padding derecho."""
    import re

    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")

    res_zero = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("100.00"),
        base_duration_min=Decimal("65.0"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        initial_fuel_pct=Decimal("80"),
        candidates=[_st("Z1", "REPSOL", "45", "1.450", municipality="Antequera", extra_km="1.20")],
    )
    res_one = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("450.00"),
        base_duration_min=Decimal("260.0"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        candidates=[_st("O1", "SHELL", "120", "1.399", municipality="Jaén", extra_km="0.80")],
    )
    res_multi = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("930.39"),
        base_duration_min=Decimal("537.1"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        candidates=[
            _st("M1", "E.S. EL MOLINO ATARFE I", "113.4", "1.259", municipality="Atarfe"),
            _st("M2", "BALLENOIL", "499.6", "1.219", municipality="Valdemoro"),
        ],
    )

    for label, res, expected_col, bad_headers in (
        ("0-stop", res_zero, "+km", ("Neto│", "Neto┃")),
        ("1-stop", res_one, "+km/m", ("Ahorro│", "Ahorro┃")),
        ("multi", res_multi, "+km", ("Coste│", "Coste┃")),
    ):
        rec = Console(width=80, record=True, force_terminal=False)
        monkeypatch.setattr("rich.console.Console", lambda *a, _c=rec, **k: _c)
        _print_fuel_summary(
            FuelOptimizationBundle(
                result=res,
                scenario_label=label,
                all_candidates=[],
                qr_unicode=None,
            )
        )
        rendered = rec.export_text()
        assert "…" not in rendered, f"Ellipsis found in {label}:\n{rendered}"
        assert expected_col in rendered, f"Missing {expected_col} in {label}:\n{rendered}"
        assert re.search(r"\+\d+\.\dk\b", rendered) is None, f"Old +X.Yk label in {label}"
        for line in rendered.splitlines():
            assert len(line.rstrip()) <= 80, f"Line > 80 cols in {label}: {line!r}"
        for bad in bad_headers:
            assert bad not in rendered, f"Missing right padding ({bad}) in {label}:\n{rendered}"


def test_p2_2_valhalla_cold_and_warm_cache_produce_identical_stops(
    tmp_path: Path,
) -> None:
    """P2-2: polilínea curva >1000 pts produce paradas idénticas en frío y caché caliente."""
    import math

    db = LocalDatabase(tmp_path / "p2_2.db")
    poly = [
        (
            36.72 + (i / 1200.0) * 6.54 + 0.08 * math.sin(i / 80.0),
            -4.42 + (i / 1200.0) * 1.49 + 0.12 * math.cos(i / 95.0),
        )
        for i in range(1201)
    ]
    encoded = _encode_polyline6(poly)

    def val_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 930.39, "time": 32226.0, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "maneuvers": [], "shape": encoded}],
                }
            },
        )

    st_list = [
        MitecoStation(
            station_id="C1",
            rotulo="REPSOL",
            municipality="Atarfe",
            province="Granada",
            address="A-92",
            schedule="24H",
            lat=poly[147][0] + 0.004,
            lon=poly[147][1] - 0.003,
            prices={"G95E5": Decimal("1.259")},
        ),
        MitecoStation(
            station_id="C2",
            rotulo="BALLENOIL",
            municipality="Valdemoro",
            province="Madrid",
            address="A-4",
            schedule="24H",
            lat=poly[643][0] - 0.003,
            lon=poly[643][1] + 0.004,
            prices={"G95E5": Decimal("1.219")},
        ),
    ]

    class _FakeMiteco(MitecoClient):
        def fetch_stations_for_corridor(
            self,
            polyline: Any,
            fuel_type: Any,
            *,
            offline: bool = False,
            now_utc: datetime | None = None,
        ) -> MitecoFetchResult:
            del polyline, fuel_type, offline, now_utc
            return MitecoFetchResult(
                stations=st_list,
                source="miteco_fake",
                degraded_mode=False,
                data_freshness=datetime(2026, 12, 23, 8, 0, tzinfo=UTC),
            )

    with httpx.Client(transport=httpx.MockTransport(val_handler)) as val_hc:
        cold = run_fuel_optimization(
            origin=f"{poly[0][0]},{poly[0][1]}",
            destination=f"{poly[-1][0]},{poly[-1][1]}",
            fuel_type="G95E5",
            tank_capacity_l=Decimal("45"),
            consumption_l_per_100km=Decimal("6.8"),
            initial_fuel_pct=Decimal("40"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            include_qr=False,
            db=db,
            valhalla_url="https://valhalla.test",
            valhalla_http_client=val_hc,
            miteco_client=_FakeMiteco(db=db),
            use_profile=False,
        )
        warm = run_fuel_optimization(
            origin=f"{poly[0][0]},{poly[0][1]}",
            destination=f"{poly[-1][0]},{poly[-1][1]}",
            fuel_type="G95E5",
            tank_capacity_l=Decimal("45"),
            consumption_l_per_100km=Decimal("6.8"),
            initial_fuel_pct=Decimal("40"),
            reserve_margin_pct=15,
            arrival_fuel_pct=15,
            include_qr=False,
            db=db,
            valhalla_url="https://valhalla.test",
            valhalla_http_client=val_hc,
            miteco_client=_FakeMiteco(db=db),
            use_profile=False,
        )

    assert cold.result.total_liters_filled == warm.result.total_liters_filled
    assert cold.result.total_trip_net_cost_eur == warm.result.total_trip_net_cost_eur
    assert [
        (s.station_id, s.distance_from_origin_km, s.liters_filled, s.net_cost_eur)
        for s in cold.result.stops
    ] == [
        (s.station_id, s.distance_from_origin_km, s.liters_filled, s.net_cost_eur)
        for s in warm.result.stops
    ]


def test_p2_3_multistop_savings_total_equals_sum_of_stops() -> None:
    """P2-3: sum(s.estimated_savings_eur) == total_estimated_savings_eur sin ±0.01."""
    res = optimize_fuel_multistop(
        origin=GeoPoint(lat=36.72, lon=-4.42, label="Málaga"),
        destination=GeoPoint(lat=43.26, lon=-2.93, label="Bilbao"),
        fuel_type="G95E5",
        base_distance_km=Decimal("930.39"),
        base_duration_min=Decimal("537.1"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        corridor_avg_price_eur_l=Decimal("1.4702"),
        candidates=[
            _st("S1", "REPSOL", "113.4", "1.259", municipality="Atarfe", extra_km="1.18"),
            _st("S2", "SHELL", "499.2", "1.229", municipality="Valdemoro", extra_km="1.93"),
        ],
    )
    assert res.is_multistop is True
    stops_savings_sum = sum((s.estimated_savings_eur for s in res.stops), Decimal("0.00"))
    stops_fuel_sum = sum((s.refuel_cost_eur for s in res.stops), Decimal("0.00"))
    stops_net_sum = sum((s.net_cost_eur for s in res.stops), Decimal("0.00"))
    assert stops_savings_sum == res.total_estimated_savings_eur
    assert stops_fuel_sum == res.total_trip_fuel_cost_eur
    assert stops_net_sum == res.total_trip_net_cost_eur


def test_staircase_micro_refuels_collapsed_by_default_stop_friction() -> None:
    """Escalera de precios GLP en 930 km colapsa a <=3 paradas con fricción 2,00 €/parada."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")
    # 38 L, 8.5 L/100km, 60% inicio (22.8 L -> 201 km), 15% reserva (5.7 L -> 380 km/depósito).
    # Estaciones en escalera descendente: km 180 (1.05), 350 (1.00), 490 (0.96), 540 (0.90),
    # 560 (0.87). Desde km 560+380 = 940 >= 930, así que 180 -> 560 (2 paradas) o 180 -> 490 -> 560
    # (3 paradas) son factibles.
    cands = [
        _st("G1", "REPSOL", "110", "1.050", extra_km="0.40", base_km=930.0),
        _st("G2", "REPSOL", "180", "1.020", extra_km="0.40", base_km=930.0),
        _st("G3", "REPSOL", "350", "0.990", extra_km="0.40", base_km=930.0),
        _st("G4", "REPSOL", "490", "0.960", extra_km="0.40", base_km=930.0),
        _st("G5", "REPSOL", "540", "0.900", extra_km="0.40", base_km=930.0),
        _st("G6", "REPSOL", "560", "0.870", extra_km="0.40", base_km=930.0),
    ]
    res_default = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        candidates=cands,
    )
    res_pure = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
        stop_friction_eur=Decimal("0.00"),
        candidates=cands,
    )
    assert res_default.stops_required <= 3
    assert res_pure.stops_required > res_default.stops_required
    assert res_pure.total_trip_fuel_cost_eur < res_default.total_trip_fuel_cost_eur
    # Contabilidad honesta: la fricción NO se suma al gasto real en bomba.
    assert sum((s.refuel_cost_eur for s in res_default.stops), Decimal("0.00")) == (
        res_default.total_trip_fuel_cost_eur
    )
    assert res_default.total_trip_net_cost_eur == res_default.total_trip_fuel_cost_eur
    assert any("2,00 €/parada" in a for a in res_default.assumptions)
    assert not any("fricción anti-microparadas" in a for a in res_pure.assumptions)
    for stop in res_default.stops:
        assert stop.arrival_fuel_pct is not None and stop.arrival_fuel_pct >= Decimal("14.5")
        assert stop.departure_fuel_pct is not None and stop.departure_fuel_pct <= Decimal("100.0")
    assert res_default.final_fuel_pct is not None and res_default.final_fuel_pct >= Decimal("14.9")

    # Sin doble conteo con --valor-tiempo: 12 EUR/h * 5 min = 1 EUR < 2 EUR -> sigue max=2 EUR.
    res_vt_low = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        time_value_eur_h=Decimal("12.00"),
        candidates=cands,
    )
    assert [s.station_id for s in res_vt_low.stops] == [s.station_id for s in res_default.stops]

    # Con 60 EUR/h * 5 min = 5 EUR > 2 EUR -> aplica 5 EUR (sin sumar 2 + 5 = 7 EUR).
    res_vt_high = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        time_value_eur_h=Decimal("60.00"),
        candidates=cands,
    )
    assert res_vt_high.stops_required <= res_default.stops_required


def test_short_tail_stop_eliminated_by_friction() -> None:
    """Evita parar a 70 km del destino por ~1.4 L si desplazar la parada previa ahorra 1 parada."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")
    # 38 L, 8.5 L/100km, 60% inicio, 15% reserva (alcance útil 380 km).
    # G1 en km 190 -> llega a km 535 y km 560.
    # Desde km 535 (0.870): 535+380 = 915 < 930 -> fuerza cola corta en km 860 (1.119, ~1.3 L).
    # Desde km 560 (0.900): 560+380 = 940 >= 930 -> elimina totalmente la parada en km 860.
    cands = [
        _st("T1", "REPSOL", "190", "0.990", extra_km="0.20", base_km=930.0),
        _st("T2_CHEAP", "REPSOL", "535", "0.870", extra_km="0.20", base_km=930.0),
        _st("T2_SHIFT", "REPSOL", "560", "0.900", extra_km="0.20", base_km=930.0),
        _st("TAIL", "SHELL", "860", "1.119", extra_km="0.20", base_km=930.0),
    ]
    res_pure = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        stop_friction_eur=Decimal("0.00"),
        candidates=cands,
    )
    res_def = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        candidates=cands,
    )
    assert res_pure.stops_required == 3
    assert "T2_CHEAP" in [s.station_id for s in res_pure.stops]
    assert [s.station_id for s in res_def.stops] == ["T1", "T2_SHIFT"]
    assert res_def.stops_required == 2


def test_max_stops_feasible_impossible_cli_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--max-paradas respeta topes factibles, rechaza imposibles con mínimo y valida CLI/MCP."""
    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")
    cands = [
        _st("M1", "REPSOL", "180", "1.020", extra_km="0.40", base_km=930.0),
        _st("M2", "REPSOL", "350", "0.990", extra_km="0.40", base_km=930.0),
        _st("M3", "REPSOL", "555", "0.870", extra_km="0.40", base_km=930.0),
    ]
    res_ok = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="GLP",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("38"),
        consumption_l_per_100km=Decimal("8.5"),
        initial_fuel_pct=Decimal("60"),
        stop_friction_eur=Decimal("0.00"),
        max_stops=2,
        candidates=cands,
    )
    assert res_ok.stops_required == 2
    assert any("Límite máximo de paradas aplicado: 2" in a for a in res_ok.assumptions)

    with pytest.raises(FuelError, match=r"al menos 2 parada\(s\)"):
        optimize_fuel_multistop(
            origin=origin,
            destination=dest,
            fuel_type="GLP",
            base_distance_km=Decimal("930.00"),
            base_duration_min=Decimal("537.0"),
            tank_capacity_l=Decimal("38"),
            consumption_l_per_100km=Decimal("8.5"),
            initial_fuel_pct=Decimal("60"),
            max_stops=1,
            candidates=cands,
        )

    # CLI valida --max-paradas 0 y --penalizacion-parada -1 con exit 2
    bad_max = runner.invoke(app, ["ruta", "--demo", "--max-paradas", "0", "--json"])
    assert bad_max.exit_code == 2
    bad_pen = runner.invoke(app, ["ruta", "--demo", "--penalizacion-parada", "-1", "--json"])
    assert bad_pen.exit_code == 2

    # MCP acepta max_stops y stop_penalty_eur
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_stops.db"))
    mcp_res = optimize_fuel_route(demo=True, max_stops=1, stop_penalty_eur=0.0)
    assert mcp_res["data"]["stops_required"] >= 0


def test_g95e5_regression_and_dp_performance_550_stations() -> None:
    """G95E5 45 L en 930 km mantiene 2 paradas y el DP con 550 estaciones corre rápido."""
    import gc
    import os
    import sys
    import time

    origin = GeoPoint(lat=36.72, lon=-4.42, label="Málaga")
    dest = GeoPoint(lat=43.26, lon=-2.93, label="Bilbao")
    g95_cands = [
        _st(
            "P1", "REPSOL", "113.4", "1.259", municipality="Atarfe", extra_km="1.18", base_km=930.0
        ),
        _st(
            "P2",
            "BALLENOIL",
            "499.6",
            "1.219",
            municipality="Valdemoro",
            extra_km="0.04",
            base_km=930.0,
        ),
        _st("P3", "SHELL", "720.0", "1.450", municipality="Burgos", extra_km="0.50", base_km=930.0),
    ]
    res_g95 = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("930.39"),
        base_duration_min=Decimal("537.1"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        candidates=g95_cands,
    )
    assert res_g95.stops_required == 2
    assert [s.station_id for s in res_g95.stops] == ["P1", "P2"]

    dense_cands = [
        _st(
            f"D-{i}",
            "REPSOL" if i % 2 == 0 else "PLENERGY",
            f"{15 + i * 1.65:.2f}",
            f"{1.25 + ((i * 7) % 23) * 0.01:.3f}",
            extra_km=f"{(i % 5) * 0.3:.2f}",
            base_km=930.0,
        )
        for i in range(550)
    ]
    # Evitar que una colección GC gen2 de pytest contamine el cronometraje del DP.
    gc.collect()
    t0 = time.perf_counter()
    res_dense = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("930.00"),
        base_duration_min=Decimal("537.0"),
        tank_capacity_l=Decimal("45"),
        consumption_l_per_100km=Decimal("6.8"),
        initial_fuel_pct=Decimal("40"),
        candidates=dense_cands,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert res_dense.stops_required == 2
    has_monitoring = hasattr(sys, "monitoring") and any(
        sys.monitoring.get_tool(tid) is not None
        for tid in (
            sys.monitoring.COVERAGE_ID,
            sys.monitoring.DEBUGGER_ID,
            sys.monitoring.PROFILER_ID,
        )
    )
    under_instrumentation = (
        sys.gettrace() is not None
        or has_monitoring
        or bool(os.environ.get("CI"))
        or bool(os.environ.get("GITHUB_ACTIONS"))
        or bool(os.environ.get("COV_CORE_SOURCE"))
        or bool(os.environ.get("COVERAGE_RUN"))
    )
    if not under_instrumentation:
        assert elapsed_ms < 50.0, f"DP took too long: {elapsed_ms:.1f} ms"
    else:
        assert elapsed_ms < 30_000.0, (
            f"DP sanity bound exceeded under instrumentation: {elapsed_ms:.1f} ms"
        )

    # También comprobar que el JSON valida contra el modelo Pydantic
    FuelRouteOptimizationResult.model_validate_json(res_dense.model_dump_json())
