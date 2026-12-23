"""Tests de regresión para los hallazgos P1 y P2 de la auditoría ciega (Ronda 1)."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli import __version__
from peseta_cli.cli import app
from peseta_cli.clients.ev_chargers import (
    RawEvCharger,
    _filter_corridor_chargers,
    _serialize_chargers,
    parse_reve_locations_payload,
)
from peseta_cli.mcp import create_mcp_server
from peseta_cli.services.fuel import _photon_geocode
from peseta_cli.storage.db import LocalDatabase
from peseta_core.gas.models import GasConsumptionInput, GasTariff
from peseta_core.gas.simulator import compare_gas_tariffs
from peseta_core.insurance.cancellation import (
    CancellationLetterInput,
    generate_cancellation_letter,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.reporting import render_recent_analyses_report

pytestmark = pytest.mark.unit


def test_p1_1_route_and_ev_cache_compaction_keeps_db_tiny(tmp_path: Path) -> None:
    """Rutas largas se muestrean a <=250 vértices y cargadores lejanos se descartan."""
    db_path = tmp_path / "compact.db"
    db = LocalDatabase(db_path)

    long_poly = [(40.4 + i * 0.0005, -3.7 + i * 0.0012) for i in range(2500)]
    db.save_route_cache("mad-vlc", Decimal("350.0"), Decimal("210.0"), long_poly)
    cached = db.get_cached_route("mad-vlc")
    assert cached is not None
    _, _, stored_poly = cached
    assert len(stored_poly) == 250
    assert stored_poly[0] == (round(long_poly[0][0], 5), round(long_poly[0][1], 5))
    assert stored_poly[-1] == (round(long_poly[-1][0], 5), round(long_poly[-1][1], 5))

    near_chg = RawEvCharger(
        charger_id="near",
        name="Hub A-3",
        operator="Zunder",
        lat=40.42,
        lon=-3.60,
        max_power_kw=Decimal("180"),
        price_eur_kwh=Decimal("0.55"),
        price_source="cpo_curated",
    )
    far_chg = RawEvCharger(
        charger_id="far",
        name="Fuera de ruta",
        operator="Zunder",
        lat=41.20,
        lon=-3.60,
        max_power_kw=Decimal("180"),
        price_eur_kwh=Decimal("0.55"),
        price_source="cpo_curated",
    )
    filtered = _filter_corridor_chargers([near_chg, far_chg], long_poly, corridor_radius_m=5000)
    assert [c.charger_id for c in filtered] == ["near"]

    compact_json = _serialize_chargers(filtered)
    assert '"municipality"' not in compact_json
    assert '"status"' not in compact_json
    db.save_ev_chargers_cache("corridor:mad-vlc", source="reve_live", payload_json=compact_json)
    assert db_path.stat().st_size < 512 * 1024


def test_p1_2_photon_geocode_prefers_city_over_province_centroid() -> None:
    """Photon selecciona el núcleo urbano 'Valencia' (city) frente al centroide provincial."""
    payload = {
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-0.7973474, 39.3342058]},
                "properties": {
                    "countrycode": "ES",
                    "name": "València / Valencia",
                    "state": "Comunitat Valenciana",
                    "type": "county",
                    "osm_value": "administrative",
                },
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-0.3762881, 39.4699075]},
                "properties": {
                    "countrycode": "ES",
                    "name": "València",
                    "state": "Comunitat Valenciana",
                    "type": "city",
                    "osm_value": "city",
                },
            },
        ]
    }
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as client:
        pt = _photon_geocode("Valencia", "https://photon.komoot.io/api", client)
    assert pt.lat == pytest.approx(39.4699075)
    assert pt.lon == pytest.approx(-0.3762881)


def test_p1_3_partial_informe_next_commands_use_valid_cli_flags(tmp_path: Path) -> None:
    """El informe parcial no recomienda el flag inexistente --actual y usa --moviles."""
    md, report = render_recent_analyses_report(
        {
            "luz": {
                "vertical": "luz",
                "source": "cnmc_live",
                "degraded_mode": False,
                "estimated_annual_savings_eur": Decimal("120.00"),
                "summary_label": "Luz 2.0TD",
            }
        }
    )
    assert report.is_partial is True
    assert "seguros" in report.missing_verticals
    assert "--actual" not in md
    assert "peseta seguros poliza.pdf --presupuesto oferta.pdf" in md
    assert "peseta telco --fibra 600 --moviles 50,100" in md

    runner = CliRunner(env={"PESETA_DB_PATH": str(tmp_path / "empty_seg.db")})
    res_help = runner.invoke(app, ["seguros", "--help"])
    assert res_help.exit_code == 0
    assert "--presupuesto" in res_help.output


def test_p1_4_gas_default_baseline_uses_median_ignoring_extreme_outlier() -> None:
    """Sin --importe-actual ni tarifa previa, se usa la mediana evitando outliers extremos."""
    tariffs = [
        GasTariff(
            offer_id="tur-2",
            marketer="COR Referencia (TUR)",
            tariff_name="TUR.2 Gas Natural",
            tariff_type="TUR",
            toll="RL2",
            fixed_eur_month=Decimal("9.50"),
            variable_eur_kwh=Decimal("0.0480"),
        ),
        GasTariff(
            offer_id="free-1",
            marketer="A",
            tariff_name="Libre 1",
            tariff_type="FREE_MARKET",
            toll="RL2",
            fixed_eur_month=Decimal("10.00"),
            variable_eur_kwh=Decimal("0.0750"),
        ),
        GasTariff(
            offer_id="free-2",
            marketer="B",
            tariff_name="Libre 2",
            tariff_type="FREE_MARKET",
            toll="RL2",
            fixed_eur_month=Decimal("10.50"),
            variable_eur_kwh=Decimal("0.0800"),
        ),
        GasTariff(
            offer_id="free-3",
            marketer="C",
            tariff_name="Libre 3",
            tariff_type="FREE_MARKET",
            toll="RL2",
            fixed_eur_month=Decimal("11.00"),
            variable_eur_kwh=Decimal("0.0850"),
        ),
        GasTariff(
            offer_id="free-4",
            marketer="D",
            tariff_name="Libre 4",
            tariff_type="FREE_MARKET",
            toll="RL2",
            fixed_eur_month=Decimal("11.50"),
            variable_eur_kwh=Decimal("0.0900"),
        ),
        GasTariff(
            offer_id="free-outlier",
            marketer="BIROU GAS S.L.",
            tariff_name="Outlier Caro",
            tariff_type="FREE_MARKET",
            toll="RL2",
            fixed_eur_month=Decimal("30.00"),
            variable_eur_kwh=Decimal("0.1800"),
        ),
    ]
    consumption = GasConsumptionInput(
        start_date=date(2026, 10, 1),
        end_date=date(2026, 11, 29),
        consumption_kwh=Decimal("1200"),
        postal_code="34001",
    )
    out, sims = compare_gas_tariffs(
        consumption=consumption,
        tariffs=tariffs,
        input_mode="kwh",
        source="cnmc_live",
    )
    assert out.baseline_total_eur == sims["free-3"].total_eur
    assert out.baseline_total_eur < sims["free-outlier"].total_eur
    assert any("mediana de mercado libre" in item for item in out.assumptions)


def test_p1_5_mcp_server_info_reports_peseta_version() -> None:
    """FastMCP expone la versión real de peseta en lugar de la versión del framework."""

    async def _check() -> str | None:
        server = create_mcp_server()
        return str(server.version) if server.version is not None else None

    assert asyncio.run(_check()) == __version__


def test_p2_legal_letter_clean_body_and_default_reasons() -> None:
    """Las cartas formales omiten metadatos internos y usan motivos legales coherentes."""
    for doc_type, expected_phrase in (
        ("baja", None),
        ("oposicion-subida", "oposición a subida de prima"),
        ("reclamacion-dgsfp", "incumplimiento del preaviso legal de 2 meses"),
    ):
        res = generate_cancellation_letter(
            CancellationLetterInput(
                insurer="Mapfre",
                ramo="HOME",
                document_type=doc_type,  # type: ignore[arg-type]
                expiry_date=date(2027, 3, 15),
                reference_date=date(2027, 2, 25),
                notice_date=date(2027, 2, 23),
            )
        )
        assert "insurers_spain.json" not in res.letter_markdown
        assert "Verificado:" not in res.letter_markdown
        assert_no_pii(res.model_dump_json(), context=f"letter:{doc_type}")
        if expected_phrase is not None:
            assert "no renovación al vencimiento" not in res.letter_markdown
            assert expected_phrase in res.letter_markdown


def test_p2_reve_rejects_anomalous_sub_20cent_dc_price_and_formats_serial_name() -> None:
    """Cargadores DC >=50 kW con tarifa <0.20 EUR/kWh caen a cpo_curated y limpian serie."""
    payload = {
        "data": [
            {
                "id": "LOC1234567890",
                "name": "C6E15BCC22HVGXBEFR",
                "address": "A-67 km 12, Área de Servicio",
                "city": "Palencia",
                "state": "Castilla y León",
                "coordinates": {"latitude": 42.01, "longitude": -4.53},
                "owner": {"name": "ENDESA X WAY, S.L."},
                "status": "ACTIVE",
                "evses": [
                    {
                        "status": "AVAILABLE",
                        "connectors": [
                            {
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 150000,
                                "tariffs": [
                                    {
                                        "tariff": {
                                            "currency": "EUR",
                                            "elements": [
                                                {
                                                    "price_components": [
                                                        {"type": "ENERGY", "price": 0.11}
                                                    ]
                                                }
                                            ],
                                        }
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    chargers = parse_reve_locations_payload(payload, min_power_kw=50)
    assert len(chargers) == 1
    chg = chargers[0]
    assert chg.price_source == "cpo_curated"
    assert chg.price_eur_kwh == Decimal("0.57")
    assert "C6E15BCC22HVGXBEFR" not in chg.name
    assert "ENDESA X WAY" in chg.name
    assert "A-67 km 12" in chg.name
