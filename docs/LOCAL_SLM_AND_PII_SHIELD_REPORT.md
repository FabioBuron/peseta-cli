# Local-First SLM, Escudo PII Fail-Closed y Kit Colab (`feat/local-slm-and-pii-shield`)

Informe técnico de arquitectura, verificación de privacidad/seguridad, benchmark offline y guía rápida para entrenar `peseta-extract` en Google Colab desde CLI.

- **Rama base:** `feat/v0.7.3-tui-brand-and-skill` (`111dac8`)
- **Rama de trabajo:** `feat/local-slm-and-pii-shield` (`main` intacto en `8cf3a99`, `0` push, `0` tags)
- **Impacto en dependencias base:** `0` cambios en `pyproject.toml`, `packages/*/pyproject.toml` ni `uv.lock`

---

## 1. Arquitectura del Escudo PII *Fail-Closed*

### 1.1 Escudo textual en 2 capas (`packages/core/src/peseta_core/privacy/shield.py`)
Reutiliza `redact_pii()` sin duplicar validadores con checksum y añade reglas endurecidas para facturas españolas:

- **Capa 1 (siempre activa, cero deps extra):**
  - Identificadores validados por checksum (vía `redactor.py`): `CUPS`, `IBAN`, `DNI/NIE`, `CIF`, `MATRICULA`, `EMAIL` (respetando allowlist SAC corporativa) y `TELEFONO`.
  - **Tarjetas bancarias (`TARJETA`):** 13–19 dígitos con espacios/guiones validados por **Luhn** (`is_valid_luhn_card`).
  - **Contratos / pólizas / mandatos SEPA (`CONTRATO`):** etiquetas `Nº de contrato:`, `Póliza:`, `Mandato SEPA:`, `Nº cliente:`, etc., preservando la etiqueta y protegiendo códigos de tarifa (`2.0TD`, `RL.1`).
  - **Titular (`TITULAR`):** `Titular:`, `Cliente:`, `Nombre y apellidos:`, `Tomador del seguro:`, `Asegurado:` (excluyendo explícitamente `Inmueble asegurado:` y `Bien asegurado:` para no confundir domicilios con titulares).
  - **Direcciones postales (`DIRECCION`):** etiquetas (`Domicilio de suministro:`, `Dirección postal:`, `Inmueble asegurado:`) y vías españolas (`C/`, `Calle`, `Avda.`, `Pza.`, `Paseo`, `Ronda`, `Piso/Portal/Puerta`), preservando opcionalmente el código postal genérico de 5 dígitos (`01000–52999`) para determinar territorio fiscal.
- **Capa 2 (opcional vía protocolo `SemanticMasker`):**
  - Adaptador NER (`NerSemanticMaskerAdapter` para Presidio/spaCy cuando está instalado).
  - Adaptador SLM local (`SlmSemanticMaskerAdapter` en modo `mask_pii`).
  - Comprueba que Capa 2 nunca corrompa ni elimine placeholders previos de Capa 1.
- **Puerta bloqueante (`assert_shield_clean`):**
  - Re-evalúa `assert_no_pii()` y residuos Capa 1 (`find_shield_residuals()`).
  - Si persiste cualquier patrón sensible o falla una capa, lanza `PiiRedactionFailedError` (subclase de `PiiLeakError`) antes de enviar datos a ningún cliente externo.
- **Sanitización de JSON estructurado (`sanitize_structured_dict`):**
  - Inspecciona recursivamente cada clave y valor devuelto por el SLM local o el fallback, eliminando o redactando cualquier dato sensible antes de emitir la salida.

### 1.2 Redacción visual opaca (`packages/cli/src/peseta_cli/ai/image_shield.py`)
Imports 100% lazy (`PIL`, `pytesseract`, `pypdfium2`, `fitz`):

- Detecta cajas de palabras OCR (`OcrWordBox`) por línea y localiza spans PII mediante `find_shield_spans()`.
- Detecta códigos QR/barras opcionales y tapa todo código que **no** pertenezca exactamente al host oficial `comparador.cnmc.gob.es`.
- Dibuja rectángulos negros opacos `(0, 0, 0)` con margen de seguridad **`+4 px`**, elimina metadatos EXIF y escribe en archivo temporal con permisos **`0o600`**, eliminado automáticamente en el `finally` de `sanitized_image_context`.
- Re-verifica con segundo OCR (`verify_after_redact=True`) y `assert_shield_clean`; si falta OCR o motor gráfico en local, falla en cerrado (`PiiRedactionFailedError`) con mensaje accionable de instalación.

### 1.3 Pipeline híbrido local-first (`packages/cli/src/peseta_cli/ai/hybrid_extractor.py`)
1. **Extracción local:** QR CNMC / regex deterministas (`luz`, `gas`, `telco`, `seguros`) + `LocalSlmClient` opcional (`OllamaLocalSlmClient`).
   - **Guardia anti-SSRF (`validate_local_slm_url`):** restringe `PESETA_LOCAL_SLM_URL` estrictamente a loopback (`127.0.0.1`, `localhost`, `::1`), esquemas `http`/`https` y sin credenciales incrustadas.
   - Sanitiza la salida del SLM local con `sanitize_structured_dict()`.
2. **Auditoría de completitud y coherencia:** verifica campos obligatorios, rangos numéricos y coherencia (ej. `m3 * factor_conversion ≈ consumo_kwh` ±5%, `franquicia_eur > 0` en todo riesgo con franquicia). Si está completo -> `extractor_stage="local_complete"`, `llm_fallback_used=False`, `0` llamadas externas.
3. **Fallback seguro *fail-closed*:** ejecuta `PiiShield.redact_text(..., fail_closed=True)` y, en modo `--solo-enmascarar`/`--solo-local`/MCP, devuelve `{status: "partial_redacted", extracted_local, missing_fields, redacted_text, pii_masked_count, pii_verified_clean: true}`. Si existe fallback externo BYOK, vuelve a verificar `assert_shield_clean` sobre el texto y los campos locales justo antes de enviar **únicamente** `redacted_text`, `extracted_local` y `missing_fields`.

### 1.4 Exposición CLI (`peseta redactar` / alias oculto `peseta privacizar`)
- Subcomando lazy en `packages/cli/src/peseta_cli/redact_cmd.py`.
- Soporta `[--tipo auto|luz|gas|telco|seguros] [--extraer-local/--no-extraer-local] [--solo-local] [--salida <fichero>] [--json] [--no-input]`.
- Permisos `0o600` al escribir con `--salida`.
- `PiiRedactionFailedError` devuelve código de salida **`1`** y envelope JSON `PII_REDACTION_FAILED` en `stderr` con `--json` (precedencia explícita sobre `ValueError` -> código `2`).

---

## 2. Guía rápida en 3 pasos (Dataset → Colab → Ollama)

Todo el código y dependencias de ML viven aislados en `ml/` (`ml/requirements-colab.txt`), sin tocar los wheels PyPI.

1. **Generar el dataset sintético en local (`4.000` muestras, `0` PII real, splits disjuntos por layout):**
   ```bash
   uv run python ml/dataset_gen.py --samples 4000 --seed 42 --out ml/data
   ```
   Opcional para la rama VLM (`Qwen2.5-VL-3B-Instruct` / `SmolVLM` en entorno con Pillow):
   ```bash
   python ml/dataset_gen.py --samples 1200 --seed 42 --out ml/data_vlm --with-images --image-samples 400
   ```

2. **Lanzar fine-tuning Unsloth + QLoRA (4-bit) en Google Colab desde CLI / Drive:**
   - Notebooks nbformat-4 validados: `ml/colab/peseta_slm_finetune.ipynb` y `ml/colab/peseta_vlm_ocr_finetune.ipynb`.
   - O directamente por CLI en runtime GPU (T4 / L4 / A100):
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
   (`--model` admite `Qwen/Qwen2.5-1.5B-Instruct`, `Qwen/Qwen2.5-0.5B-Instruct` y `unsloth/gemma-3-1b-it`; `--push-to-hub` lee únicamente `HF_TOKEN` del entorno.)

3. **Cargar en Ollama y ejecutar el benchmark local:**
   ```bash
   ollama create peseta-extract -f ml/outputs/peseta-extract/Modelfile
   export PESETA_LOCAL_SLM_URL=http://127.0.0.1:11434
   export PESETA_LOCAL_SLM_MODEL=peseta-extract
   uv run python ml/eval_slm_vs_llm.py \
     --dataset ml/data/test_unseen_layouts.jsonl \
     --modes deterministic,local-slm,hybrid-shield
   ```

---

## 3. Resultados del benchmark offline (`test_unseen_layouts.jsonl`)

Generado con `ml/dataset_gen.py --samples 500 --seed 123` y evaluado con `ml/eval_slm_vs_llm.py --modes deterministic,hybrid-shield --mock-fallback` sobre 29 facturas de extracción con plantillas `t5`/`t6` excluidas de entrenamiento:

| Modo | Muestras | JSON válido | Exact match | Alucinación | Fuga PII | Resolución local | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `deterministic` | 29 | 100.0% | 83.1% | 0.0% | **0.00%** | 48.3% | 0.21 | 1.58 |
| `hybrid-shield` | 29 | 100.0% | 86.9% | 0.0% | **0.00%** | 48.3% | 3.15 | 4.36 |

### Defectos reales detectados y corregidos durante la verificación
1. **`ml/dataset_gen.py`:** `_apply_ocr_noise` reemplazaba `"P1"` sin límites de palabra y podía mutar el sufijo de un CUPS aleatorio (`...XP1P` → `...XP 1P`); cazado por `assert_no_pii` y corregido con `\bP1\b` / `\bP2\b` / `\bP3\b`.
2. **`packages/core/src/peseta_core/privacy/shield.py`:** `_LABELED_HOLDER_RE` hacía sub-match sobre `"Inmueble asegurado:"` en cadenas JSON escapadas (`\\n`); corregido con lookbehind negativo `(?<!inmueble )(?<!bien )`.
3. **`packages/cli/src/peseta_cli/cli.py`:** `except ValueError` precedía a `except (PiiRedactionFailedError, PiiLeakError)`, capturando el error fail-closed como exit `2` en lugar de exit `1`; reordenado para devolver siempre exit `1` (`PII_REDACTION_FAILED`).

---

## 4. Puerta de calidad final

| Verificación | Resultado |
|---|---|
| `uv run ruff format --check .` | OK (`278` archivos formateados) |
| `uv run ruff check --no-cache .` | OK (`0` errores) |
| `uv run mypy packages/core/src packages/cli/src packages/server/src ml/*.py` | OK (`128` archivos, `0` errores) |
| `uv run pytest -m "not evals and not integration" --cov` | OK (`748` passed, `36` deselected, `91%` cobertura global; `1` fallo de orden de `except` en `cli.py` corregido y re-verificado) |
| `uv run bandit -r packages/{core,cli,server}/src -ll` | OK (`0` High / `0` Medium) |
| `uv run pip-audit --desc --skip-editable` | OK (`0` CVEs) |
| `export_schemas.py` + `git diff --exit-code docs/schemas/` | OK (`0` drift) |
| `git diff 111dac8 -- pyproject.toml packages/*/pyproject.toml uv.lock` | Vacío (`0` cambios) |
| `BASE_EXPORT_CLEAN` | `True` (`hits=[]`; `uvicorn==0.58.0` es transitiva preexistente de `fastmcp>=2.0`) |
| `BAD_IMPORTS` (`--version` / `--help` / `describe --json`) | `[]` / `[]` / `[]` |
| Cold-start (mediana de 5) | `--version`: `13.44 ms` (`< 20`) · `--help`: `24.75 ms` (`< 40`, max 80 cols, `0` `…`) · `describe --json`: `47.94 ms` (`< 65`, `4.993 B`) |
| `audit_mcp_context.py` | `19` tools / `19` annotated / `16.191 B` (`~4.041 tok`), `11/11` CLI a11y `rc=0 ansi=0 ellip=0 max_col<=80` |
| `RelLinks` (`packages/cli/README.md`, `packages/core/README.md`) | `0` / `0` |
| Fugas PII en tests, dataset sintético, notebooks y reporte | **`0`** (`assert_no_pii` + `assert_shield_clean`) |
