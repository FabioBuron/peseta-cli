# Notas de lanzamiento — `peseta v0.4.0`

Fecha: `2026-12-22` · Rama de release: `release/v0.4.0`

**`peseta v0.4.0` da el salto a una arquitectura 100% local-first:** cualquier persona puede ejecutar `uvx peseta` sin servidor propio, sin dominio y sin API keys, obteniendo datos oficiales frescos en los **5 verticales** (`luz`, `gas`, `ruta`, `telco`, `seguros`) más **perfil unificado** entre CLI, TUI (`6` pestañas) y MCP (`10` tools). `peseta-server` (FastAPI + PostGIS + Valhalla) se conserva en el repositorio únicamente como opción avanzada de auto-hospedaje para uso intensivo.

---

## Aspectos destacados

- **CNMC en vivo directo en local (`peseta_core.cnmc` + `CnmcPublicClient`):**
  - Parser puro compartido entre CLI y servidor.
  - **1 descarga cada 24 h** puebla las cachés locales de **`luz`** (`127+` tarifas 2.0TD) y **`gas`** (`193+` ofertas + **TUR BOE**) con `catalog_source: "cnmc_live"` y `degraded_mode: false` (desactivable con `PESETA_CNMC_LIVE=off`).
- **Rutas locales rápidas + `--verificar-desvio` (Branch-and-Bound exacto):**
  - Sin `PESETA_API_URL` ni `ORS_API_KEY`, `peseta ruta` usa **Valhalla FOSSGIS** (`valhalla1.openstreetmap.de`, atribución OSM), **Photon** en paralelo y **MITECO `FiltroProvinciaProducto`** descargando solo las provincias del corredor (`52` *bboxes* saneadas, corrigiendo Barcelona `(0,0)`). Tiempos típicos: **`~1,5 s` en frío / `~0,7 s` en caliente**.
  - Con **`--verificar-desvio`** (`verify_detour` en MCP), ejecuta **Branch-and-Bound exacto** (`min(litros × precio restante) >= mejor_coste_real`, máx. `5` paradas, `type="break"`, `preferred_side="same"`, caché en `cache_routes` con polilínea vacía `"[]"` y parada limpia ante `HTTP 429`).
  - Validado en **50 rutas reales españolas** (`0` HTTP 429): **`4,16` llamadas medias** (`44%` en `≤ 3` llamadas), **`94%` (`47/50`)** de acierto al céntimo frente a la referencia estilo VPS con matriz (`8,30` llamadas medias), brecha media **`0,004 €`** (`0,18 €` acumulados en 50 viajes), trampas `≥ 5 km` reducidas a la mitad (`12 → 6`), trampas `≥ 10 km` `-60%` (`5 → 2`) y **optimalidad global demostrada en `42/50` (`84%`)** de las rutas.
- **Perfil unificado CLI / TUI / MCP (`10` tools):**
  - Nueva pestaña **`6 · Perfil`** en la TUI Textual (con captura `docs/screenshots/profile.svg`), flags `--tui` y `--politica-mcp` en `peseta perfil`.
  - MCP ampliado a **`10` tools**: añade `generate_cancellation_letter`, `get_user_profile`, `save_user_profile`, `reset_user_profile` y `profile_mode` (`ask` / `use_saved` / `always` / `new`).
- **SQLite v6 liviano y autogestionado:**
  - `PRAGMA auto_vacuum = INCREMENTAL` (antes de `WAL` en BDs nuevas), JSON compacto, coordenadas a 5 decimales (~1,1 m), poda automática por TTL y topes (`cache_cnmc_lkg` solo snapshot activo, `cache_pvpc` 90 d, `cache_miteco` 24 h, `all_stations` 60 min, `cache_geocode` ≤ 200 / 30 d, `cache_routes` ≤ 100 / 7 d) y `compact_caches()`. En uso típico (`luz` + `gas` + `ruta`), `peseta.db` pesa **`~660 KB`**.
- **Pulido de auditoría a ciegas y `User-Agent`:**
  - Filtrado de red dual en `telco`, `--fecha-aviso` art. 22.3 LCS y placeholder neutral `[NOMBRE_ASEGURADORA]` en `seguros baja`, sin `28013` inventado en `luz` manual, deduplicación de avisos PVPC/`toll_mismatch`, validación de conflicto `peseta --demo --json` en TTY, fix de `QrModalScreen` y escape de `[LOCALIDAD]` en Rich/Textual.
  - Todos los clientes HTTP directos (`MitecoClient`, `ReePvpcClient`, `CnmcPublicClient`, `resolve_short_maps_url`, `VpsClient`, Photon, Valhalla) envían `User-Agent: peseta-cli/0.4.0 (+https://github.com/FabioBuron/peseta-cli)`.
  - Menciones a `VPS`/`PESETA_API_URL` retiradas de la UI cotidiana (mantenidas solo en `README.md` y `docs/`).

---

## Instalación rápida (`uvx peseta`)

```bash
# Directo desde PyPI sin clonar ni configurar variables de entorno
uvx peseta --demo
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --dias 30
uvx peseta gas --kwh 460 --dias 60
uvx peseta ruta "Palencia" "Madrid" --carburante G95E5 --litros 45 --verificar-desvio
```

---

## Verificación

- Versiones sincronizadas a `0.4.0` en `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.4.0,<0.5.0`, `__version__`, `_DEFAULT_USER_AGENT` y `uv.lock`.
- 11 JSON Schemas sin *drift* (`scripts/export_schemas.py` + `tests/unit/test_json_schemas.py`).
- 7 capturas SVG TUI regeneradas sin PII en `docs/screenshots/` (incluyendo `profile.svg`).
- `ruff check --no-cache .`, `ruff format --check .` (`176` archivos) y `mypy --strict` (`91` archivos) en verde.
- Suite unitaria: **`420 passed, 36 deselected in 158.52s`** · Cobertura: **`peseta_core` `96,42%`** (`3.613/3.747`), `peseta_cli` `89,85%` (`5.004/5.569`), `peseta_server` `93,70%` (`1.932/2.062`), **global `92,71%`** (`10.549/11.378` stmts).
- Seguridad y empaquetado: `bandit -ll` (`26.853` LOC: **`0 High`, `0 Medium`**, `35 Low`, `0 #nosec`), `pip-audit --desc` (**`0 CVEs`** tras retirar `fpdf2` redundante de `dev`, manteniéndola en `evals`), `BASE_EXPORT_CLEAN=True`, `TREE_CLEAN=True`.
- Wheels `0.4.0`: `peseta-core` y `peseta` con **`Metadata-Version: 2.5`**, `License-Expression: MIT`, `License-File: LICENSE`, `RelLinks=0`, `Requires-Dist: peseta-core<0.5.0,>=0.4.0` y smoke `uvx --no-cache` → `peseta 0.4.0`.
- Cold-start (`.venv/bin/peseta`, 5 ejecuciones): `--version` **`15,5 ms` media** (`14,4–17,6 ms`), `--help` **`244,9 ms` media** (`221,4–268,6 ms`), `BAD_IMPORTS: []`.
