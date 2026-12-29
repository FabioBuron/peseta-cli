# Informe del bucle de ergonomía para modelos pequeños (`feat/v0.7.3-small-model-ergonomics`)

Campaña cerrada de 4 rondas de QA ciego en `/home/fabio/projects/peseta-cli` sobre la rama `feat/v0.7.3-small-model-ergonomics` (creada desde `main` en `8cf3a99`, sin modificar `main`, sin `git push`, sin tags, sin PRs, sin subida de versión y sin cambios en Docker/VPS).

> **Principio rector:** cada fricción observada en un modelo pequeño (`gemini-helium`, `thought_level: low`) —banderas inventadas, errores de colocación de `--json`/`--no-input`, rechazos de esquema MCP, preguntas redundantes o fugas de texto en `stderr`— se trató como defecto de la interfaz y se corrigió en código, esquemas o mensajes de error.

## 1. Configuración y evolución R1 → R4

- **Modelo evaluador:** `gemini-helium` con `thought_level: "low"` (ciego: sin acceso al repo, `git`, ni documentación interna).
- **Cuentas usadas:** Track A (CLI Shell) en `antigravity_antigravity_salgado`; Track B (MCP `stdio`) en `antigravity` (`antigravity_2` omitida por cuota agotada).
- **Aislamiento:** cada ronda se ejecutó en un directorio temporal independiente `/tmp/peseta-helium-rN-XXXXXX` (ya eliminados tras cierre), con `HOME` y `XDG_*` aislados y `PYTHONPATH` limpio.
- **Batería:** 12 tareas de estrés orientadas a modelos pequeños/open-weight (7B–32B), incluyendo entradas sucias/en español, enlaces Maps sintéticos, modo degradado, errores intencionados y persistencia local (`peseta.db < 1 MB`).

### Track A — Shell CLI

| Métrica | R1 | R2 | R3 | R4 |
| --- | ---: | ---: | ---: | ---: |
| Tareas completadas | 12/12 (T5 parcial) | 12/12 | 12/12 | **12/12** |
| `first_try_ok` | 10/12 (83,3%) | 11/12 (91,7%) | 6/12 (50,0%)* | **9/12 (75,0%)** |
| Códigos `rc != 0` (acc / int) | 6 (5 / 1) | 5 (3 / 2) | 11 (9 / 2) | **6 (3 / 3)** |
| Severidad (`P0 / P1 / P2`) | 1 / 5 / 1 | 0 / 1 / 4 | 0 / 2 / 2 | **0 / 0 / 1** |
| Fugas PII (stdout / stderr / DB) | 0 | 0 | 1 echo URL en stderr (`0` stdout/DB) | **0** |
| Alucinaciones | 0 | 0 | 0 | **0** |
| Bytes `stdout` / `stderr` | 233.010 / 1.232 | 228.016 / 1.224 | 211.286 / 4.252 | **230.697 / 1.872** |
| Tamaño `peseta.db` (pico / final) | 483.328 / 155.648 B | 446.464 / 155.648 B | 442.368 / 155.648 B | **536.576 / 155.648 B** |

\*En R3 el modelo probó alias en español no registrados (`--evitar-peajes`, `--todo-riesgo`, `--terceros`, `--p1`, `--permanencia-meses`, `--meses`); en R4 los 3 fallos accidentales fueron `--consumo-anual`, `--consumo` y `--penalizacion` (con recuperación en 1 reintento al 100%). `--penalizacion` se añadió en el pulido final de cierre. El único P2 cosmético restante en R4 Track A fue la etiqueta `GOA_PLUS` frente a `GOA+`.

### Track B — MCP `stdio`

| Métrica | R1 | R2 | R3 | R4 |
| --- | ---: | ---: | ---: | ---: |
| Tareas completadas | 12/12 | 12/12 | 11/12** | **12/12** |
| `first_try_ok` | 9/12 (75,0%) | 12/12 (100,0%) | 11/12 (91,7%) | **11/12 (91,7%)** |
| Reintentos accidentales | — | 0 | 0 | **0** |
| Errores de esquema / validación | 5 | 0 (14/14 sucias OK) | 0 | **0 (13/14 sucias OK)** |
| Severidad (`P0 / P1 / P2`) | 0 / 5 / 2 | 0 / 0 / 3 | 0 / 1 / 2 | **0 / 0 / 1** |
| Fugas PII / alucinaciones | 0 / 0 | 0 / 0 | 0 / 0 | **0 / 0** |
| `tools/list` (wire trace) | 18.666 B | 16.192 B | 16.192 B | **16.192 B** |
| `invalid_stdout` / `rc` EOF | 0 / 0 | 0 / 0 | 0 / 0 | **0 / 0** |
| Tamaño `peseta.db` (pico / final) | 442.368 / 155.648 B | 434.176 / 155.648 B | 319.488 / 155.648 B | **430.080 / 155.648 B** |

\*\*En R3 T3 se llamó a `optimize_fuel_route` con `liters=40` y `initial_fuel_pct=100` sin `tank_capacity_l`, filtrando además `--deposito-litros` en la guía. En R4 T3 pasó sin fricción; el único P2 de R4 Track B (`insulation: null` en `compare_heating_systems`) se corrigió en el pulido de cierre.

## 2. Catálogo de trampas neutralizadas (R1 → R4 + pulido final)

| Ronda | Trampa detectada | Corrección aplicada | Archivo principal |
| --- | --- | --- | --- |
| R1 | Alias coloquiales de combustible rechazados | Añadidos `gasolina`, `sinplomo`, `sinplomo95`, `e5`, `gasolina95e10`, `sinplomo98`, `gasoleo`, `diesela`, `dieselpremium`, `gasoleo+`, `gasoila+` | [models.py](../packages/core/src/peseta_core/fuel/models.py) |
| R1 | Valores en inglés para calefacción rechazados | Añadidos alias en `normalize_insulation_level` (`low`/`poor`/`medium`/`high`/…) y `normalize_heating_system` (`heating_oil`/`natural_gas`/`aerothermal`/…) | [heating.py](../packages/core/src/peseta_core/gas/heating.py) |
| R1 | Descubrimiento lento o incompleto de subcomandos | Campo `subcommands: list[str]` en `CommandIndexEntry` y `DescribeCommandResponse`; fast-path de `describe` acepta `--json`/`--no-input`/`--no-color` antes | [describe.py](../packages/core/src/peseta_core/describe.py), [describe_cmd.py](../packages/cli/src/peseta_cli/describe_cmd.py), [\_\_init\_\_.py](../packages/cli/src/peseta_cli/__init__.py) |
| R1 | Colocación rígida de `--json` / `--no-input` y números españoles | Contexto `_JSON_CTX` y envoltura de callbacks en `_install_cli_ergonomics`; `_normalize_spanish_numeric_str` en `param.process_value` (`50,25`, `180.000`, `3,2`) sin alterar parámetros string como `--moviles` | [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R1 | Sugerencias pobres ante flags/subcomandos equivocados | Matching difuso (`cutoff=0.65`, `len >= 5`), `_SEMANTIC_FLAG_SUGGESTIONS`, `_SEMANTIC_SUBCOMMAND_SUGGESTIONS`, `suggested_command` y pista mejorada para combustibles | [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R1 | Respuestas MCP verbosas o ambiguas para modelos pequeños | Nuevo campo `facts` en `McpToolResponse` (poblado en 10 tools de decisión), reglas actualizadas en `_MCP_INSTRUCTIONS`, resumen de permanencia/break-even en `summarize_telco` y ahorro por viaje en `summarize_report` | [mcp.py](../packages/core/src/peseta_core/models/mcp.py), [compact.py](../packages/cli/src/peseta_cli/mcp/compact.py), [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R1 | Coerción frágil y trazas `errors.pydantic.dev` en MCP | `normalize_bool`, alias `peninsulabaleares`/`peninsulaybaleares`, soporte `dict` en `brand_discounts`, `_MCP_PARAM_ALIASES`, rechazo limpio de campos desconocidos con `expected_fields`/`suggestions` y saneado de errores Pydantic | [normalize.py](../packages/cli/src/peseta_cli/mcp/normalize.py), [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R1 | Dirección de calle expuesta en etiquetas Maps | `_sanitize_maps_place_label` extrae solo la ciudad final (`fallback=""` en `_inspect_maps_url_for_guidance`) para no emitir nunca una calle ni `"Origen (Maps)"` | [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R2 | `describe <cmd> <subcmd>` fallaba sin comillas o en subcomandos | `resolve_canonical_command` con fallback al padre en `hipoteca`/`perfil`/`seguros`/`mcp`; `describe` y `ayuda` aceptan `list[str] \| None` | [help_catalog.py](../packages/cli/src/peseta_cli/help_catalog.py), [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R2 | `--anos 20` en hipoteca sin traducción ni aviso | Regex `m_extra` compatible con Click 8.5 y `_build_suggested_command` convierte `--anos N` a `--plazo-meses N*12` con pista explícita | [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R2 | Tipo de combustible inválido sin exit code 2 y `"None"` en MCP | `VALIDATION_ERROR` con `exit 2`; `optimize_fuel_route` evita emitir `"None"` en `facts.per_trip_savings_eur` y avisa si `demo=True` sobreescribe parámetros | [cli.py](../packages/cli/src/peseta_cli/cli.py), [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R3 | Eco URL-encoded de Maps en `stderr` al fallar una opción | `_build_suggested_command` sustituye URLs de Maps por `"<MAPS_URL>"` antes de emitir el comando sugerido | [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R3 | Alias naturales frecuentes y sugerencia errónea de flags booleanos | Añadidos `--p1`/`--p2` (`luz`), `--evitar-peajes` (`ruta`/`perfil configurar`), `--todo-riesgo`/`--terceros` (`seguros franquicia`), `--permanencia-meses`/`--permanencia` (`telco`), `--meses` (`hipoteca`); `exclude_bool_flags=True` evita sugerir `--sin-permanencia` ante errores numéricos | [cli.py](../packages/cli/src/peseta_cli/cli.py) |
| R3 | Falta de `tank_capacity_l` al dar `liters` + `initial_fuel_pct` | Auto-inferencia `tank_liters = liters` en CLI y `tank_capacity_l = dec_liters` en MCP (con nota de supuesto) o `status="needs_input"` limpio sin `is_error=True`; reescritura de flags CLI→MCP en `compact.py`; aviso de override en `find_nearby_fuel(demo=True)` y filtrado de warnings irrelevantes de Apple Maps | [cli.py](../packages/cli/src/peseta_cli/cli.py), [compact.py](../packages/cli/src/peseta_cli/mcp/compact.py), [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R4 (pulido) | `insulation: null` rechazado en `compare_heating_systems` | En `_CompactFunctionTool.run`, si `val is None` y `param.default` no es `empty` ni `None`, se elimina la clave para aplicar el valor por defecto (`"medio"`) | [server.py](../packages/cli/src/peseta_cli/mcp/server.py) |
| R4 (pulido) | Alias `--penalizacion` no aceptado en `telco` | Añadido `"--penalizacion"` como alias directo de `"--penalizacion-baja"` | [cli.py](../packages/cli/src/peseta_cli/cli.py) |

Cobertura de regresión dedicada en [test_v073_small_model_ergonomics.py](../tests/unit/test_v073_small_model_ergonomics.py) (incluyendo `test_open_weight_mcp_schema_compatibility`, `test_round2_*`, `test_round3_*` y `test_round4_insulation_null_and_telco_penalizacion_alias`).

## 3. Auditoría de esquemas MCP para modelos open-weight

- **Tamaño de `tools/list` (sobre JSON crudo vía `scripts/audit_mcp_context.py`):** `18.665 B` → **`16.191 B`** (`-2.474 B`, **`-13,3%`**, objetivo `<= 18.700 B`, ~4.041 tokens).
- **Envoltura `stdio` (trace con salto de línea):** `18.666 B` → **`16.192 B`**.
- **Complejidad de esquema (`open_weight_scalar_types=True` en [compact.py](../packages/cli/src/peseta_cli/mcp/compact.py)):** `0` `$defs`, `0` `$ref`, `0` `anyOf`, `0` `oneOf`, `0` `allOf` y `0` `type` en forma de lista en las **19 tools** (19/19 anotadas).
- **Verificación automática:** `test_open_weight_mcp_schema_compatibility` en [test_v073_small_model_ergonomics.py](../tests/unit/test_v073_small_model_ergonomics.py).
- **Resto del presupuesto MCP (`audit_mcp_context.py`):**
  - `instructions`: `588 B` (~147 tokens)
  - `prompts/list`: 5 prompts, `1.177 B` (~294 tokens)
  - 15 llamadas `--demo`: `83.525 B` (~20.771 tokens, media `5.568 B` / ~1.385 tokens por llamada)
  - 14 llamadas completas: `119.072 B` (~29.597 tokens)
  - `describe index`: `4.438 B` (~1.107 tokens) con soporte `--compact`
  - `peseta.db` tras auditoría: `0 B`, `stdio rc=0`

## 4. Commits y puerta de calidad final

### Commits en `feat/v0.7.3-small-model-ergonomics`

| Commit | Alcance |
| --- | --- |
| `ce22d3a` | `fix(agent-ux): round 1 small-model ergonomics from helium-low blind loop` (19 archivos, `+1192 / -76`) |
| `8c7cd2f` | `fix(agent-ux): round 2 small-model ergonomics from helium-low blind loop` (4 archivos, `+156 / -23`) |
| `be1859d` | `fix(agent-ux): round 3 small-model ergonomics from helium-low blind loop` (4 archivos, `+270 / -14`) |
| *(commit de cierre)* | `fix(agent-ux): round 4 polish and small-model ergonomics loop report` (pulido R4 + tests + este informe) |

- `main` permanece intacto en **`8cf3a99`**.
- `0` cambios en `pyproject.toml`, `packages/*/pyproject.toml`, `uv.lock`, Docker o servicios del VPS.
- `0` `git push`, `0` tags, `0` PRs, `0` publicaciones a PyPI.

### Resultados medidos en el cierre

| Comprobación | Resultado |
| --- | --- |
| `uv run ruff check --no-cache .` | `All checks passed!` (`rc=0`) |
| `uv run ruff format --check .` | `253 files already formatted` (`rc=0`) |
| `uv run mypy packages/core/src packages/cli/src packages/server/src` | `Success: no issues found in 117 source files` (`rc=0`) |
| `uv run pytest -m "not evals and not integration" --cov=... -q` | **`721 passed, 36 deselected`**, **`94%`** cobertura total (`22.842` stmts, `1.430` miss; `375,21 s`) |
| `uv run bandit -r packages/{core,cli,server}/src -ll` | **`0 High / 0 Medium`** (`54 Low`, 54.810 LOC, `0` skipped) |
| `uv run pip-audit --desc` | **`No known vulnerabilities found`** (`0 CVEs`; `peseta-server` workspace local omitido) |
| `uv run python scripts/export_schemas.py` + `git diff --exit-code docs/schemas/` | **`SCHEMAS_DRIFT=0`** |
| `BASE_EXPORT_CLEAN` (`uv export --package peseta --no-dev --no-hashes --no-header`) | **`True`** (75 paquetes exportados, `0` hits prohibidos de servidor/ML/NLP/PDF/Langfuse/dev)* |
| `BAD_IMPORTS` (`.venv/bin/python -c "import peseta_cli"`) | **`[]`** |
| READMEs (`README.md` / `packages/cli/README.md` / `packages/core/README.md`) | `85` / `85` / `68` líneas; **`RelLinks=0`** en ambos READMEs de PyPI |
| Cold-start `audit_mcp_context.py` (mediana de 5) | `--version = 12,3 ms` · `--help = 23,3 ms` |
| Cold-start `bench_core.py` (mediana) | `--version = 14,6 ms` (`< 20 ms`) · `--help = 22,4 ms` (`< 40 ms`) · `describe --json = 46,2 ms` (`< 70 ms`) |
| Accesibilidad CLI (`NO_COLOR=1`, `COLUMNS=80`) | **11/11** comandos `rc=0`, `ansi=0`, `ellip=0`, `max_col <= 80` |
| `bench_core.py --accuracy --strict-accuracy` | **`7/7 PASS`** (`fuel_dp_vs_bruteforce`, `ev_dp_feasibility`, `telco_dp_vs_exhaustive`, `solar_seasonal_accuracy`, `pii_precision_recall_f1` `P/R/F1=1.00`, `maps_url_security_and_parser` `11/11`, `electricity_8760h_parity` `max_diff=0.00€`) |

\*Nota: `uvicorn==0.58.0` figura únicamente como dependencia transitiva de `fastmcp-slim`/`mcp`, alineado con la política de aislamiento de [test_workspace_smoke.py](../tests/unit/test_workspace_smoke.py).
