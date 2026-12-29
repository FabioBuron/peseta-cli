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
import time
from pathlib import Path
from typing import Any

SUPPORTED_MODELS: tuple[str, ...] = (
    "Qwen/Qwen2.5-1.5B-Instruct",
    "Qwen/Qwen2.5-0.5B-Instruct",
    "HuggingFaceTB/SmolLM2-135M-Instruct",
    "HuggingFaceTB/SmolLM2-360M-Instruct",
    "unsloth/gemma-3-1b-it",
)
SUPPORTED_QUANTS: tuple[str, ...] = ("q4_k_m", "q8_0", "iq4_xs")

OLLAMA_SYSTEM_PROMPT = (
    "Eres un extractor estructurado de facturas españolas sin PII. "
    "Devuelve únicamente JSON válido con los campos solicitados y 'missing_fields'. "
    "Si un campo falta o está corrupto, pon null y añádelo a 'missing_fields'. "
    "Nunca inventes cifras ni incluyas datos personales."
)


def build_modelfile(gguf_filename: str, *, system_prompt: str = OLLAMA_SYSTEM_PROMPT) -> str:
    """Genera un `Modelfile` determinista listo para `ollama create peseta-extract`."""
    return (
        f"FROM ./{gguf_filename}\n"
        'TEMPLATE """{{ if .System }}<|im_start|>system\n{{ .System }}<|im_end|>\n{{ end }}'
        "{{ if .Prompt }}<|im_start|>user\n{{ .Prompt }}<|im_end|>\n{{ end }}"
        '<|im_start|>assistant\n{{ .Response }}<|im_end|>"""\n'
        "PARAMETER temperature 0\n"
        "PARAMETER top_p 1\n"
        "PARAMETER repeat_penalty 1.0\n"
        "PARAMETER num_ctx 1536\n"
        "PARAMETER num_batch 256\n"
        'PARAMETER stop "<|im_end|>"\n'
        'PARAMETER stop "<|endoftext|>"\n'
        f'SYSTEM """{system_prompt}"""\n'
    )


def _count_jsonl_rows(path: Path) -> int:
    if not path.is_file():
        raise FileNotFoundError(f"Archivo de dataset no encontrado: {path}")
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _parse_quantizations(raw: str) -> list[str]:
    if not raw.strip():
        return []
    quants = [q.strip().lower() for q in raw.split(",") if q.strip()]
    invalid = [q for q in quants if q not in SUPPORTED_QUANTS]
    if invalid:
        raise ValueError(
            f"Cuantización no soportada: {invalid}. Valores válidos: {SUPPORTED_QUANTS}."
        )
    return list(dict.fromkeys(quants))


def run_training(args: argparse.Namespace) -> dict[str, Any]:
    """Valida configuración, entrena con Unsloth QLoRA, guarda mejor checkpoint y exporta."""
    data_dir: Path = args.data_dir
    out_dir: Path = args.output_dir
    quants = [] if args.skip_gguf else _parse_quantizations(args.quantization)

    train_path = Path(args.train_file) if args.train_file else (data_dir / "train.jsonl")
    val_path = Path(args.val_file) if args.val_file else (data_dir / "val.jsonl")
    test_path = Path(args.test_file) if args.test_file else (data_dir / "test_unseen_layouts.jsonl")
    split_counts = {
        "train": _count_jsonl_rows(train_path),
        "val": _count_jsonl_rows(val_path),
        "test_unseen_layouts": _count_jsonl_rows(test_path) if test_path.is_file() else 0,
    }

    primary_gguf = f"{args.ollama_name}-{quants[0]}.gguf" if quants else f"{args.ollama_name}.gguf"
    modelfile_content = build_modelfile(primary_gguf)
    plan: dict[str, Any] = {
        "model": args.model,
        "supported_preset": args.model in SUPPORTED_MODELS,
        "data_dir": str(data_dir),
        "train_file": str(train_path),
        "val_file": str(val_path),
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
        "seed": args.seed,
        "full_finetune": bool(args.full_finetune),
        "quantizations": quants,
        "ollama_name": args.ollama_name,
        "push_to_hub": args.push_to_hub,
        "dry_run": bool(args.dry_run),
    }

    if args.dry_run:
        plan["modelfile_preview"] = modelfile_content
        return plan

    if args.full_finetune:
        return _run_full_finetune(args, plan, train_path, val_path, out_dir, modelfile_content)

    import torch  # type: ignore[import-not-found]
    from unsloth import FastLanguageModel  # type: ignore[import-not-found]  # isort: skip
    from datasets import load_dataset  # type: ignore[import-not-found]
    from transformers import EarlyStoppingCallback  # type: ignore[import-not-found]
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]

    out_dir.mkdir(parents=True, exist_ok=True)
    use_bf16 = bool(
        torch.cuda.is_available()
        and torch.cuda.is_bf16_supported()
        and torch.cuda.get_device_capability()[0] >= 8
    )
    use_fp16 = bool(torch.cuda.is_available() and not use_bf16)

    t0 = time.perf_counter()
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
        per_device_eval_batch_size=args.batch_size,
        eval_accumulation_steps=4,
        gradient_accumulation_steps=args.grad_accum,
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=20,
        bf16=use_bf16,
        fp16=use_fp16,
        logging_steps=20,
        save_strategy="epoch",
        eval_strategy="epoch",
        save_total_limit=2,
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        optim="adamw_8bit",
        weight_decay=0.01,
        seed=args.seed,
        dataset_text_field="text",
        max_seq_length=args.max_seq_length,
        packing=not args.no_packing and not args.response_only,
        report_to="none",
    )

    callbacks = (
        [EarlyStoppingCallback(early_stopping_patience=args.early_stopping)]
        if args.early_stopping > 0
        else []
    )
    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=formatted_ds["train"],
        eval_dataset=formatted_ds["validation"],
        args=sft_config,
        callbacks=callbacks,
    )
    if args.response_only:
        from unsloth.chat_templates import (  # type: ignore[import-not-found]
            train_on_responses_only,
        )

        trainer = train_on_responses_only(
            trainer,
            instruction_part="<|im_start|>user\n",
            response_part="<|im_start|>assistant\n",
        )
    train_out = trainer.train()
    eval_out = trainer.evaluate()
    train_seconds = round(time.perf_counter() - t0, 2)

    lora_dir = out_dir / "lora_adapter"
    model.save_pretrained(str(lora_dir))
    tokenizer.save_pretrained(str(lora_dir))

    exported_ggufs: list[str] = []
    if quants:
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
        "train_seconds": train_seconds,
        "train_loss": round(float(train_out.training_loss), 5),
        "best_eval_loss": round(float(eval_out.get("eval_loss", 0.0)), 5),
        "best_checkpoint": str(trainer.state.best_model_checkpoint or ""),
        "lora_dir": str(lora_dir),
        "exported_ggufs": exported_ggufs,
        "modelfile": str(modelfile_path),
    }
    (out_dir / "training_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def _run_full_finetune(
    args: argparse.Namespace,
    plan: dict[str, Any],
    train_path: Path,
    val_path: Path,
    out_dir: Path,
    modelfile_content: str,
) -> dict[str, Any]:
    """Full Fine-Tuning estándar en BF16/FP16 con loss solo sobre la respuesta (ChatML)."""
    import torch
    from datasets import Dataset
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        EarlyStoppingCallback,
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
    # Con GradScaler (fp16=True en T4) los pesos maestros deben cargarse en fp32
    torch_dtype = torch.bfloat16 if use_bf16 else torch.float32

    tokenizer = AutoTokenizer.from_pretrained(args.model)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    def _load_tokenized(path: Path) -> Any:
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        all_ids: list[list[int]] = []
        all_attn: list[list[int]] = []
        all_labels: list[list[int]] = []
        for rec in rows:
            msgs = rec["messages"]
            prompt_text = tokenizer.apply_chat_template(
                msgs[:2], tokenize=False, add_generation_prompt=True
            )
            full_text = tokenizer.apply_chat_template(
                msgs, tokenize=False, add_generation_prompt=False
            )
            prompt_ids = tokenizer(prompt_text, add_special_tokens=False)["input_ids"]
            full_ids = tokenizer(
                full_text,
                add_special_tokens=False,
                truncation=True,
                max_length=args.max_seq_length,
            )["input_ids"]
            prompt_len = min(len(prompt_ids), len(full_ids))
            labels = [-100] * prompt_len + full_ids[prompt_len:]
            if all(lbl == -100 for lbl in labels):
                continue
            all_ids.append(full_ids)
            all_attn.append([1] * len(full_ids))
            all_labels.append(labels)
        return Dataset.from_dict(
            {"input_ids": all_ids, "attention_mask": all_attn, "labels": all_labels}
        )

    t0 = time.perf_counter()
    train_ds = _load_tokenized(train_path)
    val_ds = _load_tokenized(val_path)

    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch_dtype)
    model.config.use_cache = False
    if args.gradient_checkpointing:
        model.gradient_checkpointing_enable()

    pad_id = int(tokenizer.pad_token_id)

    def _collate(features: list[dict[str, Any]]) -> dict[str, Any]:
        max_len = max(len(f["input_ids"]) for f in features)
        # Múltiplo de 8 para Tensor Cores
        max_len = ((max_len + 7) // 8) * 8
        b_ids: list[list[int]] = []
        b_attn: list[list[int]] = []
        b_labels: list[list[int]] = []
        for f in features:
            pad_n = max_len - len(f["input_ids"])
            b_ids.append(f["input_ids"] + [pad_id] * pad_n)
            b_attn.append(f["attention_mask"] + [0] * pad_n)
            b_labels.append(f["labels"] + [-100] * pad_n)
        return {
            "input_ids": torch.tensor(b_ids, dtype=torch.long),
            "attention_mask": torch.tensor(b_attn, dtype=torch.long),
            "labels": torch.tensor(b_labels, dtype=torch.long),
        }

    train_args = TrainingArguments(
        output_dir=str(out_dir / "checkpoints"),
        per_device_train_batch_size=args.batch_size,
        per_device_eval_batch_size=max(args.batch_size, 8),
        gradient_accumulation_steps=args.grad_accum,
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=50,
        weight_decay=0.01,
        bf16=use_bf16,
        fp16=use_fp16,
        logging_steps=50,
        eval_strategy="epoch",
        save_strategy="epoch",
        save_total_limit=2,
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        optim="adamw_torch_fused" if torch.cuda.is_available() else "adamw_torch",
        seed=args.seed,
        report_to="none",
        dataloader_num_workers=2,
    )
    callbacks = (
        [EarlyStoppingCallback(early_stopping_patience=args.early_stopping)]
        if args.early_stopping > 0
        else []
    )
    trainer = Trainer(
        model=model,
        args=train_args,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        data_collator=_collate,
        callbacks=callbacks,
    )
    train_out = trainer.train()
    eval_out = trainer.evaluate()
    train_seconds = round(time.perf_counter() - t0, 2)

    best_dir = out_dir / "full_ft_best"
    best_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(best_dir), safe_serialization=True)
    tokenizer.save_pretrained(str(best_dir))

    modelfile_path = out_dir / "Modelfile"
    modelfile_path.write_text(modelfile_content, encoding="utf-8")

    summary = {
        **plan,
        "bf16": use_bf16,
        "fp16": use_fp16,
        "train_rows_kept": len(train_ds),
        "val_rows_kept": len(val_ds),
        "train_seconds": train_seconds,
        "train_loss": round(float(train_out.training_loss), 5),
        "best_eval_loss": round(float(eval_out.get("eval_loss", 0.0)), 5),
        "best_checkpoint": str(trainer.state.best_model_checkpoint or ""),
        "full_ft_dir": str(best_dir),
        "modelfile": str(modelfile_path),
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
    parser.add_argument("--train-file", default=None)
    parser.add_argument("--val-file", default=None)
    parser.add_argument("--test-file", default=None)
    parser.add_argument("--output-dir", type=Path, default=Path("ml/outputs/peseta-extract"))
    parser.add_argument("--max-seq-length", type=int, default=1536)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--early-stopping", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--quantization",
        default="q4_k_m,q8_0",
        help="Cuantizaciones GGUF separadas por coma (q4_k_m, q8_0).",
    )
    parser.add_argument("--skip-gguf", action="store_true")
    parser.add_argument(
        "--response-only",
        action="store_true",
        help="Enmascara la pérdida en tokens de prompt (implica packing=False).",
    )
    parser.add_argument("--no-packing", action="store_true")
    parser.add_argument(
        "--full-finetune",
        action="store_true",
        help="Full Fine-Tuning en BF16/FP16 con masking de prompt (ideal para 135M-360M).",
    )
    parser.add_argument(
        "--gradient-checkpointing",
        action="store_true",
        help="Activa gradient checkpointing en modo --full-finetune.",
    )
    parser.add_argument("--ollama-name", default="peseta-extract")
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
