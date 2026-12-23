"""Tests unitarios Frente C: REE islas, filtro territorial CNMC, excedentes solares e informe."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.cnmc import CnmcPublicClient
from peseta_cli.clients.miteco import MitecoClient, MitecoFetchResult, MitecoStation
from peseta_cli.clients.ree import ReePvpcClient, resolve_ree_geo
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.storage.db import LocalDatabase
from peseta_core.cnmc import (
    extract_surplus_compensation_eur_kwh,
    parse_cnmc_electricity_tariffs,
    parse_cnmc_gas_tariffs,
    parse_cnmc_territorial_scope,
)
from peseta_core.electricity import (
    DEFAULT_SURPLUS_COMPENSATION_EUR_KWH,
    MADRID_TZ,
    ElectricitySimulationOutput,
    ElectricityTariff,
    hours_in_local_day,
    simulate_bill,
)
from peseta_core.fiscal.rules import Territory
from peseta_core.gas import GasSimulationOutput
from peseta_core.privacy import assert_no_pii
from peseta_core.reporting import ReportJsonOutput

pytestmark = pytest.mark.unit


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    """Codifica pares (lat, lon) en polilínea6 de Valhalla (precisión 1e-6)."""
    out: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        ilat = round(lat * 1_000_000)
        ilon = round(lon * 1_000_000)
        for val in (ilat - prev_lat, ilon - prev_lon):
            enc = ~(val << 1) if val < 0 else (val << 1)
            while enc >= 0x20:
                out.append(chr((0x20 | (enc & 0x1F)) + 63))
                enc >>= 5
            out.append(chr(enc + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(out)


def _ree_day_payload(day: date, eur_mwh: str) -> dict[str, Any]:
    return {
        "data": {"type": "Precios mercado", "id": "mer13"},
        "included": [
            {
                "type": "PVPC",
                "id": "1001",
                "attributes": {
                    "title": "PVPC",
                    "values": [
                        {"value": float(eur_mwh), "datetime": local_dt.isoformat()}
                        for local_dt in hours_in_local_day(day, MADRID_TZ)
                    ],
                },
            }
        ],
    }


def _sample_cnmc_scoped_offers() -> list[dict[str, Any]]:
    def _elec(
        name: str,
        url: str,
        territorio: str,
        e_kwh: float,
        desc: str = "",
        p1: float = 30.0,
        p2: float = 10.0,
    ) -> dict[str, Any]:
        return {
            "nombreOferta": name,
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "webOferta": url,
            "territorio": territorio,
            "descripcion": desc,
            "fechaDesde": "2026-12-01T00:00:00.000+00:00",
            "electricidad": {
                "potenciaContratadaMinima": 0,
                "potenciaContratadaMaxima": 15,
                "tipoPlanElectricidad": "Precio fijo",
                "permanenciaElec": False,
                "energiaVerde": True,
            },
            "periodos": [
                {
                    "preciofijo": 0.0,
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": p1, "energia": 0}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": p2, "energia": 0}},
                        {"refParams": "3HORAPUNTA", "precio": {"potencia": 0, "energia": e_kwh}},
                        {"refParams": "4HORALLANO", "precio": {"potencia": 0, "energia": e_kwh}},
                        {"refParams": "5HORAVALLE", "precio": {"potencia": 0, "energia": e_kwh}},
                    ],
                }
            ],
        }

    def _gas(name: str, url: str, territorio: str, desc: str) -> dict[str, Any]:
        return {
            "nombreOferta": name,
            "tipoOferta": "Gas",
            "estado": "Activa",
            "webOferta": url,
            "territorio": territorio,
            "descripcion": desc,
            "fechaDesde": "2026-12-01T00:00:00.000+00:00",
            "gas": {
                "consumoGasMinimo": 0,
                "consumoGasMaximo": 15000,
                "tipoPlanGas": "Precio fijo",
                "permanenciaGas": False,
            },
        }

    pen_only = (
        "01***,02***,03***,04***,05***,06***,08***,09***,1****,2****,"
        "30***,31***,32***,33***,34***,36***,37***,39***,4****,50***"
    )
    return [
        _elec("Nacional Luz", "https://octopusenergy.es/nac", "*****", 0.14),
        _elec(
            "Solar Barata",
            "https://niba.es/solar",
            "*****",
            0.13,
            desc="Compensación de excedentes: 0,06 €/kWh",
        ),
        _elec(
            "Nufri Peninsula",
            "https://energianufri.com/pen",
            pen_only,
            0.10,
            desc="En caso de autoconsumo compensada a un precio fijo de 40€/MWh.",
        ),
        _elec("Balear Fija", "https://endesa.com/bal", "07***", 0.11),
        _elec(
            "Canarias Alisios",
            "https://disagrupo.es/alisios",
            "35***,38***",
            0.12,
            desc="No compatible con puntos de suministro con Autoconsumo.",
        ),
        _elec("Cat Constante", "https://estabanell.com/cat", "08***,17***,25***,43***", 0.09),
        _elec(
            "Solo Pais Vasco Text",
            "https://euskaltelluzygas.com/pv",
            "*****",
            0.08,
            desc="Oferta exclusiva País Vasco",
        ),
        _gas(
            "Gas Peninsula",
            "https://naturgy.es/gas",
            pen_only,
            "Término fijo: 7,50 €/mes\nTérmino variable: 0,045 €/kWh",
        ),
        _gas(
            "Gas Baleares",
            "https://endesa.com/gasbal",
            "07***",
            "Término fijo: 8,00 €/mes\nTérmino variable: 0,052 €/kWh",
        ),
        _gas(
            "Gas Nacional",
            "https://repsol.es/gasnac",
            "*****",
            "Término fijo: 9,00 €/mes\nTérmino variable: 0,055 €/kWh",
        ),
        _gas(
            "Gas Cataluna",
            "https://catgas.cat/rl2",
            "08***,17***,25***,43***",
            "Término fijo: 6,50 €/mes\nTérmino variable: 0,042 €/kWh",
        ),
        _gas(
            "Gas Canarias",
            "https://disagrupo.es/gascan",
            "35***,38***",
            "Término fijo: 7,00 €/mes\nTérmino variable: 0,049 €/kWh",
        ),
    ]


@pytest.mark.parametrize(
    ("territory", "postal_code", "explicit_terr", "expected_id", "expected_limit"),
    [
        ("PENINSULA_BALEARES", "28013", None, 8741, "peninsular"),
        ("PENINSULA_BALEARES", None, "peninsula", 8741, "peninsular"),
        ("CANARIAS", "35001", None, 8742, "canarias"),
        ("CANARIAS", None, "canarias", 8742, "canarias"),
        ("PENINSULA_BALEARES", "07001", None, 8743, "baleares"),
        ("PENINSULA_BALEARES", None, "baleares", 8743, "baleares"),
        ("CEUTA", "51001", None, 8744, "ceuta"),
        ("MELILLA", "52001", None, 8745, "melilla"),
    ],
)
def test_resolve_ree_geo_all_five_territories_including_baleares_without_cp(
    territory: Territory,
    postal_code: str | None,
    explicit_terr: str | None,
    expected_id: int,
    expected_limit: str,
) -> None:
    """Resuelve los 5 geo_id oficiales (8741-8745) incluyendo Baleares sin CP 07*."""
    assert resolve_ree_geo(
        territory=territory,
        postal_code=postal_code,
        explicit_territory=explicit_terr,
    ) == (expected_id, expected_limit)


def test_ree_cache_pvpc_separates_all_five_geo_ids(tmp_path: Path) -> None:
    """cache_pvpc almacena y devuelve series independientes para 8741..8745."""
    db = LocalDatabase(tmp_path / "ree_5.db")
    target_day = date(2026, 4, 1)
    price_by_geo = {
        "8741": "101.00",
        "8742": "102.00",
        "8743": "103.00",
        "8744": "104.00",
        "8745": "105.00",
    }
    seen_calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        gid = request.url.params["geo_ids"]
        glim = request.url.params["geo_limit"]
        seen_calls.append((gid, glim))
        return httpx.Response(200, json=_ree_day_payload(target_day, price_by_geo[gid]))

    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport) as http_client:
        client = ReePvpcClient(db=db, http_client=http_client)
        now = datetime(2026, 4, 2, 10, 0, tzinfo=UTC)
        cases: list[tuple[Territory, str | None, str | None, int, str]] = [
            ("PENINSULA_BALEARES", "28013", None, 8741, "peninsular"),
            ("CANARIAS", "35001", None, 8742, "canarias"),
            ("PENINSULA_BALEARES", None, "baleares", 8743, "baleares"),
            ("CEUTA", "51001", None, 8744, "ceuta"),
            ("MELILLA", "52001", None, 8745, "melilla"),
        ]
        for terr, cp, exp_terr, exp_gid, exp_lim in cases:
            res = client.fetch_pvpc(
                target_day,
                target_day,
                territory=terr,
                postal_code=cp,
                explicit_territory=exp_terr,
                now_utc=now,
            )
            assert res.geo_id == exp_gid
            assert res.geo_limit == exp_lim
            assert res.prices[0].price_eur_kwh == Decimal(price_by_geo[str(exp_gid)]) / Decimal(
                "1000"
            )

    assert len(seen_calls) == 5
    with sqlite3.connect(db.db_path) as conn:
        rows = conn.execute("SELECT DISTINCT geo_id FROM cache_pvpc ORDER BY geo_id").fetchall()
    assert [r[0] for r in rows] == [8741, 8742, 8743, 8744, 8745]


def test_electricity_service_exposes_ree_geo_id_for_baleares(tmp_path: Path) -> None:
    """run_electricity_simulation(--territorio baleares) fija ree_geo_id=8743 y lo documenta."""
    db = LocalDatabase(tmp_path / "bal.db")
    today = datetime.now(MADRID_TZ).date()
    start_day = today - timedelta(days=2)

    def _ree_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["geo_ids"] == "8743"
        assert request.url.params["geo_limit"] == "baleares"
        vals = []
        cursor = start_day
        while cursor <= today:
            for local_dt in hours_in_local_day(cursor, MADRID_TZ):
                vals.append({"value": 110.0, "datetime": local_dt.isoformat()})
            cursor += timedelta(days=1)
        return httpx.Response(
            200,
            json={"included": [{"id": "1001", "attributes": {"title": "PVPC", "values": vals}}]},
        )

    def _cnmc_handler(request: httpx.Request) -> httpx.Response:
        if "parametros" in str(request.url):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=_sample_cnmc_scoped_offers())

    with (
        httpx.Client(transport=httpx.MockTransport(_ree_handler)) as ree_http,
        httpx.Client(transport=httpx.MockTransport(_cnmc_handler)) as cnmc_http,
    ):
        bundle = run_electricity_simulation(
            kwh_p1=Decimal("30"),
            kwh_p2=Decimal("30"),
            kwh_p3=Decimal("40"),
            billing_days=3,
            territorio="baleares",
            db=db,
            ree_client=ReePvpcClient(db=db, http_client=ree_http),
            cnmc_client=CnmcPublicClient(db=db, http_client=cnmc_http),
            use_profile=False,
        )

    out = bundle.output
    assert out.ree_geo_id == 8743
    assert any("8743" in a for a in out.assumptions)
    assert "Baleares" in bundle.profile_label
    assert_no_pii(out.model_dump_json(), context="electricity baleares output")


def test_cnmc_territorial_scope_parsing_and_surplus_extraction() -> None:
    """Parsea máscaras CP CNMC, restricciones en texto y tarifas de excedentes solares."""
    assert parse_cnmc_territorial_scope("*****") == (False, "nacional", [], [])
    assert parse_cnmc_territorial_scope("07***") == (True, "baleares", ["baleares"], ["07"])
    assert parse_cnmc_territorial_scope("35***,38***") == (
        True,
        "canarias",
        ["canarias"],
        ["35", "38"],
    )
    is_loc, scope, terrs, provs = parse_cnmc_territorial_scope("08***,17***,25***,43***")
    assert is_loc is True
    assert scope == "regional"
    assert terrs == ["peninsula"]
    assert provs == ["08", "17", "25", "43"]

    is_loc_txt, scope_txt, _, provs_txt = parse_cnmc_territorial_scope(
        "*****", "Oferta exclusiva País Vasco"
    )
    assert is_loc_txt is True
    assert scope_txt == "regional"
    assert provs_txt == ["01", "20", "48"]

    assert extract_surplus_compensation_eur_kwh(
        "Precio energía excedentaria del autoconsumo 0,06 €/kWh"
    ) == Decimal("0.060000")
    assert extract_surplus_compensation_eur_kwh(
        "La energía excedentaria será compensada a un precio fijo de 40€/MWh."
    ) == Decimal("0.040000")
    assert extract_surplus_compensation_eur_kwh(
        "No compatible con puntos de suministro con Autoconsumo."
    ) == Decimal("0")
    assert extract_surplus_compensation_eur_kwh("Tarifa normal sin mención solar") is None

    offers = _sample_cnmc_scoped_offers()
    elec_tariffs = parse_cnmc_electricity_tariffs(offers, reference_date=date(2026, 12, 20))
    by_name = {t.tariff_name: t for t in elec_tariffs}
    assert by_name["Solar Barata"].surplus_compensation_eur_kwh == Decimal("0.060000")
    assert by_name["Nufri Peninsula"].surplus_compensation_eur_kwh == Decimal("0.040000")
    assert by_name["Nufri Peninsula"].territorial_scope == "peninsula"
    assert by_name["Canarias Alisios"].surplus_compensation_eur_kwh == Decimal("0")
    assert by_name["Canarias Alisios"].territorial_scope == "canarias"
    assert by_name["Solo Pais Vasco Text"].allowed_provinces == ["01", "20", "48"]

    gas_tariffs = parse_cnmc_gas_tariffs(offers, reference_date=date(2026, 12, 20))
    g_by_name = {t.tariff_name: t for t in gas_tariffs}
    assert g_by_name["Gas Peninsula"].territorial_scope == "peninsula"
    assert g_by_name["Gas Baleares"].allowed_provinces == ["07"]
    assert g_by_name["Gas Cataluna"].allowed_provinces == ["08", "17", "25", "43"]


def test_cnmc_filter_excludes_other_territories_and_incluir_locales_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Usuario de Canarias no ve ofertas solo península/Cataluña salvo --incluir-locales."""
    monkeypatch.setenv("PESETA_CNMC_LIVE", "on")
    db = LocalDatabase(tmp_path / "filter.db")

    def _cnmc_handler(request: httpx.Request) -> httpx.Response:
        if "parametros" in str(request.url):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=_sample_cnmc_scoped_offers())

    with httpx.Client(transport=httpx.MockTransport(_cnmc_handler)) as cnmc_http:
        cnmc = CnmcPublicClient(db=db, http_client=cnmc_http)
        # Electricidad: Canarias (CP 35001)
        filtered_e = run_electricity_simulation(
            kwh_p1=Decimal("50"),
            kwh_p2=Decimal("50"),
            kwh_p3=Decimal("80"),
            billing_days=30,
            postal_code="35001",
            incluir_locales=False,
            db=db,
            ree_client=ReePvpcClient(
                db=db,
                http_client=httpx.Client(
                    transport=httpx.MockTransport(lambda _: httpx.Response(500))
                ),
            ),
            cnmc_client=cnmc,
            use_profile=False,
        )
        names_filtered = {c.tariff_name for c in filtered_e.output.report.comparisons}
        assert "Canarias Alisios" in names_filtered
        assert "Nacional Luz" in names_filtered
        assert "Nufri Peninsula" not in names_filtered
        assert "Cat Constante" not in names_filtered
        assert "Balear Fija" not in names_filtered
        assert "Solo Pais Vasco Text" not in names_filtered
        assert any("excluida" in a for a in filtered_e.output.assumptions)

        unfiltered_e = run_electricity_simulation(
            kwh_p1=Decimal("50"),
            kwh_p2=Decimal("50"),
            kwh_p3=Decimal("80"),
            billing_days=30,
            postal_code="35001",
            incluir_locales=True,
            db=db,
            ree_client=ReePvpcClient(
                db=db,
                http_client=httpx.Client(
                    transport=httpx.MockTransport(lambda _: httpx.Response(500))
                ),
            ),
            cnmc_client=cnmc,
            use_profile=False,
        )
        names_all = {c.tariff_name for c in unfiltered_e.output.report.comparisons}
        assert "Nufri Peninsula" in names_all
        assert "Cat Constante" in names_all
        assert "Solo Pais Vasco Text" in names_all

        # Gas: Canarias (CP 35001)
        filtered_g = run_gas_simulation(
            kwh=Decimal("1000"),
            days=60,
            toll="RL2",
            postal_code="35001",
            incluir_locales=False,
            db=db,
            cnmc_client=cnmc,
            use_profile=False,
        )
        g_names_filt = {c.tariff_name for c in filtered_g.output.comparisons}
        assert "Gas Canarias" in g_names_filt
        assert "Gas Nacional" in g_names_filt
        assert "Gas Peninsula" not in g_names_filt
        assert "Gas Baleares" not in g_names_filt
        assert "Gas Cataluna" not in g_names_filt
        assert any("excluida" in a for a in filtered_g.output.assumptions)

        unfiltered_g = run_gas_simulation(
            kwh=Decimal("1000"),
            days=60,
            toll="RL2",
            postal_code="35001",
            incluir_locales=True,
            db=db,
            cnmc_client=cnmc,
            use_profile=False,
        )
        g_names_all = {c.tariff_name for c in unfiltered_g.output.comparisons}
        assert "Gas Peninsula" in g_names_all
        assert "Gas Baleares" in g_names_all
        assert "Gas Cataluna" in g_names_all


def test_solar_surplus_rd244_math_and_strict_energy_term_cap() -> None:
    """Compensación RD 244/2019: resta de energía y jamás deja energía negativa ni toca potencia."""
    tariff = ElectricityTariff(
        offer_id="solar-test",
        marketer="Test Solar",
        tariff_name="Solar 24h",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("30.00"),
        power_p2_eur_kw_year=Decimal("10.00"),
        energy_p1_eur_kwh=Decimal("0.20"),
        energy_p2_eur_kwh=Decimal("0.20"),
        energy_p3_eur_kwh=Decimal("0.20"),
        surplus_compensation_eur_kwh=Decimal("0.06"),
    )
    base = simulate_bill(
        tariff=tariff,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("50"),
    )
    assert base.energy_eur == Decimal("30.00")
    assert base.surplus_compensation_eur == Decimal("0.00")

    # Caso 1: sin tope (100 kWh * 0.06 = 6.00 EUR < 30.00 EUR)
    partial = simulate_bill(
        tariff=tariff,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("50"),
        surplus_kwh=Decimal("100"),
    )
    assert partial.surplus_kwh == Decimal("100.00")
    assert partial.surplus_compensation_eur == Decimal("6.00")
    assert partial.energy_eur == Decimal("24.00")
    assert partial.power_eur == base.power_eur
    assert partial.meter_rental_eur == base.meter_rental_eur

    # Caso 2: tope estricto RD 244/2019 (1000 kWh * 0.06 = 60.00 EUR > 30.00 EUR energía!)
    capped = simulate_bill(
        tariff=tariff,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("50"),
        surplus_kwh=Decimal("1000"),
    )
    assert capped.surplus_compensation_eur == Decimal("30.00")
    assert capped.energy_eur == Decimal("0.00")
    assert capped.power_eur == base.power_eur
    assert capped.meter_rental_eur == base.meter_rental_eur
    assert any("RD 244/2019" in w for w in capped.warnings)

    # Caso 3: tarifa sin compensación explícita (0 EUR/kWh)
    no_comp_tariff = tariff.model_copy(update={"surplus_compensation_eur_kwh": Decimal("0")})
    no_comp = simulate_bill(
        tariff=no_comp_tariff,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("50"),
        surplus_kwh=Decimal("100"),
    )
    assert no_comp.surplus_compensation_eur == Decimal("0.00")
    assert no_comp.energy_eur == Decimal("30.00")

    # Caso 4: tarifa sin precio explícito usa tasa conservadora por defecto
    default_tariff = tariff.model_copy(update={"surplus_compensation_eur_kwh": None})
    default_res = simulate_bill(
        tariff=default_tariff,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.60"),
        contracted_power_p2_kw=Decimal("4.60"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("50"),
        surplus_kwh=Decimal("100"),
    )
    assert default_res.surplus_compensation_eur == Decimal("100") * (
        DEFAULT_SURPLUS_COMPENSATION_EUR_KWH
    )


def test_recent_analyses_persistence_and_real_informe_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persiste luz, gas y ruta no-demo y valida informe vacío (exit 2), parcial y completo."""
    db_file = tmp_path / "report.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_file))
    db = LocalDatabase(db_file)
    runner = CliRunner()

    # 1. DB vacía sin --demo -> exit code 2 (humano y --json)
    res_empty = runner.invoke(app, ["informe"])
    assert res_empty.exit_code == 2
    res_empty_json = runner.invoke(app, ["informe", "--json"])
    assert res_empty_json.exit_code == 2

    # 2. Persistir ejecuciones reales de luz, gas y ruta
    run_electricity_simulation(
        kwh_p1=Decimal("100"),
        kwh_p2=Decimal("100"),
        kwh_p3=Decimal("150"),
        billing_days=30,
        current_bill_eur=Decimal("120"),
        excedentes_kwh=Decimal("50"),
        offline=True,
        db=db,
        use_profile=False,
    )
    run_gas_simulation(
        kwh=Decimal("1200"),
        days=60,
        current_eur=Decimal("150"),
        offline=True,
        db=db,
        use_profile=False,
    )

    route_shape = _encode_polyline6([(40.4168, -3.7038), (40.4500, -3.6600), (40.5000, -3.6000)])

    def _valhalla_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 50.0, "time": 2400.0, "has_ferry": False},
                    "legs": [
                        {
                            "summary": {"has_ferry": False},
                            "maneuvers": [],
                            "shape": route_shape,
                        }
                    ],
                }
            },
        )

    class _FakeMiteco(MitecoClient):
        def fetch_stations(
            self,
            *,
            offline: bool = False,
            now_utc: datetime | None = None,
        ) -> MitecoFetchResult:
            del offline, now_utc
            return MitecoFetchResult(
                stations=[
                    MitecoStation(
                        station_id="st-1",
                        rotulo="BARATA",
                        municipality="MADRID",
                        province="MADRID",
                        address="CALLE UNO",
                        schedule="24H",
                        lat=40.42,
                        lon=-3.70,
                        prices={"G95E5": Decimal("1.400")},
                    ),
                    MitecoStation(
                        station_id="st-2",
                        rotulo="CARA",
                        municipality="MADRID",
                        province="MADRID",
                        address="CALLE DOS",
                        schedule="24H",
                        lat=40.45,
                        lon=-3.66,
                        prices={"G95E5": Decimal("1.650")},
                    ),
                ],
                source="miteco_fake",
                degraded_mode=False,
                data_freshness=datetime(2026, 12, 23, 0, 0, tzinfo=UTC),
            )

        def fetch_stations_for_corridor(
            self,
            polyline: Sequence[tuple[float, float]],
            fuel_type: Any,
            *,
            offline: bool = False,
            now_utc: datetime | None = None,
        ) -> MitecoFetchResult:
            del polyline, fuel_type
            return self.fetch_stations(offline=offline, now_utc=now_utc)

    with httpx.Client(transport=httpx.MockTransport(_valhalla_handler)) as val_http:
        fuel_bundle = run_fuel_optimization(
            origin="40.4168,-3.7038",
            destination="40.5000,-3.6000",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            include_qr=False,
            db=db,
            valhalla_url="https://valhalla.test",
            valhalla_http_client=val_http,
            miteco_client=_FakeMiteco(db=db),
            use_profile=False,
        )
    assert fuel_bundle.result.best_stop is not None

    analyses = db.get_recent_analyses()
    assert {"luz", "gas", "ruta"}.issubset(analyses.keys())
    ruta_meta = json.loads(analyses["ruta"]["payload_json"])
    assert ruta_meta["annualized"] is False
    assert ruta_meta["unit"] == "EUR/ruta"

    # 3. Informe parcial (3 verticales: luz, gas, ruta -> faltan telco, seguros)
    res_partial = runner.invoke(app, ["informe", "--json"])
    assert res_partial.exit_code == 0, res_partial.output
    partial = ReportJsonOutput.model_validate_json(res_partial.stdout)
    assert partial.demo is False
    assert partial.is_partial is True
    assert partial.included_verticals == ["luz", "gas", "ruta"]
    assert partial.missing_verticals == ["telco", "seguros", "hipoteca"]
    # Ruta NO debe sumarse al total anual recurrente
    assert partial.total_annual_savings_eur == (
        partial.electricity_savings_eur + partial.gas_savings_eur
    )
    assert partial.fuel_route_savings_eur >= Decimal("0.00")
    assert "no anualizado" in partial.markdown.lower()
    assert_no_pii(partial.markdown, context="partial real informe md")

    # 4. Informe completo (5 verticales)
    db.save_recent_analysis(
        "telco",
        source="curated_telco",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("180.00"),
        summary_label="Fibra 600 + 2 líneas",
        payload_json='{"best_annual_eur":"420.00"}',
    )
    db.save_recent_analysis(
        "seguros",
        source="pdf_ai",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("95.50"),
        summary_label="Auto todo riesgo",
        payload_json='{"line":"AUTO"}',
    )
    db.save_recent_analysis(
        "hipoteca",
        source="local:decimal_engine",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("420.00"),
        summary_label="Hipoteca bonificaciones",
        payload_json='{"analysis_type":"bonificaciones"}',
    )
    res_full = runner.invoke(app, ["informe", "--json"])
    assert res_full.exit_code == 0, res_full.output
    full = ReportJsonOutput.model_validate_json(res_full.stdout)
    assert full.demo is False
    assert full.is_partial is False
    assert full.included_verticals == ["luz", "gas", "ruta", "telco", "seguros", "hipoteca"]
    assert full.missing_verticals == []
    assert full.total_annual_savings_eur == (
        full.electricity_savings_eur
        + full.gas_savings_eur
        + Decimal("180.00")
        + Decimal("95.50")
        + Decimal("420.00")
    )
    assert_no_pii(full.model_dump_json(), context="full real informe json")

    # 5. Demo intacto
    res_demo = runner.invoke(app, ["informe", "--demo", "--json"])
    assert res_demo.exit_code == 0, res_demo.output
    demo_out = ReportJsonOutput.model_validate_json(res_demo.stdout)
    assert demo_out.demo is True
    assert demo_out.is_partial is False
    assert demo_out.included_verticals == ["luz", "gas", "ruta", "telco", "seguros", "hipoteca"]

    # 6. CLI validación --excedentes-kwh negativo -> exit code 2
    res_neg = runner.invoke(
        app,
        ["luz", "--kwh-p1", "10", "--excedentes-kwh", "-5", "--offline", "--json"],
    )
    assert res_neg.exit_code == 2

    # 7. CLI luz --demo --json expone ree_geo_id
    res_luz_demo = runner.invoke(app, ["luz", "--demo", "--json"])
    assert res_luz_demo.exit_code == 0, res_luz_demo.output
    luz_demo = ElectricitySimulationOutput.model_validate_json(res_luz_demo.stdout)
    assert luz_demo.ree_geo_id == 8741

    # 8. CLI gas --demo --json intacto
    res_gas_demo = runner.invoke(app, ["gas", "--demo", "--json"])
    assert res_gas_demo.exit_code == 0, res_gas_demo.output
    GasSimulationOutput.model_validate_json(res_gas_demo.stdout)
