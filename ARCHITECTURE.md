# ARCHITECTURE — `peseta`

Documento técnico de arquitectura, contratos de datos y decisiones operativas para el sistema híbrido **Cliente Local-First (`uvx peseta`) + VPS Propio (Docker Compose)**.

---

## 1. Visión general y fronteras del sistema

`peseta` separa estrictamente los **datos privados del usuario** (que permanecen en su máquina salvo invocación explícita y redactada de un LLM externo) de la **infraestructura de datos públicos y geoespacial** (alojada en un VPS de 10 GB de RAM). Si el VPS no está disponible, el cliente degrada de forma elegante hacia APIs públicas directas y catálogos curados locales.

```mermaid
flowchart LR
    subgraph LOCAL["Entorno Local del Usuario (uvx peseta)"]
        UI["TUI Textual / CLI Typer / MCP stdio"]
        CORE["peseta-core (Motores deterministas + Reglas fiscales + Catálogo curado)"]
        PII["Redactor PII Base (Regex + Checksum)"]
        DB_LOC["SQLite Local (Datos privados + Caché TTL)"]
        AI_OPT["Extra opcional peseta-ai (NER local + Extractor PDF)"]
        LLM_EXT["LLM Externo BYOK o Ollama local"]

        UI --> CORE
        UI --> DB_LOC
        CORE --> PII
        UI -.->|"Solo Fase 2"| AI_OPT
        PII -->|"Fail-closed: 0 PII"| AI_OPT
        AI_OPT -->|"Texto ya redactado"| LLM_EXT
    end

    subgraph VPS["VPS Propio (Docker Compose, 10 GB RAM)"]
        API["FastAPI (Lectura)"]
        WORKERS["Workers Ingesta (ESIOS, MITECO, CNMC LKG)"]
        PG["PostgreSQL + PostGIS (Historico + GIST)"]
        VAL["Valhalla (Tiles spain.osm.pbf en :ro, sin elevación)"]

        WORKERS --> PG
        API --> PG
        API --> VAL
    end

    subgraph PUBLIC["Fuentes Públicas / Fallback Directo"]
        REE["apidatos.ree.es (PVPC)"]
        MITECO["Feed MITECO (+11.400 EESS)"]
        CNMC["Comparador CNMC"]
        ORS["OpenRouteService (ORS_API_KEY opcional)"]
    end

    UI -->|"HTTPS API"| API
    WORKERS --> REE
    WORKERS --> MITECO
    WORKERS --> CNMC
    UI -.->|"Fallback si cae VPS"| REE
    UI -.->|"Fallback si cae VPS"| MITECO
    UI -.->|"Fallback rutas (BYOK)"| ORS
```

---

## 2. Estructura del monorepo (`uv` workspace) y estrategia de empaquetado

Separar el *workspace* en tres paquetes evita que `uvx peseta` arrastre dependencias de servidor (`FastAPI`, `psycopg`) o librerías pesadas de ML (`Presidio`, `GLiNER`, `spaCy`).

```text
peseta-cli/
├── pyproject.toml                  # Configuración raíz del uv workspace + ruff/mypy/pytest
├── SCOPING.md
├── ARCHITECTURE.md
├── ROADMAP.md
├── packages/
│   ├── core/                       # Distribución: peseta-core (cero deps de red, servidor o ML)
│   │   ├── pyproject.toml
│   │   └── src/peseta_core/
│   │       ├── models/             # Contratos Pydantic v2 (Electricidad, Fuel, Seguros, MCP)
│   │       ├── fiscal/             # Tablas fiscales versionadas por fecha (IVA, IEE, bono social)
│   │       ├── electricity/        # Parser QR CNMC, calendario 2.0TD (calendar.py), Datadis, PVPC/libre, potencia
│   │       ├── fuel/               # Ranking por coste neto real, deep links Maps, filtros
│   │       ├── insurance/          # Cálculo de preaviso legal (art. 22) y comparador
│   │       ├── privacy/            # Redactor PII determinista (regex + checksum)
│   │       └── data/               # Catálogo CNMC curado (YAML/TOML) + fixtures --demo
│   ├── cli/                        # Distribución: peseta (cliente instalable vía uvx)
│   │   ├── pyproject.toml          # Dependencias ligeras + extra opcional [ai]
│   │   └── src/peseta_cli/
│   │       ├── cli.py              # Comandos Typer + salida --json
│   │       ├── tui/                # App Textual (resumen anual + pestañas por vertical)
│   │       ├── mcp/                # Servidor FastMCP (stdio) + peseta mcp config
│   │       ├── storage/            # Repositorio SQLite local y caché TTL
│   │       ├── clients/            # Cliente VPS + fallbacks (REE, MITECO, ORS)
│   │       └── ai/                 # Módulos activados solo con peseta[ai] (Fase 2)
│   └── server/                     # Distribución: peseta-server (solo VPS)
│       ├── pyproject.toml
│       └── src/peseta_server/
│           ├── api/                # Endpoints FastAPI read-only
│           ├── workers/            # Ingesta ESIOS, MITECO, CNMC (LKG) y geocoding
│           ├── routing/            # Orquestador PostGIS + Valhalla (doble pasada)
│           └── db/                 # Migraciones SQL / pool asyncpg
├── infra/
│   ├── docker-compose.yml          # PostgreSQL+PostGIS, Valhalla (:ro), API y workers
│   └── valhalla/
│       └── build_tiles.sh          # Script offline en máquina local (sin elevación)
├── tests/
│   ├── fixtures/
│   │   └── qr/                     # 6–8 variantes reales anonimizadas de QR CNMC
│   ├── unit/
│   └── integration/
└── evals/
    └── golden_dataset/             # Preparado para Fase 2 (facturas sin QR y pólizas PDF)
```

### Presupuesto de dependencias y decodificación local de QR

| Artefacto | Dependencias permitidas | Dependencias prohibidas | Tamaño / Arranque objetivo |
| :--- | :--- | :--- | :--- |
| **`peseta-core`** | `pydantic`, `pyyaml` (o `tomllib` stdlib) | Red (`httpx`), DB, `FastAPI`, ML | `< 5 MB`, import `< 50 ms` |
| **`peseta` (base `uvx`)** | `peseta-core`, `textual`, `typer`, `fastmcp`, `httpx`, `segno`, `sqlite3` (stdlib) | `fastapi`, `psycopg`, `torch`, `spacy`, `presidio`, `langfuse` | Arranque `--demo` `< 3 s` |
| **`peseta[ai]` (extra Fase 2)** | `presidio-analyzer` / `gliner` / `spacy`, `pypdfium2`, cliente LLM, `langfuse` | Servidores web / DB de servidor | Instalación bajo demanda |
| **`peseta-server` (VPS)** | `fastapi`, `uvicorn`, `asyncpg`/`psycopg`, `httpx`, `apscheduler` / CLI worker | ML / LLMs | Contenedor slim `< 300 MB` |

**Decisión de decodificación de QR CNMC desde imagen/PDF sin librerías de sistema:** para no romper la portabilidad de `uvx peseta` exigiendo `libzbar0` del sistema operativo, el flujo base acepta la **URL del QR directamente** (`--qr "https://comparador.cnmc.gob.es/..."` o `--qr-file`) y en el flujo de lectura desde PDF/imagen emplea *wheels* autocontenidos (`zxing-cpp` + `pypdfium2`) sin dependencias C externas, o bien delega al extra correspondiente manteniendo la instalación base libre de binarios nativos frágiles.

---

## 3. Persistencia y esquemas de datos

### 3.1 PostgreSQL + PostGIS (VPS)

Se descarta DuckDB en el servidor porque los *workers* programados (ESIOS cada hora/día, MITECO cada 30–60 min, CNMC diario) escriben de forma concurrente mientras FastAPI sirve consultas en paralelo; DuckDB impone bloqueo de escritor único y complica el acceso multiproceso. PostgreSQL + PostGIS ofrece MVCC real, índices espaciales `GIST` nativos y `ST_DWithin` / `ST_LineLocatePoint` directamente en SQL.

```sql
CREATE EXTENSION IF NOT EXISTS postgis;

-- 1. Histórico PVPC (ESIOS / REE)
CREATE TABLE pvpc_hourly (
    ts_utc          TIMESTAMPTZ NOT NULL,
    geo_id          SMALLINT NOT NULL,       -- 8741 Península, 8742 Canarias, 8743 Baleares, 8744 Ceuta, 8745 Melilla
    price_eur_kwh   NUMERIC(10, 6) NOT NULL,
    period          CHAR(2) NOT NULL CHECK (period IN ('P1', 'P2', 'P3')),
    PRIMARY KEY (ts_utc, geo_id)
);

-- 2. Catálogo CNMC con patrón Last-Known-Good (LKG)
CREATE TABLE cnmc_snapshots (
    snapshot_id     BIGSERIAL PRIMARY KEY,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status          TEXT NOT NULL CHECK (status IN ('valid', 'rejected')),
    offer_count     INTEGER NOT NULL DEFAULT 0,
    is_lkg          BOOLEAN NOT NULL DEFAULT FALSE,
    error_detail    TEXT
);
CREATE UNIQUE INDEX uq_cnmc_single_lkg ON cnmc_snapshots (is_lkg) WHERE is_lkg = TRUE;

CREATE TABLE cnmc_offers (
    snapshot_id     BIGINT NOT NULL REFERENCES cnmc_snapshots(snapshot_id) ON DELETE CASCADE,
    offer_id        TEXT NOT NULL,
    marketer        TEXT NOT NULL,
    tariff_name     TEXT NOT NULL,
    energy_p1       NUMERIC(10, 6) NOT NULL,
    energy_p2       NUMERIC(10, 6) NOT NULL,
    energy_p3       NUMERIC(10, 6) NOT NULL,
    power_p1_day    NUMERIC(10, 6) NOT NULL,
    power_p2_day    NUMERIC(10, 6) NOT NULL,
    conditions_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    valid_from      DATE,
    PRIMARY KEY (snapshot_id, offer_id)
);

-- 3. Gasolineras MITECO + histórico diario de precios
CREATE TABLE fuel_stations (
    station_id      TEXT PRIMARY KEY,        -- IDEESS oficial MITECO
    rotulo          TEXT NOT NULL,
    municipality    TEXT NOT NULL,
    province        TEXT NOT NULL,
    schedule        TEXT,
    geog            GEOGRAPHY(Point, 4326) NOT NULL,
    latest_prices   JSONB NOT NULL,          -- { "G95E5": 1.549, "GOA": 1.469, ... }
    updated_at      TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_fuel_stations_geog ON fuel_stations USING GIST (geog);

CREATE TABLE fuel_prices_history (
    station_id      TEXT NOT NULL REFERENCES fuel_stations(station_id),
    recorded_date   DATE NOT NULL,
    fuel_type       TEXT NOT NULL,
    price_eur_l     NUMERIC(6, 4) NOT NULL,
    PRIMARY KEY (station_id, recorded_date, fuel_type)
);

-- 4. Caché persistente de geocodificación (Photon / Nominatim)
CREATE TABLE geocode_cache (
    query_norm      TEXT PRIMARY KEY,
    lat             DOUBLE PRECISION NOT NULL,
    lon             DOUBLE PRECISION NOT NULL,
    display_name    TEXT NOT NULL,
    provider        TEXT NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL
);
```

### 3.2 SQLite local (Cliente)

Ubicado en `~/.local/share/peseta/peseta.db` (o `XDG_DATA_HOME`). Separa tablas privadas (cero sincronización externa) de cachés públicas con TTL:

- **Tablas privadas del usuario:**
  - `user_supplies` (`supply_id`, `cups_hash`, `postal_code`, `territory`, `contracted_p1_kw`, `contracted_p2_kw`, `current_marketer`, `created_at`).
  - `hourly_consumption` (`supply_id`, `ts_utc`, `kwh`, `period`, `source` `datadis_csv|qr_estimated`).
  - `maximeter_peaks` (`supply_id`, `ts_utc`, `peak_kw`, `period`).
  - `invoices_parsed` (`invoice_id`, `supply_id`, `ini_date`, `fin_date`, `total_eur`, `source_type` `qr_cnmc|pdf_ai`, `raw_payload_json`).
  - `policy_audits` *(Fase 2)* (`policy_id`, `line_of_business`, `insurer`, `annual_premium_eur`, `expiry_date`, `cancellation_deadline`, `audit_json`).
- **Tablas de caché pública (TTL explícito):**
  - `cache_pvpc` (TTL `24 h` para días pasados, `1 h` para día en curso), `cache_miteco` (TTL `60 min`), `cache_cnmc_lkg` (TTL `24 h`, fallback indefinido con `warning` si falla red/VPS).

---

## 4. Motor 1 — Electricidad 2.0TD (determinista al céntimo)

### 4.1 Entradas soportadas

1. **QR oficial de factura CNMC** (URL o extracción desde PDF/imagen): entrada prioritaria en Fase 1A sin LLM.
2. **CSV horario real de Datadis (`kWh`)**: serie horaria para simular exactamente PVPC hora a hora y ofertas indexadas/fijas.
3. **CSV de maxímetro de Datadis (`kW` cuartohorario)**: única fuente válida para recomendar bajada/subida exacta de potencia contratada.
4. **PDF de factura sin QR** *(Fase 2)*: vía `peseta[ai]` tras redacción PII.

### 4.2 Parser QR CNMC y estrategia de blindaje (`tests/fixtures/qr/`)

El parser de `peseta-core` normaliza parámetros heterogéneos de la URL oficial del comparador CNMC (`cups`, `cp`, `pP1`, `pP2`, `cfP1..cfP3`, `iniF`, `finF`, `imp`, `bs`, `al`, `tarifa`, `impE`, `autoconsumo`).

> **Importante:** el código QR oficial de la CNMC **no contiene los precios unitarios** de los contratos de mercado libre (solo consumos, potencias e importe total facturado). Por ello, en Fase 1A el cuadre exacto a **`0,00 €`** se valida contra:
> - **Facturas PVPC:** usando exclusivamente los precios horarios públicos oficiales de ESIOS/REE.
> - **Facturas de mercado libre:** acompañando cada QR en `tests/fixtures/qr/` con un fichero declarativo de la tarifa aplicada (p. ej. `01_standard_20td.qr.txt` + `01_standard_20td.tariff.toml`).

Como las comercializadoras introducen inconsistencias reales en la codificación de parámetros, desde Fase 1A se mantiene `tests/fixtures/qr/` con **6–8 fixtures reales anonimizados** emparejados que cubren explícitamente:

| Fixture en `tests/fixtures/qr/` | Modalidad / Variante blindada | Comportamiento exigido en `peseta-core` |
| :--- | :--- | :--- |
| `01_standard_20td.*` | Mercado libre estándar (`.qr.txt` + `.tariff.toml`) con punto decimal | Cuadre a `0,00 €` con el importe `imp` usando la tarifa declarada |
| `02_pvpc_comma_decimals.*` | Factura PVPC (`.qr.txt` + serie PVPC) con comas decimales (`123,45`) y URL-encoding mixto | Normalización estricta a `Decimal` sin `float` y cuadre a `0,00 €` |
| `03_empty_optional_fields.*` | Mercado libre con campos opcionales vacíos (`bs=`, `al=`, excedentes ausentes) | Parseo seguro con defaults explícitos y `warnings` |
| `04_bono_social_active.*` | PVPC con financiación de bono social + descuento aplicable | Cálculo de tramo regulado diario de bono social a `0,00 €` |
| `05_tax_bracket_transition.*` | Mercado libre que cruza cambio de IVA (10% → 21%) o IEE (`.tariff.toml`) | Prorrateo exacto por subperiodos diarios según fecha |
| `06_leap_year_cross.*` | PVPC entre diciembre y enero cruzando año bisiesto (366 días) | Denominador `365` / `366` exacto por día natural |
| `07_igic_ipsi_territory.*` | Código postal de Canarias (`35`/`38`) o Ceuta/Melilla (`51`/`52`) | Aplicación de régimen fiscal especial / aviso explícito |
| `08_non_20td_rejection.qr.txt` | Tarifa `3.0TD` o parámetro corrupto/incompleto | Error tipado legible (`UnsupportedTariffError`), sin crasheo |

### 4.3 Calendario 2.0TD, días DST (Datadis) y troceado de `apidatos.ree.es`

- **Calendario de festivos 2.0TD (`electricity/calendar.py`):** aplica la Circular 3/2020 de la CNMC en zona horaria `Europe/Madrid`, asignando periodo **P3 durante las 24 horas** a sábados, domingos y **festivos nacionales no sustituibles de España** (1 de enero, 6 de enero, Viernes Santo, 1 de mayo, 15 de agosto, 12 de octubre, 1 de noviembre, 6 de diciembre, 8 de diciembre y 25 de diciembre), además de los tramos P1/P2/P3 en días laborables.
- **Días DST (23h / 25h) en CSV de Datadis:** el importador convierte cada marca horaria local a `ts_utc` mediante `zoneinfo.ZoneInfo("Europe/Madrid")` con manejo determinista de `fold=0`/`fold=1` en el cambio de hora de otoño (25h, conservando ambas horas de las 02:00) y validando las 23h del cambio de primavera sin duplicar ni perder registros.
- **Troceado mensual automático en `apidatos.ree.es`:** para evitar los errores de rango temporal de la API pública de REE al pedir series históricas largas (p. ej. 12 meses), el cliente divide automáticamente el intervalo en ventanas mensuales (`≤ 1 mes` por petición HTTP), deduplicando bordes antes de cachear en SQLite o persistir en PostGIS.

### 4.4 Reglas fiscales versionadas por fecha y orden de cálculo

Toda aritmética usa `decimal.Decimal` con `ROUND_HALF_UP` al céntimo solo en las líneas/totales donde marca la normativa de facturación. Las reglas fiscales se versionan en `peseta_core/fiscal/rules.py`:

```python
from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel


class FiscalRuleSet(BaseModel):
    valid_from: date
    valid_to: date | None
    territory: Literal["PENINSULA_BALEARES", "CANARIAS", "CEUTA", "MELILLA"]
    iee_rate: Decimal  # Ej. 0.0511269632 (5,11269632%)
    iee_min_eur_mwh: Decimal  # Mínimo legal por MWh si aplica
    vat_rate: Decimal  # Ej. 0.21, 0.10 o 0.05 según fecha/umbral OMIE
    vat_max_power_kw: Decimal | None  # Tope potencia <= 10 kW en tramos reducidos
    vat_omie_threshold_eur_mwh: Decimal | None
    bono_social_eur_day: Decimal  # Financiación diaria del bono social
    pvpc_margin_eur_kw_year: Decimal  # Margen comercialización regulado PVPC
    meter_rental_eur_day: Decimal  # Alquiler equipo medida si no viene explícito
```

**Orden determinista de cálculo por periodo / subperiodo fiscal:**
1. Término fijo de potencia (`P1` + `P2`, por días del subperiodo sobre `365` o `366` días reales del año).
2. Término variable de energía (`P1`, `P2`, `P3`; en PVPC, cruce horario exacto `kwh_h × pvpc_h` en hora peninsular/local).
3. Financiación del bono social (`días × bono_social_eur_day`) y margen regulado en PVPC.
4. **Impuesto Eléctrico (IEE):** `max((término_potencia + término_energía + bono_social) × iee_rate, consumo_mwh × iee_min_eur_mwh)`.
5. Alquiler de equipo de medida (`días × meter_rental_eur_day`, no sujeto a IEE, sí sujeto a IVA/IGIC/IPSI).
6. **Base imponible IVA / IGIC / IPSI:** suma de `(1 + 2 + 3 + 4 + 5)` multiplicada por el tipo vigente del subperiodo.

### 4.5 Potencia óptima contratada y catálogo CNMC

- **Potencia óptima exacta:** solo se emite recomendación firme en múltiplos de `0,1 kW` cuando existe CSV de **maxímetro** de Datadis (calculando el percentil/máximo real por periodo P1/P2 y margen de seguridad configurable). Si solo existe CSV horario (`kWh/h`) o QR, el simulador marca el ajuste de potencia como **`orientativo`** e incluye un `warning` explícito advirtiendo del riesgo de disparo del ICP ante picos cuartohorarios ocultos.
- **Catálogo CNMC (Fase 1A → Fase 1B):**
  - *Fase 1A:* catálogo curado y versionado en `peseta_core/data/cnmc_curated.toml` para validar el simulador sin bloqueos externos.
  - *Fase 1B:* worker de ingesta CNMC validado estrictamente con Pydantic. Antes de activar un nuevo snapshot (`is_lkg = TRUE`), debe superar *sanity checks* (`offer_count >= umbral_mínimo`, precios positivos dentro de rangos plausibles). Si falla la descarga o validación, el snapshot se guarda como `rejected` y se conserva intacto el último **Last-Known-Good (LKG)**.

---

## 5. Motor 2 — Carburantes en ruta (geoespacial + Valhalla)

### 5.1 Compilación offline de tiles de Valhalla (VPS 10 GB RAM protegido)

Para evitar picos de memoria (`8–14 GB`) y riesgo de OOM en el VPS durante la construcción del grafo viario:
1. **Compilación offline local:** en la máquina de desarrollo se descarga `spain-latest.osm.pbf` (~1,2 GB) y se ejecuta `infra/valhalla/build_tiles.sh` con **elevación/terreno desactivados** (`use_elevation=false`, sin tiles DEM/SRTM).
2. **Despliegue inmutable:** los tiles resultantes (~4–5 GB) se sincronizan al servidor y se montan en el contenedor de Valhalla en **modo solo lectura (`:ro`)**.
3. **Huella en VPS:** en ejecución, Valhalla consume únicamente **~0,5–1,5 GB de RAM** gracias a su arquitectura de tiles bajo demanda. El refresco mensual/trimestral se realiza compilando un nuevo directorio de tiles fuera del VPS y ejecutando un *swap* atómico de carpeta con reinicio controlado.

### 5.2 Entradas de ruta y geocodificación

- **Entrada primaria (estructurada y fiable):** `--from`, `--to` y `--via` (opcionales), geocodificados mediante Photon/Nominatim con caché persistente en `geocode_cache` (PostGIS).
- **Entrada secundaria (*best-effort*):** `--url` de Google Maps o Apple Maps. Se resuelve la redirección HTTP sin navegador ni *scraping* frágil de HTML/JS, extrayendo coordenadas o direcciones de la *query* / *path*. Si la URL redirige a una pantalla de consentimiento (`consent.google.com`) o carece de origen (ej. "Mi ubicación" en Apple Maps), se devuelve un error accionable sugiriendo usar `--from` y `--to`.

### 5.3 Pipeline de Doble Pasada Real en autovía

En autovías con calzadas separadas, una gasolinera a `80 m` en línea recta puede estar en el carril contrario y obligar a un cambio de sentido de `12 km`. El sistema resuelve esto mediante una **doble pasada real**:

```mermaid
sequenceDiagram
    participant CLI as CLI / API
    participant VAL as Valhalla
    participant PG as PostGIS

    CLI->>VAL: 1. POST /route (Origen a Destino, costing auto)
    VAL-->>CLI: LineString base + base_distance_km + base_duration_min
    CLI->>PG: 2. ST_DWithin(corredor) + ST_LineLocatePoint(geom, geog::geometry) + ST_Azimuth
    PG-->>CLI: Hasta 25-30 candidatas filtradas por combustible y autonomia
    CLI->>VAL: 3. Pasada 1 - POST /sources_to_targets (matriz rapida)
    VAL-->>CLI: Descarta accesos caros y selecciona Top 5 preliminar
    loop 5 llamadas reales a /route (Top 5)
        CLI->>VAL: 4. Pasada 2 - Origen → EESS (type: break) → Destino
        VAL-->>CLI: extra_km y extra_min reales (penaliza sentido contrario)
    end
    CLI-->>CLI: 5. Ordena por net_cost_eur + genera deep link Maps + QR segno
```

1. **Ruta base:** `/route` (`costing: "auto"`) obtiene `LineString`, `base_distance_km` y `base_duration_min`.
2. **Corredor espacial + progreso en ruta:** PostGIS filtra con `ST_DWithin` sobre `GEOGRAPHY` (por defecto `3–5 km`), calcula el progreso `ST_LineLocatePoint(route.geom, station.geog::geometry)` (`0..1`, usando el *cast* explícito `::geometry` porque `fuel_stations.geog` es `GEOGRAPHY(Point, 4326)` y `ST_LineLocatePoint` requiere `GEOMETRY`, respetando además la autonomía restante opcional) y estima el rumbo orientativo del tramo con `ST_Azimuth`, devolviendo hasta 25–30 candidatas con el combustible pedido y precio no nulo.
3. **Pasada 1 (`/sources_to_targets`):** matriz rápida 1-a-N / N-a-1 para descartar estaciones mal conectadas y quedarse con el **Top 5** preliminar.
4. **Pasada 2 (5× `/route` reales):** para cada una de las 5 candidatas se pide a Valhalla la ruta completa `Origen → Gasolinera (type: "break") → Destino`. Usar `type: "break"` (parada real) permite entrar y salir de áreas de servicio y **evita fijar un `heading` rígido sobre la coordenada del surtidor**, que fallaría si el vial de acceso interno es perpendicular a la autovía; el grafo viario dirigido de Valhalla ya penaliza de forma natural las estaciones del sentido contrario al obligar al cambio de sentido para retomar el destino.
5. **Fórmula de coste neto real:**
   - `detour_fuel_l = (extra_km / 100) * consumption_l_100km`
   - `net_cost_eur = (liters_to_refuel + detour_fuel_l) * station_price_eur_l + (extra_min / 60) * time_value_eur_h` *(con `time_value_eur_h = 0` por defecto, declarado en `assumptions`)*.
   - `estimated_savings_eur`: diferencia frente al coste de repostar los mismos `liters_to_refuel` al precio medio del corredor.
6. **Salida accionable:** tabla ordenada por `net_cost_eur`, enlace *deep link* de Google Maps con la gasolinera inyectada como parada (+ enlace de Apple Maps con aviso sobre su limitación web de múltiples paradas) y código QR en terminal (`segno`).

---

## 6. Motor 3 — Seguros PDF, Privacidad PII y Evals (Fase 2)

### 6.1 Pipeline de redacción local de PII (`peseta-core` vs `peseta[ai]`)

La protección de datos se divide en dos capas para mantener `uvx peseta` instantáneo y garantizar **cero fugas de PII** (*fail-closed*):

1. **Capa Base determinista en `peseta-core` (siempre activa, cero dependencias ML):**
   - **DNI / NIE:** regex + verificación matemática de letra (módulo 23).
   - **CIF:** regex + validación de dígito de control.
   - **IBAN:** regex ES/SEPA + validación ISO 7064 (módulo 97).
   - **CUPS:** regex (`ES` + 16 dígitos + 2 letras + opcional `2F`/`1P`) + validación de letras de control (módulo 529).
   - **Matrículas españolas** (formato actual `0000 BBB` y provincial), **teléfonos** y **correos electrónicos**.
   - Sustitución por *placeholders* deterministas (`[DNI_1]`, `[IBAN_1]`, `[CUPS_1]`) y verificación posterior *fail-closed*: si queda algún patrón con *checksum* válido sin redactar, se bloquea cualquier envío a LLM externo.
2. **Capa NER local en `peseta[ai]` (extra opcional Fase 2):**
   - `Presidio` / `GLiNER` / `spaCy` en local para redactar nombres propios, apellidos y direcciones postales libres antes de llamar a BYOK (o usar Ollama 100% local).

### 6.2 Extracción estructurada y *grounding* de pólizas

- Se separan las *Condiciones Particulares* (primas, vencimiento, capitales, franquicias) de las *Condiciones Generales* (exclusiones en letra pequeña).
- Cada campo financiero o exclusión en el modelo Pydantic (`PolicyAuditResult`, `CoverageItem`, `ExclusionClause`) exige `source_quote: str` y `page_number: int`.
- La **fecha límite legal de preaviso de baja** se calcula de forma 100% determinista en `peseta-core`: 1 mes natural antes de la fecha de vencimiento (art. 22 de la Ley 50/1980 de Contrato de Seguro), ajustando fin de mes (ej. vencimiento `31/03` → límite `28/02` o `29/02`).

### 6.3 Golden Dataset, `pytest -m evals` y Langfuse

- **Golden Dataset (`evals/golden_dataset/`):** documentos sintéticos/anonimizados (pólizas de Coche, Hogar y Salud + facturas eléctricas PDF sin QR) con *ground truth* en JSON.
- **4 métricas duras en `pytest -m evals`:**
  1. **Exactitud numérica (`0,00 €`):** primas, franquicias y capitales exactos frente al *ground truth*.
  2. **Exactitud de fechas (`100%`):** vencimiento y preaviso legal exactos al día.
  3. **Grounding verificable (`100%`):** `source_quote` debe existir literalmente (normalizando espacios) dentro de la `page_number` declarada del PDF.
  4. **Cero fugas de PII (`0`):** ningún valor PII sembrado en el documento puede aparecer en el *payload* saliente al LLM ni en la salida final.
- **CI vs Evals:** GitHub Actions ejecuta en cada PR `pytest -m "not evals"` (`0 €`, determinista). La suite `pytest -m evals` se ejecuta bajo demanda o en *workflow* nocturno registrando trazas, costes y *scores* en **Langfuse**.

---

## 7. Contratos de API (VPS FastAPI) y Contrato MCP (`stdio`)

### 7.1 Endpoints FastAPI (VPS)

| Método y Ruta | Propósito | Respuesta / Notas |
| :--- | :--- | :--- |
| `GET /v1/health` | Estado de API, PostGIS, Valhalla y frescura de workers | `200 OK` con `last_pvpc_at`, `last_miteco_at`, `cnmc_lkg_at` |
| `GET /v1/pvpc` | Serie horaria PVPC por `geo_id` y rango de fechas | Lista ordenada `{ts_utc, price_eur_kwh, period}` |
| `GET /v1/tariffs/cnmc` | Snapshot activo **LKG** de ofertas 2.0TD | `snapshot_id`, `fetched_at`, `is_lkg`, `offers[]` |
| `POST /v1/fuel/optimize-route` | Pipeline completo de doble pasada en autovía | Ranking Top 5 con `net_cost_eur`, `extra_km`, `extra_min`, deep link |
| `GET /v1/geocode` | Geocodificación con `geocode_cache` en PostGIS | `{lat, lon, display_name, cached}` |

### 7.2 Contrato MCP (`stdio`) y `peseta mcp config`

El servidor MCP corre localmente en transporte `stdio` (`FastMCP`) y toda *tool* devuelve un *envelope* homogéneo que fuerza transparencia y previene fugas hacia agentes externos:

```python
from datetime import datetime
from typing import Generic, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class McpResponseMeta(BaseModel):
    data_freshness: datetime | None
    source: str
    degraded_mode: bool = False
    taxes_included: bool = True
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class McpToolResponse(BaseModel, Generic[T]):
    data: T
    meta: McpResponseMeta
```

- **Política estricta cero-PII en MCP:** las respuestas de herramientas MCP tienen **prohibido** devolver DNI/NIE, IBAN, CUPS completo, matrículas o direcciones privadas del SQLite local (si se referencia un suministro, se usa un alias interno o sufijo enmascarado).
- **Tools iniciales (Fase 1B + Fase 2):**
  - `simulate_electricity_20td` (parámetros agregados o ID de perfil local anonimizado → ahorro anual, mejor oferta y potencia).
  - `optimize_fuel_route` (origen, destino, combustible, consumo, litros → parada óptima, ahorro, deep link).
  - `audit_insurance_policies` *(Fase 2)* (comparativa ya redactada, exclusiones con cita y fecha límite legal).
- **Instalador seguro (`peseta mcp config`):** detecta rutas estándar de Claude Desktop, Cursor, VS Code y OpenCode, realiza *merge* seguro sobre `mcpServers` sin borrar otros servidores, exige `--dry-run` para previsualizar y crea siempre copia `.bak` antes de escribir.

---

## 8. Resiliencia, degradación elegante y modo `--demo`

### 8.1 Matriz de degradación cuando el VPS no responde

| Vertical / Dato | Camino normal (VPS activo) | Fallback 1 (Local TTL) | Fallback 2 (Sin VPS) | Señalización obligatoria |
| :--- | :--- | :--- | :--- | :--- |
| **PVPC horario** | `GET /v1/pvpc` | `cache_pvpc` en SQLite | `apidatos.ree.es` directo | `degraded_mode=true` si no hay datos frescos |
| **Catálogo CNMC** | `GET /v1/tariffs/cnmc` (LKG) | `cache_cnmc_lkg` en SQLite | `cnmc_curated.toml` embebido en `peseta-core` | `warnings` con fecha del catálogo usado |
| **Gasolineras MITECO** | PostGIS `fuel_stations` | `cache_miteco` en SQLite (`<60 min`) | Descarga directa JSON oficial MITECO | Aviso de latencia / frescura |
| **Rutas y desvíos** | Valhalla `:ro` + doble pasada | N/A | `ORS_API_KEY` (BYOK) o error accionable si no hay clave | `assumptions` indicando motor usado |

### 8.2 Diseño del modo `--demo`

`peseta --demo` (y `peseta electricity simulate --demo`) opera **100% offline** en menos de 3 segundos sin tocar la base real del usuario ni el VPS:
- Carga una SQLite temporal en memoria o *sandbox* efímero con un perfil ficticio realista (consumo horario 2.0TD de 12 meses + maxímetro con picos reales + factura QR de ejemplo + ruta Madrid → Valencia con 5 gasolineras candidatas en autovía).
- Permite recorrer la TUI completa, probar `--json` y evaluar el formato de salida de las herramientas MCP desde el primer minuto tras ejecutar `uvx peseta --demo`.
