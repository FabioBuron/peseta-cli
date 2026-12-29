# Dictamen Final de Certificación QA — `peseta` (`feat/models-cli-and-final-qa`)

- **Fecha:** 2026-12-29
- **Rama certificada:** `feat/models-cli-and-final-qa` (base `main` intacto en `b75b4da`, tag `v0.8.0`)
- **Versión en `pyproject.toml`:** `0.8.0` (sin bump de versión, sin push, sin tags nuevos, sin PRs)
- **Dictamen:** **GO** — **`0 P0 / 0 P1 / 0 P2`** abiertos tras remediación y verificación de Ronda 2 sobre wheels candidatos limpios.

---

## 1. Subcomando `peseta models` y Smoke Real contra Hugging Face

Implementado en [model_registry.py](../packages/cli/src/peseta_cli/ai/model_registry.py) (top-level 100% stdlib, `httpx` estrictamente lazy) y [models_cmd.py](../packages/cli/src/peseta_cli/models_cmd.py), sin añadir ninguna dependencia (`peseta-core`: 2 deps, `peseta`: 6 deps; sin `huggingface_hub`):

- **Subcomandos:** `status [--dir] [--check-runtime] [--json] [--no-input]`, `download [pii-ner|extract|extract-0.5b|extract-1.5b|all] [--dir] [--force] [--dry-run] [--json] [--no-input]`, `verify [MODEL] [--dir] [--json] [--no-input]`, `remove <MODEL> [--dir] [--yes] [--json] [--no-input]`.
- **Integración:** autodetectado por `OnnxPiiMasker` (`PESETA_MODELS_DIR/peseta-pii-ner` y `XDG_DATA_HOME/peseta/models/peseta-pii-ner`), integrado en `peseta redactar`, `_root_help.py`, `help_catalog.py` (`describe --json` = `4.928`–`4.939` B), `SKILL.md` / `references/cheatsheet.md` (sincronizados 1:1), `README.md` (`104` líneas) y `packages/cli/README.md` (`RelLinks=0`).
- **Controles de seguridad:** allowlist HTTPS cerrada (`huggingface.co`, `hf.co`, `*.hf.co`, `*.huggingface.co`, gestionando redirecciones `307` relativas y `302` CDN LFS/Xet con `follow_redirects=False` hasta 5 saltos), rechazo de HTTP plano/IPs literales/userinfo/puertos != 443 (`MODEL_DOWNLOAD_BLOCKED`), validación anti path-traversal y anti-symlink (`INVALID_MODELS_DIR`), descarga en streaming a `.part` con tope `max_bytes`, verificación SHA-256 exacta antes de `os.replace()` atómico (`MODEL_CHECKSUM_MISMATCH` borra `.part`), idempotencia `already_verified`, sonda `--check-runtime` limitada a loopback (`<= 1 s`), y `remove` restringido a nombres oficiales del registro.
- **Catálogo oficial fijado (digests SHA-256 en bloques hex de 8 chars):**
  - `pii-ner` (`FABIOLO222/peseta-pii-ner`, en `all`):
    - `model_int8.onnx` (`110.087.285` B): `dfc80e6b:c41c14d8:6cd1b8a3:ad5d3126:d6ef4a65:423c6eb7:0bdfd4e5:b2053d2d`
    - `tokenizer.json` (`729.453` B): `02beb553:7c0072c4:cdf03b41:961e7ccc:890d2f01:c1af2697:25126a00:77ef511e`
    - `peseta_ner_config.json` (`1.866` B): `20f96a1e:95672fe7:2705f4af:caab34c7:cc621b0b:6d198798:8b865a7f:eb12ad28`
    - `metrics.json` (`7.081` B): `6548bf3c:3e5dc167:36543b19:87a3c0fa:3540d163:57b2d201:b16b8894:f03dc2df`
  - `extract` / `extract-0.5b` (`FABIOLO222/peseta-extract`, en `all`):
    - `peseta-extract-0.5b-v2-q4_k_m.gguf`: `737431a9:0c4bdca0:223c8841:abf2ab38:cac6d43e:40c8ad40:7357ff42:63e3bc9c`
    - `Modelfile`: `e91e050a:90b19e33:fc750a75:49dc3085:fe76e1ce:068ba5de:eba0d48e:f61c413a`
  - `extract-1.5b` (`FABIOLO222/peseta-extract`, opcional, NO en `all`):
    - `peseta-extract-1.5b-v2-q8_0.gguf`: `642202dc:0bf24fbd:dae60480:f6288916:54f224f1:0db00a55:f58b0375:a247a516`
    - `Modelfile.1.5b`: `f942988d:3f04b97f:33202c17:6733522a:9c042eb1:699cf5a4:41903f89:a6f35454`
- **Smoke real contra `FABIOLO222/peseta-pii-ner`:** `download pii-ner --json --no-input` (`rc=0`, 4/4 descargados), `verify pii-ner --json --no-input` (`rc=0`, `ok: true`, 4/4 `verified`), `status --json --no-input` (`pii-ner: installed`, `110.825.685` B), re-descarga idempotente (`4/4 already_verified`), `0` ficheros `.part` residuales.

---

## 2. Matriz de las 6 Dimensiones del QA Final (Ronda 1 -> Fixes -> Ronda 2)

Todas las verificaciones de caja negra se ejecutaron sobre wheels candidatos recién construidos (`peseta_core-0.8.0` y `peseta-0.8.0`) instalados en entornos virtuales aislados fuera del repositorio (sin editable, sin `PYTHONPATH`).

| Dimensión | Ronda 1 | Remediación (`67bcab5`) | Ronda 2 |
| :--- | :--- | :--- | :--- |
| **1. Empaquetado, arranque y contratos** | **PASS**: wheel cold-start `--version` `11,8 ms`, `--help` `22,6 ms`, `describe --json` `46,1 ms`, `BAD_IMPORTS: []`, `audit_mcp_context` (`19/19` planas, `16.333 B`), `bench_core` `7/7 PASS`, `0` drift en 16 esquemas. | Sin cambios requeridos. | **PASS** (re-confirmado en puerta final). |
| **2. QA ciego `helium (low)` (3 tracks)** | **Track A (Shell, 9 escenarios):** 8/9 PASS, **1 P0** (`redactar` dejó `CUPS: ES0021000000000000ZZ9A` sin enmascarar con `pii_verified_clean: true` por dígito de control sintético). **Track B (MCP `stdio`, 19 tools + entradas sucias):** `0 P0 / 0 P1 / 1 P2` (`optimize_fuel_route(origin="Palencia")` repetía `origin` en `missing_fields`). **Track C (Skill `SKILL.md`):** `0 P0 / 1 P1 / 1 P2` (mismo CUPS etiquetado + falta `--dry-run` en `SKILL.md`). | Añadido `_LABELED_CUPS_RE` en `PiiShield` (`shield.py`) con redacción `[CUPS_N]`, span visual y residuo `CUPS_ETIQUETADO`; `missing_route` dinámico en `mcp/server.py`; añadido `[--dry-run]` en ambas copias de `SKILL.md`. | **PASS (`0 P0 / 0 P1 / 0 P2`)**: `redactar` (`rc=0`, `pii_masked_count: 6`, `ES0021000000000000ZZ9A` -> `[CUPS_1]`, 0 fugas); MCP `stdio` (`rc=0`, `invalid_stdout=0`, `missing_fields: ["destination"]`); `SKILL.md` línea 36 incluye `--dry-run` y `models download pii-ner --dry-run` OK. |
| **3. Sin DNS y airgap total** | **PASS**: Perfil A (solo GitHub) recuperó `mirror:github_cnmc_snapshot:cnmc-2026-12-28`, `ree:mirror:github_pvpc_snapshot`, `mirror:github_miteco_snapshot` (`degraded_mode: true`, `0` precios inventados). Perfil B (airgap) degradó limpiamente en los 8 comandos offline y `models download pii-ner` devolvió `rc=1` `MODEL_DOWNLOAD_FAILED` con **`0` `.part` huérfanos**. | Sin cambios requeridos. | **PASS** (0 `.part` en airgap). |
| **4. TUI de marca, teclado, a11y y SVGs** | SVGs 4/4 válidos y `assert_no_pii` limpio. **1 P1** (falso positivo `DNI_NIE` en TUI `ins-detail-panel` sobre `2025-05-30\nLímites`). **1 P2** (`models --help` y `ayuda models` superaban 80 cols bajo `COLUMNS=80`). | `redactor.py`: `[ \t]` en lugar de `\s` en `DNI_NIE`, lookahead negativo con tildes españolas (`ÁÉÍÓÚÜÑ`) y guarda `_ISO_DATE_PREFIX_RE`; `help_catalog.py`: textos de `models` acortados a `<= 74` cols. | **PASS**: Textual Pilot **6/6** (`80x24`, `100x30`, `120x36` x `peseta-dark`/`peseta-light`, 361 widgets, `0` excepciones, `0` PII); CLI a11y `models --help` (`max_col=79`), `ayuda models` (`max_col=79`), `models status` (`max_col=78`), `redactar` (`max_col=76`), `ansi=0`, `ellip=0`. |
| **5. Seguridad, privacidad y chaos/fuzz** | SSRF PASS en los 4 vectores (`validate_hf_download_url`, `validate_local_slm_url`, `validate_maps_url_security`, `_validate_mirror_url`). SQLite chaos: DB corrupta (`rc=0`), DB solo lectura `0444` (`read_rc=0`, `demo_rc=0`), concurrencia 4 procesos (`4/4 rc=0`, `0 B` en `--demo`). **1 P2**: `docs/SECURITY_AUDIT.md` contenía ejemplos sintéticos de DNI con letra de control válida. | Reemplazados ejemplos en `docs/SECURITY_AUDIT.md` por letra de control inválida (`X`). | **PASS**: barrido `assert_no_pii` sobre `39/39` ficheros (`README.md`, package READMEs, `SKILL.md`, `cheatsheet.md`, `docs/**/*.md`, `docs/assets/*.svg`) -> **`flagged=0`**. |
| **6. Docs, workflows CI y consistencia** | **PASS**: 5 workflows YAML válidos (`ci.yml`, `security.yml`, `evals.yml`, `release.yml`, `miteco-snapshot.yml`), `0` secretos hardcodeados, acciones coherentes (`actions/checkout@v7`, `astral-sh/setup-uv@v10.4.2`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`, `pypa/gh-action-pypi-publish@release/v1`), HF URLs 100% `FABIOLO222/*`, `RelLinks=0`, todos los comandos documentados existen. | Nota operativa: `miteco-snapshot.yml` no define `env: FORCE_JAVASCRIPT_ACTIONS_TO_NODE24` (las acciones ya apuntan a versiones v7/v8/v10.4.2) y depende de que los runners de GitHub alcancen las fuentes públicas españolas (`--allow-partial` activo para no abortar si cae un feed). | **PASS**. |

### Hallazgo transversal adicional resuelto en Fase 1 (`4531ac7`)
- El digest oficial SHA-256 de `peseta-extract-1.5b-v2-q8_0.gguf` contiene una subsecuencia de 9 dígitos que disparaba falsamente `TELEFONO` en `assert_no_pii`. Se añadió `_is_inside_sha256_hex` en [redactor.py](../packages/core/src/peseta_core/privacy/redactor.py) (solo suprime cuando la palabra exacta mide 64 hex y tiene `>= 8` letras `a-f`), manteniendo el bloqueo sobre teléfonos reales (sueltos, con prefijo `Tel:` o con `+34`).

---

## 3. Resultados de la Puerta Completa Final

Ejecutada en una sola pasada tras limpiar todos los `/tmp/peseta-*` (`TMP_CLEAN=True`):

| Comprobación | Umbral | Resultado exacto | Estado |
| :--- | :--- | :--- | :---: |
| `git branch` / `main` | `main` intacto en `b75b4da` | `feat/models-cli-and-final-qa`, `main=b75b4da`, `0` push/tags | **PASS** |
| `ruff format --check .` | 0 diffs | `296 files already formatted` | **PASS** |
| `ruff check --no-cache .` | 0 errores | `All checks passed!` | **PASS** |
| `mypy packages/{core,cli,server}/src ml/` | 0 errores | `Success: no issues found in 138 source files` | **PASS** |
| `pytest -m "not evals and not integration" --cov` | 0 fallos | **`846 passed, 1 skipped, 36 deselected`** (`9m 15s`); skipped: `onnxruntime` ausente en `.venv` base | **PASS** |
| Cobertura `peseta_core` | — | `9.059 / 9.592` (**`94,44%`**) | **PASS** |
| Cobertura `peseta_cli` | — | `13.493 / 15.295` (**`88,22%`**) | **PASS** |
| Cobertura `peseta_server` | — | `1.950 / 2.091` (**`93,26%`**) | **PASS** |
| Cobertura global | — | `24.502 / 26.978` (**`90,82%`**) | **PASS** |
| `scripts/bench_core.py --strict-accuracy` | `7/7 PASS` | **`7/7 PASS`** (`fuel_dp`, `ev_dp`, `telco_dp`, `solar_seasonal`, `pii F1=1.00`, `maps_url 11/11`, `elec_8760h max_diff=0.00€`) | **PASS** |
| `scripts/audit_mcp_context.py` | 19/19 flat, `<= 16.500 B` | **`19 tools, 19 annotated, 16.333 B (~4.077 tok)`**, `describe index: 4.939 B`, `peseta.db: 0 B`, `stdio rc=0` | **PASS** |
| `bandit -r packages/{core,cli,server}/src -ll` | `0 High / 0 Medium` | `63.082 LOC`: **`0 High, 0 Medium`**, `58 Low`, `0` líneas `#nosec` (`2` directivas específicas preexistentes) | **PASS** |
| `pip-audit --desc --skip-editable` | `0 CVEs` | **`No known vulnerabilities found`** (`0 CVEs`) | **PASS** |
| `scripts/export_schemas.py` + `git diff` | `0` drift | **`0` drift** (16/16 esquemas Draft 2020-12) | **PASS** |
| `BASE_EXPORT_CLEAN` (`uv export --package peseta --no-dev`) | `True` | **`True`** (`hits=[]`) | **PASS** |
| `BAD_IMPORTS` (`--version`, `--help`, `describe --json`, `models --help`) | `[]` | **`[]`** en los 4 comandos | **PASS** |
| Cold-start mediana de 5 (dev `.venv`) | `< 20 / < 40 / < 65 ms` | **`--version: 15,3 ms` · `--help: 26,1 ms` · `describe --json: 55,8 ms`** | **PASS** |
| Cold-start mediana de 5 (wheel limpio) | `< 20 / < 40 / < 65 ms` | **`--version: 11,8 ms` · `--help: 22,6 ms` · `describe --json: 46,1 ms`** | **PASS** |
| `RelLinks` en READMEs PyPI | `0` | `packages/cli/README.md`: `0`; `packages/core/README.md`: `0`; `README.md`: `104` líneas | **PASS** |
| Barrido `assert_no_pii` (docs + SVGs) | `0` hallazgos | **`39 / 39` limpios (`flagged=0`)** | **PASS** |
| Limpieza temporal `/tmp/peseta-*` | `0` dirs | `TMP_CLEAN=True` | **PASS** |

---

## 4. Conclusión

Todos los hallazgos de las 6 dimensiones (`1 P0`, `1 P1` y `4 P2`) quedaron corregidos con tests de regresión en [test_v081_models_cli.py](../tests/unit/test_v081_models_cli.py) y re-verificados en Ronda 2 con **`0 P0 / 0 P1 / 0 P2`**. El árbol de dependencias, los presupuestos de latencia y contexto MCP, el escudo PII fail-closed y el nuevo subcomando `peseta models` cumplen todos los invariantes exigidos.

**Dictamen final: GO para release definitiva** (quedan únicamente el PR/merge desde `feat/models-cli-and-final-qa`, el bump de versión y el tag cuando el mantenedor decida publicar).
