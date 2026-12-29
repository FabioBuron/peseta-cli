"""Entrenamiento reproducible de Encoder NER español (`peseta-pii-ner`) + exportación ONNX INT8.

Todas las dependencias pesadas (`torch`, `transformers`, `onnx`, `onnxruntime`, `datasets`)
se importan de forma lazy dentro de `run_training()` para que `--help` y `--dry-run`
funcionen en CPU sin instalar paquetes de ML.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

# Permite importar `pii_dataset_gen` tanto como script (`python ml/train_pii_ner.py`) como módulo
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from pii_dataset_gen import (  # type: ignore[import-not-found]  # noqa: E402
    BIO_LABELS,
    ENTITY_LABELS,
    ID2LABEL,
    LABEL2ID,
)

SUPPORTED_NER_MODELS: tuple[str, ...] = (
    "dccuchile/albert-tiny-spanish",
    "microsoft/Multilingual-MiniLM-L12-H384",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "dccuchile/bert-base-spanish-wwm-cased",
    "jhu-clsp/mmBERT-small",
)


def _count_rows(path: Path) -> int:
    if not path.is_file():
        raise FileNotFoundError(f"Dataset no encontrado: {path}")
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def build_class_weights(
    *,
    b_priority_weight: float = 4.0,
    b_weight: float = 3.5,
    i_weight: float = 2.5,
) -> list[float]:
    """Pesos CrossEntropy orientados a maximizar recall PII (especialmente titular/dirección)."""
    weights: list[float] = []
    priority = {"TITULAR", "DIRECCION"}
    for lbl in BIO_LABELS:
        if lbl == "O":
            weights.append(1.0)
        elif lbl.startswith("B-"):
            ent = lbl[2:]
            weights.append(b_priority_weight if ent in priority else b_weight)
        else:
            weights.append(i_weight)
    return weights


def decode_bio_token_spans(
    *,
    text: str,
    offsets: list[tuple[int, int]],
    pred_ids: list[int],
    pred_scores: list[float],
    entity_threshold: float = 0.0,
) -> list[dict[str, Any]]:
    """Decodifica secuencia BIO con offsets de caracteres a spans [{start, end, label, score}]."""
    spans: list[dict[str, Any]] = []
    cur_label: str | None = None
    cur_start = -1
    cur_end = -1
    cur_scores: list[float] = []

    def _flush() -> None:
        nonlocal cur_label, cur_start, cur_end, cur_scores
        if cur_label is not None and cur_end > cur_start:
            st, en = cur_start, cur_end
            while st < en and text[st].isspace():
                st += 1
            while en > st and text[en - 1].isspace():
                en -= 1
            if en > st:
                avg_score = sum(cur_scores) / len(cur_scores)
                if avg_score >= entity_threshold:
                    spans.append(
                        {
                            "start": st,
                            "end": en,
                            "label": cur_label,
                            "score": round(avg_score, 4),
                        }
                    )
        cur_label = None
        cur_start = -1
        cur_end = -1
        cur_scores = []

    for (raw_st, raw_en), lid, score in zip(offsets, pred_ids, pred_scores, strict=False):
        if raw_en <= raw_st:
            continue
        lbl = ID2LABEL.get(int(lid), "O")
        if lbl == "O":
            _flush()
            continue
        prefix, ent_type = lbl.split("-", 1)
        if prefix == "B" or cur_label != ent_type:
            _flush()
            cur_label = ent_type
            cur_start = raw_st
            cur_end = raw_en
            cur_scores = [float(score)]
        else:
            cur_end = max(cur_end, raw_en)
            cur_scores.append(float(score))
    _flush()
    return spans


def merge_overlapping_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fusiona spans solapados de ventanas deslizantes (misma etiqueta o mayor score)."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s["start"], s["end"], -float(s.get("score", 0.0))))
    merged: list[dict[str, Any]] = [dict(ordered[0])]
    for sp in ordered[1:]:
        prev = merged[-1]
        if sp["start"] <= prev["end"] and sp["label"] == prev["label"]:
            prev["end"] = max(prev["end"], sp["end"])
            prev["score"] = max(float(prev.get("score", 0.0)), float(sp.get("score", 0.0)))
        elif sp["start"] < prev["end"]:
            # Solapamiento entre etiquetas distintas: conserva mayor score o extiende si cubre más
            if float(sp.get("score", 0.0)) > float(prev.get("score", 0.0)):
                prev["label"] = sp["label"]
                prev["score"] = sp["score"]
            prev["end"] = max(prev["end"], sp["end"])
        else:
            merged.append(dict(sp))
    return merged


def _overlap_len(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def compute_span_metrics(
    records: list[dict[str, Any]],
    predictions: list[list[dict[str, Any]]],
    *,
    overlap_threshold: float = 0.5,
) -> dict[str, Any]:
    """Calcula recall/precisión/F1 estricto y relajado, FNR por clase y FP en negativos duros."""
    strict_tp = 0
    relaxed_tp = 0
    total_gold = 0
    total_pred = 0
    gold_by_label: dict[str, int] = defaultdict(int)
    hit_relaxed_by_label: dict[str, int] = defaultdict(int)
    hit_any_char_by_label: dict[str, int] = defaultdict(int)
    gold_covered_chars = 0
    gold_total_chars = 0
    hard_neg_total = 0
    hard_neg_fp = 0
    pure_neg_docs = 0
    pure_neg_fp_docs = 0

    for rec, pred_spans in zip(records, predictions, strict=True):
        gold_spans = rec.get("entities") or []
        hard_negs = rec.get("hard_negatives") or []
        text = rec.get("text") or ""

        if not gold_spans:
            pure_neg_docs += 1
            if pred_spans:
                pure_neg_fp_docs += 1

        total_gold += len(gold_spans)
        total_pred += len(pred_spans)

        gold_strict_set = {(g["start"], g["end"], g["label"]) for g in gold_spans}
        pred_strict_set = {(p["start"], p["end"], p["label"]) for p in pred_spans}
        strict_tp += len(gold_strict_set & pred_strict_set)

        for g in gold_spans:
            gs, ge, gl = int(g["start"]), int(g["end"]), str(g["label"])
            gold_by_label[gl] += 1
            g_len = max(1, ge - gs)
            covered_chars: set[int] = set()
            matched_rel = False
            for p in pred_spans:
                ps, pe = int(p["start"]), int(p["end"])
                ov = _overlap_len(gs, ge, ps, pe)
                if ov > 0:
                    for ch_idx in range(max(gs, ps), min(ge, pe)):
                        if ch_idx < len(text) and not text[ch_idx].isspace():
                            covered_chars.add(ch_idx)
                    if ov / g_len >= overlap_threshold:
                        matched_rel = True
            non_ws_len = sum(1 for c in text[gs:ge] if not c.isspace()) or g_len
            gold_total_chars += non_ws_len
            gold_covered_chars += min(non_ws_len, len(covered_chars))
            if matched_rel:
                relaxed_tp += 1
                hit_relaxed_by_label[gl] += 1
            if len(covered_chars) / non_ws_len >= 0.85:
                hit_any_char_by_label[gl] += 1

        for hn in hard_negs:
            hard_neg_total += 1
            hs, he = int(hn["start"]), int(hn["end"])
            if any(_overlap_len(hs, he, int(p["start"]), int(p["end"])) > 0 for p in pred_spans):
                hard_neg_fp += 1

    strict_prec = strict_tp / total_pred if total_pred else 1.0
    strict_rec = strict_tp / total_gold if total_gold else 1.0
    strict_f1 = (
        (2 * strict_prec * strict_rec / (strict_prec + strict_rec))
        if (strict_prec + strict_rec)
        else 0.0
    )
    rel_prec = relaxed_tp / total_pred if total_pred else 1.0
    rel_rec = relaxed_tp / total_gold if total_gold else 1.0
    rel_f1 = (2 * rel_prec * rel_rec / (rel_prec + rel_rec)) if (rel_prec + rel_rec) else 0.0

    by_label_fnr: dict[str, float] = {}
    by_label_privacy_fnr: dict[str, float] = {}
    for lbl in ENTITY_LABELS:
        cnt = gold_by_label.get(lbl, 0)
        if cnt:
            by_label_fnr[lbl] = round(1.0 - (hit_relaxed_by_label[lbl] / cnt), 4)
            by_label_privacy_fnr[lbl] = round(1.0 - (hit_any_char_by_label[lbl] / cnt), 4)

    return {
        "docs": len(records),
        "gold_entities": total_gold,
        "pred_entities": total_pred,
        "entity_precision": round(rel_prec, 4),
        "entity_recall": round(rel_rec, 4),
        "entity_f1": round(rel_f1, 4),
        "strict_precision": round(strict_prec, 4),
        "strict_recall": round(strict_rec, 4),
        "strict_f1": round(strict_f1, 4),
        "char_coverage_recall": round(gold_covered_chars / max(1, gold_total_chars), 4),
        "by_label_fnr": by_label_fnr,
        "by_label_privacy_fnr": by_label_privacy_fnr,
        "hard_negatives": hard_neg_total,
        "hard_negative_fp_count": hard_neg_fp,
        "hard_negative_fp_rate": round(hard_neg_fp / max(1, hard_neg_total), 4),
        "pure_negative_docs": pure_neg_docs,
        "pure_negative_fp_docs": pure_neg_fp_docs,
        "pure_negative_fp_rate": round(pure_neg_fp_docs / max(1, pure_neg_docs), 4),
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_training(args: argparse.Namespace) -> dict[str, Any]:
    """Entrena el encoder NER BIO en GPU, evalúa FP32/ONNX FP32/INT8 y guarda bundle."""
    train_path: Path = args.train_file
    val_path: Path = args.val_file
    test_path: Path = args.test_file
    out_dir: Path = args.output_dir

    class_weights = build_class_weights(
        b_priority_weight=args.b_priority_weight,
        b_weight=args.b_weight,
        i_weight=args.i_weight,
    )
    plan: dict[str, Any] = {
        "model": args.model,
        "supported_preset": args.model in SUPPORTED_NER_MODELS,
        "train_file": str(train_path),
        "val_file": str(val_path),
        "test_file": str(test_path),
        "output_dir": str(out_dir),
        "split_counts": {
            "train": _count_rows(train_path),
            "val": _count_rows(val_path),
            "test_pii_adversarial_unseen": _count_rows(test_path) if test_path.is_file() else 0,
        },
        "num_labels": len(BIO_LABELS),
        "max_length": args.max_length,
        "stride": args.stride,
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "grad_accum": args.grad_accum,
        "learning_rate": args.lr,
        "b_priority_weight": args.b_priority_weight,
        "b_weight": args.b_weight,
        "i_weight": args.i_weight,
        "seed": args.seed,
        "dry_run": bool(args.dry_run),
    }
    if args.dry_run:
        return plan

    import numpy as np  # type: ignore[import-not-found]
    import onnxruntime as ort  # type: ignore[import-not-found]
    import torch  # type: ignore[import-not-found]
    import torch.nn as nn  # type: ignore[import-not-found]
    from datasets import Dataset  # type: ignore[import-not-found]
    from onnxruntime.quantization import QuantType, quantize_dynamic  # type: ignore[import-not-found]
    from transformers import (  # type: ignore[import-not-found]
        AutoConfig,
        AutoModelForTokenClassification,
        AutoTokenizer,
        DataCollatorForTokenClassification,
        Trainer,
        TrainingArguments,
        set_seed,
    )

    set_seed(args.seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    use_bf16 = bool(
        torch.cuda.is_available()
        and torch.cuda.is_bf16_supported()
        and torch.cuda.get_device_capability()[0] >= 8
    )
    use_fp16 = bool(torch.cuda.is_available() and not use_bf16)

    def _load_jsonl(path: Path) -> list[dict[str, Any]]:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    train_rows = _load_jsonl(train_path)
    val_rows = _load_jsonl(val_path)
    test_rows = _load_jsonl(test_path)

    try:
        tokenizer = AutoTokenizer.from_pretrained(args.model, use_fast=True)
    except TypeError:
        # Algunos modelos antiguos (ej. albert-tiny-spanish BPE) fallan en transformers 5.x
        from huggingface_hub import hf_hub_download  # type: ignore[import-not-found]
        from transformers import PreTrainedTokenizerFast

        tok_file = hf_hub_download(repo_id=args.model, filename="tokenizer.json")
        tokenizer = PreTrainedTokenizerFast(tokenizer_file=tok_file)
        if tokenizer.pad_token is None:
            for cand_pad in ("<pad>", "[PAD]", tokenizer.eos_token, "<unk>", "[UNK]"):
                if cand_pad and cand_pad in tokenizer.get_vocab():
                    tokenizer.pad_token = cand_pad
                    break
    if not getattr(tokenizer, "is_fast", False):
        raise RuntimeError(f"El tokenizador de {args.model} no es fast (requiere offsets exactos).")

    def _align_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        features: list[dict[str, Any]] = []
        for rec in rows:
            text = rec["text"]
            ents = rec.get("entities") or []
            enc = tokenizer(
                text,
                truncation=True,
                max_length=args.max_length,
                stride=args.stride,
                return_overflowing_tokens=True,
                return_offsets_mapping=True,
            )
            for win_idx in range(len(enc["input_ids"])):
                offsets = enc["offset_mapping"][win_idx]
                seq_ids = enc.sequence_ids(win_idx)
                labels: list[int] = []
                prev_ent_idx = -1
                for tok_idx, (raw_st, raw_en) in enumerate(offsets):
                    if seq_ids[tok_idx] is None or raw_en <= raw_st:
                        labels.append(-100)
                        prev_ent_idx = -1
                        continue
                    st, en = int(raw_st), int(raw_en)
                    while st < en and text[st].isspace():
                        st += 1
                    while en > st and text[en - 1].isspace():
                        en -= 1
                    if en <= st:
                        labels.append(-100)
                        prev_ent_idx = -1
                        continue
                    best_idx = -1
                    best_ov = 0
                    for e_idx, ent in enumerate(ents):
                        ov = _overlap_len(st, en, int(ent["start"]), int(ent["end"]))
                        if ov > best_ov:
                            best_ov = ov
                            best_idx = e_idx
                    if best_idx < 0:
                        labels.append(LABEL2ID["O"])
                        prev_ent_idx = -1
                    else:
                        ent_lbl = ents[best_idx]["label"]
                        prefix = "I" if best_idx == prev_ent_idx else "B"
                        labels.append(LABEL2ID[f"{prefix}-{ent_lbl}"])
                        prev_ent_idx = best_idx
                item: dict[str, Any] = {
                    "input_ids": enc["input_ids"][win_idx],
                    "attention_mask": enc["attention_mask"][win_idx],
                    "labels": labels,
                }
                if "token_type_ids" in enc:
                    item["token_type_ids"] = enc["token_type_ids"][win_idx]
                features.append(item)
        return features

    t0 = time.perf_counter()
    train_ds = Dataset.from_list(_align_rows(train_rows))
    val_ds = Dataset.from_list(_align_rows(val_rows))

    cfg = AutoConfig.from_pretrained(
        args.model,
        num_labels=len(BIO_LABELS),
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )
    model = AutoModelForTokenClassification.from_pretrained(
        args.model,
        config=cfg,
        ignore_mismatched_sizes=True,
    )
    # Desactiva compilación/referencia innecesaria en exportación ONNX
    if hasattr(cfg, "reference_compile"):
        cfg.reference_compile = False
        model.config.reference_compile = False

    weight_tensor = torch.tensor(class_weights, dtype=torch.float32)

    class _WeightedNerTrainer(Trainer):  # type: ignore[misc]
        def compute_loss(
            self,
            mdl: Any,
            inputs: dict[str, Any],
            return_outputs: bool = False,
            num_items_in_batch: Any = None,
        ) -> Any:
            labels = inputs.pop("labels")
            outputs = mdl(**inputs)
            logits = outputs.logits
            w = weight_tensor.to(device=logits.device, dtype=logits.dtype)
            loss_fn = nn.CrossEntropyLoss(weight=w, ignore_index=-100)
            loss = loss_fn(logits.view(-1, logits.size(-1)), labels.view(-1))
            return (loss, outputs) if return_outputs else loss

    def _compute_eval_metrics(eval_pred: Any) -> dict[str, float]:
        logits, labels = eval_pred
        preds = np.argmax(logits, axis=-1)
        tp = fp = fn = 0
        for p_row, l_row in zip(preds, labels, strict=False):
            for p_id, l_id in zip(p_row, l_row, strict=False):
                if l_id == -100:
                    continue
                if l_id != 0 and p_id != 0:
                    tp += 1
                elif l_id == 0 and p_id != 0:
                    fp += 1
                elif l_id != 0 and p_id == 0:
                    fn += 1
        prec = tp / max(1, tp + fp)
        rec = tp / max(1, tp + fn)
        f1 = (2 * prec * rec / max(1e-9, prec + rec)) if (prec + rec) else 0.0
        # Prioriza recall alto con F1 como desempate
        score = 0.65 * rec + 0.35 * f1
        return {
            "tok_pii_recall": round(rec, 5),
            "tok_pii_precision": round(prec, 5),
            "tok_pii_f1": round(f1, 5),
            "selection_score": round(score, 5),
        }

    train_args = TrainingArguments(
        output_dir=str(out_dir / "checkpoints"),
        per_device_train_batch_size=args.batch_size,
        per_device_eval_batch_size=max(args.batch_size * 2, 16),
        gradient_accumulation_steps=args.grad_accum,
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=60,
        weight_decay=0.01,
        bf16=use_bf16,
        fp16=use_fp16,
        eval_strategy="epoch",
        save_strategy="epoch",
        save_total_limit=2,
        load_best_model_at_end=True,
        metric_for_best_model="selection_score",
        greater_is_better=True,
        logging_steps=100,
        report_to="none",
        seed=args.seed,
        dataloader_num_workers=2,
    )
    trainer = _WeightedNerTrainer(
        model=model,
        args=train_args,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        processing_class=tokenizer,
        data_collator=DataCollatorForTokenClassification(tokenizer),
        compute_metrics=_compute_eval_metrics,
    )
    train_out = trainer.train()
    train_seconds = round(time.perf_counter() - t0, 2)

    # Guarda checkpoint PyTorch y tokenizer.json ligero
    pt_dir = out_dir / "pt_best"
    model.save_pretrained(str(pt_dir))
    tokenizer.save_pretrained(str(pt_dir))

    bundle_dir = out_dir / "onnx_bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    tok_json_path = bundle_dir / "tokenizer.json"
    tokenizer.backend_tokenizer.save(str(tok_json_path))

    # Determina inputs reales aceptados por el forward del modelo
    fwd_params = set(inspect.signature(model.forward).parameters)
    sample_enc = tokenizer("Factura demo ES1234", return_tensors="pt")
    input_names = [
        name
        for name in ("input_ids", "attention_mask", "token_type_ids")
        if name in sample_enc and name in fwd_params
    ]

    def _predict_torch(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        model.eval()
        device = next(model.parameters()).device
        all_preds: list[list[dict[str, Any]]] = []
        with torch.no_grad():
            for rec in rows:
                text = rec["text"]
                enc = tokenizer(
                    text,
                    truncation=True,
                    max_length=args.max_length,
                    stride=args.stride,
                    return_overflowing_tokens=True,
                    return_offsets_mapping=True,
                )
                doc_spans: list[dict[str, Any]] = []
                for win_idx in range(len(enc["input_ids"])):
                    feed = {
                        k: torch.tensor([enc[k][win_idx]], dtype=torch.long, device=device)
                        for k in input_names
                    }
                    logits = model(**feed).logits[0]
                    probs = torch.softmax(logits.float(), dim=-1)
                    scores, pred_ids = torch.max(probs, dim=-1)
                    offsets = [(int(a), int(b)) for a, b in enc["offset_mapping"][win_idx]]
                    seq_ids = enc.sequence_ids(win_idx)
                    masked_offsets = [
                        off if seq_ids[i] is not None else (0, 0) for i, off in enumerate(offsets)
                    ]
                    doc_spans.extend(
                        decode_bio_token_spans(
                            text=text,
                            offsets=masked_offsets,
                            pred_ids=pred_ids.cpu().tolist(),
                            pred_scores=scores.cpu().tolist(),
                        )
                    )
                all_preds.append(merge_overlapping_spans(doc_spans))
        return all_preds

    torch_val_metrics = compute_span_metrics(val_rows, _predict_torch(val_rows))
    torch_test_metrics = compute_span_metrics(test_rows, _predict_torch(test_rows))

    # Exporta ONNX FP32 en CPU
    model_cpu = model.to("cpu").float().eval()
    dummy_inputs = tuple(sample_enc[name].long() for name in input_names)
    dynamic_axes: dict[str, dict[int, str]] = {
        name: {0: "batch_size", 1: "seq_len"} for name in input_names
    }
    dynamic_axes["logits"] = {0: "batch_size", 1: "seq_len"}
    fp32_path = bundle_dir / "model_fp32.onnx"
    export_kwargs: dict[str, Any] = {
        "input_names": input_names,
        "output_names": ["logits"],
        "dynamic_axes": dynamic_axes,
        "opset_version": 17,
        "do_constant_folding": True,
    }
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    torch.onnx.export(model_cpu, dummy_inputs, str(fp32_path), **export_kwargs)

    def _predict_onnx(onnx_path: Path, rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = 2
        sess = ort.InferenceSession(
            str(onnx_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
        )
        all_preds: list[list[dict[str, Any]]] = []
        for rec in rows:
            text = rec["text"]
            enc = tokenizer(
                text,
                truncation=True,
                max_length=args.max_length,
                stride=args.stride,
                return_overflowing_tokens=True,
                return_offsets_mapping=True,
            )
            doc_spans: list[dict[str, Any]] = []
            for win_idx in range(len(enc["input_ids"])):
                feed = {k: np.asarray([enc[k][win_idx]], dtype=np.int64) for k in input_names}
                logits = sess.run(["logits"], feed)[0][0]
                shifted = logits - np.max(logits, axis=-1, keepdims=True)
                exp = np.exp(shifted)
                probs = exp / np.sum(exp, axis=-1, keepdims=True)
                pred_ids = np.argmax(probs, axis=-1).tolist()
                scores = np.max(probs, axis=-1).tolist()
                offsets = [(int(a), int(b)) for a, b in enc["offset_mapping"][win_idx]]
                seq_ids = enc.sequence_ids(win_idx)
                masked_offsets = [
                    off if seq_ids[i] is not None else (0, 0) for i, off in enumerate(offsets)
                ]
                doc_spans.extend(
                    decode_bio_token_spans(
                        text=text,
                        offsets=masked_offsets,
                        pred_ids=pred_ids,
                        pred_scores=scores,
                    )
                )
            all_preds.append(merge_overlapping_spans(doc_spans))
        return all_preds

    # Evalúa ONNX FP32 primero para comparar degradación exacta FP32 -> INT8
    onnx_fp32_test = compute_span_metrics(test_rows, _predict_onnx(fp32_path, test_rows))

    # Cuantización dinámica INT8: intenta MatMul+Gather (comprime embeddings) con fallback a MatMul
    int8_path = bundle_dir / "model_int8.onnx"
    quantized_ops: list[str] = ["MatMul", "Gather"]
    try:
        quantize_dynamic(
            model_input=str(fp32_path),
            model_output=str(int8_path),
            weight_type=QuantType.QUInt8,
            op_types_to_quantize=quantized_ops,
        )
        onnx_int8_test = compute_span_metrics(test_rows, _predict_onnx(int8_path, test_rows))
        drop_f1_pp = (onnx_int8_test["entity_f1"] - onnx_fp32_test["entity_f1"]) * 100
        if drop_f1_pp < -0.3:
            raise RuntimeError(f"Degradación MatMul+Gather > 0.3 pp: {drop_f1_pp:.3f} pp")
    except Exception:
        quantized_ops = ["MatMul"]
        if int8_path.exists():
            int8_path.unlink()
        quantize_dynamic(
            model_input=str(fp32_path),
            model_output=str(int8_path),
            weight_type=QuantType.QUInt8,
            op_types_to_quantize=quantized_ops,
        )
        onnx_int8_test = compute_span_metrics(test_rows, _predict_onnx(int8_path, test_rows))

    # Calibración rápida de delta FP32 -> INT8 (en puntos porcentuales)
    delta_f1_pp = round((onnx_int8_test["entity_f1"] - onnx_fp32_test["entity_f1"]) * 100, 3)
    delta_rec_pp = round(
        (onnx_int8_test["entity_recall"] - onnx_fp32_test["entity_recall"]) * 100, 3
    )

    config_payload = {
        "model_name": args.model,
        "labels": list(BIO_LABELS),
        "id2label": {str(k): v for k, v in ID2LABEL.items()},
        "label2id": LABEL2ID,
        "max_length": args.max_length,
        "stride": args.stride,
        "input_names": input_names,
        "entity_threshold": 0.0,
        "quantized_ops": quantized_ops,
        "model_file": "model_int8.onnx",
        "sha256_int8": _sha256_file(int8_path),
        "sha256_fp32": _sha256_file(fp32_path),
        "fp32_mb": round(fp32_path.stat().st_size / (1024 * 1024), 2),
        "int8_mb": round(int8_path.stat().st_size / (1024 * 1024), 2),
        "tokenizer_mb": round(tok_json_path.stat().st_size / (1024 * 1024), 2),
    }
    (bundle_dir / "peseta_ner_config.json").write_text(
        json.dumps(config_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    summary = {
        **plan,
        "bf16": use_bf16,
        "fp16": use_fp16,
        "train_seconds": train_seconds,
        "train_loss": round(float(train_out.training_loss), 5),
        "torch_val_metrics": torch_val_metrics,
        "torch_test_metrics": torch_test_metrics,
        "onnx_fp32_test_metrics": onnx_fp32_test,
        "onnx_int8_test_metrics": onnx_int8_test,
        "quant_delta_f1_pp": delta_f1_pp,
        "quant_delta_recall_pp": delta_rec_pp,
        "bundle": config_payload,
    }
    (out_dir / "metrics.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Entrena encoder NER español (BIO) y exporta a ONNX FP32 + INT8."
    )
    parser.add_argument("--model", default="dccuchile/bert-base-spanish-wwm-cased")
    parser.add_argument("--train-file", type=Path, default=Path("ml/data/pii_ner_train.jsonl"))
    parser.add_argument("--val-file", type=Path, default=Path("ml/data/pii_ner_val.jsonl"))
    parser.add_argument(
        "--test-file", type=Path, default=Path("ml/data/test_pii_adversarial_unseen.jsonl")
    )
    parser.add_argument("--output-dir", type=Path, default=Path("ml/outputs/peseta-pii-ner"))
    parser.add_argument("--max-length", type=int, default=512)
    parser.add_argument("--stride", type=int, default=64)
    parser.add_argument("--epochs", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--grad-accum", type=int, default=2)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--b-priority-weight", type=float, default=4.0)
    parser.add_argument("--b-weight", type=float, default=3.5)
    parser.add_argument("--i-weight", type=float, default=2.5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    summary = run_training(args)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
