# Resultados de Evals Reales — Golden Dataset (`peseta v0.2.0`)

Evaluación end-to-end de los **6 PDFs multipágina** del [Golden Dataset](golden_dataset/README.md) bajo las **4 puertas duras sin relajar** (`numeric_exactness`, `date_exactness`, `grounding_rate`, `pii_zero_leak`) utilizando capa de privacidad local de 2 capas (`peseta_core.privacy` + `Presidio` + `spaCy es_core_news_md`) y pasarela OpenAI-compatible en **NVIDIA NIM** (`https://integrate.api.nvidia.com/v1`).

- **Fecha de ejecución:** `2026-12-18`
- **Proveedor configurado:** `openai` (`OPENAI_BASE_URL=https://integrate.api.nvidia.com/v1`)
- **Modelo ganador (`6/6 PASS`):** `nvidia/nemotron-3.5-super-vl-120b-a12b`
- **Observabilidad Langfuse:** `NoOpEvalTracer` (`LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` no configuradas en el VPS; exportación activable añadiendo ambas variables)
- **Suite oficial (`pytest -m evals -v`):** **`6 passed, 184 deselected in 430.04s (0:07:10)`**

---

## 1. Resumen comparativo entre modelos NVIDIA NIM

| Modelo evaluado | Aprobados | `numeric_exactness` | `date_exactness` | `grounding_rate` | `pii_zero_leak` | Latencia total (media/doc) | Tokens (in / out) | Coste ref. (`runner.py`) |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`nvidia/nemotron-3.5-super-vl-120b-a12b`** *(versión final)* | **`6 / 6`** | **`100,0%`** | **`100,0%`** | **`100,0%`** | **`100,0%`** | `386.122,2 ms` (`64.353,7 ms`) | `13.765 / 29.187` | `$0.032629` |
| `poolside/laguna-xs-2.1` *(iteración previa sin ajuste factura)* | `5 / 6` | `83,3%` | `100,0%` | `100,0%` | `100,0%` | `85.022,1 ms` (`14.170,4 ms`) | `13.384 / 5.614` | `$0.008961` |

> En `poolside/laguna-xs-2.1` aprobaron `02_auto_hidden_trap`, `03_home_leap_year`, `04_health_copay`, `05_electricity_invoice_no_qr_20td` y `06_electricity_invoice_no_qr_bono_social` con `100%` en citas, fechas y PII; únicamente omitió el sublímite extranjero en `coverage 'asistencia_carretera.insured_capital_eur'` de `01_auto_standard`.

---

## 2. Desglose por documento (`nvidia/nemotron-3.5-super-vl-120b-a12b`)

Mediciones verbatim obtenidas con `python -m evals.runner` sobre la versión final del código:

| Caso | Tipo | Latencia (ms) | `num` | `date` | `ground` | `pii` | Estado |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :---: |
| `01_auto_standard` | Póliza Auto | `69.419,3` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |
| `02_auto_hidden_trap` | Póliza Auto (trampas) | `59.471,1` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |
| `03_home_leap_year` | Póliza Hogar (bisiesto) | `92.054,0` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |
| `04_health_copay` | Póliza Salud (carencias/copago) | `57.396,2` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |
| `05_electricity_invoice_no_qr_20td` | Factura 2.0TD sin QR | `47.998,5` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |
| `06_electricity_invoice_no_qr_bono_social` | Factura PVPC + Bono Social + IVA `10%→21%` | `59.783,1` | `1.00` | `1.00` | `1.00` | `1.00` | **PASS** |

---

## 3. Bugs reales detectados y corregidos sin relajar puertas

La ejecución contra modelos reales en producción destapó cuatro defectos genuinos en el pipeline que quedaron cubiertos con tests unitarios offline en [tests/unit/test_cli_hardening.py](../tests/unit/test_cli_hardening.py):

1. **Soporte nativo de pasarelas OpenAI-compatible y bloques `<think>` ([providers.py](../packages/cli/src/peseta_cli/ai/providers.py)):** añadida resolución de `OPENAI_BASE_URL` / `PESETA_AI_BASE_URL` hacia `/chat/completions`, `PESETA_AI_TIMEOUT_SECONDS` y limpieza previa de bloques `<think>...</think>`.
2. **Taxonomía canónica compartida y clave ASCII ([extractors.py](../packages/cli/src/peseta_cli/ai/extractors.py) + [runner.py](runner.py)):** unificados los prompts entre CLI y Evals, explicitando claves `snake_case` ASCII en español por ramo (`AUTO`/`HOME`/`HEALTH`), franquicia `0.00` explícita y diferenciación regulatoria entre *financiación del bono social* (`false`) y *descuento de consumidor vulnerable* (`true`).
3. **Falsos positivos de `Presidio` + `spaCy es_core_news_md` y regex multilínea ([privacy.py](../packages/cli/src/peseta_cli/ai/privacy.py)):** filtrado léxico únicamente cuando el fragmento completo corresponde a vocabulario estructural del dominio (`Prima`, `Continente`, `Contenido`, `Potencia`, `Salud Cuadro Médico Copago`) —manteniendo redacción 100% de nombres propios, PII sembrada y nombres compuestos— y acotación de `_STREET_HINT_RE` a espacio horizontal `[ \t]` para evitar cruces de línea `\r\n`.
4. **Coerción determinista tras fallo Pydantic en decimales españoles y campos *over-grounded* ([providers.py](../packages/cli/src/peseta_cli/ai/providers.py)):** ante `ValidationError`, normalización segura de comas decimales europeas en `value` (p. ej. `"4,60"` → `"4.60"` sin alterar jamás `source_quote`) y desempaquetado de `{"value": str}` únicamente donde el esquema declara `str` plano.

---

## 4. Reproducción

```bash
export OPENAI_API_KEY="$(tr -d ' \t\r\n' < ~/.secrets/nvidia_nim.key)"
export OPENAI_BASE_URL="https://integrate.api.nvidia.com/v1"
export PESETA_EVAL_PROVIDER="openai"
export PESETA_EVAL_MODEL="nvidia/nemotron-3.5-super-vl-120b-a12b"
export PESETA_AI_TIMEOUT_SECONDS="240"

uv run --all-packages --extra ai --group evals \
  --with https://github.com/explosion/spacy-models/releases/download/es_core_news_md-3.8.0/es_core_news_md-3.8.0-py3-none-any.whl \
  pytest -m evals -v
```
