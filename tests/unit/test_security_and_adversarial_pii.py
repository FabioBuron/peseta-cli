"""Auditoría Red-Team: evasión adversarial de PII en español y vectores CLI/PDF/QR/API/SQLi."""

from __future__ import annotations

import asyncio
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from peseta_cli.ai.errors import AiPipelineError
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity import QrParseError, parse_cnmc_qr
from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    redact_pii,
)
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app, sanitize_log_text
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary

pytestmark = pytest.mark.unit


def _make_dni(num: int = 12345678) -> str:
    return f"{num:08d}{DNI_LETTERS[num % 23]}"


def _make_nie(prefix: str = "X", digits7: str = "1234567") -> str:
    idx = {"X": "0", "Y": "1", "Z": "2"}[prefix]
    return f"{prefix}{digits7}{DNI_LETTERS[int(f'{idx}{digits7}') % 23]}"


def _make_iban(bban20: str = "21000418450200051332") -> str:
    check = 98 - (int(f"{bban20}142800") % 97)
    return f"ES{check:02d}{bban20}"


def _make_cups(digits16: str = "0021000000000101", suffix: str = "0F") -> str:
    rem = int(digits16) % 529
    return f"ES{digits16}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}{suffix}"


@pytest.mark.parametrize(
    ("label", "payload", "expected_type"),
    [
        ("dni_zwsp", f"Titular 1234\u200b5678{_make_dni()[-1]}", "DNI_NIE"),
        ("dni_shy", f"NIF 12.345\u00ad.678-{_make_dni()[-1].lower()}", "DNI_NIE"),
        ("dni_bom_glued", f"\ufeffDNI{_make_dni()}", "DNI_NIE"),
        ("dni_glued_nif", f"NIF:{_make_dni()}", "DNI_NIE"),
        ("nie_dotted_zwj", f"NIE:{_make_nie()[0]}.\u200d1234.567-{_make_nie()[-1]}", "DNI_NIE"),
        ("cif_dotted", "CIFB-85.905.495", "CIF"),
        (
            "iban_multiline_4_groups",
            (
                f"Domiciliación:\n{_make_iban()[:4]}\n  {_make_iban()[4:8]} "
                f"{_make_iban()[8:12]}.{_make_iban()[12:16]}-{_make_iban()[16:20]} "
                f"{_make_iban()[20:24]}"
            ),
            "IBAN",
        ),
        (
            "iban_zwsp",
            f"Cuenta ES\u200b{_make_iban()[2:10]}\u2060{_make_iban()[10:]}",
            "IBAN",
        ),
        (
            "cups_hyphen_multiline",
            f"CUPS:\nES-{_make_cups()[2:6]}-{_make_cups()[6:18]}\n{_make_cups()[18:]}",
            "CUPS",
        ),
        ("phone_plus34_dots", "Contacto +34 612.345.678.", "TELEFONO"),
        ("phone_parens", "Tel: (+34) 699 12 34 56.", "TELEFONO"),
        ("phone_0034_dash", "Soporte 0034-912-34-56-78,", "TELEFONO"),
        ("email_ocr_spaced", "Enviar copia a ana.lopez\u200b @ aseguradora.es.", "EMAIL"),
    ],
)
def test_adversarial_spanish_pii_evasion_detected_and_redacted(
    label: str, payload: str, expected_type: str
) -> None:
    """Evasiones Unicode, saltos, puntos y prefijos pegados no esquivan redacción ni guardas."""
    assert contains_pii(payload), f"No detectado: {label}"
    with pytest.raises(PiiLeakError) as exc_info:
        assert_no_pii(payload, context=label)
    # El error fail-closed tampoco debe filtrar ningún dígito/carácter de la PII original.
    assert _make_dni() not in str(exc_info.value)
    assert _make_iban() not in str(exc_info.value)

    res = redact_pii(payload)
    assert any(f.entity_type == expected_type for f in res.findings), label
    assert f"[{expected_type}_1]" in res.redacted_text
    assert_no_pii(res.redacted_text, context=f"after-{label}")
    # Idempotencia estricta de redact_pii
    res_twice = redact_pii(res.redacted_text)
    assert res_twice.redacted_text == res.redacted_text


def test_adversarial_noisy_ocr_policy_and_numeric_non_false_positives() -> None:
    """Párrafo OCR ruidoso queda 100% redactado sin romper importes ni fechas."""
    dni = _make_dni(44556677)
    nie = _make_nie("Y", "7654321")
    iban = _make_iban("00491500051234567892")
    cups = _make_cups("0031405060708090", "0P")
    noisy_ocr = (
        f"TOMADOR: NIF{dni[:2]}.{dni[2:5]}.{dni[5:8]}-{dni[8].lower()} "
        f"y NIE {nie[0]}\u200b{nie[1:]}\n"
        f"COBRO EN {iban[:4]} {iban[4:8]}\n{iban[8:16]}-{iban[16:24]} "
        f"CUPS ES.{cups[2:10]}-{cups[10:]}\n"
        "VEHÍCULO 1234-BCD ASEGURADO POR PRIMA 612.345.678,90 EUR; TEL (+34) 611.22.33.44.\n"
        "EMAIL cli\u00adente @ mutua-ejemplo.es VTO 01/03/2027"
    )
    redacted = redact_pii(noisy_ocr)
    assert_no_pii(redacted.redacted_text, context="noisy_ocr_policy")
    assert "612.345.678,90 EUR" in redacted.redacted_text
    assert "01/03/2027" in redacted.redacted_text
    assert {f.entity_type for f in redacted.findings} >= {
        "DNI_NIE",
        "IBAN",
        "CUPS",
        "MATRICULA",
        "TELEFONO",
        "EMAIL",
    }

    # Timestamps ISO UTC .SS.UUUUUUZ no deben activar DNI_NIE para ningún segundo.
    for sec in range(60):
        iso_ts = f'"data_freshness":"2026-12-18T01:41:{sec:02d}.123456Z"'
        assert_no_pii(iso_ts, context=f"iso_sec_{sec}")


def test_malicious_and_spoofed_qr_urls_rejected() -> None:
    """Rechaza domain spoofing, URLs gigantes, caracteres de control y esquemas inseguros."""
    spoof_url = (
        "https://comparador.cnmc.gob.es.attacker.example/qr?"
        f"cups={_make_cups()}&cp=28013&iniF=2025-01-01&finF=2025-01-31"
        "&pP1=4.6&pP2=4.6&cfP1=100&cfP2=100&cfP3=200&imp=95.00"
    )
    with pytest.raises(QrParseError):
        parse_cnmc_qr(spoof_url)

    ctrl_url = "https://comparador.cnmc.gob.es/qr?\x00cups=ES0021"
    with pytest.raises(QrParseError):
        parse_cnmc_qr(ctrl_url)

    giant_url = "https://comparador.cnmc.gob.es/qr?a=" + ("x" * 5000)
    with pytest.raises(QrParseError):
        parse_cnmc_qr(giant_url)

    with pytest.raises(QrParseError):
        parse_cnmc_qr("javascript:alert(1)//cnmc.gob.es")


def test_pdf_and_cli_path_traversal_and_corrupt_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PDFs vacíos, corruptos, gigantes y path traversal producen errores tipados sin traceback."""
    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(AiPipelineError, match="vacío"):
        extract_pdf_pages(empty_pdf)

    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-1.7\n\x00\xffcorrupt_payload_truncated")
    with pytest.raises(AiPipelineError):
        extract_pdf_pages(corrupt_pdf)

    monkeypatch.setattr("peseta_cli.ai.pdf.MAX_PDF_BYTES", 10)
    with pytest.raises(AiPipelineError, match="límite seguro"):
        extract_pdf_pages(corrupt_pdf)
    monkeypatch.undo()

    traversal_pdf = tmp_path / ".." / ".." / "nonexistent_secret_dir" / "policy.pdf"
    with pytest.raises(AiPipelineError):
        extract_pdf_pages(traversal_pdf)

    runner = CliRunner()
    bad_cli = runner.invoke(
        app,
        ["electricity", "simulate", "--datadis-hourly", str(tmp_path / ".." / "missing.csv")],
    )
    assert bad_cli.exit_code != 0
    assert "Traceback" not in bad_cli.output

    bad_ins = runner.invoke(app, ["insurance", "audit", "--current", str(corrupt_pdf)])
    assert bad_ins.exit_code != 0
    assert "Traceback" not in bad_ins.output


def test_sqlite_and_api_sqli_and_zero_secret_leakage(tmp_path: Path) -> None:
    """Payloads SQLi no alteran tablas SQLite/FastAPI ni se filtran secretos en logs o MCP."""
    db_file = tmp_path / "sec.db"
    db = LocalDatabase(db_file)
    sqli = "'; DROP TABLE user_supplies; --"
    cups = _make_cups()
    sid = db.upsert_supply(
        cups=cups,
        postal_code="28013",
        territory="PENINSULA_BALEARES",
        contracted_p1_kw=Decimal("4.6"),
        contracted_p2_kw=Decimal("4.6"),
        current_marketer=sqli,
    )
    assert sid >= 1
    with sqlite3.connect(db_file) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        row = conn.execute("SELECT current_marketer, cups_masked FROM user_supplies").fetchone()
    assert {"user_supplies", "invoices_parsed", "cache_pvpc", "cache_cnmc_lkg"}.issubset(tables)
    assert row is not None
    assert row[0] == sqli
    assert cups not in row[1]

    # Sanitización estricta de logs FastAPI
    raw_log = (
        f"Err query=123 user={_make_dni()} iban={_make_iban()} "
        "postgres://peseta:supersecret@db:5432/peseta"
    )
    sanitized = sanitize_log_text(raw_log)
    assert_no_pii(sanitized, context="server logs")

    # FastAPI endpoints con SQLi en parámetros / cuerpo -> sin 500 ni fuga de esquema
    class _StubValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: Any) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("10"),
                duration_min=Decimal("10"),
                linestring_wkt="LINESTRING(-3.7 40.4, -3.6 40.5)",
                coordinates=[(40.4, -3.7), (40.5, -3.6)],
            )

        async def sources_to_targets(self, s: Any, t: Any) -> list[ValhallaMatrixEntry]:
            return []

        async def route_with_fuel_stop(self, o: Any, st: Any, d: Any) -> ValhallaRouteSummary:
            return await self.base_route([o, d])

    repo = InMemoryServerRepository()
    api_app = create_app(repo=repo, valhalla=_StubValhalla(), geocoder=GeocoderService(repo))
    with TestClient(api_app) as client:
        r_pvpc = client.get(
            "/v1/pvpc",
            params={"start_date": "2026-01-01' OR '1'='1", "end_date": "x"},
        )
        assert r_pvpc.status_code == 422
        assert "Traceback" not in r_pvpc.text

    # Todas las tools MCP en demo pasan assert_no_pii sin exponer CUPS/DNI/IBAN ni URLs DB
    async def _check_mcp() -> None:
        srv = create_mcp_server()
        for tool_name in (
            "simulate_electricity_20td",
            "simulate_gas_tur",
            "optimize_fuel_route",
            "audit_insurance_policies",
            "optimize_telco_bundle",
            "compare_insurance_renewals",
        ):
            res = await srv.call_tool(tool_name, {"demo": True})
            assert not res.is_error
            payload = res.content[0].text  # type: ignore[union-attr]
            assert_no_pii(payload, context=f"mcp:{tool_name}")
            assert "postgresql://" not in payload.lower()
            assert "gemini_api_key" not in payload.lower()

    asyncio.run(_check_mcp())


def test_adversarial_v03_gas_qr_telco_and_cancellation_letter(tmp_path: Path) -> None:
    """Audita enmascarado CUPS gas QR, host spoofing, telco sin PII y traversal en baja."""
    from typer.testing import CliRunner

    from peseta_cli.cli import app
    from peseta_core.gas import GasQrParseError, parse_cnmc_gas_qr
    from peseta_core.privacy import DNI_LETTERS, PiiLeakError

    digits = "0021000000000202"
    rem = int(digits) % 529
    raw_cups = f"ES{digits}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}0F"
    valid_qr = (
        f"https://comparador.cnmc.gob.es/comparador/QRG?cups={raw_cups}"
        "&cp=28013&p=RL2&iniF=01/11/2026&finF=31/12/2026&cf=1850&ca=8500&imp=140.81"
    )
    parsed = parse_cnmc_gas_qr(valid_qr)
    assert raw_cups not in parsed.cups_masked
    assert parsed.cups_masked.startswith("ES00")
    assert_no_pii(parsed.cups_masked, context="gas qr masked")

    runner_qr = CliRunner()
    res_gas_qr = runner_qr.invoke(app, ["gas", valid_qr, "--offline", "--json"])
    assert res_gas_qr.exit_code == 0, res_gas_qr.stderr
    assert raw_cups not in res_gas_qr.stdout
    assert_no_pii(res_gas_qr.stdout, context="gas qr cli stdout")

    for bad_url in (
        f"http://comparador.cnmc.gob.es/comparador/QRG?cups={raw_cups}&cf=100",
        f"https://comparador.cnmc.gob.es.evil.com/comparador/QRG?cups={raw_cups}&cf=100",
        "https://127.0.0.1/comparador/QRG?cf=100",
    ):
        with pytest.raises(GasQrParseError):
            parse_cnmc_gas_qr(bad_url)

    runner = CliRunner()
    res_telco = runner.invoke(app, ["telco", "--demo", "--json"])
    assert res_telco.exit_code == 0, res_telco.stderr
    assert_no_pii(res_telco.stdout, context="adversarial telco")

    # Inyección PII en motivo de carta de baja debe bloquearse (exit code 1)
    dni_fake = f"12345678{DNI_LETTERS[12345678 % 23]}"
    res_pii_baja = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--vencimiento",
            "2027-06-30",
            "--motivo",
            f"Titular {dni_fake}",
            "--json",
        ],
    )
    assert res_pii_baja.exit_code == 1, res_pii_baja.stderr
    assert dni_fake not in res_pii_baja.stdout
    assert dni_fake not in res_pii_baja.stderr

    # Symlink escape relativo bloqueado (exit code 2)
    link_target = tmp_path / "outside.md"
    link_target.write_text("old", encoding="utf-8")
    link_path = Path("._tmp_escape_test.md")
    try:
        link_path.symlink_to(link_target)
        res_sym = runner.invoke(
            app,
            [
                "seguros",
                "baja",
                "--vencimiento",
                "2027-06-30",
                "--guardar",
                str(link_path),
                "--json",
            ],
        )
        assert res_sym.exit_code == 2
        assert link_target.read_text(encoding="utf-8") == "old"
    finally:
        link_path.unlink(missing_ok=True)
    del PiiLeakError
