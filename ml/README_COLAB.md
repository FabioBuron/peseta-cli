# Fine-Tuning de `peseta-extract` en Google Colab (CLI)

Kit aislado en `ml/` (cero impacto en los wheels de PyPI `peseta` / `peseta-core`).

## 1. Generar el dataset sintético en local (`0` PII real)

```bash
uv run python ml/dataset_gen.py --samples 4000 --seed 42 --out ml/data
```

Esto crea splits estrictamente disjuntos por plantilla de layout:
- `ml/data/train.jsonl` (80%)
- `ml/data/val.jsonl` (10%)
- `ml/data/test_unseen_layouts.jsonl` (10%, plantillas excluidas de entrenamiento)

Para la rama VLM opcional con imágenes JPEG degradadas (en un entorno con Pillow):

```bash
python ml/dataset_gen.py --samples 1200 --seed 42 --out ml/data_vlm --with-images --image-samples 400
```

## 2. Entrenar en Google Colab desde CLI / Drive (Unsloth + QLoRA 4-bit)

Sube `ml/data/` y `ml/` a tu Drive (o clona tu rama en Colab) y ejecuta:

- Notebook SLM (texto → JSON + `mask_pii`): [peseta_slm_finetune.ipynb](colab/peseta_slm_finetune.ipynb)
- Notebook VLM opcional (imagen → JSON sin PII): [peseta_vlm_ocr_finetune.ipynb](colab/peseta_vlm_ocr_finetune.ipynb)
- O directamente por CLI en la runtime GPU (T4 / L4 / A100):

```bash
pip install -r ml/requirements-colab.txt
python ml/train_slm.py \
  --model Qwen/Qwen2.5-1.5B-Instruct \
  --data-dir ml/data \
  --output-dir ml/outputs/peseta-extract \
  --epochs 3 \
  --quantization q4_k_m,q8_0 \
  --ollama-name peseta-extract
```

Para subir opcionalmente el adaptador LoRA a Hugging Face Hub, exporta `HF_TOKEN` en tu entorno (nunca lo escribas en código ni notebooks) y añade `--push-to-hub usuario/peseta-extract`.

## 3. Modelos publicados en Hugging Face y benchmark local

Modelos locales publicados y verificados con `SHA256SUMS.txt`:
- **NER PII ONNX INT8 (`beto-int8`):** https://huggingface.co/FABIOLO222/peseta-pii-ner
- **Extractor GGUF (`0.5B v2 Q4_K_M` por defecto + `1.5B v2 Q8_0` opcional):** https://huggingface.co/FABIOLO222/peseta-extract

Descarga `peseta-extract-0.5b-v2-q4_k_m.gguf` y `Modelfile`:

```bash
ollama create peseta-extract -f Modelfile
export PESETA_LOCAL_SLM_URL=http://127.0.0.1:11434
export PESETA_LOCAL_SLM_MODEL=peseta-extract
uv run python ml/eval_slm_vs_llm.py \
  --dataset ml/data/test_unseen_layouts.jsonl \
  --modes deterministic,local-slm,hybrid-shield
```

Para probar en CPU sin GPU puedes validar `ml/train_slm.py` en seco con:

```bash
uv run python ml/train_slm.py --data-dir ml/data --dry-run
```
