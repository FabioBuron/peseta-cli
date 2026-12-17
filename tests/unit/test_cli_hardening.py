"""Tests unitarios de hardening de SQLite WAL, validación CLI, AI providers y ramas core."""

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from peseta_cli.ai.privacy import NerEntitySpan
from peseta_cli.ai.providers import (
    HttpStructuredLlmClient,
    LlmProviderError,
    normalize_provider_name,
    resolve_llm_client,
)
from peseta_cli.cli import app
from peseta_cli.services.insurance import run_insurance_audit
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity import (
    ElectricityError,
    ElectricityTariff,
    QrParseError,
    parse_cnmc_qr,
    parse_datadis_hourly_csv,
    parse_datadis_maximeter_csv,
    simulate_bill,
)
from peseta_core.fuel import MapUrlParseError, build_google_maps_dir_url, parse_maps_url
from peseta_core.fuel.models import GeoPoint
from peseta_core.insurance import (
    CoverageItem,
    ExclusionClause,
    GroundedField,
    InsurancePolicyExtracted,
    PolicyGeneralConditions,
    PolicyParticularConditions,
    calculate_legal_deadlines,
    subtract_calendar_months,
)

pytestmark = pytest.mark.unit


class _MiniSchema(BaseModel):
    ok: bool
    amount: Decimal


def test_sqlite_wal_busy_timeout_foreign_keys_and_user_version_idempotency(
    tmp_path: Path,
) -> None:
    """SQLite configura WAL, foreign_keys=ON, busy_timeout=5000 e idempotencia user_version."""
    db_file = tmp_path / "hardened.db"
    db = LocalDatabase(db_file)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION == 1

    with sqlite3.connect(db_file) as raw_conn:
        jm = raw_conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(jm).lower() == "wal"

    with db._connection() as conn:
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
        assert fk == 1
        assert bt == 5000
        assert uv == 1

    # Re-inicializar la misma ruta no altera versión ni datos.
    db2 = LocalDatabase(db_file)
    assert db2.get_schema_version() == 1
    assert "policy_audits" in db2.list_tables()


def test_cli_validation_and_error_exit_codes_without_raw_tracebacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Entradas negativas devuelven código 2 y errores previsibles código 1, sin tracebacks."""
    runner = CliRunner()

    invalid_code2_cases: list[list[str]] = [
        ["electricity", "simulate", "--power-p1", "0", "--demo"],
        ["electricity", "simulate", "--power-p2", "-1.5", "--demo"],
        ["fuel", "optimize", "--from", "Madrid", "--to", "Valencia", "--liters", "0"],
        ["fuel", "optimize", "--from", "Madrid", "--to", "Valencia", "--consumption", "-5"],
        ["fuel", "optimize", "--from", "Madrid", "--to", "Valencia", "--range-km", "0"],
        ["fuel", "optimize", "--from", "Madrid", "--to", "Valencia", "--time-value", "-1"],
        ["gas", "simulate", "--kwh", "-10"],
        ["gas", "simulate", "--m3", "-2"],
        ["gas", "simulate", "--kwh", "100", "--pcs", "0"],
        ["gas", "simulate", "--kwh", "100", "--days", "0"],
        ["gas", "simulate", "--kwh", "100", "--current-eur", "-1"],
        ["insurance", "audit"],
        ["report"],
    ]
    for args in invalid_code2_cases:
        res = runner.invoke(app, args)
        assert res.exit_code == 2, f"Esperado código 2 para {args}: {res.output}"
        assert "Traceback" not in res.output

    # Errores de dominio o infraestructura previsibles -> código 1 sin traceback crudo.
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    bad_qr = runner.invoke(app, ["electricity", "simulate", "--qr", "https://no-cnmc.example/bad"])
    assert bad_qr.exit_code == 1
    assert "Traceback" not in bad_qr.output

    no_ors = runner.invoke(app, ["fuel", "optimize", "--from", "Madrid", "--to", "Valencia"])
    assert no_ors.exit_code == 1
    assert "ORS_API_KEY" in no_ors.output
    assert "Traceback" not in no_ors.output

    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"NOT_A_PDF")
    bad_pdf = runner.invoke(
        app,
        ["insurance", "audit", "--current", str(corrupt_pdf), "--quote", str(corrupt_pdf)],
    )
    assert bad_pdf.exit_code == 1
    assert "Traceback" not in bad_pdf.output

    bad_date = runner.invoke(app, ["gas", "simulate", "--kwh", "100", "--start-date", "bad-date"])
    assert bad_date.exit_code == 1
    assert "Traceback" not in bad_date.output

    ok_version = runner.invoke(app, ["--version"])
    assert ok_version.exit_code == 0
    assert "peseta" in ok_version.output


def test_http_structured_llm_client_providers_and_usage() -> None:
    """Cubre openai, anthropic, gemini y ollama vía MockTransport + limpieza de fences."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "openai" in str(request.url):
            oa_json = '```json\n{"ok": true, "amount": "10.50"}\n```'
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": oa_json}}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                },
            )
        if "anthropic" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "content": [{"text": '{"ok": true, "amount": "20.00"}'}],
                    "usage": {"input_tokens": 15, "output_tokens": 9},
                },
            )
        if "generativelanguage" in str(request.url):
            gem_json = '{"ok": true, "amount": "30.25"}'
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": gem_json}]}}],
                    "usageMetadata": {"promptTokenCount": 21, "candidatesTokenCount": 8},
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"ok": true, "amount": "40.00"}'},
                "prompt_eval_count": 30,
                "eval_count": 12,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        oa = HttpStructuredLlmClient(provider="openai", api_key="k", http_client=http)
        assert oa.is_local is False
        out_oa = oa.extract_structured(
            system_prompt="sys", user_prompt="usr", response_model=_MiniSchema
        )
        assert out_oa.amount == Decimal("10.50")
        assert oa.last_usage is not None and oa.last_usage.input_tokens == 11

        an = HttpStructuredLlmClient(provider="anthropic", api_key="k", http_client=http)
        out_an = an.extract_structured(
            system_prompt="sys", user_prompt="usr", response_model=_MiniSchema
        )
        assert out_an.amount == Decimal("20.00")
        assert an.last_usage is not None and an.last_usage.output_tokens == 9

        ge = HttpStructuredLlmClient(provider="gemini", api_key="k", http_client=http)
        out_ge = ge.extract_structured(
            system_prompt="sys", user_prompt="usr", response_model=_MiniSchema
        )
        assert out_ge.amount == Decimal("30.25")
        assert ge.last_usage is not None and ge.last_usage.input_tokens == 21

        ol = HttpStructuredLlmClient(
            provider="ollama",
            base_url="http://127.0.0.1:11434",
            http_client=http,
        )
        assert ol.is_local is True
        out_ol = ol.extract_structured(
            system_prompt="sys", user_prompt="usr", response_model=_MiniSchema
        )
        assert out_ol.amount == Decimal("40.00")
        assert ol.last_usage is not None and ol.last_usage.input_tokens == 30

    with pytest.raises(LlmProviderError):
        normalize_provider_name("unknown-llm")
    with pytest.raises(LlmProviderError):
        HttpStructuredLlmClient(provider="openai", api_key=None).extract_structured(
            system_prompt="s", user_prompt="u", response_model=_MiniSchema
        )


def test_resolve_llm_client_env_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resuelve automáticamente OPENAI -> ANTHROPIC -> GEMINI -> OLLAMA o falla accionable."""
    for env_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OLLAMA_HOST"):
        monkeypatch.delenv(env_key, raising=False)
    with pytest.raises(LlmProviderError):
        resolve_llm_client()

    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    client = resolve_llm_client()
    assert client.provider_name.startswith("gemini:")

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    ollama_c = resolve_llm_client(provider="ollama", model="qwen2.5:3b")
    assert ollama_c.is_local and ollama_c.provider_name == "ollama:qwen2.5:3b"


def test_services_insurance_non_demo_pdf_pipeline_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_insurance_audit no-demo extrae PDFs redactados, verifica grounding y persiste SQLite."""
    curr_pdf = tmp_path / "curr.pdf"
    quote_pdf = tmp_path / "quote.pdf"
    curr_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    quote_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    def fake_extract(path: Path) -> dict[int, str]:
        if path == curr_pdf:
            return {
                1: (
                    "Titular Laura Sanz, NIF 12345678Z. Prima anual total: 640,00 EUR. "
                    "Vencimiento: 2026-09-30. Franquicia general: 150,00 EUR."
                ),
                2: "Cobertura Daños propios capital 30000,00 EUR y Vehículo de sustitución.",
            }
        return {
            1: (
                "Titular Laura Sanz. Prima anual total: 550,00 EUR. "
                "Vencimiento: 2026-09-30. Franquicia general: 300,00 EUR."
            ),
            2: "Exclusión crítica: sin grúa a menos de 25 km del domicilio.",
        }

    monkeypatch.setattr("peseta_cli.ai.extractors.extract_pdf_pages", fake_extract)

    class _StubNer:
        def is_available(self) -> bool:
            return True

        def unavailable_reason(self) -> str:
            return ""

        def detect_entities(self, text: str) -> list[NerEntitySpan]:
            spans: list[NerEntitySpan] = []
            idx = text.find("Laura Sanz")
            if idx != -1:
                spans.append(NerEntitySpan(entity_type="PERSONA", start=idx, end=idx + 10))
            return spans

    class _StubLlm:
        provider_name = "stub:insurance"
        is_local = False

        def extract_structured(
            self, *, system_prompt: str, user_prompt: str, response_model: Any
        ) -> Any:
            if "640,00 EUR" in user_prompt:
                return InsurancePolicyExtracted(
                    particular_conditions=PolicyParticularConditions(
                        insurer="Clásica",
                        product_name="Actual",
                        line_of_business="AUTO",
                        annual_premium_eur=GroundedField(
                            value=Decimal("640.00"),
                            source_quote="Prima anual total: 640,00 EUR.",
                            page_number=1,
                        ),
                        expiry_date=GroundedField(
                            value=date(2026, 9, 30),
                            source_quote="Vencimiento: 2026-09-30.",
                            page_number=1,
                        ),
                        general_deductible_eur=GroundedField(
                            value=Decimal("150.00"),
                            source_quote="Franquicia general: 150,00 EUR.",
                            page_number=1,
                        ),
                        coverages=[
                            CoverageItem(
                                coverage_key="replacement_car",
                                name="Vehículo de sustitución",
                                included=True,
                                source_quote="Vehículo de sustitución.",
                                page_number=2,
                            )
                        ],
                    ),
                    general_conditions=PolicyGeneralConditions(),
                )
            return InsurancePolicyExtracted(
                particular_conditions=PolicyParticularConditions(
                    insurer="LowCost",
                    product_name="Eco",
                    line_of_business="AUTO",
                    annual_premium_eur=GroundedField(
                        value=Decimal("550.00"),
                        source_quote="Prima anual total: 550,00 EUR.",
                        page_number=1,
                    ),
                    expiry_date=GroundedField(
                        value=date(2026, 9, 30),
                        source_quote="Vencimiento: 2026-09-30.",
                        page_number=1,
                    ),
                    general_deductible_eur=GroundedField(
                        value=Decimal("300.00"),
                        source_quote="Franquicia general: 300,00 EUR.",
                        page_number=1,
                    ),
                ),
                general_conditions=PolicyGeneralConditions(
                    exclusions=[
                        ExclusionClause(
                            category="Límite grúa",
                            summary="Sin grúa <25 km.",
                            severity="high",
                            source_quote="sin grúa a menos de 25 km del domicilio.",
                            page_number=2,
                        )
                    ]
                ),
            )

    db = LocalDatabase(tmp_path / "ins_audit.db")
    bundle = run_insurance_audit(
        current_pdf=curr_pdf,
        quote_pdfs=[quote_pdf],
        line_of_business="AUTO",
        reference_date=date(2026, 8, 25),
        db=db,
        llm_client=_StubLlm(),
        ner_redactor=_StubNer(),
    )
    assert bundle.result.best_annual_savings_eur == Decimal("90.00")
    assert bundle.result.comparisons[0].has_coverage_trap is True
    assert bundle.result.legal_deadlines.status == "URGENT"
    with db._connection() as conn:
        saved = conn.execute("SELECT audit_json FROM policy_audits").fetchone()
    assert saved is not None and "12345678Z" not in str(saved["audit_json"])


def test_core_edge_branches_qr_datadis_maps_legal_and_fiscal() -> None:
    """Cubre ramas adicionales de qr, datadis, maps, legal y fiscal para >=90% core."""
    # Maps edge cases
    with pytest.raises(MapUrlParseError):
        parse_maps_url("")
    with pytest.raises(MapUrlParseError):
        parse_maps_url("ftp://example.com")
    with pytest.raises(MapUrlParseError):
        parse_maps_url("https://example.com/no-maps")
    with pytest.raises(MapUrlParseError):
        parse_maps_url("https://www.google.com/maps/dir/Mi+ubicación/Valencia")
    saddr_route = parse_maps_url(
        "https://www.google.com/maps?saddr=Madrid&daddr=Tarancón+to:Valencia"
    )
    assert saddr_route.origin == "Madrid" and saddr_route.destination == "Valencia"
    assert saddr_route.waypoints == ["Tarancón"]
    g_url = build_google_maps_dir_url(
        GeoPoint(lat=40.4, lon=-3.7),
        GeoPoint(lat=39.4, lon=-0.3),
        GeoPoint(lat=39.9, lon=-1.9),
    )
    assert "waypoints=" in g_url

    # Legal errors
    with pytest.raises(ValueError):
        subtract_calendar_months(date(2025, 1, 1), -1)
    with pytest.raises(ValueError):
        calculate_legal_deadlines(date(2025, 6, 30), urgent_threshold_days=-1)

    # QR errors
    with pytest.raises(QrParseError):
        parse_cnmc_qr("   ")
    with pytest.raises(QrParseError):
        parse_cnmc_qr("https://comparador.cnmc.gob.es/comparador")
    with pytest.raises(QrParseError):
        parse_cnmc_qr("https://comparador.cnmc.gob.es/comparador?bs=maybe&cups=BAD")

    # Datadis errors
    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv("solo_cabecera")
    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv("CUPS,Fecha,Hora,Consumo_kWh\nES1,2025/01/01,1,0.5")
    with pytest.raises(ElectricityError):
        parse_datadis_maximeter_csv("Fecha;Hora;Potencia_kW\n2025/01/01;01:00;-5")

    # Electricity Canarias + bono social severe + indexed fee
    indexed_tariff = ElectricityTariff(
        offer_id="idx-canarias",
        marketer="CanariasElec",
        tariff_name="Indexada",
        mode="indexed",
        power_p1_eur_kw_year=Decimal("26.00"),
        power_p2_eur_kw_year=Decimal("1.00"),
        energy_p1_eur_kwh=Decimal("0.11"),
        energy_p2_eur_kwh=Decimal("0.09"),
        energy_p3_eur_kwh=Decimal("0.07"),
        indexed_fee_eur_month=Decimal("3.00"),
    )
    sim = simulate_bill(
        tariff=indexed_tariff,
        start_date=date(2024, 5, 1),
        end_date=date(2024, 5, 31),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        territory="CANARIAS",
        consumption_p1_kwh=Decimal("50"),
        consumption_p2_kwh=Decimal("60"),
        consumption_p3_kwh=Decimal("90"),
        bono_social_active=True,
        bono_social_discount_rate=Decimal("0.65"),
        bono_social_severe=True,
    )
    assert sim.bono_social_discount_eur > Decimal("0.00")
    assert sim.total_eur > Decimal("0.00")
