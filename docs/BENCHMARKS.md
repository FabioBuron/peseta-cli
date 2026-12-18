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
| `infra-worker-1` | `34,01 MiB / 512 MiB` | `6,64%` |
| `infra-valhalla-1` | **`574,4 MiB / 2 GiB`** | `28,05%` |
| `infra-postgres-1` | `135,6 MiB / 1,5 GiB` | `8,83%` |
