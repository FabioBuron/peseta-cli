"""Benchmark local CPU en subproceso aislado para Escudos PII (Regex / Presidio / ONNX INT8).

Mide en `test_pii_adversarial_unseen.jsonl` usando `difflib.SequenceMatcher` sobre la salida
enmascarada real (comparación 100% homogénea entre motores) más métricas directas de spans
cuando el motor expone `detect_spans()`:
- Tamaño en disco (MB), RAM pico RSS (`VmHWM` en `/proc/self/status`, MB)
- Latencia `p50_ms` / `p95_ms` por factura en CPU
- `entity_precision`, `entity_recall`, `entity_f1`, `char_coverage_recall`
- `by_label_fnr` (especialmente `TITULAR` y `DIRECCION` sin etiqueta)
- `hard_negative_fp_rate` y `pure_negative_fp_rate`
- `verbatim_leak_entity_rate` (% de entidades gold que siguen literales en el texto redactado)
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import resource
import sys
import time
from pathlib import Path
from typing import Any

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from train_pii_ner import compute_span_metrics, merge_overlapping_spans  # type: ignore[import-not-found]  # noqa: E402

_PLACEHOLDER_ONLY_RE = re.compile(r"\[[A-Z_]+(?:_\d+)?\]")


def _read_vmhwm_mb() -> float:
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        for line in status_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 2)
    # Fallback POSIX (Linux devuelve KiB en ru_maxrss)
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def _masked_spans_from_diff(raw_text: str, redacted_text: str) -> list[dict[str, Any]]:
    """Extrae los spans de `raw_text` que fueron sustituidos/eliminados en `redacted_text`."""
    if raw_text == redacted_text:
        return []
    sm = difflib.SequenceMatcher(a=raw_text, b=redacted_text, autojunk=False)
    spans: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in {"replace", "delete"} and i2 > i1:
            # Ignora cambios triviales solo de espacios
            if not raw_text[i1:i2].strip():
                continue
            label = "PII"
            repl = redacted_text[j1:j2]
            m = _PLACEHOLDER_ONLY_RE.search(repl)
            if m:
                tok = m.group(0).strip("[]")
                label = re.sub(r"_\d+$", "", tok)
            spans.append({"start": i1, "end": i2, "label": label, "score": 1.0})
    merged: list[dict[str, Any]] = merge_overlapping_spans(spans)
    return merged


def _verbatim_leak_stats(
    records: list[dict[str, Any]],
    redacted_texts: list[str],
) -> dict[str, Any]:
    gold_total = 0
    leaked_entities = 0
    leaked_by_label: dict[str, int] = {}
    docs_with_leak = 0
    pos_docs = 0

    for rec, red in zip(records, redacted_texts, strict=True):
        ents = rec.get("entities") or []
        if not ents:
            continue
        pos_docs += 1
        text = rec["text"]
        doc_leaked = False
        for ent in ents:
            gold_total += 1
            raw_val = text[ent["start"] : ent["end"]].strip()
            if len(raw_val) >= 4 and raw_val in red:
                leaked_entities += 1
                lbl = str(ent["label"])
                leaked_by_label[lbl] = leaked_by_label.get(lbl, 0) + 1
                doc_leaked = True
        if doc_leaked:
            docs_with_leak += 1

    return {
        "verbatim_leak_entities": leaked_entities,
        "verbatim_leak_entity_rate": round(leaked_entities / max(1, gold_total), 4),
        "verbatim_leak_docs": docs_with_leak,
        "verbatim_leak_doc_rate": round(docs_with_leak / max(1, pos_docs), 4),
        "verbatim_leaks_by_label": leaked_by_label,
    }


def _dir_size_mb(path: Path | None) -> float:
    if path is None or not path.exists():
        return 0.0
    if path.is_file():
        return round(path.stat().st_size / (1024 * 1024), 2)
    cfg_path = path / "peseta_ner_config.json"
    model_file = "model_int8.onnx"
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        model_file = str(cfg.get("model_file", model_file))
    total = 0
    for name in (model_file, "tokenizer.json", "peseta_ner_config.json"):
        cand = path / name
        if cand.is_file():
            total += cand.stat().st_size
    if total == 0:
        total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 2)


def run_eval(args: argparse.Namespace) -> dict[str, Any]:
    from peseta_core.privacy.shield import PiiShield

    rows = [
        json.loads(line)
        for line in args.dataset.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit > 0:
        rows = rows[: args.limit]

    engine: str = args.engine
    disk_mb = 0.0
    latencies_ms: list[float] = []
    pred_spans_all: list[list[dict[str, Any]]] = []
    redacted_texts_all: list[str] = []

    if engine == "regex":
        shield = PiiShield()
        for rec in rows:
            t0 = time.perf_counter()
            red = shield.redact_text(rec["text"], fail_closed=False).redacted_text
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            redacted_texts_all.append(red)
            pred_spans_all.append(_masked_spans_from_diff(rec["text"], red))

    elif engine == "presidio":
        from peseta_cli.ai.hybrid_extractor import NerSemanticMaskerAdapter
        from peseta_cli.ai.privacy import PresidioSpacyNerRedactor

        ner = PresidioSpacyNerRedactor(model_name=args.spacy_model)
        adapter = NerSemanticMaskerAdapter(ner)
        if not adapter.is_available():
            raise RuntimeError(f"Presidio/spaCy no disponible: {ner.unavailable_reason()}")
        shield = PiiShield(semantic_maskers=[adapter])
        for rec in rows:
            t0 = time.perf_counter()
            red = shield.redact_text(rec["text"], fail_closed=False).redacted_text
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            redacted_texts_all.append(red)
            pred_spans_all.append(_masked_spans_from_diff(rec["text"], red))

    elif engine in {"onnx", "regex+onnx"}:
        from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker

        if args.model_dir is None:
            raise ValueError(f"--model-dir es obligatorio para --engine {engine}")
        disk_mb = _dir_size_mb(args.model_dir)
        masker = OnnxPiiMasker(
            model_dir=args.model_dir,
            entity_threshold=args.threshold,
            intra_op_threads=args.threads,
        )
        if not masker.is_available():
            raise RuntimeError(f"OnnxPiiMasker no disponible: {masker.unavailable_reason}")

        if engine == "onnx":
            # Warmup de 1 doc (una sola pasada detect_spans sin doble inferencia)
            _ = masker.detect_spans(rows[0]["text"])
            for rec in rows:
                txt = rec["text"]
                t0 = time.perf_counter()
                spans = masker.detect_spans(txt)
                # Construye texto enmascarado a partir de los mismos spans (sin re-inferir)
                chunks: list[str] = []
                cursor = 0
                for sp in sorted(spans, key=lambda s: int(s["start"])):
                    st, en = int(sp["start"]), int(sp["end"])
                    if st < cursor or en <= st:
                        continue
                    chunks.append(txt[cursor:st])
                    chunks.append(f"[{sp['label']}]")
                    cursor = en
                chunks.append(txt[cursor:])
                red = "".join(chunks)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                pred_spans_all.append(spans)
                redacted_texts_all.append(red)
        else:
            shield = PiiShield(semantic_maskers=[masker])
            _ = shield.redact_text(rows[0]["text"], fail_closed=False)
            for rec in rows:
                t0 = time.perf_counter()
                red = shield.redact_text(rec["text"], fail_closed=False).redacted_text
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                redacted_texts_all.append(red)
                pred_spans_all.append(_masked_spans_from_diff(rec["text"], red))
    else:
        raise ValueError(f"Motor inválido: {engine}")

    metrics = compute_span_metrics(rows, pred_spans_all)
    leaks = _verbatim_leak_stats(rows, redacted_texts_all)
    return {
        "label": args.label or engine,
        "engine": engine,
        "model_dir": str(args.model_dir) if args.model_dir else None,
        "disk_mb": disk_mb,
        "vmhwm_mb": _read_vmhwm_mb(),
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
        "mean_ms": round(sum(latencies_ms) / max(1, len(latencies_ms)), 2),
        **metrics,
        **leaks,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Benchmark CPU aislado para escudos PII.")
    parser.add_argument(
        "--engine", required=True, choices=["regex", "presidio", "onnx", "regex+onnx"]
    )
    parser.add_argument(
        "--dataset", type=Path, default=Path("ml/data/test_pii_adversarial_unseen.jsonl")
    )
    parser.add_argument("--model-dir", type=Path, default=None)
    parser.add_argument("--spacy-model", default="es_core_news_sm")
    parser.add_argument("--label", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--threshold", type=float, default=None)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)
    res = run_eval(args)
    rendered = json.dumps(res, ensure_ascii=False, indent=2)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
