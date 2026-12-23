# Reporte Ejecutivo Nocturno — Expansión `v0.5.0` (100% Local-First)

- **Rama de trabajo:** `feat/v0.5.0-overnight` (creada desde `main` en `ce68e07`)
- **Versión de paquete:** `0.4.0` (mantenida sin bump para revisión previa)
- **Fecha de verificación:** `2026-12-23`
- **Arquitectura:** 100% local-first (`0` servidor propio, `0` contenedores Docker, `0` servicios de host tocados)
- **Aislamiento Git:** `main` y `origin/main` intactos en `ce68e07`, `0` pushes, `0` tags nuevos, `0` PRs, `0` publicación en PyPI

## 1. Nota de Coordinación y Política de Modelos

Al inicio se detectó que el wrapper nativo `/teamwork` ignoraba `Model: Gemini Neon (High)` y arrancaba su lead y orquestador en `gemini-4-hydrogen-tiered-high`. Se detuvo inmediatamente sin dejar cambios en el repositorio y **`Orchestrator (Neon)`** asumió la coordinación directa de principio a fin, cumpliendo estrictamente la regla de **cero Hydrogen**:

| Rol | Modelo ejecutado | Entorno |
| :--- | :--- | :--- |
| Coordinador / Integración (Frente D) | `Orchestrator (Neon)` | Rama principal `feat/v0.5.0-overnight` |
| Frente A — EV Routing + REVE + CPO Catalog | `gemini-4-neon` (`high`) | Worktree aislado (`t3/ev-routing-reve-cpo-catalog`) |
| Frente B — Telco OMVs/Streaming + 14 Aseguradoras + DGSFP | `gemini-helium` (`high`) | Worktree aislado (`t3/telco-streaming-insurers-claims`) |
| Frente C — REE Islas + CNMC Scope + Solar + `informe` Real | `gemini-helium` (`high`) | Worktree aislado (`t3/energy-territories-solar-report`) |
| Agente Ciego QA — Ronda 1 y Ronda 2 | `gemini-helium` (`high`) | Black-box estricto (`TMP_HOME` aislado, 0 acceso a código) |

---

## 2. Semáforo por Frente

| Frente | Estado | Resumen de lo entregado | Notas / Pendientes |
| :--- | :---: | :--- | :--- |
| **Frente A — `peseta ruta --ev`** | **VERDE** | Sondeo real de MITECO REVE (`reve_live` primario), fallback Overpass (`overpass_live`), catálogo curado de 8 CPOs + genérico (`ev_cpo_catalog.json`), motor puro `peseta_core.ev` (curva 10–80%, 0 paradas / 1 parada / ruta imposible con aviso claro), `--verificar-desvio`, comparativa EV vs combustión, flags CLI + `perfil` EV + tool MCP `optimize_ev_route` | `peseta_core.ev` al `96%` de cobertura unitaria inicial. Suelo `>= 0.20 EUR/kWh` para evitar tarifas DC anómalas y saneado de nombres de serie crudos añadidos tras Ronda 1 QA. |
| **Frente B — `peseta telco` & `seguros`** | **VERDE** | `telco_catalog_curated.json` ampliado a 106 ofertas / 17 operadores con `verified_at` (añadidos Adamo, Avatel, Silbö, Suop, Hits y Lemmon), catálogo `streaming_catalog_curated.json` + soporte DP (`--streaming`), directorio `insurers_spain.json` (14 aseguradoras + DGSFP), `--ramo vida`, `--tipo oposicion-subida` (art. 22.3 LCS) y `--tipo reclamacion-dgsfp` (Orden ECO/734/2004), allowlist exacta de correos SAC corporativos en `redactor.py`, MCP y `help_catalog.py` | **Silbö** registrada como referencia histórica con aviso explícito por autorización de desconexión mayorista CNMC. **13/14** aseguradoras no publican email exclusivo de bajas (marcadas `[CANAL_NO_VERIFICADO]`); **Verti** tampoco publica email SAC abierto. No se inventó paquete fijo miMovistar Netflix+DAZN por requerir configuración modular. |
| **Frente C — `luz`/`gas` & `informe` real** | **VERDE** | Soporte completo de los 5 `geo_id` oficiales de REE (`8741`–`8745`, incluido `--territorio baleares` sin CP `07*`), filtro territorial automático CNMC (`--incluir-locales`), compensación simplificada solar `--excedentes-kwh` con tope estricto RD 244/2019 (`energy_eur >= 0.00`), tabla `recent_analyses` alimentada desde las 5 verticales y `peseta informe` / `informe --json` real (completo o parcial, `exit 2` en BD vacía), tool MCP `generate_executive_report` | Bug real detectado y corregido en integración: el suelo `0.00` de excedentes solares solo se aplica cuando `sub_surplus_comp > 0` (preserva horas PVPC con precio negativo). Observación menor no bloqueante: mensaje `stderr` de `peseta informe` vacío repite la frase guía. |
| **Frente D — Fundación SQLite v7, TUI, Esquemas** | **VERDE** | Migración idempotente SQLite `v6 -> v7` (`cache_ev_chargers`, `recent_analyses`, 4 columnas EV en `user_profile`), extensión de `UserProfile` y `services/profile.py`, compactación de polilíneas (`<= 250` vértices), cargadores de corredor (`<= 150` + distancia punto-a-segmento) y catálogos (`exclude_defaults/none`), pestaña `6 · Perfil` TUI con 4 campos EV + tests Textual Pilot (`100x30` y `120x36`), 12 JSON Schemas (`0` drift, incluido `ev_route.schema.json`) y 7 SVG regenerados sin PII | `pyproject.toml` y `uv.lock` sin ningún cambio (`0` dependencias nuevas). `peseta.db` verificado en `749,568 B` (`732.00 KiB`, muy por debajo de `1 MB`). |
| **Agente Ciego QA (Rondas 1 y 2)** | **VERDE** | Batería black-box de 19 escenarios reales españoles en Ronda 1 (`0 P0`, `5 P1`, `7 P2`) + correcciones con 7 tests de regresión + Ronda 2 completa de re-verificación y humo de las 5 verticales + MCP `stdio` | **`0 P0 / 0 P1 / 0 P2` abiertos** tras Ronda 2. Todos los `TMP_HOME` eliminados. |

---

## 3. Fuentes Reales Verificadas (`2026-12-23`)

User-Agent utilizado en todos los sondeos: `peseta-cli/0.4.0 (+https://github.com/FabioBuron/peseta-cli)`.

### 3.1. MITECO REVE (`mapareve.es`) y Catálogo CPO España (`ev_cpo_catalog.json`)

Sondeo directo respetuoso sobre `https://mapareve.es` (`-> https://www.mapareve.es/`): SPA tras CloudFront + Imperva, **sin autenticación ni CAPTCHA ni bloqueo al User-Agent propio**.

| URL | Método | HTTP | `Content-Type` | Observaciones |
| :--- | :--- | ---: | :--- | :--- |
| `https://www.mapareve.es/api/public/v1/cpos?per_page=500` | GET | 200 | `application/json` | 157 CPOs oficiales (`OCPI` o `RIPREE`). |
| `https://www.mapareve.es/api/public/v1/connector_types` | GET | 200 | `application/json` | Estándares OCPI (`IEC_62196_T2_COMBO` = CCS2). |
| `https://www.mapareve.es/api/public/v1/markers` | POST | 200 / 400 | `application/json` | Clústeres por `zoom`; rechaza `bbox` grande a zoom alto. |
| `https://www.mapareve.es/api/public/v1/locations?page=1&per_page=25` | POST | 200 | `application/json` | **Endpoint primario integrado (`reve_live`).** Acepta `bbox`, `power_min=50` y `connector_types=["IEC_62196_T2_COMBO"]`. Límite `per_page <= 25`. |
| `https://www.mapareve.es/api/public/v1/locations/{id}` | GET | 200 | `application/json` | Detalle completo del emplazamiento y tarifas OCPI. |

- **Decisión de arquitectura:** `reve_live` primario (máx. 6 cajas de corredor, máx. 2 páginas/caja, timeout 12 s) con caché SQLite `cache_ev_chargers` (TTL 24 h, máx. 20 corredores, máx. 150 cargadores/corredor filtrados por distancia punto-a-segmento); fallback automático a **OpenStreetMap/Overpass** (`overpass_live`, tarifas `cpo_curated`) y caché stale offline.
- **Tarifas públicas DC verificadas (`price_source: "cpo_curated"`, IVA incl., sin suscripción):**

| CPO (`owner.name`) | Emplaz. `>=50 kW` CCS2 | `50–100 kW` (EUR/kWh) | `>=150 kW` (EUR/kWh) | Notas |
| :--- | ---: | ---: | ---: | :--- |
| Tesla Spain SLU | 107 | `0.53` | `0.53` | Supercharger abierto a no-Tesla (`0.28` valle / `0.61` punta en tramos OCPI). |
| Zunder | 257 | `0.45` | `0.70` | Precio dinámico por estación/franja. |
| IONITY GmbH | 45 | `0.66` | `0.66` | Pago directo sin suscripción (350 kW). |
| Iberdrola / Iberdrola \| bp pulse | 866 / 488 | `0.54` | `0.60` | Red pública sin plan mensual. |
| Endesa X Way | 967 | `0.45` | `0.57` | Diurno (`0.38` / `0.48` nocturno en OCPI). |
| Wenea | 102 | `0.49` | `0.59` | Pago por uso sin suscripción Everyday. |
| Repsol Waylet | 1,215 | `0.48` | `0.56` | Waylet pago por uso sin tarifa plana. |
| EDP | 113 | `0.51` | `0.53` | Pago por uso público (60–200 kW). |
| `generic_es` (fallback) | — | `0.50` | `0.60` | Referencia genérica para operadores menores sin dato live. |

### 3.2. Telecomunicaciones (OMVs) y Streaming/TV

- **6 nuevos operadores añadidos a `telco_catalog_curated.json` (106 ofertas / 17 operadores con `verified_at: 2026-12-23`):**

| Operador | `fiber_network` | `mobile_network` | Estado / Notas | Fuentes |
| :--- | :--- | :--- | :--- | :--- |
| **Adamo** | `adamo` (FTTH propia rural) | `masorange` (5G) | Perm. 12m fibra, 0m solo móvil | `adamo.es`, Roams, RedesTelecom, Selectra |
| **Avatel** | `avatel` (FTTH propia) | `masorange` (5G) | Promo Prime 12m; IPC +3,1% feb 2026; sin solo móvil | `avatel.es`, Europa Press, Comparaiso, BandaAncha |
| **Silbö** | `masorange` (mayorista) | `masorange` | **Referencia histórica**: aviso por autorización de desconexión CNMC | Selectra, Xataka Móvil, BandaAncha, Economía Digital |
| **Suop** | `orange` | `orange` (5G) | Convergentes con 2 líneas gratis, sin fijo, perm. 3m fibra | `suop.es`, Roams, ADSLZone |
| **Hits** | `masorange` | `masorange` (5G) | Grupo MasOrange; fibra con fijo y perm. 12m | `hitsmobile.es`, Kelisto, Xataka Móvil |
| **Lemmon** | `orange` | `orange` (5G) | Fibra 600 (`19,90 €`), móvil 100 GB (`5,00 €`), conv. 1 Gbps + 200 GB (`28,90 €`) | `lemmon.es`, SinComisiones, Comparaiso, BandaAncha |

- **Streaming/TV (`streaming_catalog_curated.json`, precios públicos base dic 2026 IVA incl.):** `netflix` (`8,99 €` con anuncios), `dazn` (`29,99 €` Fútbol/Motor), `prime` (`4,99 €`/mes), `max` (`6,99 €` con anuncios), `disney` (`6,99 €` con anuncios), `movistar_plus` (`9,99 €`/mes). Paquetes convergentes con streaming incluidos verificados para **Pepephone** (`60 €/68 €`), **Orange** (`73 €/93 €`) y **Vodafone** (`68 €`).

### 3.3. Directorio de 14 Aseguradoras (`insurers_spain.json`) y DGSFP

Sin teléfonos ni CIFs almacenados. Los correos corporativos SAC verificados se admiten en `packages/core/src/peseta_core/privacy/redactor.py` únicamente por **coincidencia literal exacta en minúsculas** cargada de forma perezosa desde `insurers_spain.json`; cualquier email personal u ofuscado continúa disparando `PiiLeakError`.

| Aseguradora | Razón social | Correo SAC | Correo Bajas | Dirección postal SAC |
| :--- | :--- | :--- | :--- | :--- |
| Mapfre | MAPFRE ESPAÑA, COMPAÑÍA DE SEGUROS Y REASEGUROS, S.A. | `reclamaciones@mapfre.com` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos 281, 28220 Majadahonda (Madrid) |
| Mutua Madrileña | Mutua Madrileña Automovilista, Sociedad de Seguros a Prima Fija | `reclamaciones@mutua.es` | `[CANAL_NO_VERIFICADO]` | Paseo de la Castellana, 33, 28046 Madrid |
| Línea Directa | Línea Directa Aseguradora, S.A., Compañía de Seguros y Reaseguros | `reclamaciones@lineadirecta.es` | `[CANAL_NO_VERIFICADO]` | Isaac Newton, n.º 7, 28760 Tres Cantos (Madrid) |
| AXA | AXA Seguros Generales, S.A. de Seguros y Reaseguros | `centro.reclamaciones@axa.es` | `[CANAL_NO_VERIFICADO]` | Calle Emilio Vargas, 6, 28043 Madrid |
| Allianz | Allianz, Compañía de Seguros y Reaseguros, S.A. | `ddc@allianz.es` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos n.º 38, 08080 Barcelona |
| Verti | Verti Aseguradora, Compañía de Seguros y Reaseguros, S.A. | `[CANAL_NO_VERIFICADO]` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos 61202, 28080 Madrid |
| Pelayo | Pelayo, Mutua de Seguros y Reaseguros a Prima Fija | `garantia@pelayo.com` | `[CANAL_NO_VERIFICADO]` | Calle Santa Engracia 67-69, 28010 Madrid |
| Reale | Reale Seguros Generales, S.A. | `serviciodeatencionydefensa.clientes@reale.es` | `contactcenter.ret@reale.es` | C/ Príncipe de Vergara, 125, 28002 Madrid |
| Adeslas | SegurCaixa Adeslas, S.A. de Seguros y Reaseguros | `titsac@segurcaixaadeslas.es` | `[CANAL_NO_VERIFICADO]` | Torre de Cristal, P.º Castellana 259-C, 28046 Madrid |
| Sanitas | Sanitas, S.A. de Seguros | `reclamaciones@sanitas.es` | `[CANAL_NO_VERIFICADO]` | C/ Ribera del Loira, 52, 28042 Madrid |
| Caser | Caja de Seguros Reunidos, Compañía de Seguros y Reaseguros, S.A. (CASER) | `defensa-asegurado@caser.es` | `[CANAL_NO_VERIFICADO]` | Avda. de Burgos, 109, 28050 Madrid |
| Zurich | Zurich Insurance Europe AG, Sucursal en España | `defensacliente-es@zurich.com` | `[CANAL_NO_VERIFICADO]` | C/ Acanto, 22, 28045 Madrid |
| Generali | GENERALI España de Seguros y Reaseguros, S.A. | `reclamaciones.es@generali.com` | `[CANAL_NO_VERIFICADO]` | Plaza de Manuel Gómez-Moreno, 5, 28020 Madrid |
| Occident | Occident GCO, S.A.U. de Seguros y Reaseguros | `defensa.cliente@occident.com` | `[CANAL_NO_VERIFICADO]` | Avda. Alcalde Barnils, 63, 08174 Sant Cugat del Vallès (Barcelona) |

- **DGSFP:** Dirección General de Seguros y Fondos de Pensiones — Servicio de Reclamaciones, `Paseo de la Castellana, 44, 28046 Madrid`, Sede Electrónica `https://www.sededgsfp.gob.es`, portal `https://dgsfp.mineco.gob.es` (reclamación previa SAC obligatoria conforme a Orden ECO/734/2004).

### 3.4. REE `apidatos.ree.es` (5 `geo_id`) y CNMC `APIPublica`

- **REE (`precios-mercados-tiempo-real`, ventana `2026-04-01`, `time_trunc=hour`):** los 5 pares canónicos devolvieron **HTTP 200** con **24 puntos horarios PVPC (`1001`)**: `8741/peninsular` (`2990.94 €/MWh`), `8742/canarias` (`2990.94 €/MWh`), `8743/baleares` (`2990.94 €/MWh`), `8744/ceuta` (`2991.07 €/MWh`) y `8745/melilla` (`2991.07 €/MWh`), con diferencias horarias reales en Ceuta/Melilla (`10:00`, `14:00`, `18:00`, `22:00`).
- **CNMC (`?fecha=23/12/2026`):** sin `?fecha=` devuelve HTTP 500; con `?fecha=23/12/2026`, `ofertas` devolvió HTTP 200 (`1,538,961 B`, `380` ofertas) y `parametros` devolvió HTTP 200 (`21,356 B`, claves `TUR1f/g`..`TUR3f/g`). Único campo geográfico: `territorio` con **12 patrones de máscara de CP** (`*****` 58, península+baleares+canarias 128, solo península 119, península+baleares 59, solo Baleares `07***` 5, solo Canarias `35***,38***` 1, solo Cataluña 2, CP locales específicos, etc.). **13 ofertas** mencionan autoconsumo/excedentes en `descripcion` (`0.03–0.06 €/kWh`, o incompatibilidad explícita → `0`). Referencia conservadora usada cuando no se publica precio de excedentes: `0.05 €/kWh` con tope legal RD 244/2019.

---

## 4. Auditoría Ciega Black-Box (Rondas 1 y 2)

Ejecutada estrictamente sin lectura ni acceso a `packages/`, `tests/`, `docs/` ni `scripts/`, usando solo `--help`, `describe --json`, CLI real y MCP `stdio` en directorios `TMP_HOME` aislados sin variables de entorno de backend.

### 4.1. Ronda 1 (`19/19` escenarios — `0 P0`, `5 P1`, `7 P2`)

No se detectó ningún `P0` (0 tracebacks, 0 fugas de PII personal, fiscalidad IGIC/IVA exacta, tope RD 244/2019 exacto y cálculo legal art. 22.3 LCS exacto). Hallazgos corregidos en commit `1714771` con tests de regresión en `tests/unit/test_v050_qa_round1_regressions.py`:

| ID | Severidad | Hallazgo Ronda 1 | Corrección aplicada |
| :--- | :---: | :--- | :--- |
| P1 #1 | `P1` | `peseta.db` alcanzó `1,097,728 B` (`1,072 KiB > 1 MB`) tras las 5 verticales | Muestreo de polilíneas (`<= 250` vértices), filtro de proximidad punto-a-segmento (`<= 150` cargadores, tope `20` corredores), `exclude_none/defaults` en `cache_ev_chargers` y `cache_catalogs`. |
| P1 #2 | `P1` | `ruta --ev "Madrid" "Valencia"` geocodificó centroide provincial (`39.3342, -0.7973`, 39.2 km al oeste) | `_photon_geocode` ampliado a `limit=10` con scoring que prioriza núcleos urbanos (`city` > `town` > `village`...) y coincidencia de nombre bilingüe frente a polígonos `county`/`state`. |
| P1 #3 | `P1` | `peseta informe` parcial recomendó el flag inexistente `--actual` en `seguros` y `--movil` | Actualizado `_VERTICAL_NEXT_CMD` a `peseta seguros poliza.pdf --presupuesto oferta.pdf  # o: peseta seguros baja --vencimiento 2027-06-30` y `--moviles`. |
| P1 #4 | `P1` | Baseline por defecto de gas eligió outlier extremo (`BIROU GAS S.L.`, `250.46 €`/60d) | `compare_gas_tariffs` usa la **mediana de mercado libre** cuando existen `>= 3` ofertas y no se aporta `--importe-actual` ni tarifa previa. |
| P1 #5 | `P1` | MCP `serverInfo.version` devolvió `"4.2.10"` (versión de FastMCP) | `create_mcp_server()` pasa `version=__version__` (`"0.4.0"`). |
| P2 #1–#6 | `P2` | Ayudas omitting `Telco`/`5 verticales`/`adamo`/`avatel`; metadatos internos (`insurers_spain.json`, `Verificado:`) y motivo por defecto `"no renovación al vencimiento"` en `oposicion-subida`/`reclamacion-dgsfp`; enums en inglés (`included_in_bundle`, `HOME`); precio DC REVE anómalo `0.11 €/kWh` y nombre de serie crudo `C6E15BCC22HVGXBEFR` | Corregidos todos en `cli.py`, `help_catalog.py`, `cancellation.py`, `services/insurance.py` y `clients/ev_chargers.py` (suelo `>= 0.20 €/kWh` y formateo legible). |

*(Nota adicional: el ítem P2 #7 de Ronda 1 sobre aliasing `--red adamo,masorange` es comportamiento esperado tras la fusión MasOrange y no requirió cambio de código.)*

### 4.2. Ronda 2 — Re-verificación Final (`0 P0 / 0 P1 / 0 P2` abiertos)

| Check | Resultado | Valores exactos observados |
| :--- | :---: | :--- |
| **P1 #1** — `peseta.db < 1 MB` tras 5/5 + `informe` + MCP | **PASS** | **`749,568 B` (`732.00 KiB`)**, sin `-wal`/`-shm` (`page_size=4096 × 183` páginas). Sin crecimiento tras MCP. |
| **P1 #2** — Geocoding `Madrid -> Valencia` | **PASS** | `València, Comunitat Valenciana` en **`39.4697065, -0.3763353`** (centro urbano); parada `Moya Hub Honrubia, A3 KM 168` (`0.42 €/kWh`, `reve_live`). |
| **P1 #3** — `informe` vacío y parcial (`$TMP_HOME_2`) | **PASS** | Vacío → exit **`2`**; tras `luz`+`telco` → `is_partial: true`, `missing_verticals: ["gas","ruta","seguros"]`, **0** `--actual`, comandos válidos `--presupuesto` y `--moviles`. |
| **P1 #4** — Gas mediana CNMC (`1200 kWh`, `60d`, CP `34001`) | **PASS** | Mediana libre **`ACSOL ENERGÍA GLOBAL, S.A. - FIJA PLUS 2026 RL2`**: **`185.90 €`** (eliminado outlier `250.46 €` `BIROU GAS S.L.`). |
| **P1 #5** — MCP `stdio` JSON-RPC | **PASS** | `serverInfo.version == "0.4.0"`, **`12` tools**, **`0`** líneas no-JSON en `stdout`, las 5 invocations de humo con `isError=False`. |
| **P2 #1–#6** — Textos, cartas legales, etiquetas, REVE DC | **PASS** | `informe` muestra `Hogar` (no `HOME`) y `21.08 EUR/ruta (no anualizado)`; cartas sin `insurers_spain.json`/`Verificado:` y con motivos legales art. 22.3 / DGSFP; tabla `telco` en español (`Incluida en pack`, `Adicional pack`); `Palencia -> Madrid` EV muestra `PLENOIL, S.L. — EL ESCORIAL I` (`51.2 kW`, **`0.25 €/kWh`**, sin `0.11` ni serie cruda). |
| **Smoke** — Canarias `8742`, Baleares `8743`, Solar `90/5000 kWh`, EV imposible | **PASS** | Canarias (`ree_geo_id=8742`, IGIC `0.06 €`, `74` locales excluidas), Baleares (`ree_geo_id=8743`, `55` locales excluidas), solar `5000 kWh` (`energy_eur=0.00`), EV `Palencia -> Sevilla` 20 kWh (`exit 1`, mensaje claro sin traceback). |
| **Limpieza temporal** | **PASS** | `$TMP_HOME`, `$TMP_HOME_2` y directorio auxiliar eliminados (`YES`). |

**Desglose `dbstat` de `peseta.db` (`749,568 B` / `732.00 KiB`):**

| Tabla / Índice | Tamaño (B) | Tamaño (KiB) | Filas |
| :--- | ---: | ---: | ---: |
| `cache_catalogs` | `204,800` | `200.00` | `2` |
| `cache_pvpc` | `172,032` | `168.00` | `2,160` |
| `cache_ev_chargers` | `151,552` | `148.00` | `3` |
| `sqlite_autoindex_cache_pvpc_1` | `98,304` | `96.00` | — |
| `cache_routes` | `16,384` | `16.00` | `4` |
| `sqlite_schema` | `12,288` | `12.00` | — |
| Resto (`recent_analyses`, `cache_geocode`, `telco_optimizations`, etc.) | `4,096` c/u | `4.00` c/u | `5` / `4` / `2` |

---

## 5. Tabla de Métricas Finales

| Métrica / Invariante | Objetivo | Resultado | Estado |
| :--- | :--- | :--- | :---: |
| `pytest -m "not evals and not integration"` | `100%` pass | **`462 passed, 36 deselected`** (incluye Textual Pilot, SQLite `v6->v7` y 7 regresiones QA) | **OK** |
| Cobertura `peseta_core` | `>= 95%` | **`96%`** | **OK** |
| Cobertura global (`peseta_core` + `peseta_cli`) | `>= 90%` | **`92%`** | **OK** |
| `ruff check --no-cache .` | `0` errores | `All checks passed!` | **OK** |
| `ruff format --check .` | `0` diffs | `191 files already formatted` | **OK** |
| `mypy packages/core/src packages/cli/src packages/server/src` | `0` errores | `Success: no issues found in 98 source files` | **OK** |
| `bandit -r ... -ll` | `0 High / 0 Medium` | `0 High / 0 Medium` (`31,892` líneas) | **OK** |
| `pip-audit --desc` | `0 CVEs` | `No known vulnerabilities found` (`peseta-server` omitido por ser local) | **OK** |
| `docs/schemas/` (`export_schemas.py`) | `0` drift | `12` esquemas JSON en `0` drift (incluido `ev_route.schema.json`) | **OK** |
| Capturas TUI (`generate_screenshots.py`) | Sin PII | `7` SVG regenerados y verificados con `assert_no_pii` | **OK** |
| `BASE_EXPORT_CLEAN` (`pyproject.toml` / `uv.lock`) | Sin deps pesadas nuevas | **`True`** (`0` diffs respecto a `main`, versión `0.4.0`) — *nota: `uvicorn==0.58.0` ya estaba transitivamente vía `fastmcp` en `v0.4.0`* | **OK** |
| `BAD_IMPORTS` al importar `peseta_cli.cli` | `[]` | `[]` | **OK** |
| Cold-start `.venv/bin/peseta --version` | `< 50 ms` | **`16.8 ms`** (mediana de 5) | **OK** |
| Cold-start `.venv/bin/peseta --help` | `< 250 ms` | **`238.2 ms`** (mediana de 5) | **OK** |
| Tamaño `peseta.db` (5 verticales + `informe` + MCP) | `< 1 MB` | **`749,568 B` (`732.00 KiB`)** | **OK** |
| Privacidad (`assert_no_pii` CLI / TUI / MCP / `informe` / SQLite) | `0` PII personal | **`0` fugas** | **OK** |

---

## 6. Commits en `feat/v0.5.0-overnight` y Estado de Aislamiento

Commits previos al commit de este reporte (desde `main` `ce68e07`):

- `2d0be76` — `feat(core,db): add SQLite v7 schema, EV UserProfile fields, and recent_analyses store`
- `e626c6a` — `feat(ev): add peseta ruta --ev, CPO catalog, REVE/Overpass client, and MCP tool` *(Frente A)*
- `8fb67ec` — `feat(telco,seguros): add OMVs, streaming DP, 14-insurer directory, Art. 22.3 and DGSFP drafts` *(Frente B)*
- `0a22fa7` — `feat(energy,informe): add REE islands geo_id, CNMC scope filter, solar surplus, and real report` *(Frente C)*
- `973bd69` — `merge: integrate Frente A (EV routing, REVE/Overpass, CPO catalog)`
- `8f2cfaf` — `merge: integrate Frente B (telco OMVs, streaming DP, insurers directory, DGSFP)`
- `989022b` — `merge: integrate Frente C (REE islands geo_id, CNMC scope, solar surplus, real informe)`
- `0e2ebb3` — `feat(tui,schemas): integrate v0.5.0 fronts, add TUI EV profile fields, regenerate schemas and screenshots`
- `1714771` — `fix(qa): resolve Blind QA Round 1 P1s and P2 polish with regression tests`
- *(commit final)* — `docs(report): add v0.5.0 overnight executive report and remove temporary scratch notes`

Verificación final de aislamiento:
- `main` y `origin/main`: intactos en `ce68e071fee36cd6e59da38b86c9c6bd3ff8d80d`
- Tags `v0.5*`: ninguno creado
- Pushes / PRs / PyPI: `0`
- Docker / Coolify / `n8n` / servicios del host: `0` tocados
