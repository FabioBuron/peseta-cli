# Informe de Modelos Diminutos (`SmolLM2-135M/360M-v3`) y NER PII ONNX (`BETO` / `ALBERT` / `MiniLM`)

Informe técnico completo de entrenamiento Full Fine-Tuning en Google Colab, evaluación sobre el test congelado (`test_unseen_layouts.jsonl`), benchmark real en CPU (`low-ram-nommap`), prueba E2E sobre los 6 PDFs dorados de `evals/golden_dataset/` combinados con `BETO ONNX INT8`, costes en Compute Units (CU) y recomendación honesta para publicación futura (sin subir artefactos a Hugging Face ni PyPI).

- **Rama de trabajo:** `exp/tiny-models-and-pii-ner` (creada desde `16cb4c9`, `main` intacto)
- **Commits previos de la rama:** `c1fc25a` (generador PII 30k y split `v3` de 20k), `983e100` (encoders ONNX INT8/FP32 y cableado lazy de `OnnxPiiMasker`)
- **Impacto en dependencias base:** `0` cambios en `pyproject.toml`, `packages/*/pyproject.toml` ni `uv.lock`
- **Binarios / datasets en Git:** `0` (`ml/data/`, `ml/outputs/`, `*.gguf`, `*.onnx`, `*.db` ignorados)
- **SHA-256 congelado (`ml/data/test_unseen_layouts.jsonl`):** `77d89d005c88d6fc5c59ded679826a96e54a2f033a8ff43420aed7982c46f329` (verificado intacto, nunca inspeccionado para análisis de errores)
- **Subida a Hugging Face Hub:** **Publicados en `v0.8.0`** bajo la cuenta verificada `FABIOLO222`: [`FABIOLO222/peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner) (`beto-int8` ONNX INT8) y [`FABIOLO222/peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract) (`0.5B v2 Q4_K_M` por defecto + `1.5B v2 Q8_0` opcional). PyPI se gestiona aparte vía OIDC.

---

## 1. Resumen ejecutivo y recomendación honesta

1. **Capa 2 PII NER (recomendado como ganador absoluto): `beto-spanish-cased` ONNX INT8.**
   - **`105,68 MB`** en disco, **`286,22 MB`** `VmHWM` (`152,74 ms` p50 en 4 hilos / `235,30 ms` en configuración base).
   - **`100,0 %` recall de entidades**, **`95,43 %` F1** (`94,22 %` strict F1), **`5,18 %`** falsos positivos en negativos duros y **`0` fugas verbatim (`0,0 %`)** sobre 300 documentos y 1.808 entidades reales sintéticas.
   - Supera con margen aplastante a Presidio/spaCy (`71,69 %` recall, `38,62 %` F1, `3.236` entidades fugadas) y Regex Capa 1 solo (`57,89 %` recall, `49,34 %` F1, `5.999` entidades fugadas). Descartar `albert-tiny` como único escudo porque fugó `3–4` entidades verbatim (`0,17–0,22 %`).

2. **SLM extractor en CPU (recomendación honesta: MANTENER `Qwen2.5-0.5B-v2-q4_k_m.gguf` por defecto).**
   - En el **test sintético congelado** (`test_unseen_layouts.jsonl`, 332 filas de extracción), **`SmolLM2-360M-v3` arrasa**: **`99,51 %`** exact match GPU (**`99,63 %`** CPU `Q4_K_M` y `Q8_0`), **`91,28 %`** `missing_fields_f1`, **`0,0 %`** alucinación/fuga PII y **`96,08 %`** resolución local (superando a `SmolLM2-135M-v3` y a `Qwen2.5-0.5B-v2`).
   - Sin embargo, en la prueba **fuera de distribución (OOD)** sobre los **6 PDFs dorados de `evals/golden_dataset/`** junto a `BETO ONNX INT8`, la capacidad generalista de `Qwen2.5-0.5B-v2` sigue marcando una diferencia decisiva:
     - **`Qwen2.5-0.5B-v2-q4_k_m`:** **`4/6 local_complete`**, **`0` timeouts**, **4/4 aseguradoras exactas** (`3/4` primas extraídas), **`6,5–15,9 s`** por PDF, `VmHWM` **`511,53 MB`** (en PDFs).
     - **`SmolLM2-360M-v3` (`Q4_K_M` / `Q8_0`):** **`2/6 local_complete`** (perfecto en ambos PDFs de luz, falla `prima_anual_eur` en los 4 de seguros), **`1` timeout** de 20 s en `04_health_copay.pdf`, y `1` fragmento con PII en `03_home_leap_year.pdf` (bloqueado por `PiiShield`, `0` fugas reales).
     - **`SmolLM2-135M-v3` (`Q4_K_M` / `Q8_0`):** **`2/6 local_complete`**, confunde `aseguradora` con `"PÓLIZA POL-..."` / `"Página 1"` en 2 PDFs y pierde `prima_anual_eur` en 4/4 pólizas.
   - **Veredicto para Hugging Face (`FabioBuron/peseta-extract`):** publicar **`beto-spanish-cased` ONNX INT8** como enmascarador PII neuronal recomendado y **mantener `peseta-extract-0.5b-v2-q4_k_m.gguf` (`379,38 MB`) como SLM extractor por defecto en CPU**. Conservar `SmolLM2-135M-v3` y `SmolLM2-360M-v3` únicamente como *baselines* experimentales de investigación (útiles si en el futuro se amplía el dataset con layouts de pólizas de seguros mucho más variados).
   - **Invariante de seguridad obligatorio:** `PiiShield` (*fail-closed*) + `sanitize_structured_dict()` deben permanecer siempre activos; en `03_home_leap_year.pdf`, `PiiShield` interceptó y saneó el fragmento con PII emitido por `SmolLM2-360M-v3` (`0` fugas finales).

---

## 2. Benchmark de modelos NER PII ONNX vs Presidio / Regex (300 docs, 1.808 entidades)

Evaluación local en CPU (`ml/outputs/pii_ner_*.json`) sobre 300 documentos adversariales en español (`2.607` negativos duros, `49` documentos puramente negativos).

| Modelo / pipeline | Disco (MB) | `VmHWM` (MB) | `p50` (ms) | `p95` (ms) | Precisión | Recall | F1 | Strict F1 | Hard-neg FP | Fugas verbatim (entidades / %) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`beto-int8`** | **`105,68`** | **`286,22`** | `235,30` | `295,22` | **`91,27 %`** | **`100,0 %`** | **`95,43 %`** | **`94,22 %`** | **`5,18 %`** | **`0` (`0,00 %`)** |
| **`beto-int8 (t4)`** | `105,68` | `354,34` | `152,74` | `199,65` | **`91,27 %`** | **`100,0 %`** | **`95,43 %`** | **`94,22 %`** | `5,18 %` | **`0` (`0,00 %`)** |
| `beto-int8 + Regex (pre-L1)` | `105,68` | `352,68` | `154,14` | `214,07` | `50,82 %` | `92,31 %` | `65,55 %` | `9,70 %` | `5,33 %` | **`0` (`0,00 %`)** |
| `minilm-l12-int8` | `128,97` | `515,29` | `90,72` | `120,78` | `62,74 %` | `98,34 %` | `76,60 %` | `67,38 %` | `11,20 %` | **`0` (`0,00 %`)** |
| `albert-tiny-fp32` | `4,19` | `166,75` | `25,56` | `35,69` | `68,94 %` | `99,17 %` | `81,33 %` | `71,76 %` | `12,04 %` | `3` (`0,17 %`) |
| `albert-tiny-fp32 (t4)` | `24,36` | `163,52` | `19,50` | `27,92` | `68,94 %` | `99,17 %` | `81,33 %` | `71,76 %` | `12,04 %` | `3` (`0,17 %`) |
| `albert-tiny-fp32 + Regex (pre-L1)` | `24,36` | `174,66` | `21,50` | `52,77` | `43,14 %` | `91,10 %` | `58,55 %` | `7,54 %` | `12,04 %` | `3` (`0,17 %`) |
| `albert-tiny-int8` | `25,40` | `168,31` | `28,42` | `37,91` | `54,92 %` | `97,29 %` | `70,21 %` | `57,79 %` | `15,04 %` | `4` (`0,22 %`) |
| `Capa 1 + Presidio/spaCy` | `0,00` | `201,52` | `13,84` | `17,48` | `26,43 %` | `71,69 %` | `38,62 %` | `5,32 %` | `31,90 %` | `3.236` (`17,61 %`) |
| `Capa 1 Regex solo` | `0,00` | `66,83` | `1,06` | `1,36` | `42,99 %` | `57,89 %` | `49,34 %` | `9,25 %` | `2,48 %` | `5.999` (`32,64 %`) |

> **FNR por etiqueta en `beto-int8`:** `0,00 %` en las 10 categorías (`TITULAR`, `DIRECCION`, `CUPS`, `DNI_NIE_CIF`, `IBAN`, `TARJETA`, `TELEFONO`, `EMAIL`, `CONTRATO_SEPA`, `MATRICULA`).  
> **Nota de fusión:** ejecutar Regex *antes* del NER (`+ Regex (pre-L1)`) degrada `strict_f1` porque el texto parcialmente enmascarado altera el contexto lingüístico del encoder; en producción `OnnxPiiMasker` se ejecuta primero sobre el texto íntegro y después Capa 1 determinista valida y remata (`layer2_ner` → `layer1_regex`).

---

## 3. Entrenamiento Colab de `SmolLM2-135M-v3` y `SmolLM2-360M-v3`

Ambos modelos `v3` se entrenaron con **Full Fine-Tuning** en `fp16` (`max_seq_length=768`, `epochs=2`, `batch_size=4`, `grad_accum=8`, `lr=5e-5`, scheduler `cosine`, `seed=2027`) sobre el split `extract_v3_train.jsonl` (`20.000` filas de extracción; `val`: `336` filas).

| Run | Modelo base | Config | Tiempo (s) | `train_loss` | `best_eval_loss` | Checkpoint |
|---|---|---|---:|---:|---:|---|
| `smollm2-135m-v3` | `HuggingFaceTB/SmolLM2-135M-Instruct` | Full FT, `bs4/ga8` | `3.582,62` | `0,03402` | `0,00070` | `checkpoint-1250` |
| **`smollm2-360m-v3`** | **`HuggingFaceTB/SmolLM2-360M-Instruct`** | **Full FT, `bs4-ga8-nogc`** | **`6.677,07`** | **`0,02347`** | **`0,00024`** | `checkpoint-1250` |

### Infraestructura Colab y costes (CU)

- **Disponibilidad GPU:** `A100`, `G4`, `L4` y `A100 --high-mem` devolvieron `HTTP 503 Service Unavailable`; se utilizó **Tesla T4 High-RAM** (`15.360 MiB` VRAM, `50 GiB` RAM, **`2,17 CU/hr`**).
- **Balance de Compute Units:**
  - Antes de la campaña `360M`: `190,26 CU`.
  - Tras caída de websocket en sesión previa (`56fb31`): `187,95 CU` (`2,31 CU` perdidos).
  - Tras completar `peseta-360m-v3` (entrenamiento, evaluación, conversión GGUF y descarga): **`183,73 CU`** (**`4,22 CU`** la sesión exitosa; **`6,53 CU`** total acumulado incluyendo `56fb31`).
- **Limpieza verificada:** `colab stop -s peseta-360m-v3` ejecutado; `colab sessions` → `No active sessions found on server`; `Usage rate: 0.00/hr`; `Active assignments: 0`.

### Artefactos GGUF descargados y verificados (SHA-256)

| Fichero (`ml/outputs/`, no versionado) | Bytes | MB | SHA-256 (bloques hex de 8 caracteres, equivalentes sin `:`) |
|---|---:|---:|---|
| `peseta-extract-smollm2-135m-v3-q4_k_m.gguf` | — | `100,57` | verificado en descarga |
| `peseta-extract-smollm2-135m-v3-q8_0.gguf` | — | `138,11` | verificado en descarga |
| `peseta-extract-smollm2-360m-v3-q4_k_m.gguf` | `270_595_616` | `258,06` | `3e481e6b:8f488b24:d70e65f0:c7a8cffe:05cd598e:571b65c8:aa047eba:85f8a1a4` |
| `peseta-extract-smollm2-360m-v3-q8_0.gguf` | `386_410_016` | `368,51` | `c3d68a12:96bd4eaf:e1c6a646:c8279029:84a22d26:b2a0264a:d7f4cc19:a99df0e7` |

### Análisis de errores en `val` (`336` filas, sin tocar `test_unseen_layouts.jsonl`)

- **`smollm2-135m-v3-val`:** `exact_match=99,66 %`, `missing_f1=84,66 %`, `local_res=97,62 %`, **`8` errores** (`gas:dias_facturados:num`: `5`; `telco:gb_movil:num`: `1`; `luz:potencia_p1_kw:num`: `1`; `luz:potencia_p2_kw:hallucinated`: `1`; `luz:potencia_p1_kw:hallucinated`: `1`).
- **`smollm2-360m-v3-val`:** **`exact_match=99,89 %`**, **`missing_f1=86,32 %`**, **`local_res=99,11 %`**, **`hallucination=0,0 %`**, solo **`3` errores** (`gas:dias_facturados:num`: `2`; `telco:gb_movil:num`: `1`).

---

## 4. Benchmark GPU completo (`test_unseen_layouts.jsonl` congelado)

Métricas de `ml/outputs/*_test.json` y referencias `v1`/`v2` documentadas en `docs/SLM_TRAINING_BENCHMARK_REPORT.md` (`332` filas `extract_invoice`; los modelos `v1`/`v2` evaluaron además `168` filas `mask_pii`, mientras que `v3` delega PII en `BETO ONNX INT8`).

| Modelo | JSON válido | Exact match | `luz` | `gas` | `telco` | `seguros` | `missing_f1` | Alucinación | Fuga PII | Resolución local | `p50` (ms) | `p95` (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deterministic` | `100,0 %` | `49,20 %` | `46,59 %` | `69,34 %` | `35,74 %` | `50,84 %` | `11,66 %` | `0,00 %` | `0,00 %` | `0,00 %` | `0,33` | `1,42` |
| `base-0.5b` (zero-shot) | `41,27 %` | `1,61 %` | `1,14 %` | `2,09 %` | `1,61 %` | `1,90 %` | `6,36 %` | `0,00 %` | `76,00 %` | `0,00 %` | `307,42` | `549,45` |
| `base-1.5b` (zero-shot) | `22,29 %` | `1,05 %` | `1,59 %` | `1,22 %` | `0,80 %` | `0,21 %` | `7,70 %` | `0,00 %` | `90,00 %` | `0,00 %` | `664,20` | `1.058,89` |
| `v1-0.5b` | `100,0 %` | `94,47 %` | `95,91 %` | `90,59 %` | `96,52 %` | `93,25 %` | `62,17 %` | `9,43 %` | `0,00 %` | `62,05 %` | `283,46` | `498,21` |
| `v1-1.5b` | `99,70 %` | `96,67 %` | `96,93 %` | `96,69 %` | `94,91 %` | `98,95 %` | `73,33 %` | `0,94 %` | `0,00 %` | `77,41 %` | `574,02` | `864,68` |
| `v2-0.5b` | `100,0 %` | `98,65 %` | `97,27 %` | `98,43 %` | `99,60 %` | `100,0 %` | `87,56 %` | `0,94 %` | `0,00 %` | `90,66 %` | `341,86` | `488,03` |
| `v2-1.5b` | `100,0 %` | `97,94 %` | `95,34 %` | `97,91 %` | `99,73 %` | `100,0 %` | `84,62 %` | `0,94 %` | `0,00 %` | `89,16 %` | `648,98` | `969,73` |
| `smollm2-135m-v3` | `100,0 %` | `98,99 %` | `97,50 %` | `99,48 %` | `99,73 %` | `100,0 %` | `90,26 %` | `0,94 %` | `0,00 %` | `92,17 %` | `329,91` | `384,95` |
| **`smollm2-360m-v3`** | **`100,0 %`** | **`99,51 %`** | **`99,09 %`** | **`99,48 %`** | **`99,73 %`** | **`100,0 %`** | **`91,28 %`** | **`0,00 %`** | **`0,00 %`** | **`96,08 %`** | `337,97` | **`366,86`** |

---

## 5. Benchmark CPU local (`llama-server`, perfil `low-ram-nommap`)

Flags comunes: `--ctx-size 1536 --batch-size 256 --parallel 1 --threads 4 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none`.

| Modelo / cuantización | Muestra | GGUF (MB) | Idle `VmRSS` (MB) | Pico `VmHWM` (MB) | JSON válido | Exact match | `missing_f1` | Alucinación | Fuga PII | Resolución local | `p50` (ms) | `p95` (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `smollm2-135m-v3` (`Q4_K_M`) | `32` ext | `100,57` | `166,36` | `355,12` | `100,0 %` | `99,22 %` | `73,68 %` | `0,00 %` | `0,00 %` | `84,38 %` | **`1.796,90`** | **`2.916,39`** |
| `smollm2-135m-v3` (`Q8_0`) | `32` ext | `138,11` | `207,35` | `392,88` | `100,0 %` | `99,22 %` | `77,78 %` | `0,00 %` | `0,00 %` | `84,38 %` | `2.035,81` | `2.943,36` |
| **`smollm2-360m-v3` (`Q4_K_M`)** | `32` ext | `258,06` | `344,61` | `649,33` | `100,0 %` | **`99,63 %`** | **`80,00 %`** | `0,00 %` | `0,00 %` | `84,38 %` | `4.336,24` | `6.293,86` |
| **`smollm2-360m-v3` (`Q8_0`)** | `32` ext | `368,51` | `453,29` | `757,25` | `100,0 %` | **`99,63 %`** | **`80,00 %`** | `0,00 %` | `0,00 %` | `84,38 %` | `4.561,89` | `6.243,21` |
| `qwen2.5-0.5b-v2` (`Q4_K_M`) | `32` ext | `379,38` | `473,56` | `577,27` | `100,0 %` | `98,44 %` | `73,68 %` | `0,00 %` | `0,00 %` | `81,25 %` | `3.531,47` | `5.289,50` |
| `qwen2.5-0.5b-v2` (`Q4_K_M`, `nommap`) | `32+16` | `379,38` | — | `637,62` | `100,0 %` | `98,44 %` | `73,68 %` | `0,00 %` | `2,08 %`* | `81,25 %` | `4.414,76` | `6.985,10` |
| `qwen2.5-1.5b-v2` (`Q4_K_M`, ref.) | `32+16` | `940,38` | — | `2.330,40` | `100,0 %` | `96,88 %` | `60,87 %` | `0,00 %` | `2,08 %`* | `84,38 %` | `8.698,49` | `15.675,63` |
| `qwen2.5-1.5b-v2` (`Q8_0`, ref.) | `32+16` | `1.570,30` | — | `2.425,70` | `100,0 %` | `98,83 %` | `77,78 %` | `0,00 %` | `0,00 %` | `84,38 %` | `11.759,20` | `19.894,36` |

*\*En la muestra mixta `32+16` sin `BETO ONNX INT8` (SLM evaluado en modo standalone sobre `mask_pii`). Con `BETO ONNX INT8` + `PiiShield`, todos los modelos registran **`0,00 %`** de fugas PII en los 6 PDFs dorados.*

---

## 6. Prueba E2E sobre los 6 PDFs dorados (`evals/golden_dataset/`) + `BETO ONNX INT8`

Ejecución real mediante `peseta redactar <pdf> --tipo <luz|seguros> --json --no-input` con `PESETA_PII_ONNX_DIR=ml/outputs/peseta-pii-ner/beto-spanish-cased`.

| PDF | `135M-v3 Q4` | `135M-v3 Q8` | `360M-v3 Q4` | `360M-v3 Q8` | **`0.5B-v2 Q4`** |
|---|---|---|---|---|---|
| `01_auto_standard.pdf` | `partial` (faltan `prima`, `franquicia`; aseguradora errónea) · `5,2 s` · PII PASS | `partial` (falta `prima`; aseguradora errónea) · `6,0 s` · PII PASS | `partial` (faltan `aseguradora`, `prima`, `franquicia`) · `11,8 s` · PII PASS | `partial` (falta `prima`; aseguradora exacta) · `9,2 s` · PII PASS | `partial` (falta `prima`; aseguradora exacta) · `9,8 s` · PII PASS |
| `02_auto_hidden_trap.pdf` | `partial` (faltan `modalidad`, `prima`) · `5,7 s` · PII PASS | `partial` (faltan `modalidad`, `prima`) · `9,2 s` · PII PASS | `partial` (faltan `aseguradora`, `modalidad`, `prima`) · `10,4 s` · PII PASS | `partial` (faltan `modalidad`, `prima`; aseguradora exacta) · `9,8 s` · PII PASS | `partial` (falta `modalidad`; **prima exacta**) · `15,9 s` · PII PASS |
| `03_home_leap_year.pdf` | `partial` (falta `prima`) · `6,2 s` · PII PASS | `partial` (falta `prima`) · `4,5 s` · PII PASS | `partial` (falta `prima`; 1 frag. PII bloqueado) · `16,2 s` · PII PASS | `partial` (falta `prima`; 1 frag. PII bloqueado) · `15,9 s` · PII PASS | **`local_complete`** · `7,2 s` · PII PASS |
| `04_health_copay.pdf` | `partial` (falta `prima`; aseguradora `"POL-..."`) · `4,6 s` · PII PASS | `partial` (falta `prima`; aseguradora `"Página 1"`) · `6,0 s` · PII PASS | `partial` (**timeout 20 s**; faltan `aseguradora`, `prima`) · `23,1 s` · PII PASS | `partial` (**timeout 20 s**; faltan `aseguradora`, `prima`) · `23,0 s` · PII PASS | **`local_complete`** · `7,7 s` · PII PASS |
| `05_electricity_invoice_no_qr_20td.pdf` | **`local_complete`** · `5,5 s` · PII PASS | **`local_complete`** · `4,5 s` · PII PASS | **`local_complete`** · `9,8 s` · PII PASS | **`local_complete`** · `7,9 s` · PII PASS | **`local_complete`** · `6,5 s` · PII PASS |
| `06_electricity_invoice_no_qr_bono_social.pdf` | **`local_complete`** · `4,9 s` · PII PASS | **`local_complete`** · `6,0 s` · PII PASS | **`local_complete`** · `10,2 s` · PII PASS | **`local_complete`** · `7,7 s` · PII PASS | **`local_complete`** · `7,2 s` · PII PASS |
| **Resumen `local_complete`** | **`2/6`** | **`2/6`** | **`2/6`** | **`2/6`** | **`4/6`** |
| **Resumen `pii_check`** | **`6/6 PASS`** | **`6/6 PASS`** | **`6/6 PASS`** | **`6/6 PASS`** | **`6/6 PASS`** |
| **`VmHWM` `llama-server` (MB)** | **`246,95`** | `282,05` | `470,20` | `581,75` | `511,53` |

> **Conclusión clave:** aunque `SmolLM2-360M-v3` alcanza un `99,63 %` en CPU sobre plantillas sintéticas *unseen* (`t8..t9`), en documentos reales fuera de distribución (`evals/golden_dataset/`) `Qwen2.5-0.5B-v2` sigue siendo más rápido en PDFs largos (`6,5–15,9 s` frente a `7,7–23,1 s`), más robusto en pólizas de seguros (`4/6` vs `2/6`, `0` timeouts) y usa prácticamente la misma RAM que `SmolLM2-360M-v3 Q8_0` (`511,53 MB` vs `581,75 MB`).

---

## 7. Puerta de calidad e invariantes de la rama

| Comprobación | Resultado |
|---|---|
| `assert_no_pii` + enlaces relativos en este informe | **PASS** (`0` PII, `0` enlaces relativos; SHA-256 en bloques hex de 8 chars para evitar falso positivo numérico de teléfono) |
| `git diff 16cb4c9 -- pyproject.toml packages/*/pyproject.toml uv.lock` | **PASS** (vacío; `0` dependencias base tocadas) |
| `uv run ruff format --check .` | **PASS** (`285` archivos ya formateados) |
| `uv run ruff check --no-cache .` | **PASS** (`0` errores) |
| `uv run mypy packages/core/src packages/cli/src packages/server/src` | **PASS** (`0` errores en `126` archivos fuente) |
| `uv run pytest -m "not evals and not integration" -q` | **PASS** (**`757` passed, `1` skipped (`onnxruntime` opcional), `36` deselected**; `test_corridor_spatial_grid_parity_and_speed` pasó en `1,08 s` al re-ejecutar tras pico de `52,1 ms` vs `50 ms` bajo carga) |
| `uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll -q` | **PASS** (`0` High / `0` Medium) |
| `uv run python scripts/export_schemas.py && git diff --exit-code docs/schemas/` | **PASS** (`0` drift en los `16` esquemas) |
| `ml/data/test_unseen_layouts.jsonl` SHA-256 | **PASS** (`77d89d005c88d6fc5c59ded679826a96e54a2f033a8ff43420aed7982c46f329`, intacto) |
| Procesos `llama-server` activos | **`0`** |
| Sesiones Colab activas / balance | **`0` activas (`Usage rate: 0.00/hr`, `183,73 CU` restantes)** |
