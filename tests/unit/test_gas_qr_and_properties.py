"""Tests unitarios y Hypothesis del parser QR de gas CNMC y autodetección en `peseta gas`."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from typer.testing import CliRunner

from peseta_cli.ai.providers import StructuredLlmClient
from peseta_cli.cli import app
from peseta_cli.services.gas import run_gas_simulation
from peseta_core.data import load_curated_gas_tariffs
from peseta_core.gas import (
    GasConsumptionInput,
    GasQrParseError,
    GasSimulationOutput,
    infer_gas_toll,
    parse_cnmc_gas_qr,
    simulate_gas_bill,
)
from peseta_core.insurance import GroundedField
from peseta_core.privacy import DNI_LETTERS, assert_no_pii

pytestmark = pytest.mark.unit


def _make_valid_cups(digits16: str = "0021000000000101", suffix: str = "0F") -> str:
    rem = int(digits16) % 529
    return f"ES{digits16}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}{suffix}"


@pytest.mark.parametrize(
    ("toll_param", "expected_inferred", "cf_kwh", "ini_f", "fin_f", "expected_days"),
    [
        ("RL.1", "RL1", "320,50", "2026-01-01", "2026-03-01", 60),
        ("RL2", "RL2", "1850.00", "2024-02-01", "2024-03-31", 60),  # 2024 bisiesto
        ("3", "RL3", "4500.00", "20251215", "20260212", 60),  # cruce fin de año y YYYYMMDD
    ],
)
def test_parse_cnmc_gas_qr_rl1_rl2_rl3_and_leap_yearend(
    toll_param: str,
    expected_inferred: str,
    cf_kwh: str,
    ini_f: str,
    fin_f: str,
    expected_days: int,
) -> None:
    """Parsea QRs reales/sintéticos RL1/RL2/RL3, bisiestos, fin de año y máscara CUPS."""
    cups = _make_valid_cups()
    url = (
        "https://comparador.cnmc.gob.es/comparador/QRG?"
        f"cups={cups}&cp=28013&p={toll_param}&iniF={ini_f}&finF={fin_f}"
        f"&cf={cf_kwh}&imp=142,80&al=1,50&t=A12345674"
    )
    inv = parse_cnmc_gas_qr(url)

    assert inv.cups == cups
    assert inv.cups_masked.startswith("ES00...") and cups not in inv.cups_masked
    assert cups not in repr(inv)
    assert inv.marketer_code_masked is not None and "A12345674" not in inv.marketer_code_masked
    assert inv.declared_toll == expected_inferred
    assert inv.inferred_toll == expected_inferred
    assert inv.billing_days == expected_days
    assert inv.territory == "PENINSULA_BALEARES"
    assert inv.billed_total_eur == Decimal("142.80")
    assert inv.meter_rental_eur == Decimal("1.50")


def test_parse_cnmc_gas_qr_m3_fallback_canarias_and_mismatch_warning() -> None:
    """Soporta m3 + pcs en ausencia de cf, detecta Canarias (IGIC) y desajuste de peaje."""
    cups = _make_valid_cups("0031405060708090", "0P")
    url = (
        "https://comparador.cnmc.gob.es/comparador/QRE?"
        f"cups={cups}&cp=35001&peaje=RL1&fIni=01/01/2026&fFin=31/01/2026"
        "&m3=120&pcs=11,70&ca=12000"
    )
    inv = parse_cnmc_gas_qr(url)
    assert inv.territory == "CANARIAS"
    assert inv.consumption_kwh == Decimal("1404.00")
    assert inv.projected_annual_kwh == Decimal("12000.00")
    assert inv.declared_toll == "RL1"
    assert inv.inferred_toll == "RL2"
    assert any("IGIC" in w for w in inv.warnings)
    assert any("desajustado" in w for w in inv.warnings)


def test_parse_cnmc_gas_qr_rejects_spoofing_ssrf_electric_and_bad_fields() -> None:
    """Rechaza HTTP plano, host spoofing, '@', QR eléctrico, fechas invertidas y RL4."""
    cups = _make_valid_cups()
    bad_urls = [
        "",
        "   ",
        f"http://comparador.cnmc.gob.es/comparador/QRG?cups={cups}&cp=28013&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es.evil.example/QRG?cups={cups}&cp=28013&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://user@comparador.cnmc.gob.es/QRG?cups={cups}&cp=28013&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es/QRG?\x00cups={cups}",
        "https://comparador.cnmc.gob.es/QRG?a=" + ("x" * 5000),
        f"https://comparador.cnmc.gob.es/comparador/QRE?cups={cups}&cp=28013&iniF=2026-01-01&finF=2026-01-31&pP1=4.6&pP2=4.6&cfP1=10&cfP2=10&cfP3=10&imp=40",
        "https://comparador.cnmc.gob.es/comparador/QRG?cups=ES9999999999999999XX&cp=28013&iniF=2026-01-01&finF=2026-01-31&cf=100",
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}&cp=28013&iniF=2026-02-01&finF=2026-01-01&cf=100",
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}&cp=28013&iniF=2026-01-01&finF=2026-01-31",
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}&cp=28013&p=RL4&iniF=2026-01-01&finF=2026-01-31&cf=6000",
    ]
    for bad in bad_urls:
        with pytest.raises(GasQrParseError) as exc_info:
            parse_cnmc_gas_qr(bad)
        assert cups not in str(exc_info.value)


def test_cli_peseta_gas_autodetection_qr_txt_and_pdf_with_mocked_ai(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta gas ENTRADA autodetecta URL QR, .txt y .pdf con pipeline peseta[ai]."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "gas_qr_cli.db"))
    cups = _make_valid_cups()
    qr_url = (
        "https://comparador.cnmc.gob.es/comparador/QRG?"
        f"cups={cups}&cp=28013&p=RL2&iniF=2026-01-01&finF=2026-03-01&cf=1850.00&imp=165.40"
    )
    runner = CliRunner()

    # 1. URL directa
    res_url = runner.invoke(app, ["gas", qr_url, "--json"])
    assert res_url.exit_code == 0, f"{res_url.stdout}\n{res_url.stderr}"
    assert cups not in res_url.stdout
    assert_no_pii(res_url.stdout, context="cli gas qr url")
    out_url = GasSimulationOutput.model_validate_json(res_url.stdout)
    assert out_url.input_mode == "qr"
    assert out_url.cups_masked is not None and cups not in out_url.cups_masked
    assert out_url.baseline_total_eur == Decimal("165.40")
    assert out_url.current_toll == "RL2"

    # 2. Archivo .txt
    qr_txt = tmp_path / "factura_gas.txt"
    qr_txt.write_text(qr_url + "\n", encoding="utf-8")
    res_txt = runner.invoke(app, ["gas", str(qr_txt), "--json"])
    assert res_txt.exit_code == 0, res_txt.stderr
    assert GasSimulationOutput.model_validate_json(res_txt.stdout).input_mode == "qr"

    # 3. Factura PDF sin QR con LLM simulado en servicio
    class _StubGasLlm(StructuredLlmClient):
        provider_name = "stub-local"
        is_local = True

        def extract_structured(
            self, *, system_prompt: str, user_prompt: str, response_model: type[Any]
        ) -> Any:
            return response_model(
                postal_code=GroundedField(value="28013", source_quote="CP 28013", page_number=1),
                start_date=GroundedField(
                    value=date(2026, 1, 1), source_quote="01/01/2026", page_number=1
                ),
                end_date=GroundedField(
                    value=date(2026, 2, 28), source_quote="28/02/2026", page_number=1
                ),
                consumption_kwh=GroundedField(
                    value=Decimal("920.00"), source_quote="920.00 kWh", page_number=1
                ),
                billed_total_eur=GroundedField(
                    value=Decimal("98.40"), source_quote="98.40 EUR", page_number=1
                ),
                declared_toll="RL2",
            )

    fake_pdf = tmp_path / "factura_gas.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 stub")
    monkeypatch.setattr(
        "peseta_cli.ai.extractors.extract_pdf_pages",
        lambda _p: {
            1: "Periodo 01/01/2026 a 28/02/2026 CP 28013 Consumo 920.00 kWh Total 98.40 EUR"
        },
    )
    pdf_bundle = run_gas_simulation(pdf_invoice_path=fake_pdf, llm_client=_StubGasLlm())
    assert pdf_bundle.output.input_mode == "pdf_ai"
    assert pdf_bundle.output.total_kwh == Decimal("920.00")
    assert pdf_bundle.output.baseline_total_eur == Decimal("98.40")


@given(
    m3=st.decimals(min_value=Decimal("1"), max_value=Decimal("500"), places=2),
    pcs=st.decimals(min_value=Decimal("10.50"), max_value=Decimal("12.50"), places=2),
)
def test_hypothesis_gas_m3_conversion_exact_and_monotonic(m3: Decimal, pcs: Decimal) -> None:
    """Invariante: kWh resueltos == round(m3 * PCS) y mayor m3 nunca reduce factura."""
    inp_low = GasConsumptionInput(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_m3=m3,
        pcs_kwh_per_m3=pcs,
    )
    inp_high = GasConsumptionInput(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_m3=m3 + Decimal("10"),
        pcs_kwh_per_m3=pcs,
    )
    assert inp_low.resolved_kwh == (m3 * pcs).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert inp_high.resolved_kwh > inp_low.resolved_kwh

    tur1 = next(t for t in load_curated_gas_tariffs() if t.toll == "RL1" and t.tariff_type == "TUR")
    bill_low = simulate_gas_bill(
        tariff=tur1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_kwh=inp_low.resolved_kwh,
    )
    bill_high = simulate_gas_bill(
        tariff=tur1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        consumption_kwh=inp_high.resolved_kwh,
    )
    assert bill_high.total_eur >= bill_low.total_eur


@given(
    annual_kwh=st.decimals(min_value=Decimal("0"), max_value=Decimal("60000"), places=2),
)
def test_hypothesis_gas_toll_boundaries(annual_kwh: Decimal) -> None:
    """Las fronteras de peaje RL1/RL2/RL3 respetan 5.000 / 15.000 / 50.000 kWh/año."""
    toll, warn = infer_gas_toll(annual_kwh)
    if annual_kwh <= Decimal("5000"):
        assert toll == "RL1"
        assert warn is None
    elif annual_kwh <= Decimal("15000"):
        assert toll == "RL2"
        assert warn is None
    elif annual_kwh <= Decimal("50000"):
        assert toll == "RL3"
        assert warn is None
    else:
        assert toll == "RL3"
        assert warn is not None


def test_gas_qr_defensive_edge_errors() -> None:
    """Cubre validaciones defensivas del parser QR de gas CNMC sin filtrar CUPS completos."""
    cups = _make_valid_cups()
    bad_inputs = [
        "",
        "https://comparador.cnmc.gob.es/comparador/QRG?" + "a=1&" * 1200,
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}\x07",
        f"https://user:pass@comparador.cnmc.gob.es/comparador/QRG?cups={cups}",
        "https://comparador.cnmc.gob.es/comparador/QRG",
        "https://comparador.cnmc.gob.es/comparador/QRG?cp=28013&cf=100",
        "https://comparador.cnmc.gob.es/comparador/QRG?cups=BAD1&cp=28013&cf=100",
        (
            f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}"
            "&cp=28013&p=RL2&iniF=99/99/2026&finF=31/12/2026&cf=100"
        ),
        (
            f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}"
            "&cp=28013&p=RL2&iniF=01/11/2026&finF=31/12/2026&cf=-5"
        ),
        (
            f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}"
            "&cp=28013&p=RL2&iniF=01/11/2026&finF=31/12/2026&cf=abc"
        ),
        (
            f"https://comparador.cnmc.gob.es/comparador/QRG?cups={cups}"
            "&cp=28013&p=RL2&iniF=31/12/2026&finF=01/11/2026&cf=100"
        ),
    ]
    for bad in bad_inputs:
        with pytest.raises(GasQrParseError):
            parse_cnmc_gas_qr(bad)
