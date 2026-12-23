# Informe Ejecutivo — Campaña de Optimización Profunda y Expansión `v0.5.0-deep-opt`

**Rama:** `feat/v0.5.0-deep-opt` (creada desde `feat/v0.5.0-overnight` `36926bc`)  
**Ramas protegidas intactas:** `main` (`ce68e07`), `feat/v0.5.0-overnight` (`36926bc`)  
**Versión de paquetes:** `0.4.0` (sin bump, listo para release limpia a `0.5.0`)  
**Restricciones respetadas:** 100% local-first, cero Docker/VPS, cero `git push`, cero tags, cero PRs, cero publicaciones en PyPI, cero datos inventados y cero PII.

---

## 1. Tabla Comparativa: Antes (`36926bc`) vs Después (`feat/v0.5.0-deep-opt`)

| Métrica | Antes (`36926bc`) | Después (`feat/v0.5.0-deep-opt`) | Cambio |
| :--- | ---: | ---: | :--- |
| Cold-start `--version` (mediana 10 runs) | `13.7 ms` | **`13.5 ms`** (mín. `11.9` / máx. `16.9`) | `-1.5%` (`< 15 ms`) |
| Cold-start `--help` (mediana 10 runs) | `254.0 ms` | **`96.0 ms`** (mín. `87.8` / máx. `110.0`) | **`-62.2%`** (`< 120 ms`) |
| Cold-start `ruta --help` (mediana 10 runs) | `367.6 ms` | **`199.7 ms`** (mín. `182.1` / máx. `214.9`) | **`-45.7%`** |
| Cold-start `describe --json` (mediana 10 runs) | `359.4 ms` | **`294.9 ms`** (mín. `263.4` / máx. `353.7`) | **`-17.9%`** |
| Optimizador DP `telco` (106 ofertas + streaming) | `12.55 ms` | **`7.18 ms`** | **`-42.8%`** |
| Tests unitarios deterministas | `462 passed` | **`514 passed`**, `36 deselected` | `+52` tests |
| Cobertura `peseta_core` | `96%` | **`97.89%`** (`5466/5584`, `118` miss) | **`+1.89 pp`** (meta `>= 97%`) |
| Cobertura `peseta_cli` | `89.07%` *(pre-F5)* | **`93.04%`** (`7040/7567`, `527` miss) | **`+3.97 pp`** (meta `>= 93%`) |
| Cobertura `peseta_server` | `93.70%` | **`93.70%`** (`1932/2062`, `130` miss) | Estable |
| Cobertura global | `92%` | **`94.91%`** (`14438/15213`, `95%` pytest-cov) | **`+2.91 pp`** (meta `>= 94.5%`) |
| Tamaño `peseta.db` (uso live completo) | `749,568 B` (5 vert.) | **`503,808 B`** (`492.0 KiB`, 6/6 vert.) | **`-32.8%`** (zlib `Z1`) |
| Verticales integradas | `5` | **`6`** (`+ hipoteca`) | `+1` vertical |
| Esquemas JSON (`docs/schemas/`) | `12` | **`13`** (`0` drift) | `+1` esquema |
| Tools MCP (`stdio`, `serverInfo.version` dinámico) | `12` | **`15`** | `+3` tools |
| Esquema SQLite (`PRAGMA user_version`) | `v7` | **`v8`** (migración atómica + `cache_euribor` + `Z1`) | `+1` versión |
| Pestañas TUI / Capturas SVG (`0` PII) | `6` / `7` | **`7` / `8`** (`+ mortgage.svg`) | `+1` pestaña/SVG |
| `bandit -ll` | `0 High / 0 Medium` | **`0 High / 0 Medium`** | Limpio |
| `pip-audit --desc` | `0 CVEs` | **`0 CVEs`** | Limpio |
| `BASE_EXPORT_CLEAN` / `BAD_IMPORTS` | `True` / `[]` | **`True` / `[]`** | Limpio |
| Links relativos PyPI (`cli` + `core` READMEs/wheels) | `0` | **`0`** | Limpio |

*(Nota: la línea base de `peseta_cli` `89.07%` corresponde a la medición pre-Fase 5 tras añadir Fases 2–4; las demás métricas "Antes" son de `36926bc`.)*

---

## 2. Resumen por Fase (Commits en `feat/v0.5.0-deep-opt`)

| Fase | Commit | Qué se implementó / verificó |
| :--- | :--- | :--- |
| **Fase 1** | `f28a621` | `perf(cli,core): cut cold-start latency and resolve v0.5.0 pre-release polish` — Lazy imports estrictos (`--help` `254.0 -> 96.1 ms`, `ruta --help` `367.6 -> 202.1 ms`), optimización DP `telco` (`12.55 -> 7.18 ms`), guardia histórica `Silbö` (`is_historical: true`, excluida por defecto), verificación dinámica de `serverInfo.version`. |
| **Fase 2** | `07dca42` | `feat(ev): multi-stop EV routing with tapered charging curve and 30-route Spain benchmark` — Optimizador EV multi-parada `0..N` con curva DC realista en 4 tramos (`0–60: 0.85`, `60–80: 0.60`, `80–95: 0.30`, `95–100: 0.12`), deduplicación colocalizada por operador, DP sobre DAG + verificador exacto `Decimal`, política anti-parada gratuita, tiling dinámico REVE (`<= 14` cajas, `<= 240` cargadores), verificación Valhalla multi-parada, URLs multi-parada Google/Apple Maps y benchmark empírico de 30 rutas (`docs/EV_BENCHMARK_30_ROUTES.md`). |
| **Fase 3** | `819d34c` | `feat(mortgage): add 100% local-first peseta hipoteca vertical (bonificaciones, amortizar, cambiar)` — Motor puro `Decimal` (`peseta_core.mortgage`, 99% cobertura), cuadro francés, TAE orientativa por bisección, 5 tramos IRPF del ahorro, topes LCCI Ley 5/2019 (Art. 23 y 23.6), `bonificaciones` `2^k` + `switch_off_after_year`, `amortizar` (cuota vs plazo + inversión alternativa neta de IRPF), `cambiar` (sensibilidad ±1 pp), cliente oficial Banco de España (`ti_1_7.csv`, serie `D_DNBAF172`, verificado en vivo), migración SQLite `v7 -> v8`, 3 tools MCP (15 total), `mortgage.schema.json` (13 total) y pestaña TUI `7 · Hipoteca`. |
| **Fase 4** | `7675ff2` | `feat(energy,telco,insurance): EV home charging tariff cross-check, virtual battery, multi-branch compare and catalog audit` — Batería virtual solar comercial (separada del tope RD 244/2019, bloqueada en PVPC), cruce doméstico EV en P3 valle (`--km-mensuales-ev`, precedencia CLI > perfil > `17.0`), auditor `scripts/audit_telco_catalog.py` (`106` ofertas, `17` operadores, `0` errores), alertas específicas de renovación en los 4 ramos (`AUTO`/`HOME`/`HEALTH`/`LIFE`) y subcomando `peseta seguros directorio` (14 aseguradoras + DGSFP) con allowlist exacta de correos corporativos verificados en `redactor.py`. |
| **Fase 5** | `bf83a55` | `test(hardening): raise coverage >=94.5%, adversarial PII/parser suite, TUI E2E and updated docs` — 4 nuevas suites de hardening (EV/CNMC/adversarial PII, clientes/migraciones `v1->v8`/6 verticales + `informe` real, rutas EV/combustión, TUI E2E 7 pestañas en `80x24`/`100x30`/`120x36`), nueva captura `docs/screenshots/mortgage.svg` (8 SVGs, `0` PII) y actualización de `README.md`, `packages/cli/README.md` y `packages/core/README.md` (`RelLinks=0`). |
| **Fase 6A** | `8185dcb4` | `fix(qa): resolve Blind QA Round 1 & cross-model review P1s (French schedule, zlib SQLite, VB VAT, EV baseline, atomic v8 migration, 80-col Rich)` — Corrección de todos los P1 y P2 prioritarios de Blind QA Ronda 1 y la revisión cross-model de `Claude Sonnet 5.5` con `tests/unit/test_v050_phase6_qa_fixes.py` (7 tests de regresión). |
| **Fase 6B** | *HEAD final* | `docs(report): add v0.5.0 deep optimization executive report and final help polish` — Cierre de los 2 textos residuales P2 de `informe --help` / `help_catalog.py`, smoke de empaquetado de wheels sin publicar y este informe ejecutivo. |

---

## 3. Resultados del Benchmark Empírico — 30 Rutas EV Reales en España

Fuente reproducible: `scripts/benchmark_ev_routes.py` → `docs/EV_BENCHMARK_30_ROUTES.md` (Valhalla FOSSGIS + Photon + MITECO REVE, pausa `>= 1.6 s`).

- **Tasa de éxito:** **`30 / 30`** (`0` errores, `0` abortos por HTTP 429, `0` fallbacks a Overpass).
- **Itinerarios multi-parada (`>= 2` paradas):** **`16`** (incl. `A Coruña -> Cádiz` 50 kWh con 5 paradas y 77 kWh con 3 paradas, `Bilbao -> Málaga`, `Barcelona -> Sevilla`).
- **Cobertura de precios live REVE:** **`51 / 53`** paradas planificadas **`reve_live` (`96.2%`)** vs `2` `cpo_curated`.
- **Latencia mediana:** fría `33,183.6 ms` (red + tiling), caliente **`111.1 ms`** (SQLite offline + DP).
- **Tamaño `bench.db` (30 rutas completas):** `1,851,392 B` *(previo a la compresión `Z1` zlib añadida en Fase 6A)*.
- **3 anomalías empíricas reales detectadas y corregidas con tests de regresión:**
  1. **EV-04 (`Valencia -> Castellón` geocodificado a paraje de Granada, `330.6 km`):** corregido `_photon_feature_score` para priorizar `county`/`province` con coincidencia exacta de nombre sobre `locality`/`peak` homónimos (`110.02 km`, `0` paradas).
  2. **EV-30 (aviso redundante `"hasta 80% SoC (por encima del 80%)"`):** umbral elevado a `>= 80.5%`.
  3. **Aceleración del DP en corredores ultra-largos (80 nodos, 1.000 km):** `_DP_SOC_BUCKET_STEP = 5.0`, cuadrícula de 7 niveles e integración inline de 4 tramos (`~2.4 s -> 641.8 ms`, **`~3.8x`** más rápido).

---

## 4. Auditorías Independientes (Agente Ciego + Cross-Model)

### 4.1 Blind Adversarial QA Ronda 1 (`gemini-helium` `high`, 25 escenarios + 15 tools MCP + TUI PTY)
- **Resultado:** `0 P0 / 4 P1 / 7 P2`. Cero `Traceback`, cero HTTP 429, cero fugas de PII (CUPS sintético de prueba enmascarado siempre como `ES00...07LY`).

### 4.2 Revisión Cross-Model del Diff `36926bc..bf83a55` (`claude-sonnet-5-5` `medium`, solo lectura)
- **Resultado:** `0 P0 / 3 P1 / 5 P2`. Sin hallazgos en cuadro francés, TAE por bisección, 5 tramos IRPF, topes LCCI, `2^k` bonificaciones, curva DC por tramos, política anti-parada gratuita ni allowlist SAC en `redactor.py`.

### 4.3 Correcciones aplicadas en `8185dcb4` (y cierre P2 en HEAD)

| Severidad | Origen | Hallazgo | Corrección aplicada |
| :---: | :--- | :--- | :--- |
| **P1** | Blind R1 + Claude | `hipoteca amortizar` (`150k / 3.40% / 240m`) devolvía `241` meses por residuo de redondeo (y riesgo >600m). | `simulate_french_schedule` y `_build_monthly_cashflows` absorben el residuo de céntimos en la última cuota contractual (`240` exactos; `600m` seguro). |
| **P1** | Blind R1 | `peseta.db` superaba `1 MB` (`1,167,360 B`) tras ejecutar los 6 verticales + rutas live. | Compresión transparente `zlib` (prefijo `Z1`) en `cache_catalogs`, `cache_miteco` y `cache_ev_chargers` (`> 3x` ahorro, lectura compatible con texto UTF-8 legado y evicción de blobs corruptos). |
| **P1** | Blind R1 | Truncamiento destructivo `…` a 80 columnas en `hipoteca bonificaciones` y `seguros directorio`. | Columnas compactas + `no_wrap` numérico + `overflow="fold"` en `bonificaciones`; ficha vertical completa en `directorio --buscar` y tabla sin `…` para las 14 aseguradoras. |
| **P1** | Blind R1 | `virtual_battery_fee_eur` se emitía con IVA incluido mientras el resto de líneas iban ex-IVA. | Cuota movida a base ex-IVA y gravada dentro de `vat_eur` (conciliación exacta `0.00` EUR al céntimo). *(Nota: se mantiene la compensación comercial de batería virtual sobre total de factura con supuesto explícito en `assumptions`, separada del tope RD 244/2019 y bloqueada en PVPC.)* |
| **P1** | Claude | `--km-mensuales-ev` con factura o `--importe-actual` comparaba ofertas con EV contra una base sin EV. | Cuando `ev_home_charging_kwh > 0` con factura/`--importe-actual`, recalcula la base con EV incluido y emite aviso explícito. |
| **P1** | Claude | Migración SQLite `v7 -> v8` usaba `conn.executescript(...)` (COMMIT implícito no atómico). | Sustituido por llamadas `conn.execute(...)` individuales + `DROP TABLE IF EXISTS recent_analyses_v8` dentro de la misma transacción. |
| **P2** | Blind R1 | Tramo superior IRPF ahorro citaba `28%` en vez del `30%` (>300k EUR). | Actualizado `_SAVINGS_IRPF_TOP_RATE = Decimal("0.30")` (`101,880.00 EUR` / `25.47%` sobre `400k`), textos y `packages/core/README.md`. |
| **P2** | Blind R1 | `euribor.source_url` retenía URL BdE en `user_override`; `current_tin_pct`/`euribor_pct` redondeados a 2 dec. | `source_url=""` en override manual y precisión de 3 decimales (`4.414` / `3.314`). |
| **P2** | Blind R1 + Claude | `overpass_live:cache` (`degraded_mode=False`), detección 429 por string, `compute_dc_charging_metrics` 0 kW, `bde.py` `sqlite3.Error`, texto QR gas `--importe-actual`, aviso `notice_date` futura en MCP, textos de `informe`/hints. | Todos corregidos con tests de regresión en `test_v050_phase6_qa_fixes.py` (y 2 textos residuales de `5 verticales` en `informe --help`/`help_catalog.py` actualizados a `6` en Fase 6B). |

### 4.4 Blind Adversarial QA Ronda 2 (`gemini-helium` `high`, 7 bloques black-box)
- **Resultado:** **`0 P0 / 0 P1 abiertos`**.
- **Verificaciones clave:**
  - `hipoteca amortizar`: `plazo_meses: 240`, `new_remaining_months: 240`, `19/21/23/27/30 %`.
  - `hipoteca cambiar`: live BdE `3.314%` / `4.414%` / `["2.314", "3.314", "4.314"]`; offline override `source_url: ""`.
  - PTY real `50x80`: **`0`** ocurrencias de `…` en `bonificaciones`, `directorio --buscar Mapfre` y `directorio` (14/14).
  - Batería virtual solar: `virtual_battery_fee_eur: 1.97` ex-IVA, `vat_eur: 4.54`, conciliación exacta **`26.02 == 26.02` (`diff 0.00`)**.
  - Cruce EV doméstico con `--importe-actual 55`: `ev_home_charging_kwh: 192.00`, base recalculada `140.60 EUR` con aviso explícito.
  - **`peseta.db` tras los 6 verticales + Canarias/Baleares/Gas QR/Combustión/2 rutas EV (incl. A Coruña→Cádiz)/Telco/Seguros/Informe/MCP:** **`503,808 B` (`492.0 KiB`, `48.0%` del límite de `1 MB`)**, `0` PII en stdout y bytes de SQLite.
  - MCP `stdio`: `15` tools, `stdout` 100% limpio, `serverInfo.version: "0.4.0"`, aviso de fecha futura en `generate_cancellation_letter`.
  - Único WARN residual: 2 strings de `"5 verticales"` en `informe --help` / `help_catalog.py`, corregidos en Fase 6B.

---

## 5. Smoke de Empaquetado de Wheels (Sin Publicar)

- **`dist/peseta-0.4.0-py3-none-any.whl`:** `200,813 B` · `bad_refs=[]` · `heavy_base=[]` · `RelLinks=0`
- **`dist/peseta_core-0.4.0-py3-none-any.whl`:** `159,435 B` · `bad_refs=[]` · `heavy_base=[]` · `RelLinks=0`
- **Prueba real en `TMP_HOME` aislado (`uvx --no-cache`, cero env vars):**
  - `peseta --version` → `peseta 0.4.0` (exit `0`, 72 paquetes en `27 ms`)
  - `peseta hipoteca --help` → subcomandos `bonificaciones`, `amortizar`, `cambiar` (exit `0`)
  - `peseta seguros directorio --json` → `count=14`, `dgsfp=True` (exit `0`)
  - `peseta describe --json` → `version=0.4.0`, 11 comandos incluyendo `hipoteca` (exit `0`)
- **`dist/` y `TMP_HOME` eliminados** tras la verificación.

---

## 6. Veredicto Honesto para la Mañana

**LISTA para revisión humana y preparación de release `v0.5.0`.** Todos los objetivos cuantitativos (cold-start, EV multi-parada con 30/30 rutas reales, vertical `hipoteca` con Euríbor oficial BdE, profundización `luz`/`telco`/`seguros`, cobertura `>= 94.5%`, `peseta.db < 1 MB`, `0 P0 / 0 P1` en QA ciega Ronda 2 y wheels auditados) quedaron cumplidos con evidencia empírica reproducible.

### Checklist sugerido de 4 pasos antes de publicar
1. Revisar brevemente `git log 36926bc..HEAD --stat` en `feat/v0.5.0-deep-opt` y decidir si también quieres fusionar `feat/v0.5.0-overnight` + `feat/v0.5.0-deep-opt` mediante PR hacia `main`.
2. Hacer un único commit de bump de versión `0.4.0 -> 0.5.0` en los 4 `pyproject.toml` (y actualizar `CHANGELOG.md` / `docs/RELEASE_NOTES_v0.5.0.md`).
3. Vigilar CI + Security verdes en GitHub Actions tras el push/PR.
4. Crear el tag anotado `v0.5.0` para disparar `release.yml` (Trusted Publishing OIDC a `peseta-core -> pypi` y `peseta -> pypi-cli`).

### Notas transparentes menores (no bloqueantes)
- `pip-audit` omite `peseta-server` con mensaje informativo porque ese paquete opcional no se publica en PyPI.
- `uvicorn` figura en el árbol de `uv export --package peseta` únicamente como dependencia transitiva preexistente de `fastmcp-slim` (`BASE_EXPORT_CLEAN=True` confirmado para todas las dependencias pesadas/servidor/ML/PDF).
- Conviene ejecutar `uv run python scripts/audit_telco_catalog.py` trimestralmente para mantener frescas las fechas `verified_at` del catálogo curado telco.
