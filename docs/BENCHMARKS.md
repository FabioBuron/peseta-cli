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
