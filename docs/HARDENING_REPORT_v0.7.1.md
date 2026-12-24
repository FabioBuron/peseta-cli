# Informe técnico de endurecimiento — `peseta` (`feat/v0.7.1-hardening-and-cloud-fallback`)

- **Rama de trabajo:** `feat/v0.7.1-hardening-and-cloud-fallback` (creada desde `main` en `3225ac9`, tag `v0.7.0`).
- **Estado de publicación:** sin *merge* a `main`, sin `git push`, sin tags nuevos, sin PR, sin cambios de versión en `pyproject.toml` (`0.7.0`), sin publicación en PyPI y sin tocar contenedores Docker ni servicios del VPS.
- **Fecha de cierre:** 2026-12-24.

---

## 1. Commits en la rama (`3225ac9..HEAD`)

| Orden | Commit | Resumen |
|---|---|---|
| Fase 1 | `14bf853` | `fix(mcp,cli): resolve remaining P2 UX findings from v0.6.1 audit` (7 archivos, `+583 / -89`) |
| Fase 2 | `e65ed4c` | `feat(fuel): add zero-VPS GitHub daily MITECO snapshot fallback for cloud environments` (6 archivos, `+874 / -9`) |
| Fase 3 | `4676680` | `fix(hardening): harden SQLite recovery/concurrency and add deterministic chaos/fuzz suite` (3 archivos, `+550 / -3`) |
| Fase 4 | *(este commit)* | `perf(cli,docs): optimize --help cold start, push CLI coverage and add v0.7.1 hardening report` |

`main` permanece intacto en `3225ac9`.

---

## 2. Cierre de los 12 hallazgos P2 (`docs/MCP_AGENT_UX_REPORT_v0.6.1.md`, sección 4.4)

Todos quedaron cubiertos con tests de regresión en [test_v071_hardening_and_p2.py](file:///home/fabio/projects/peseta-cli/tests/unit/test_v071_hardening_and_p2.py) (`14bf853`):

| # | Hallazgo P2 | Resolución | Test de regresión |
|---|---|---|---|
| 1 | Flags CLI residuales en warnings/assumptions de `core` | Reescritura automática de flags CLI a argumentos MCP (`--verificar-desvio`, `--sin-peajes`, `--incluir-locales`, `--importe-actual`, `--streaming`, `--incluir-historicas`, `--tipo`, etc.) | `test_p2_01_rewrite_cli_flags_for_mcp` |
| 2 | `"Origen (Maps)"` cosmético en `already_known.origin` | Omitido cuando ya existe `maps_url` | `test_p2_02_omit_cosmetic_origin_maps_label` |
| 3 | `generate_executive_report(compact)` más largo que `full` | Compactación de Markdown garantizando tamaño `<= full` | `test_p2_03_compact_report_markdown_never_longer_than_full` |
| 4 | Estado `degraded_mode` / payload `telco` en `compact` | Deduplicación de la mejor oferta y clarificación de `curated_fallback` (`15 955 B -> 11 316 B`, `-29,1%`) | `test_p2_04_telco_compact_dedupes_best_and_clarifies_curated_source` |
| 5 | Sin aviso si `insurer_directory_matched: false` | Warning explícito añadido en `generate_cancellation_letter` | `test_p2_05_cancellation_letter_warns_unmatched_insurer` |
| 6 | Hint genérico ante `productos` inválido en hipoteca | Ejemplo concreto en el hint de `DOMAIN_ERROR` | `test_p2_06_mortgage_bonuses_invalid_productos_hint` |
| 7 | `ignore_saved` vs `new` y campos no relevantes en perfil | Unificado en `new` y filtrado de campos por vertical | `test_p2_07_profile_confirmation_unifies_new_and_filters_fields` |
| 8 | Prompt `planificar_ruta(tipo="combustible")` ambiguo | Ahora menciona únicamente `optimize_fuel_route` | `test_p2_08_prompt_planificar_ruta_combustible_only_mentions_fuel_tool` |
| 9 | CP `28013` y `days: 60` implícitos en gas | Supuesto explícito de CP por defecto y sin `days` pre-rellenado en `needs_input` | `test_p2_09_gas_default_cp_assumption_and_no_prefilled_days` |
| 10 | Falta potencia contratada en `agent_summary` de CSV luz | Incluye potencia contratada junto a la recomendada | `test_p2_10_summarize_electricity_includes_contracted_and_recommended_power` |
| 11 | `peseta informe --demo` hasta columna 239 con `COLUMNS=80` | Ancho máximo ajustado a `80` columnas (`239 -> 80`) | `test_p2_11_informe_demo_respects_80_columns` |
| 12 | Duplicación de parada #1 entre `best_stop` y `stops[0]` | Eliminada en modo `compact` para rutas fuel/EV (`-1 145 B` en fuel, `-1 267 B` en EV, `-1 042 B` en nearby) | `test_p2_12_compact_routes_do_not_duplicate_best_stop` |

---

## 3. Fallback diario MITECO sin VPS (espejo en GitHub Releases)

Implementado en `e65ed4c` con tests unitarios en [test_v071_miteco_mirror_fallback.py](file:///home/fabio/projects/peseta-cli/tests/unit/test_v071_miteco_mirror_fallback.py):

- **Generador:** [build_miteco_snapshot.py](file:///home/fabio/projects/peseta-cli/scripts/build_miteco_snapshot.py) descarga el feed oficial de MITECO, elimina campos personales/calle (`Dirección`), y genera `miteco_snapshot.json.gz` + metadatos JSON con `sha256`.
- **Workflow diario:** [miteco-snapshot.yml](file:///home/fabio/projects/peseta-cli/.github/workflows/miteco-snapshot.yml) (`cron: "15 6 * * *"` y `workflow_dispatch`), acciones Node 24 (`actions/checkout`, `astral-sh/setup-uv`), tag fijo `data-miteco-latest` (`--prerelease --latest=false`), sin secretos externos.
- **Cadena defensiva en [miteco.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/clients/miteco.py):**
  1. Caché SQLite fresca (provincial o nacional, TTL 60 min).
  2. API oficial MITECO en directo (IPv4 preferente + reintento corto).
  3. Caché SQLite caducada (solo si existe).
  4. Espejo diario GitHub (`data-miteco-latest`) con lista cerrada HTTPS (`github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`), redirecciones manuales (`<= 5`), límite en streaming anti-zip-bomb (`<= 2 MB` comprimido / `<= 15 MB` descomprimido) y caché SQLite local de 6 h (`mirror_snapshot`).
  5. Modo degradado honesto (`source="unavailable"`, `degraded_mode=True`).
- **Control de usuario y tests:** flag `--sin-espejo` (`--no-mirror`) y variable `PESETA_DISABLE_MIRROR=1`. En tests con `http_client` inyectado sin `mirror_http_client`, el espejo no realiza llamadas externas.

### Validación real en vivo (`scripts/build_miteco_snapshot.py` en `TMP_DIR` eliminado)

- **Resultado:** `exit 0` en **`31,286 s`** (red externa MITECO en vivo; `8,061 s` en la primera ejecución de Fase 2).
- **Estaciones:** **`11 399`** (`miteco_fecha: "24/12/2026 22:05:07"`).
- **Tamaño comprimido (`miteco_snapshot.json.gz`):** **`343 685 B`** (`335,6 KiB`, `< 1 MB`).
- **Tamaño descomprimido:** **`3 182 741 B`** (`3,04 MiB`).
- **SHA-256:** `c015a1b31d2b97f91cb799a464b1757e8902d01d229a731f9fb17c70eee079ad`.
- **Claves JSON:** `['Fecha', 'ListaEESSPrecio', 'fetched_at_utc', 'schema_version', 'source', 'station_count']`.
- **Privacidad:** `HAS_DIRECCION: False` y `assert_no_pii` sobre la muestra -> `OK`.

---

## 4. Hardening SQLite, chaos/fuzz y bugs reales detectados y corregidos

Suites añadidas: [test_v071_chaos_and_fuzz.py](file:///home/fabio/projects/peseta-cli/tests/unit/test_v071_chaos_and_fuzz.py) (`4676680`) y [test_v071_cli_coverage_push.py](file:///home/fabio/projects/peseta-cli/tests/unit/test_v071_cli_coverage_push.py) (Fase 4).

- **SQLite ([db.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/storage/db.py)):** `PRAGMA quick_check(1)`, cuarentena automática de bases corruptas/truncadas (`peseta.db.corrupt.<UTC_ts>`) con limpieza de `-wal`/`-shm`, apertura degradada en modo solo lectura (`self.read_only = True`, `PermissionError` en escritura), y 3 reintentos ante errores transitorios `locked`/`busy` en `_init_schema()`.
- **Fuzzing y estrés determinista:** 45 casos de fuzz en el parser CSV eléctrico, 42 casos adversariales de URLs de Maps / SSRF / bucles de redirección, bordes de optimizadores + DP de 1 000 estaciones, y recuperación/concurrencia/solo-lectura en SQLite.

### Bugs reales encontrados y corregidos

| Módulo | Bug real | Corrección |
|---|---|---|
| [csv_parser.py](file:///home/fabio/projects/peseta-cli/packages/core/src/peseta_core/energy/csv_parser.py) | `Decimal("NaN")` / `Infinity` disparaba `decimal.InvalidOperation` sin capturar | Validación `if not value.is_finite(): raise ElectricityError(...)` (`4676680`) |
| [normalize.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/mcp/normalize.py) | `normalize_brand_discounts(" , ")` devolvía `[","]` en vez de `None` | Limpieza mediante `part.strip(" ,\t\r\n")` (Fase 4) |
| [server.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/mcp/server.py) | `optimize_ev_route` no capturaba `EvRouteError` | Captura explícita de `EvRouteError` con `_rewrite_cli_flags_for_mcp` (Fase 4) |
| [db.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/storage/db.py) | `_init_schema()` no capturaba `PermissionError` lanzado por `_connection()` al abrir una SQLite `user_version=0` de solo lectura | Captura explícita de `PermissionError` marcando `self.read_only = True` y registrando el aviso en `recovery_warnings` (Fase 4) |

---

## 5. Optimización de *cold-start* y comparativa Antes (`3225ac9`) vs Después

Para acelerar `--help` sin cargar Typer/Rich/Pydantic se extrajo la ayuda raíz estática en [_root_help.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/_root_help.py) (solo stdlib) y se enrutó desde [__init__.py](file:///home/fabio/projects/peseta-cli/packages/cli/src/peseta_cli/__init__.py) con un test estricto de paridad contra Typer (`test_fast_root_help_matches_typer_root_help_strictly`).

| Métrica | Antes (`3225ac9` / `v0.7.0`) | Después (Fase 4) | Cambio |
|---|---:|---:|---:|
| Cold-start `--version` (mediana) | `12,7 ms` *(informe v0.7.0)* | **`13,7 ms`** (`< 20 ms`, min `12,9` / max `16,0`) | estable `< 20 ms` |
| Cold-start `--help` (mediana) | `90,0 ms` *(informe v0.7.0)* | **`25,5 ms`** (`< 80 ms`, min `23,8` / max `29,8`) | **`-71,7%` (3,5× más rápido)** |
| Cold-start `luz --help` (mediana) | n/d | **`210,7 ms`** (min `181,3` / max `230,1`) | — |
| `pytest -m "not evals and not integration"` | `599 passed, 36 deselected` | **`633 passed, 36 deselected`** (`299,15 s`) | `+34 tests` |
| Cobertura Global | `93,00%` (`18 050 / 19 409`) | **`94,73%`** (`18 721 / 19 763`) | **`+1,73 pp`** |
| Cobertura `packages/core` | `95,92%` (`7 082 / 7 383`) | **`96,47%`** (`7 124 / 7 385`) | **`+0,55 pp`** |
| Cobertura `packages/cli` | `90,77%` (`9 018 / 9 935`) | **`93,78%`** (`9 647 / 10 287`) | **`+3,01 pp`** |
| Cobertura `packages/server` | `93,26%` (`1 950 / 2 091`) | **`93,26%`** (`1 950 / 2 091`) | `0,00 pp` |
| `tools/list` MCP (17 tools, 17 anotadas) | `16 867 B` (`~4 211 tok`) | **`16 867 B`** (`~4 211 tok`) | `0 B` (`<= 16 900 B`) |
| `prompts/list` / `initialize` MCP | `1 177 B` / `801 B` | **`1 177 B` / `801 B`** | `0 B` |
| 13 llamadas MCP `demo` (`compact`) | `92 832 B` (`~23 067 tok`) | **`84 742 B`** (`~21 051 tok`) | **`-8 090 B` (`-8,7%`)** |
| 12 llamadas MCP `demo` (`full`) | `107 490 B` (`~26 716 tok`) | **`107 583 B`** (`~26 738 tok`) | `+93 B` (`+0,1%`) |
| `optimize_telco_bundle` (`compact`) | `15 955 B` | **`11 316 B`** | **`-4 639 B` (`-29,1%`)** |
| `informe --demo` ancho máx. (`COLUMNS=80`) | `239` cols | **`80` cols** | **`-159` cols** |
| ANSI / `…` en 9 comandos CLI (`audit_mcp_context.py`) | `0` / `0` | **`0` / `0`** | limpio |
| `ruff check --no-cache .` / `ruff format --check .` | OK | **OK (`234 files already formatted`)** | limpio |
| `mypy` (`core`, `cli`, `server`) | OK | **OK (`112 source files`)** | limpio |
| `bandit -r packages/{core,cli,server}/src -ll` | `0 High / 0 Medium` | **`0 High / 0 Medium`** | limpio |
| `pip-audit --desc` | `0 CVEs` (`peseta-server` omitido) | **`0 CVEs`** (`peseta-server` omitido por no estar en PyPI) | limpio |
| `docs/schemas/` (14 esquemas JSON) | `0` drift | **`0` drift** | limpio |
| `BASE_EXPORT_CLEAN` (`uv export --package peseta --no-dev`) | `True []` | **`True []`** | limpio |
| `RelLinks` (`packages/cli/README.md`, `packages/core/README.md`) | `0 []` | **`0 []`** | limpio |
| `CLI_ROOT_BAD_IMPORTS` / `FAST_HELP_BAD_IMPORTS` | `[]` / n/d | **`[]` / `[]`** | limpio |
| Tamaño `peseta.db` local (`~/.local/share/peseta*/peseta.db`) | `< 1 MB` | **`561 152 B` (`548 KiB`)** | `< 1 MB` |
| PII (`assert_no_pii`) | `0` fugas | **`0` fugas** | limpio |

> Nota sobre `optimize_fuel_route` / `find_nearby_fuel` / `optimize_ev_route` en `compact`: la eliminación de la parada duplicada entre `best_stop` y `stops[0]` ahorró `-1 145 B`, `-1 042 B` y `-1 267 B` respectivamente.

---

## 6. Acciones pendientes fuera de este entorno

1. Revisar y, cuando proceda, abrir PR de `feat/v0.7.1-hardening-and-cloud-fallback` hacia `main`, hacer *merge* y publicar `v0.7.1` (tag + PyPI OIDC).
2. Tras el *merge* a `main`, ejecutar manualmente `workflow_dispatch` en `.github/workflows/miteco-snapshot.yml` para crear el primer release `data-miteco-latest` y comprobar la descarga del espejo desde un entorno cloud sin acceso directo a MITECO.
