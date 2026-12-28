"""Tests exhaustivos de Escudo PII fail-closed, pipeline híbrido SLM y kit ml/."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from peseta_cli.ai.errors import AiPipelineError
from peseta_cli.ai.hybrid_extractor import (
    HybridInvoiceExtractor,
    VerticalKind,
    validate_local_slm_url,
)
from peseta_cli.ai.image_shield import (
    DEFAULT_MARGIN_PX,
    DetectedCodeBox,
    OcrWordBox,
    detect_pii_visual_regions,
    is_cnmc_qr_payload,
    redact_image_fail_closed,
    sanitized_image_context,
)
from peseta_cli.cli import app
from peseta_core.privacy import (
    PiiRedactionFailedError,
    PiiShield,
    ShieldLayer,
    assert_no_pii,
    assert_shield_clean,
    is_valid_luhn_card,
)
from peseta_core.privacy.validators import DNI_LETTERS

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_dni(num: int) -> str:
    return f"{num:08d}{DNI_LETTERS[num % 23]}"


def _make_nie(prefix_idx: int, body: int) -> str:
    return f"{'XYZ'[prefix_idx]}{body:07d}{DNI_LETTERS[int(f'{prefix_idx}{body:07d}') % 23]}"


def _make_cif(body: str) -> str:
    even_sum = sum(int(body[i]) for i in (1, 3, 5))
    odd_sum = sum((int(body[i]) * 2) // 10 + (int(body[i]) * 2) % 10 for i in (0, 2, 4, 6))
    ctrl = (10 - ((even_sum + odd_sum) % 10)) % 10
    return f"B{body}{ctrl}"


def _make_cups(seed_num: int) -> str:
    digits16 = f"0021{seed_num:012d}"
    rem = int(digits16) % 529
    return f"ES{digits16}{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}0F"


def _make_iban(seed_num: int) -> str:
    bban = f"2100{seed_num:016d}"
    check = 98 - (int(f"{bban}142800") % 97)
    raw = f"ES{check:02d}{bban}"
    return f"{raw[:4]} {raw[4:8]} {raw[8:12]} {raw[12:16]} {raw[16:20]} {raw[20:24]}"


def _make_luhn_card(body15: str) -> str:
    rev = [int(ch) for ch in body15[::-1]]
    total = sum(
        ((n * 2 - 9) if n * 2 > 9 else n * 2) if idx % 2 == 0 else n for idx, n in enumerate(rev)
    )
    check = (10 - (total % 10)) % 10
    full = f"{body15}{check}"
    return f"{full[:4]} {full[4:8]} {full[8:12]} {full[12:16]}"


class _MockExternalFallback:
    def __init__(self, reply: dict[str, Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._reply = reply or {}

    @property
    def provider_name(self) -> str:
        return "mock-external-llm"

    def complete_missing_fields(
        self,
        *,
        redacted_text: str,
        vertical: VerticalKind,
        extracted_local: dict[str, Any],
        missing_fields: list[str],
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "redacted_text": redacted_text,
                "vertical": vertical,
                "extracted_local": extracted_local,
                "missing_fields": missing_fields,
            }
        )
        return dict(self._reply)


class _FakeLocalSlm:
    def __init__(
        self,
        *,
        extract_payload: dict[str, Any],
        available: bool = True,
        mask_fn: Any = None,
    ) -> None:
        self._payload = extract_payload
        self._available = available
        self._mask_fn = mask_fn

    @property
    def model_name(self) -> str:
        return "peseta-extract-fake"

    def is_available(self) -> bool:
        return self._available

    def extract_invoice(self, text: str, vertical: VerticalKind) -> dict[str, Any]:
        _ = (text, vertical)
        return dict(self._payload)

    def mask_pii(self, text: str) -> str:
        if self._mask_fn is not None:
            return str(self._mask_fn(text))
        return text


class _FakeSemanticMasker:
    def __init__(self, target_phrase: str, replacement: str = "[PERSONA_1]") -> None:
        self._target = target_phrase
        self._repl = replacement

    @property
    def layer_name(self) -> ShieldLayer:
        return "layer2_ner"

    def is_available(self) -> bool:
        return True

    def mask(self, text: str) -> str:
        return text.replace(self._target, self._repl)


class _FakeOcrBackend:
    def __init__(
        self,
        *,
        available: bool = True,
        first_boxes: list[OcrWordBox] | None = None,
        after_boxes: list[OcrWordBox] | None = None,
    ) -> None:
        self._available = available
        self._first = list(first_boxes or ())
        self._after = list(after_boxes or ())
        self.calls = 0

    def is_available(self) -> bool:
        return self._available

    def unavailable_reason(self) -> str:
        return "Instala pillow pytesseract y tesseract-ocr-spa."

    def extract_word_boxes(self, image_path: Path) -> list[OcrWordBox]:
        _ = image_path
        self.calls += 1
        if self.calls == 1:
            return list(self._first)
        return list(self._after)


class _RecordingBoxDrawer:
    def __init__(self, *, available: bool = True) -> None:
        self._available = available
        self.recorded_boxes: list[tuple[int, int, int, int]] = []
        self.last_output: Path | None = None

    def is_available(self) -> bool:
        return self._available

    def unavailable_reason(self) -> str:
        return "Instala pillow."

    def draw_black_boxes(
        self,
        source_path: Path,
        boxes: list[tuple[int, int, int, int]],
        output_path: Path,
    ) -> None:
        self.recorded_boxes = list(boxes)
        self.last_output = output_path
        output_path.write_bytes(source_path.read_bytes())
        os.chmod(output_path, 0o600)


class _FakeCodeDetector:
    def __init__(self, codes: list[DetectedCodeBox]) -> None:
        self._codes = codes

    def is_available(self) -> bool:
        return True

    def detect_codes(self, image_path: Path) -> list[DetectedCodeBox]:
        _ = image_path
        return list(self._codes)


def test_text_shield_redacts_24_synthetic_spanish_invoices_with_zero_leaks() -> None:
    """24 facturas sintéticas variadas (todos los tipos PII) salen con 0 fugas."""
    shield = PiiShield()
    street_variants = (
        "C/ Roble 14, Piso 3º B, 28013 Madrid",
        "Calle de las Acacias 22, Portal 2, 08008 Barcelona",
        "Avda. del Prado 8, 4º Izq, 46002 Valencia",
        "Pza. de la Fuente 3, Bajo A, 41004 Sevilla",
    )
    holder_labels = ("Titular", "Cliente", "Nombre y apellidos", "Tomador del seguro")
    cps = ("28013", "08008", "46002", "41004")

    for i in range(24):
        cups = _make_cups(100000 + i)
        iban = _make_iban(200000 + i)
        dni = _make_dni(12345000 + i)
        nie = _make_nie(i % 3, 2345000 + i)
        cif = _make_cif(f"{3000000 + i:07d}")
        card = _make_luhn_card(f"411111{100000000 + i:09d}")
        assert is_valid_luhn_card(card)
        holder = f"Lucía Navarro Morales-{i}"
        street = street_variants[i % len(street_variants)]
        cp_expected = cps[i % len(cps)]
        label = holder_labels[i % len(holder_labels)]
        phone = f"600 {100 + i:03d} {200 + i:03d}"
        email = f"cliente.{i}@dominio-demo.example"
        contract = f"CTR-2026-{500000 + i}"
        mandate = f"SEPA-MND-{7000000 + i}"
        addr_label = "Inmueble asegurado" if i % 4 == 3 else "Domicilio de suministro"

        invoice = (
            f"Factura sintética 2.0TD #{i}\n"
            f"{label}: {holder}\n"
            f"DNI: {dni} | NIE: {nie} | CIF: {cif}\n"
            f"{addr_label}: {street}\n"
            f"CUPS: {cups}\n"
            f"IBAN: {iban} | Tarjeta: {card}\n"
            f"Nº de contrato: {contract} | Mandato SEPA: {mandate}\n"
            f"Teléfono: {phone} | Email: {email}\n"
            f"Potencia P1: 4,60 kW | P2: 4,60 kW | Consumo P1: 100 kWh\n"
            f"Importe total a pagar: 64,20 €\n"
        )
        res = shield.redact_text(invoice, preserve_postal_code=True, fail_closed=True)
        assert res.verified_clean is True
        assert res.pii_masked_count >= 9
        assert cp_expected in res.preserved_postal_codes
        assert_no_pii(res.redacted_text, context=f"synthetic invoice {i}")
        assert_shield_clean(res.redacted_text, context=f"synthetic invoice shield {i}")

        for raw_secret in (
            cups,
            iban,
            dni,
            nie,
            cif,
            card,
            holder,
            phone,
            email,
            contract,
            mandate,
        ):
            assert raw_secret not in res.redacted_text

        # Verifica que incluso serializado en JSON (con \\n) pasa sin falsos positivos
        serialized = json.dumps({"redacted_text": res.redacted_text}, ensure_ascii=False)
        assert_shield_clean(serialized, context=f"synthetic json {i}")


def test_text_shield_layer2_hook_preserves_layer1_placeholders() -> None:
    shield = PiiShield(semantic_maskers=[_FakeSemanticMasker("Don Quijote Demo")])
    cups = _make_cups(999111)
    text = f"CUPS: {cups}\nNota interna de Don Quijote Demo sobre lectura."
    res = shield.redact_text(text)
    assert "[CUPS_1]" in res.redacted_text
    assert "[PERSONA_1]" in res.redacted_text
    assert "Don Quijote Demo" not in res.redacted_text
    assert "layer2_ner" in res.layers_applied
    assert res.verified_clean is True


def test_fail_closed_aborts_before_calling_external_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Si el redactor falla o deja PII sin cubrir, aborta con 0 llamadas al LLM externo."""
    from peseta_core.privacy import redactor as redactor_mod
    from peseta_core.privacy import shield as shield_mod

    iban = _make_iban(424242)
    raw = f"Tarifa 2.0TD\nIBAN: {iban}\nImporte total: 50,00 €"

    def _broken_redact(text: str) -> Any:
        return redactor_mod.RedactionResult(redacted_text=text, findings=[], mapping={})

    monkeypatch.setattr(shield_mod, "redact_pii", _broken_redact)

    fallback = _MockExternalFallback(reply={"dias_facturados": 30})
    extractor = HybridInvoiceExtractor(external_fallback=fallback)
    with pytest.raises(PiiRedactionFailedError):
        extractor.extract(raw, vertical="luz", solo_local=False, solo_enmascarar=False)

    assert len(fallback.calls) == 0


def test_visual_image_shield_masks_pii_and_private_qr_but_preserves_cnmc_qr(
    tmp_path: Path,
) -> None:
    """Dibuja cajas negras +4 px sobre PII/QR privado, respeta QR CNMC y borra el temporal."""
    img_path = tmp_path / "factura.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")

    cups = _make_cups(777888)
    ocr = _FakeOcrBackend(
        available=True,
        first_boxes=[
            OcrWordBox(text="Titular:", left=10, top=10, width=40, height=12, line_id=1),
            OcrWordBox(text="Elena", left=55, top=10, width=30, height=12, line_id=1),
            OcrWordBox(text="Vega", left=90, top=10, width=30, height=12, line_id=1),
            OcrWordBox(text="CUPS:", left=10, top=30, width=35, height=12, line_id=2),
            OcrWordBox(text=cups, left=50, top=30, width=160, height=12, line_id=2),
            OcrWordBox(text="Total", left=10, top=60, width=35, height=12, line_id=3),
            OcrWordBox(text="52,10€", left=50, top=60, width=45, height=12, line_id=3),
        ],
        after_boxes=[
            OcrWordBox(text="Total", left=10, top=60, width=35, height=12, line_id=3),
            OcrWordBox(text="52,10€", left=50, top=60, width=45, height=12, line_id=3),
        ],
    )
    drawer = _RecordingBoxDrawer(available=True)
    detector = _FakeCodeDetector(
        [
            DetectedCodeBox(
                left=250,
                top=20,
                width=60,
                height=60,
                payload="https://comparador.cnmc.gob.es/facturaluz/inicio/?id=123",
                code_type="QR",
            ),
            DetectedCodeBox(
                left=340,
                top=20,
                width=60,
                height=60,
                payload="https://tracking.privado.example/ref/999",
                code_type="QR",
            ),
        ]
    )

    assert is_cnmc_qr_payload("https://comparador.cnmc.gob.es/facturaluz/inicio/") is True
    assert is_cnmc_qr_payload("https://comparador.cnmc.gob.es.evil.example/") is False

    regions = detect_pii_visual_regions(
        ocr._first,
        margin_px=DEFAULT_MARGIN_PX,
        code_boxes=detector._codes,
    )
    reasons = {r.reason for r in regions}
    assert "TITULAR" in reasons
    assert "CUPS" in reasons
    assert "PRIVATE_QR" in reasons
    # El QR privado (left=340..400) debe ampliarse con margen +4 px
    assert any(r.left == 336 and r.top == 16 and r.right == 404 and r.bottom == 84 for r in regions)
    # El QR CNMC (left=250..310) NO debe taparse
    assert not any(r.left == 246 and r.right == 314 for r in regions)

    temp_seen: Path | None = None
    with sanitized_image_context(
        img_path,
        ocr_backend=ocr,
        box_drawer=drawer,
        code_detector=detector,
        margin_px=4,
    ) as vis_res:
        assert vis_res.sanitized_path is not None
        temp_seen = vis_res.sanitized_path
        assert temp_seen.exists()
        assert stat.S_IMODE(temp_seen.stat().st_mode) == 0o600
        assert vis_res.verified_clean is True
        assert vis_res.regions_masked == len(regions)

    assert temp_seen is not None and not temp_seen.exists()


def test_visual_image_shield_fails_closed_when_ocr_missing_or_reocr_leaks(tmp_path: Path) -> None:
    img_path = tmp_path / "scan.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nSCAN")

    missing_ocr = _FakeOcrBackend(available=False)
    drawer = _RecordingBoxDrawer(available=True)
    with pytest.raises(PiiRedactionFailedError, match="OCR local"):
        redact_image_fail_closed(img_path, ocr_backend=missing_ocr, box_drawer=drawer)
    assert drawer.last_output is None

    # Si tras dibujar cajas el re-OCR sigue devolviendo el DNI, borra el temporal y falla
    dni = _make_dni(87654321)
    leaking_ocr = _FakeOcrBackend(
        available=True,
        first_boxes=[OcrWordBox(text=dni, left=10, top=10, width=80, height=12, line_id=1)],
        after_boxes=[OcrWordBox(text=dni, left=10, top=10, width=80, height=12, line_id=1)],
    )
    with pytest.raises(PiiRedactionFailedError):
        redact_image_fail_closed(img_path, ocr_backend=leaking_ocr, box_drawer=drawer)
    assert drawer.last_output is not None and not drawer.last_output.exists()


def test_hybrid_extractor_local_complete_partial_redacted_and_slm_pii_block() -> None:
    cups = _make_cups(333444)
    dni = _make_dni(11223344)
    raw = (
        f"Titular: Hugo Morales Campos | DNI: {dni}\n"
        f"CUPS: {cups}\n"
        "Factura 2.0TD\n"
        "Periodo: 30 días\n"
        "Potencia P1: 4,60 kW | P2: 4,60 kW\n"
        "Importe total a pagar: 72,50 €\n"
    )

    # 1. SLM local devuelve todo completo -> 0 llamadas a fallback externo
    full_slm = _FakeLocalSlm(
        extract_payload={
            "tarifa": "2.0TD",
            "dias_facturados": 30,
            "potencia_p1_kw": 4.6,
            "potencia_p2_kw": 4.6,
            "kwh_p1": 90.0,
            "kwh_p2": 110.0,
            "kwh_p3": 140.0,
            "importe_total_eur": 72.5,
        }
    )
    fb_unused = _MockExternalFallback()
    res_full = HybridInvoiceExtractor(local_slm=full_slm, external_fallback=fb_unused).extract(
        raw, vertical="luz", solo_local=False, solo_enmascarar=False
    )
    assert res_full.extractor_stage == "local_complete"
    assert res_full.llm_fallback_used is False
    assert fb_unused.calls == []

    # 2. SLM local parcial + PII colada en su JSON -> sanitizada y fallback recibe 0 PII
    partial_slm = _FakeLocalSlm(
        extract_payload={
            "tarifa": "2.0TD",
            "dias_facturados": 30,
            "potencia_p1_kw": 4.6,
            "potencia_p2_kw": 4.6,
            "territorio": cups,  # intento adversarial/bug de colar CUPS
        }
    )
    fb_used = _MockExternalFallback(reply={"kwh_p1": 80.0, "kwh_p2": 95.0, "kwh_p3": 130.0})
    res_hybrid = HybridInvoiceExtractor(local_slm=partial_slm, external_fallback=fb_used).extract(
        raw, vertical="luz", solo_local=False, solo_enmascarar=False
    )
    assert res_hybrid.extractor_stage == "hybrid_llm_fallback"
    assert res_hybrid.status == "hybrid_complete"
    assert res_hybrid.llm_fallback_used is True
    assert res_hybrid.pii_verified_clean is True
    assert "territorio" not in res_hybrid.extracted_local  # sanitizado (null filtrado)
    assert len(fb_used.calls) == 1
    sent = json.dumps(fb_used.calls[0], ensure_ascii=False)
    assert cups not in sent and dni not in sent and "Hugo Morales" not in sent
    assert_no_pii(sent, context="hybrid fallback payload")
    assert set(fb_used.calls[0]["missing_fields"]) == {"kwh_p1", "kwh_p2", "kwh_p3"}
    assert_no_pii(res_hybrid.model_dump_json(), context="hybrid final result")

    # 3. Modo --solo-enmascarar / MCP -> devuelve partial_redacted con 0 llamadas externas
    fb_mcp = _MockExternalFallback()
    res_mcp = HybridInvoiceExtractor(external_fallback=fb_mcp).extract(
        raw, vertical="luz", solo_enmascarar=True, include_redacted_text=True
    )
    assert res_mcp.status == "partial_redacted"
    assert res_mcp.pii_masked_count >= 3
    assert res_mcp.pii_verified_clean is True
    assert res_mcp.redacted_text is not None
    assert_shield_clean(res_mcp.redacted_text)
    assert fb_mcp.calls == []


@pytest.mark.parametrize(
    "good_url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434/",
        "http://[::1]:11434",
        "https://127.0.0.1:8443",
    ],
)
def test_validate_local_slm_url_allows_loopback(good_url: str) -> None:
    assert validate_local_slm_url(good_url).startswith(("http://", "https://"))


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://evil.com:11434",
        "http://169.254.169.254/latest/meta-data",
        "https://10.0.0.5:11434",
        "http://user:pass@127.0.0.1:11434",
        "file:///etc/passwd",
        "",
    ],
)
def test_validate_local_slm_url_blocks_ssrf(bad_url: str) -> None:
    with pytest.raises(AiPipelineError):
        validate_local_slm_url(bad_url)


def test_cli_redactar_privacizar_describe_and_fail_closed_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    runner = CliRunner()

    cups = _make_cups(555666)
    dni = _make_dni(44556677)
    iban = _make_iban(888999)
    inv = tmp_path / "luz.txt"
    inv.write_text(
        f"Titular: Marta Ortega Ruiz | DNI: {dni}\n"
        f"Domicilio de suministro: Calle del Olmo 5, 28013 Madrid\n"
        f"CUPS: {cups} | IBAN: {iban}\n"
        "Tarifa 2.0TD | Periodo: 30 días\n"
        "Potencia P1: 4,60 kW | P2: 4,60 kW\n"
        "Consumo P1: 80 kWh\nConsumo P2: 90 kWh\nConsumo P3: 150 kWh\n"
        "Importe total a pagar: 61,40 €\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "clean.txt"

    res = runner.invoke(
        app,
        [
            "redactar",
            str(inv),
            "--tipo",
            "luz",
            "--extraer-local",
            "--salida",
            str(out_file),
            "--json",
            "--no-input",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "\x1b[" not in res.stdout
    assert "…" not in res.stdout
    payload = json.loads(res.stdout)
    assert payload["pii_verified_clean"] is True
    assert payload["pii_masked_count"] >= 5
    assert payload["extracted_local"]["dias_facturados"] == 30
    assert out_file.is_file()
    assert stat.S_IMODE(out_file.stat().st_mode) == 0o600
    clean_text = out_file.read_text(encoding="utf-8")
    assert_no_pii(clean_text, context="cli redactar salida")
    assert cups not in clean_text and dni not in clean_text and iban not in clean_text

    # Alias oculto `privacizar`
    alias_res = runner.invoke(app, ["privacizar", str(inv), "--json", "--no-input"])
    assert alias_res.exit_code == 0, alias_res.output
    assert json.loads(alias_res.stdout)["pii_verified_clean"] is True

    # `describe redactar --json`
    desc_res = runner.invoke(app, ["describe", "redactar", "--json"])
    assert desc_res.exit_code == 0, desc_res.output
    desc = json.loads(desc_res.stdout)
    assert desc["command"] == "redactar"
    assert desc["output_schema"]["title"] == "RedactCommandOutput"

    # Imagen sin OCR local -> fail-closed exit 1
    png = tmp_path / "foto.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    img_res = runner.invoke(app, ["redactar", str(png), "--json", "--no-input"])
    assert img_res.exit_code == 1
    assert img_res.stdout == ""
    err_env = json.loads(img_res.stderr)
    assert err_env["error"]["code"] == "PII_REDACTION_FAILED"


def test_ml_kit_dataset_notebooks_and_offline_benchmark_smoke(tmp_path: Path) -> None:
    """Valida dataset_gen (40 muestras), notebooks nbformat-4 y eval_slm_vs_llm offline."""
    data_dir = tmp_path / "ml_data"
    gen_proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "dataset_gen.py"),
            "--samples",
            "40",
            "--seed",
            "99",
            "--out",
            str(data_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    summary = json.loads(gen_proc.stdout)
    assert summary["total_samples"] == 40
    assert summary["layouts_disjoint"] is True
    assert summary["pii_leaks"] == 0

    layouts_by_split: dict[str, set[str]] = {}
    for split in ("train", "val", "test_unseen_layouts"):
        rows = [
            json.loads(line)
            for line in (data_dir / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        layouts_by_split[split] = {r["layout_id"] for r in rows}
        for rec in rows:
            ans = rec["messages"][2]["content"]
            assert_no_pii(ans, context=rec["id"])
            assert_shield_clean(ans, context=rec["id"])
            if rec["task"] == "extract_invoice":
                parsed = json.loads(ans)
                assert "missing_fields" in parsed

    assert layouts_by_split["train"].isdisjoint(layouts_by_split["test_unseen_layouts"])
    assert layouts_by_split["train"].isdisjoint(layouts_by_split["val"])
    assert layouts_by_split["val"].isdisjoint(layouts_by_split["test_unseen_layouts"])

    # Notebooks válidos nbformat 4 y sin PII
    for nb_name in ("peseta_slm_finetune.ipynb", "peseta_vlm_ocr_finetune.ipynb"):
        nb_path = REPO_ROOT / "ml" / "colab" / nb_name
        raw_nb = nb_path.read_text(encoding="utf-8")
        assert_no_pii(raw_nb, context=nb_name)
        nb = json.loads(raw_nb)
        assert nb["nbformat"] == 4
        assert len(nb["cells"]) >= 4
        assert all(cell.get("source") for cell in nb["cells"])

    # Benchmark offline sobre test_unseen_layouts.jsonl
    bench_out = tmp_path / "bench.json"
    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "eval_slm_vs_llm.py"),
            "--dataset",
            str(data_dir / "test_unseen_layouts.jsonl"),
            "--modes",
            "deterministic,hybrid-shield",
            "--mock-fallback",
            "--json-out",
            str(bench_out),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    results = json.loads(bench_out.read_text(encoding="utf-8"))
    assert len(results) == 2
    for row in results:
        assert row["pii_leak_rate"] == 0.0
        assert row["json_valid_rate"] == 1.0


def test_ollama_client_openai_compatible_loopback_and_no_recursive_slm_on_enums() -> None:
    """Verifica /v1/chat/completions loopback y que sanitize_structured_dict no nulifique enums."""
    from peseta_cli.ai.hybrid_extractor import OllamaLocalSlmClient

    calls: list[tuple[str, str]] = []

    class _FakeResp:
        def __init__(self, status_code: int, body: dict[str, Any]) -> None:
            self.status_code = status_code
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _FakeHttp:
        def get(self, url: str, timeout: float = 2.0) -> _FakeResp:
            _ = timeout
            calls.append(("GET", url))
            if url.endswith("/api/tags"):
                return _FakeResp(404, {})
            if url.endswith("/v1/models"):
                return _FakeResp(200, {"data": [{"id": "peseta-extract-0.5b-v2-q4_k_m.gguf"}]})
            return _FakeResp(404, {})

        def post(self, url: str, json: dict[str, Any], timeout: float = 20.0) -> _FakeResp:
            _ = (timeout, json)
            calls.append(("POST", url))
            return _FakeResp(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": '{"tarifa":"2.0TD","missing_fields":[]}',
                            }
                        }
                    ]
                },
            )

    client = OllamaLocalSlmClient(
        base_url="http://127.0.0.1:11434",
        model="peseta-extract",
        http_client=_FakeHttp(),
    )
    assert client.is_available() is True
    parsed = client.extract_invoice("Tarifa 2.0TD", "luz")
    assert parsed["tarifa"] == "2.0TD"
    assert any(method == "POST" and url.endswith("/v1/chat/completions") for method, url in calls)

    # sanitize_structured_dict no debe llamar a layer2_slm en enums cortos como '2.0TD'/'auto'
    mask_calls = 0

    def _noisy_mask(text: str) -> str:
        nonlocal mask_calls
        mask_calls += 1
        return f"[MASKED:{text}]"

    noisy_slm = _FakeLocalSlm(
        extract_payload={
            "tarifa": "2.0TD",
            "dias_facturados": 30,
            "potencia_p1_kw": 4.6,
            "potencia_p2_kw": 4.6,
            "kwh_p1": 100.0,
            "kwh_p2": 100.0,
            "kwh_p3": 100.0,
            "importe_total_eur": 60.0,
        },
        mask_fn=_noisy_mask,
    )
    res = HybridInvoiceExtractor(local_slm=noisy_slm).extract(
        "Factura 2.0TD", vertical="luz", solo_local=True
    )
    assert res.extracted_local["tarifa"] == "2.0TD"
    assert res.status == "local_complete"
    assert mask_calls == 0


def test_eval_harness_reports_vertical_missing_f1_and_mask_recall(tmp_path: Path) -> None:
    """Verifica nuevas métricas de ml/eval_slm_vs_llm.py (`by_vertical`, `missing_fields_f1`)."""
    data_dir = tmp_path / "ml_eval_metrics"
    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "dataset_gen.py"),
            "--samples",
            "40",
            "--seed",
            "77",
            "--out",
            str(data_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    out = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "eval_slm_vs_llm.py"),
            "--dataset",
            str(data_dir / "test_unseen_layouts.jsonl"),
            "--modes",
            "deterministic",
            "--include-mask",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    metrics = json.loads(out.stdout)[0]
    assert "by_vertical" in metrics and isinstance(metrics["by_vertical"], dict)
    assert 0.0 <= metrics["missing_fields_f1"] <= 1.0
    assert metrics["mask_samples"] >= 0
    assert metrics["pii_leak_rate"] == 0.0


def test_shield_handles_json_escaped_newlines_safely() -> None:
    """No confunde placeholders tras \\n escapado en JSON, pero sí caza PII real."""
    from peseta_core.privacy import find_shield_residuals

    clean_json = json.dumps(
        {
            "redacted_text": (
                "Datos del titular:\n[TITULAR_1]\nDirección:\n[DIRECCION_1] (CP 48009)\n"
                "Contrato: [CONTRATO_1]"
            )
        },
        ensure_ascii=False,
    )
    assert find_shield_residuals(clean_json) == []

    dirty_holder_json = json.dumps(
        {"redacted_text": "Datos del titular:\nElena Ficticia Prueba\nContrato: [CONTRATO_1]"},
        ensure_ascii=False,
    )
    assert "TITULAR" in find_shield_residuals(dirty_holder_json)

    dirty_addr_json = json.dumps(
        {"redacted_text": "Dirección:\nCalle Ejemplo Ficticia 42, 3B\nContrato: [CONTRATO_1]"},
        ensure_ascii=False,
    )
    assert "DIRECCION_ETIQUETADA" in find_shield_residuals(dirty_addr_json)
