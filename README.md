# `peseta` — Auditor y Optimizador Local-First de Gastos Fijos, Suministros y Rutas en España

[![CI](.github/workflows/ci.yml)](.github/workflows/ci.yml)
[![Security Audit](.github/workflows/security.yml)](.github/workflows/security.yml)
[![Evals](.github/workflows/evals.yml)](.github/workflows/evals.yml)
[![Release](.github/workflows/release.yml)](.github/workflows/release.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**`peseta`** cruza tus datos privados reales (QR de facturas CNMC, curvas horarias y de maxímetro de Datadis, consumos de gas, rutas reales y pólizas en PDF) contra datos públicos oficiales y catálogos comerciales de España mediante **motores deterministas al céntimo (`Decimal`)** e **IA quirúrgica protegida bajo Evals y privacidad *fail-closed***.

No es otro wrapper MCP de datos abiertos crudos: la lógica fiscal, tarifaria, geoespacial y legal vive en motores auditables y offline, dejando los modelos de lenguaje únicamente para extraer PDFs no estructurados con *grounding* literal por página y cero PII saliente.

---

## Arquitectura híbrida (Local-First + VPS opcional)

```mermaid
flowchart LR
    subgraph LOCAL["Cliente Local-First (uvx / pipx)"]
        UI["TUI Textual · CLI Typer · MCP stdio"]
        CORE["peseta-core (2.0TD, Gas TUR, Fuel, Seguros, Reporting)"]
        PII["Redactor PII 2 capas (Regex+Checksum + NER local)"]
        SQLITE["SQLite Local (CUPS hasheado + Cachés TTL)"]
        AI["Extra opcional peseta-ai (pypdfium2 + Presidio/spaCy + BYOK/Ollama)"]

        UI --> CORE
        UI --> SQLITE
        UI -.->|"Solo PDFs sin QR / Pólizas"| AI
        AI --> PII
    end

    subgraph VPS["VPS Propio opcional (Docker Compose, 10 GB RAM)"]
        API["FastAPI Read-Only"]
        WORKERS["Workers (ESIOS, MITECO, CNMC LKG)"]
        PG["PostgreSQL + PostGIS (GIST + LKG)"]
        VAL["Valhalla (Tiles España :ro, sin elevación)"]

        WORKERS --> PG
        API --> PG
        API --> VAL
    end

    subgraph PUBLIC["Fuentes Públicas / Fallback directo"]
        REE["apidatos.ree.es (PVPC)"]
        MITECO["Feed oficial MITECO (+11.400 EESS)"]
        ORS["OpenRouteService (ORS_API_KEY)"]
    end

    UI -->|"HTTPS PESETA_API_URL"| API
    WORKERS --> REE
    WORKERS --> MITECO
    UI -.->|"Degradación elegante (degraded_mode=true)"| REE
    UI -.->|"Fallback directo"| MITECO
    UI -.->|"Fallback rutas"| ORS
```

Si el VPS (`PESETA_API_URL`) no está configurado o cae, la CLI degrada automáticamente a `apidatos.ree.es`, feed MITECO cacheado en SQLite, catálogo CNMC curado y `ORS_API_KEY`, señalando siempre `degraded_mode: true` y la frescura del dato.

---

## Inicio rápido en 5 segundos (`--demo` 100% offline)

```bash
# Desde el repositorio con uv
uv run peseta --demo

# O sin clonar/instalar manualmente en tu entorno (pre-PyPI local)
uvx --from ./packages/cli --with ./packages/core peseta --demo
```

Atajos dentro de la TUI (`Textual`):
- **`1` / `2` / `3` / `4` / `5`**: cambiar entre **Luz**, **Ruta**, **Seguros**, **Gas** y **Telco**.
- **`r`**: alternar vista compacta/detallada de subperiodos fiscales (Electricidad y Gas).
- **`?`**: abrir modal de ayuda con atajos, vertical activa y estado del entorno (`--demo`/VPS/`peseta[ai]`).
- **`q`**: salir.

### Capturas de la TUI (`--demo`, `120×36`)

Generadas de forma reproducible con [`scripts/generate_screenshots.py`](scripts/generate_screenshots.py):

| Pestaña | Vista |
| :--- | :--- |
| **1 · Luz (2.0TD)** | ![TUI Electricidad 2.0TD](docs/screenshots/electricity.svg) |
| **2 · Ruta (Carburantes)** | ![TUI Carburantes en ruta](docs/screenshots/fuel.svg) |
| **3 · Seguros (art. 22 LCS)** | ![TUI Seguros](docs/screenshots/insurance.svg) |
| **4 · Gas Natural (TUR/RL)** | ![TUI Gas Natural](docs/screenshots/gas.svg) |
| **5 · Telco (Fibra + Móvil + Fijo)** | ![TUI Telco](docs/screenshots/telco.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](docs/screenshots/help_modal.svg) |

---

## Novedades `v0.3.0-dev` (rama `v0.3-dev`)

- **CLI en español con autodetección:** `peseta luz`, `peseta gas` (incluye QR CNMC oficial de gas), `peseta ruta` (Google Maps / Apple Maps con anti-SSRF), `peseta telco` (optimizador exacto entre 11 operadores), `peseta seguros` (`comparar` y `baja` art. 22 LCS), `peseta perfil`, `peseta informe`, `peseta describe [COMANDO] --json` y `peseta ayuda`. Los comandos en inglés de `v0.2.0` permanecen como alias ocultos (`hidden=True`).
- **Comparador diario CNMC en vivo (`peseta-server`):** worker programado (`07:00 Europe/Madrid`) sobre la API pública OpenAPI 3.0.1 de la CNMC con *circuit breaker* y preservación LKG (`128` ofertas eléctricas 2.0TD y `193` ofertas de gas en el VPS vivo), servido vía `/v1/electricity/tariffs`, `/v1/gas/tariffs?peaje=...` y `/v1/telco/catalog` con `ETag`/`304`.
- **6 tools MCP sobre `stdio`:** `simulate_electricity_20td`, `simulate_gas_tur`, `optimize_fuel_route`, `optimize_telco_bundle`, `audit_insurance_policies` y `compare_insurance_renewals`.
- **11 JSON Schemas versionados sin *drift*** en `docs/schemas/` y notas de lanzamiento borrador en [`docs/RELEASE_NOTES_v0.3.0.md`](docs/RELEASE_NOTES_v0.3.0.md).

## Referencia CLI (4 verticales + Informe + MCP)

Todos los comandos analíticos aceptan `--json` (validado con Pydantic v2 y verificado contra PII) y `--report-md <ruta.md>`.

| Comando | Qué resuelve | Entradas principales |
| :--- | :--- | :--- |
| `peseta electricity simulate` | Compara PVPC horario y mercado libre 2.0TD al céntimo + potencia óptima | `--qr`, `--datadis-hourly`, `--datadis-maximeter`, `--pdf` (`peseta[ai]`), `--demo`, `--offline` |
| `peseta gas simulate` | Compara TUR BOE (`RL1`/`RL2`/`RL3`) vs mercado libre con IEH, contador e IVA | `--kwh` o `--m3` (`--pcs`), `--days`, `--toll`, `--current-eur`, `--cp`, `--demo` |
| `peseta fuel optimize` | Doble pasada PostGIS+Valhalla evitando sentido contrario en autovía + QR `segno` | `--from`/`--to`/`--via`, `--url`, `--fuel`, `--liters`, `--consumption`, `--range-km`, `--demo` |
| `peseta insurance audit` | Audita póliza vs 1–3 presupuestos PDF con citas por página y preaviso art. 22 LCS | `--current`, `--quote`, `--line <auto\|home\|health>`, `--provider`, `--model`, `--demo` |
| `peseta report` | Consolida las 4 verticales en un único informe ejecutivo Markdown sin PII | `--demo`, `--output / -o <ruta.md>` |
| `peseta mcp serve` | Arranca el servidor MCP sobre transporte `stdio` estricto (logs a `stderr`) | — |
| `peseta mcp config` | Instala el servidor MCP haciendo *merge* JSON seguro y copia `.bak` | `--target <claude\|cursor\|vscode\|opencode>`, `--dry-run`, `--config-path` |

---

## Servidor MCP (`stdio`) y garantía cero-PII

Previsualiza o instala la configuración MCP sin sobrescribir otros servidores:

```bash
uv run peseta mcp config --target cursor --dry-run
uv run peseta mcp config --target claude
```

Expone **4 *tools*** tipadas sobre `FastMCP` (`stdio`):
1. `simulate_electricity_20td`
2. `simulate_gas_tur`
3. `optimize_fuel_route`
4. `audit_insurance_policies`

Toda respuesta usa el *envelope* `McpToolResponse[T]` (`data`, `data_freshness`, `source`, `degraded_mode`, `taxes_included`, `assumptions`, `warnings`) y pasa la puerta *fail-closed* `assert_no_pii`, bloqueando DNI/NIE, CIF, IBAN, CUPS completos en claro, matrículas, teléfonos y correos.

---

## Privacidad 2 capas, Golden Dataset y Evals

Para extraer pólizas y facturas sin QR se instala bajo demanda el extra `peseta[ai]` (manteniendo el paquete base ligero libre de ML/PDF/servidor):

```bash
uv pip install -e "./packages/cli[ai]"
python -m spacy download es_core_news_md
```

- **Capa 1 (`peseta-core`, siempre activa):** redacción determinista con validación por *checksum* (DNI/NIE mod-23, CIF, IBAN mod-97, CUPS mod-529, matrículas, teléfonos y emails).
- **Capa 2 (`peseta[ai]`):** NER local en español (`Presidio` + `spaCy`) para nombres propios y direcciones postales antes de llamar a BYOK (`OPENAI_API_KEY` con `OPENAI_BASE_URL`/`PESETA_AI_BASE_URL` opcional para pasarelas OpenAI-compatibles como NVIDIA NIM, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) o ejecución 100% local con `OLLAMA_HOST`. Si falta NER local al usar una API externa, el pipeline aborta en modo *fail-closed*.

La suite `pytest -m evals` evalúa los **6 PDFs multipágina** del [Golden Dataset](evals/golden_dataset/README.md) bajo **4 puertas duras** (resultados reales **`6/6` al `100%`** en [evals/RESULTS.md](evals/RESULTS.md)) y registra trazas en Langfuse (`LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`, degradando limpiamente a `NoOpEvalTracer` si no están presentes):

| Puerta dura | Umbral exigido | Qué verifica |
| :--- | :--- | :--- |
| `numeric_exactness` | **`0,00 €`** error | Primas, capitales, franquicias, potencias, consumos y totales exactos en `Decimal` |
| `date_exactness` | **`100%`** exacto | Fechas de efecto/vencimiento y preaviso legal por meses naturales (art. 22 LCS, bisiestos) |
| `grounding_rate` | **`100%`** verificado | Cada `source_quote` existe literalmente en la `page_number` real del PDF |
| `pii_zero_leak` | **`0`** fugas | Cero PII sembrada o válida en *payload* saliente al LLM, salida final y trazas Langfuse |

Ejecución de tests (CI determinista a `0 €` vs Evals bajo demanda):

```bash
# Suite determinista diaria + Hypothesis + TUI Pilot + esquemas + cobertura (0 EUR, sin red)
uv run pytest -m "not evals and not integration" --cov=peseta_core --cov=peseta_cli --cov=peseta_server -v

# Suite E2E contra Docker Compose live (PostGIS + Valhalla + FastAPI)
uv run pytest -m integration -v

# Suite de Evals reales sobre Golden Dataset (requiere [ai] + grupo evals + clave LLM)
uv run --all-packages --extra ai --group evals --with https://github.com/explosion/spacy-models/releases/download/es_core_news_md-3.8.0/es_core_news_md-3.8.0-py3-none-any.whl pytest -m evals -v
```

- **Documentación y métricas técnicas verificadas (`v0.2.0`):**
  - [evals/RESULTS.md](evals/RESULTS.md): informe real de Evals sobre los 6 PDFs del Golden Dataset con NVIDIA NIM (`nvidia/nemotron-3.5-super-vl-120b-a12b`: **`6/6` (`100%`)** en `numeric_exactness`, `date_exactness`, `grounding_rate` y `pii_zero_leak`).
  - [docs/RELEASE_NOTES_v0.2.0.md](docs/RELEASE_NOTES_v0.2.0.md): resumen ejecutivo del lanzamiento `v0.2.0` e instalación aislada con `uvx`.
  - [docs/ARCHITECTURE_DEEP_DIVE.md](docs/ARCHITECTURE_DEEP_DIVE.md): diseño técnico profundo con diagramas Mermaid (arquitectura híbrida, doble pasada PostGIS+Valhalla y pipeline PII *fail-closed* de 2 capas).
  - [docs/BENCHMARKS.md](docs/BENCHMARKS.md) (`scripts/bench_core.py` y `scripts/bench_server.py`): arranque CLI en `~170 ms`, throughput determinista (`3.477 ops/s` 2.0TD, `68.416 ops/s` Gas TUR, `4.462 ops/s` PII, `7.475 ops/s` Grounding) y carga live en `peseta-server` + Valhalla (`521,97 RPS` `/v1/health`, `524,42 ms` p50 `Palencia → Madrid`, `628 MiB` RAM Valhalla).
  - [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md): auditoría Red-Team, pruebas adversariales PII, **`0 High / 0 Medium` en `bandit -ll`** y **`0 CVEs` en `pip-audit`**.
  - [docs/schemas/](docs/schemas/): 6 contratos JSON Schema versionados sin *drift* (`electricity`, `gas`, `fuel`, `insurance`, `report`, `mcp`).
  - **Calidad y cobertura verificada:** **`175` tests unitarios/propiedades/TUI Pilot** + **`9` tests E2E de integración** + **`6` evals reales**, **`96,65%` cobertura en `peseta-core`** (`93,44%` global), `mypy --strict` (`0` errores) y `ruff` en verde.

---

## Estructura del monorepo (`uv` workspace)

```text
peseta-cli/
├── packages/
│   ├── core/          # peseta-core: motores deterministas, fiscalidad, PII base, reporting (py.typed)
│   ├── cli/           # peseta: CLI Typer, TUI Textual, SQLite local, MCP stdio y extra [ai]
│   └── server/        # peseta-server: FastAPI, workers ESIOS/MITECO/CNMC LKG, PostGIS+Valhalla
├── infra/             # Docker Compose, Dockerfile.server, build_tiles.sh y guía VPS
├── docs/
│   ├── schemas/           # 6 JSON Schemas oficiales generados desde scripts/export_schemas.py
│   ├── screenshots/       # 5 capturas SVG TUI generadas vía scripts/generate_screenshots.py
│   ├── ARCHITECTURE_DEEP_DIVE.md
│   ├── BENCHMARKS.md
│   ├── RELEASE_NOTES_v0.2.0.md
│   └── SECURITY_AUDIT.md
├── evals/                 # Generador, Golden Dataset (6 PDFs), runner y RESULTS.md (6/6 PASS)
├── tests/                 # 175 unitarios/propiedades/Pilot + 9 integración live + 6 evals
├── CONTRIBUTING.md        # Guía de contribución, gates locales y política de privacidad
├── ARCHITECTURE.md        # Diseño técnico inicial y decisiones de arquitectura
├── ROADMAP.md             # Plan por vertical slices y criterios Definition of Done
└── SECURITY.md            # Modelo de amenazas y política fail-closed de PII
```
