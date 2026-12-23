"""Tests de hardening Fase 5: peseta_core (EV, CNMC, reporting) y suite adversarial PII."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.gas import run_gas_simulation
from peseta_core.cnmc import (
    _expand_cnmc_mask_provinces,
    extract_gas_management_fee,
    extract_gas_prices_from_desc,
    extract_surplus_compensation_eur_kwh,
    is_offer_allowed_for_location,
    map_gas_toll,
    parse_cnmc_electricity_tariffs,
    parse_cnmc_gas_tariffs,
    parse_cnmc_territorial_scope,
    parse_dec_safe,
    parse_iso_date_prefix,
    resolve_marketer_name,
    resolve_territory_label,
    select_active_electricity_period,
)
from peseta_core.ev import (
    EvChargerCandidate,
    EvRouteError,
    compute_dc_charging_metrics,
    optimize_ev_route,
)
from peseta_core.ev.optimizer import _charging_min_float, _select_dp_candidates
from peseta_core.fuel.models import GeoPoint
from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    is_valid_cif,
    is_valid_cups,
    is_valid_dni_nie,
    is_valid_spanish_iban,
    is_valid_spanish_plate,
    normalize_identifier,
    redact_pii,
)
from peseta_core.privacy import redactor as redactor_mod
from peseta_core.reporting import render_markdown_report

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Helpers deterministas para generar identificadores válidos por checksum
# ---------------------------------------------------------------------------


def _make_dni(num: int) -> str:
    return f"{num:08d}{DNI_LETTERS[num % 23]}"


def _make_nie(prefix: str, num: int) -> str:
    digit = {"X": 0, "Y": 1, "Z": 2}[prefix]
    full = int(f"{digit}{num:07d}")
    return f"{prefix}{num:07d}{DNI_LETTERS[full % 23]}"


def _make_cif(entity_type: str, body7: str, *, use_letter: bool) -> str:
    even_sum = sum(int(body7[i]) for i in (1, 3, 5))
    odd_sum = sum(((int(body7[i]) * 2) // 10) + ((int(body7[i]) * 2) % 10) for i in (0, 2, 4, 6))
    ctrl_digit = (10 - ((even_sum + odd_sum) % 10)) % 10
    ctrl = "JABCDEFGHI"[ctrl_digit] if use_letter else str(ctrl_digit)
    return f"{entity_type}{body7}{ctrl}"


def _make_iban(bban20: str) -> str:
    rearranged = f"{bban20}142800"  # ES00 -> E=14, S=28, 00
    check = 98 - (int(rearranged) % 97)
    return f"ES{check:02d}{bban20}"


def _make_cups(digits16: str, suffix: str = "0F") -> str:
    rem = int(digits16) % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    return f"ES{digits16}{ctrl}{suffix}"


def _mk_charger(
    idx: int,
    dist_km: float,
    *,
    lat: float | None = None,
    lon: float | None = None,
    operator: str = "IONITY",
    power_kw: float = 150.0,
    price: float = 0.49,
    extra_km: float = 0.8,
    extra_min: float = 2.0,
    source: str = "reve_live",
) -> EvChargerCandidate:
    return EvChargerCandidate(
        charger_id=f"chg-{idx}",
        name=f"Hub {idx}",
        operator=operator,
        lat=40.0 + (dist_km * 0.005 if lat is None else lat),
        lon=-3.5 + (dist_km * 0.004 if lon is None else lon),
        distance_from_origin_km=Decimal(f"{dist_km:.2f}"),
        route_progress=round(min(0.99, max(0.01, dist_km / 1000.0)), 3),
        extra_km=Decimal(f"{extra_km:.2f}"),
        extra_min=Decimal(f"{extra_min:.1f}"),
        max_power_kw=Decimal(f"{power_kw:.1f}"),
        price_eur_kwh=Decimal(f"{price:.2f}"),
        price_source="reve_live" if source == "reve_live" else "cpo_curated",
    )


# ---------------------------------------------------------------------------
# 1. EV multi-stop optimizer edge cases & bucketing
# ---------------------------------------------------------------------------


def test_ev_dp_candidate_selection_bucketing_backfill_and_four_bands() -> None:
    """95+ cargadores en 1000 km ejercitan bucketing, backfill y 4 tramos de curva DC."""
    cands: list[EvChargerCandidate] = []
    # Concentrar muchos en tramos 0..400 km para forzar bucketing + backfill de buckets vacíos
    for i in range(96):
        dist = 100.0 + (i % 40) * 8.0 if i < 80 else 450.0 + (i - 80) * 30.0
        # Alternar operadores, potencias, precios y fuentes (live vs curated)
        op = ["IONITY", "Tesla", "Zunder", "Repsol", "Iberdrola"][i % 5]
        cands.append(
            _mk_charger(
                i,
                dist,
                lat=0.002 * i,
                lon=0.002 * i,
                operator=op,
                power_kw=float(50 + (i % 6) * 50),
                price=round(0.32 + (i % 9) * 0.05, 2),
                extra_km=round(0.2 + (i % 5) * 0.9, 2),
                source="reve_live" if i % 2 == 0 else "cpo_curated",
            )
        )
    # Duplicado colocalizado mismo operador (debe colapsar) y distinto operador (<80m, se conserva)
    base = cands[0]
    cands.append(
        _mk_charger(
            998,
            float(base.distance_from_origin_km),
            lat=base.lat - 40.0 + 0.0001,
            lon=base.lon + 3.5 + 0.0001,
            operator="IONITY Europe",
            power_kw=50.0,
            price=0.79,
        )
    )
    cands.append(
        _mk_charger(
            999,
            float(base.distance_from_origin_km),
            lat=base.lat - 40.0 + 0.0002,
            lon=base.lon + 3.5 + 0.0002,
            operator="Tesla Supercharger",
            power_kw=250.0,
            price=0.41,
        )
    )

    selected = _select_dp_candidates(cands, base_distance_km=Decimal("1000"), max_nodes=80)
    assert len(selected) == 80
    # Distancias ordenadas ascendentemente
    assert [c.distance_from_origin_km for c in selected] == sorted(
        c.distance_from_origin_km for c in selected
    )
    # Mismo operador colocalizado peor descartado
    assert all(c.charger_id != "chg-998" for c in selected)

    # Curva por tramos float (0-60, 60-80, 80-95, 95-100) vs cálculo Decimal exacto
    mins_float = _charging_min_float(77.0, 10.0, 98.0, 150.0)
    energy_d, mins_d, eff_kw, factor = compute_dc_charging_metrics(
        bateria_kwh=Decimal("77"),
        arrival_soc_pct=Decimal("10"),
        target_soc_pct=Decimal("98"),
        charger_power_kw=Decimal("150"),
        car_max_dc_kw=Decimal("170"),
    )
    assert energy_d > Decimal("60")
    assert abs(Decimal(f"{mins_float:.1f}") - mins_d) <= Decimal("0.2")
    assert eff_kw < Decimal("150")
    assert Decimal("0.10") < factor < Decimal("0.90")

    # Tramo 95 -> 100 exclusivamente
    mins_top = _charging_min_float(50.0, 95.0, 100.0, 100.0)
    assert mins_top > 10.0


def test_ev_optimizer_validation_errors_and_taper_and_empty_candidates() -> None:
    """Valida errores de dominio, corredores sin cargadores y rutas inviablemente cortas."""
    orig = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia")

    bad_cases: list[dict[str, Any]] = [
        {"base_distance_km": Decimal("0")},
        {"bateria_kwh": Decimal("0")},
        {"consumo_ev_kwh_100km": Decimal("-1")},
        {"potencia_max_dc_kw": Decimal("0")},
        {"soc_inicial_pct": Decimal("0")},
        {"soc_inicial_pct": Decimal("101")},
        {"margen_llegada_pct": Decimal("4")},
        {"margen_llegada_pct": Decimal("51")},
        {"valor_tiempo_eur_h": Decimal("-5")},
    ]
    for override in bad_cases:
        kwargs: dict[str, Any] = {
            "origin": orig,
            "destination": dest,
            "base_distance_km": Decimal("350"),
            "base_duration_min": Decimal("210"),
            "bateria_kwh": Decimal("60"),
            "consumo_ev_kwh_100km": Decimal("18"),
            "potencia_max_dc_kw": Decimal("150"),
            "candidates": [],
        }
        kwargs.update(override)
        with pytest.raises(EvRouteError):
            optimize_ev_route(**kwargs)

    # Batería inicial <= reserva útil
    with pytest.raises(EvRouteError) as exc_info:
        optimize_ev_route(
            origin=orig,
            destination=dest,
            base_distance_km=Decimal("350"),
            base_duration_min=Decimal("210"),
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("18"),
            potencia_max_dc_kw=Decimal("150"),
            soc_inicial_pct=Decimal("10"),
            margen_llegada_pct=Decimal("20"),
            candidates=[],
        )
    assert exc_info.value.code == "INSUFFICIENT_BATTERY"

    # Sin cargadores y distancia > 5x autonomía media -> INSUFFICIENT_BATTERY
    with pytest.raises(EvRouteError) as exc_far:
        optimize_ev_route(
            origin=orig,
            destination=dest,
            base_distance_km=Decimal("1200"),
            base_duration_min=Decimal("720"),
            bateria_kwh=Decimal("30"),
            consumo_ev_kwh_100km=Decimal("20"),
            potencia_max_dc_kw=Decimal("100"),
            candidates=[],
        )
    assert exc_far.value.code == "INSUFFICIENT_BATTERY"

    # Sin cargadores pero distancia asumible -> NO_REACHABLE_CHARGER
    with pytest.raises(EvRouteError) as exc_none:
        optimize_ev_route(
            origin=orig,
            destination=dest,
            base_distance_km=Decimal("350"),
            base_duration_min=Decimal("210"),
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("18"),
            potencia_max_dc_kw=Decimal("150"),
            candidates=[],
        )
    assert exc_none.value.code == "NO_REACHABLE_CHARGER"

    # Ruta multi-parada larga con 2 paradas rápidas y valor de tiempo alto (>0)
    res_ms = optimize_ev_route(
        origin=orig,
        destination=dest,
        base_distance_km=Decimal("650"),
        base_duration_min=Decimal("390"),
        bateria_kwh=Decimal("55"),
        consumo_ev_kwh_100km=Decimal("19"),
        potencia_max_dc_kw=Decimal("170"),
        soc_inicial_pct=Decimal("85"),
        margen_llegada_pct=Decimal("15"),
        valor_tiempo_eur_h=Decimal("25"),
        candidates=[
            _mk_charger(1, 200.0, operator="Zunder", power_kw=180.0, price=0.45, extra_km=0.5),
            _mk_charger(2, 420.0, operator="IONITY", power_kw=350.0, price=0.59, extra_km=0.6),
            _mk_charger(3, 210.0, operator="Repsol", power_kw=50.0, price=0.39, extra_km=1.0),
        ],
    )
    assert res_ms.stops_required >= 2
    assert len(res_ms.planned_stops) == res_ms.stops_required


# ---------------------------------------------------------------------------
# 2. CNMC parser edge cases
# ---------------------------------------------------------------------------


def test_cnmc_territories_dates_prices_and_malformed_payloads() -> None:
    """Cubre expansiones de máscaras, ámbitos territoriales, excedentes, gas y ofertas inválidas."""
    assert _expand_cnmc_mask_provinces("") == set()
    assert _expand_cnmc_mask_provinces("XX") == set()
    assert "07" in _expand_cnmc_mask_provinces("0****")

    assert parse_cnmc_territorial_scope("51***")[1] == "ceuta"
    assert parse_cnmc_territorial_scope("52***")[1] == "melilla"
    assert parse_cnmc_territorial_scope("07***")[1] == "baleares"
    assert parse_cnmc_territorial_scope("35***,38***")[1] == "canarias"
    # Nacional explícito (0..5 con todas las provincias)
    assert parse_cnmc_territorial_scope("0****,1****,2****,3****,4****,5****")[1] == "nacional"
    # Península + Baleares (01..50 excluyendo Canarias 35 y 38)
    pen_bal = ",".join(f"{i:02d}***" for i in range(1, 51) if i not in {35, 38})
    assert parse_cnmc_territorial_scope(pen_bal)[1] == "peninsula_baleares"
    # Regional
    assert parse_cnmc_territorial_scope("28***,45***")[1] == "regional"
    assert parse_cnmc_territorial_scope("*****", "Solo en Baleares")[1] == "baleares"

    assert resolve_territory_label(postal_code="51001") == "ceuta"
    assert resolve_territory_label(postal_code="52001") == "melilla"
    assert resolve_territory_label(postal_code=None, territory="Canarias") == "canarias"
    assert resolve_territory_label(postal_code=None, territory="Ceuta") == "ceuta"
    assert resolve_territory_label(postal_code=None, territory="Melilla") == "melilla"
    assert resolve_territory_label(postal_code=None, territory="Illes Balears") == "baleares"
    assert resolve_territory_label(postal_code=None, territory=None) == "peninsula"

    assert is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="canarias",
        allowed_territories=["canarias"],
        allowed_provinces=["35", "38"],
        postal_code="35001",
    )
    assert not is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="canarias",
        allowed_territories=["canarias"],
        allowed_provinces=["35", "38"],
        postal_code="28001",
    )
    assert is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="canarias",
        allowed_territories=["canarias"],
        allowed_provinces=["35", "38"],
        postal_code=None,
        territory_label="canarias",
    )
    assert not is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="regional",
        allowed_territories=[],
        allowed_provinces=["28"],
        postal_code=None,
    )
    assert is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="canarias",
        allowed_territories=["canarias"],
        allowed_provinces=[],
        territory_label="canarias",
    )
    assert is_offer_allowed_for_location(
        is_local_only=True,
        territorial_scope="custom",
        allowed_territories=[],
        allowed_provinces=[],
    )

    assert extract_surplus_compensation_eur_kwh("") is None
    assert extract_surplus_compensation_eur_kwh("No compatible con autoconsumo") == Decimal("0")
    assert extract_surplus_compensation_eur_kwh("Compensación excedentes 0,08 €/kWh") == Decimal(
        "0.0800"
    )
    assert extract_surplus_compensation_eur_kwh("Excedentes compensados a 75 €/MWh") == Decimal(
        "0.0750"
    )

    assert parse_dec_safe(True) is None
    assert parse_dec_safe("abc") is None
    assert parse_iso_date_prefix("bad-date-99") is None
    assert parse_iso_date_prefix("2026-13-45") is None

    assert resolve_marketer_name({"webOferta": "https://www.endesa.com/hogares"}) == "Endesa"
    assert resolve_marketer_name({"webOferta": "https://energianueva.es/tarifa"}) == "Energianueva"
    assert resolve_marketer_name({"webOferta": ""}) == "Comercializadora CNMC"
    assert resolve_marketer_name({}) == "Comercializadora CNMC"

    assert select_active_electricity_period([], date(2026, 6, 1)) is None
    assert (
        select_active_electricity_period(
            ["bad", {"franjasElectricidad": "bad"}, {"franjasElectricidad": []}],
            date(2026, 6, 1),
        )
        is None
    )
    # Periodo caducado actúa como fallback si no hay otro vigente
    expired = {
        "fechaHasta": "2024-01-01",
        "franjasElectricidad": [{"refParams": "1HORAPUNTA", "precio": {"potencia": 25}}],
    }
    res_exp = select_active_electricity_period([expired], date(2026, 6, 1))
    assert res_exp is not None

    assert map_gas_toll(None, None) is None
    assert map_gas_toll(Decimal("0"), Decimal("5000")) == "RL1"
    assert map_gas_toll(Decimal("5000"), Decimal("15000")) == "RL2"
    assert map_gas_toll(Decimal("15000"), Decimal("50000")) == "RL3"
    assert map_gas_toll(Decimal("60000"), Decimal("100000")) is None

    assert extract_gas_management_fee("sin cuota") is None
    assert extract_gas_management_fee("gestión de compra: 99 €/mes") is None
    mgmt_d = extract_gas_management_fee("gastos de gestión de compra: 0,15 €/día")
    assert mgmt_d is not None and "€/día" in mgmt_d[2]

    fm1, fd1, v1 = extract_gas_prices_from_desc(
        "Término fijo: 0,20 €/día + gestión de compra: 0,05 €/día. Término variable: 0,08 €/kWh."
    )
    assert fm1 is None and fd1 == Decimal("0.2500") and v1 == Decimal("0.0800")

    fm2, fd2, v2 = extract_gas_prices_from_desc(
        "Término fijo: 0,20 €/día + gestión de compra: 3,00 €/mes. Variable: 0,075 €/kWh."
    )
    assert fm2 is None and fd2 is not None and fd2 > Decimal("0.25") and v2 == Decimal("0.0750")

    fm3, fd3, v3 = extract_gas_prices_from_desc(
        "Término fijo: 5,00 €/mes + gestión de compra: 0,10 €/día. Variable: 0,07 €/kWh."
    )
    assert fd3 is None and fm3 is not None and fm3 > Decimal("7.00") and v3 == Decimal("0.0700")

    fm4, fd4, v4 = extract_gas_prices_from_desc(
        "Término fijo: 5,00 €/mes + gestión de compra: 1,50 €/mes. Variable: 0,065 €/kWh."
    )
    assert fd4 is None and fm4 == Decimal("6.5000") and v4 == Decimal("0.0650")

    # Parse electricidad con basura + COR + clon + >15kW + precios absurdos + dedup
    assert parse_cnmc_electricity_tariffs({"bad": True}) == []
    valid_elec_item = {
        "tipoOferta": "Electricidad",
        "estado": "activa",
        "nombreOferta": "Plan Fijo Test",
        "nombreMarca": "MarcaTest",
        "fechaDesde": "2026-01-01",
        "territorio": "*****",
        "descripcion": "Excedentes a 0,06 €/kWh. Permanencia 6 meses.",
        "electricidad": {
            "tipoPlanElectricidad": "LIBRE",
            "potenciaContratadaMaxima": 10,
            "energiaVerde": True,
        },
        "periodos": [
            {
                "fechaHasta": "2027-12-31",
                "preciofijo": 4.5,
                "franjasElectricidad": [
                    {"refParams": "1HORAPUNTA", "precio": {"potencia": 28}},
                    {"refParams": "2HORAVALLE", "precio": {"potencia": 5}},
                    {"refParams": "3HORAPUNTA", "precio": {"energia": 0.14}},
                    {"refParams": "4HORALLANO", "precio": {"energia": 0.14}},
                    {"refParams": "5HORAVALLE", "precio": {"energia": 0.14}},
                ],
            }
        ],
    }
    raw_elec: list[Any] = [
        "not-a-dict",
        {"tipoOferta": "Gas", "estado": "activa"},
        {"tipoOferta": "Electricidad", "estado": "inactiva"},
        {"tipoOferta": "Electricidad", "estado": "activa", "nombreOferta": "Clon oferta"},
        {"tipoOferta": "Electricidad", "estado": "activa", "electricidad": "bad"},
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "COR"},
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE", "potenciaContratadaMaxima": 25},
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE"},
            "periodos": [],
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE"},
            "periodos": [
                {"franjasElectricidad": [{"refParams": "1HORAPUNTA", "precio": {"potencia": 28}}]}
            ],
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE"},
            "periodos": [
                {
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": 28}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": 5}},
                        {"refParams": "3HORAPUNTA", "precio": {"energia": -0.1}},
                        {"refParams": "4HORALLANO", "precio": {"energia": 0.1}},
                        {"refParams": "5HORAVALLE", "precio": {"energia": 0.1}},
                    ]
                }
            ],
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE"},
            "periodos": [
                {
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": 500}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": 5}},
                        {"refParams": "3HORAPUNTA", "precio": {"energia": 0.1}},
                        {"refParams": "4HORALLANO", "precio": {"energia": 0.1}},
                        {"refParams": "5HORAVALLE", "precio": {"energia": 0.1}},
                    ]
                }
            ],
        },
        {
            "tipoOferta": "Electricidad",
            "estado": "activa",
            "electricidad": {"tipoPlanElectricidad": "LIBRE"},
            "periodos": [
                {
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": 28}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": 5}},
                        {"refParams": "3HORAPUNTA", "precio": {"energia": 3.5}},
                        {"refParams": "4HORALLANO", "precio": {"energia": 0.1}},
                        {"refParams": "5HORAVALLE", "precio": {"energia": 0.1}},
                    ]
                }
            ],
        },
        valid_elec_item,
        # Duplicado exacto para cubrir seen_ids + versión más reciente para dedup
        valid_elec_item,
        {
            **valid_elec_item,
            "fechaDesde": "2026-06-01",
            "territorio": "28***",
            "descripcion": "Plan regional sin permanencia.",
        },
    ]
    elec_parsed = parse_cnmc_electricity_tariffs(raw_elec, reference_date=date(2026, 6, 15))
    assert len(elec_parsed) == 1
    assert elec_parsed[0].marketer == "MarcaTest"
    assert elec_parsed[0].indexed_fee_eur_month == Decimal("4.50")

    # Parse gas con basura, TUR, clon, indexada, duplicado y params malformados
    gas_only_tur = parse_cnmc_gas_tariffs(
        {"bad": True}, ["not-a-dict", {"nombre": "TUR1f", "valor": 5}]
    )
    assert len(gas_only_tur) == 3

    valid_gas_item = {
        "tipoOferta": "Gas",
        "estado": "activa",
        "nombreOferta": "Gas Index Test",
        "nombreMarca": "GasTest",
        "territorio": "*****",
        "descripcion": "Término fijo: 5,20 €/mes. Variable: 0,068 €/kWh.",
        "gas": {
            "tipoPlanGas": "Indexada",
            "consumoGasMinimo": 0,
            "consumoGasMaximo": 5000,
        },
    }
    raw_gas: list[Any] = [
        "bad",
        {"tipoOferta": "Electricidad", "estado": "activa"},
        {"tipoOferta": "Gas", "estado": "inactiva"},
        {"tipoOferta": "Gas", "estado": "activa", "gas": "bad"},
        {"tipoOferta": "Gas", "estado": "activa", "gas": {"tipoPlanGas": "TUR"}},
        {
            "tipoOferta": "Gas",
            "estado": "activa",
            "gas": {"tipoPlanGas": "Fija", "consumoGasMaximo": 999999},
        },
        {
            "tipoOferta": "Gas",
            "estado": "activa",
            "nombreOferta": "Clon gas",
            "gas": {"tipoPlanGas": "Fija", "consumoGasMaximo": 5000},
        },
        {
            "tipoOferta": "Gas",
            "estado": "activa",
            "nombreOferta": "Sin precios",
            "descripcion": "Consultar web",
            "gas": {"tipoPlanGas": "Fija", "consumoGasMaximo": 5000},
        },
        valid_gas_item,
        valid_gas_item,
    ]
    gas_parsed = parse_cnmc_gas_tariffs(raw_gas, [])
    free_gas = [g for g in gas_parsed if g.tariff_type == "FREE_MARKET"]
    assert len(free_gas) == 1
    assert free_gas[0].pricing_mode == "indexada"


# ---------------------------------------------------------------------------
# 3. Adversarial PII & parser suite + redactor/validator coverage
# ---------------------------------------------------------------------------


def test_adversarial_pii_zero_false_positives_and_strict_blocking() -> None:
    """Cero falsos positivos en métricas técnicas/SAC; bloqueo estricto en PII real."""
    safe_samples = [
        "Consumo anual proyectado 3893 kWh según RD 897/2017.",
        "Aviso de peaje de gas para 3650 kWh anuales (RL.2).",
        "Producción solar estimada 1200 MWh y potencia pico 4500 kWp.",
        "Fibra simétrica 1000 Mbps y 10000 Gbps en red troncal.",
        "Euríbor 12M oficial Banco de España: 3.314% (2026-11).",
        "Tarifa 2.0TD con potencia 5000 W, frecuencia 2400 Hz y motor 1500 rpm.",
        "Archivo 2026 pdf, factura 1234 csv, resumen 9999 txt, hora 1200 UTC.",
    ]
    for sample in safe_samples:
        assert_no_pii(sample, context="safe-sample")
        assert not contains_pii(sample)

    # Todos los correos corporativos verificados en insurers_spain.json deben estar permitidos
    raw_ins = files("peseta_core.data").joinpath("insurers_spain.json").read_text(encoding="utf-8")
    ins_data = json.loads(raw_ins)
    note_email_re = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
    verified_emails: set[str] = set()
    for entry in ins_data["insurers"]:
        for key in ("sac_email", "cancellation_email"):
            val = entry.get(key)
            if isinstance(val, str) and "@" in val and val != "[CANAL_NO_VERIFICADO]":
                verified_emails.add(val.strip())
        for m in note_email_re.findall(entry.get("notes", "")):
            verified_emails.add(m.rstrip(".,;:"))
    assert len(verified_emails) >= 5
    for corp_email in verified_emails:
        assert_no_pii(f"Contacto oficial: {corp_email}", context="sac-allowlist")
        assert not contains_pii(corp_email)

    # PII real debe lanzar PiiLeakError y redactarse siempre
    dni = _make_dni(12345678)
    nie = _make_nie("X", 1234567)
    cif_d = _make_cif("B", "1234567", use_letter=False)
    cif_l = _make_cif("Q", "2800001", use_letter=True)
    cif_amb = _make_cif("C", "1234567", use_letter=True)
    iban = _make_iban("00491500051234567892")
    cups = _make_cups("0021000000000001")

    assert is_valid_dni_nie(dni)
    assert is_valid_dni_nie(nie)
    assert not is_valid_dni_nie("INVALIDO")
    assert is_valid_cif(cif_d)
    assert is_valid_cif(cif_l)
    assert is_valid_cif(cif_amb)
    assert not is_valid_cif("X12345670")
    assert not is_valid_cif("BAD")
    assert is_valid_spanish_iban(iban)
    assert is_valid_spanish_plate("1234 BCD")
    assert is_valid_spanish_plate("M-1234-AB")
    assert not is_valid_spanish_plate("3893 kWh")
    assert is_valid_cups(cups)
    assert normalize_identifier("a\u200bb-c.d") == "ABCD"

    pii_samples = [
        "Correo personal: usuario@gmail.com",
        "Corporativo no listado: juan.perez@miempresa.es",
        "Otro: contacto@desconocida.com",
        f"DNI titular: {dni}",
        f"NIE titular: {nie}",
        f"CIF sociedad: {cif_d}",
        f"IBAN cargo: {iban}",
        f"CUPS suministro: {cups}",
        "Matrícula moderna: 1234 BCD",
        "Matrícula provincial: M-1234-AB",
        "Móvil: +34 612 345 678",
        "Fijo: 912 345 678",
        # Ofuscado con caracteres invisibles
        f"DNI\u200b: {dni[:4]}\u200c{dni[4:]}",
    ]
    for sample in pii_samples:
        with pytest.raises(PiiLeakError):
            assert_no_pii(sample, context="adv-pii")
        assert contains_pii(sample)
        red = redact_pii(sample)
        assert red.has_pii
        assert_no_pii(red.redacted_text, context="post-redaction")

    # Casos borde vacíos y solapamiento en redactor
    assert assert_no_pii("") == ""
    assert not contains_pii("")
    assert redact_pii("").redacted_text == ""
    # Dos entidades adyacentes / solapadas (IBAN y teléfono o CUPS con repetición)
    overlap_text = f"IBAN {iban} repite {iban} CUPS {cups} DNI {dni}"
    red_ov = redact_pii(overlap_text)
    assert red_ov.redacted_text.count("[IBAN_1]") == 2
    assert_no_pii(red_ov.redacted_text, context="overlap-redacted")
    assert_no_pii("Texto limpio sin PII.")
    redactor_mod._load_allowlisted_sac_emails.cache_clear()
    assert len(redactor_mod._load_allowlisted_sac_emails()) >= 5


def test_reporting_warnings_sections_for_electricity_and_gas(tmp_path: Path) -> None:
    """Cubre secciones de alertas en el informe Markdown cuando luz y gas emiten warnings."""
    elec = run_electricity_simulation(demo=True).output
    elec_warn = elec.model_copy(update={"warnings": ["Alerta ICP de prueba"]})
    gas = run_gas_simulation(demo=True).output
    gas_warn = gas.model_copy(update={"warnings": ["Alerta peaje de prueba"]})
    md = render_markdown_report(electricity=elec_warn, gas=gas_warn)
    assert "Alerta ICP de prueba" in md
    assert "Alerta peaje de prueba" in md
    assert_no_pii(md, context="report-warnings")
    out_file = tmp_path / "report.md"
    out_file.write_text(md, encoding="utf-8")
    assert out_file.stat().st_size > 100
