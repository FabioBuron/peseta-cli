# Notas de lanzamiento — `peseta v0.5.1`

Fecha: `2026-12-23`

**`peseta v0.5.1` reduce la latencia en frío de `peseta ruta --ev` en un `81,8%` de mediana (`33,2 s → 6,0 s`, hasta `15×` en rutas interurbanas)** corrigiendo el sobretroceado por densidad de vértices en MITECO REVE y añadiendo descarga paralela acotada (`max_workers=4`) con corte inmediato ante `HTTP 429`.

---

## Comparativa real: `v0.5.0` vs `v0.5.1` (30 rutas EV por España)

Benchmark reproducible en `docs/EV_BENCHMARK_30_ROUTES.md` (`scripts/benchmark_ev_routes.py`, Valhalla público + Photon + MITECO REVE, pausa `>= 1,6 s`):

| Métrica | `v0.5.0` | `v0.5.1` | Cambio |
| :--- | ---: | ---: | :--- |
| Éxitos / Errores / HTTP 429 | `30 / 30` · `0` · `No` | **`30 / 30` · `0` · `No`** | Estable |
| Rutas degradadas | `0` | **`0`** | Estable |
| Cobertura live `reve_live` | `51 / 53` (`96,2%`) | **`51 / 52` (`98,1%`)** | **`+1,9 pp`** |
| **Mediana en frío (red + DP)** | `33.183,6 ms` | **`6.045,2 ms`** | **`-81,8%` (`5,5×`)** |
| `EV-07` Madrid → Valencia (361 km) | `54.052,7 ms` | **`5.380,5 ms`** | **`-90,0%` (`10,0×`)** |
| `EV-09` Palencia → Madrid (259 km) | `38.010,0 ms` | **`6.327,7 ms`** | **`-83,4%` (`6,0×`)** |
| `EV-14` Bilbao → Zaragoza (305 km) | `68.370,1 ms` | **`4.504,3 ms`** | **`-93,4%` (`15,2×`)** |
| `EV-29` Bilbao → Málaga (930 km) | `93.736,9 ms` | **`23.071,6 ms`** | **`-75,4%` (`4,1×`)** |
| `EV-30` Barcelona → Sevilla (1.010 km) | `48.698,6 ms` | **`24.199,9 ms`** | **`-50,3%` (`2,0×`)** |
| `bench.db` (30 rutas + cachés `Z1`) | `1.851.392 B` (`1.808,0 KiB`) | **`548.864 B` (`536,0 KiB`)** | **`-70,4%`** |

*(Nota: la API pública de REVE devuelve `HTTP 400` con `per_page=50` o `100`, por lo que se mantiene `_REVE_PER_PAGE = 25`.)*

---

## Cambios técnicos

- **`_build_corridor_tiles` (`packages/cli/src/peseta_cli/clients/ev_chargers.py`):** elimina el cálculo basado en número de vértices (`(n // 80) + 1`) que saturaba `14` cajas en rutas de Valhalla con `~3.000` puntos; ahora calcula `tile_count` únicamente por distancia real acumulada (`ceil(route_km / 90.0)`, mín. `4` si `span > 1.2°`) y particiona equitativamente con `bisect_left` sobre km acumulados.
- **`_fetch_from_reve` + `_fetch_single_reve_tile`:** descarga paralela con `ThreadPoolExecutor(max_workers=4)` y `httpx.Limits` (cuando el cliente es propio; secuencial si se inyecta `http_client`), fusión determinista en orden `0..N-1` y cancelación inmediata vía `threading.Event` ante `HTTP 429`.
- **Tests de regresión:** `test_corridor_tiling_scales_by_distance_not_vertex_density` y `test_reve_parallel_fetch_deterministic_and_aborts_on_429` en `tests/unit/test_v050_phase2_ev_multistop.py`.

---

## Instalación rápida (`uvx peseta`)

```bash
uvx --no-cache --refresh peseta ruta "Palencia" "Madrid" --ev --bateria-kwh 60 --consumo-ev 17 --potencia-dc 150 --json
```

---

## Verificación

- Versiones sincronizadas a `0.5.1` (`peseta-core>=0.5.1,<0.6.0`), `uv.lock` y `13` JSON Schemas sin *drift*.
- `ruff check --no-cache .`, `ruff format --check .` (`209` archivos) y `mypy --strict` (`103` archivos) en verde.
- Suite unitaria: **`516 passed, 36 deselected in 206.32s`** · Cobertura global: **`94,80%`** (`14.472/15.265` stmts, `95%`).
- Seguridad y empaquetado: `bandit -ll` (`36.443` LOC: **`0 High`, `0 Medium`**, `36 Low`, `0 #nosec`), `pip-audit --desc` (**`0 CVEs`**), `BASE_EXPORT_CLEAN=True`, `TREE_CLEAN=True`, `RelLinks=0`, `PII_CLEAN=True`.
- Wheels `0.5.1`: `peseta-0.5.1-py3-none-any.whl` (`202.223 B`) y `peseta_core-0.5.1-py3-none-any.whl` (`159.432 B`) con `Metadata-Version: 2.5`, `License-Expression: MIT`, `Requires-Dist: peseta-core<0.6.0,>=0.5.1`, sin `file://` ni `@ ` y smoke `uvx --no-cache` → `peseta 0.5.1`.
- Cold-start (`.venv/bin/peseta`, 5 ejecuciones): `--version` **`14,4 ms` mediana**, `--help` **`92,8 ms` mediana**, `BAD_IMPORTS: []`.
