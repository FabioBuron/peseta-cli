"""Evaluador batched en GPU (Colab) para modelos base zero-shot y adaptadores LoRA."""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from peseta_core.privacy import contains_pii, find_shield_residuals

_CANONICAL_PLACEHOLDERS_RE = re.compile(
    r"\[(CUPS|DNI_NIE|DNI|CIF|IBAN|TARJETA|TITULAR|PERSONA|DIRECCION|TELEFONO|EMAIL|CONTRATO)(?:_\d+)?\]"
)


def _extract_canonical_tokens(text: str) -> Counter[str]:
    norm_map = {"DNI_NIE": "DNI", "PERSONA": "TITULAR"}
    return Counter(norm_map.get(tok, tok) for tok in _CANONICAL_PLACEHOLDERS_RE.findall(text))


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    # Si hay texto alrededor, intenta aislar el primer objeto JSON balanceado
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    return text


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def score_extract_row(pred: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    """Puntúa una fila `extract_invoice` devolviendo aciertos, alucinaciones y F1 missing."""
    expected_missing = set(expected.get("missing_fields") or ())
    pred_missing_raw = pred.get("missing_fields")
    pred_missing = (
        {str(x) for x in pred_missing_raw} if isinstance(pred_missing_raw, list) else set()
    )

    hits = 0
    total = 0
    halluc = 0
    absent_total = 0
    wrong_fields: list[str] = []

    for key, exp_val in expected.items():
        if key == "missing_fields" or isinstance(exp_val, (dict, list)):
            continue
        total += 1
        pred_val = pred.get(key)
        is_absent = key in expected_missing or exp_val is None
        if is_absent:
            absent_total += 1
            if pred_val is not None:
                halluc += 1
                wrong_fields.append(f"{key}:hallucinated")
            else:
                hits += 1
        elif isinstance(exp_val, bool):
            if pred_val is exp_val:
                hits += 1
            else:
                wrong_fields.append(f"{key}:bool")
        elif isinstance(exp_val, (int, float)):
            if (
                isinstance(pred_val, (int, float))
                and not isinstance(pred_val, bool)
                and abs(float(pred_val) - float(exp_val)) <= 0.01
            ):
                hits += 1
            else:
                wrong_fields.append(f"{key}:num")
        elif isinstance(pred_val, str) and isinstance(exp_val, str):
            if pred_val.strip().lower() == exp_val.strip().lower():
                hits += 1
            else:
                wrong_fields.append(f"{key}:str")
        else:
            wrong_fields.append(f"{key}:type")

    # Micro TP/FP/FN sobre missing_fields (incluye también cualquier campo devuelto como null)
    pred_null_fields = {k for k in expected if k != "missing_fields" and pred.get(k) is None}
    pred_missing_eff = pred_missing | pred_null_fields
    tp = len(expected_missing & pred_missing_eff)
    fp = len(pred_missing_eff - expected_missing)
    fn = len(expected_missing - pred_missing_eff)
    exact_all_fields = hits == total and not wrong_fields
    return {
        "hits": hits,
        "total": total,
        "halluc": halluc,
        "absent_total": absent_total,
        "missing_tp": tp,
        "missing_fp": fp,
        "missing_fn": fn,
        "wrong_fields": wrong_fields,
        "local_complete": exact_all_fields,
    }


def score_mask_row(predicted_text: str, expected_text: str) -> dict[str, Any]:
    """Evalúa tarea `mask_pii`: 0 residuos PII + cobertura de placeholders canónicos."""
    has_leak = bool(contains_pii(predicted_text) or find_shield_residuals(predicted_text))
    exp_cnt = _extract_canonical_tokens(expected_text)
    pred_cnt = _extract_canonical_tokens(predicted_text)
    expected_total = sum(exp_cnt.values())
    matched = sum(min(pred_cnt[k], v) for k, v in exp_cnt.items())
    placeholder_recall = (matched / expected_total) if expected_total else 1.0
    clean_and_recalled = (not has_leak) and placeholder_recall >= 0.90
    return {
        "has_leak": has_leak,
        "placeholder_recall": placeholder_recall,
        "clean_and_recalled": clean_and_recalled,
        "missing_tokens": list((exp_cnt - pred_cnt).elements()),
    }


def evaluate_predictions(
    *,
    label: str,
    rows: list[dict[str, Any]],
    outputs: list[str],
    latencies_ms: list[float],
    save_errors_path: Path | None = None,
) -> dict[str, Any]:
    """Agrega métricas globales, por vertical, missing_fields F1 y mask_pii_recall."""
    ext_total = 0
    json_ok = 0
    pii_leaks = 0
    hits = 0
    field_total = 0
    halluc = 0
    absent_total = 0
    m_tp = m_fp = m_fn = 0
    local_resolved = 0

    by_vertical: dict[str, dict[str, int]] = defaultdict(lambda: {"hits": 0, "total": 0})
    mask_total = 0
    mask_clean_ok = 0
    mask_ph_recall_sum = 0.0
    error_records: list[dict[str, Any]] = []
    field_error_counts: Counter[str] = Counter()

    for rec, raw_out in zip(rows, outputs, strict=True):
        task = rec.get("task", "extract_invoice")
        vertical = str(rec.get("vertical", "unknown"))
        if task == "mask_pii":
            mask_total += 1
            exp_text = rec["messages"][2]["content"]
            mres = score_mask_row(raw_out, exp_text)
            if mres["has_leak"]:
                pii_leaks += 1
            if mres["clean_and_recalled"]:
                mask_clean_ok += 1
            mask_ph_recall_sum += mres["placeholder_recall"]
            if not mres["clean_and_recalled"] and save_errors_path is not None:
                error_records.append(
                    {
                        "id": rec["id"],
                        "task": "mask_pii",
                        "vertical": vertical,
                        "layout_id": rec.get("layout_id"),
                        "has_leak": mres["has_leak"],
                        "placeholder_recall": round(mres["placeholder_recall"], 3),
                        "missing_tokens": mres["missing_tokens"],
                    }
                )
            continue

        ext_total += 1
        expected = rec.get("expected_json") or {}
        if contains_pii(raw_out) or find_shield_residuals(raw_out):
            pii_leaks += 1

        try:
            parsed = json.loads(_strip_fences(raw_out))
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
            json_ok += 1
        except (json.JSONDecodeError, ValueError):
            field_error_counts[f"{vertical}:INVALID_JSON"] += 1
            # Penaliza todos los campos esperados
            exp_fields = sum(
                1
                for k, v in expected.items()
                if k != "missing_fields" and not isinstance(v, (dict, list))
            )
            field_total += exp_fields
            by_vertical[vertical]["total"] += exp_fields
            if save_errors_path is not None:
                error_records.append(
                    {
                        "id": rec["id"],
                        "task": "extract_invoice",
                        "vertical": vertical,
                        "layout_id": rec.get("layout_id"),
                        "error_type": "INVALID_JSON",
                    }
                )
            continue

        sres = score_extract_row(parsed, expected)
        hits += sres["hits"]
        field_total += sres["total"]
        halluc += sres["halluc"]
        absent_total += sres["absent_total"]
        m_tp += sres["missing_tp"]
        m_fp += sres["missing_fp"]
        m_fn += sres["missing_fn"]
        by_vertical[vertical]["hits"] += sres["hits"]
        by_vertical[vertical]["total"] += sres["total"]
        if sres["local_complete"]:
            local_resolved += 1
        for wf in sres["wrong_fields"]:
            field_error_counts[f"{vertical}:{wf}"] += 1
        if sres["wrong_fields"] and save_errors_path is not None:
            error_records.append(
                {
                    "id": rec["id"],
                    "task": "extract_invoice",
                    "vertical": vertical,
                    "layout_id": rec.get("layout_id"),
                    "is_negative": rec.get("is_negative", False),
                    "wrong_fields": sres["wrong_fields"],
                }
            )

    missing_f1 = (2 * m_tp) / (2 * m_tp + m_fp + m_fn) if (2 * m_tp + m_fp + m_fn) else 1.0
    total_rows = len(rows)
    summary: dict[str, Any] = {
        "label": label,
        "total_rows": total_rows,
        "extract_samples": ext_total,
        "mask_samples": mask_total,
        "json_valid_rate": round(json_ok / ext_total, 4) if ext_total else 0.0,
        "field_exact_match": round(hits / field_total, 4) if field_total else 0.0,
        "by_vertical": {
            v: round(d["hits"] / d["total"], 4) if d["total"] else 0.0
            for v, d in sorted(by_vertical.items())
        },
        "missing_fields_f1": round(missing_f1, 4),
        "hallucination_rate": round(halluc / absent_total, 4) if absent_total else 0.0,
        "mask_pii_recall": round(mask_clean_ok / mask_total, 4) if mask_total else 0.0,
        "mask_placeholder_recall": (
            round(mask_ph_recall_sum / mask_total, 4) if mask_total else 0.0
        ),
        "pii_leak_rate": round(pii_leaks / total_rows, 4) if total_rows else 0.0,
        "local_resolution_rate": round(local_resolved / ext_total, 4) if ext_total else 0.0,
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
    }

    if save_errors_path is not None:
        save_errors_path.parent.mkdir(parents=True, exist_ok=True)
        save_errors_path.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "top_error_counts": field_error_counts.most_common(40),
                    "error_count": len(error_records),
                    "errors": error_records,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return summary


def run_hf_batched_eval(
    *,
    label: str,
    model_path: str,
    split_path: Path,
    adapter_path: str | None,
    batch_size: int,
    max_new_tokens: int,
    out_json: Path,
    save_errors: Path | None,
    extract_only: bool = False,
) -> dict[str, Any]:
    """Ejecuta inferencia batched en GPU (transformers/unsloth) y guarda métricas JSON."""
    if save_errors is not None and "test_unseen" in split_path.name.lower():
        raise ValueError(
            "Regla anti-fuga: no se permite guardar detalle de errores sobre test_unseen_layouts."
        )

    import torch  # type: ignore[import-not-found]
    from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

    rows = [
        json.loads(line)
        for line in split_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if extract_only:
        rows = [r for r in rows if r.get("task", "extract_invoice") == "extract_invoice"]
    tokenizer = AutoTokenizer.from_pretrained(adapter_path or model_path)
    tokenizer.padding_side = "left"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    dtype = (
        torch.bfloat16
        if (torch.cuda.is_bf16_supported() and torch.cuda.get_device_capability()[0] >= 8)
        else torch.float16
    )
    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        torch_dtype=dtype,
        device_map="auto",
    )
    if adapter_path:
        from peft import PeftModel  # type: ignore[import-not-found]

        model = PeftModel.from_pretrained(model, adapter_path)
    model.eval()

    prompts = [
        tokenizer.apply_chat_template(
            rec["messages"][:2],
            tokenize=False,
            add_generation_prompt=True,
        )
        for rec in rows
    ]
    # Ordenar por longitud acelera mucho el padding en batch
    indexed = sorted(enumerate(prompts), key=lambda pair: len(pair[1]))
    outputs: list[str] = [""] * len(rows)
    latencies: list[float] = [0.0] * len(rows)

    for start in range(0, len(indexed), batch_size):
        chunk = indexed[start : start + batch_size]
        idxs = [c[0] for c in chunk]
        texts = [c[1] for c in chunk]
        # Ajusta max_new_tokens si el batch contiene mask_pii (respuestas más largas)
        has_mask = any(rows[i].get("task") == "mask_pii" for i in idxs)
        gen_limit = max(max_new_tokens, 512) if has_mask else max_new_tokens

        inputs = tokenizer(
            texts, return_tensors="pt", padding=True, truncation=True, max_length=1536
        )
        inputs = {k: v.to(model.device) for k, v in inputs.items()}
        in_len = inputs["input_ids"].shape[1]

        t0 = time.perf_counter()
        with torch.no_grad():
            gen = model.generate(
                **inputs,
                max_new_tokens=gen_limit,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
                eos_token_id=tokenizer.eos_token_id,
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        per_item_ms = elapsed_ms / len(chunk)

        for row_pos, orig_idx in enumerate(idxs):
            decoded = tokenizer.decode(gen[row_pos][in_len:], skip_special_tokens=True).strip()
            outputs[orig_idx] = decoded
            latencies[orig_idx] = round(per_item_ms, 2)

    summary = evaluate_predictions(
        label=label,
        rows=rows,
        outputs=outputs,
        latencies_ms=latencies,
        save_errors_path=save_errors,
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluación batched GPU para peseta-extract.")
    parser.add_argument("--label", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--adapter", default=None)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--max-new-tokens", type=int, default=320)
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--save-errors", type=Path, default=None)
    parser.add_argument(
        "--extract-only",
        action="store_true",
        help="Evalúa solo filas extract_invoice (para extractores puros 135M-360M).",
    )
    args = parser.parse_args(argv)
    summary = run_hf_batched_eval(
        label=args.label,
        model_path=args.model,
        split_path=args.split,
        adapter_path=args.adapter,
        batch_size=args.batch_size,
        max_new_tokens=args.max_new_tokens,
        out_json=args.out_json,
        save_errors=args.save_errors,
        extract_only=args.extract_only,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
