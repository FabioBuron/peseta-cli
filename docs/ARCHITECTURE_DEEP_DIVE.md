# Arquitectura Deep Dive — `peseta v0.2.0`

Este documento detalla la separación de responsabilidades del monorepo (`peseta-core`, `peseta`, `peseta-server`), el flujo geoespacial en dos pasadas, la arquitectura de privacidad *fail-closed* en dos capas y las garantías de rendimiento y persistencia implementadas en `v0.2.0`.

---

## 1. Arquitectura híbrida *Local-First* y degradación elegante

La regla arquitectónica principal prohíbe enviar datos privados en claro o ejecutar modelos pesados en el VPS. Todo el cálculo fiscal/tarifario vive en `peseta-core` (`Decimal` al céntimo) para que CLI, TUI (`Textual`) y servidor MCP (`stdio`) funcionen incluso sin conexión ni backend.

```mermaid
flowchart LR
    subgraph CLIENT["Cliente Local (peseta + peseta-core)"]
        ENTRY["CLI Typer · TUI Textual · MCP stdio"]
        CORE["peseta-core (2.0TD, Gas TUR, Fuel, Art. 22 LCS, Reporting)"]
        SQLITE["SQLite WAL (cups_hash SHA-256, cachés TTL, user_version=1)"]
        AI["peseta-ai opcional (pypdfium2 + Presidio/spaCy + BYOK/Ollama)"]

        ENTRY --> CORE
        ENTRY --> SQLITE
        ENTRY -.->|"Solo PDF sin QR o Pólizas"| AI
    end

    subgraph VPS["VPS Docker Compose (10 GB RAM)"]
        API["FastAPI Read-Only (127.0.0.1:8010, X-Request-ID)"]
        WORKERS["Workers (MITECO failover, REE PVPC, CNMC LKG)"]
        PG["PostgreSQL + PostGIS (GIST + uq_cnmc_single_lkg)"]
        VAL["Valhalla (:ro /tmp/valhalla.json, sin elevación)"]

        WORKERS --> PG
        API --> PG
        API --> VAL
    end

    subgraph PUBLIC["Fuentes Públicas / Fallback"]
        REE["apidatos.ree.es"]
        MITECO["Feed oficial MITECO (2 mirrors)"]
        ORS["OpenRouteService (ORS_API_KEY)"]
    end

    ENTRY -->|"HTTPS PESETA_API_URL"| API
    WORKERS --> REE
    WORKERS --> MITECO
    ENTRY -.->|"Degradación elegante (degraded_mode=true)"| REE
    ENTRY -.->|"Fallback SQLite + MITECO"| MITECO
    ENTRY -.->|"Fallback rutas"| ORS
```

---

## 2. Doble pasada geoespacial PostGIS + Valhalla

Para evitar la trampa habitual en autovías españolas de calzadas separadas (una estación barata situada a 80 metros en línea recta pero en el sentido contrario exige kilómetro de retorno), `peseta-server` resuelve desvíos viarios reales en dos fases antes de pasar al ranker determinista de `peseta-core`:

```mermaid
sequenceDiagram
    participant CLI as "Cliente (peseta)"
    participant API as "FastAPI /v1/fuel/optimize-route"
    participant GEO as "GeocoderService + geocode_cache"
    participant VAL as "Valhalla (:ro sin elevación)"
    participant PG as "PostgreSQL + PostGIS"

    CLI->>API: "FuelRouteRequest (origen/destino o Maps URL)"
    API->>GEO: "Geocodificar extremos y waypoints (TTL 30d)"
    API->>VAL: "POST /route base (polyline6 + km + min)"
    API->>PG: "ST_DWithin + ST_LineLocatePoint(route.geom, fs.geog) + filtro 90% autonomía"
    PG-->>API: "Hasta 30 candidatas ordenadas por precio base"
    API->>VAL: "Pasada 1: POST /sources_to_targets (descarta accesos caros)"
    API->>API: "Ordenar preliminarmente y seleccionar Top 5"
    loop "Pasada 2 (Top 5 candidatas)"
        API->>VAL: "POST /route con parada type='break' y preferred_side='same'"
    end
    API->>API: "Ranking determinista en Decimal (net_cost_eur, estimated_savings_eur)"
    API-->>CLI: "FuelRouteOptimizationResult + deep links Maps"
```

Además, en el despliegue Docker del VPS (`infra/docker-compose.yml`), el servicio `valhalla` sobrescribe el *entrypoint* por defecto para generar un `/tmp/valhalla.json` efímero con `jq` y ejecutar directamente `valhalla_service /tmp/valhalla.json`, evitando escrituras sobre `./valhalla/tiles:/custom_files:ro`.

---

## 3. Pipeline PII *fail-closed* de 2 capas y *Grounding* literal

Ninguna cadena que contenga identificadores españoles válidos llega a un proveedor LLM externo ni sale por JSON, Markdown, SVG, MCP `stdio` o Langfuse:

```mermaid
flowchart LR
    PDF["PDF multipágina (pypdfium2, page 1..N)"] --> L1["Capa 1: redact_pii (DNI/NIE mod-23, CIF, IBAN mod-97, CUPS mod-529, Matrícula, Tel, Email)"]
    L1 --> MODE{"¿Proveedor externo o local?"}
    MODE -->|"Externo BYOK"| L2["Capa 2: NER español (Presidio + spaCy es_core_news_md)"]
    L2 -->|"NER no disponible"| BLOCK["NerUnavailableError (fail-closed)"]
    L2 -->|"PERSONA / DIRECCION redactadas"| GATE1["assert_no_pii saliente"]
    MODE -->|"Ollama loopback local"| GATE1
    GATE1 --> LLM["Extracción estructurada Pydantic v2 (source_quote + page_number)"]
    LLM --> GROUND["verify_grounding literal por página"]
    GROUND -->|"Cita ausente o alterada"| REJECT["GroundingValidationError (cero alucinaciones)"]
    GROUND -->|"100% verificado"| OUT["Motor determinista Art. 22 LCS / Comparativa + assert_no_pii salida"]
```

---

## 4. Decisiones clave de diseño y hardening (`v0.2.0`)

- **Motores fiscales en `Decimal` (`ROUND_HALF_UP`):**
  - Electricidad 2.0TD divide los periodos facturados exactamente en subperiodos homogéneos cuando cruzan cambios de IEE (`0.5%` → `2.5%` → `3.8%` → `5.11269632%`), umbrales OMIE 2024 / vuelta al IVA `21%` en 2025, `IGIC`/`IPSI` y años bisiestos (`366` días), incluyendo descuento y financiación del Bono Social y calendario 2.0TD con festivos nacionales fijos (Circular 3/2020 CNMC) y días DST de `23h`/`25h`.
  - Gas Natural aplica conversión opcional `m³ → kWh` (`PCS`), inferencia y alerta de peajes (`RL1` `<= 5.000`, `RL2` `5.000..15.000`, `RL3` `> 15.000` kWh/año), orden legal completo (`fijo + variable + IEH 0,00234 €/kWh + contador + IVA/IGIC/IPSI`) y catálogo TUR BOE.
  - Seguros calcula plazos de preaviso por **meses naturales exactos** según el art. 22 de la Ley 50/1980 (`1 mes` tomador, `2 meses` aseguradora), sin aproximar meses a `30` días.
- **Resiliencia de fuentes públicas e ingesta LKG:**
  - `cnmc_snapshots` mantiene un índice único parcial (`uq_cnmc_single_lkg`) garantizando exactamente un snapshot `is_lkg = TRUE`: si la validación Pydantic o los *sanity checks* fallan, el intento queda auditado como `rejected` y el LKG previo permanece intacto.
  - `MitecoClient` (CLI) e `ingest_miteco` (worker) aplican *failover* automático entre `energia.serviciosmin.gob.es` y `sedeaplicaciones.minetur.gob.es` ante errores HTTP `503`.
  - `peseta_server` añade `http_retry.py` (timeouts explícitos y hasta 2 reintentos ante `TransportError` o HTTP `502`/`503`/`504`), middleware `X-Request-ID` y sanitización PII en logs.
- **SQLite local endurecida:**
  - `LocalDatabase` fuerza en cada conexión `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000` y migración idempotente por `PRAGMA user_version` (`SCHEMA_VERSION = 1`), almacenando únicamente `cups_hash` (SHA-256) y `cups_masked`.
- **Arranque rápido y aislamiento de dependencias:**
  - `peseta_cli` carga perezosamente `textual`, `fastmcp`, `segno`, `httpx`, `rich.table` y `peseta_cli.ai` mediante PEP 562 (`__getattr__`) y `TYPE_CHECKING`, reduciendo el tiempo de importación de `peseta_cli.cli` de `1.162 ms` a `42,5 ms` (`peseta --version` en `~184 ms`).
  - El export base (`uv export --package peseta --no-dev`) permanece aislado de `peseta-server`, `pypdfium2`, `spacy`, `presidio-analyzer`, `langfuse`, `hypothesis` y `pytest-cov`.

---

## 6. Ampliaciones `v0.3.0-dev` (Bloques 1–4)

- **QR de Gas CNMC (`packages/core/src/peseta_core/gas/qr.py`):** parser determinista puro con validación anti-*host spoofing* y autodetección posicional en `peseta gas`.
- **Ingesta diaria CNMC en vivo (`packages/server/src/peseta_server/workers/cnmc.py`):** consulta diaria (`07:00 Europe/Madrid`) a `/api/APIPublica/ofertas` y `/parametros?fecha=dd/MM/yyyy` con `CnmcCircuitBreaker` y preservación LKG (`128` ofertas eléctricas 2.0TD + `193` ofertas de gas en el VPS vivo).
- **Esquema SQLite local `user_version = 4`:** `user_supplies`/`invoices_parsed`/`cache_pvpc`/`cache_cnmc_lkg` (v1), `user_profile` (v2), `cache_catalogs` (v3) y `telco_optimizations` (v4).
- **Optimizador combinatorio `peseta_core.telco`:** búsqueda exacta *branch-and-bound* (`0..10` líneas móviles) sobre 60 ofertas en 11 operadores españoles, exponiendo comparativa operador único vs *split* multioperador y separando 1er año (promos) vs cuota definitiva.
- **Seguros `comparar` y `baja` (art. 22 LCS):** comparador interanual `compare_insurance_renewals` y generador formal `generate_cancellation_letter` con validación segura de rutas (`validate_safe_output_path`) y prioridad `PiiLeakError` (`exit 1`).
- **Superficies unificadas:** `peseta informe --demo` (`2.163,50 EUR/año` en 5 verticales), 6 tools MCP en `stdio`, 5.ª pestaña `Telco` en Textual + 6 capturas SVG y 11 JSON Schemas versionados en `docs/schemas/`.

---

## 7. Arquitectura 100% Local-First (`v0.4.0`)

A partir de `v0.4.0`, **`peseta` no requiere un servidor propio ni claves de API** para funcionar con datos reales en ninguno de los 5 verticales:

- **Parser CNMC compartido (`packages/core/src/peseta_core/cnmc.py`) y `CnmcPublicClient`:** CLI y servidor comparten el parser puro de la API pública OpenAPI 3.0.1 de la CNMC. Una única descarga cada 24 h rellena localmente `luz` (`127+` ofertas 2.0TD) y `gas` (`193+` ofertas + TUR BOE) con `catalog_source: "cnmc_live"` y `degraded_mode: false` (`PESETA_CNMC_LIVE=off` para desactivar).
- **Motor local de rutas rápidas (`MitecoClient.fetch_stations_for_corridor` + Valhalla FOSSGIS + Photon):** geocodificación paralela con Photon filtrada a España, descarga paralela solo de `FiltroProvinciaProducto` para las provincias intersectadas (52 *bboxes* saneadas) y `1` llamada `/route` a `valhalla1.openstreetmap.de` (con failover a espejo MITECO y rechazo de ferry).
- **Verificación opt-in con Branch-and-Bound (`--verificar-desvio`):** sustituye la matriz `/sources_to_targets` (limitada a `150 km` en FOSSGIS) por poda exacta usando la cota inferior `litros × precio >= mejor_coste_real` (máx. `5` paradas, `preferred_side="same"`, caché `detour:...` con polilínea vacía `"[]"` y parada inmediata ante `HTTP 429`). En vías rápidas divididas se añade penalización local de margen izquierdo sin afectar a carreteras convencionales ni calles urbanas.
- **SQLite local `user_version = 6`:** `PRAGMA auto_vacuum = INCREMENTAL` (configurado antes de `WAL` en bases nuevas), tablas `cache_geocode` (≤ 200 / 30 d) y `cache_routes` (≤ 100 / 7 d, coords a 5 dec.), `cache_pvpc` (90 d), `cache_miteco` (24 h / `all_stations` 60 min), `cache_cnmc_lkg` (solo snapshot activo) y `compact_caches()`.
- **Interfaz unificada:** `6` pestañas en Textual (añade `6 · Perfil`), `10` tools MCP sobre `stdio` (con `profile_mode`: `ask`/`use_saved`/`always`/`new`), `7` capturas SVG reproducibles y `User-Agent` identificativo ligado a `__version__` en todos los clientes HTTP.
- **`peseta-server` opcional:** permanece en el repositorio para quien desee auto-hospedar FastAPI + PostGIS + Valhalla detrás de `PESETA_API_URL` en escenarios de uso intensivo.
