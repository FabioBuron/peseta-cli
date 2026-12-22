# `peseta` — Auditor y Optimizador Local-First de Gastos Fijos, Suministros y Rutas en España

[![CI](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml)
[![Security Audit](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml)
[![Evals](https://github.com/FabioBuron/peseta-cli/actions/workflows/evals.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/evals.yml)
[![Release](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**`peseta`** cruza tus datos privados reales (QR de facturas CNMC, curvas horarias y de maxímetro de Datadis, consumos de gas, rutas reales y pólizas en PDF) contra datos públicos oficiales y catálogos comerciales de España mediante **motores deterministas al céntimo (`Decimal`)** e **IA quirúrgica protegida bajo Evals y privacidad *fail-closed***.

No es otro wrapper MCP de datos abiertos crudos: la lógica fiscal, tarifaria, geoespacial y legal vive en motores auditables y offline, dejando los modelos de lenguaje únicamente para extraer PDFs no estructurados con *grounding* literal por página y cero PII saliente.

---

## Arquitectura 100% Local-First (sin servidor, dominio ni claves)

```mermaid
flowchart LR
    subgraph LOCAL["Cliente Local-First (uvx / pipx)"]
        UI["TUI Textual (6 pestañas) · CLI Typer · MCP stdio (10 tools)"]
        CORE["peseta-core (2.0TD, Gas TUR, CNMC, Fuel, Telco, Seguros)"]
        PII["Redactor PII 2 capas (Regex+Checksum + NER local)"]
        SQLITE["SQLite Local liviano (< 1 MB, TTL + auto-vacuum)"]
        AI["Extra opcional peseta-ai (pypdfium2 + Presidio/spaCy + BYOK/Ollama)"]

        UI --> CORE
        UI --> SQLITE
        UI -.->|"Solo PDFs sin QR / Pólizas"| AI
        AI --> PII
    end

    subgraph PUBLIC["APIs Públicas Oficiales / Comunitarias (directo por IP de usuario)"]
        CNMC["API pública CNMC (Luz + Gas + TUR BOE)"]
        REE["apidatos.ree.es (PVPC horario)"]
        MITECO["MITECO FiltroProvinciaProducto (paralelo)"]
        VALPUB["Valhalla FOSSGIS + Photon (1 req/ruta)"]
    end

    subgraph VPS["Self-hosting opcional (peseta-server, Docker Compose)"]
        API["FastAPI Read-Only (PESETA_API_URL)"]
        VAL["PostGIS + Valhalla (doble pasada en autovía)"]
        API --> VAL
    end

    UI -->|"Tarifas vivas (caché 24 h)"| CNMC
    UI -->|"PVPC directo"| REE
    UI -->|"Solo provincias del corredor"| MITECO
    UI -->|"Geometría ruta (caché 24 h)"| VALPUB
    UI -.->|"Opcional (uso intensivo)"| API
```

**Sin servidor, sin dominio y sin API keys**, los **5 verticales + Perfil** funcionan directamente en tu equipo:
- **`luz`**: precios horarios PVPC reales de `apidatos.ree.es` + ofertas reales de la API pública de la **CNMC** (`127+` tarifas 2.0TD, caché SQLite de 24 h, `catalog_source: "cnmc_live"`, `degraded_mode: false`).
- **`gas`**: tarifas **TUR BOE** (`RL.1`/`RL.2`/`RL.3`) y mercado libre reales de la **CNMC** (`193+` ofertas) reutilizando la misma caché diaria de 24 h (`degraded_mode: false`).
- **`ruta`**: cálculo local ultrarrápido (**~1,5 s** en frío / **~0,7 s** en caliente) vía **Valhalla FOSSGIS** (`1` llamada `/route`), **Photon** en paralelo y **MITECO `FiltroProvinciaProducto`** descargando únicamente las provincias del corredor, con heurística local en vías rápidas divididas y opción `--verificar-desvio` (**Branch-and-Bound**, parada temprana, `2–6` llamadas / `4,16` de media, óptimo global demostrado en `84%` de rutas; `degraded_mode: false`; atribución OSM).
- **`telco`**: optimizador exacto DP memoizado entre 11 operadores con catálogo curado local (sin red).
- **`seguros`**: auditoría de pólizas PDF (`peseta[ai]`), comparativa de renovaciones PDF/JSON y cartas de baja art. 22.2/22.3 LCS (100% local).
- **`perfil`**: preferencias compartidas entre CLI, TUI (pestaña `6`) y MCP (`10` tools con política `ask`/`always`/`never`).

> **SQLite liviano autogestionado:** `peseta.db` usa `auto_vacuum = INCREMENTAL`, JSON compacto, coordenadas de ruta redondeadas a 5 decimales (~1,1 m), retención automática por TTL y topes de filas (`cache_geocode` ≤ 200 / 30 d, `cache_routes` ≤ 100 / 7 d, `cache_pvpc` 90 d, `cache_miteco` 24 h, `cache_cnmc_lkg` solo snapshot activo), manteniéndose típicamente por debajo de **1 MB**. Se puede desactivar CNMC en vivo con `PESETA_CNMC_LIVE=off` o Valhalla público con `PESETA_VALHALLA_URL=off`.

---

## Inicio rápido en 5 segundos (`uvx peseta`)

```bash
# Directo desde PyPI con uvx (sin clonar el repositorio)
uvx peseta --demo

# Desarrollo local desde el repositorio
uv run peseta --demo
```

Atajos dentro de la TUI (`Textual`):
- **`1` / `2` / `3` / `4` / `5` / `6`**: cambiar entre **Luz**, **Ruta**, **Seguros**, **Gas**, **Telco** y **Perfil**.
- **`r`**: alternar vista compacta/detallada de subperiodos fiscales (Electricidad y Gas).
- **`?`**: abrir modal de ayuda con atajos, vertical activa y estado del entorno (`--demo`/`peseta[ai]`).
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
| **6 · Perfil (Preferencias locales)** | ![TUI Perfil](docs/screenshots/profile.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](docs/screenshots/help_modal.svg) |

---

## Novedades `v0.4.0`

- **Arquitectura 100% local-first sin servidor ni API keys:** `uvx peseta` ofrece datos reales frescos en los 5 verticales directamente desde el equipo del usuario (`degraded_mode: false`), reservando `peseta-server` (VPS) únicamente como opción avanzada para uso intensivo.
- **Catálogo CNMC vivo directo en local:** `peseta_core.cnmc` compartido entre CLI y servidor; **1 descarga cada 24 h** (`CnmcPublicClient`) rellena `luz` (`127+` tarifas 2.0TD) y `gas` (`193+` ofertas + TUR BOE) con `catalog_source: "cnmc_live"`. Desactivable con `PESETA_CNMC_LIVE=off`.
- **Rutas provinciales ultrarrápidas + `--verificar-desvio` (Branch-and-Bound):** `MitecoClient.fetch_stations_for_corridor` consulta en paralelo únicamente `FiltroProvinciaProducto` de las provincias del corredor (52 *bboxes* saneadas) junto con Valhalla FOSSGIS (`1` llamada `/route`, `~1,5 s` frío / `~0,7 s` caliente) y Photon en paralelo. Con `--verificar-desvio`, ejecuta **Branch-and-Bound exacto** (`min(litros × precio) >= mejor_coste_real`, máx. 5 paradas, `4,16` llamadas medias, óptimo global demostrado en `84%` de las 50 rutas reales testadas, `-50%` trampas `≥ 5 km`).
- **SQLite v6 liviano autogestionado:** `PRAGMA auto_vacuum = INCREMENTAL`, JSON compacto, coordenadas a 5 decimales (~1,1 m), poda automática por TTL y topes (`cache_geocode` ≤ 200 / 30 d, `cache_routes` ≤ 100 / 7 d, `cache_pvpc` 90 d, `cache_miteco` 24 h, `cache_cnmc_lkg` solo snapshot activo) y `compact_caches()` (`~660 KB` en uso normal).
- **Perfil unificado en CLI, TUI (`6 · Perfil`) y MCP (`10` tools):** nuevas tools `get_user_profile`, `save_user_profile` y `reset_user_profile`, más `profile_mode` (`ask` / `use_saved` / `always` / `new`) en `luz`, `gas` y `ruta`.
- **Pulido de auditoría a ciegas y política `User-Agent`:** filtrado de red dual en `telco` (móvil Movistar en Digi convergente), `--fecha-aviso` art. 22.3 LCS y placeholder neutral `[NOMBRE_ASEGURADORA]` en `seguros baja`, cabecera `User-Agent: peseta-cli/0.4.0` en todos los clientes HTTP directos, y nueva captura `docs/screenshots/profile.svg`.

Detalle histórico de la release anterior en [`docs/RELEASE_NOTES_v0.3.1.md`](docs/RELEASE_NOTES_v0.3.1.md) y [`docs/HARD_EVAL_REPORT_v0.3.1.md`](docs/HARD_EVAL_REPORT_v0.3.1.md).

## Novedades `v0.3.1` (histórico)

- **Hardening integral y auditoría CNMC en vivo:** correcciones de rutas largas en Valhalla (`> 350 km`), fallback Nominatim, selección de periodo vigente y recargos de gestión ocultos en ofertas CNMC, validación de *symlinks* en cartas de baja, `pcs=0` explícito en QR de gas, cálculo legal de fechas año 0 y endurecimiento SQLite WAL (`busy_timeout=10000`). Detalle completo en [`docs/HARD_EVAL_REPORT_v0.3.1.md`](docs/HARD_EVAL_REPORT_v0.3.1.md).
- **CLI en español con autodetección:** `peseta luz`, `peseta gas` (incluye QR CNMC oficial de gas), `peseta ruta` (Google Maps / Apple Maps con anti-SSRF), `peseta telco` (optimizador exacto DP memoizado entre 11 operadores), `peseta seguros` (`comparar` y `baja` art. 22 LCS), `peseta perfil`, `peseta informe`, `peseta describe [COMANDO] --json` y `peseta ayuda`. Los comandos en inglés de `v0.2.0` permanecen como alias ocultos (`hidden=True`).
- **Catálogo CNMC vivo directo en local:** `luz` y `gas` consultan la API pública OpenAPI 3.0.1 de la CNMC una sola vez cada 24 h sin necesitar VPS (`cnmc_live` + TUR BOE), guardando ambos catálogos compactos en SQLite (`< 150 KB` entre los dos).
- **Rutas locales ultrarrápidas y SQLite liviano:** `peseta ruta` descarga solo las provincias y el producto del corredor vía `MITECO FiltroProvinciaProducto` en paralelo, cachea geocodificación/rutas con topes acotados y mantiene `peseta.db` compacto con `auto_vacuum = INCREMENTAL`.
- **10 tools MCP sobre `stdio`:** `simulate_electricity_20td`, `simulate_gas_tur`, `optimize_fuel_route`, `optimize_telco_bundle`, `audit_insurance_policies`, `compare_insurance_renewals`, `generate_cancellation_letter`, `get_user_profile`, `save_user_profile` y `reset_user_profile`.
- **11 JSON Schemas versionados sin *drift*** en [`docs/schemas/`](docs/schemas/), guías de despliegue HTTPS en Coolify ([`docs/DEPLOY_COOLIFY_HTTPS.md`](docs/DEPLOY_COOLIFY_HTTPS.md)) y publicación OIDC en PyPI ([`docs/PYPI_TRUSTED_PUBLISHING.md`](docs/PYPI_TRUSTED_PUBLISHING.md)), y notas en [`docs/RELEASE_NOTES_v0.3.1.md`](docs/RELEASE_NOTES_v0.3.1.md) (previo: [`docs/RELEASE_NOTES_v0.3.0.md`](docs/RELEASE_NOTES_v0.3.0.md)).

## Referencia CLI (5 verticales + Perfil + Informe + MCP)

Todos los comandos analíticos aceptan `--json` (JSON estricto en `stdout`, validado con Pydantic v2 y verificado contra PII) y `--no-input`. Los alias en inglés de `v0.2.0` (`electricity simulate`, `gas simulate`, `fuel optimize`, `insurance audit`, `report`) permanecen disponibles de forma oculta (`hidden=True`).

| Comando | Qué resuelve | Entradas principales |
| :--- | :--- | :--- |
| `peseta luz` | Compara PVPC horario y mercado libre 2.0TD al céntimo + potencia óptima | QR CNMC, PDF (`peseta[ai]`), CSV Datadis, `--kwh-p1/--kwh-p2/--kwh-p3`, `--cp`, `--territorio`, `--bono-social`, `--demo` |
| `peseta gas` | Compara TUR BOE (`RL.1`/`RL.2`/`RL.3`) vs mercado libre con IEH, contador e IVA | QR CNMC gas, `--kwh` o `--m3` (`--pcs`), `--dias`, `--peaje`, `--importe-actual`, `--cp`, `--demo` |
| `peseta ruta` | Optimiza repostaje en ruta (local Valhalla + Photon + MITECO provincial con `--verificar-desvio` Branch-and-Bound opcional, o VPS opcional) + QR `segno` | `ORIGEN DESTINO` o URL Google/Apple Maps, `--carburante`, `--litros`, `--consumo`, `--autonomia`, `--verificar-desvio`, `--demo` |
| `peseta telco` | Optimiza combinaciones de fibra, fijo y hasta 10 líneas móviles entre 11 operadores | `--fibra`, `--moviles` / `--movil`, `--fijo`, `--5g`, `--red`, `--excluir-red`, `--solo-un-operador`, `--sin-permanencia`, `--actual`/`--gasto-actual`, `--demo` |
| `peseta seguros` | Audita pólizas PDF vs presupuestos con citas por página (`comparar` PDF/JSON y `baja` art. 22.2/22.3 LCS) | `--poliza-actual`, `--presupuesto`, `--ramo`, `--proveedor`, `--modelo`, subcomandos `comparar`/`baja` (`--fecha-aviso`), `--demo` |
| `peseta perfil` | Gestiona preferencias locales y política MCP (CLI o pestaña `Perfil` en TUI con `--tui`) | `mostrar`, `configurar` (`--politica-mcp`), `reset`, `--tui` |
| `peseta informe` | Consolida el ahorro estimado en un único informe ejecutivo Markdown/JSON sin PII | `--demo`, `--salida <ruta.md>`, `--json` |
| `peseta describe` | Inspecciona comandos, flags, defaults de perfil y los 11 JSON Schemas embebidos | `[COMANDO]`, `--json` |
| `peseta ayuda` | Muestra ayuda progresiva de raíz o detalle extendido de un comando concreto | `[COMANDO]`, `--json` |
| `peseta mcp serve` | Arranca el servidor MCP sobre transporte `stdio` estricto (logs a `stderr`) | — |
| `peseta mcp config` | Instala el servidor MCP haciendo *merge* JSON seguro y copia `.bak` | `--target <claude\|cursor\|vscode\|opencode>`, `--dry-run`, `--config-path` |

---

## Servidor MCP (`stdio`) y garantía cero-PII

Previsualiza o instala la configuración MCP sin sobrescribir otros servidores:

```bash
uvx peseta mcp config --target cursor --dry-run
uvx peseta mcp config --target claude
```

Expone **10 *tools*** tipadas sobre `FastMCP` (`stdio`):
1. `simulate_electricity_20td`
2. `simulate_gas_tur`
3. `optimize_fuel_route`
4. `optimize_telco_bundle`
5. `audit_insurance_policies`
6. `compare_insurance_renewals`
7. `generate_cancellation_letter`
8. `get_user_profile`
9. `save_user_profile`
10. `reset_user_profile`

Con `profile_mode` (`ask` / `use_saved` / `always` / `new`), si existe un perfil guardado con política `ask`, `luz`/`gas`/`ruta` piden confirmación previa (`action_required: "choose_profile_mode"`) antes de aplicarlo o ignorarlo.

Toda respuesta usa el *envelope* `McpToolResponse[T]` (`data`, `data_freshness`, `source`, `degraded_mode`, `taxes_included`, `assumptions`, `warnings`) y pasa la puerta *fail-closed* `assert_no_pii`, bloqueando DNI/NIE, CIF, IBAN, CUPS completos en claro, matrículas, teléfonos y correos.

---

## Privacidad 2 capas, Golden Dataset y Evals

Para extraer pólizas y facturas sin QR se instala bajo demanda el extra `peseta[ai]` (manteniendo el paquete base ligero libre de ML/PDF/servidor):

```bash
# Uso directo con uvx o instalación permanente con uv tool
uvx --with 'peseta[ai]' peseta seguros poliza.pdf --presupuesto oferta.pdf
uv tool install 'peseta[ai]'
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

- **Self-hosting opcional (VPS):** `peseta-server` (FastAPI + PostGIS + Valhalla con doble pasada exacta de sentido en autovía) sigue disponible para uso intensivo configurando `PESETA_API_URL`, con guía de despliegue en [docs/DEPLOY_COOLIFY_HTTPS.md](docs/DEPLOY_COOLIFY_HTTPS.md).
- **Documentación y métricas técnicas:**
  - [docs/HARD_EVAL_REPORT_v0.3.1.md](docs/HARD_EVAL_REPORT_v0.3.1.md): informe técnico de hardening `v0.3.1`, auditoría forense del catálogo CNMC en vivo, estado HTTPS en Coolify y PyPI Trusted Publishing.
  - [docs/RELEASE_NOTES_v0.4.0.md](docs/RELEASE_NOTES_v0.4.0.md) (previos: [v0.3.1](docs/RELEASE_NOTES_v0.3.1.md), [v0.3.0](docs/RELEASE_NOTES_v0.3.0.md), [v0.2.0](docs/RELEASE_NOTES_v0.2.0.md)): notas de lanzamiento e instalación con `uvx`.
  - [docs/DEPLOY_COOLIFY_HTTPS.md](docs/DEPLOY_COOLIFY_HTTPS.md): override Compose y guía para exponer `peseta-server` tras HTTPS en Coolify.
  - [docs/PYPI_TRUSTED_PUBLISHING.md](docs/PYPI_TRUSTED_PUBLISHING.md): configuración exacta de Trusted Publishing (OIDC) para `peseta-core` y `peseta`.
  - [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md): auditoría Red-Team, pruebas adversariales PII, `bandit -ll` y `pip-audit`.
  - [docs/ARCHITECTURE_DEEP_DIVE.md](docs/ARCHITECTURE_DEEP_DIVE.md): diseño técnico profundo con diagramas Mermaid (arquitectura híbrida, doble pasada PostGIS+Valhalla y pipeline PII *fail-closed* de 2 capas).
  - [docs/BENCHMARKS.md](docs/BENCHMARKS.md) (`scripts/bench_core.py` y `scripts/bench_server.py`): benchmarks reproducibles deterministas y de carga live.
  - [evals/RESULTS.md](evals/RESULTS.md): informe real de Evals sobre los 6 PDFs del Golden Dataset (`numeric_exactness`, `date_exactness`, `grounding_rate` y `pii_zero_leak`).
  - [docs/schemas/](docs/schemas/): **11 contratos JSON Schema** versionados sin *drift* (`cancellation`, `describe`, `electricity`, `fuel`, `gas`, `insurance`, `insurance_renewal`, `mcp`, `profile`, `report`, `telco`).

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
│   ├── schemas/           # 11 JSON Schemas oficiales generados desde scripts/export_schemas.py
│   ├── screenshots/       # 7 capturas SVG TUI generadas vía scripts/generate_screenshots.py
│   ├── ARCHITECTURE_DEEP_DIVE.md
│   ├── BENCHMARKS.md
│   ├── DEPLOY_COOLIFY_HTTPS.md
│   ├── HARD_EVAL_REPORT_v0.3.1.md
│   ├── PYPI_TRUSTED_PUBLISHING.md
│   ├── RELEASE_NOTES_v0.2.0.md
│   ├── RELEASE_NOTES_v0.3.0.md
│   ├── RELEASE_NOTES_v0.3.1.md
│   ├── RELEASE_NOTES_v0.4.0.md
│   └── SECURITY_AUDIT.md
├── evals/                 # Generador, Golden Dataset (6 PDFs), runner y RESULTS.md
├── tests/                 # Suite unitaria/propiedades/Pilot, integración live y evals
├── CONTRIBUTING.md        # Guía de contribución, gates locales y política de privacidad
├── ARCHITECTURE.md        # Diseño técnico inicial y decisiones de arquitectura
├── ROADMAP.md             # Plan por vertical slices y criterios Definition of Done
└── SECURITY.md            # Modelo de amenazas y política fail-closed de PII
```
