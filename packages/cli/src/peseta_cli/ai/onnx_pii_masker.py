"""Capa 2 NER local ultra-ligera basada en ONNX Runtime INT8 (`peseta-pii-ner`).

Todos los imports pesados (`onnxruntime`, `tokenizers`, `numpy`) son estrictamente lazy
y solo se ejecutan dentro de `_load()` cuando el modelo está configurado/presente en disco.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from peseta_core.privacy.shield import ShieldLayer

_EXISTING_PLACEHOLDER_RE = re.compile(
    r"\[(?:IBAN|CUPS|EMAIL|DNI_NIE|DNI|CIF|MATRICULA|TELEFONO|TARJETA|CONTRATO|"
    r"TITULAR|DIRECCION|PERSONA|ORGANIZACION_PERSONAL)(?:_(\d+))?\]"
)
_TYPED_PLACEHOLDER_RE = re.compile(r"\[([A-Z_]+?)(?:_(\d+))?\]")
_SPANISH_CP_RE = re.compile(r"\b((?:0[1-9]|[1-4]\d|5[0-2])\d{3})\b")

# Mapea etiquetas de entrenamiento (`peseta-pii-ner`) al vocabulario de placeholders de PiiShield
_LABEL_TO_PLACEHOLDER: dict[str, str] = {
    "TITULAR": "TITULAR",
    "DIRECCION": "DIRECCION",
    "CUPS": "CUPS",
    "DNI_NIE_CIF": "DNI_NIE",
    "IBAN": "IBAN",
    "TARJETA": "TARJETA",
    "TELEFONO": "TELEFONO",
    "EMAIL": "EMAIL",
    "CONTRATO_SEPA": "CONTRATO",
    "MATRICULA": "MATRICULA",
}


def resolve_onnx_pii_model_dir(model_dir: Path | str | None = None) -> Path | None:
    """Resuelve el directorio ONNX: arg -> PESETA_PII_ONNX_DIR -> PESETA_MODELS_DIR -> XDG."""
    if model_dir is not None:
        cand = Path(model_dir).expanduser()
        return cand if cand.is_dir() else None

    env_dir = os.environ.get("PESETA_PII_ONNX_DIR", "").strip()
    if env_dir:
        cand = Path(env_dir).expanduser()
        return cand if cand.is_dir() else None

    models_env = os.environ.get("PESETA_MODELS_DIR", "").strip()
    if models_env:
        cand = Path(models_env).expanduser() / "peseta-pii-ner"
        return cand if cand.is_dir() else None

    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    default_dir = base / "peseta" / "models" / "peseta-pii-ner"
    return default_dir if default_dir.is_dir() else None


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and a_end > b_start


def _decode_bio_spans(
    *,
    text: str,
    offsets: list[tuple[int, int]],
    pred_ids: list[int],
    pred_scores: list[float],
    id2label: dict[int, str],
    entity_threshold: float,
) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    cur_label: str | None = None
    cur_start = -1
    cur_end = -1
    cur_scores: list[float] = []

    def _flush() -> None:
        nonlocal cur_label, cur_start, cur_end, cur_scores
        if cur_label is not None and cur_end > cur_start:
            st = max(0, min(len(text), cur_start))
            en = max(st, min(len(text), cur_end))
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
        lbl = id2label.get(int(lid), "O")
        if lbl == "O" or "-" not in lbl:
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


def _merge_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (int(s["start"]), int(s["end"]), -float(s["score"])))
    merged: list[dict[str, Any]] = [dict(ordered[0])]
    for sp in ordered[1:]:
        prev = merged[-1]
        if int(sp["start"]) <= int(prev["end"]) and sp["label"] == prev["label"]:
            prev["end"] = max(int(prev["end"]), int(sp["end"]))
            prev["score"] = max(float(prev["score"]), float(sp["score"]))
        elif int(sp["start"]) < int(prev["end"]):
            if float(sp["score"]) > float(prev["score"]):
                prev["label"] = sp["label"]
                prev["score"] = sp["score"]
            prev["end"] = max(int(prev["end"]), int(sp["end"]))
        else:
            merged.append(dict(sp))
    return merged


def _softmax_rows(logits: Any) -> list[tuple[int, float]]:
    """Convierte logits [seq_len, num_labels] a (pred_id, prob) usando numpy si existe."""
    try:
        import numpy as np  # type: ignore[import-not-found]

        arr = np.asarray(logits, dtype=np.float32)
        shifted = arr - np.max(arr, axis=-1, keepdims=True)
        exp = np.exp(shifted)
        probs = exp / np.sum(exp, axis=-1, keepdims=True)
        ids = np.argmax(probs, axis=-1).tolist()
        scores = np.max(probs, axis=-1).tolist()
        return [(int(i), float(s)) for i, s in zip(ids, scores, strict=True)]
    except ImportError:
        import math

        out: list[tuple[int, float]] = []
        for row in logits:
            m = max(float(x) for x in row)
            exps = [math.exp(float(x) - m) for x in row]
            denom = sum(exps) or 1.0
            best_i = 0
            best_p = -1.0
            for idx, val in enumerate(exps):
                p = val / denom
                if p > best_p:
                    best_p = p
                    best_i = idx
            out.append((best_i, best_p))
        return out


class OnnxPiiMasker:
    """Detector y enmascarador PII neural local (`SemanticMasker`) vía ONNX Runtime INT8."""

    runs_before_layer1: bool = True

    def __init__(
        self,
        model_dir: Path | str | None = None,
        *,
        entity_threshold: float | None = None,
        preserve_postal_code: bool = True,
        intra_op_threads: int = 4,
        _session: Any = None,
        _tokenizer: Any = None,
        _config: dict[str, Any] | None = None,
    ) -> None:
        self._explicit_dir = model_dir
        self._threshold_override = entity_threshold
        self._preserve_postal_code = preserve_postal_code
        self._intra_op_threads = intra_op_threads
        self._session: Any = _session
        self._tokenizer: Any = _tokenizer
        self._config: dict[str, Any] | None = _config
        self._id2label: dict[int, str] = {}
        self._input_names: list[str] = ["input_ids", "attention_mask"]
        self._max_length: int = 512
        self._stride: int = 64
        self._threshold: float = 0.0
        self._loaded = False
        self._unavailable_reason: str | None = None

        if _config is not None:
            self._apply_config(_config)
        if _session is not None and _tokenizer is not None and _config is not None:
            self._loaded = True

    @property
    def layer_name(self) -> ShieldLayer:
        return "layer2_ner"

    @property
    def unavailable_reason(self) -> str | None:
        return self._unavailable_reason

    def _apply_config(self, cfg: dict[str, Any]) -> None:
        raw_id2lbl = cfg.get("id2label") or {}
        self._id2label = {int(k): str(v) for k, v in raw_id2lbl.items()}
        names = cfg.get("input_names")
        if isinstance(names, list) and names:
            self._input_names = [str(n) for n in names]
        self._max_length = int(cfg.get("max_length", 512))
        self._stride = int(cfg.get("stride", 64))
        cfg_thresh = float(cfg.get("entity_threshold", 0.0))
        self._threshold = (
            float(self._threshold_override) if self._threshold_override is not None else cfg_thresh
        )

    def _load(self) -> bool:
        if self._loaded:
            return self._session is not None and self._tokenizer is not None
        self._loaded = True

        resolved_dir = resolve_onnx_pii_model_dir(self._explicit_dir)
        if resolved_dir is None:
            self._unavailable_reason = (
                "No se encontró directorio ONNX de peseta-pii-ner "
                "(ejecuta 'peseta models download pii-ner' o define PESETA_PII_ONNX_DIR / "
                "PESETA_MODELS_DIR)."
            )
            return False

        cfg_path = resolved_dir / "peseta_ner_config.json"
        tok_path = resolved_dir / "tokenizer.json"
        if not cfg_path.is_file() or not tok_path.is_file():
            self._unavailable_reason = (
                f"Faltan peseta_ner_config.json o tokenizer.json en {resolved_dir}."
            )
            return False

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        model_file = str(cfg.get("model_file", "model_int8.onnx"))
        model_path = resolved_dir / model_file
        if not model_path.is_file():
            self._unavailable_reason = f"No se encontró el fichero ONNX {model_path}."
            return False

        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
            from tokenizers import Tokenizer  # type: ignore[import-not-found]
        except ImportError:
            self._unavailable_reason = (
                "Faltan dependencias opcionales 'onnxruntime' y/o 'tokenizers' "
                "para activar el escudo NER neural local."
            )
            return False

        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = self._intra_op_threads
        sess_opts.inter_op_num_threads = 1
        sess_opts.enable_cpu_mem_arena = False
        sess_opts.enable_mem_pattern = False
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(model_path),
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        tok = Tokenizer.from_file(str(tok_path))
        if hasattr(tok, "enable_truncation"):
            tok.enable_truncation(max_length=int(cfg.get("max_length", 512)))
        if hasattr(tok, "no_padding"):
            tok.no_padding()
        if not hasattr(tok, "encode"):
            self._unavailable_reason = (
                "La versión instalada de 'tokenizers' no expone offsets de caracteres "
                "(instala 'tokenizers>=0.20,<1.0')."
            )
            return False
        self._tokenizer = tok
        self._config = cfg
        self._apply_config(cfg)
        return True

    def is_available(self) -> bool:
        return self._load()

    def _window_slices(self, text: str) -> list[tuple[int, str]]:
        """Divide textos largos en ventanas con solapamiento de caracteres aproximado."""
        char_window = max(256, self._max_length * 3)
        char_stride = max(64, self._stride * 3)
        if len(text) <= char_window:
            return [(0, text)]
        slices: list[tuple[int, str]] = []
        pos = 0
        while pos < len(text):
            end = min(len(text), pos + char_window)
            slices.append((pos, text[pos:end]))
            if end >= len(text):
                break
            pos = max(pos + 1, end - char_stride)
        return slices

    def _run_window(self, chunk: str, char_offset: int) -> list[dict[str, Any]]:
        enc = self._tokenizer.encode(chunk)
        ids = list(enc.ids)
        if not ids:
            return []
        attn = list(enc.attention_mask)
        raw_offsets = [(int(a), int(b)) for a, b in enc.offsets]
        if len(ids) > self._max_length:
            ids = ids[: self._max_length]
            attn = attn[: self._max_length]
            raw_offsets = raw_offsets[: self._max_length]
        type_ids = list(getattr(enc, "type_ids", [0] * len(ids)))[: len(ids)]

        feed: dict[str, Any]
        try:
            import numpy as np

            candidates = {
                "input_ids": np.asarray([ids], dtype=np.int64),
                "attention_mask": np.asarray([attn], dtype=np.int64),
                "token_type_ids": np.asarray([type_ids], dtype=np.int64),
            }
        except ImportError:
            candidates = {
                "input_ids": [ids],
                "attention_mask": [attn],
                "token_type_ids": [type_ids],
            }
        feed = {name: candidates[name] for name in self._input_names if name in candidates}
        logits = self._session.run(["logits"], feed)[0][0]
        preds = _softmax_rows(logits)
        pred_ids = [p[0] for p in preds]
        pred_scores = [p[1] for p in preds]

        spans = _decode_bio_spans(
            text=chunk,
            offsets=raw_offsets,
            pred_ids=pred_ids,
            pred_scores=pred_scores,
            id2label=self._id2label,
            entity_threshold=self._threshold,
        )
        for sp in spans:
            sp["start"] = int(sp["start"]) + char_offset
            sp["end"] = int(sp["end"]) + char_offset
        return spans

    def detect_spans(self, text: str) -> list[dict[str, Any]]:
        """Detecta spans PII con offsets absolutos sobre `text`."""
        if not text or not self._load():
            return []
        raw_spans: list[dict[str, Any]] = []
        for offset, chunk in self._window_slices(text):
            raw_spans.extend(self._run_window(chunk, offset))
        return _merge_spans(raw_spans)

    def mask(self, text: str) -> str:
        """Sustituye entidades detectadas sin alterar jamás placeholders previos de Capa 1."""
        if not text or not self._load():
            return text
        spans = self.detect_spans(text)
        if not spans:
            return text

        occupied = [(m.start(), m.end()) for m in _EXISTING_PLACEHOLDER_RE.finditer(text)]
        max_idx: dict[str, int] = {}
        for m in _TYPED_PLACEHOLDER_RE.finditer(text):
            ph_type = m.group(1)
            ph_num = int(m.group(2)) if m.group(2) else 1
            if ph_num > max_idx.get(ph_type, 0):
                max_idx[ph_type] = ph_num

        value_cache: dict[tuple[str, str], str] = {}
        replacements: list[tuple[int, int, str]] = []
        for sp in spans:
            st, en = int(sp["start"]), int(sp["end"])
            if en <= st or any(_overlap(st, en, occ_s, occ_e) for occ_s, occ_e in occupied):
                continue
            snippet = text[st:en]
            if not snippet.strip():
                continue
            ph_type = _LABEL_TO_PLACEHOLDER.get(str(sp["label"]), str(sp["label"]))
            key = (ph_type, " ".join(snippet.lower().split()))
            ph = value_cache.get(key)
            if ph is None:
                nxt = max_idx.get(ph_type, 0) + 1
                max_idx[ph_type] = nxt
                ph = f"[{ph_type}_{nxt}]"
                value_cache[key] = ph

            repl = ph
            if ph_type == "DIRECCION" and self._preserve_postal_code:
                cps = _SPANISH_CP_RE.findall(snippet)
                if cps:
                    repl = f"{ph} (CP {cps[-1]})"
            replacements.append((st, en, repl))
            occupied.append((st, en))

        if not replacements:
            return text

        replacements.sort(key=lambda item: item[0])
        chunks: list[str] = []
        cursor = 0
        for st, en, repl in replacements:
            chunks.append(text[cursor:st])
            chunks.append(repl)
            cursor = en
        chunks.append(text[cursor:])
        return "".join(chunks)
