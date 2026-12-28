"""Entrenamiento reproducible Unsloth + QLoRA (4-bit) para `peseta-extract`.

Diseñado para ejecutarse en Google Colab (T4 15 GB / L4 24 GB / A100) desde CLI
o desde `ml/colab/peseta_slm_finetune.ipynb`. Todas las dependencias pesadas de ML
se importan de forma lazy dentro de `run_training()` para que `--help` y `--dry-run`
funcionen en cualquier entorno CPU ligero sin instalar `torch` ni `unsloth`.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

SUPPORTED_MODELS: tuple[str, ...] = (
    "Qwen/Qwen2.5-1.5B-Instruct",
    "Qwen/Qwen2.5-0.5B-Instruct",
    "unsloth/gemma-3-1b-it",
)
SUPPORTED_QUANTS: tuple[str, ...] = ("q4_k_m", "q8_0")

OLLAMA_SYSTEM_PROMPT = (
    "Eres el extractor local offline de peseta para facturas españolas. "
    "Responde únicamente en JSON válido sin incluir PII (CUPS, DNI/NIE/CIF, IBAN, "
    "tarjetas, titular, dirección, teléfono, email ni contratos). Si un campo falta "
    "o no es legible, usa null y añádelo a 'missing_fields'."
)


def build_modelfile(gguf_filename: str, *, system_prompt: str = OLLAMA_SYSTEM_PROMPT) -> str:
    """Genera un `Modelfile` determinista listo para `ollama create peseta-extract`."""
    return (
        f"FROM ./{gguf_filename}\n"
        "PARAMETER temperature 0\n"
        "PARAMETER top_p 0.9\n"
        "PARAMETER repeat_penalty 1.05\n"
        "PARAMETER num_ctx 2048\n"
        f'SYSTEM """{system_prompt}"""\n'
    )


def _count_jsonl_rows(path: Path) -> int:
    if not path.is_file():
        raise FileNotFoundError(f"Archivo de dataset no encontrado: {path}")
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _parse_quantizations(raw: str) -> list[str]:
    quants = [q.strip().lower() for q in raw.split(",") if q.strip()]
    if not quants:
        raise ValueError("--quantization no puede estar vacío.")
    invalid = [q for q in quants if q not in SUPPORTED_QUANTS]
    if invalid:
        raise ValueError(
            f"Cuantización no soportada: {invalid}. Valores válidos: {SUPPORTED_QUANTS}."
        )
    return list(dict.fromkeys(quants))


def _evaluate_split_predictions(
    *,
    model: Any,
    tokenizer: Any,
    split_path: Path,
    max_samples: int,
    max_new_tokens: int = 384,
) -> dict[str, Any]:
    """Evalúa JSON válido, exact match (±0,01 €), alucinación y fuga PII sobre un split."""
    import torch  # type: ignore[import-not-found]

    from peseta_core.privacy import contains_pii, find_shield_residuals

    rows = [
        json.loads(line)
        for line in split_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    extract_rows = [r for r in rows if r.get("task") == "extract_invoice"][:max_samples]
    if not extract_rows:
        return {"samples": 0, "json_valid_rate": 0.0, "pii_leak_rate": 0.0}

    json_ok = 0
    pii_leaks = 0
    field_hits = 0
    field_total = 0
    hallucinations = 0
    absent_total = 0

    model.eval()
    for rec in extract_rows:
        prompt_msgs = rec["messages"][:2]
        expected = rec.get("expected_json") or {}
        prompt_text = tokenizer.apply_chat_template(
            prompt_msgs,
            tokenize=False,
            add_generation_prompt=True,
        )
        inputs = tokenizer([prompt_text], return_tensors="pt").to(model.device)
        with torch.no_grad():
            outputs = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                temperature=0.0,
            )
        gen_tokens = outputs[0][inputs.input_ids.shape[1] :]
        decoded = tokenizer.decode(gen_tokens, skip_special_tokens=True).strip()

        if contains_pii(decoded) or find_shield_residuals(decoded):
            pii_leaks += 1

        try:
            pred = json.loads(decoded)
            if not isinstance(pred, dict):
                raise ValueError("not dict")
            json_ok += 1
        except (json.JSONDecodeError, ValueError):
            continue

        expected_missing = set(expected.get("missing_fields") or ())
        for key, exp_val in expected.items():
            if key == "missing_fields":
                continue
            field_total += 1
            pred_val = pred.get(key)
            if key in expected_missing or exp_val is None:
                absent_total += 1
                if pred_val is not None:
                    hallucinations += 1
                else:
                    field_hits += 1
            elif isinstance(exp_val, (int, float)) and not isinstance(exp_val, bool):
                if (
                    isinstance(pred_val, (int, float))
                    and not isinstance(pred_val, bool)
                    and abs(float(pred_val) - float(exp_val)) <= 0.01
                ):
                    field_hits += 1
            elif pred_val == exp_val:
                field_hits += 1

    total = len(extract_rows)
    return {
        "samples": total,
        "json_valid_rate": round(json_ok / total, 4),
        "field_exact_match": round(field_hits / field_total, 4) if field_total else 0.0,
        "hallucination_rate": round(hallucinations / absent_total, 4) if absent_total else 0.0,
        "pii_leak_rate": round(pii_leaks / total, 4),
    }


def run_training(args: argparse.Namespace) -> dict[str, Any]:
    """Valida configuración, entrena con Unsloth QLoRA, evalúa y exporta GGUF + Modelfile."""
    data_dir: Path = args.data_dir
    out_dir: Path = args.output_dir
    quants = _parse_quantizations(args.quantization)

    train_path = data_dir / "train.jsonl"
    val_path = data_dir / "val.jsonl"
    test_path = data_dir / "test_unseen_layouts.jsonl"
    split_counts = {
        "train": _count_jsonl_rows(train_path),
        "val": _count_jsonl_rows(val_path),
        "test_unseen_layouts": _count_jsonl_rows(test_path),
    }

    primary_gguf = f"{args.ollama_name}-{quants[0]}.gguf"
    modelfile_content = build_modelfile(primary_gguf)
    plan: dict[str, Any] = {
        "model": args.model,
        "supported_preset": args.model in SUPPORTED_MODELS,
        "data_dir": str(data_dir),
        "output_dir": str(out_dir),
        "split_counts": split_counts,
        "max_seq_length": args.max_seq_length,
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "grad_accum": args.grad_accum,
        "learning_rate": args.lr,
        "lora_r": args.lora_r,
        "lora_alpha": args.lora_alpha,
        "lr_scheduler": "cosine",
        "quantizations": quants,
        "ollama_name": args.ollama_name,
        "push_to_hub": args.push_to_hub,
        "dry_run": bool(args.dry_run),
    }

    if args.dry_run:
        plan["modelfile_preview"] = modelfile_content
        return plan

    import torch
    from datasets import load_dataset  # type: ignore[import-not-found]
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]
    from unsloth import FastLanguageModel  # type: ignore[import-not-found]

    out_dir.mkdir(parents=True, exist_ok=True)
    use_bf16 = bool(torch.cuda.is_available() and torch.cuda.is_bf16_supported())
    use_fp16 = bool(torch.cuda.is_available() and not use_bf16)

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model,
        max_seq_length=args.max_seq_length,
        dtype=None,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=args.lora_r,
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
        lora_alpha=args.lora_alpha,
        lora_dropout=0.0,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=args.seed,
    )

    raw_ds = load_dataset(
        "json",
        data_files={"train": str(train_path), "validation": str(val_path)},
    )

    def _format_chat(batch: dict[str, Any]) -> dict[str, list[str]]:
        texts = [
            tokenizer.apply_chat_template(
                msgs,
                tokenize=False,
                add_generation_prompt=False,
            )
            for msgs in batch["messages"]
        ]
        return {"text": texts}

    formatted_ds = raw_ds.map(_format_chat, batched=True)

    sft_config = SFTConfig(
        output_dir=str(out_dir / "checkpoints"),
        per_device_train_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum,
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        bf16=use_bf16,
        fp16=use_fp16,
        logging_steps=10,
        save_strategy="epoch",
        eval_strategy="epoch",
        optim="adamw_8bit",
        weight_decay=0.01,
        seed=args.seed,
        dataset_text_field="text",
        max_seq_length=args.max_seq_length,
        report_to="none",
    )

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=formatted_ds["train"],
        eval_dataset=formatted_ds["validation"],
        args=sft_config,
    )
    trainer.train()

    lora_dir = out_dir / "lora_adapter"
    model.save_pretrained(str(lora_dir))
    tokenizer.save_pretrained(str(lora_dir))

    eval_metrics: dict[str, Any] = {}
    if not args.skip_eval:
        FastLanguageModel.for_inference(model)
        eval_metrics["val"] = _evaluate_split_predictions(
            model=model,
            tokenizer=tokenizer,
            split_path=val_path,
            max_samples=args.eval_samples,
        )
        eval_metrics["test_unseen_layouts"] = _evaluate_split_predictions(
            model=model,
            tokenizer=tokenizer,
            split_path=test_path,
            max_samples=args.eval_samples,
        )

    exported_ggufs: list[str] = []
    for quant in quants:
        gguf_dir = out_dir / f"gguf_{quant}"
        gguf_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained_gguf(
            str(gguf_dir),
            tokenizer,
            quantization_method=quant,
        )
        exported_ggufs.append(str(gguf_dir))

    modelfile_path = out_dir / "Modelfile"
    modelfile_path.write_text(modelfile_content, encoding="utf-8")

    if args.push_to_hub:
        hf_token = os.environ.get("HF_TOKEN", "").strip()
        if not hf_token:
            raise RuntimeError(
                "Para subir a Hugging Face Hub define la variable de entorno HF_TOKEN "
                "(nunca la escribas en código ni notebooks)."
            )
        model.push_to_hub(args.push_to_hub, token=hf_token)
        tokenizer.push_to_hub(args.push_to_hub, token=hf_token)

    summary = {
        **plan,
        "bf16": use_bf16,
        "fp16": use_fp16,
        "lora_dir": str(lora_dir),
        "exported_ggufs": exported_ggufs,
        "modelfile": str(modelfile_path),
        "eval_metrics": eval_metrics,
    }
    (out_dir / "training_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fine-tuning Unsloth + QLoRA (4-bit) para facturas españolas sin PII."
    )
    parser.add_argument(
        "--model",
        default=SUPPORTED_MODELS[0],
        help=f"Modelo base HF ({', '.join(SUPPORTED_MODELS)}).",
    )
    parser.add_argument("--data-dir", type=Path, default=Path("ml/data"))
    parser.add_argument("--output-dir", type=Path, default=Path("ml/outputs/peseta-extract"))
    parser.add_argument("--max-seq-length", type=int, default=2048)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--quantization",
        default="q4_k_m,q8_0",
        help="Cuantizaciones GGUF separadas por coma (q4_k_m, q8_0).",
    )
    parser.add_argument("--ollama-name", default="peseta-extract")
    parser.add_argument("--eval-samples", type=int, default=40)
    parser.add_argument("--skip-eval", action="store_true")
    parser.add_argument(
        "--push-to-hub",
        default=None,
        help="Repo HF destino opcional (requiere env HF_TOKEN).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida splits y muestra el plan + Modelfile sin requerir GPU ni Unsloth.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    result = run_training(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
