# Benchmarks de Rendimiento (`peseta v0.2.0`)

Mediciones reproducibles en este VPS Linux (`x86_64`, Python `3.12.16`) mediante [`scripts/bench_core.py`](../scripts/bench_core.py):

```bash
uv run python scripts/bench_core.py --cli-runs 5 --iterations 1000
```

## 1. Cold-Start CLI (Antes vs Después de *Lazy Imports*)

Eliminando importaciones ansiosas en el arranque de `peseta_cli.cli` (`fastmcp`, `textual`, `segno`, `httpx`, `peseta_cli.ai`, `rich.table`, cargadores no usados) mediante PEP 562 (`__getattr__`) y `TYPE_CHECKING`:

- **Import time directo (`python -X importtime -c "import peseta_cli.cli"`):** `1.162,2 ms` → **`42,5 ms`** (**`27,3×`** más rápido).

| Comando | Media Antes (ms) | Media Después (ms) | Mediana Después (ms) | Mejora |
| :--- | ---: | ---: | ---: | ---: |
| `.venv/bin/peseta --version` | `1.430,5` | **`183,6`** | `188,4` | **`7,8×`** |
| `uv run peseta --version` | `1.602,3` | **`225,1`** | `228,5` | **`7,1×`** |
| `.venv/bin/peseta electricity simulate --demo --json` | `1.518,2` | **`285,4`** | `278,0` | **`5,3×`** |
| `uv run peseta electricity simulate --demo --json` | `1.509,1` | **`292,6`** | `279,7` | **`5,2×`** |
| `.venv/bin/peseta gas simulate --demo --json` | `1.580,6` | **`264,9`** | `260,3` | **`6,0×`** |
| `uv run peseta gas simulate --demo --json` | `1.459,8` | **`278,3`** | `279,8` | **`5,2×`** |

*(Promedio y mediana sobre 5 ejecuciones de subproceso secuenciales).*

---

## 2. Throughput en Memoria de `peseta-core` (`1.000` iteraciones)

Con expresiones regulares precompiladas en `peseta_core.privacy`, fast-path sin copias en `contains_pii`/`assert_no_pii`, `@lru_cache` sobre catálogos estáticos/reglas fiscales/calendario 2.0TD y normalización selectiva por página en `verify_grounding`:

| Carga (`1.000` iteraciones) | Throughput (`ops/s`) | Latencia `p50` (ms) | Latencia `p95` (ms) | Tiempo total (`1.000` ops) |
| :--- | ---: | ---: | ---: | ---: |
| Electricidad 2.0TD (`simulate_bill`, `168h`) | **`3.354,3`** | `0,2832` | `0,3469` | `298,1 ms` |
| Gas Natural TUR (`simulate_gas_bill`, `60d`) | **`62.366,9`** | `0,0144` | `0,0213` | `16,0 ms` |
| PII 2-pasos (`redact_pii` + `assert_no_pii`) | **`5.655,0`** | `0,1656` | `0,2134` | `176,8 ms` |
| Grounding literal (`verify_policy_grounding`) | **`8.045,1`** | `0,1158` | `0,1544` | `124,3 ms` |

---

## 3. Servidor Live (`peseta-server` + PostGIS + Valhalla) — Antes vs Después

Mediciones reales contra el stack Docker (`http://127.0.0.1:8010`, `11.412` gasolineras MITECO activas en PostGIS, grafo `spain-latest.osm.pbf` en Valhalla `:ro`) ejecutando:

```bash
uv run python scripts/bench_server.py
```

### Hallazgo real resuelto en PostgreSQL + PostGIS

Al perfilar `POST /v1/fuel/optimize-route` bajo tráfico sostenido en el contenedor `api`, las ejecuciones `1..5` del pool `asyncpg` utilizaban un *custom plan* con el índice `GIST` (`~63 ms`), pero a partir de la ejecución `#6` PostgreSQL (`plan_cache_mode = auto`) conmutaba a un *generic plan* sobre la polilínea WKT de `~3.056` vértices (`64 KB`), disparando la consulta espacial a **`3.043,7 ms`**.

Con cuatro optimizaciones combinadas en `peseta-server`:
1. Pool PostgreSQL con `server_settings={"plan_cache_mode": "force_custom_plan"}`, `min_size=2`, `max_size=12` -> **`EXPLAIN ANALYZE` en ejecución #7 confirma `Index Scan using idx_fuel_stations_geog` en `60,85 ms` (`50×` mejora en consulta PostGIS)**.
2. CTE en 2 etapas en [`PostgresServerRepository.query_corridor_stations`](../packages/server/src/peseta_server/db/repository.py) (`ST_Simplify(..., 0.0002)` para el filtro de corredor de `4 km` y cálculo de `ST_LineLocatePoint`/`ST_Azimuth` únicamente tras el `LIMIT 30`).
3. Cliente `httpx.AsyncClient` compartido en `lifespan` (`max_connections=60`, `max_keepalive_connections=20`) y paralelización de Pasada 2 (`asyncio.gather`) en `FuelRouteOrchestrator.optimize`.
4. Caché TTL en memoria (`30s` lecturas LKG/PVPC, `5s` `/v1/health`) + `ETag`/`Cache-Control` (`304 Not Modified`) + `GZipMiddleware(minimum_size=512)`.

### Comparativa de carga (`scripts/bench_server.py`, `0,00%` de errores en todos los escenarios)

| Escenario | Conc | RPS Antes | RPS Después | p50 Antes (ms) | p50 Después (ms) | p95 Después (ms) | Mejora |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/health` | `1` | `54,27` | **`473,39`** | `17,76` | **`1,99`** | `2,56` | **`8,7×` RPS / `8,9×` latencia** |
| `GET /v1/health` | `10` | `79,63` | **`558,48`** | `120,46` | **`13,99`** | `29,66` | **`7,0×` RPS / `8,6×` latencia** |
| `GET /v1/health` | `25` | `83,48` | **`512,83`** | `280,70` | **`35,04`** | `117,54` | **`6,1×` RPS / `8,0×` latencia** |
| `GET /v1/tariffs/cnmc` | `1` | `293,44` | **`322,34`** | `3,36` | **`2,96`** | `4,20` | `1,10×` RPS |
| `GET /v1/tariffs/cnmc` | `10` | `347,76` | **`532,25`** | `22,36` | **`15,59`** | `29,51` | **`1,53×` RPS / `1,43×` latencia** |
| `GET /v1/tariffs/cnmc` | `25` | `322,92` | **`431,35`** | `53,18` | **`37,84`** | `129,87` | **`1,34×` RPS / `1,41×` latencia** |
| `GET /v1/pvpc` | `1` | `279,26` | **`391,59`** | `3,55` | **`2,41`** | `3,48` | **`1,40×` RPS / `1,47×` latencia** |
| `GET /v1/pvpc` | `10` | `380,75` | **`557,36`** | `19,78` | **`12,93`** | `28,58` | **`1,46×` RPS / `1,53×` latencia** |
| `GET /v1/pvpc` | `25` | `355,00` | **`473,12`** | `53,71` | **`37,09`** | `104,34` | **`1,33×` RPS / `1,45×` latencia** |
| `POST /v1/fuel/optimize-route` | `1` | `0,34` | **`1,75`** | `3.755,74` | **`559,32`** | `610,52` | **`5,15×` RPS / `6,71×` latencia** |
| `POST /v1/fuel/optimize-route` | `10` | `3,00` | **`3,14`** | `2.881,09` | **`2.836,95`** | `3.401,41` | `1,05×` RPS |
| `POST /v1/fuel/optimize-route` | `25` | `1,72` | **`3,28`** | `7.413,66` | **`5.505,16`** | `7.525,68` | **`1,91×` RPS / `1,35×` latencia** |

### Consumo de RAM en Docker Compose (`docker stats --no-stream` tras la prueba de carga)

| Contenedor | Uso RAM / Límite | % Límite |
| :--- | ---: | ---: |
| `infra-api-1` | `65,4 MiB / 512 MiB` | `12,77%` |
| `infra-worker-1` | `35,9 MiB / 512 MiB` | `7,00%` |
| `infra-valhalla-1` | `624,2 MiB / 2 GiB` | `30,48%` |
| `infra-postgres-1` | `136,6 MiB / 1,5 GiB` | `8,89%` |

---

## 4. Actualización `v0.3.0-dev` (Cold-Start, Gas QR, Telco Combinatorio y VPS vivo)

Mediciones reales tras incorporar `peseta gas` QR, worker CNMC en vivo, `peseta telco` (60 ofertas en 11 operadores) y `peseta seguros comparar/baja`:

### Cold-Start CLI (media de 5 ejecuciones `.venv/bin/peseta`)

| Comando | Media (ms) | Mediana (ms) | Mín (ms) | Máx (ms) | Objetivo |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `.venv/bin/peseta --version` | **`17,6`** | `19,8` | `13,6` | `20,8` | `< 50 ms` (OK) |
| `.venv/bin/peseta --help` | **`214,2`** | `215,9` | `204,3` | `224,2` | `< 250 ms` (OK) |
| `.venv/bin/peseta describe --json` | **`312,1`** | `310,8` | `294,5` | `324,0` | Agente compacto |
| `.venv/bin/peseta luz --demo --json` | **`322,1`** | `316,9` | `313,7` | `337,2` | — |
| `.venv/bin/peseta gas --demo --json` | **`333,9`** | `337,1` | `308,1` | `363,3` | — |
| `.venv/bin/peseta telco --demo --json` | **`336,0`** | `335,9` | `316,2` | `355,4` | — |

### Throughput en Memoria de `peseta-core` (`1.000` iteraciones)

| Carga | `ops/s` | `p50` (ms) | `p95` (ms) | Total (ms) |
| :--- | ---: | ---: | ---: | ---: |
| Electricidad 2.0TD (`simulate_bill`, 168h) | **`3.337,5`** | `0,2832` | `0,3762` | `299,6` |
| Gas Natural TUR (`simulate_gas_bill`, 60d) | **`64.934,2`** | `0,0142` | `0,0208` | `15,4` |
| Gas QR CNMC (`parse_cnmc_gas_qr`) | **`12.062,4`** | `0,0776` | `0,1085` | `82,9` |
| Telco combinatorio (`optimize_telco_bundle`, 60 ofertas, 2 líneas) | **`286,1`** | `3,3705` | `3,9071` | `3.495,8` |
| PII 2-pasos (`redact_pii` + `assert_no_pii`) | **`4.468,0`** | `0,2177` | `0,2487` | `223,8` |
| Grounding literal (`verify_policy_grounding`) | **`7.569,0`** | `0,1293` | `0,1455` | `132,1` |

### Carga `peseta-server` `v0.3.0-dev` (`0,00%` errores en todos los escenarios)

| Escenario | Req | Conc | RPS | `p50` (ms) | `p95` (ms) | `p99` (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/health` | 25 | 1 | `354,36` | `2,64` | `3,84` | `5,00` |
| `GET /v1/health` | 60 | 10 | `530,49` | `16,84` | `33,02` | `36,06` |
| `GET /v1/health` | 100 | 25 | `492,60` | `31,81` | `112,26` | `151,12` |
| `GET /v1/tariffs/cnmc` | 60 | 10 | `377,57` | `24,30` | `36,25` | `41,68` |
| `GET /v1/pvpc` | 60 | 10 | `368,15` | `22,04` | `46,42` | `57,12` |
| `POST /v1/fuel/optimize-route` | 10 | 1 | `1,65` | `608,15` | `636,90` | `641,68` |
| `POST /v1/fuel/optimize-route` | 20 | 10 | `3,03` | `2.985,78` | `3.870,47` | `4.001,45` |
| `POST /v1/fuel/optimize-route` | 25 | 25 | `3,20` | `5.781,32` | `7.706,82` | `7.796,01` |

RAM tras la prueba de carga: `infra-api-1` `69,01 MiB / 512 MiB`, `infra-worker-1` `35,86 MiB / 512 MiB`, `infra-valhalla-1` `624,2 MiB / 2 GiB` (`30,48%`), `infra-postgres-1` `136,6 MiB / 1,5 GiB`.

---

## 5. Re-Benchmark `v0.3.1-hardening` (DP exacto `telco`, Hardening HTTP y VPS vivo)

### Cold-Start CLI (media de 5 ejecuciones `.venv/bin/peseta`, `scripts/bench_core.py`)

| Comando | Media (ms) | Mediana (ms) | Mín (ms) | Máx (ms) | Objetivo |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `.venv/bin/peseta --version` | **`12,5`** | `12,4` | `11,8` | `13,0` | `< 50 ms` (OK) |
| `.venv/bin/peseta --help` | **`194,6`** | `193,6` | `191,2` | `199,0` | `< 250 ms` (OK) |
| `.venv/bin/peseta describe --json` | **`286,9`** | `284,9` | `282,0` | `298,0` | Agente compacto |
| `.venv/bin/peseta luz --demo --json` | **`305,9`** | `310,5` | `287,5` | `322,5` | — |
| `.venv/bin/peseta gas --demo --json` | **`279,3`** | `277,7` | `273,4` | `288,6` | — |
| `.venv/bin/peseta telco --demo --json` | **`290,1`** | `287,4` | `279,7` | `301,7` | — |

### Throughput en Memoria de `peseta-core` (`1.000` iteraciones)

| Carga | `ops/s` | `p50` (ms) | `p95` (ms) | Total (ms) |
| :--- | ---: | ---: | ---: | ---: |
| Electricidad 2.0TD (`simulate_bill`, 168h) | **`3.453,5`** | `0,2839` | `0,3181` | `289,6` |
| Gas Natural TUR (`simulate_gas_bill`, 60d) | **`67.289,5`** | `0,0144` | `0,0160` | `14,9` |
| Gas QR CNMC (`parse_cnmc_gas_qr`) | **`12.924,9`** | `0,0740` | `0,0913` | `77,4` |
| Telco combinatorio (`optimize_telco_bundle`, 60 ofertas, 2 líneas) | **`298,8`** | `3,2200` | `3,8944` | `3.346,5` |
| **Telco peor caso (10 líneas heterogéneas + 1000 Mbps + fijo, DP exacto)** | **`552,5`** | **`1,81`** (media) | `2,65` (máx) | `1,50` (mín) |
| PII 2-pasos (`redact_pii` + `assert_no_pii`) | **`4.292,5`** | `0,2219` | `0,3015` | `233,0` |
| Grounding literal (`verify_policy_grounding`) | **`6.722,8`** | `0,1371` | `0,2129` | `148,7` |

### Carga `peseta-server` `v0.3.1-hardening` (tras activar rate limiter y headers ASGI)

| Escenario | Req | Conc | RPS | `p50` (ms) | `p95` (ms) | `p99` (ms) | Err % |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/health` | 25 | 1 | **`534,66`** | **`1,84`** | `1,93` | `1,98` | `0,00%` |
| `GET /v1/health` | 60 | 10 | **`520,41`** | **`16,24`** | `31,74` | `32,53` | `0,00%` |

---

## 6. Benchmark `v0.4.0` — Rutas locales y Branch-and-Bound (50 rutas reales en España)

Comparativa real en `TMP_HOME` aislado contra `valhalla1.openstreetmap.de` (`G95E5`, `45 L`, `6,5 L/100km`, `451` llamadas HTTP espaciadas `0,95 s`, **`0` HTTP 429**, **`0` reintentos 5xx**):

| Estrategia | Llamadas (mín / media / máx) | Acierto al céntimo (`≤0,01 €`) vs REF7 / ORACLE | Brecha media / máx vs REF7 | Desvío medio real | Trampas `≥5` / `≥10 km` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`S1` Lineal (`2×d`)** | `1 / 1,00 / 1` | `62%` / `62%` (`31/50`) | `0,055 €` / `0,42 €` | `3,69 km` | `12` / `5` |
| **`S2` Top 2 fijo** | `3 / 3,00 / 3` | `84%` / `84%` (`42/50`) | `0,023 €` / `0,33 €` | `3,10 km` | `8` / `4` |
| **`S6` Branch-and-Bound (tope 3)** | `2 / 3,32 / 4` | `92%` / `92%` (`46/50`) | `0,010 €` / `0,29 €` | `2,83 km` | `7` / `3` |
| **`S3` Top 3 fijo** | `4 / 4,00 / 4` | `92%` / `92%` (`46/50`) | `0,010 €` / `0,29 €` | `2,83 km` | `7` / `3` |
| **`S5` Branch-and-Bound (tope 5, adoptado)** | `2 / 4,16 / 6` | **`94%` / `94%` (`47/50`)** | **`0,004 €` / `0,08 €`** | **`2,63 km`** | **`6` / `2`** |
| **`S4` Top 3 adaptativo** | `4 / 4,40 / 6` | `92%` / `92%` (`46/50`) | `0,005 €` / `0,08 €` | `2,65 km` | `6` / `2` |
| **`S7` Matriz bloques + Top 1** | `3 / 4,58 / 8` | `96%` / `94%` | `0,010 €` / `0,44 €` | `2,62 km` | `6` / `2` |
| **`S8` Matriz bloques + Top 2** | `4 / 5,58 / 9` | `98%` / `96%` | `0,001 €` / `0,04 €` | `2,50 km` | `5` / `2` |
| **`REF7` Matriz bloques + Top 5** | `4 / 8,30 / 12` | `100%` / `98%` (`49/50`) | `0,000 €` / `0,00 €` | `2,50 km` | `5` / `2` |

- **`Branch-and-Bound (tope 5)`** demostró **optimalidad global exacta en `42/50` (`84%`)** rutas (`44%` resueltas en `≤ 3` llamadas), batió a `REF7` por `-0,54 €` en *Albacete → Madrid* en solo `2` llamadas y evitó los `27` splits `HTTP 400` causados por el límite de `150 km` en `/sources_to_targets` de FOSSGIS.
- **Latencia local `peseta ruta` (sin `--verificar-desvio`):** `~1,5 s` en frío (MITECO provincial + Photon paralelo + 1 `/route`) / `~0,7 s` en caliente (caché SQLite v6).
- **Tamaño SQLite v6 típico (`luz` + `gas` + `ruta`):** `~660 KB`.
- **Cold-start CLI `v0.4.0` (`.venv/bin/peseta`, 5 ejecuciones):** `--version` **`15,5 ms` media** (`14,4–17,6 ms`), `--help` **`244,9 ms` media** (`221,4–268,6 ms`), `BAD_IMPORTS: []`.
| `POST /v1/fuel/optimize-route` | 10 | 1 | **`1,97`** | **`507,12`** | `512,57` | `512,57` | `0,00%` |

*(Nota de endurecimiento: las ráfagas concurrentes de `25+` peticiones desde el gateway NAT de `infra_default` `10.0.5.1` activaron correctamente el rate limiter `429 Too Many Requests` + `Retry-After` porque `10.0.5.0/24` no se incluye por defecto en `PESETA_FORWARDED_ALLOW_IPS`, evitando spoofing desde redes Docker ajenas a `coolify` `10.0.1.0/24`.)*

RAM Docker tras la prueba de carga (`v0.3.1-hardening`):
- `infra-api-1`: `62,68 MiB / 512 MiB` (`12,24%`)
- `infra-worker-1`: `65,32 MiB / 512 MiB` (`12,76%`)
- `infra-valhalla-1`: `623,1 MiB / 2 GiB` (`30,42%`)
- `infra-postgres-1`: `80,93 MiB / 1,5 GiB` (`5,27%`)

### Cold-start post-hotfix auditoría `v0.3.1` (5 ejecuciones `.venv/bin/peseta`)

| Comando | Media (ms) | Mín (ms) | Máx (ms) | Objetivo |
| :--- | ---: | ---: | ---: | :--- |
| `.venv/bin/peseta --version` | **`12,2`** | `11,8` | `12,8` | `< 50 ms` (OK) |
| `.venv/bin/peseta --help` | **`204,9`** | `194,5` | `213,2` | `< 250 ms` (OK) |

---

## 7. Overhaul `feat/perf-ux-accuracy-overhaul` (Rendimiento, UX y Suite de Aciertos)

Mediciones reproducibles en este VPS Linux (`x86_64`, Python `3.12.16`) comparando `main` (`7d1f5f8`, `v0.7.1`) frente a `feat/perf-ux-accuracy-overhaul` con:

```bash
uv run python scripts/bench_core.py --cli-runs 5 --iterations 400 --accuracy --strict-accuracy
uv run python scripts/audit_mcp_context.py
```

### Cold-Start CLI (mediana en ms)

| Comando | Antes (`7d1f5f8`) | Después | Mejora |
| :--- | ---: | ---: | :--- |
| `.venv/bin/peseta --version` | `12,7` | `14,5` | Estable (`< 20 ms`) |
| `.venv/bin/peseta --help` | `22,2` | `25,4` | Estable (`< 30 ms`, sin `...` ni inglés) |
| `.venv/bin/peseta luz --help` | `223,8` | `213,9` | `-4,4%` |
| `.venv/bin/peseta describe --json` | `284,5` | **`51,7`** | **`5,5×` más rápido** (fast-path sin Typer) |
| `.venv/bin/peseta luz --demo --json` | `464,6` | **`400,0`** | **`-64,6 ms` (`-13,9%`)** |
| `.venv/bin/peseta gas --demo --json` | `459,3` | **`385,8`** | **`-73,5 ms` (`-16,0%`)** |
| `.venv/bin/peseta ruta --demo --json` | `462,8` | **`391,0`** | **`-71,8 ms` (`-15,5%`)** |
| `.venv/bin/peseta telco --demo --json` | `493,3` | **`396,5`** | **`-96,8 ms` (`-19,6%`)** |

### Throughput y Latencia en Memoria (`scripts/bench_core.py`, `15` motores)

| Carga | Antes (`p50` ms) | Después (`p50` ms) | `ops/s` Después | Mejora |
| :--- | ---: | ---: | ---: | :--- |
| Electricidad 2.0TD (`simulate_bill`, 168h) | `0,2859` | `0,2793` | `3.398,0` | `+1,1%` `ops/s` |
| Electricidad 8.760h × 8 tarifas (`compare_tariffs`) | `107,63` | **`14,4603`** | `68,9` | **`7,4×` más rápido** (`0,00 €` diff) |
| Gas Natural TUR (`simulate_gas_bill`, 60d) | `0,0143` | `0,0145` | `67.081,0` | Estable |
| Gas QR CNMC (`parse_cnmc_gas_qr`) | `0,0747` | `0,0722` | `13.328,3` | `+4,1%` `ops/s` |
| Calefacción (`compare_heating_systems`) | — | `0,7139` | `1.385,4` | Nuevo en suite |
| Solar autoconsumo 8.760h | `38,12` | **`16,9768`** | `58,5` | **`2,2×` más rápido** |
| Fuel Multi-Stop DP (550 est, Málaga→Bilbao) | `56,02` | **`13,5931`** | `73,3` | **`4,1×` más rápido** |
| EV Multi-Stop DP (150 carg, 900 km) | `318,97` | **`38,9334`** | `25,5` | **`8,2×` más rápido** |
| Proyección corredor (11.400 est × 3.000 pts) | `1.287,85` | **`61,6202`** | `15,9` | **`20,9×` más rápido** (grid 2D) |
| Telco combinatorio (106 ofertas) | `4,3455` | **`1,4562`** | `683,9` | **`3,3×` `ops/s`** |
| Hipoteca (`analyze_mortgage_bonuses`) | — | `28,1005` | `34,7` | Nuevo en suite |
| Franquicia seguros (`analyze_insurance_deductible`) | — | `0,0468` | `20.309,5` | Nuevo en suite |
| PII 2-pasos (`redact_pii + assert_no_pii`) | `0,2292` | **`0,1587`** | `5.944,9` | **`+45,8%` `ops/s`** |
| `assert_no_pii` JSON limpio 15 KB | `9,278` | **`3,8834`** | `252,6` | **`2,4×` más rápido** |
| Grounding literal (`verify_policy_grounding`) | `0,1398` | `0,1381` | `6.769,9` | `+2,7%` `ops/s` |

### Contexto MCP (`audit_mcp_context.py`)

| Métrica | Antes (`7d1f5f8`) | Después | Cambio |
| :--- | ---: | ---: | :--- |
| `tools/list` (19/19 anotadas) | `19.182 B` | **`18.665 B`** | **`-517 B`** (`<= 19.500 B`) |
| `MCP demo calls (15)` total | `93.561 B` | **`82.142 B`** | **`-12,2%`** (media `5.476 B`) |
| `optimize_telco_bundle` (`compact`) | `10.166 B` | **`5.647 B`** | **`-44,5%`** |
| `compare_heating_systems` (`compact`) | `3.839 B` | **`2.193 B`** | **`-42,9%`** |
| `generate_executive_report` (`compact`) | `8.848 B` | **`4.303 B`** | **`-51,4%`** |

### Suite Determinista de Aciertos (`--accuracy --strict-accuracy`, `exit 0`)

| Check | Estado | Resultado |
| :--- | :---: | :--- |
| `fuel_dp_vs_bruteforce` | `PASS` | `dp=26.09€ vs oracle=25.71€ (diff=0.38€)` |
| `ev_dp_feasibility` | `PASS` | `stops=2, min_soc=10.0%, dest_soc=15.0%, cost_diff=0.00€, energy_diff=0.00kWh` |
| `telco_dp_vs_exhaustive` | `PASS` | `opt=558.00€/año vs exhaustive=558.00€/año (diff=0.00€)` |
| `solar_seasonal_accuracy` | `PASS` | `365d=502.44€, jun7=501.38€ (-0.2%), dec7=503.83€ (+0.3%)` *(antes: `-12,3%` / `-35,9%`)* |
| `pii_precision_recall_f1` | `PASS` | `P=1.00 R=1.00 F1=1.00 (tp=7 fp=0 tn=7 fn=0)` |
| `maps_url_security_and_parser` | `PASS` | `11/11 (100.0%)` |
| `electricity_8760h_parity` | `PASS` | `8 tarifas, max_diff=0.00€` |
