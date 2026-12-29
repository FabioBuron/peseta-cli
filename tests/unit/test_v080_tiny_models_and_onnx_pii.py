"""Tests unitarios para Phase 2-4: `pii_dataset_gen`, `OnnxPiiMasker` y extractores tiny."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "ml"))


class _FakeEncoded:
    def __init__(self, ids: list[int], offsets: list[tuple[int, int]]) -> None:
        self.ids = ids
        self.attention_mask = [1] * len(ids)
        self.type_ids = [0] * len(ids)
        self.offsets = offsets


class _FakeTokenizer:
    def __init__(self, mapping: list[tuple[str, int, int]]) -> None:
        self._mapping = mapping

    def encode(self, text: str) -> _FakeEncoded:
        ids = [idx + 1 for idx in range(len(self._mapping))]
        offsets = [(st, en) for _, st, en in self._mapping]
        return _FakeEncoded(ids, offsets)


class _FakeSession:
    def __init__(self, logits_rows: list[list[float]]) -> None:
        self._logits_rows = logits_rows
        self.calls: int = 0

    def run(self, outputs: list[str], feed: dict[str, Any]) -> list[Any]:
        self.calls += 1
        return [[self._logits_rows]]


def _build_mock_onnx_masker(
    *,
    text: str,
    tokens: list[tuple[str, int, int, str]],
    preserve_postal_code: bool = True,
) -> Any:
    from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker

    id2label = {
        0: "O",
        1: "B-TITULAR",
        2: "I-TITULAR",
        3: "B-DIRECCION",
        4: "I-DIRECCION",
        5: "B-CUPS",
        6: "I-CUPS",
    }
    label2id = {v: k for k, v in id2label.items()}
    logits: list[list[float]] = []
    mapping: list[tuple[str, int, int]] = []
    for tok, st, en, lbl in tokens:
        row = [-5.0] * len(id2label)
        row[label2id[lbl]] = 5.0
        logits.append(row)
        mapping.append((tok, st, en))

    cfg = {
        "id2label": {str(k): v for k, v in id2label.items()},
        "input_names": ["input_ids", "attention_mask"],
        "max_length": 512,
        "stride": 64,
        "entity_threshold": 0.5,
    }
    return OnnxPiiMasker(
        preserve_postal_code=preserve_postal_code,
        _session=_FakeSession(logits),
        _tokenizer=_FakeTokenizer(mapping),
        _config=cfg,
    )


def test_pii_dataset_gen_smoke_offsets_disjoint_and_hard_negatives(tmp_path: Path) -> None:
    """Valida offsets exactos, disyunción de splits/pools y negativos duros en 60 muestras."""
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "pii_dataset_gen.py"),
            "--samples",
            "60",
            "--seed",
            "42",
            "--out",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    summary = json.loads(proc.stdout)
    assert summary["total_samples"] == 60
    assert summary["layouts_disjoint"] is True
    assert summary["pools_disjoint"] is True
    assert summary["bio_label_count"] == 21
    assert len(summary["test_pii_adversarial_unseen_sha256"]) == 64

    layouts_by_split: dict[str, set[str]] = {}
    pure_negs = 0
    for split, filename in (
        ("train", "pii_ner_train.jsonl"),
        ("val", "pii_ner_val.jsonl"),
        ("test", "test_pii_adversarial_unseen.jsonl"),
    ):
        rows = [
            json.loads(line)
            for line in (tmp_path / filename).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        layouts_by_split[split] = {r["layout_id"] for r in rows}
        for rec in rows:
            txt = rec["text"]
            prev_end = -1
            if rec["is_pure_negative"]:
                pure_negs += 1
                assert rec["entities"] == []
                assert len(rec["hard_negatives"]) >= 3
            for ent in rec["entities"]:
                st, en = ent["start"], ent["end"]
                assert 0 <= st < en <= len(txt)
                assert st >= prev_end
                assert txt[st:en].strip()
                prev_end = en

    assert pure_negs >= 1
    assert layouts_by_split["train"].isdisjoint(layouts_by_split["val"])
    assert layouts_by_split["train"].isdisjoint(layouts_by_split["test"])
    assert layouts_by_split["val"].isdisjoint(layouts_by_split["test"])


def test_onnx_pii_masker_decodes_bio_preserves_layer1_and_cp() -> None:
    """Capa 2 ONNX no altera placeholders de Capa 1 y conserva CP genérico en DIRECCION."""
    text = "Hola Ana Ruiz, vive en C/ Laurel 4, 28013 Madrid. CUPS [CUPS_1]"
    ana_s = text.index("Ana")
    ruiz_s = text.index("Ruiz")
    dir_s = text.index("C/ Laurel")
    dir_e = text.index(". CUPS")
    cups_s = text.index("[CUPS_1]")
    tokens = [
        ("Hola", 0, 4, "O"),
        ("Ana", ana_s, ana_s + 3, "B-TITULAR"),
        ("Ruiz", ruiz_s, ruiz_s + 4, "I-TITULAR"),
        ("C/ Laurel 4, 28013", dir_s, dir_e, "B-DIRECCION"),
        ("[CUPS_1]", cups_s, cups_s + len("[CUPS_1]"), "B-CUPS"),
    ]
    masker = _build_mock_onnx_masker(text=text, tokens=tokens, preserve_postal_code=True)
    assert masker.is_available() is True
    assert masker.layer_name == "layer2_ner"

    masked = masker.mask(text)
    assert "[CUPS_1]" in masked
    assert "[CUPS_2]" not in masked
    assert "Ana Ruiz" not in masked
    assert "[TITULAR_1]" in masked
    assert "[DIRECCION_1] (CP 28013)" in masked


def test_onnx_pii_masker_resolution_and_unavailable_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resuelve arg -> PESETA_PII_ONNX_DIR -> XDG y falla limpiamente si faltan artefactos."""
    from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker, resolve_onnx_pii_model_dir

    env_dir = tmp_path / "env_ner"
    env_dir.mkdir()
    xdg_root = tmp_path / "xdg"
    xdg_dir = xdg_root / "peseta" / "models" / "peseta-pii-ner"
    xdg_dir.mkdir(parents=True)

    monkeypatch.setenv("PESETA_PII_ONNX_DIR", str(env_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_root))
    assert resolve_onnx_pii_model_dir() == env_dir

    monkeypatch.delenv("PESETA_PII_ONNX_DIR")
    assert resolve_onnx_pii_model_dir() == xdg_dir

    explicit_dir = tmp_path / "explicit_ner"
    explicit_dir.mkdir()
    assert resolve_onnx_pii_model_dir(explicit_dir) == explicit_dir

    masker = OnnxPiiMasker(model_dir=explicit_dir)
    assert masker.is_available() is False
    assert masker.unavailable_reason is not None
    assert masker.mask("Texto libre") == "Texto libre"


def test_shield_counts_exact_layer2_placeholders_and_hybrid_skips_slm_masker() -> None:
    """PiiShield cuenta entidades exactas de Capa 2 y Hybrid evita layer2_slm si hay NER."""
    from peseta_cli.ai.hybrid_extractor import HybridInvoiceExtractor
    from peseta_core.privacy.shield import PiiShield

    text = "Estimado Jordi Puig i Soler\nSuministro pendiente en vivienda habitual"
    jordi_s = text.index("Jordi")
    jordi_e = text.index("\n")
    addr_s = text.index("vivienda")
    addr_e = len(text)
    masker = _build_mock_onnx_masker(
        text=text,
        tokens=[
            ("Jordi Puig i Soler", jordi_s, jordi_e, "B-TITULAR"),
            ("vivienda habitual", addr_s, addr_e, "B-DIRECCION"),
        ],
    )
    shield = PiiShield(semantic_maskers=[masker])
    res = shield.redact_text(text, fail_closed=True)
    assert res.verified_clean is True
    assert res.layers_applied == ["layer2_ner", "layer1_regex"]
    assert "[TITULAR_1]" in res.redacted_text
    assert "[DIRECCION_1]" in res.redacted_text
    assert res.pii_masked_count >= 2

    slm_mask_calls = 0

    class _FakeSlm:
        model_name = "fake-tiny"

        def is_available(self) -> bool:
            return True

        def extract_invoice(self, text: str, vertical: str) -> dict[str, Any]:
            return {"tarifa": "2.0TD"}

        def mask_pii(self, text: str) -> str:
            nonlocal slm_mask_calls
            slm_mask_calls += 1
            return text

    ext = HybridInvoiceExtractor(local_slm=_FakeSlm(), semantic_maskers=[masker])
    out = ext.extract(text, vertical="luz", solo_local=True, include_redacted_text=True)
    assert slm_mask_calls == 0
    assert "layer2_ner" in out.layers_applied
    assert "layer2_slm" not in out.layers_applied


def test_presidio_placeholder_regex_preserves_tarjeta_contrato_titular() -> None:
    """Regresión: Presidio no debe sobrescribir [TITULAR_1]/[CONTRATO_1]/[TARJETA_1]."""
    from peseta_cli.ai.privacy import _EXISTING_PLACEHOLDER_RE

    for tok in ("[TITULAR_1]", "[CONTRATO_2]", "[TARJETA_1]", "[ORGANIZACION_PERSONAL_1]"):
        assert _EXISTING_PLACEHOLDER_RE.fullmatch(tok) is not None


def test_dry_run_cli_helpers_and_low_ram_llama_args(tmp_path: Path) -> None:
    """Valida --dry-run de train_pii_ner/train_slm --full-finetune y flags low-RAM."""
    from eval_slm_vs_llm import build_low_ram_llama_server_args  # type: ignore[import-not-found]
    from train_slm import build_modelfile  # type: ignore[import-not-found]

    args_mmap = build_low_ram_llama_server_args(model_path="model.gguf", no_mmap=False)
    assert "--ctx-size" in args_mmap and "1536" in args_mmap
    assert "--batch-size" in args_mmap and "256" in args_mmap
    assert "--parallel" in args_mmap and "1" in args_mmap
    assert "--cache-type-k" in args_mmap and "q8_0" in args_mmap
    assert "--load-mode" not in args_mmap

    args_nommap = build_low_ram_llama_server_args(model_path="model.gguf", no_mmap=True)
    assert "--load-mode" in args_nommap and "none" in args_nommap

    mf = build_modelfile("tiny.gguf")
    assert "PARAMETER num_ctx 1536" in mf
    assert "PARAMETER num_batch 256" in mf

    # Genera micro-splits para probar ambos --dry-run sin GPU
    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "pii_dataset_gen.py"),
            "--samples",
            "30",
            "--seed",
            "7",
            "--out",
            str(tmp_path / "ner"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    ner_dry = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "train_pii_ner.py"),
            "--train-file",
            str(tmp_path / "ner" / "pii_ner_train.jsonl"),
            "--val-file",
            str(tmp_path / "ner" / "pii_ner_val.jsonl"),
            "--test-file",
            str(tmp_path / "ner" / "test_pii_adversarial_unseen.jsonl"),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(ner_dry.stdout)["dry_run"] is True

    slm_dry = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ml" / "train_slm.py"),
            "--full-finetune",
            "--model",
            "HuggingFaceTB/SmolLM2-135M-Instruct",
            "--train-file",
            str(tmp_path / "ner" / "pii_ner_train.jsonl"),
            "--val-file",
            str(tmp_path / "ner" / "pii_ner_val.jsonl"),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    slm_plan = json.loads(slm_dry.stdout)
    assert slm_plan["dry_run"] is True
    assert slm_plan["full_finetune"] is True
    assert slm_plan["supported_preset"] is True


def test_local_onnx_pii_ner_bundle_smoke_if_present() -> None:
    """Smoke condicional cuando existe el bundle ONNX INT8 y onnxruntime en el entorno."""
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    root = REPO_ROOT / "ml" / "outputs" / "peseta-pii-ner"
    candidates = list(root.glob("*/peseta_ner_config.json")) if root.is_dir() else []
    if not candidates:
        pytest.skip("Sin bundle ONNX local en ml/outputs/peseta-pii-ner/")

    from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker

    masker = OnnxPiiMasker(model_dir=candidates[0].parent)
    assert masker.is_available() is True
    ns = SimpleNamespace(text="Estimado Jordi Puig i Soler\nC/ Mayor 12, 08008 Barcelona")
    out = masker.mask(ns.text)
    assert "Jordi" not in out or "[TITULAR" in out
