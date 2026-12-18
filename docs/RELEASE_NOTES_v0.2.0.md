# Notas de Lanzamiento — `peseta v0.2.0` (2026-12-18)

Primera *release* completa de **`peseta`**: auditor y optimizador *local-first* de gastos fijos, suministros y rutas en España (`peseta-core`, `peseta` CLI/TUI/MCP y `peseta-server`).

---

## Novedades principales

### 1. Cuatro verticales deterministas + Informe consolidado
- **Electricidad 2.0TD (`peseta electricity simulate`):** parser QR oficial CNMC, importadores Datadis (`kWh` horario y `kW` cuartohorario de maxímetro con soporte DST `23h/25h`), calendario 2.0TD, cliente PVPC horario (`apidatos.ree.es`) y cálculo fiscal exacto (`IEE`, alquiler contador, `IVA`/`IGIC`/`IPSI`) + potencia óptima contratada.
- **Gas Natural TUR/RL (`peseta gas simulate`):** tarifas reguladas TUR `RL1`/`RL2`/`RL3` frente a mercado libre, conversión `m³ → kWh` (`PCS`), detección de peaje mal asignado y reglas fiscales versionadas por fecha y territorio.
- **Carburantes en ruta (`peseta fuel optimize`):** doble pasada geoespacial **PostGIS + Valhalla** sobre los puntos reales de España (`> 11.400` estaciones MITECO con *failover* automático entre *mirrors*), resolviendo la trampa de sentido contrario en autovía (`type="break"`, `preferred_side="same"`), enlaces de Maps y código QR `segno` en terminal.
- **Seguros (`peseta insurance audit`):** auditoría de póliza actual frente a 1–3 presupuestos PDF mediante `peseta[ai]` opcional, contratos Pydantic con *grounding* literal por página (`source_quote`, `page_number`) y plazos legales por meses naturales (**art. 22 Ley 50/1980**).
- **Triple interfaz + Reporte:** TUI `Textual` interactiva (`--demo` offline en 5 segundos), CLI `Typer` (`--json` con esquemas JSON versionados en `docs/schemas/`), servidor MCP `FastMCP` (`stdio` estricto) con instalador JSON seguro (`--bak`) y `peseta report` en Markdown libre de PII.

---

## Rendimiento, PostGIS y Despliegue Live Verificado

- **Tiles de España Valhalla (`spain-latest.osm.pbf`):** compilados y servidos en montaje estrictamente `:ro` (`/custom_files:ro`) con un consumo real en producción de **`627,9–629,6 MiB / 2 GiB`** de RAM.
- **Corrección real en PostgreSQL + PostGIS (mejora ~50× en consulta espacial):** al perfilar `POST /v1/fuel/optimize-route` bajo tráfico continuo en `asyncpg`, PostgreSQL (`plan_cache_mode = auto`) conmutaba en la ejecución `#6` a un *generic plan* (`3.043,7 ms`). Con `plan_cache_mode=force_custom_plan`, CTE en 2 etapas (`ST_Simplify(..., 0.0002)` y cálculo de `ST_LineLocatePoint`/`ST_Azimuth` tras `LIMIT 30`), `asyncio.gather` en Pasada 2, *pooling* HTTP/DB en `lifespan`, caché TTL, `ETag`/`304 Not Modified` y `GZipMiddleware`:
  - `EXPLAIN ANALYZE` (ejecución `#7`) confirma **`Index Scan using idx_fuel_stations_geog` en `60,85 ms`** (`0 Seq Scans`).
  - `POST /v1/fuel/optimize-route` (`Palencia → Madrid`, `c=1`): latencia `p50` de **`3.755,7 ms → 524,42 ms`** (`0,00%` errores).
  - `GET /v1/health` (`c=1`): **`54,27 → 521,97 RPS`** (`p50 = 1,80 ms`); `GET /v1/tariffs/cnmc` (`c=10`): **`583,04 RPS`**.
- **Cold-start CLI y motores `peseta-core` (`scripts/bench_core.py`):**
  - Arranque `.venv/bin/peseta --version`: **`170,2 ms`** de media (`194,5 ms` vía `uv run`).
  - Throughput determinista: Electricidad 2.0TD **`3.476,6 ops/s`**, Gas TUR **`68.416,2 ops/s`**, PII 2 pasos **`4.461,9 ops/s`**, Grounding literal **`7.475,3 ops/s`**.

---

## Seguridad, Privacidad y Calidad Verificada

- **Privacidad *fail-closed* de 2 capas:** Capa 1 determinista con *checksums* (DNI/NIE mod-23, CIF, IBAN mod-97, CUPS mod-529) endurecida frente a evasiones OCR/Unicode (`\u200b`, `\u00ad`, prefijos pegados, multilínea, colisión con timestamps UTC) + Capa 2 Presidio/spaCy en `peseta[ai]` + puerta `assert_no_pii` en JSON, Markdown, MCP, SQLite y logs.
- **Análisis estático y dependencias (`docs/SECURITY_AUDIT.md`):**
  - `bandit -ll` (`12.873` líneas Python): **`0 High, 0 Medium`** (`26` Low `B101` por `assert`, `0` `#nosec`).
  - `pip-audit --desc`: **`0 vulnerabilidades conocidas`**.
  - `uv export --package peseta --no-dev`: **0 dependencias prohibidas** (cero server/ML/NLP/PDF/Langfuse/dev en el cliente base).
- **Testing y contratos:**
  - **`170` tests unitarios/propiedades/TUI Pilot/esquemas JSON** en verde (`pytest -m "not evals and not integration"`).
  - **`9` tests de integración End-to-End** en verde contra `postgres` + `valhalla` + `api` reales (5 corredores españoles + trampa de sentido contrario en autovía A-31 + `EXPLAIN ANALYZE` GIST).
  - **Cobertura medida:** **`96,65%` en `peseta-core`**, **`91,81%` en `peseta`**, **`90,97%` en `peseta-server`**, **`93,44%` global**.
  - **Contratos JSON Schema:** 6 esquemas versionados en [`docs/schemas/`](schemas/) sin *drift*.

---

## Instalación rápida

```bash
# Modo demo 100% offline sin clonar ni ensuciar tu Python global
uvx --from git+https://github.com/FabioBuron/peseta-cli@v0.2.0#subdirectory=packages/cli \
    --with git+https://github.com/FabioBuron/peseta-cli@v0.2.0#subdirectory=packages/core \
    peseta --demo
```

Para extracción PDF con IA (`peseta[ai]`) o ejecución del Golden Dataset (`pytest -m evals -v`, `6` casos multipágina con `GEMINI_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `OLLAMA_HOST`), consulta [README.md](../README.md) y [CONTRIBUTING.md](../CONTRIBUTING.md).
