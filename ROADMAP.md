# ROADMAP — `peseta`

Plan de ejecución por *vertical slices* y criterios verificables de **"Hecho" (Definition of Done)** para construir `peseta` sin *scope creep* ni bloqueos de infraestructura.

---

## 1. Resumen visual de fases y dependencias

| Fase | Objetivo principal | Depende de | Entregable clave | Riesgo principal mitigado |
| :--- | :--- | :--- | :--- | :--- |
| **Fase 0** | Fundaciones del monorepo `uv` y CI determinista | Diseño cerrado | Workspace `core` / `cli` / `server`, linters y GitHub Actions (`0 €`) | Acoplamiento de dependencias entre CLI ligero y servidor |
| **Fase 1A** *(Vertical Slice)* | Electricidad 2.0TD extremo a extremo | Fase 0 | `peseta-core`, parser QR (`tests/fixtures/qr/`), Datadis, PVPC live, TUI/CLI `--demo` | Bloqueo temprano por scraping CNMC o despliegue VPS |
| **Fase 1B** *(Vertical Slice)* | Carburantes en ruta + CNMC LKG + MCP + VPS | Fase 1A | PostGIS + Valhalla `:ro` (doble pasada), FastAPI, CNMC LKG, MCP `stdio` | OOM en VPS de 10 GB y trampa del sentido contrario en autovía |
| **Fase 2** | Seguros PDF + `peseta[ai]` + Golden Dataset + Evals | Fase 1B | NER local, BYOK/Ollama, auditoría pólizas, `pytest -m evals` + Langfuse | Fugas de PII, alucinaciones numéricas y bloat en `uvx` |
| **v1.1** *(Post-MVP)* | Vertical Gas Natural | Fase 1B | Peajes RL.1/RL.2/RL.3, TUR, hidrocarburos y mercado libre | Complejidad regulatoria simultánea en v1 |

---

## 2. Fase 0 — Fundaciones del Workspace y CI Base

### Alcance
- Inicializar el *workspace* `uv` en raíz con tres miembros independientes: `packages/core` (`peseta-core`), `packages/cli` (`peseta`) y `packages/server` (`peseta-server`).
- Configurar `ruff` (lint + format), `mypy` o `pyright` en modo estricto sobre `peseta-core`, y `pytest` con *markers* explícitos (`unit`, `integration`, `evals`).
- Crear la estructura de directorios `tests/fixtures/qr/` y `evals/golden_dataset/`.
- Configurar *workflow* de GitHub Actions que ejecute `ruff`, tipado y `pytest -m "not evals and not integration"` en cada PR (`0 €` de coste).

### Criterios de "Hecho" (Definition of Done)
- [x] `uv sync --all-packages` resuelve sin conflictos de versiones.
- [x] `uv run ruff check .` y verificación de tipos pasan con código de salida `0`.
- [x] `uv run pytest -m "not evals and not integration"` ejecuta y pasa en CI.
- [x] Inspección del árbol de dependencias de `peseta` confirma **cero** paquetes de servidor (`fastapi`, `asyncpg`) y **cero** paquetes de ML/NLP (`torch`, `spacy`, `presidio`).

---

## 3. Fase 1A — Vertical Slice: Electricidad 2.0TD extremo a extremo

### Alcance
- **Redactor PII base en `peseta-core`:** regex + validación por *checksum* para DNI/NIE (mod-23), CIF, IBAN (mod-97), CUPS (mod-529), matrícula española, teléfono y correo electrónico, sin dependencias ML externas.
- **Parser QR CNMC blindado:** soporte de URL QR CNMC y colección de **6–8 *fixtures* reales anonimizados en `tests/fixtures/qr/`** cubriendo comas decimales, campos opcionales vacíos, bono social, transiciones de IVA/IEE, cruce de año bisiesto, territorio IGIC/IPSI y rechazo tipado de tarifas no 2.0TD. Como el QR CNMC no incluye los precios unitarios de mercado libre, los *fixtures* se validan contra facturas PVPC (precios públicos) y facturas de mercado libre con los precios de su tarifa declarados junto al *fixture*.
- **Simulador 2.0TD determinista:**
  - Calendario 2.0TD en `peseta-core` (`electricity/calendar.py`) con sábados, domingos y **festivos nacionales no sustituibles de España** (P3 las 24h en `Europe/Madrid`).
  - Importadores de CSV horario (`kWh`) y CSV de maxímetro (`kW` cuartohorario) de Datadis, con manejo explícito de días **DST (23h / 25h)** en `Europe/Madrid` (`fold=0`/`fold=1`).
  - Tabla fiscal versionada por rangos de fecha (`FiscalRuleSet`) con aritmética `Decimal` + `ROUND_HALF_UP`.
  - Cliente PVPC directo (`apidatos.ree.es`) con **troceado mensual automático** (`≤ 1 mes` por petición) y caché TTL en SQLite local.
  - Catálogo curado inicial de mercado libre en `peseta_core/data/cnmc_curated.toml` para validar el cálculo desde el día 1 sin esperar al *worker* CNMC.
  - Recomendador de potencia óptima en múltiplos de `0,1 kW`: firme solo con maxímetro; marcado como **orientativo** (con `warning` de ICP) si solo hay CSV horario o QR.
- **Triple interfaz inicial (`peseta`):**
  - CLI `peseta electricity simulate` (`--qr`, `--datadis-hourly`, `--datadis-maximeter`, `--demo`, `--json`).
  - TUI `Textual` con panel de gasto anual estimado, ahorro potencial detectado y primera pestaña **Electricidad**.
  - Modo `--demo` 100% offline con perfil ficticio realista.

### Criterios de "Hecho" (Definition of Done)
- [x] Los 6–8 *fixtures* de `tests/fixtures/qr/` superan los tests unitarios reproduciendo el importe total de factura a **`0,00 €`** de diferencia tanto en facturas **PVPC** (precios públicos) como en facturas de **mercado libre** (con tarifa unitaria declarada junto al *fixture*), incluyendo comas decimales, campos vacíos, bono social y tramos de IVA/IEE.
- [x] Tests unitarios de calendario 2.0TD (festivos nacionales no sustituibles en P3 24h), días DST de Datadis (`23h` en marzo y `25h` en octubre con `fold=0`/`fold=1`) y troceado mensual de `apidatos.ree.es` pasan al `100%`.
- [x] Tests unitarios del redactor PII base validan `100%` de detección sobre casos válidos y rechazan *checksums* falsos (ej. número de 8 dígitos aleatorio que no cumple letra DNI o IBAN mod-97).
- [x] `uv run peseta --demo` y `uvx --from ./packages/cli --with ./packages/core peseta --demo` *(verificación local pre-PyPI)* arrancan la TUI en `< 3 s` completamente offline.
- [x] `uv run peseta electricity simulate --demo --json` devuelve JSON válido contra el esquema Pydantic de salida y marca explícitamente cuando la recomendación de potencia es orientativa o exacta.

---

## 4. Fase 1B — Carburantes en ruta + CNMC Live LKG + MCP `stdio` + VPS

### Alcance
- **Tiles de Valhalla compilados offline (`infra/valhalla/build_tiles.sh`):**
  - Script reproducible en máquina local que descarga `spain-latest.osm.pbf`, compila tiles **sin elevación/terreno** y los prepara para transferencia al VPS.
  - `infra/docker-compose.yml` montando el directorio de tiles en **solo lectura (`:ro`)** junto a PostgreSQL + PostGIS, FastAPI y *workers*.
- **Backend VPS (`peseta-server`):**
  - *Workers* programados para ESIOS/REE, MITECO (cada 30–60 min, +11.400 estaciones en `fuel_stations` + `fuel_prices_history`) y CNMC live con validación Pydantic + retención **Last-Known-Good (LKG)** y *sanity checks*.
  - Geocodificador Photon/Nominatim con caché persistente en `geocode_cache` (PostGIS).
  - Endpoints FastAPI `/v1/health`, `/v1/pvpc`, `/v1/tariffs/cnmc`, `/v1/fuel/optimize-route`, `/v1/geocode`.
- **Motor Carburantes con doble pasada real:**
  - Entradas `--from` / `--to` / `--via` y parser *best-effort* de `--url` (Google/Apple Maps sin *scraping* HTML).
  - Pipeline completo: `/route` base → PostGIS (`ST_DWithin` + `ST_LineLocatePoint(..., geog::geometry)` + `ST_Azimuth` + filtro opcional de autonomía) → **Pasada 1** (`/sources_to_targets` → Top 5) → **Pasada 2** (5 llamadas reales a `/route` usando **`type: "break"`**, parada real en áreas de servicio sin `heading` rígido sobre el surtidor si el acceso es perpendicular a la autovía).
  - Ranking por `net_cost_eur`, deep link Google Maps (+ enlace Apple Maps con aviso de limitación) y QR Unicode en terminal (`segno`).
  - Pestaña **Carburantes** en la TUI y comando `peseta fuel optimize --json`.
  - Modo degradado sin VPS para electricidad (REE + catálogo curado/caché) y carburantes (MITECO directo + `ORS_API_KEY` opcional).
- **Servidor MCP (`stdio`) y configuración:**
  - *Tools* `simulate_electricity_20td` y `optimize_fuel_route` devolviendo siempre el *envelope* `McpToolResponse` (`data_freshness`, `source`, `degraded_mode`, `taxes_included`, `assumptions`, `warnings`) y **cero PII cruda**.
  - Comando `peseta mcp config --target <claude|cursor|vscode|opencode>` con `--dry-run` y copia de seguridad `.bak`.

### Criterios de "Hecho" (Definition of Done)
- [ ] El stack completo (`docker compose up -d`) corre en el VPS de 10 GB RAM con el volumen de tiles Valhalla en `:ro`, consumo en runtime `< 2 GB` RAM para Valhalla (verificado vía `docker stats`) y cero procesos de compilación de tiles en el VPS *(manifiestos, montaje `:ro`, presupuesto `mem_limit <= 6 GiB` y `build_tiles.sh` validados estáticamente en `tests/unit/test_infra_manifests.py`; pendiente despliegue en VPS real)*.
- [x] Test de regresión geoespacial en autovía de calzadas separadas demuestra que una gasolinera barata situada en el sentido contrario sufre el desvío real en la Pasada 2 (`/route` con `type: "break"` sin `heading` rígido sobre el surtidor) y queda por detrás de una alternativa en sentido de marcha con menor coste neto.
- [x] Test de resiliencia CNMC: inyectar un *payload* corrupto/vacío en el *worker* deja el snapshot nuevo como `rejected` y mantiene intacto `is_lkg = TRUE` con `warnings` visibles.
- [x] Test de caída del VPS: con `PESETA_API_URL` apuntando a un servidor inalcanzable, `peseta electricity simulate` completa vía fallback local + `apidatos.ree.es` señalando `degraded_mode: true`.
- [x] `peseta mcp config --target cursor --dry-run` muestra un *merge* JSON válido sin destruir configuraciones previas; la ejecución real crea `.bak`; los tests de contrato MCP fallan si aparece cualquier DNI, IBAN o CUPS completo en el JSON de respuesta.

---

## 5. Fase 2 — Seguros PDF, `peseta[ai]`, Golden Dataset y Evals + Langfuse

### Alcance
- **Extra opcional `peseta[ai]`:**
  - NER local (`Presidio` / `GLiNER` / `spaCy`) ejecutado después del redactor determinista de `peseta-core` para ofuscar nombres y direcciones postales libres antes de cualquier envío BYOK.
  - Adaptadores BYOK (OpenAI / Anthropic / Gemini) y soporte local vía Ollama.
- **Vertical Seguros (Coche, Hogar, Salud) + fallback facturas PDF sin QR:**
  - Separación de Condiciones Particulares vs Generales, extracción `Pydantic` obligando `source_quote` y `page_number` en primas, capitales, franquicias y exclusiones.
  - Cálculo determinista en `peseta-core` de fecha límite legal de preaviso (1 mes antes del vencimiento, art. 22 Ley 50/1980).
  - Pestaña **Seguros** en TUI con tabla comparativa y *tool* MCP `audit_insurance_policies`.
- **Golden Dataset, Evals y Observabilidad:**
  - `evals/golden_dataset/` con pólizas sintéticas/anonimizadas y facturas sin QR + *ground truth*.
  - Suite `pytest -m evals` con las 4 métricas duras y registro de trazas/puntuaciones en **Langfuse**.
  - *Workflow* de GitHub Actions manual/nocturno para ejecutar los Evals sin encarecer las PRs diarias.

### Criterios de "Hecho" (Definition of Done)
- [x] `uv run peseta --demo` y `uvx --from ./packages/cli --with ./packages/core peseta --demo` *(verificación local pre-PyPI)* siguen instalando/ejecutando cero dependencias de ML/NLP en el entorno base; `pip/uv` con `peseta[ai]` habilita NER local + extractor PDF.
- [x] El *harness* `evals/runner.py` + `tests/evals/test_golden_evals.py` cubre los 6 PDFs del Golden Dataset (`pytest -m evals --collect-only`) y supera los cuatro umbrales estrictos en meta-tests offline (`0 €`, `tests/unit/test_eval_harness.py`) verificando el rechazo ante desvío de `0,01 €`, error de 1 día, citas inventadas y fugas PII:
  - Error en cifras monetarias (primas, capitales, franquicias, totales): **`0,00 €`**.
  - Exactitud en fecha de vencimiento y fecha límite de preaviso legal: **`100%`**.
  - *Grounding* verificable: **`100%`** de las citas `source_quote` localizadas literalmente en la `page_number` del PDF.
  - Fugas de PII en *payload* saliente o salida estructurada: **`0`**.
- [x] Las trazas, coste estimado por documento, latencia y *scores* por métrica hacia Langfuse quedan verificados mediante *mocks* (`tests/unit/test_eval_harness.py`) con puerta `assert_no_pii` y degradación limpia a `NoOpEvalTracer`.
- [ ] Ejecución real programada/manual de `pytest -m evals` contra LLM BYOK/Ollama + instancia viva de Langfuse (listo en `.github/workflows/evals.yml`, pendiente de credenciales en vivo).

---

## 6. v1.1 (Post-MVP) — Vertical Gas Natural & Hardening

- [x] Soporte de peajes de acceso **RL.1, RL.2 y RL.3**, inferencia automática y detección de peaje mal asignado.
- [x] Tarifa regulada **TUR** (BOE), impuesto especial sobre hidrocarburos (`IEH`), conversión `m3 → kWh` (`PCS`), término fijo, alquiler de contador, transiciones `IVA 5% → 10% → 21%` / `IGIC` / `IPSI` y comparativa contra ofertas de mercado libre.
- [x] Integración completa en CLI (`peseta gas simulate`), 4.ª pestaña **Gas** en TUI (junto con barra de ahorro combinado, modal de ayuda `?` y layout *responsive* `100x30`/`120x36`), *tool* MCP `simulate_gas_tur` e informes exportables en Markdown (`peseta report` / `--report-md`).

---

## 7. Matriz de riesgos y mitigaciones

| Riesgo técnico | Impacto | Probabilidad | Mitigación cerrada en el diseño |
| :--- | :--- | :--- | :--- |
| **Cambio de formato o caída del comparador CNMC** | Alto | Alta | Validación Pydantic + retención **LKG** en PostGIS + catálogo curado embebido en `peseta-core` como Plan B inmediato. |
| **OOM en el VPS de 10 GB al construir grafo viario** | Crítico | Alta (si se usa OSRM o build en VPS) | Valhalla compilado **offline en máquina local** sin elevación y montado `:ro` en el VPS (`~0,5–1,5 GB` RAM en runtime). |
| **Desvío falso en autovía por gasolinera en sentido contrario** | Alto | Alta | **Doble pasada real:** PostGIS (`ST_LineLocatePoint(..., ::geometry)`) + `sources_to_targets` (Top 5) + 5× `/route` con `type: "break"` (sin `heading` rígido sobre el surtidor en accesos perpendiculares). |
| **Rotura de URLs acortadas o consentimiento de Google/Apple Maps** | Medio | Media-Alta | `--from`/`--to`/`--via` como entrada primaria estable; parser `--url` *best-effort* sin *scraping* HTML y con errores accionables. |
| **Descuadre fiscal al céntimo en facturas de distintos años** | Alto | Alta | `FiscalRuleSet` versionado por rango de fechas y territorio, aritmética `Decimal` (`ROUND_HALF_UP`) y 6–8 *fixtures* reales en `tests/fixtures/qr/`. |
| **Fuga de DNI / IBAN / CUPS hacia LLM externo o servidor MCP** | Crítico | Media | Redactor determinista con *checksum* en paquete base + puerta *fail-closed* + NER local en `peseta[ai]` + prohibición de PII cruda en MCP. |
| **Arranque lento o fallo de `uvx peseta` por deps pesadas** | Alto | Alta (sin separación) | Monorepo `uv` desacoplado: `peseta-core` puro, `peseta` ligero (`segno`, sin `libzbar0` ni ML) y `peseta[ai]` opcional para Fase 2. |
