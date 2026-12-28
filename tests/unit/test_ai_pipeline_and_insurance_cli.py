"""Tests offline (0 EUR) para peseta[ai] fail-closed, --pdf, CLI/TUI Seguros y MCP."""

import asyncio
import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel
from textual.widgets import DataTable, Static, TabbedContent
from typer.testing import CliRunner

from peseta_cli.ai import (
    AiExtraMissingError,
    GroundingValidationError,
    NerEntitySpan,
    NerUnavailableError,
    extract_pdf_pages,
    extract_policy_from_pages,
    redact_document_two_layer,
)
from peseta_cli.cli import app
from peseta_cli.mcp import create_mcp_server
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.storage import LocalDatabase
from peseta_cli.tui import PesetaApp
from peseta_core.electricity import ElectricitySimulationOutput, HourlyPricePoint
from peseta_core.insurance import (
    GroundedField,
    InsuranceAuditResult,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    PolicyParticularConditions,
)
from peseta_core.models import McpToolResponse
from peseta_core.privacy import DNI_LETTERS, PiiLeakError, assert_no_pii

pytestmark = pytest.mark.unit

ModelT = TypeVar("ModelT", bound=BaseModel)


class FakeLocalNerRedactor:
    """Detector NER determinista para tests sin descargar spaCy/Presidio."""

    def __init__(self, *, available: bool = True) -> None:
        self._available = available

    def is_available(self) -> bool:
        return self._available

    def unavailable_reason(self) -> str:
        return "Modelo spaCy es_core_news_md ausente en test offline."

    def detect_entities(self, text: str) -> list[NerEntitySpan]:
        spans: list[NerEntitySpan] = []
        for token, kind in (
            ("Carlos García López", "PERSONA"),
            ("Calle Alcalá 145, 28009 Madrid", "DIRECCION"),
        ):
            idx = text.find(token)
            while idx != -1:
                spans.append(
                    NerEntitySpan(
                        entity_type=kind,  # type: ignore[arg-type]
                        start=idx,
                        end=idx + len(token),
                    )
                )
                idx = text.find(token, idx + len(token))
        return spans


class FakeStructuredLlmClient:
    """Cliente LLM simulado que captura prompts salientes con 0 llamadas externas."""

    def __init__(
        self,
        response: BaseModel,
        *,
        is_local: bool = False,
        provider_name: str = "fake-openai:gpt-4o-mini",
    ) -> None:
        self._response = response
        self._is_local = is_local
        self._provider_name = provider_name
        self.captured_prompts: list[tuple[str, str]] = []

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def is_local(self) -> bool:
        return self._is_local

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ModelT],
    ) -> ModelT:
        self.captured_prompts.append((system_prompt, user_prompt))
        return response_model.model_validate(self._response.model_dump())


def test_two_layer_privacy_blocks_dni_iban_name_and_address_before_llm() -> None:
    """Ningún DNI, IBAN, matrícula, teléfono, email, nombre o dirección llega al LLM."""
    valid_dni = f"12345678{DNI_LETTERS[12345678 % 23]}"
    valid_iban = "ES9121000418450200051332"
    plate = "4821 KLP"
    phone = "612345678"
    email = "carlos.garcia@ejemplo.es"
    person_name = "Carlos García López"
    address = "Calle Alcalá 145, 28009 Madrid"

    pages = {
        1: (
            f"Tomador: {person_name} · DNI: {valid_dni}\n"
            f"Domicilio: {address}\n"
            f"Vehículo: {plate} · Tel: {phone} · Email: {email}\n"
            f"Domiciliación bancaria IBAN: {valid_iban}\n"
            "Aseguradora Horizonte · Producto: Auto Oro\n"
            "Prima anual total: 580,00 EUR · Vencimiento anual: 30/06/2026"
        )
    }

    expected_policy = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Horizonte Seguros",
            product_name="Auto Oro",
            line_of_business="AUTO",
            annual_premium_eur=GroundedField(
                value=Decimal("580.00"),
                source_quote="Prima anual total: 580,00 EUR",
                page_number=1,
            ),
            expiry_date=GroundedField(
                value=date(2026, 6, 30),
                source_quote="Vencimiento anual: 30/06/2026",
                page_number=1,
            ),
        )
    )
    fake_llm = FakeStructuredLlmClient(expected_policy, is_local=False)

    extracted, report, _ = extract_policy_from_pages(
        pages,
        line_of_business="AUTO",
        llm_client=fake_llm,
        ner_redactor=FakeLocalNerRedactor(available=True),
    )
    assert report.all_verified is True
    assert extracted.particular_conditions.annual_premium_eur.value == Decimal("580.00")
    assert len(fake_llm.captured_prompts) == 1
    sent_prompt = fake_llm.captured_prompts[0][1]

    for secret in (valid_dni, valid_iban, plate, phone, email, person_name, address):
        assert secret not in sent_prompt
    assert "[DNI_NIE_1]" in sent_prompt
    assert "[IBAN_1]" in sent_prompt
    assert "[PERSONA_1]" in sent_prompt
    assert "[DIRECCION_1]" in sent_prompt


def test_fail_closed_blocks_external_llm_without_ner_but_warns_for_local_ollama() -> None:
    """Sin NER local: bloquea envío a LLM externo y advierte en Ollama local."""
    sample = "Titular sin datos fiscales."
    with pytest.raises(NerUnavailableError, match="fail-closed"):
        redact_document_two_layer(
            sample,
            allow_external_llm=True,
            ner_redactor=FakeLocalNerRedactor(available=False),
        )

    local_res = redact_document_two_layer(
        sample,
        allow_external_llm=False,
        ner_redactor=FakeLocalNerRedactor(available=False),
    )
    assert local_res.ner_applied is False
    assert any("Ollama local" in w for w in local_res.warnings)

    # Incluso en modo Ollama local, la puerta Capa 1 impide fugas si hubiera bypass manual
    with pytest.raises(PiiLeakError):
        assert_no_pii("ES9121000418450200051332", context="test")


def test_hallucinated_source_quote_fails_grounding_validation() -> None:
    """Si el LLM inventa una cita literal, verify_policy_grounding la rechaza."""
    pages = {
        1: (
            "Aseguradora Horizonte · Auto Oro\n"
            "Prima anual total: 580,00 EUR · Vencimiento anual: 30/06/2026"
        )
    }
    hallucinated = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Horizonte Seguros",
            product_name="Auto Oro",
            line_of_business="AUTO",
            annual_premium_eur=GroundedField(
                value=Decimal("410.00"),
                source_quote="Prima anual total: 410,00 EUR",
                page_number=1,
            ),
            expiry_date=GroundedField(
                value=date(2026, 6, 30),
                source_quote="Vencimiento anual: 30/06/2026",
                page_number=1,
            ),
        )
    )
    fake_llm = FakeStructuredLlmClient(hallucinated, is_local=True)

    with pytest.raises(GroundingValidationError, match="annual_premium_eur"):
        extract_policy_from_pages(
            pages,
            line_of_business="AUTO",
            llm_client=fake_llm,
            ner_redactor=FakeLocalNerRedactor(available=False),
        )


def test_missing_ai_extra_returns_clear_actionable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si falta pypdfium2, lanza AiExtraMissingError con instrucciones de peseta[ai]."""
    dummy_pdf = tmp_path / "poliza.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    monkeypatch.setitem(sys.modules, "pypdfium2", None)
    with pytest.raises(AiExtraMissingError, match=r"peseta\[ai\]"):
        extract_pdf_pages(dummy_pdf)


def test_electricity_simulate_pdf_fallback_with_mocked_ai_and_cached_pvpc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta electricity simulate --pdf funciona como fallback cuando no hay QR CNMC."""
    dummy_pdf = tmp_path / "factura_sin_qr.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    monkeypatch.setattr(
        "peseta_cli.ai.extractors.extract_pdf_pages",
        lambda _path: {
            1: (
                "Factura de electricidad 2.0TD\n"
                "CP: 28013 · Periodo: 2025-02-01 a 2025-02-02\n"
                "Potencia contratada P1: 4,60 kW · Potencia contratada P2: 4,60 kW\n"
                "Consumo P1: 8,00 kWh · Consumo P2: 9,00 kWh · Consumo P3: 14,00 kWh\n"
                "Alquiler contador: 0,06 EUR · Importe total factura: 12,40 EUR"
            )
        },
    )

    extracted_invoice = InvoicePdfExtracted(
        postal_code=GroundedField(value="28013", source_quote="CP: 28013", page_number=1),
        start_date=GroundedField(value=date(2025, 2, 1), source_quote="2025-02-01", page_number=1),
        end_date=GroundedField(value=date(2025, 2, 2), source_quote="2025-02-02", page_number=1),
        contracted_power_p1_kw=GroundedField(
            value=Decimal("4.60"),
            source_quote="Potencia contratada P1: 4,60 kW",
            page_number=1,
        ),
        contracted_power_p2_kw=GroundedField(
            value=Decimal("4.60"),
            source_quote="Potencia contratada P2: 4,60 kW",
            page_number=1,
        ),
        consumption_p1_kwh=GroundedField(
            value=Decimal("8.00"),
            source_quote="Consumo P1: 8,00 kWh",
            page_number=1,
        ),
        consumption_p2_kwh=GroundedField(
            value=Decimal("9.00"),
            source_quote="Consumo P2: 9,00 kWh",
            page_number=1,
        ),
        consumption_p3_kwh=GroundedField(
            value=Decimal("14.00"),
            source_quote="Consumo P3: 14,00 kWh",
            page_number=1,
        ),
        billed_total_eur=GroundedField(
            value=Decimal("12.40"),
            source_quote="Importe total factura: 12,40 EUR",
            page_number=1,
        ),
        meter_rental_eur=GroundedField(
            value=Decimal("0.06"),
            source_quote="Alquiler contador: 0,06 EUR",
            page_number=1,
        ),
    )

    db = LocalDatabase(tmp_path / "peseta.db")
    pvpc_pts = [
        HourlyPricePoint(
            ts_utc=datetime(2025, 1, 31, 23, tzinfo=UTC),
            price_eur_kwh=Decimal("0.1150"),
        ),
        HourlyPricePoint(
            ts_utc=datetime(2025, 2, 2, 12, tzinfo=UTC),
            price_eur_kwh=Decimal("0.1450"),
        ),
    ]
    db.upsert_pvpc_prices(8741, pvpc_pts, fetched_at=datetime.now(UTC))

    fake_llm = FakeStructuredLlmClient(extracted_invoice, is_local=True)
    bundle = run_electricity_simulation(
        pdf_invoice_path=dummy_pdf,
        offline=True,
        db=db,
        llm_client=fake_llm,
        ner_redactor=FakeLocalNerRedactor(available=False),
    )
    out = ElectricitySimulationOutput.model_validate(bundle.output.model_dump())
    assert out.input_mode == "pdf_ai"
    assert out.report.baseline_total_eur == Decimal("12.40")
    assert len(out.report.comparisons) >= 8
    assert any("PDF sin QR" in w for w in out.warnings)
    assert_no_pii(out.model_dump_json(), context="pdf electricity fallback")


def test_sqlite_policy_audits_persists_redacted_only(tmp_path: Path) -> None:
    """SQLite policy_audits guarda auditorías redactadas y bloquea si entra PII."""
    db = LocalDatabase(tmp_path / "test.db")
    assert "policy_audits" in db.list_tables()

    row_id = db.save_policy_audit(
        line_of_business="AUTO",
        insurer="Aseguradora Clásica SA",
        annual_premium_eur=Decimal("645.00"),
        expiry_date=date(2025, 6, 30),
        cancellation_deadline=date(2025, 5, 30),
        audit_json='{"status": "URGENT", "holder": "[PERSONA_1]"}',
    )
    assert row_id == 1
    rows = db.list_policy_audits()
    assert len(rows) == 1
    assert rows[0]["insurer"] == "Aseguradora Clásica SA"

    valid_dni = f"12345678{DNI_LETTERS[12345678 % 23]}"
    with pytest.raises(PiiLeakError):
        db.save_policy_audit(
            line_of_business="AUTO",
            insurer="Aseguradora Clásica SA",
            annual_premium_eur=Decimal("645.00"),
            expiry_date=date(2025, 6, 30),
            cancellation_deadline=date(2025, 5, 30),
            audit_json=json.dumps({"dni": valid_dni}),
        )


def test_insurance_cli_demo_json_and_human_output() -> None:
    """peseta insurance audit --demo --json y salida humana validan contra Pydantic sin PII."""
    runner = CliRunner()
    res_json = runner.invoke(app, ["insurance", "audit", "--demo", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert_no_pii(res_json.stdout, context="CLI insurance --demo --json")

    parsed = InsuranceAuditResult.model_validate_json(res_json.stdout)
    assert parsed.line_of_business == "AUTO"
    assert parsed.legal_deadlines.status == "URGENT"
    assert parsed.legal_deadlines.policyholder_cancel_deadline == date(2025, 5, 30)
    assert parsed.grounding_verified is True
    assert len(parsed.comparisons) == 2
    assert parsed.best_quote is not None
    assert parsed.best_quote.has_coverage_trap is True

    res_human = runner.invoke(app, ["insurance", "audit", "--demo"])
    assert res_human.exit_code == 0, res_human.output
    assert "DirectLow Seguros" in res_human.stdout
    assert "2025-05-30" in res_human.stdout
    assert "pág." in res_human.stdout


def test_tui_demo_navigates_all_three_tabs_and_renders_insurance() -> None:
    """Textual app.run_test() navega 1 -> 2 -> 3 en --demo y renderiza Seguros con citas."""

    async def _exercise() -> None:
        tui = PesetaApp(demo=True, initial_tab="tab-electricity")
        async with tui.run_test(size=(135, 45)) as pilot:
            await pilot.pause()
            tabs = tui.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-electricity"

            await pilot.press("2")
            await pilot.pause()
            assert tabs.active == "tab-fuel"

            await pilot.press("6")
            await pilot.pause()
            assert tabs.active == "tab-insurance"

            ins_table = tui.query_one("#insurance-table", DataTable)
            assert ins_table.row_count == 3  # Póliza actual + 2 presupuestos

            kpi_deadline = str(tui.query_one("#ins-kpi-deadline", Static).render())
            assert "2025-05-30" in kpi_deadline
            assert "URGENT" in kpi_deadline

            excl_panel_curr = str(tui.query_one("#ins-exclusions-panel", Static).render())
            assert "pág. 3" in excl_panel_curr

            # Mover cursor a la oferta #1 (DirectLow Seguros) muestra sus citas en pág. 4
            await pilot.press("down")
            await pilot.pause()
            detail_panel = str(tui.query_one("#ins-detail-panel", Static).render())
            excl_panel_quote = str(tui.query_one("#ins-exclusions-panel", Static).render())
            assert "DirectLow Seguros" in detail_panel
            assert "pág. 4" in excl_panel_quote
            assert "ALTA" in excl_panel_quote

            await pilot.press("3")
            await pilot.pause()
            assert tabs.active == "tab-electricity"

            await pilot.press("q")

    asyncio.run(_exercise())


def test_mcp_audit_insurance_policies_contract_and_pii_gate() -> None:
    """La tool MCP audit_insurance_policies devuelve McpToolResponse válido y bloquea PII."""

    async def _exercise() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert {
            "simulate_electricity_20td",
            "optimize_fuel_route",
            "audit_insurance_policies",
        }.issubset(names)

        res = await server.call_tool("audit_insurance_policies", {"demo": True})
        assert not res.is_error
        payload = res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(payload, context="MCP insurance tool")

        env = McpToolResponse[InsuranceAuditResult].model_validate_json(payload)
        assert env.taxes_included is True
        assert env.degraded_mode is False
        assert env.data_freshness is not None
        assert env.data.legal_deadlines.policyholder_cancel_deadline == date(2025, 5, 30)
        assert env.data.best_quote is not None
        assert env.data.best_quote.has_coverage_trap is True

    asyncio.run(_exercise())
