"""Tests de hardening Fase 5: clientes HTTP, migraciones SQLite, servicios, CLI e informe."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.bde import (
    BDE_EURIBOR_12M_SERIES,
    BdeEuriborClient,
    parse_bde_euribor_csv,
)
from peseta_cli.clients.cnmc import CnmcPublicClient
from peseta_cli.clients.ev_chargers import (
    EvChargersClient,
    parse_overpass_payload,
    parse_reve_locations_payload,
)
from peseta_cli.clients.miteco import (
    MitecoClient,
    _compact_miteco_payload,
    _parse_coord,
    _parse_decimal,
    _parse_miteco_fecha,
    parse_miteco_stations,
    provinces_for_polyline,
)
from peseta_cli.clients.ree import (
    ReePvpcClient,
    _parse_ree_pvpc_payload,
    chunk_date_range_monthly,
    resolve_ree_geo,
)
from peseta_cli.services.ev_route import _verify_top_ev_candidates_with_valhalla
from peseta_cli.services.fuel import (
    _ors_geocode,
    _photon_feature_score,
    _photon_geocode,
    _project_onto_polyline,
    _valhalla_public_route,
)
from peseta_cli.services.mortgage import (
    run_mortgage_bonuses,
    run_mortgage_prepayment,
    run_mortgage_switch,
)
from peseta_cli.storage.db import LocalDatabase
from peseta_core.ev import EvChargerCandidate, EvRouteError, EvRouteRequest
from peseta_core.fuel import FuelError
from peseta_core.fuel.models import GeoPoint
from peseta_core.mortgage import BonusProductInput, MortgageError
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit
runner = CliRunner()


# ---------------------------------------------------------------------------
# 1. Servicios hipoteca (no-demo + errores)
# ---------------------------------------------------------------------------


def test_mortgage_services_non_demo_persistence_and_missing_params(
    tmp_path: Path,
) -> None:
    """Persiste bonificaciones, amortizar y cambiar en SQLite v8 y rechaza faltas."""
    db = LocalDatabase(tmp_path / "mort.db")

    with pytest.raises(MortgageError) as exc_b:
        run_mortgage_bonuses(db=db)
    assert exc_b.value.code == "MISSING_MORTGAGE_PARAMS"

    with pytest.raises(MortgageError) as exc_p:
        run_mortgage_prepayment(db=db)
    assert exc_p.value.code == "MISSING_MORTGAGE_PARAMS"

    with pytest.raises(MortgageError) as exc_s:
        run_mortgage_switch(db=db)
    assert exc_s.value.code == "MISSING_MORTGAGE_PARAMS"

    res_b = run_mortgage_bonuses(
        capital_eur=Decimal("180000"),
        plazo_meses=300,
        tin_sin_bonificar_pct=Decimal("3.60"),
        product_specs=["vida:490:180:0.30"],
        products=[
            BonusProductInput(
                name="hogar",
                bank_annual_cost_eur=Decimal("320"),
                external_annual_cost_eur=Decimal("220"),
                tin_discount_pct=Decimal("0.10"),
            )
        ],
        db=db,
    )
    assert res_b.capital_eur == Decimal("180000.00")

    res_p = run_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        tin_pct=Decimal("3.40"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="fija",
        anios_transcurridos=4,
        rendimiento_alternativo_pct=Decimal("3.0"),
        db=db,
    )
    assert res_p.reduce_term.months_saved > 0

    res_s = run_mortgage_switch(
        capital_pendiente_eur=Decimal("160000"),
        plazo_meses=240,
        current_modality="variable",
        current_spread_pct=Decimal("1.10"),
        new_modality="fija",
        new_tin_pct=Decimal("2.65"),
        euribor_override_pct=Decimal("3.314"),
        offline=True,
        db=db,
    )
    assert res_s.euribor is not None
    assert res_s.euribor.rate_pct == Decimal("3.314")

    recent = db.get_recent_analyses()
    assert "hipoteca" in recent


# ---------------------------------------------------------------------------
# 2. Cliente BdE Euríbor 12M
# ---------------------------------------------------------------------------


def test_bde_csv_edge_cases_and_client_fallbacks(tmp_path: Path) -> None:
    """Cubre CSV malformado, fechas inválidas, caché offline caducada y HTTP 429."""
    csv_text = "\n".join(
        [
            "",
            f"CODIGO,{BDE_EURIBOR_12M_SERIES}",
            "corto",
            "BAD DATE,3.1",
            "15 XXX 2026,3.2",
            "31 FEB 2026,3.2",
            "10 NOV 2026,_",
            "11 NOV 2026,n/a",
            "12 NOV 2026,99.9",
            "20 NOV 2026,3.300",
            "25 NOV 2026,3.328",
            "10 DIC 2026,3.368",
        ]
    )
    snap = parse_bde_euribor_csv(csv_text.encode("latin-1"))
    # Último mes en curso (< 26) -> elige noviembre completo
    assert snap.reference_period == "2026-11"
    assert snap.rate_pct == Decimal("3.314")
    assert snap.latest_daily_pct == Decimal("3.368")

    with pytest.raises(ValueError, match="No se encontraron datos"):
        parse_bde_euribor_csv(f"CODIGO,{BDE_EURIBOR_12M_SERIES}\n10 NOV 2026,_\n".encode("latin-1"))

    db = LocalDatabase(tmp_path / "bde.db")
    old_dt = datetime.now(UTC) - timedelta(days=5)

    # 1) Sin caché y HTTP 429 -> curated fallback
    def _h429(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too Many Requests")

    client_429 = BdeEuriborClient(
        db=db, http_client=httpx.Client(transport=httpx.MockTransport(_h429))
    )
    cur_snap, _, degraded, warns = client_429.fetch_euribor_12m(offline=False)
    assert cur_snap.source == "bde_curated"
    assert degraded is True and warns

    # 2) Con caché caducada -> offline usa stale_cache, HTTP 429 usa stale_cache
    db.save_euribor_cache(BDE_EURIBOR_12M_SERIES, snap, fetched_at=old_dt)
    stale_off, _, deg_off, warns_off = client_429.fetch_euribor_12m(offline=True)
    assert stale_off.source == "bde_live:stale_cache"
    assert deg_off is True and warns_off

    stale_err, _, deg_err, warns_err = client_429.fetch_euribor_12m(offline=False)
    assert stale_err.source == "bde_live:stale_cache"
    assert deg_err is True and warns_err

    # 3) Caché fresca -> hit directo sin red
    db.save_euribor_cache(BDE_EURIBOR_12M_SERIES, snap, fetched_at=datetime.now(UTC))
    fresh_snap, _, deg_fresh, warns_fresh = client_429.fetch_euribor_12m(offline=False)
    assert fresh_snap.reference_period == "2026-11"
    assert deg_fresh is False and not warns_fresh


# ---------------------------------------------------------------------------
# 3. Cliente CNMC (electricidad + gas)
# ---------------------------------------------------------------------------


def test_cnmc_client_gas_and_elec_cache_offline_disabled_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre hits frescos, offline stale, PESETA_CNMC_LIVE=off, HTTP 500 y <5 ofertas."""
    db = LocalDatabase(tmp_path / "cnmc.db")
    monkeypatch.setenv("PESETA_CNMC_LIVE", "off")
    c_off = CnmcPublicClient(db=db)
    assert c_off.fetch_electricity_tariffs() == (None, [], False)
    assert c_off.fetch_gas_tariffs() == (None, [], False)

    # Sin db -> _load_fresh / _load_stale devuelven None
    c_nodb = CnmcPublicClient(db=None)
    assert c_nodb._load_fresh_electricity(datetime.now(UTC)) is None
    assert c_nodb._load_fresh_gas(datetime.now(UTC)) is None
    assert c_nodb._load_stale_electricity(None) is None
    assert c_nodb._load_stale_gas(None) is None

    monkeypatch.delenv("PESETA_CNMC_LIVE", raising=False)

    # HTTP 500 sin caché -> degraded + warning
    def _h500(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    c_500 = CnmcPublicClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(_h500)))
    r_e, w_e, d_e = c_500.fetch_electricity_tariffs()
    assert r_e is None and d_e is True and w_e
    r_g, w_g, d_g = c_500.fetch_gas_tariffs()
    assert r_g is None and d_g is True and w_g

    # Pocas ofertas (<5) y params_url fallando
    def _hfew(req: httpx.Request) -> httpx.Response:
        if "parametros" in str(req.url):
            raise httpx.ConnectTimeout("timeout")
        return httpx.Response(200, json=[])

    c_few = CnmcPublicClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(_hfew)))
    r_e2, w_e2, d_e2 = c_few.fetch_electricity_tariffs()
    assert r_e2 is None and d_e2 is True and "pocas ofertas" in w_e2[0]
    r_g2, w_g2, d_g2 = c_few.fetch_gas_tariffs()
    assert r_g2 is None and d_g2 is True and "pocas ofertas" in w_g2[0]

    # Respuesta válida (>= 5 ofertas de gas) con params caído -> guarda caché y luego hit fresco
    gas_offers = [
        {
            "tipoOferta": "Gas",
            "estado": "activa",
            "nombreOferta": f"Plan Gas {i}",
            "nombreMarca": f"GasOp{i}",
            "territorio": "*****",
            "descripcion": f"Fijo: {4 + i},00 €/mes. Variable: 0,0{6 + (i % 3)} €/kWh.",
            "gas": {"tipoPlanGas": "Fija", "consumoGasMinimo": 0, "consumoGasMaximo": 5000},
        }
        for i in range(6)
    ]

    def _hvalid(req: httpx.Request) -> httpx.Response:
        if "parametros" in str(req.url):
            return httpx.Response(503)
        return httpx.Response(200, json=gas_offers)

    c_ok = CnmcPublicClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(_hvalid)))
    res_ok, _, deg_ok = c_ok.fetch_gas_tariffs()
    assert res_ok is not None and deg_ok is False and len(res_ok.tariffs) >= 6

    # Hit fresco
    res_cached, _, deg_cached = c_500.fetch_gas_tariffs()
    assert res_cached is not None and "sqlite_cache" in res_cached.source and deg_cached is False

    # Stale cache en modo offline y tras fallo de red
    future = datetime.now(UTC) + timedelta(days=3)
    res_off, _, deg_off = c_500.fetch_gas_tariffs(offline=True, now_utc=future)
    assert res_off is not None and "sqlite_stale" in res_off.source and deg_off is False
    res_st, w_st, deg_st = c_500.fetch_gas_tariffs(now_utc=future)
    assert res_st is not None and "sqlite_stale" in res_st.source and deg_st is True and w_st


# ---------------------------------------------------------------------------
# 4. Cliente REVE / Overpass EV chargers
# ---------------------------------------------------------------------------


def test_ev_chargers_parsers_and_client_429_overpass_stale_fallbacks(tmp_path: Path) -> None:
    """Valida sanitización REVE/Overpass, HTTP 429 sin retry flood y fallback stale/Overpass."""
    reve_payload = {
        "data": [
            "bad",
            {"id": ""},
            {"id": "no-coords"},
            {"id": "bad-coords", "coordinates": {"latitude": "x", "longitude": -3}},
            {"id": "oob", "coordinates": {"latitude": 99, "longitude": -3}},
            {"id": "no-evses", "coordinates": {"latitude": 40, "longitude": -3}},
            {
                "id": "rev-1",
                "name": "Hub OCPI",
                "owner": {"name": "IONITY"},
                "city": "Arévalo",
                "address": "A-6 km 125",
                "coordinates": {"latitude": 41.06, "longitude": -4.72},
                "evses": [
                    "bad",
                    {"status": "AVAILABLE", "connectors": "bad"},
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {"standard": "IEC_62196_T2", "max_electric_power": 22000},
                            {"standard": "IEC_62196_T2_COMBO", "max_electric_power": "bad"},
                            # > 600 kW debe ignorarse
                            {"standard": "IEC_62196_T2_COMBO", "max_electric_power": 900000},
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 350000,
                                "tariffs": [
                                    {"human": ["0,59 €/kWh"]},
                                ],
                            },
                        ],
                    },
                    {
                        "status": "CHARGING",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 150000,
                                "tariffs": [
                                    {
                                        "tariff": {
                                            "currency": "USD",
                                            "elements": [],
                                        }
                                    },
                                    {
                                        "tariff": {
                                            "currency": "EUR",
                                            "elements": [
                                                {
                                                    "restrictions": {"reservation": True},
                                                    "price_components": [
                                                        {"type": "ENERGY", "price": "0.10"}
                                                    ],
                                                },
                                                {
                                                    "restrictions": {"max_power": 50},
                                                    "price_components": [
                                                        {"type": "ENERGY", "price": "0.20"}
                                                    ],
                                                },
                                                {
                                                    "restrictions": {"start_time": "00:00"},
                                                    "price_components": [
                                                        {"type": "ENERGY", "price": "0.42"}
                                                    ],
                                                },
                                                {
                                                    "restrictions": {"start_time": "08:00"},
                                                    "price_components": [
                                                        {"type": "TIME", "price": "0.10"},
                                                        {"type": "ENERGY", "price": None},
                                                        {"type": "ENERGY", "price": "bad"},
                                                        # > 2.50 EUR/kWh ignorado
                                                        {"type": "ENERGY", "price": "9.99"},
                                                        {"type": "ENERGY", "price": "0.55"},
                                                    ],
                                                },
                                            ],
                                        }
                                    },
                                ],
                            }
                        ],
                    },
                ],
            },
        ]
    }
    parsed_reve = parse_reve_locations_payload(reve_payload)
    assert len(parsed_reve) == 1
    assert parsed_reve[0].max_power_kw == Decimal("350.0")
    assert parsed_reve[0].price_eur_kwh == Decimal("0.59")

    # Overpass: way con center, potencia en vatios (150000) y filtrado de elementos inválidos
    ov_payload = {
        "elements": [
            "bad",
            {"type": "node"},
            {"type": "node", "id": 1, "lat": "bad", "lon": -3},
            {"type": "node", "id": 2, "lat": 95, "lon": -3},
            {"type": "node", "id": 3, "lat": 40, "lon": -3, "tags": "bad"},
            {"type": "node", "id": 4, "lat": 40, "lon": -3, "tags": {"socket:type2_combo": "no"}},
            {
                "type": "way",
                "id": 5,
                "center": {"lat": 40.5, "lon": -3.5},
                "tags": {
                    "socket:type2_combo": "2",
                    "charging_station:output": "150000",
                    "operator": "Zunder",
                },
            },
        ]
    }
    parsed_ov = parse_overpass_payload(ov_payload)
    assert len(parsed_ov) == 1
    assert parsed_ov[0].max_power_kw == Decimal("150.0")

    poly = [(40.42, -3.70), (40.50, -3.50)]
    db = LocalDatabase(tmp_path / "ev.db")
    c_empty = EvChargersClient(db=db)
    assert c_empty.fetch_chargers_for_corridor([]).source == "none"

    with pytest.raises(EvRouteError) as exc_off:
        c_empty.fetch_chargers_for_corridor(poly, offline=True)
    assert exc_off.value.code == "OFFLINE_NO_CACHE"

    # HTTP 429 en REVE aborta REVE tras 1 llamada y cae a Overpass
    reve_calls = 0

    def _h_429_then_ov(req: httpx.Request) -> httpx.Response:
        nonlocal reve_calls
        if "mapareve" in str(req.url) or "locations" in str(req.url):
            reve_calls += 1
            return httpx.Response(429, text="rate limit")
        return httpx.Response(200, json=ov_payload)

    c_ov = EvChargersClient(
        db=db, http_client=httpx.Client(transport=httpx.MockTransport(_h_429_then_ov))
    )
    res_ov = c_ov.fetch_chargers_for_corridor(poly)
    assert reve_calls == 1
    assert res_ov.source == "overpass_live"
    assert res_ov.degraded_mode is True
    assert any("HTTP 429" in w for w in res_ov.warnings)

    # Caché fresca hit
    res_hit = c_ov.fetch_chargers_for_corridor(poly)
    assert res_hit.source == "overpass_live:cache"

    # Stale tras HTTP 429
    future = datetime.now(UTC) + timedelta(days=3)
    res_st429 = c_ov.fetch_chargers_for_corridor(poly, now_utc=future)
    assert "stale_cache" in res_st429.source and any("HTTP 429" in w for w in res_st429.warnings)

    # Ambas caídas sin caché -> EV_CHARGERS_UNAVAILABLE
    def _h_fail(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    c_fail = EvChargersClient(
        db=LocalDatabase(tmp_path / "ev_empty.db"),
        http_client=httpx.Client(transport=httpx.MockTransport(_h_fail)),
    )
    with pytest.raises(EvRouteError) as exc_unav:
        c_fail.fetch_chargers_for_corridor(poly)
    assert exc_unav.value.code == "EV_CHARGERS_UNAVAILABLE"

    # Ambas caídas CON caché stale -> devuelve stale
    res_st_fail = (
        c_fail.fetch_chargers_for_corridor(poly)
        if False
        else EvChargersClient(
            db=db, http_client=httpx.Client(transport=httpx.MockTransport(_h_fail))
        ).fetch_chargers_for_corridor(poly, now_utc=future)
    )
    assert "stale_cache" in res_st_fail.source


# ---------------------------------------------------------------------------
# 5. MITECO, REE, EV route Valhalla verify y fuel helpers
# ---------------------------------------------------------------------------


def test_miteco_and_ree_and_fuel_edge_cases(tmp_path: Path) -> None:
    """Cubre parsers/errores MITECO, REE, Photon, Valhalla, ORS y _verify_ev_detours."""
    assert _parse_decimal("invalid") is None
    assert _parse_decimal("99.0") is None
    assert _parse_decimal("") is None
    assert _parse_coord(None, min_val=-90, max_val=90) is None
    assert _parse_coord("bad", min_val=-90, max_val=90) is None
    now = datetime.now(UTC)
    assert _parse_miteco_fecha(None, now) == now
    assert _parse_miteco_fecha("bad-date", now) == now
    assert provinces_for_polyline([]) == []
    assert "28" in provinces_for_polyline([(40.42, -3.70)])
    assert _compact_miteco_payload({"other": 1}) == {"other": 1}
    with pytest.raises(ValueError, match="ListaEESSPrecio"):
        parse_miteco_stations({})

    # MITECO espejo + caché all_stations
    db = LocalDatabase(tmp_path / "mit.db")
    mit_payload = {
        "Fecha": "23/12/2026 08:00:00",
        "ListaEESSPrecio": [
            "bad",
            {
                "IDEESS": "1",
                "Latitud": "40,42",
                "Longitud (WGS84)": "-3,70",
                "PrecioProducto": "1,499",
            },
        ],
    }

    def _h_mit(req: httpx.Request) -> httpx.Response:
        if "sedeaplicaciones" in str(req.url):
            return httpx.Response(503)
        return httpx.Response(200, json=mit_payload)

    mit = MitecoClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(_h_mit)))
    res_mit = mit.fetch_stations_for_corridor([(40.42, -3.70)], "G95E5")
    assert res_mit.source == "miteco_provincial"
    assert res_mit.stations[0].prices["G95E5"] == Decimal("1.499")

    # REE territory + chunk error + payload malformado
    assert resolve_ree_geo(
        territory="CANARIAS", postal_code="35001", explicit_territory="canarias"
    ) == (8742, "canarias")
    assert resolve_ree_geo(territory="CEUTA", explicit_territory="ceuta") == (8744, "ceuta")
    assert resolve_ree_geo(territory="MELILLA", explicit_territory="melilla") == (8745, "melilla")
    assert resolve_ree_geo(explicit_territory="baleares") == (8743, "baleares")
    assert resolve_ree_geo(explicit_territory="peninsula") == (8741, "peninsular")
    assert resolve_ree_geo(territory="CANARIAS") == (8742, "canarias")
    assert resolve_ree_geo(territory="CEUTA") == (8744, "ceuta")
    assert resolve_ree_geo(territory="MELILLA") == (8745, "melilla")
    with pytest.raises(ValueError, match="Rango de fechas"):
        chunk_date_range_monthly(date(2026, 6, 10), date(2026, 6, 1))
    with pytest.raises(ValueError, match="included"):
        _parse_ree_pvpc_payload({"included": []})
    with pytest.raises(ValueError, match="inesperado"):
        _parse_ree_pvpc_payload({"included": ["bad"]})
    with pytest.raises(ValueError, match=r"attributes\.values"):
        _parse_ree_pvpc_payload({"included": [{"id": "999", "attributes": {}}]})
    with pytest.raises(ValueError, match="no contiene puntos"):
        _parse_ree_pvpc_payload({"included": [{"id": "1001", "attributes": {"values": ["bad"]}}]})
    ree_client = ReePvpcClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=["not-dict"]))
        ),
    )
    res_ree = ree_client.fetch_pvpc(date(2026, 6, 1), date(2026, 6, 1))
    assert res_ree.degraded_mode is True

    # Fuel helpers: Photon direct coords, score, empty, Valhalla 400/ferry, ORS error
    assert _photon_geocode("40.42, -3.70", "https://photon.invalid", httpx.Client()).lat == 40.42
    feat_county = {
        "properties": {"name": "Castelló / Castellón", "type": "county", "countrycode": "ES"}
    }
    feat_peak = {"properties": {"name": "Castellón", "type": "peak", "countrycode": "ES"}}
    assert _photon_feature_score(
        feat_county, "castellon", prefers_admin=False, original_index=1
    ) < (_photon_feature_score(feat_peak, "castellon", prefers_admin=False, original_index=0))
    with pytest.raises(FuelError):
        _photon_geocode(
            "AhoraNada",
            "https://photon.invalid",
            httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"features": []}))
            ),
        )
    with pytest.raises(FuelError):
        _valhalla_public_route(
            [GeoPoint(lat=40.4, lon=-3.7), GeoPoint(lat=39.5, lon=2.6)],
            "https://valhalla.invalid",
            httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(400))),
        )
    assert _project_onto_polyline(40.4, -3.7, [(40.4, -3.7)])[0] == 0.0
    with pytest.raises(FuelError):
        _ors_geocode(
            "Nada",
            "fake-key",
            httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"features": []}))
            ),
        )

    # _verify_ev_detours_with_valhalla: multi-stop cache hit + HTTP 429
    orig = GeoPoint(lat=40.42, lon=-3.70, label="Madrid")
    dest = GeoPoint(lat=43.36, lon=-8.41, label="A Coruña")
    c1 = EvChargerCandidate(
        charger_id="ev-1",
        name="Hub 1",
        operator="IONITY",
        lat=41.2,
        lon=-4.9,
        distance_from_origin_km=Decimal("200"),
        route_progress=0.33,
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
        max_power_kw=Decimal("350"),
        price_eur_kwh=Decimal("0.59"),
    )
    c2 = EvChargerCandidate(
        charger_id="ev-2",
        name="Hub 2",
        operator="Zunder",
        lat=42.3,
        lon=-6.6,
        distance_from_origin_km=Decimal("420"),
        route_progress=0.70,
        extra_km=Decimal("1.2"),
        extra_min=Decimal("2.5"),
        max_power_kw=Decimal("180"),
        price_eur_kwh=Decimal("0.45"),
    )
    req_ms = EvRouteRequest(
        origin="Madrid",
        destination="A Coruña",
        bateria_kwh=Decimal("60"),
        consumo_ev_kwh_100km=Decimal("19"),
        potencia_max_dc_kw=Decimal("150"),
        soc_inicial_pct=Decimal("85"),
        margen_llegada_pct=Decimal("15"),
    )
    _updated, verified_cnt, proved, warns = _verify_top_ev_candidates_with_valhalla(
        all_candidates=[c1, c2],
        origin_pt=orig,
        dest_pt=dest,
        wp_pts=[],
        base_dist_km=Decimal("600"),
        base_dur_min=Decimal("360"),
        request=req_ms,
        db=db,
        safe_valhalla_url="https://valhalla1.openstreetmap.de",
        is_public_fossgis=True,
        valhalla_http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(429))
        ),
        max_calls=5,
    )
    assert verified_cnt == 0 and not proved and any("429" in w for w in warns)


# ---------------------------------------------------------------------------
# 6. Migraciones SQLite encadenadas v1 -> v8, corrupción y compact_caches
# ---------------------------------------------------------------------------


def test_sqlite_chained_migration_v1_to_v8_and_corrupt_eviction(tmp_path: Path) -> None:
    """Migra un SQLite v1 sintético hasta v8, descarta cachés corruptas y compacta."""
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE user_supplies (supply_id INTEGER PRIMARY KEY)")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    db = LocalDatabase(db_path)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    tables = db.list_tables()
    assert {
        "user_profile",
        "cache_catalogs",
        "cache_ev_chargers",
        "cache_euribor",
        "recent_analyses",
    } <= tables

    # Migrar también un v7 real con recent_analyses sin 'hipoteca'
    db_v7_path = tmp_path / "legacy_v7.db"
    c7 = sqlite3.connect(db_v7_path)
    c7.execute(
        """
        CREATE TABLE recent_analyses (
            vertical TEXT PRIMARY KEY CHECK (
                vertical IN ('luz', 'gas', 'ruta', 'telco', 'seguros')
            ),
            executed_at TEXT NOT NULL,
            source TEXT NOT NULL,
            degraded_mode INTEGER NOT NULL DEFAULT 0,
            estimated_annual_savings_eur TEXT NOT NULL,
            summary_label TEXT NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    c7.execute(
        "INSERT INTO recent_analyses VALUES "
        "('luz', '2026-12-20T00:00:00+00:00', 'demo', 0, '100', 'Luz test', '{}')"
    )
    c7.execute("PRAGMA user_version = 7")
    c7.commit()
    c7.close()

    db7 = LocalDatabase(db_v7_path)
    assert db7.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert "luz" in db7.get_recent_analyses()
    db7.save_recent_analysis(
        "hipoteca",
        source="demo",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("320"),
        summary_label="Hipoteca OK",
        payload_json="{}",
    )
    assert "hipoteca" in db7.get_recent_analyses()

    # Corrupción en cache_ev_chargers y cache_routes se descarta silenciosamente
    now_iso = datetime.now(UTC).isoformat()
    with sqlite3.connect(db_path) as c:
        c.execute(
            "INSERT INTO cache_ev_chargers VALUES ('bad_k', 'reve_live', ?, '{bad json')",
            (now_iso,),
        )
        c.execute(
            "INSERT INTO cache_ev_chargers VALUES ('bad_dt', 'reve_live', 'not-a-date', '[]')"
        )
        c.execute(
            "INSERT INTO cache_routes (route_key, dist_km, dur_min, polyline_json, fetched_at) "
            "VALUES ('bad_r', '10', '10', '{bad', ?)",
            (now_iso,),
        )
        c.execute("INSERT INTO cache_geocode VALUES ('bad_g', 40.0, -3.0, 'Madrid', 'not-a-date')")
    assert db.get_cached_ev_chargers("bad_k") is None
    assert db.get_cached_ev_chargers("bad_dt") is None
    assert db.get_stale_ev_chargers_cache("bad_dt") is None
    assert db.get_cached_route("bad_r") is None
    assert db.get_cached_geocode("bad_g") is None
    db.compact_caches(reclaim_threshold_bytes=0)


# ---------------------------------------------------------------------------
# 7. E2E 6 verticales + informe real + DB < 1 MB + 0 PII en SQLite
# ---------------------------------------------------------------------------


def test_all_6_verticals_real_informe_db_size_under_1mb_and_zero_pii(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ejecuta los 6 verticales + informe real; verifica <1 MB y 0 PII en SQLite y salidas."""
    db_path = tmp_path / "full_6v.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    commands: list[list[str]] = [
        ["luz", "--kwh-p1", "85", "--kwh-p2", "95", "--kwh-p3", "140", "--offline", "--json"],
        ["gas", "--kwh", "460", "--dias", "60", "--offline", "--json"],
        ["ruta", "--ev", "--demo", "--json"],
        ["telco", "--fibra", "600", "--moviles", "50,25", "--json"],
        ["seguros", "baja", "--vencimiento", "2027-06-30", "--json"],
        [
            "hipoteca",
            "bonificaciones",
            "--capital",
            "180000",
            "--plazo-meses",
            "300",
            "--tin-sin-bonificar",
            "3.6",
            "--producto",
            "vida:490:180:0.30",
            "--json",
        ],
        [
            "hipoteca",
            "amortizar",
            "--capital",
            "150000",
            "--tin",
            "3.4",
            "--plazo-meses",
            "240",
            "--importe",
            "10000",
        ],
        [
            "hipoteca",
            "cambiar",
            "--capital",
            "160000",
            "--plazo-meses",
            "240",
            "--diferencial-actual",
            "1.1",
            "--nuevo-tin",
            "2.65",
            "--euribor",
            "3.314",
            "--offline",
        ],
    ]
    for args in commands:
        res = runner.invoke(app, args)
        assert res.exit_code == 0, f"Falló {args}: {res.output}"
        assert_no_pii(res.output, context=f"cmd:{' '.join(args[:3])}")

    # Informe real (sin --demo) leyendo SQLite
    inf_md = runner.invoke(app, ["informe"])
    assert inf_md.exit_code == 0, inf_md.output
    assert_no_pii(inf_md.output, context="informe md real")
    for label in ("Luz", "Gas", "Telco", "Hipoteca"):
        assert label.lower() in inf_md.output.lower()

    inf_json = runner.invoke(app, ["informe", "--json"])
    assert inf_json.exit_code == 0, inf_json.output
    assert_no_pii(inf_json.output, context="informe json real")
    parsed_inf = json.loads(inf_json.output)
    assert "total_annual_savings_eur" in parsed_inf

    # Verificar tamaño SQLite < 1 MB y 0 PII en todas las tablas
    assert db_path.exists()
    assert db_path.stat().st_size < 1_048_576
    with sqlite3.connect(db_path) as conn:
        for (tbl,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall():
            rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
            assert_no_pii(
                json.dumps(rows, ensure_ascii=False, default=str), context=f"sqlite:{tbl}"
            )

    # Errores controlados de CLI hipoteca (--json + --tui, modalidad inválida, faltan args)
    for bad_args in (
        ["hipoteca", "bonificaciones", "--demo", "--tui", "--json"],
        ["hipoteca", "bonificaciones", "--estado-actual", "invalido", "--json"],
        ["hipoteca", "amortizar", "--demo", "--tui", "--json"],
        ["hipoteca", "amortizar", "--tipo", "invalido", "--json"],
        ["hipoteca", "cambiar", "--demo", "--tui", "--json"],
        ["hipoteca", "cambiar", "--modalidad-actual", "mixta", "--json"],
        ["hipoteca", "cambiar", "--nueva-modalidad", "otra", "--json"],
        ["hipoteca", "bonificaciones", "--json"],
    ):
        r_bad = runner.invoke(app, bad_args)
        assert r_bad.exit_code == 2, f"{bad_args} -> {r_bad.exit_code} {r_bad.output}"
