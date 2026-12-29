# Informe de QA y Endurecimiento sin DNS (`peseta` — `fix/v0.7.4-sandbox-dns-qa-hardening`)

**Fecha:** 2026-12-29  
**Rama:** `fix/v0.7.4-sandbox-dns-qa-hardening` (creada desde `2b8087e` / `v0.7.3`)  
**Versión de paquete:** `0.7.3` (sin bump de versión, sin tags, sin PR, sin `git push`)  
**Veredicto final (Ronda 3 caja negra):** **`0 P0 / 0 P1 / 0 P2` — APROBADO**

---

## 1. Objetivo y metodología

Simular el comportamiento real de `peseta` (CLI y servidor MCP `stdio`) dentro de sandboxes aislados y entornos como Codex / CI sin acceso DNS a APIs públicas españolas, aplicando restricciones estrictas de red mediante `sitecustomize.py` en `PYTHONPATH` (parcheo de `socket.getaddrinfo` y `socket.create_connection`):

- **Perfil A (allowlist solo GitHub + loopback):** permite únicamente `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`, `127.0.0.1`, `localhost` y `::1`; bloquea con `Errno -2` a `apidatos.ree.es`, `comparador.cnmc.gob.es`, `www.bde.es`, `sedeaplicaciones.minetur.gob.es`, `energia.serviciosmin.gob.es`, `photon.komoot.io`, `valhalla1.openstreetmap.de`, `www.mapareve.es` y `overpass-api.de`.
- **Perfil B (airgap total):** permite únicamente loopback (`127.0.0.1`, `localhost`, `::1`).

Todas las rondas de QA se ejecutaron en **caja negra** (sin leer código fuente, tests ni historial de git) usando directorios temporales aislados (`HOME`, `XDG_DATA_HOME`, `XDG_CONFIG_HOME`, `PESETA_DB_PATH`, sin `PESETA_API_URL`, `ORS_API_KEY`, `PESETA_VALHALLA_URL` ni `PESETA_DISABLE_MIRROR`), con `NO_COLOR=1` y `COLUMNS=80`. Los directorios temporales fueron eliminados al cierre de cada ronda.

---

## 2. Evolución por rondas de auditoría

| Ronda | Alcance | Veredicto | Hallazgos principales |
| --- | --- | :---: | --- |
| **Ronda 1** | CLI + MCP `stdio` (Perfil A + B) | `0 P0 / 5 P1 / 5 P2` (MCP) · `0 P0 / 3 P1 / 5 P2` (CLI) | Blanqueo de procedencia de espejos GitHub en caché SQLite (CNMC, REE PVPC, BdE); fallo en `ruta --ev` sin red / sin cargadores DC; `ruta cerca --verificar-desvio` sin aviso al caer Valhalla; `simulate_mortgage_prepayment` con `openWorldHint=false` y `status="ok"` en degradado; CP `28013` etiquetado como `baleares`; flags CLI filtrados en MCP (`--tipo`, `--fecha-aviso`, `--presupuesto`); `oposicion-subida` fuera de plazo sin aviso; resumen MCP de `optimize_fuel_route` con `"litros n/d"` pese a existir `best_stop`; sugerencia `--zona` → `--json` y hint genérico en cruce marítimo Madrid→Palma. |
| **Ronda 2** | Re-verificación completa CLI + MCP (Perfil A + B) | `0 P0 / 1 P1 / 4 P2` | 16/17 bloques en PASS. Residual **P1**: `catalog_source` (y cabecera humana `Catálogo: cnmc_live`) seguía reportando `cnmc_live` cuando los datos procedían del espejo GitHub. **P2** accionables: etiqueta REE offline `ree:sqlite_stale_cache` tras cachear espejo y texto `0 parada/s DC` en `optimize_ev_route` cuando no hay cargadores DC disponibles. |
| **Ronda 3** | Spot-check focalizado + QR CNMC happy-path (Perfil A + B) | **`0 P0 / 0 P1 / 0 P2`** | `catalog_source="cnmc_mirror"` y cabecera `Catálogo: cnmc_mirror (2026-12-28)` verificados en 1.ª llamada, caché y `--offline`; `ree:sqlite_stale:mirror:github_pvpc_snapshot` en `--offline`; `agent_summary` EV explícito (`sin cargadores DC disponibles`); QR CNMC feliz con CUPS sintético enmascarado (`ES00...07LY`) y **0 fugas** en stdout, stderr, JSON, tablas y bytes brutos de SQLite. |

---

## 3. Causas raíz y cambios aplicados

### Código fuente (15 archivos)

1. **Procedencia honesta en cachés y espejos (CNMC, REE PVPC, BdE):**
   - `packages/core/src/peseta_core/electricity/simulator.py` y `packages/core/src/peseta_core/gas/models.py`: incorporación aditiva de `"cnmc_mirror"` en `CatalogSource` y `GasCatalogSource`.
   - `packages/cli/src/peseta_cli/clients/cnmc.py`: almacenamiento como `catalog_source="cnmc_mirror"` en descargas espejo; preservación de `catalog_source="cnmc_mirror"`, `source="sqlite_cache:mirror:github_cnmc_snapshot:<snap_id>"` / `sqlite_stale:mirror:...`, `degraded_mode=True` y avisos en todas las lecturas frescas, caducadas y fallbacks de luz y gas.
   - `packages/cli/src/peseta_cli/services/electricity.py` y `packages/cli/src/peseta_cli/services/gas.py`: preservación de `cnmc_mirror` y `snap_id` real del espejo (`cnmc-2026-12-28`, nunca la fecha del reloj local) en electricidad, gas y comparador de calefacción (online con espejo y `--offline`), además de `pvpc_meta:<geo_id>` (`ree_mirror` vs `ree_live`).
   - `packages/cli/src/peseta_cli/clients/ree.py`: consulta de `pvpc_meta:<geo_id>` en caché fresca y en `_fallback_from_stale` para devolver `sqlite_cache:mirror:github_pvpc_snapshot` / `sqlite_stale:mirror:github_pvpc_snapshot` con `degraded_mode=True` cuando el origen es el espejo (y mantener `sqlite_cache` no degradado cuando es `ree_live`).
   - `packages/cli/src/peseta_cli/storage/db.py` y `packages/cli/src/peseta_cli/clients/bde.py`: preservación de `source="bde_mirror"` y `degraded_mode=True` en lecturas frescas y caducadas (`--offline`), evitando el blanqueo a `bde_live:cache` / `bde_live:stale_cache`.
2. **Degradación elegante en rutas EV y carburante sin DNS:**
   - `packages/cli/src/peseta_cli/services/ev_route.py`: geocodificación con nomenclátor offline (`_geocode_with_offline_fallback`), fallback geodésico ante `_ValhallaUnavailableError` (manteniendo corte rápido ante HTTP 429), rechazo limpio de cruces marítimos (`UNREACHABLE_ROUTE`), captura de `EvRouteError(code="EV_CHARGERS_UNAVAILABLE")` y respuesta degradada sin inventar paradas ni precios DC (`local:geodesic_fallback+chargers_unavailable`, `best_stop=None`, `total_charge_cost_eur=0.00`).
   - `packages/cli/src/peseta_cli/services/fuel.py`: diferenciación entre fallo de disponibilidad de Valhalla (`httpx.RequestError` y HTTP `502/503/504` → `_ValhallaUnavailableError` con aviso y corte rápido en `ruta cerca --verificar-desvio`) y HTTP 500 puntual de una estación (que mantiene el salto individual y la gestión de HTTP 429). Etiquetado exacto `local:coords+...`, `local:offline_gazetteer+...` o `local:photon+...` con `degraded_mode` fiel.
3. **Contratos MCP, territorio, legal y ergonomía CLI:**
   - `packages/cli/src/peseta_cli/mcp/server.py`: `simulate_mortgage_prepayment` registrado con `_ANN_NET_RO` (`openWorldHint: true`) y `status="degraded"` cuando `degraded_mode=True`; saneamiento de `result.checklist` con `clean_mcp_texts` en `generate_cancellation_letter`.
   - `packages/cli/src/peseta_cli/mcp/compact.py`: traducción de `--fecha-aviso` → `notice_date`; reescritura MCP de los 6 comandos CLI del informe ejecutivo (`compact_report`); resumen de `best_stop` con `[degradado]` en `summarize_fuel_route` cuando existe parada ganadora; redacción explícita `sin cargadores DC disponibles; estimación sin paradas ni precios DC` en `summarize_ev_route`.
   - `packages/core/src/peseta_core/cnmc.py`: `resolve_territory_label` clasifica los 52 prefijos provinciales españoles (`01..52`) devolviendo `"peninsula"` para `28013` y comprobando `"peninsula"` antes de `"baleares"`.
   - `packages/core/src/peseta_core/insurance/cancellation.py`: aviso `ATENCIÓN — PLAZO ORDINARIO VENCIDO` en `oposicion-subida` fuera de plazo sin preaviso tardío acreditado.
   - `packages/cli/src/peseta_cli/cli.py`: prioridad de coincidencias por prefijo en sugerencias de opciones (`--zona` → `--zona-climatica` en lugar de `--json`) y hint específico de ferry + `peseta ruta cerca` en `FUEL_OPTIMIZATION_FAILED`.

### Esquemas JSON (cambio aditivo)

Se regeneraron con `scripts/export_schemas.py`; únicamente se añadió el valor `"cnmc_mirror"` en los enums de catálogo:
- `docs/schemas/electricity.schema.json`
- `docs/schemas/gas.schema.json`
- `docs/schemas/heating.schema.json`

*(Sin drift en el resto de los 16 esquemas).*

### Tests actualizados y nueva suite

- `tests/unit/test_v061_mcp_agent_ux_and_a11y.py`: `simulate_mortgage_prepayment` movida de `_LOCAL_RO_TOOLS` a `_NET_RO_TOOLS`.
- `tests/unit/test_v073_sandbox_resilience.py`: aserción actualizada de `sqlite_cache:cnmc_live:cnmc-2026-12-28` a `sqlite_cache:mirror:github_cnmc_snapshot:cnmc-2026-12-28`.
- `tests/unit/test_v074_sandbox_dns_hardening.py` (**73 tests deterministas**):
  - Los 52 prefijos provinciales `01..52` + texto compuesto `PENINSULA_BALEARES`.
  - Preservación de procedencia espejo en BdE, CNMC (luz, gas, calefacción) y REE PVPC (descarga, caché fresca, caché caducada/offline y caché viva no degradada).
  - Degradación EV sin DNS (nomenclátor offline, geodésico, sin cargadores DC, cruce marítimo rechazado, `summarize_ev_route`).
  - `ruta cerca` (`offline_gazetteer`, `coords` y aviso ante Valhalla caído).
  - Contratos MCP (`openWorldHint: true`, `status="degraded"`, cero flags CLI en `checklist`/`warnings`/informe ejecutivo, `summarize_fuel_route` con `best_stop` degradado).
  - Aviso legal `oposicion-subida` fuera de plazo.
  - CLI `--zona` → `--zona-climatica` y hint de ferry + `peseta ruta cerca`.
  - 8 subprocesos reales en airgap total cubriendo luz, gas, calefacción, ruta combustión, ruta EV, telco, hipoteca amortizar y cambiar (`rc=0`, sin tracebacks, sin ANSI, `< 1 MB`, 0 PII).

---

## 4. Verificaciones residuales P2 (no bloqueantes)

De la Ronda 2 quedaron registrados 2 apuntes informativos menores (no P0/P1):
- En la rama actual la versión publicada sigue siendo `0.7.3` (sin bump hasta decisión de release).
- En Perfil B airgap total sin caché, `ruta cerca` para Valladolid/coords cita `dns_error en FiltroProvincia/34` en el detalle técnico del error MITECO (el error sigue siendo limpio, `FUEL_OPTIMIZATION_FAILED` / `MITECO_UNAVAILABLE`, sin traceback).

---

## 5. Puerta de calidad e higiene

| Comprobación | Resultado |
| --- | --- |
| `uv run ruff format --check .` | **PASS** (258 archivos ya formateados) |
| `uv run ruff check --no-cache .` | **PASS** (0 errores) |
| `uv run mypy packages/core/src packages/cli/src packages/server/src` | **PASS** (0 errores en 119 archivos fuente) |
| `uv run pytest -m "not evals and not integration" -q` | **PASS** (**775 passed, 36 deselected**; 73/73 en `test_v074_sandbox_dns_hardening.py`; 1 test de micro-latencia `test_corridor_spatial_grid_parity_and_speed` pasó en 1,02 s al re-ejecutar tras un pico de 52,3 ms vs 50 ms bajo carga) |
| `uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll -q` | **PASS** (0 High / 0 Medium) |
| `uv run python scripts/export_schemas.py` | **PASS** (0 drift adicional; solo enum `cnmc_mirror` en 3 esquemas) |
| Tamaños SQLite (`< 1 MB`) | **PASS** (R2: `airgap.db` `151.552 B`, `airgap_mcp.db` `151.552 B`, `peseta_a_cli.db` `618.496 B`, `peseta_a_mcp.db` `618.496 B`; R3: `peseta_a*.db` `253.952 B`, `peseta_b*.db` `151.552 B`) |
| Integridad `stdout` MCP `stdio` | **PASS** (`invalid_stdout_lines == 0` en todas las sesiones R1/R2/R3) |
| Escapes ANSI en `--json` | **PASS** (`0` fugas) |
| Escaneo PII (CUPS sintético de prueba → enmascarado `ES00...07LY`) | **PASS** (`0` fugas en stdout, stderr, JSON, tablas y bytes brutos de SQLite, incluido happy-path QR CNMC en Ronda 3) |

---

## 6. Referencias de resultados R3

- **Perfil A — `luz` (CLI) / `simulate_electricity_20td` (MCP):**
  - 1.ª llamada: `catalog_source="cnmc_mirror"`, `degraded_mode=true`, `source="mirror:github_cnmc_snapshot:cnmc-2026-12-28 + ree:mirror:github_pvpc_snapshot"`
  - 2.ª llamada (caché): `catalog_source="cnmc_mirror"`, `degraded_mode=true`, `source="sqlite_cache:mirror:github_cnmc_snapshot:cnmc-2026-12-28 + ree:mirror:github_pvpc_snapshot"` (cabecera humana: `Catálogo: cnmc_mirror (2026-12-28)`)
  - 3.ª llamada (`--offline` / `offline=true`): `catalog_source="cnmc_mirror"`, `degraded_mode=true`, `source="sqlite:mirror:github_cnmc_snapshot:cnmc-2026-12-28 + ree:sqlite_stale:mirror:github_pvpc_snapshot"`
- **Perfil A — `gas` / `gas calefaccion` / `simulate_gas_tur`:** `catalog_source="cnmc_mirror"`, `gas_catalog_source="cnmc_mirror"`, `electricity_catalog_source="cnmc_mirror"` en las 3 fases (descarga, caché, offline).
- **Perfil B — `optimize_ev_route` (Madrid → Valencia, 45 kWh, 18 kWh/100km, 60 % SoC):** `agent_summary="Ruta EV [degradado] (369 km, 246 min, sin cargadores DC disponibles; estimación sin paradas ni precios DC). Fuente: local:geodesic_fallback+chargers_unavailable."`, `best_stop=null`, `total_charge_cost_eur="0.00"`.
- **Perfil B — QR CNMC happy-path (CLI y MCP):** `rc=0` / `isError=false`, `cups_masked="ES00...07LY"`, `0` ocurrencias del CUPS completo en disco ni salida.
