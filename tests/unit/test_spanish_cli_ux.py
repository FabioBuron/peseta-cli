"""Tests unitarios del rediseño UX en español, autodetección de entradas y alias legacy."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from textual.widgets import TabbedContent
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.vps import VpsClient
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui.app import HelpModalScreen, PesetaApp
from peseta_core.electricity import ElectricitySimulationOutput
from peseta_core.fuel import FuelRouteOptimizationResult, GeoPoint
from peseta_core.gas import GasSimulationOutput
from peseta_core.insurance import InsuranceAuditResult
from peseta_core.privacy import assert_no_pii
from peseta_core.reporting import ReportJsonOutput

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
QR_STANDARD_PATH = ROOT_DIR / "tests" / "fixtures" / "qr" / "01_standard_20td.qr.txt"
DATADIS_HOURLY_PATH = (
    ROOT_DIR / "tests" / "fixtures" / "datadis" / "sample_hourly_normal_and_dst.csv"
)
DATADIS_MAXIMETER_PATH = ROOT_DIR / "tests" / "fixtures" / "datadis" / "sample_maximeter.csv"


def test_luz_positional_autodetection_and_manual_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta luz autodetecta URL QR, archivo .txt, CSV Datadis y soporta modo manual."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "luz_ux.db"))
    runner = CliRunner()

    # 1. --demo --json
    res_demo = runner.invoke(app, ["luz", "--demo", "--json"])
    assert res_demo.exit_code == 0, res_demo.output
    out_demo = ElectricitySimulationOutput.model_validate_json(res_demo.stdout)
    assert out_demo.input_mode == "demo"

    # 2. Posicional archivo .txt QR + maxímetro autodetectado o por flag
    res_txt = runner.invoke(
        app,
        [
            "luz",
            str(QR_STANDARD_PATH),
            "--maximetro",
            str(DATADIS_MAXIMETER_PATH),
            "--offline",
            "--json",
        ],
    )
    assert res_txt.exit_code == 0, res_txt.output
    out_txt = ElectricitySimulationOutput.model_validate_json(res_txt.stdout)
    assert out_txt.input_mode == "qr"
    assert out_txt.report.power_recommendation.confidence == "exact"

    # 3. Posicional URL QR directa
    qr_url = QR_STANDARD_PATH.read_text(encoding="utf-8").strip()
    res_url = runner.invoke(app, ["luz", qr_url, "--offline", "--json"])
    assert res_url.exit_code == 0, res_url.output
    assert ElectricitySimulationOutput.model_validate_json(res_url.stdout).input_mode == "qr"

    # 4. Posicional CSV horario Datadis
    res_csv = runner.invoke(
        app,
        ["luz", str(DATADIS_HOURLY_PATH), "--offline", "--json"],
    )
    assert res_csv.exit_code == 0, res_csv.output
    out_csv = ElectricitySimulationOutput.model_validate_json(res_csv.stdout)
    assert out_csv.input_mode == "datadis"

    # 5. Posicional CSV maxímetro sin horario -> error de validación código 2
    res_max_only = runner.invoke(app, ["luz", str(DATADIS_MAXIMETER_PATH)])
    assert res_max_only.exit_code == 2

    # 6. Modo manual (--kwh-p1/p2/p3 + --dias + --importe-actual + --territorio)
    res_manual = runner.invoke(
        app,
        [
            "luz",
            "--kwh-p1",
            "110",
            "--kwh-p2",
            "120",
            "--kwh-p3",
            "190",
            "--dias",
            "30",
            "--importe-actual",
            "98.50",
            "--territorio",
            "canarias",
            "--offline",
            "--json",
        ],
    )
    assert res_manual.exit_code == 0, res_manual.output
    out_manual = ElectricitySimulationOutput.model_validate_json(res_manual.stdout)
    assert out_manual.input_mode == "manual"
    assert out_manual.territory == "CANARIAS"
    assert out_manual.report.baseline_total_eur == Decimal("98.50")

    # 7. Formato posicional desconocido -> código 2 limpio
    bad_file = tmp_path / "nota.xyz"
    bad_file.write_text("hola mundo", encoding="utf-8")
    res_bad = runner.invoke(app, ["luz", str(bad_file)])
    assert res_bad.exit_code == 2
    assert "Traceback" not in res_bad.output


def test_gas_flat_spanish_ux_and_legacy_simulate_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta gas plano y el alias oculto peseta gas simulate producen salida idéntica."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "gas_ux.db"))
    runner = CliRunner()

    flat_demo = runner.invoke(app, ["gas", "--demo", "--json"])
    legacy_demo = runner.invoke(app, ["gas", "simulate", "--demo", "--json"])
    assert flat_demo.exit_code == 0, flat_demo.output
    assert legacy_demo.exit_code == 0, legacy_demo.output
    assert flat_demo.stdout == legacy_demo.stdout
    assert GasSimulationOutput.model_validate_json(flat_demo.stdout).current_toll == "RL2"

    res_kwh = runner.invoke(
        app,
        ["gas", "--kwh", "450", "--dias", "60", "--territorio", "peninsula", "--json"],
    )
    assert res_kwh.exit_code == 0, res_kwh.output
    out_kwh = GasSimulationOutput.model_validate_json(res_kwh.stdout)
    assert out_kwh.input_mode == "kwh"
    assert out_kwh.total_kwh == Decimal("450.00")

    # URL no CNMC -> error de validación QR código 1 sin traceback; extensión desconocida -> 2
    res_qr_spoof = runner.invoke(app, ["gas", "https://ejemplo.gob.es/qr-gas", "--json"])
    assert res_qr_spoof.exit_code == 1
    assert "Traceback" not in res_qr_spoof.stderr
    assert res_qr_spoof.stdout == ""

    bad_gas_arg = runner.invoke(app, ["gas", "no_existe_gas.xyz"])
    assert bad_gas_arg.exit_code == 2
    assert "--kwh" in bad_gas_arg.stderr


def test_ruta_positional_pairs_maps_urls_profile_cascade_and_ssrf_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta ruta autodetecta Maps URL vs ORIGEN DESTINO, usa perfil y bloquea SSRF."""
    db_path = tmp_path / "ruta_ux.db"
    db = LocalDatabase(db_path)
    db.upsert_user_profile(
        {
            "carburante": "GOA+",
            "consumo_l_100km": Decimal("5.5"),
            "litros_repostaje": Decimal("48"),
        }
    )
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    seen_payloads: list[dict[str, Any]] = []

    def vps_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/fuel/optimize-route":
            import json

            seen_payloads.append(json.loads(request.content.decode("utf-8")))
            result = FuelRouteOptimizationResult(
                origin=GeoPoint(lat=41.995, lon=-4.544, label="Palencia"),
                destination=GeoPoint(lat=40.416, lon=-3.703, label="Madrid"),
                fuel_type="GOA_PLUS",
                base_distance_km=Decimal("240.0"),
                base_duration_min=Decimal("150.0"),
                liters_to_refuel=Decimal("48"),
                consumption_l_per_100km=Decimal("5.5"),
                corridor_avg_price_eur_l=Decimal("1.520"),
                candidate_count=0,
                data_freshness=datetime(2026, 12, 18, tzinfo=UTC),
                source="postgis+valhalla",
            )
            return httpx.Response(200, content=result.model_dump_json())
        return httpx.Response(404)

    monkeypatch.setenv("PESETA_API_URL", "http://vps.mock")
    mock_vps = VpsClient(
        "http://vps.mock",
        http_client=httpx.Client(transport=httpx.MockTransport(vps_handler)),
    )
    monkeypatch.setattr(VpsClient, "from_env", staticmethod(lambda: mock_vps))

    runner = CliRunner()

    # 1. Posicional ORIGEN DESTINO usa defaults del perfil (GOA+, 48 L, 5.5)
    res_pair = runner.invoke(app, ["ruta", "Palencia", "Madrid", "--json"])
    assert res_pair.exit_code == 0, res_pair.output
    FuelRouteOptimizationResult.model_validate_json(res_pair.stdout)
    assert seen_payloads[-1]["origin"] == "Palencia"
    assert seen_payloads[-1]["destination"] == "Madrid"
    assert seen_payloads[-1]["fuel_type"] == "GOA_PLUS"
    assert seen_payloads[-1]["liters_to_refuel"] == "48"
    assert seen_payloads[-1]["consumption_l_per_100km"] == "5.5"

    # 2. URL única de Apple Maps autodetectada (resuelta localmente, sin enviar URL cruda)
    res_apple = runner.invoke(
        app,
        ["ruta", "https://maps.apple.com/?saddr=Palencia&daddr=Madrid", "--json"],
    )
    assert res_apple.exit_code == 0, res_apple.output
    assert seen_payloads[-1]["origin"] == "Palencia"
    assert seen_payloads[-1]["destination"] == "Madrid"
    assert seen_payloads[-1]["maps_url"] is None

    # 3. Un solo argumento no-URL -> código 2 pidiendo DESTINO
    res_one = runner.invoke(app, ["ruta", "Palencia"])
    assert res_one.exit_code == 2

    # 4. SSRF URL -> rechazado limpiamente con exit 2 y sin traceback
    res_ssrf = runner.invoke(app, ["ruta", "http://169.254.169.254/latest/meta-data", "--json"])
    assert res_ssrf.exit_code == 2
    assert "Traceback" not in res_ssrf.output


def test_seguros_informe_and_hidden_legacy_aliases_json_clean(tmp_path: Path) -> None:
    """peseta seguros, peseta informe y los alias legacy producen salida limpia sin PII."""
    runner = CliRunner()

    res_seg = runner.invoke(app, ["seguros", "--demo", "--json"])
    assert res_seg.exit_code == 0, res_seg.output
    assert_no_pii(res_seg.stdout, context="seguros --demo --json")
    InsuranceAuditResult.model_validate_json(res_seg.stdout)

    # Informe demo Markdown, fichero y JSON
    out_md = tmp_path / "informe.md"
    res_inf_file = runner.invoke(app, ["informe", "--demo", "--salida", str(out_md)])
    assert res_inf_file.exit_code == 0, res_inf_file.output
    assert out_md.is_file()

    res_inf_json = runner.invoke(app, ["informe", "--demo", "--json"])
    assert res_inf_json.exit_code == 0, res_inf_json.output
    assert_no_pii(res_inf_json.stdout, context="informe --demo --json")
    parsed_rep = ReportJsonOutput.model_validate_json(res_inf_json.stdout)
    assert parsed_rep.telco_savings_eur > Decimal("0.00")
    assert parsed_rep.mortgage_savings_eur > Decimal("0.00")
    assert parsed_rep.total_annual_savings_eur == (
        Decimal("1667.83") + parsed_rep.telco_savings_eur + parsed_rep.mortgage_savings_eur
    )

    # Todos los alias legacy ocultos siguen operativos y emiten JSON estricto
    for legacy_args, validator in (
        (["electricity", "simulate", "--demo", "--json"], ElectricitySimulationOutput),
        (["gas", "simulate", "--demo", "--json"], GasSimulationOutput),
        (["fuel", "optimize", "--demo", "--json"], FuelRouteOptimizationResult),
        (["insurance", "audit", "--demo", "--json"], InsuranceAuditResult),
    ):
        res_leg = runner.invoke(app, legacy_args)
        assert res_leg.exit_code == 0, res_leg.output
        assert res_leg.stdout.lstrip().startswith("{")
        validator.model_validate_json(res_leg.stdout)

    res_rep_leg = runner.invoke(app, ["report", "--demo"])
    assert res_rep_leg.exit_code == 0, res_rep_leg.output
    assert "# Informe Ejecutivo — peseta" in res_rep_leg.stdout


def test_tui_spanish_labels_consistent() -> None:
    """La TUI expone etiquetas en español coherentes (Luz, Ruta, Seguros, Gas, Ayuda)."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True)
        async with tui.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            labels = [
                str(tabs.get_tab(tid).label)
                for tid in (
                    "tab-electricity",
                    "tab-fuel",
                    "tab-insurance",
                    "tab-gas",
                )
            ]
            assert labels == ["Luz", "Ruta", "Seguros", "Gas"]

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(tui.screen, HelpModalScreen)
            await pilot.press("escape")
            await pilot.press("q")

    asyncio.run(_exercise())
