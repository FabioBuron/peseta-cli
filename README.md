# `peseta` — Auditor y Optimizador Local-First de Gastos Fijos, Suministros, Hipotecas y Rutas en España

[![CI](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml)
[![Security Audit](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml)
[![Evals](https://github.com/FabioBuron/peseta-cli/actions/workflows/evals.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/evals.yml)
[![Release](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**`peseta`** cruza tus datos privados reales (QR de facturas CNMC, curvas horarias y de maxímetro de Datadis, consumos de gas, rutas reales de combustión y vehículo eléctrico, pólizas en PDF y condiciones hipotecarias) contra datos públicos oficiales y catálogos comerciales de España mediante **motores deterministas al céntimo (`Decimal`)** e **IA quirúrgica protegida bajo Evals y privacidad *fail-closed***.

No es otro wrapper MCP de datos abiertos crudos: la lógica fiscal, tarifaria, financiera, geoespacial y legal vive en motores auditables y offline, dejando los modelos de lenguaje únicamente para extraer PDFs no estructurados con *grounding* literal por página y cero PII saliente.

---

## Inicio rápido: usa `peseta` con tu agente de IA o manualmente

### Opción A — Copia y pega este prompt en tu agente de IA

Funciona con **Claude Code**, **Codex**, **Cursor**, **Antigravity**, **OpenCode**, **Gemini CLI** o cualquier agente con acceso a terminal o MCP:

```text
Usa `peseta` (100% local-first, sin clonar repositorio, sin servidor y sin API keys) para ayudarme a ahorrar en mis gastos fijos en España.

1. Ejecuta siempre `uvx peseta` con `--json --no-input` (o conecta el servidor MCP `uvx peseta mcp serve` / `uvx peseta mcp config --target <claude|cursor|vscode|opencode>`).
2. Si necesitas ver los comandos y flags exactos disponibles, consulta primero `uvx peseta describe --json`.
3. No inventes tarifas, peajes, impuestos, tipos de Euríbor ni precios de gasolineras/cargadores: basa todas las cifras en la salida determinista (`Decimal`) de `peseta` e indica siempre `source`, `data_freshness`, `degraded_mode` y `warnings` si existen.
4. Mantén toda mi información personal en local (nunca publiques ni copies DNI, IBAN, CUPS completos, teléfonos o emails personales).
5. Pregúntame qué quiero optimizar primero:
   - Luz (2.0TD, QR CNMC, Datadis, solar / batería virtual o recarga EV doméstica)
   - Gas natural (TUR BOE vs mercado libre)
   - Ruta en coche (combustión o vehículo eléctrico multi-parada `--ev`)
   - Fibra + móvil + streaming (`telco`)
   - Seguros (comparativa de renovación, directorio de aseguradoras o cartas art. 22 LCS / DGSFP)
   - Hipoteca (bonificaciones, amortización anticipada o cambio/subrogación con Euríbor BdE)
   - Informe consolidado (`informe`)
```

### Opción B — Instalación y uso manual (`uvx peseta`, sin clonar ni claves)

```bash
# Ejecutar la TUI interactiva (7 pestañas) directamente desde PyPI
uvx peseta --demo

# O instalarla de forma permanente en tu terminal
uv tool install peseta

# Comandos reales directos (cero variables de entorno)
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --dias 30 --excedentes-kwh 60 --json
uvx peseta gas --kwh 460 --dias 60 --json
uvx peseta ruta "Palencia" "Madrid" --ev --bateria-kwh 60 --consumo-ev 17 --potencia-dc 150 --json
uvx peseta telco --fibra 600 --moviles 50,25 --sin-fijo --streaming netflix --json
uvx peseta seguros directorio --buscar mapfre --json
uvx peseta hipoteca bonificaciones --demo --json
uvx peseta informe --json

# Desarrollo local desde el repositorio
uv run peseta --demo
```

Atajos dentro de la TUI (`Textual`, arranque `--help` `< 100 ms`):
- **`1` / `2` / `3` / `4` / `5` / `6` / `7`**: cambiar entre **Luz**, **Ruta**, **Seguros**, **Gas**, **Telco**, **Perfil** e **Hipoteca**.
- **`r`**: alternar vista compacta/detallada de subperiodos fiscales (Electricidad y Gas).
- **`m`**: abrir modal QR de Google Maps (pestaña Ruta).
- **`?`**: abrir modal de ayuda con atajos, vertical activa y estado del entorno (`--demo`/`peseta[ai]`).
- **`q`**: salir.

---

## Arquitectura 100% Local-First (sin servidor, dominio ni claves)

```mermaid
flowchart LR
    subgraph LOCAL["Cliente Local-First (uvx / pipx)"]
        UI["TUI Textual (7 pestañas) · CLI Typer · MCP stdio (17 tools)"]
        CORE["peseta-core (2.0TD/Solar, Gas TUR, CNMC, Fuel/EV, Telco+Streaming, Seguros, Hipoteca)"]
        PII["Redactor PII 2 capas (Regex+Checksum + NER local)"]
        SQLITE["SQLite v11 liviano (< 1 MB, TTL + auto-vacuum)"]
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
        REVE["REVE (mapareve.es) + fallback Overpass"]
        BDE["Banco de España (Euríbor 12M CSV)"]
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
    UI -->|"Cargadores CCS2 >=50 kW"| REVE
    UI -->|"Euríbor 12M (caché 24 h)"| BDE
    UI -->|"Geometría ruta (caché 24 h)"| VALPUB
    UI -.->|"Opcional (uso intensivo)"| API
```

**Sin servidor, sin dominio y sin API keys**, los **6 verticales + Perfil** funcionan directamente en tu equipo:
- **`luz`**: precios horarios PVPC reales de `apidatos.ree.es` + ofertas reales de la API pública de la **CNMC** (caché SQLite de 24 h, `catalog_source: "cnmc_live"`, `degraded_mode: false`), **4 territorios fiscales** (Península, Baleares, Canarias IGIC, Ceuta/Melilla IPSI), autoconsumo solar (RD 244/2019 + `--bateria-virtual`) y cruce doméstico de recarga EV en P3 valle (`--km-mensuales-ev`).
- **`gas`**: tarifas **TUR BOE** (`RL.1`/`RL.2`/`RL.3`) y mercado libre reales de la **CNMC** reutilizando la misma caché diaria de 24 h (`degraded_mode: false`).
- **`ruta`**: cálculo local ultrarrápido (**~1,5 s** en frío / **~0,7 s** en caliente) vía **Valhalla FOSSGIS**, **Photon** en paralelo y **MITECO `FiltroProvinciaProducto`** con `--verificar-desvio` (**Branch-and-Bound**), detección automática de peajes y modo `--sin-peajes` / `--con-peajes`. Además soporta **vehículo eléctrico (`--ev`)** multi-parada `0..N` con curva de carga por tramos (`0–60/60–80/80–95/95–100%`), cargadores vivos **REVE**, verificación multi-parada en Valhalla, comparativa vs combustión y benchmark empírico en [`docs/EV_BENCHMARK_30_ROUTES.md`](docs/EV_BENCHMARK_30_ROUTES.md) (**30/30 rutas reales España**, `51/53` paradas `reve_live`).
- **`telco`**: optimizador exacto DP memoizado entre **17 operadores (106 ofertas)** + optimización de **streaming** (`--streaming netflix,prime,...`) + guardia histórica (`--incluir-historicas` para operadores descatalogados como Silbö), sin red.
- **`seguros`**: auditoría de pólizas PDF (`peseta[ai]`), comparativa de renovaciones multirramo (`AUTO`/`HOME`/`HEALTH`/`LIFE` con alertas específicas por ramo), cartas art. 22.2/22.3 LCS, reclamación **DGSFP** y **directorio verificado de 14 aseguradoras** (`peseta seguros directorio`), 100% local.
- **`hipoteca`**: 100% local-first con `bonificaciones` (`2^k` exacto + `switch_off_after_year`), `amortizar` (cuota vs plazo + rentabilidad alternativa neta de IRPF ahorro 5 tramos + topes LCCI Ley 5/2019) y `cambiar` (subrogación/novación con **Euríbor 12M oficial del Banco de España** + sensibilidad ±1 pp).
- **`perfil` e `informe`**: preferencias compartidas entre CLI, TUI (pestaña `6`) y MCP (`17` tools con política `ask`/`always`/`never`), más consolidación real de los **6 verticales** desde SQLite en `peseta informe`.

> **SQLite v11 liviano autogestionado:** `peseta.db` usa `auto_vacuum = INCREMENTAL`, JSON compacto, coordenadas redondeadas a 5 decimales (~1,1 m), metadatos de peaje por variante (`tolls=0`/`tolls=1`), retención automática por TTL y topes de filas (`cache_geocode` ≤ 200 / 30 d, `cache_routes` ≤ 100 / 7 d, `cache_ev_chargers` ≤ 50 / 7 d, `cache_pvpc` 90 d, `cache_miteco` 24 h, `cache_euribor` 1 fila / 24 h, `cache_cnmc_lkg` solo snapshot activo), manteniéndose por debajo de **1 MB**. Se puede desactivar CNMC en vivo con `PESETA_CNMC_LIVE=off` o Valhalla público con `PESETA_VALHALLA_URL=off`.

---

### Capturas de la TUI (`--demo`, `120×36`)

Generadas de forma reproducible con [`scripts/generate_screenshots.py`](scripts/generate_screenshots.py):

| Pestaña | Vista |
| :--- | :--- |
| **1 · Luz (2.0TD)** | ![TUI Electricidad 2.0TD](docs/screenshots/electricity.svg) |
| **2 · Ruta (Carburantes)** | ![TUI Carburantes en ruta](docs/screenshots/fuel.svg) |
| **3 · Seguros (art. 22 LCS)** | ![TUI Seguros](docs/screenshots/insurance.svg) |
| **4 · Gas Natural (TUR/RL)** | ![TUI Gas Natural](docs/screenshots/gas.svg) |
| **5 · Telco (Fibra + Móvil + Streaming)** | ![TUI Telco](docs/screenshots/telco.svg) |
| **6 · Perfil (Preferencias locales)** | ![TUI Perfil](docs/screenshots/profile.svg) |
| **7 · Hipoteca (Bonificaciones / Amortizar / Cambio)** | ![TUI Hipoteca](docs/screenshots/mortgage.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](docs/screenshots/help_modal.svg) |

---

## Novedades `v0.5.0`

- **Optimización de arranque en frío (`--help` `-62%`):** imports estrictamente diferidos manteniendo `BAD_IMPORTS: []` y `--version < 20 ms` / `--help < 100 ms`.
- **Rutas EV multi-parada `0..N` + benchmark de 30 rutas reales en España:** curva de carga DC por tramos (`0–60/60–80/80–95/95–100%`), deduplicación colocalizada por operador, DP exacto con verificador `Decimal`, tiling dinámico REVE (`<= 14` cajas, `<= 240` cargadores), verificación multi-parada Valhalla, URLs multi-parada Google/Apple Maps e informe reproducible en [`docs/EV_BENCHMARK_30_ROUTES.md`](docs/EV_BENCHMARK_30_ROUTES.md) (`30/30` OK, `0` HTTP 429, `51/53` paradas `reve_live`).
- **Nuevo vertical `peseta hipoteca` (100% local-first):** `bonificaciones` (`2^k` exacto + `switch_off_after_year`), `amortizar` (cuota vs plazo + inversión alternativa neta de IRPF ahorro 5 tramos + topes LCCI Ley 5/2019), `cambiar` (subrogación/novación con **Euríbor 12M oficial del Banco de España** + sensibilidad ±1 pp) y nueva pestaña TUI **`7 · Hipoteca`**.
- **Profundización en Luz, Telco y Seguros:** batería virtual solar (`--bateria-virtual`, separada del tope RD 244/2019 y bloqueada en PVPC), cruce doméstico EV en P3 valle (`--km-mensuales-ev`), catálogo telco auditado (**17 operadores / 106 ofertas**) con DP de **streaming** (`--streaming`) y guardia histórica Silbö, auditoría multirramo (`AUTO`/`HOME`/`HEALTH`/`LIFE`), **directorio verificado de 14 aseguradoras** (`peseta seguros directorio`) y cartas art. 22.3 LCS + DGSFP.
- **SQLite v8, 15 tools MCP, 13 JSON Schemas y 8 capturas SVG:** `peseta informe` real consolidando los 6 verticales desde SQLite (`< 1 MB`, `0` PII), suite adversarial de PII/parsers y E2E Textual Pilot sobre las 7 pestañas.

Detalle completo en [`docs/RELEASE_NOTES_v0.5.1.md`](docs/RELEASE_NOTES_v0.5.1.md) (previos: [`v0.5.0`](docs/RELEASE_NOTES_v0.5.0.md), [`v0.4.0`](docs/RELEASE_NOTES_v0.4.0.md), [`v0.3.1`](docs/RELEASE_NOTES_v0.3.1.md)) e informe técnico en [`docs/DEEP_OPT_REPORT_v0.5.0.md`](docs/DEEP_OPT_REPORT_v0.5.0.md) y [`HARD_EVAL_REPORT_v0.3.1.md`](docs/HARD_EVAL_REPORT_v0.3.1.md).

## Referencia CLI (6 verticales + Perfil + Informe + MCP)

Todos los comandos analíticos aceptan `--json` (JSON estricto en `stdout`, validado con Pydantic v2 y verificado contra PII) y `--no-input`. Los alias en inglés de `v0.2.0` (`electricity simulate`, `gas simulate`, `fuel optimize`, `insurance audit`, `report`) permanecen disponibles de forma oculta (`hidden=True`).

| Comando | Qué resuelve | Entradas principales |
| :--- | :--- | :--- |
| `peseta luz` | Compara PVPC horario y mercado libre 2.0TD al céntimo + potencia P1/P2 (RD 1955/2000) + solar/EV doméstico | QR CNMC, PDF (`peseta[ai]`), CSV (`Datadis`/`i-DE`/`e-distribución`/`UFD`/`E-REDES`, descarte inmediato de `CUPS`/PII), `--margen-potencia-pct`, `--kwh-p1/--kwh-p2/--kwh-p3`, `--territorio`, `--excedentes-kwh`, `--bateria-virtual`, `--km-mensuales-ev`, `--bono-social`, `--demo` |
| `peseta gas` | Compara TUR BOE (`RL.1`/`RL.2`/`RL.3`) vs mercado libre con IEH, contador e IVA | QR CNMC gas, `--kwh` o `--m3` (`--pcs`), `--dias`, `--peaje`, `--importe-actual`, `--cp`, `--demo` |
| `peseta ruta` | Optimiza repostaje en ruta (1 o **multi-parada DP** + filtros/descuentos de marca + `--ida-y-vuelta` + **detección/evitación de peajes** + **enlaces Google/Apple Maps cortos y largos**), búsqueda local **`ruta cerca`** (ciudad, coords o pin Maps) o **viaje EV multi-parada `0..N`** | `ORIGEN DESTINO`, `cerca UBICACIÓN`, `https://maps.app.goo.gl/ejemploRuta`, `--carburante`, `--litros`, `--descuento` (`waylet`/`moeve-gow`/`mi-bp`/`carrefour`/`club-galp`/`shell-clubsmart`), `--sin-descuentos`, `--ida-y-vuelta`, `--sin-peajes`, `--con-peajes`, `--deposito-litros`, `--sin-low-cost`, `--solo-primeras-marcas`, `--verificar-desvio`, `--ev`, `--demo` |
| `peseta telco` | Optimiza fibra, fijo, hasta 10 líneas móviles, streaming y **permanencia** (`switch_now` vs `wait`) entre **17 operadores** | `--fibra`, `--moviles`, `--fijo`, `--streaming`, `--importe-actual`, `--penalizacion-baja`, `--meses-permanencia`, `--penalizacion-fija`, `--5g`, `--red`, `--excluir-red`, `--solo-un-operador`, `--incluir-historicas`, `--demo` |
| `peseta seguros` | Audita pólizas PDF vs presupuestos, compara 4 ramos, directorio 14 aseguradoras y cartas legales | `comparar`, `directorio --buscar`, `baja` (`--fecha-aviso`), `oposicion-subida`, `reclamacion-dgsfp`, `--demo` |
| `peseta hipoteca` | Analiza bonificaciones (`2^k`), amortización anticipada (cuota/plazo + IRPF) y cambio con Euríbor BdE | `bonificaciones --producto`, `amortizar --importe`, `cambiar --nueva-modalidad --euribor`, `--offline`, `--tui`, `--demo` |
| `peseta perfil` | Gestiona preferencias locales (hogar, combustión, EV y política MCP) en SQLite | `mostrar`, `configurar` (`--politica-mcp`), `reset`, `--tui` |
| `peseta informe` | Consolida el ahorro estimado real de los **6 verticales** desde SQLite en Markdown/JSON sin PII | `--demo`, `--salida <ruta.md>`, `--json` |
| `peseta describe` | Inspecciona comandos, flags, defaults de perfil y los **13 JSON Schemas** embebidos | `[COMANDO]`, `--json` |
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

Expone **17 *tools*** tipadas sobre `FastMCP` (`stdio`):
1. `simulate_electricity_20td`
2. `analyze_electricity_csv`
3. `simulate_gas_tur`
4. `optimize_fuel_route`
5. `find_nearby_fuel`
6. `optimize_ev_route`
7. `optimize_telco_bundle`
8. `audit_insurance_policies`
9. `compare_insurance_renewals`
10. `generate_cancellation_letter`
11. `analyze_mortgage_bonuses`
12. `simulate_mortgage_prepayment`
13. `compare_mortgage_switch`
14. `generate_executive_report`
15. `get_user_profile`
16. `save_user_profile`
17. `reset_user_profile`

Con `profile_mode` (`ask` / `use_saved` / `always` / `new`), si existe un perfil guardado con política `ask`, `luz`/`gas`/`ruta` piden confirmación previa (`action_required: "choose_profile_mode"`) antes de aplicarlo o ignorarlo.

Toda respuesta usa el *envelope* `McpToolResponse[T]` (`data`, `data_freshness`, `source`, `degraded_mode`, `taxes_included`, `assumptions`, `warnings`) y pasa la puerta *fail-closed* `assert_no_pii`, bloqueando DNI/NIE, CIF, IBAN, CUPS completos en claro, matrículas, teléfonos y correos personales.

---

## Privacidad 2 capas, Golden Dataset y Evals

Para extraer pólizas y facturas sin QR se instala bajo demanda el extra `peseta[ai]` (manteniendo el paquete base ligero libre de ML/PDF/servidor):

```bash
# Uso directo con uvx o instalación permanente con uv tool
uvx --with 'peseta[ai]' peseta seguros poliza.pdf --presupuesto oferta.pdf
uv tool install 'peseta[ai]'
python -m spacy download es_core_news_md
```

- **Capa 1 (`peseta-core`, siempre activa):** redacción determinista con validación por *checksum* (DNI/NIE mod-23, CIF, IBAN mod-97, CUPS mod-529, matrículas con lista de exclusión de unidades físicas, teléfonos y emails con allowlist corporativa SAC verificada).
- **Capa 2 (`peseta[ai]`):** NER local en español (`Presidio` + `spaCy`) para nombres propios y direcciones postales antes de llamar a BYOK (`OPENAI_API_KEY` con `OPENAI_BASE_URL`/`PESETA_AI_BASE_URL` opcional, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) o ejecución 100% local con `OLLAMA_HOST`. Si falta NER local al usar una API externa, el pipeline aborta en modo *fail-closed*.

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

- **Self-hosting opcional (VPS):** `peseta-server` (FastAPI + PostGIS + Valhalla con doble pasada exacta de sentido en autovía) sigue disponible como opción avanzada configurando `PESETA_API_URL`, con guía de despliegue en [docs/DEPLOY_COOLIFY_HTTPS.md](docs/DEPLOY_COOLIFY_HTTPS.md).
- **Documentación y métricas técnicas:**
  - [docs/EV_BENCHMARK_30_ROUTES.md](docs/EV_BENCHMARK_30_ROUTES.md): benchmark empírico de 30 rutas EV reales en España (`scripts/benchmark_ev_routes.py`).
  - [docs/HARD_EVAL_REPORT_v0.3.1.md](docs/HARD_EVAL_REPORT_v0.3.1.md): informe técnico de hardening `v0.3.1` y auditoría forense del catálogo CNMC en vivo.
  - [docs/DEEP_OPT_REPORT_v0.5.0.md](docs/DEEP_OPT_REPORT_v0.5.0.md): informe ejecutivo de optimización profunda y QA ciega `v0.5.0`.
  - [docs/RELEASE_NOTES_v0.5.1.md](docs/RELEASE_NOTES_v0.5.1.md) (previos: [v0.5.0](docs/RELEASE_NOTES_v0.5.0.md), [v0.4.0](docs/RELEASE_NOTES_v0.4.0.md), [v0.3.1](docs/RELEASE_NOTES_v0.3.1.md), [v0.3.0](docs/RELEASE_NOTES_v0.3.0.md), [v0.2.0](docs/RELEASE_NOTES_v0.2.0.md)): notas de lanzamiento e instalación con `uvx`.
  - [docs/DEPLOY_COOLIFY_HTTPS.md](docs/DEPLOY_COOLIFY_HTTPS.md): override Compose opcional para exponer `peseta-server` tras HTTPS en Coolify.
  - [docs/PYPI_TRUSTED_PUBLISHING.md](docs/PYPI_TRUSTED_PUBLISHING.md): configuración exacta de Trusted Publishing (OIDC) para `peseta-core` y `peseta`.
  - [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md): auditoría Red-Team, pruebas adversariales PII, `bandit -ll` y `pip-audit`.
  - [docs/ARCHITECTURE_DEEP_DIVE.md](docs/ARCHITECTURE_DEEP_DIVE.md): diseño técnico profundo con diagramas Mermaid.
  - [docs/BENCHMARKS.md](docs/BENCHMARKS.md) (`scripts/bench_core.py` y `scripts/bench_server.py`): benchmarks reproducibles deterministas y de carga live.
  - [evals/RESULTS.md](evals/RESULTS.md): informe real de Evals sobre los 6 PDFs del Golden Dataset.
  - [docs/schemas/](docs/schemas/): **14 contratos JSON Schema** versionados sin *drift* (`cancellation`, `describe`, `electricity`, `ev_route`, `fuel`, `gas`, `insurance`, `insurance_renewal`, `mcp`, `mortgage`, `nearby_fuel`, `profile`, `report`, `telco`).

---

## Estructura del monorepo (`uv` workspace)

```text
peseta-cli/
├── packages/
│   ├── core/          # peseta-core: motores deterministas (2.0TD, gas, fuel, EV, telco, seguros, hipoteca), PII base, reporting
│   ├── cli/           # peseta: CLI Typer, TUI Textual (7 pestañas), SQLite v10 local, MCP stdio (17 tools) y extra [ai]
│   └── server/        # peseta-server: FastAPI opcional, workers ESIOS/MITECO/CNMC LKG, PostGIS+Valhalla
├── infra/             # Docker Compose, Dockerfile.server, build_tiles.sh y guía VPS opcional
├── scripts/           # export_schemas.py, generate_screenshots.py, audit_telco_catalog.py, benchmark_ev_routes.py
├── docs/
│   ├── schemas/           # 14 JSON Schemas oficiales generados desde scripts/export_schemas.py
│   ├── screenshots/       # 8 capturas SVG TUI generadas vía scripts/generate_screenshots.py
│   ├── EV_BENCHMARK_30_ROUTES.md
│   ├── ARCHITECTURE_DEEP_DIVE.md
│   ├── BENCHMARKS.md
│   ├── DEPLOY_COOLIFY_HTTPS.md
│   ├── HARD_EVAL_REPORT_v0.3.1.md
│   ├── PYPI_TRUSTED_PUBLISHING.md
│   ├── RELEASE_NOTES_v0.2.0.md
│   ├── RELEASE_NOTES_v0.3.0.md
│   ├── RELEASE_NOTES_v0.3.1.md
│   ├── DEEP_OPT_REPORT_v0.5.0.md
│   ├── RELEASE_NOTES_v0.4.0.md
│   ├── RELEASE_NOTES_v0.5.0.md
│   ├── RELEASE_NOTES_v0.5.1.md
│   └── SECURITY_AUDIT.md
├── evals/                 # Generador, Golden Dataset (6 PDFs), runner y RESULTS.md
├── tests/                 # Suite unitaria/propiedades/Pilot/adversarial PII, integración live y evals
├── CONTRIBUTING.md        # Guía de contribución, gates locales y política de privacidad
├── ARCHITECTURE.md        # Diseño técnico inicial y decisiones de arquitectura
├── ROADMAP.md             # Plan por vertical slices y criterios Definition of Done
└── SECURITY.md            # Modelo de amenazas y política fail-closed de PII
```
