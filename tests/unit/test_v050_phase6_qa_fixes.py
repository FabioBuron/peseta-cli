"""Tests de regresión de Fase 6A: hallazgos P1/P2 de Blind QA R1 y revisión cross-model."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.bde import BDE_EURIBOR_12M_SERIES, BdeEuriborClient
from peseta_cli.clients.ev_chargers import EvChargersClient
from peseta_cli.mcp.server import generate_cancellation_letter
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.mortgage import run_mortgage_switch
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity import ElectricityTariff, simulate_bill
from peseta_core.ev import EvRouteError, compute_dc_charging_metrics
from peseta_core.gas.models import GasConsumptionInput, GasTariff
from peseta_core.gas.simulator import compare_gas_tariffs
from peseta_core.mortgage import (
    compare_mortgage_switch,
    compute_savings_irpf_tax,
    simulate_french_schedule,
    simulate_mortgage_prepayment,
)
from peseta_core.mortgage.models import EuriborSnapshot

pytestmark = pytest.mark.unit
runner = CliRunner()


def test_mortgage_french_schedule_no_phantom_month_and_600_months() -> None:
    """150k/3.40%/240m cierra exactamente en 240 meses (y 600m no desborda)."""
    pmt, actual_m, _, _ = simulate_french_schedule(Decimal("150000"), Decimal("3.40"), 240)
    assert pmt == Decimal("862.25")
    assert actual_m == 240

    prep = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        tin_pct=Decimal("3.40"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="variable",
        anios_transcurridos=3,
        rendimiento_alternativo_pct=Decimal("3.20"),
    )
    assert prep.plazo_meses == 240
    assert prep.reduce_payment.new_remaining_months == 240
    assert any("19/21/23/27/30 %" in a for a in prep.assumptions)

    # 600 meses (límite máximo) no debe lanzar error de validación por redondeo a 601
    prep_600 = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("200000"),
        tin_pct=Decimal("3.40"),
        plazo_meses=600,
        importe_amortizar_eur=Decimal("10000"),
    )
    assert prep_600.plazo_meses == 600
    assert prep_600.reduce_payment.new_remaining_months == 600


def test_mortgage_irpf_top_bracket_30_pct_and_euribor_override_precision(
    tmp_path: Path,
) -> None:
    """Tramo superior IRPF ahorro (>300k) tributa al 30%; override sin URL BdE y 3 dec."""
    # Base 400.000 EUR:
    # 6000*0.19=1140 + 44000*0.21=9240 + 150000*0.23=34500 + 100000*0.27=27000 + 100000*0.30=30000
    tax, _ = compute_savings_irpf_tax(Decimal("400000"))
    assert tax == Decimal("101880.00")

    sw_override = run_mortgage_switch(
        capital_pendiente_eur=Decimal("160000"),
        plazo_meses=240,
        current_modality="variable",
        current_spread_pct=Decimal("1.10"),
        new_modality="fija",
        new_tin_pct=Decimal("2.65"),
        euribor_override_pct=Decimal("2.850"),
        offline=True,
        db=LocalDatabase(tmp_path / "ov.db"),
    )
    assert sw_override.euribor is not None
    assert sw_override.euribor.source == "user_override"
    assert sw_override.euribor.source_url == ""

    # 3 decimales preservados en current_tin_pct y sensitivity[].euribor_pct
    sw_live = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("160000"),
        plazo_meses=240,
        current_modality="variable",
        current_spread_pct=Decimal("1.10"),
        new_modality="fija",
        new_tin_pct=Decimal("2.65"),
        euribor=EuriborSnapshot(
            rate_pct=Decimal("3.314"),
            reference_period="2026-11",
            source="bde_live",
            verified_at=date(2026, 12, 23),
            source_url="https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv",
        ),
    )
    assert sw_live.current_tin_pct == Decimal("4.414")
    assert sw_live.sensitivity[1].euribor_pct == Decimal("3.314")


def test_sqlite_zlib_compression_legacy_json_corrupt_and_atomic_v8_migration(
    tmp_path: Path,
) -> None:
    """Comprime cachés JSON grandes (>3x), lee legado UTF-8, descarta corruptas y migra v7->v8."""
    db_path = tmp_path / "zlib_test.db"
    db = LocalDatabase(db_path)

    big_payload = json.dumps(
        [
            {"id": f"st-{i}", "name": "Estación de Servicio Repetitiva", "price": "1.459"}
            for i in range(400)
        ]
    )
    raw_len = len(big_payload.encode("utf-8"))
    db.save_catalog_cache(
        "electricity",
        snapshot_id="s1",
        catalog_source="cnmc_live",
        payload_json=big_payload,
    )
    db.save_miteco_cache(big_payload, cache_key="prov:28:prod:1")
    db.save_ev_chargers_cache("ev:corridor", source="reve_live", payload_json=big_payload)

    with sqlite3.connect(db_path) as conn:
        for tbl, key_col, key_val in (
            ("cache_catalogs", "kind", "electricity"),
            ("cache_miteco", "cache_key", "prov:28:prod:1"),
            ("cache_ev_chargers", "cache_key", "ev:corridor"),
        ):
            blob = conn.execute(
                f"SELECT payload_json FROM {tbl} WHERE {key_col} = ?", (key_val,)
            ).fetchone()[0]
            assert isinstance(blob, bytes) and blob.startswith(b"Z1")
            assert len(blob) * 3 < raw_len

    assert db.get_cached_catalog("electricity") is not None
    assert db.get_cached_catalog("electricity")[3] == json.dumps(  # type: ignore[index]
        json.loads(big_payload), separators=(",", ":"), ensure_ascii=False
    )
    assert db.get_cached_miteco(cache_key="prov:28:prod:1") is not None
    assert db.get_cached_ev_chargers("ev:corridor") is not None

    # Legado UTF-8 sin comprimir + blob Z1 corrupto se descarta
    now_iso = datetime.now(UTC).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('gas', 's0', 'cnmc_live', ?, '[]')",
            (now_iso,),
        )
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('rawb', 's0', 'cnmc_live', ?, ?)",
            (now_iso, b"[]"),
        )
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('badutf', 's0', 'cnmc_live', ?, ?)",
            (now_iso, b"\xff\xfe"),
        )
        conn.execute(
            "INSERT INTO cache_catalogs VALUES ('bad', 's0', 'cnmc_live', ?, ?)",
            (now_iso, b"Z1not-valid-zlib"),
        )
        conn.execute(
            "INSERT INTO cache_miteco VALUES ('bad_m', ?, ?)",
            (now_iso, b"Z1corrupt"),
        )
        conn.execute(
            "INSERT INTO cache_ev_chargers VALUES ('bad_e', 'reve_live', ?, ?)",
            (now_iso, b"Z1corrupt"),
        )
    assert db.get_cached_catalog("gas") is not None
    assert db.get_cached_catalog("rawb") is not None
    assert db.get_cached_catalog("badutf") is None
    assert db.get_cached_catalog("bad") is None
    assert db.get_stale_catalog_cache("bad") is None
    assert db.get_cached_miteco(cache_key="bad_m") is None
    assert db.get_stale_cached_miteco(cache_key="bad_m") is None
    assert db.get_cached_ev_chargers("bad_e") is None

    # Migración atómica v7 -> v8 sobrevive incluso a tabla recent_analyses_v8 huérfana previa
    v7_path = tmp_path / "orphan_v7.db"
    with sqlite3.connect(v7_path) as c7:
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
        c7.execute("CREATE TABLE recent_analyses_v8 (dummy INTEGER)")
        c7.execute("PRAGMA user_version = 7")
    db7 = LocalDatabase(v7_path)
    assert db7.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert "recent_analyses_v8" not in db7.list_tables()


def test_virtual_battery_fee_is_ex_vat_and_reconciles_to_cent() -> None:
    """Cuota de batería virtual ex-IVA gravada dentro de vat_eur; suma exacta al céntimo."""
    market = ElectricityTariff(
        offer_id="vb-vat-test",
        marketer="Solar Test",
        tariff_name="Solar BV",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("30.00"),
        power_p2_eur_kw_year=Decimal("10.00"),
        energy_p1_eur_kwh=Decimal("0.15"),
        energy_p2_eur_kwh=Decimal("0.15"),
        energy_p3_eur_kwh=Decimal("0.15"),
        surplus_compensation_eur_kwh=Decimal("0.05"),
    )
    res = simulate_bill(
        tariff=market,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("50"),
        consumption_p3_kwh=Decimal("80"),
        surplus_kwh=Decimal("450"),
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("2.00"),
    )
    assert res.virtual_battery_fee_eur < Decimal("2.10")  # ex-IVA (~1.97 EUR para 30 días)
    expected_vat = (
        (
            res.power_eur
            + res.energy_eur
            + res.bono_social_financing_eur
            - res.bono_social_discount_eur
            + res.iee_eur
        )
        * Decimal("0.21")
        + (res.meter_rental_eur + res.virtual_battery_fee_eur) * Decimal("0.21")
    ).quantize(Decimal("0.01"))
    assert abs(res.vat_eur - expected_vat) <= Decimal("0.01")
    reconciled = (
        res.power_eur
        + res.energy_eur
        + res.bono_social_financing_eur
        - res.bono_social_discount_eur
        + res.iee_eur
        + res.meter_rental_eur
        + res.virtual_battery_fee_eur
        + res.vat_eur
        - res.virtual_battery_applied_eur
    )
    assert reconciled == res.total_eur


def test_ev_home_charging_with_current_bill_recomputes_apples_to_apples_baseline(
    tmp_path: Path,
) -> None:
    """Al combinar --km-mensuales-ev con --importe-actual, recalcula base con EV y avisa."""
    bundle = run_electricity_simulation(
        kwh_p1=Decimal("80"),
        kwh_p2=Decimal("80"),
        kwh_p3=Decimal("100"),
        billing_days=30,
        current_bill_eur=Decimal("55.00"),
        km_mensuales_ev=Decimal("1200"),
        consumo_ev_kwh_100km=Decimal("16"),
        offline=True,
        db=LocalDatabase(tmp_path / "ev_base.db"),
        use_profile=False,
    )
    assert bundle.output.ev_home_charging_kwh == Decimal("192.00")
    assert bundle.output.report.baseline_total_eur != Decimal("55.00")
    assert bundle.output.report.baseline_total_eur > Decimal("55.00")
    assert any("no incluye los +192.00 kWh" in w for w in bundle.output.warnings)


def test_rich_80_columns_no_truncation_mortgage_and_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 80 columnas, hipoteca bonificaciones y seguros directorio no truncan datos clave."""
    monkeypatch.setenv("COLUMNS", "80")

    r_mort = runner.invoke(
        app,
        [
            "hipoteca",
            "bonificaciones",
            "--capital",
            "180000",
            "--plazo-meses",
            "300",
            "--tin-sin-bonificar",
            "3.60",
            "--producto",
            "vida:490:180:0.30",
            "--producto",
            "hogar:320:220:0.10",
            "--producto",
            "nomina:0:0:0.20",
        ],
    )
    assert r_mort.exit_code == 0, r_mort.output
    assert "COMPEN…" not in r_mort.output
    assert "MANTE…" not in r_mort.output
    assert "…" not in r_mort.output

    r_dir = runner.invoke(app, ["seguros", "directorio", "--buscar", "Mapfre"])
    assert r_dir.exit_code == 0, r_dir.output
    assert "reclamaciones…" not in r_dir.output
    assert "https://www.m…" not in r_dir.output
    assert "SAC email:" in r_dir.output
    assert "Dir. postal:" in r_dir.output

    r_dir_all = runner.invoke(app, ["seguros", "directorio"])
    assert r_dir_all.exit_code == 0, r_dir_all.output
    assert "Usa '--buscar <aseguradora>'" in r_dir_all.output


def test_p2_fixes_ev_cache_degraded_zero_power_bde_sqlite_gas_qr_help_and_mcp(
    tmp_path: Path,
) -> None:
    """Cubre los 6 ajustes P2: Overpass cache degraded, 0 kW, BdE sqlite, gas QR, help y MCP."""
    # 1. overpass_live:cache conserva degraded_mode=True
    db = LocalDatabase(tmp_path / "ov_p2.db")
    poly = [(40.42, -3.70), (40.50, -3.50)]
    ov_client = EvChargersClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: (
                    httpx.Response(429)
                    if "locations" in str(req.url)
                    else httpx.Response(
                        200,
                        json={
                            "elements": [
                                {
                                    "type": "node",
                                    "id": 9,
                                    "lat": 40.46,
                                    "lon": -3.60,
                                    "tags": {
                                        "socket:type2_combo": "1",
                                        "charging_station:output": "150 kW",
                                        "operator": "Zunder",
                                    },
                                }
                            ]
                        },
                    )
                )
            )
        ),
    )
    first = ov_client.fetch_chargers_for_corridor(poly)
    assert first.source == "overpass_live" and first.degraded_mode is True
    cached = ov_client.fetch_chargers_for_corridor(poly)
    assert cached.source == "overpass_live:cache" and cached.degraded_mode is True

    # 2. compute_dc_charging_metrics rechaza 0 kW
    with pytest.raises(EvRouteError) as exc_kw:
        compute_dc_charging_metrics(
            bateria_kwh=Decimal("60"),
            arrival_soc_pct=Decimal("20"),
            target_soc_pct=Decimal("80"),
            charger_power_kw=Decimal("0"),
            car_max_dc_kw=Decimal("150"),
        )
    assert exc_kw.value.code == "INVALID_EV_PARAMS"

    # 3. BdE tolera sqlite3.OperationalError al guardar caché
    bde_csv = f"CODIGO,{BDE_EURIBOR_12M_SERIES}\n20 NOV 2026,3.300\n25 NOV 2026,3.328\n".encode(
        "latin-1"
    )
    bde = BdeEuriborClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=bde_csv))
        ),
    )
    with patch.object(db, "save_euribor_cache", side_effect=sqlite3.OperationalError("locked")):
        snap, _, degraded, _ = bde.fetch_euribor_12m(offline=False)
    assert snap.source == "bde_live" and snap.rate_pct == Decimal("3.314") and not degraded

    # 4. Gas QR no dice "--importe-actual" cuando viene del QR CNMC
    gas_out, _ = compare_gas_tariffs(
        consumption=GasConsumptionInput(
            start_date=date(2026, 10, 1),
            end_date=date(2026, 11, 30),
            consumption_kwh=Decimal("1000"),
            current_toll="RL1",
            current_bill_eur=Decimal("95.00"),
        ),
        tariffs=[
            GasTariff(
                offer_id="tur-rl1",
                marketer="COR",
                tariff_name="TUR.1",
                tariff_type="TUR",
                pricing_mode="tur",
                toll="RL1",
                fixed_eur_month=Decimal("4.50"),
                variable_eur_kwh=Decimal("0.055"),
            )
        ],
        input_mode="qr",
        source="qr_cnmc",
    )
    assert any("QR CNMC" in a for a in gas_out.assumptions)
    assert not any("--importe-actual" in a for a in gas_out.assumptions)

    # 5. Ayuda de `informe` y conflicto `--demo --json` incluyen Hipoteca
    r_inf_help = runner.invoke(app, ["informe", "--help"])
    assert "Hipoteca" in r_inf_help.output
    with patch("peseta_cli.cli._is_non_interactive", return_value=False):
        r_conf = runner.invoke(app, ["--demo", "--json"])
    assert r_conf.exit_code == 2
    assert "hipoteca" in r_conf.output

    # 6. MCP generate_cancellation_letter avisa si notice_date > reference_date
    mcp_res = generate_cancellation_letter(
        expiry_date="2027-06-30",
        reference_date="2026-12-23",
        notice_date="2027-01-10",
    )
    assert any("posterior a la fecha de referencia" in w for w in mcp_res["warnings"])
