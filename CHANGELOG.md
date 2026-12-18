# Changelog

Todos los cambios relevantes del monorepo `peseta` (`peseta-core`, `peseta`, `peseta-server`) se documentan aquí.

## [0.2.0] — 2026-12-18

### Añadido
- **Vertical Seguros (`peseta insurance audit`, TUI y MCP `audit_insurance_policies`):**
  - Contratos Pydantic con *grounding* literal obligatorio (`GroundedField`, `source_quote`, `page_number >= 1`) y verificador determinista por página (`verify_policy_grounding`, `verify_invoice_pdf_grounding`).
  - Cálculo exacto por meses naturales de plazos legales de preaviso según **art. 22 de la Ley 50/1980** (incluyendo ajuste de fin de mes y años bisiestos).
  - Comparador de póliza actual frente a 1–3 presupuestos con detección de trampas de cobertura y subidas de franquicia.
- **Extra opcional `peseta[ai]` y privacidad de 2 capas *fail-closed*:**
  - Extracción PDF página a página con `pypdfium2`, NER local en español (`Presidio` + `spaCy`) y adaptadores BYOK (`OpenAI`, `Anthropic`, `Gemini`) + `Ollama` local.
  - Fallback `peseta electricity simulate --pdf` para facturas eléctricas 2.0TD sin QR CNMC.
- **Golden Dataset (`evals/golden_dataset/`), `pytest -m evals` y Langfuse:**
  - Generador determinista `evals/generate_golden_pdfs.py` con 6 PDFs multipágina en UTF-8/€ y PII sintética validada por *checksum*.
  - Runner de evaluación con las 4 puertas duras (`numeric_exactness`, `date_exactness`, `grounding_rate`, `pii_zero_leak`), observabilidad opcional en Langfuse (`LangfuseEvalTracer` / `NoOpEvalTracer`) y *workflow* separado `.github/workflows/evals.yml`.
- **Vertical Gas Natural (`v1.1`, `peseta gas simulate`, 4.ª pestaña TUI y MCP `simulate_gas_tur`):**
  - Peajes domésticos `RL1` / `RL2` / `RL3` con inferencia automática y alerta de peaje mal asignado.
  - Reglas fiscales versionadas por fecha y territorio (`IEH`, transición `IVA 5% → 10% → 21%`, `IGIC`/`IPSI`, alquiler de contador), conversión `m3 → kWh` (`PCS`) y catálogo curado TUR BOE + mercado libre.
- **Hardening UX y exportación Markdown (`peseta report` y `--report-md`):**
  - Barra global de ahorro combinado en la TUI, modal de ayuda (`?`) con estado del entorno y ajuste *responsive* validado en `100x30` y `120x36`.
  - Generador determinista `render_markdown_report` con desglose explícito de tarifa + potencia eléctrica y garantía cero-PII.
  - 5 capturas SVG reproducibles (`scripts/generate_screenshots.py`) enlazadas en `README.md`, incluyendo `help_modal.svg`.
- **Rendimiento, Property-Based Testing y Hardening (`v0.2.0`):**
  - *Lazy imports* PEP 562 + `TYPE_CHECKING` en `peseta_cli` (importación CLI `1.162 ms → 42,5 ms`, `--version` en `~184 ms`) y caché `@lru_cache` + regex precompiladas en `peseta-core`, con resultados en `docs/BENCHMARKS.md`.
  - Suite de propiedades `Hypothesis` (`tests/unit/test_properties_core.py`), resiliencia HTTP con reintentos acotados (`http_retry.py`), middleware `X-Request-ID`, logs sin PII y OpenAPI enriquecido en `peseta-server`.
  - SQLite endurecida (`WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `PRAGMA user_version = 1`), suite `Textual Pilot` E2E en `80x24`/`120x36`/`180x50` y 6 JSON Schemas versionados (`docs/schemas/`) sin *drift*.
  - Perfiles `Hypothesis` (`ci` 100 / `nightly` 250 ejemplos) alcanzando **`170` tests unitarios**, **`9` tests E2E de integración live**, **`96,65%` cobertura en `peseta-core`** y **`93,44%` global**.
- **Auditoría de Seguridad Red-Team (`docs/SECURITY_AUDIT.md`) y CI/CD:**
  - *Workflows* `.github/workflows/ci.yml` (matriz Python `3.12`/`3.13`, `uv build`, humo `uvx`, `--cov-fail-under=90`), `security.yml` (`bandit -ll` + `pip-audit`) y `release.yml` (`SHA256SUMS.txt` + *draft* GitHub Release), además de `CONTRIBUTING.md` y plantillas de *issues*.
  - Resultado verificado: **`0 High / 0 Medium` en `bandit -ll`** (`12.873` líneas Python) y **`0 CVEs` en `pip-audit`**.
- **Optimización Live PostGIS + Valhalla y Despliegue Real (`peseta-server`):**
  - Tiles de España (`spain-latest.osm.pbf`) servidos en Valhalla `:ro` (`~628 MiB` RAM) junto a PostgreSQL+PostGIS (`11.412` EESS MITECO) y trabajadores ESIOS/CNMC LKG.
  - Pool `asyncpg` con `plan_cache_mode=force_custom_plan`, CTE PostGIS en 2 etapas (`ST_Simplify(..., 0.0002)` + `Index Scan using idx_fuel_stations_geog` en `60,85 ms`), Pasada 2 concurrente (`asyncio.gather`), cliente HTTP compartido, caché TTL, `ETag`/`304 Not Modified` y `GZipMiddleware` (`scripts/bench_server.py`).
- **Documentación de porfolio y lanzamiento:** `README.md`, `docs/RELEASE_NOTES_v0.2.0.md`, `docs/ARCHITECTURE_DEEP_DIVE.md`, `docs/BENCHMARKS.md`, `docs/SECURITY_AUDIT.md`, `infra/README.md`, `infra/.env.example`, `CONTRIBUTING.md`, `SECURITY.md`, `LICENSE` (MIT) y `ROADMAP.md`.

### Corregido
- Regresión real de PostgreSQL (`plan_cache_mode=auto` pasando a *generic plan* en ejecución `#6` con `3.043,7 ms` → `60,85 ms` con `force_custom_plan`) y paralelización de desvíos Valhalla (`POST /v1/fuel/optimize-route` `p50` de `3.755,7 ms → 524,42 ms`).
- Quirks reales de geocodificación en `photon.komoot.io`: `User-Agent` explícito (HTTP `403`), retirada de `lang=es` (HTTP `400`) y `bbox` español + *ranking* de ciudades evitando homónimos latinoamericanos (`"Valencia"`).
- Seguridad y TUI: validación estricta `.cnmc.gob.es` en `qr.py`, `PESETA_BIND_HOST=127.0.0.1` por defecto (Bandit `B104`), normalización adversarial de PII frente a caracteres invisibles/OCR evitando falsos positivos con *timestamps* ISO UTC, límites `50 MiB`/`200 págs` en PDF y estado vacío en `PesetaApp(demo=False)`.
- Arranque de Valhalla con montaje `/custom_files:ro` generando `/tmp/valhalla.json` efímero para `valhalla_service` y evitando escrituras sobre el volumen de solo lectura.
- *Failover* automático entre *mirrors* oficiales del MITECO (`energia.serviciosmin.gob.es` → `sedeaplicaciones.minetur.gob.es`) ante HTTP `503` y validación real en vivo contra `apidatos.ree.es` + MCP `stdio`.
- Auditoría de dependencias base de `peseta` en `.github/workflows/ci.yml` usando `uv export` + filtro no-extra para evitar falsos positivos con `(extra: ai)`.

## [0.1.0] — MVP determinista (Fases 0, 1A y 1B)

### Añadido
- Monorepo `uv` desacoplado (`peseta-core`, `peseta`, `peseta-server`) con CI determinista (`ruff`, `mypy --strict`, `pytest`).
- **Vertical Electricidad 2.0TD:** redactor PII base con *checksums*, parser QR CNMC (8 *fixtures* a `0,00 €`), calendario 2.0TD con festivos nacionales fijos, importadores Datadis (`kWh` y maxímetro `kW` con DST 23h/25h), reglas fiscales versionadas, cliente `apidatos.ree.es` con troceado mensual y caché SQLite local.
- **Vertical Carburantes en ruta + VPS (`peseta-server`):** compilación offline de tiles Valhalla sin elevación (`build_tiles.sh`), `docker-compose.yml` con montaje `:ro`, workers MITECO/PVPC/CNMC LKG en PostgreSQL+PostGIS, orquestador geoespacial de doble pasada real (`ST_DWithin` + `ST_LineLocatePoint` + `sources_to_targets` + `/route` `type="break"`), deep links Maps, QR `segno` y fallback `ORS_API_KEY` + MITECO.
- **Triple interfaz inicial:** CLI `Typer` (`--json`), TUI `Textual` (`--demo` offline) y servidor MCP `FastMCP` (`stdio`) con `peseta mcp config` (`--dry-run` y `.bak`).
