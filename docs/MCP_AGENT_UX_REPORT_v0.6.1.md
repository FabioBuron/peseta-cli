# Informe de UX para Agentes, Presupuesto de Contexto y Accesibilidad — `peseta` (`feat/v0.6.1-mcp-agent-ux`)

> Rama local: `feat/v0.6.1-mcp-agent-ux` · Base: `main` (`5402f78`, tag `v0.6.1`) · Estado: **listo para PR y release `v0.7.0`**  
> Política de privacidad: **cero PII** y **cero URLs reales de Maps** (todos los ejemplos son sintéticos).

---

## 1. Contexto y linaje Git

La rama original `fix/v0.6.1-resilience-and-readme` (`5222052` → `23cf786`) ya había sido fusionada en `main` (`5402f78`, tag anotado `v0.6.1`, publicado en GitHub Releases y PyPI) y eliminada localmente antes de iniciar esta campaña. Por ello, `feat/v0.6.1-mcp-agent-ux` se creó directamente desde `main` (`5402f78`), dejando `main` intacto y sin `git push`, tags, PRs, cambios de versión en `pyproject.toml` ni intervenciones en Docker/VPS.

### Commits en `feat/v0.6.1-mcp-agent-ux` (`main..HEAD`)

| Commit | Resumen |
| :--- | :--- |
| `c12d91a` | `chore(mcp): add reproducible MCP context and accessibility audit script` ([audit_mcp_context.py](file:///home/fabio/projects/peseta-cli/scripts/audit_mcp_context.py)) |
| `cd6c0c8` | `feat(mcp): optimize tool/response context budget, add annotations, prompts and forgiving input normalization` |
| `319351b` | `feat(mcp): add structured needs_input elicitation, smart questions_for_user and seamless profile/degraded flows` |
| `f95c938` | `feat(a11y,mcp): harden NO_COLOR/non-TTY accessibility, keyboard TUI nav and stdio lifecycle` |
| `516a012` | `test(mcp,a11y): add comprehensive MCP stdio, context budget, elicitation and accessibility test suite` |
| `087a5d2` | `fix(mcp): resolve blind QA round 1 P1 and UX findings` |
| *(este commit)* | `docs(mcp): add v0.6.1 MCP agent UX, context budget and accessibility report` |

---

## 2. Tabla comparativa: Antes (`5402f78`) vs Después (`087a5d2`)

### 2.1 Superficie MCP, presupuesto de contexto y arranque

Todas las métricas provienen de `uv run python scripts/audit_mcp_context.py --json` sobre un entorno limpio (estimación de tokens reportada por el script).

| Métrica | Baseline (`5402f78`) | Final (`087a5d2`) | Variación |
| :--- | ---: | ---: | ---: |
| `initialize` (wire) | 808 B | 801 B | -0,9% |
| `_MCP_INSTRUCTIONS` | 534 B | 523 B | -2,1% |
| `tools/list` (17 tools) | 23.680 B (~5.909 tok) | **16.867 B (~4.211 tok)** | **-28,8%** |
| Tools con `ToolAnnotations` | 0 / 17 | **17 / 17** | +17 |
| MCP Prompts (`prompts/list`) | 0 | **5 (1.177 B)** | +5 |
| 13 llamadas demo MCP (compact vs baseline) | 204.201 B (~50.742 tok) | **92.832 B (~23.067 tok)** | **-54,5%** |
| Media por llamada demo MCP | 15.708 B (~3.903 tok) | **7.141 B (~1.774 tok)** | **-54,5%** |
| 13 llamadas demo MCP (`detail_level='full'`) | N/D | 107.490 B (~26.716 tok) | -47,4% vs baseline |
| `structuredContent` duplicado | 13 / 13 | **0 / 13** | **-100%** |
| CLI cold-start `--version` (mediana de 5) | 14,6 ms | **12,7 ms** (`< 20 ms`) | -13,0% |
| CLI cold-start `--help` (mediana de 5) | 89,8 ms | **90,0 ms** (`< 120 ms`) | +0,2% |
| Arranque MCP `initialize` | 1.313,3 ms | 1.245,9 ms | -5,1% |

> **Nota honesta sobre `initialize` (~1,25 s):** el perfilado con `python -X importtime` confirmó que el tiempo de arranque MCP está dominado por dependencias internas de `fastmcp` (`mcp_types._v2026_07_28` y `griffe`, ~1,2 s). El *cold-start* del binario CLI se mantiene intacto en 12,7 ms gracias a *lazy imports* (PEP 562).

### 2.2 Detalle por llamada demo MCP (compact `087a5d2` vs baseline `5402f78`)

| Tool | Baseline (`5402f78`) | Compact (`087a5d2`) | Ahorro |
| :--- | ---: | ---: | ---: |
| `simulate_electricity_20td` | 14.331 B (~3.576 tok) | 5.735 B (~1.432 tok) | -60,0% |
| `simulate_gas_tur` | 10.365 B (~2.585 tok) | 4.466 B (~1.113 tok) | -56,9% |
| `optimize_fuel_route` | 15.807 B (~3.944 tok) | 7.241 B (~1.807 tok) | -54,2% |
| `find_nearby_fuel` | 14.803 B (~3.695 tok) | 5.891 B (~1.470 tok) | -60,2% |
| `optimize_ev_route` | 21.787 B (~5.432 tok) | 9.799 B (~2.444 tok) | -55,0% |
| `optimize_telco_bundle` | 38.319 B (~9.551 tok) | 15.955 B (~3.976 tok) | -58,4% |
| `audit_insurance_policies` | 38.247 B (~9.459 tok) | 19.709 B (~4.876 tok) | -48,5% |
| `compare_insurance_renewals` | 6.015 B (~1.491 tok) | 3.351 B (~831 tok) | -44,3% |
| `analyze_mortgage_bonuses` | 7.963 B (~1.986 tok) | 4.069 B (~1.015 tok) | -48,9% |
| `simulate_mortgage_prepayment` | 5.267 B (~1.310 tok) | 2.903 B (~722 tok) | -44,9% |
| `compare_mortgage_switch` | 5.205 B (~1.295 tok) | 2.829 B (~704 tok) | -45,6% |
| `generate_executive_report` | 23.005 B (~5.646 tok) | 9.139 B (~2.241 tok) | -60,3% |
| `get_user_profile` | 3.087 B (~772 tok) | 1.745 B (~436 tok) | -43,5% |

### 2.3 `peseta describe [COMANDO] --json --compact`

| Comando | Full | Compact | Ahorro |
| :--- | ---: | ---: | ---: |
| `luz` | 36.271 B (~9.054 tok) | 10.264 B (~2.554 tok) | -71,7% |
| `gas` | 22.093 B (~5.515 tok) | 7.543 B (~1.878 tok) | -65,9% |
| `ruta` | 33.368 B (~8.326 tok) | 14.694 B (~3.659 tok) | -56,0% |
| `ruta cerca` | 15.243 B (~3.806 tok) | 4.588 B (~1.144 tok) | -69,9% |
| `telco` | 35.552 B (~8.874 tok) | 7.444 B (~1.852 tok) | -79,1% |
| `seguros` | 22.621 B (~5.649 tok) | 5.062 B (~1.262 tok) | -77,6% |
| `hipoteca` | 29.253 B (~7.306 tok) | 2.748 B (~682 tok) | **-90,6%** |
| `informe` | 6.251 B (~1.562 tok) | 3.059 B (~764 tok) | -51,1% |
| `perfil` | 16.499 B (~4.118 tok) | 7.129 B (~1.776 tok) | -56,8% |

Índice `describe --json`: 3.870 B (disponible `--compact` en CLI, 2.990 B medidos en QA Ronda 1).

### 2.4 Accesibilidad CLI/TUI y puertas de calidad

- **CLI (`NO_COLOR=1`, `TERM=dumb`, `--no-color`, `COLUMNS=80`):** `0` escapes ANSI y `0` truncamientos `…` en los 9 comandos auditados (baseline: `gas --demo` tenía `6` `…` y `seguros --demo` tenía `5` `…`). Queda como deuda menor P2 el ancho de línea de `informe --demo` (239 cols en tablas Markdown/Rich).
- **TUI Textual:** modal de ayuda actualizado con las 7 pestañas (`1..7`, incluyendo Hipoteca) + `Tab`/`Shift+Tab`, CSS de foco de alto contraste y *tooltips* en español. Verificado con Textual Pilot en `80x24`, `100x30` y `120x36`.
- **Tests unitarios (pasada única final en `087a5d2`):** **`599 passed, 36 deselected in 281.20s`**.
- **Cobertura exacta (`final_coverage.json`):**
  - Global: **`93,00%`** (18.050 / 19.409 líneas; 1.359 sin cubrir)
  - `packages/core`: **`95,92%`** (7.082 / 7.383)
  - `packages/cli`: **`90,77%`** (9.018 / 9.935)
  - `packages/server`: **`93,26%`** (1.950 / 2.091)
- **Calidad estática, seguridad y empaquetado:**
  - `ruff check --no-cache .`: OK
  - `ruff format --check .`: 226 archivos formateados
  - `mypy packages/core/src packages/cli/src packages/server/src`: 0 errores en 111 archivos
  - `bandit -r packages/{core,cli,server}/src -ll`: 0 High / 0 Medium
  - `pip-audit --desc`: 0 CVEs conocidas (`peseta-server` omitido por no publicarse en PyPI)
  - `scripts/export_schemas.py`: 0 *drift* en los 14 esquemas JSON
  - `BASE_EXPORT_CLEAN=True []` · `CLI_ROOT_BAD_IMPORTS: []`
  - `peseta.db` tras QA Ronda 2 completa: **376.832 B** (`< 1 MB`)

---

## 3. Diseño MCP: `ToolAnnotations`, `_MCP_INSTRUCTIONS`, Prompts y ejemplos

### 3.1 `_MCP_INSTRUCTIONS` (523 B)

```text
Servidor MCP peseta (local-first, España, cero PII). Reglas:
1. Pasa enlaces maps.app.goo.gl / Google Maps directos a las tools de ruta (sanitización y anti-SSRF locales).
2. No inventes tarifas ni precios; informa siempre source, degraded_mode y warnings.
3. Nunca pidas DNI/NIE, IBAN, CUPS ni dirección postal exacta (en rutas basta ciudad o CP).
4. Ante status='needs_input' o 'needs_confirmation', haz solo questions_for_user sin repreguntar already_known y usa next_call_hint (profile_mode: use_saved, always, new).
```

### 3.2 Matriz de `ToolAnnotations` (17 / 17 tools)

| Perfil | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` | Tools |
| :--- | :---: | :---: | :---: | :---: | :--- |
| Red + análisis (`_ANN_NET_RO`) | `true` | `false` | `true` | `true` | `simulate_electricity_20td`, `analyze_electricity_csv`, `optimize_fuel_route`, `find_nearby_fuel`, `optimize_ev_route`, `simulate_gas_tur`, `optimize_telco_bundle`, `compare_mortgage_switch` |
| Local + análisis (`_ANN_LOCAL_RO`) | `true` | `false` | `true` | `false` | `audit_insurance_policies`, `compare_insurance_renewals`, `generate_cancellation_letter`, `analyze_mortgage_bonuses`, `simulate_mortgage_prepayment`, `generate_executive_report`, `get_user_profile` |
| Escritura local (`_ANN_LOCAL_WRITE`) | `false` | `false` | `true` | `false` | `save_user_profile` |
| Destructiva local (`_ANN_LOCAL_DESTRUCTIVE`) | `false` | `true` | `true` | `false` | `reset_user_profile` |

> Las tools de análisis y simulación mantienen `readOnlyHint=true` porque no modifican configuración ni estado externo del usuario (solo actualizan cachés locales y `recent_analyses` para consolidar `generate_executive_report`).

### 3.3 Los 5 MCP Prompts

| Prompt | Propósito |
| :--- | :--- |
| `planificar_ruta` | Optimiza rutas de combustión o EV; cuando `tipo` está vacío menciona explícitamente `optimize_fuel_route` y `optimize_ev_route`. |
| `optimizar_luz` | Guía el análisis eléctrico 2.0TD (CSV local o kWh) recordando descartar el CUPS en local. |
| `optimizar_telco` | Compara fibra/móvil/streaming y permanencia sin imponer defaults (`600` / `50,100`) si no se indican. |
| `revisar_hipoteca` | Enruta a bonificaciones, amortización parcial o cambio/subrogación. |
| `auditoria_hogar` | Orquesta auditoría multi-vertical cerrada con `generate_executive_report`. |

### 3.4 Ejemplos reales sintéticos capturados en `087a5d2`

#### `needs_input` — Ruta parcial con calle sintética (sin fugas ni `"Origen (Maps)"` en `next_call_hint`)

```json
{
  "data": {
    "status": "needs_input",
    "already_known": {
      "origin": "Origen (Maps)",
      "destination": "Malaga",
      "avoid_tolls": true,
      "tank_capacity_l": 40.0,
      "consumption_l_per_100km": 7.0
    },
    "missing_fields": [
      {"field": "fuel_type", "label": "Tipo de carburante", "required": true, "choices": ["G95E5", "G98E5", "GOA", "GOA_PLUS", "GLP"]},
      {"field": "initial_fuel_pct", "label": "Nivel inicial del depósito (%)", "required": true, "suggested_default": 100, "choices": ["lleno", "3/4", "medio", "1/4"]}
    ],
    "questions_for_user": [
      "¿Qué carburante usa tu coche? (gasolina 95/G95E5, 98, diésel/GOA o GLP).",
      "¿Con cuánto depósito sales aproximadamente? (lleno, 3/4, medio, 1/4 o %)."
    ],
    "never_ask_for": ["dirección exacta", "calle y número", "DNI/NIF", "matrícula"],
    "next_call_hint": {
      "tool": "optimize_fuel_route",
      "arguments": {
        "avoid_tolls": true,
        "tank_capacity_l": 40.0,
        "consumption_l_per_100km": 7.0,
        "maps_url": "<enlace_maps_recibido>",
        "fuel_type": "<G95E5|GOA|GLP>",
        "initial_fuel_pct": "<lleno|medio|1/4>"
      }
    }
  },
  "source": "mcp_guidance",
  "degraded_mode": false,
  "taxes_included": true,
  "status": "needs_input",
  "agent_summary": "Ruta identificada. Pregunta únicamente el dato de vehículo que falta (fuel_type, initial_fuel_pct)."
}
```

#### `needs_input` — Luz 2.0TD sin CSV ni kWh

```json
{
  "data": {
    "status": "needs_input",
    "already_known": {},
    "missing_fields": [
      {"field": "datadis_hourly_path", "label": "CSV horario de distribuidora o QR CNMC", "required": false},
      {"field": "kwh_p1", "label": "Consumo aproximado kWh (P1/P2/P3) del último mes", "required": true, "suggested_default": 100},
      {"field": "power_p1_kw", "label": "Potencia contratada P1/P2 (kW)", "required": false, "suggested_default": 4.6}
    ],
    "questions_for_user": [
      "¿Prefieres pasar un CSV horario de tu distribuidora (Datadis, i-DE, e-distribución o UFD; el CUPS se descarta en local) o darme tus kWh aproximados del último mes?",
      "Si me das kWh aproximados, ¿qué potencia P1/P2 (kW) tienes contratada (ej. 4,6/4,6 kW)?"
    ],
    "never_ask_for": ["CUPS", "DNI/NIF", "IBAN", "dirección exacta"],
    "next_call_hint": {
      "tool": "simulate_electricity_20td",
      "arguments": {"kwh_p1": "<kwh_punta>", "kwh_p2": "<kwh_llano>", "kwh_p3": "<kwh_valle>", "billing_days": 30}
    }
  },
  "source": "mcp_guidance",
  "degraded_mode": false,
  "status": "needs_input"
}
```

#### `needs_input` — Telco con permanencia pero sin cuota mensual actual

```json
{
  "data": {
    "status": "needs_input",
    "already_known": {
      "streaming": ["netflix"],
      "cancellation_penalty_eur": 120.0,
      "remaining_commitment_months": 5
    },
    "missing_fields": [
      {"field": "current_monthly_eur", "label": "Cuota mensual actual total (EUR/mes, IVA incluido)", "required": true, "suggested_default": 70}
    ],
    "questions_for_user": [
      "¿Cuánto pagas ahora en total al mes (EUR/mes con IVA) por tu tarifa actual para poder calcular si compensa pagar la penalización?"
    ],
    "never_ask_for": ["DNI/NIF", "IBAN", "número de teléfono", "dirección exacta"],
    "next_call_hint": {
      "tool": "optimize_telco_bundle",
      "arguments": {
        "streaming": ["netflix"],
        "cancellation_penalty_eur": 120.0,
        "remaining_commitment_months": 5,
        "current_monthly_eur": "<eur_mes>"
      }
    }
  },
  "source": "mcp_guidance",
  "degraded_mode": false,
  "status": "needs_input"
}
```

#### `needs_confirmation` — Perfil local guardado con política `ask` (compacto, sin `sources` ni duplicado)

```json
{
  "data": {
    "status": "needs_confirmation",
    "already_known": {"kwh_p1": 100.0, "kwh_p2": 100.0, "kwh_p3": 120.0, "billing_days": 30},
    "missing_fields": [
      {"field": "profile_mode", "label": "Preferencia de uso del perfil guardado", "required": true, "suggested_default": "use_saved", "choices": ["use_saved", "always", "ignore_saved"]}
    ],
    "questions_for_user": [
      "¿Uso tu perfil guardado (territorio/potencia P1-P2), lo dejo fijo o prefieres ignorar el perfil en esta consulta?"
    ],
    "never_ask_for": ["DNI/NIF", "IBAN", "CUPS", "dirección exacta"],
    "next_call_hint": {
      "tool": "simulate_electricity_20td",
      "arguments": {"kwh_p1": 100.0, "kwh_p2": 100.0, "kwh_p3": 120.0, "billing_days": 30, "profile_mode": "use_saved"}
    },
    "action_required": "choose_profile_mode",
    "saved_profile": {
      "persisted": true,
      "mcp_profile_policy": "ask",
      "profile": {
        "territorio": "canarias",
        "bono_social": "ninguno",
        "carburante": "GOA",
        "consumo_l_100km": "5.4",
        "litros_repostaje": "45",
        "potencia_p1_kw": "3.45",
        "potencia_p2_kw": "3.45",
        "evitar_peajes": false
      }
    },
    "options": [
      {"profile_mode": "use_saved", "label": "Usar perfil guardado solo esta vez"},
      {"profile_mode": "always", "label": "Usar perfil guardado siempre (no volver a preguntar)"},
      {"profile_mode": "new", "label": "Usar datos nuevos / ignorar perfil guardado"}
    ]
  },
  "source": "profile_confirmation_required",
  "degraded_mode": false,
  "status": "needs_confirmation"
}
```

#### `degraded` — Ruta válida sin MITECO ni precios inventados

```json
{
  "data": {
    "origin": {"lat": 40.4168, "lon": -3.7038, "label": "Madrid"},
    "destination": {"lat": 39.4699, "lon": -0.3763, "label": "Valencia"},
    "fuel_type": "G95E5",
    "base_distance_km": "355.0",
    "base_duration_min": "212.0",
    "estimated_trip_liters": "23.1",
    "min_stops_estimate": 1,
    "avoid_tolls": true,
    "has_toll": false,
    "total_trip_fuel_cost_eur": null,
    "total_trip_net_cost_eur": null,
    "total_estimated_savings_eur": null,
    "source": "fallback:valhalla_public+miteco_unavailable",
    "degraded_mode": true,
    "degraded_reason": "MITECO no disponible (HTTP 403) y sin caché local",
    "warnings": ["Sin precios de gasolineras: MITECO HTTP 403 y sin caché local. Sin costes inventados."]
  },
  "source": "fallback:valhalla_public+miteco_unavailable",
  "degraded_mode": true,
  "status": "degraded",
  "agent_summary": "Ruta degradada (355 km, 212 min, sin peaje, 23.1 L est.): MITECO no disponible (HTTP 403) y sin caché local. Sin precios inventados.",
  "detail_level": "compact"
}
```

---

## 4. QA Conversacional Ciego (Ronda 1 y Ronda 2)

Ambas rondas fueron ejecutadas en caja negra por agentes `claude-sonnet-5-5` con prohibición estricta de leer `packages/`, `tests/`, `docs/`, `scripts/`, `pyproject.toml` o historial Git, usando `$TMP_HOME` aislado (eliminado al finalizar) y respetando pausas `>= 1,7–1,8 s` entre llamadas externas.

### 4.1 Resumen de rondas

| Ronda | Commit | Veredicto (`P0 / P1 / P2`) | `invalid_stdout` | `rc` | `peseta.db` | Fugas PII / calle |
| :--- | :--- | :---: | :---: | :---: | ---: | :--- |
| **Ronda 1** | `516a012` | `0 / 7 / 13` | 0 | 0 | 512.000 B | 0 CUPS · calle filtrada a Photon y logs INFO `httpx` |
| **Ronda 2** | `087a5d2` | **`0 / 0 / 12`** | **0** | **0** | **376.832 B** | **0 CUPS · 0 calle en stdout, stderr y DB · 0 secretos** |

### 4.2 Todos los P1 detectados en Ronda 1 y verificados en Ronda 2

| ID | Hallazgo en Ronda 1 | Corrección en `087a5d2` | Ronda 2 |
| :--- | :--- | :--- | :---: |
| **P1-1** | La calle (`Calle Falsa 12, Palencia`) llegaba a Photon y a los logs INFO de `httpx` en stderr, además de geocodificar mal a Madrid/Santander. | `extract_city_or_postal_from_address()` recorta la calle en local antes de geocodificar (`services/fuel.py`) y silencia `httpx`/`httpcore` a `WARNING` (`mcp/server.py`). | **PASS** (0 fugas en stdout/stderr/DB; origen en `41.995, -4.544`, Palencia) |
| **P1-2** | `avoid_tolls: false` y `has_toll: null` en rutas sin peaje por MCP (`Palencia → Madrid`, `Zaragoza → Barcelona`) pese a llevar `&avoid=tolls` en las URLs. | Propagación de `avoid_tolls`, `has_toll`, `toll_km` y `toll_roads` en el retorno de 1 parada dentro de `optimize_fuel_multistop()`. | **PASS** (`avoid_tolls: true`, `has_toll: false`, `toll_km: 0.00`) |
| **P1-3** | Ruta GLP `Málaga → Bilbao` mostraba `has_toll: null` mientras el warning avisaba de `~71,4 km` en `AP-68, E 804`. | Misma corrección en `optimize_fuel_multistop()` (ruta de 1 parada). | **PASS** (`has_toll: true`, `toll_km: 71.40`, `['AP-68', 'E 804']`) |
| **P1-4** | `simulate_gas_tur` sin `current_eur` recortaba el aviso de mediana de mercado libre en modo `compact`. | `_prioritize_gas_assumptions()` (hasta 4 supuestos) + `summarize_gas()` explícito + `baseline_type: "market_median"` en `services/gas.py`. | **PASS** |
| **P1-5** | Separadores de miles españoles mal parseados (`180.000 €` → `180`, `1.200.000` inválido, `1.250` kWh → `1,25`, sin `180 000` ni `150k`). | `normalize_decimal()`/`normalize_int()` actualizados con `allow_thousands_dot`, detección de divisa, espacios y sufijo `k`/`K`, manteniendo precisión de 3 decimales en kW/TIN/consumo. | **PASS** (todos los formatos verificados) |
| **P1-6** | `lookup_insurer()` emparejaba `"Mutua Falsa"` → Mutua Madrileña y `"Allianz Direct"` → Allianz. | Eliminado el *substring match* ingenuo; ahora elimina solo sufijos societarios/ramo conocidos y exige coincidencia exacta. | **PASS** (`insurer_directory_matched: false`) |
| **P1-7** | Informe real etiquetaba filas `Fallback`/`Degradado`/`Referencia` como `"OK"`, no persistía el último borrador legal MCP y dejaba vacío `## Metadatos de frescura y fuentes` en `compact`. | `reporting.py` etiqueta `Degradado`/`Fallback`/`Referencia` con nota de fiabilidad; `services/insurance.py` permite reemplazar un `legal_draft` previo; `compact_report_markdown()` preserva `## Metadatos` y elimina cabeceras vacías. | **PASS** |

Además, en `087a5d2` se cerraron las mejoras rápidas P2 de Ronda 1: `next_call_hint` sin `"Origen (Maps)"` junto a `maps_url`, `find_nearby_fuel` devolviendo `INVALID_MAPS_URL`, normalización `oposicion_subida` → `oposicion-subida` + `allowed_values` en `_adapter`, eliminación de defaults falsos en `already_known` (gas `days`, telco `min_fiber_mbps`/`mobile_lines`, hipoteca `estado_actual`), reducción del payload `needs_confirmation` (3,4 KB → 2,2 KB) sin `sources`, conservación de streaming en `compact_telco` y soporte `float | str` / `int | str` en campos adicionales.

### 4.3 Estado de los 16 escenarios en Ronda 2

| # | Escenario | Estado | Notas |
| :---: | :--- | :---: | :--- |
| 1 | Protocolo y superficie | PASS | `planificar_ruta` sin `tipo` cita ambas tools; `optimizar_telco` no fuerza defaults |
| 2 | Ruta Maps parcial con calle PII | PASS_WITH_FRICTION | 0 fugas en stdout/stderr/DB; `already_known.origin` muestra `"Origen (Maps)"` (cosmetic P2) |
| 3 | Ruta móvil Maps sin origen | PASS | Fuel y EV piden solo ciudad o CP ("sin calle") |
| 4 | Fidelidad `--sin-peajes` (live) | PASS | `avoid_tolls: true`, `has_toll: false`, `&avoid=tolls` en Google/Apple |
| 5 | Coherencia de peajes GLP (live) | PASS | `has_toll: true`, `71.40 km`, `AP-68` y `E 804` |
| 6 | EV y gasolineras cercanas | PASS | `cepsa:0,10,e.leclerc:0,05` normalizado a `moeve`/`e.leclerc` |
| 7 | Validación y anti-SSRF | PASS | 8/8 SSRF → `INVALID_MAPS_URL`; sin URLs crudas de Pydantic |
| 8 | Electricidad 2.0TD | PASS_WITH_FRICTION | CSV validado con 0 fugas CUPS; `agent_summary` no contrasta potencia contratada vs recomendada |
| 9 | Honestidad de gas (live) | PASS_WITH_FRICTION | Aviso "mediana de mercado libre" presente; CP `28013` no indica explícitamente que es default |
| 10 | Telco multi-turno | PASS | Sin defaults en `already_known`; supuesto Netflix preservado |
| 11 | Hipoteca y miles españoles | PASS_WITH_FRICTION | `180.000 €`, `180 000`, `10.000 €`, `1.200.000`, `150k`, `1.250` kWh OK |
| 12 | Directorio de seguros | PASS | `Mutua Falsa` y `Allianz Direct` → `false`; `Mapfre España S.A.` → `true` |
| 13 | Confirmación de perfil | PASS_WITH_FRICTION | 2.217 B, sin `sources` ni duplicado; `use_saved` y `reset_user_profile` OK |
| 14 | Informe ejecutivo real | PASS_WITH_FRICTION | `Hogar · Mapfre` actualizado; etiquetas `Degradado`/`Referencia`/`Fallback` + nota de fiabilidad |
| 15 | Accesibilidad CLI (`NO_COLOR`/`80 col`) | PASS | 10/10 comandos rc 0, 0 `\x1b[`, 0 `…` |
| 16 | Tamaño DB y auditoría PII | PASS | `peseta.db` 376.832 B; 0 fugas de calle, CUPS ni secretos |

### 4.4 Backlog opcional P2 (Ronda 2 — no bloqueante)

1. Reescribir flags CLI residuales en warnings/assumptions de `core` (`--verificar-desvio`, `--sin-peajes`, `--incluir-locales`, `--importe-actual`, `--streaming`, `--incluir-historicas`, `--tipo`).
2. Omitir `"Origen (Maps)"` cosmético en `already_known.origin` cuando ya existe `maps_url`.
3. Alinear `generate_executive_report(detail_level='compact')` vs `'full'` (actualmente 3.288 B vs 3.226 B en informe real corto) o eliminar el pie si no aporta contenido adicional.
4. Alinear estado `degraded_mode` / `Fallback` de telco cuando el origen es `curated_fallback` y seguir recortando su payload compact (17 KB en live).
5. Añadir warning explícito en `generate_cancellation_letter` cuando `insurer_directory_matched: false`.
6. Incluir ejemplo concreto en el hint de `DOMAIN_ERROR` cuando `productos` tiene formato inválido.
7. Unificar `ignore_saved` vs `new` entre `missing_fields.choices` y `options` en `needs_confirmation`, y filtrar campos de perfil no relevantes a la vertical.
8. Ajustar `planificar_ruta(tipo="combustible")` (sin tilde) para mencionar solo `optimize_fuel_route`.
9. Indicar explícitamente que CP `28013` en gas es valor por defecto cuando no se pasa CP/territorio, y no pre-rellenar `days: 60` en el `next_call_hint` de `needs_input`.
10. Mostrar potencia contratada junto a recomendada en `agent_summary` de `analyze_electricity_csv`.
11. Ajustar ancho máximo de línea en `peseta informe --demo` a 80 columnas bajo `COLUMNS=80`.
12. Evitar duplicar la parada #1 entre `best_stop` y `stops[0]` en rutas fuel/EV en modo `compact`.

---

## 5. Veredicto honesto de release

- **Calidad y seguridad:** **Aprobado** (`0 P0 / 0 P1` abiertos tras 2 rondas de QA ciego, `599 passed`, `93,00%` cobertura global, `0` High/Medium en `bandit -ll`, `0` CVEs en `pip-audit`, `0` *drift* en 14 esquemas JSON, `BASE_EXPORT_CLEAN=True`, `CLI_ROOT_BAD_IMPORTS: []`, `0` fugas PII/calle/CUPS).
- **Recomendación de versión:** abrir PR de `feat/v0.6.1-mcp-agent-ux` hacia `main` y publicar como **`v0.7.0`** (bump *minor*), no como parche `v0.6.1`, dado que `v0.6.1` ya está etiquetada y publicada en PyPI en `5402f78` y esta rama introduce nuevas capacidades compatibles hacia atrás en la interfaz MCP y CLI (`ToolAnnotations`, `_MCP_INSTRUCTIONS`, 5 prompts, `detail_level`, `GuidancePayload`, `describe --compact` y `--no-color`).
