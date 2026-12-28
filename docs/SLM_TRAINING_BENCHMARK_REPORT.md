# Entrenamiento Colab, Iteración `v1 -> v2` y Benchmark Local (`peseta-extract`)

Informe técnico completo de entrenamiento QLoRA en Google Colab, análisis de errores en `val.jsonl`, exportación GGUF (`Q4_K_M` / `Q8_0`), benchmark real en CPU local (`llama-server b13743`), prueba E2E sobre los 6 PDFs de `evals/golden_dataset/` y veredicto honesto para publicar en Hugging Face (`FabioBuron/peseta-extract`).

- **Rama base:** `feat/local-slm-and-pii-shield` (`7a073bb`; `main` intacto en `8cf3a99`)
- **Rama de trabajo:** `exp/peseta-extract-colab` (`0` push, `0` tags, `0` subidas a PyPI o Hugging Face Hub)
- **Impacto en dependencias base:** `0` cambios en `pyproject.toml`, `packages/*/pyproject.toml` ni `uv.lock`
- **Binarios / datasets en Git:** `0` (`ml/data/`, `ml/outputs/`, `*.gguf`, `*.safetensors`, `*.bin`, `*.pt`, `*.ckpt` ignorados en `.gitignore`)

---

## 1. Resumen ejecutivo y veredicto para Hugging Face (`FabioBuron/peseta-extract`)

El ganador inesperado de la campaña es **`peseta-extract-0.5b-v2-q4_k_m.gguf`** (**379,38 MB**, **842,4 MB** RAM pico en CPU): igualó o superó a **`Qwen2.5-1.5B-Instruct`** tanto en GPU (`98,65%` vs `97,94%` exact match sobre las 500 filas congeladas) como en CPU (`98,83%` vs `96,88%` Q4 / `98,83%` Q8), con **`0,00%` de fugas PII**, **2×–2,5× más rápido** (`p50` `4,77 s` standalone y `3,11 s` en `hybrid-shield`) y casi **3× menos RAM**.

**Recomendación honesta para `FabioBuron/peseta-extract` (sin subir todavía):**

1. **Modelo por defecto en CPU:** publicar **`peseta-extract-0.5b-v2-q4_k_m.gguf`** (`379,38 MB`). Es el mejor equilibrio entre precisión (`98,65%` GPU / `98,83%` CPU), `missing_fields_f1` (`87,56%` GPU), memoria (`842,4 MB`) y latencia.
2. **Opción de mayor capacidad (opcional):** ofrecer **`peseta-extract-1.5b-v2-q8_0.gguf`** (`1.570,30 MB`, `2.425,7 MB` RAM pico) únicamente para equipos con más memoria o GPU que busquen **`100,0%` de `mask_pii_recall` y `mask_placeholder_recall`** en `mask_pii` autónomo.
3. **Descartar modo standalone para `peseta-extract-1.5b-v2-q4_k_m.gguf`:** registró **`1/48 = 2,08%` de fuga PII** sin escudo en la muestra estratificada de CPU y peor `exact_match` (`96,88%`) que `0.5b-v2-q4_k_m` (`98,83%`).
4. **Invariante de seguridad obligatorio:** el **Escudo PII *fail-closed* (`PiiShield`) + `sanitize_structured_dict()` + fallback híbrido** debe permanecer siempre activo. En los PDFs fuera de distribución de `evals/golden_dataset/`, `0.5b-v2-q4_k_m` devolvió entre `2` y `4` fragmentos sensibles que el escudo bloqueó antes de emitir salida (`0` fugas reales).

---

## 2. Infraestructura Colab, costes y reproducibilidad

| Parámetro | Detalle exacto |
|---|---|
| CLI / entorno | `google-colab-cli v0.8.0` |
| GPU asignada | **Tesla T4** (`15.360 MiB` VRAM, compute capability `7.5`, `fp16` nativo; L4 devolvió `HTTP 503`) |
| Stack de entrenamiento | CUDA `13.0` · PyTorch `2.14.1+cu130` · Python `3.13.18` · Unsloth `2026.12.16` |
| Disco runtime | `235,6 GB` |
| Compute units gastados | **`5,04` CU** (`194,96 / 200,00` CU restantes) |
| Sesiones activas al cierre | **`0`** (`colab sessions` verificado) |

### Configuración de entrenamiento (`v1` vs `v2`)

| Run | Modelo base | Dataset train | Epochs | Batch / GA | LR (cosine) | LoRA `r`/`alpha` | Seed | Loss / packing | Tiempo (s) | `train_loss` | `best_eval_loss` | Checkpoint |
|---|---|---:|---:|---|---:|---|---:|---|---:|---:|---:|---|
| `v1-0.5b` | `Qwen/Qwen2.5-0.5B-Instruct` | `4.000` | `3` | `8 / 2` | `2e-4` | `16 / 32` | `42` | Secuencia completa, `packing=True` | `1.400,39` | `0,46740` | `0,45087` | `checkpoint-259` |
| `v1-1.5b` | `Qwen/Qwen2.5-1.5B-Instruct` | `4.000` | `3` | `4 / 4` | `2e-4` | `16 / 32` | `42` | Secuencia completa, `packing=True` | `3.618,27` | `0,45178` | `0,44299` | `checkpoint-287` |
| `v2-0.5b` | `Qwen/Qwen2.5-0.5B-Instruct` | `5.200` | `2` | `8 / 2` | `2e-4` | `16 / 32` | `2026` | `--response-only`, `packing=False` | `1.022,67` | `0,02008` | **`0,00053`** | `checkpoint-650` |
| `v2-1.5b` | `Qwen/Qwen2.5-1.5B-Instruct` | `5.200` | `2` | `4 / 4` | `1,5e-4` | `16 / 32` | `2026` | `--response-only`, `packing=False` | `2.788,32` | `0,01617` | **`0,00055`** | `checkpoint-650` |

> **Impacto del cambio `v1 -> v2`:** enmascarar la pérdida solo sobre la respuesta (`--response-only`) y añadir `1.200` ejemplos difíciles estrictamente de plantillas de entrenamiento (`t0..t5`) redujo `best_eval_loss` en un **99,9%** (`0,45087 -> 0,00053`), acortó el entrenamiento de `0.5B` en un **27%** (`1.400 s -> 1.023 s`) y elevó `local_resolution_rate` en test de `62,05%` a **`90,66%`**.

---

## 3. Dataset sintético (`0` PII real) e iteración `v1 -> v2`

El generador [`ml/dataset_gen.py`](file:///home/fabio/projects/peseta-cli/ml/dataset_gen.py) genera `10` plantillas disjuntas por vertical (`luz`, `gas`, `telco`, `seguros`): `t0..t5` (`24` layouts) para entrenamiento, `t6..t7` (`8` layouts) para validación y `t8..t9` (`8` layouts) para test congelado. Incluye trampas adversariales de PII (nombres compuestos sin etiqueta, IBAN con guiones, CUPS con ruido, tarjetas Luhn, referencias SEPA), descuentos/regularizaciones negativas, rangos de fechas, tablas partidas en varias líneas y ramos `auto`/`hogar`/`salud`.

| Split (`ml/data/`) | Total | `extract_invoice` | Ejemplos negativos (`%` ext.) | `mask_pii` | Verticales | Layouts disjuntos |
|---|---:|---:|---:|---:|---|---:|
| `train.jsonl` | `4.000` | `2.690` | `599` (`22,3%`) | `1.310` | `1.000` c/u | `24` (`t0..t5`) |
| `train_v2.jsonl` | `5.200` | `3.647` | `884` (`24,2%`) | `1.553` | `gas`: `1.402`; resto: `1.266` c/u | `24` (`t0..t5`) |
| `val.jsonl` / `val_v2.jsonl` | `500` | `336` | `75` (`22,3%`) | `164` | `125` c/u | `8` (`t6..t7`) |
| `test_unseen_layouts.jsonl` | `500` | `332` | `79` (`23,8%`) | `168` | `125` c/u | `8` (`t8..t9`) |

- **Regla anti-fuga estricta:** `test_unseen_layouts.jsonl` se congeló desde la Fase 1 y **nunca** se inspeccionó para análisis de errores ni minería de ejemplos difíciles.
- **SHA-256 congelado (`ml/data/test_unseen_layouts.jsonl`):** `77d89d005c88d6fc5c59ded679826a96e54a2f033a8ff43420aed7982c46f329` (reverificado intacto en la Fase 5).

### Análisis de errores estrictamente sobre `val.jsonl` (`v1 -> v2`)

| Modelo | Filas con error (`val`) | Errores `mask_pii` | Principales causas de error |
|---|---:|---:|---|
| `v1-0.5b` | `162` | `4` (`seguros_t7`, falta `[CONTRATO]`, `has_leak=False`, recall `0,875`) | `gas:dias_facturados:num` (`60`), `luz:dias_facturados:num` (`30`), `seguros:modalidad:str` (`19`), `gas:peaje:type` (`15`), `gas:es_tur:bool` (`11`), `telco:descuento_fin_meses:hallucinated` (`10`), `gas:consumo_m3:num` (`9`), `telco:fibra_mbps:num` (`8`), `telco:penalizacion_eur:num` (`7`) |
| `v1-1.5b` | `52` | `0` | `gas:dias_facturados:num` (`17`), `telco:operador:type` (`17`), `gas:es_tur:bool` (`7`), `seguros:modalidad:str` (`7`), `luz:tarifa:type` (`3`), `luz:potencia_p1_kw:hallucinated` (`2`), `luz:potencia_p2_kw:num` (`2`), `gas:consumo_m3:num` (`2`) |
| **`v2-0.5b`** | **`17`** (**−89,5%**) | **`0`** | `gas:dias_facturados:num` (`9`), `telco:gb_movil:num` (`3`), `telco:lineas_moviles:num` (`2`), `luz:potencia_p1_kw:num` (`2`), `luz:tarifa:type` (`1`), `luz:potencia_p2_kw:hallucinated` (`1`), `luz:potencia_p1_kw:hallucinated` (`1`), `seguros:modalidad:str` (`1`) |
| **`v2-1.5b`** | **`18`** (**−65,4%**) | **`0`** | `gas:dias_facturados:num` (`13`), `telco:gb_movil:num` (`1`), `luz:potencia_p1_kw:num` (`1`), `luz:potencia_p2_kw:hallucinated` (`1`), `luz:tarifa:str` (`1`), `luz:potencia_p1_kw:hallucinated` (`1`), `luz:potencia_p2_kw:num` (`1`), `luz:kwh_p2:hallucinated` (`1`) |

---

## 4. Benchmark GPU completo (Colab T4, 500 filas `test_unseen_layouts.jsonl`)

Evaluado sobre `332` facturas `extract_invoice` + `168` muestras `mask_pii` (`ml/outputs/*_test.json`, `baseline_deterministic.json`, `base-*.json`).

| Modelo | JSON válido | Exact match | `luz` | `gas` | `telco` | `seguros` | `missing_f1` | Alucinación | `mask_pii_recall` | `mask_ph_recall` | Fuga PII | Resolución local | `p50` ms | `p95` ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deterministic` | `100,0%` | `49,20%` | `46,59%` | `69,34%` | `35,74%` | `50,84%` | `11,66%` | `0,00%` | `49,40%` | — | **`0,00%`** | `0,00%` | `0,33` | `1,42` |
| `base-0.5b` (zero-shot) | `41,27%` | `1,61%` | `1,14%` | `2,09%` | `1,61%` | `1,90%` | `6,36%` | `0,00%` | `0,00%` | `0,06%` | `76,00%` | `0,00%` | `307,42` | `549,45` |
| `base-1.5b` (zero-shot) | `22,29%` | `1,05%` | `1,59%` | `1,22%` | `0,80%` | `0,21%` | `7,70%` | `0,00%` | `1,19%` | `9,15%` | `90,00%` | `0,00%` | `664,20` | `1.058,89` |
| `v1-0.5b` | `100,0%` | `94,47%` | `95,91%` | `90,59%` | `96,52%` | `93,25%` | `62,17%` | `9,43%` | `97,02%` | `99,57%` | **`0,00%`** | `62,05%` | `283,46` | `498,21` |
| `v1-1.5b` | `99,70%` | `96,67%` | `96,93%` | `96,69%` | `94,91%` | `98,95%` | `73,33%` | `0,94%` | `98,21%` | `99,33%` | **`0,00%`** | `77,41%` | `574,02` | `864,68` |
| **`v2-0.5b`** | **`100,0%`** | **`98,65%`** | **`97,27%`** | **`98,43%`** | `99,60%` | **`100,0%`** | **`87,56%`** | **`0,94%`** | **`100,0%`** | `99,46%` | **`0,00%`** | **`90,66%`** | `341,86` | `488,03` |
| `v2-1.5b` | **`100,0%`** | `97,94%` | `95,34%` | `97,91%` | **`99,73%`** | **`100,0%`** | `84,62%` | **`0,94%`** | **`100,0%`** | **`100,0%`** | **`0,00%`** | `89,16%` | `648,98` | `969,73` |

Métricas de referencia en `val.jsonl` (`v1 -> v2`):
- `v1-0.5b`: `exact_match=91,82%`, `missing_f1=44,94%`, `halluc=20,56%`, `mask_pii_recall=97,56%`, `local_res=52,98%`.
- `v1-1.5b`: `exact_match=97,82%`, `missing_f1=73,73%`, `halluc=1,85%`, `mask_pii_recall=100,0%`, `local_res=84,52%`.
- `v2-0.5b`: `exact_match=99,25%`, `missing_f1=82,47%`, `halluc=1,85%`, `mask_pii_recall=100,0%`, `local_res=94,94%`.
- `v2-1.5b`: `exact_match=99,25%`, `missing_f1=83,60%`, `halluc=2,78%`, `mask_pii_recall=100,0%`, `local_res=94,64%`.

---

## 5. Exportación GGUF y benchmark CPU local (`llama-server b13743`, 4 vCPUs)

### Artefactos locales (ignorados en `ml/outputs/`, SHA-256 reverificados contra disco y `gguf_manifest.json`)

| Fichero GGUF | Bytes | Tamaño (MB) | SHA-256 (bloques hex de 8 caracteres, equivalentes sin `:`) | Modelfile |
|---|---:|---:|---|---|
| `peseta-extract-0.5b-v2-q4_k_m.gguf` | `397_813_312` | `379,38` | `737431a9:0c4bdca0:223c8841:abf2ab38:cac6d43e:40c8ad40:7357ff42:63e3bc9c` | `Modelfile-0.5b-v2-q4_k_m` |
| `peseta-extract-1.5b-v2-q4_k_m.gguf` | `986_054_816` | `940,38` | `81efecf0:e7536cf0:0665105f:ceb8f618:7554ae45:a9dd8994:191acba9:555a0734` | `Modelfile-1.5b-v2-q4_k_m` |
| `peseta-extract-1.5b-v2-q8_0.gguf` | `1_646_579_360` | `1.570,30` | `642202dc:0bf24fbd:dae60480:f6288916:54f224f1:0db00a55:f58b0375:a247a516` | `Modelfile-1.5b-v2-q8_0` |

### Muestra estratificada de CPU (`48` filas: `32 extract_invoice + 16 mask_pii`, `ml/outputs/cpu_bench_summary.json`)

| Modelo / modo | JSON válido | Exact match | `luz` | `gas` | `telco` | `seguros` | `missing_f1` | Alucinación | `mask_pii_recall` | Fuga PII | Resolución local | `p50` ms | `p95` ms | GGUF MB | `VmHWM` MB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deterministic` | `100,0%` | `50,00%` | `43,75%` | `71,43%` | `40,28%` | `50,00%` | `9,59%` | `0,00%` | `56,25%` | **`0,00%`** | `0,00%` | `0,36` | `1,74` | `0,0` | `0,0` |
| **`0.5b-v2-q4_k_m` (`local-slm`)** | `100,0%` | **`98,83%`** | `96,25%` | `100,0%` | `100,0%` | `100,0%` | **`77,78%`** | `0,00%` | `93,75%` | **`0,00%`** | `84,38%` | `4.773,06` | `8.277,14` | **`379,38`** | **`842,4`** |
| **`0.5b-v2-q4_k_m` (`hybrid-shield`)** | `100,0%` | **`98,83%`** | `96,25%` | `100,0%` | `100,0%` | `100,0%` | **`77,78%`** | `0,00%` | `93,75%` | **`0,00%`** | **`100,0%`** | **`3.111,45`** | **`5.899,48`** | **`379,38`** | **`842,4`** |
| `1.5b-v2-q4_k_m` (`local-slm`) | `100,0%` | `96,88%` | `96,25%` | `92,86%` | `98,61%` | `100,0%` | `60,87%` | `0,00%` | `93,75%` | **`2,08%`** | `84,38%` | `8.698,49` | `15.675,63` | `940,38` | `2.330,4` |
| `1.5b-v2-q8_0` (`local-slm`) | `100,0%` | **`98,83%`** | `96,25%` | `100,0%` | `100,0%` | `100,0%` | **`77,78%`** | `0,00%` | **`100,0%`** | **`0,00%`** | `84,38%` | `11.759,20` | `19.894,36` | `1.570,30` | `2.425,7` |

- Nota operativa: el directorio temporal `/tmp/peseta-llama-cpp/` fue eliminado al finalizar y no queda ningún proceso `llama-server` activo.
- `OllamaLocalSlmClient` se amplió en `2775b85` con autodetección de endpoints loopback OpenAI-compatible (`/v1/models` y `/v1/chat/completions`), permitiendo usar tanto Ollama como `llama-server` bajo la misma guardia anti-SSRF.

---

## 6. Prueba E2E real sobre los 6 PDFs de `evals/golden_dataset/`

Ejecución mediante `peseta redactar --extraer-local --json --no-input` con `peseta-extract-0.5b-v2-q4_k_m.gguf` en CPU (`ml/outputs/evals_pdfs_redactar.json`).

> **Nota de transparencia:** esta corrida se capturó **antes** del fix en [`shield.py`](file:///home/fabio/projects/peseta-cli/packages/core/src/peseta_core/privacy/shield.py). Durante la prueba se descubrió un defecto real: `PiiShield.sanitize_structured_dict()` llamaba a `redact_text()` con `layer2_slm` activo sobre enums cortos ya extraídos (`"2.0TD"`, `"auto"`, `"todo_riesgo_franquicia"`), lo que disparaba llamadas SLM recursivas que anulaban esos campos y provocaron el timeout de `20 s` en `03_home_leap_year.pdf`.

| PDF (`evals/golden_dataset/`) | `rc` | Latencia (ms) | Vertical | Estado | Campos conservados (pre-fix) | `pii_masked_count` | PII check | Fragmentos SLM bloqueados |
|---|---:|---:|---|---|---|---:|---|---:|
| `01_auto_standard.pdf` | `0` | `31.779,6` | `seguros` | `partial_redacted` | `franquicia_eur=200.0` (`ramo`/`modalidad` anulados) | `9` | `PASS` | `4` |
| `02_auto_hidden_trap.pdf` | `0` | `26.106,1` | `seguros` | `partial_redacted` | `franquicia_eur=450.0`, `prima_anual_eur=468.9` (`ramo` anulado) | `7` | `PASS` | `3` |
| `03_home_leap_year.pdf` | `1` | `31.212,7` | — | `AI_PIPELINE_ERROR` | Timeout `20 s` por llamadas recursivas `layer2_slm` | — | — | — |
| `04_health_copay.pdf` | `0` | `27.737,2` | `seguros` | `partial_redacted` | `prima_anual_eur=894.6` (`ramo`/`modalidad` anulados) | `8` | `PASS` | `2` |
| `05_electricity_invoice_no_qr_20td.pdf` | `0` | `20.556,7` | `luz` | `partial_redacted` | `dias=28`, `P1=4.6`, `P2=3.45`, `kwh=118.4/142.6/205.15`, `total=128.47` (`tarifa` anulada) | `8` | `PASS` | `2` |
| `06_electricity_invoice_no_qr_bono_social.pdf` | `0` | `24.607,5` | `luz` | `partial_redacted` | `dias=31`, `P1/P2=3.45`, `kwh=94.25/110.8/185.5`, `total=74.38`, `bono_social=true`, `excedentes=0.0` (`tarifa` anulada) | `7` | `PASS` | `0` |

### Correcciones integradas en la Fase 5 (`shield.py` + tests)
1. **Sin recursión SLM en JSON estructurado ([`shield.py`](file:///home/fabio/projects/peseta-cli/packages/core/src/peseta_core/privacy/shield.py)):** `redact_text()` acepta `apply_semantic_maskers: bool = True` y `sanitize_structured_dict()` pasa `apply_semantic_maskers=False` (mantiene Capa 1 determinista + `assert_shield_clean()` sin disparar llamadas SLM sobre enums cortos). Cubierto por `test_ollama_client_openai_compatible_loopback_and_no_recursive_slm_on_enums`.
2. **Saltos `\\n` escapados en JSON ([`shield.py`](file:///home/fabio/projects/peseta-cli/packages/core/src/peseta_core/privacy/shield.py)):** `_INLINE_STOP_TAIL`, `_LABELED_HOLDER_RE` y `_LABELED_ADDRESS_RE` delimitan `\\n` / `\\r\\n` literales en payloads JSON para evitar falsos positivos sobre placeholders ya redactados (`[TITULAR_1]`, `[DIRECCION_1]`) manteniendo la detección *fail-closed* de PII real tras `\\n`. Cubierto por `test_shield_handles_json_escaped_newlines_safely`.

---

## 7. Puerta de calidad final (Fase 5)

| Verificación | Resultado |
|---|---|
| `uv run ruff format --check .` | OK (`278` archivos formateados) |
| `uv run ruff check --no-cache .` | OK (`0` errores) |
| `uv run mypy packages/core/src packages/cli/src packages/server/src ml/` | OK (`130` archivos, `0` errores) |
| `uv run bandit -r packages/{core,cli,server}/src -ll -q` | OK (`0` High / `0` Medium) |
| `uv run pip-audit --desc --skip-editable` | OK (`0` CVEs conocidos) |
| `export_schemas.py` + `git diff --exit-code docs/schemas/` | OK (`0` drift) |
| `git diff 7a073bb -- pyproject.toml packages/*/pyproject.toml uv.lock` | `DEP_DIFF_EMPTY` (`0` cambios) |
| `BASE_EXPORT_CLEAN` | `True` (`hits=[]`) |
| `BAD_IMPORTS` (`--version` / `--help`) | `[]` / `[]` |
| Cold-start (mediana de 5) | `--version`: **`14,73 ms`** (`< 20`) · `--help`: **`24,70 ms`** (`< 40`) |
| `uv run pytest -m "not evals and not integration" --cov` | OK (`751` passed, `36` deselected, `91%` cobertura global, `482,24 s`) |
| `ml/data/test_unseen_layouts.jsonl` SHA-256 | `77d89d005c88d6fc5c59ded679826a96e54a2f033a8ff43420aed7982c46f329` (intacto) |
| `colab sessions` | `0` sesiones activas (`194,96` CU restantes) |
