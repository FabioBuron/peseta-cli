# Changelog

Todos los cambios relevantes del monorepo `peseta` (`peseta-core`, `peseta`, `peseta-server`) se documentan aquí.

## [0.8.1] — 2026-12-29

### Añadido
- **Nuevo subcomando `peseta models` (`status`, `download`, `verify`, `remove`):** descarga verificada desde Hugging Face ([`FABIOLO222/peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner) y [`FABIOLO222/peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract)) con *allowlist* HTTPS cerrada (incl. redirecciones `307` relativas y `302` CDN LFS/Xet), *streaming* atómico a `.part` con tope de bytes, verificación SHA-256 exacta antes de `os.replace()`, sonda `--check-runtime` limitada a *loopback* (`<= 1 s`), `remove` acotado al registro oficial y cero dependencias ML nuevas (sin `huggingface_hub`, `httpx` estrictamente *lazy*).
- **Integración transversal de `models`:** autodetección desde `PESETA_MODELS_DIR` y `XDG_DATA_HOME/peseta/models` en `OnnxPiiMasker` y `peseta redactar`, registro en `describe --json` (`4.939` B), `_root_help.py`, `SKILL.md` / `references/cheatsheet.md` (sincronizados 1:1, 5 sistemas de calefacción, `--dry-run`) y READMEs (`RelLinks=0`).
- **Informe final de certificación QA:** añadido `docs/FINAL_QA_CERTIFICATION_REPORT.md` con dictamen **GO** sobre 6 dimensiones (`0 P0 / 0 P1 / 0 P2`).

### Cambiado
- **Prompt de `README.md` y `packages/cli/README.md` reestructurado:** arranque e instalación autónomos sin pedir confirmación previa, soporte directo MCP (`uvx peseta mcp serve`) o shell (`peseta`/`uvx`/`pipx`/`pip`), confirmación breve en 1–2 líneas si no hay consulta aún y alineación en `skills/peseta/SKILL.md`.
- **Bump de versión a `0.8.1`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.8.1,<0.9.0`, `__version__`, `uv.lock`, `packages/core/README.md` y `docs/RELEASE_NOTES_v0.8.1.md`.

### Corregido
- **Escudo PII (`CUPS:` etiquetado en `PiiShield`):** nueva regla `_LABELED_CUPS_RE` en `shield.py` que enmascara CUPS sintéticos o con letra de control dañada por OCR como `[CUPS_N]`, añade span visual y detecta residuos `CUPS_ETIQUETADO`.
- **Falsos positivos en `redactor.py`:** `_is_inside_sha256_hex` evita marcar digests SHA-256 de 64 caracteres como `TELEFONO`; `[ \t]`, lookahead negativo con tildes (`ÁÉÍÓÚÜÑ`) y `_ISO_DATE_PREFIX_RE` eliminan falsos positivos de `DNI_NIE` sobre fechas ISO seguidas de salto de línea o texto acentuado.
- **Ergonomía MCP y ayuda CLI `<= 80` cols:** `optimize_fuel_route` solo lista campos realmente ausentes en `missing_fields` (no repite `origin` cuando ya figura en `already_known`); `peseta models --help` y `peseta ayuda models` ajustados a `max_col=79` bajo `COLUMNS=80` (`NO_COLOR=1`, `0` `…`).
- **Higiene PII en documentación:** reemplazados ejemplos sintéticos de DNI con letra válida en `docs/SECURITY_AUDIT.md` y patrones heredados en entradas antiguas de `CHANGELOG.md` para dejar el barrido `assert_no_pii` en `0` hallazgos.

## [0.8.0] — 2026-12-29

### Añadido
- **TUI de marca (`peseta-dark` / `peseta-light`) y capturas SVG en README:** 7 pestañas renovadas con tarjetas KPI, gráficas Unicode, paleta de comandos `Ctrl+K`, soporte de `gas calefaccion`, simulador EV/solar en `luz --csv`, `--pasando-por` y `seguros franquicia`.
- **Agent Skill oficial (`SKILL.md` + `peseta skill`) y ergonomía *open-weight* MCP:** instalación en un paso (`agents`/`claude`/`codex`/`opencode`/`gemini`), `tools/list` reducido a `~16,2 KB` con `19/19` tools anotadas y `0` `$defs`/`$ref`/`anyOf`/`oneOf`/`allOf`, validado en 4 rondas ciegas con `helium low`.
- **Escudo PII *fail-closed*, `peseta redactar` y modelos locales en Hugging Face:** redacción local en capa texto e imagen/PDF escaneado (`+4 px`, filtro QR solo CNMC, EXIF limpio), carga *lazy* de `OnnxPiiMasker` y publicación verificada de [`FABIOLO222/peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner) (`beto-int8` ONNX: `100 %` recall, `95,43 %` F1, `0,00 %` fugas verbatim) y [`FABIOLO222/peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract) (`0.5B v2 Q4_K_M` por defecto, `~512–577 MB` RAM en perfil `low-ram-nommap`, `4/6` PDFs reales OOD + `1.5B v2 Q8_0` opcional).
- **Resiliencia verificada en *sandboxes* sin DNS / airgap (`v0.7.4` QA):** nuevo valor de catálogo aditivo `cnmc_mirror` (luz, gas, calefacción y 3 esquemas JSON), procedencia fiel de caché espejo para CNMC, REE PVPC (`sqlite_stale:mirror:github_pvpc_snapshot`) y BdE (`bde_mirror`), degradación EV elegante sin cargadores DC (`local:geodesic_fallback+chargers_unavailable`), aviso en `ruta cerca --verificar-desvio` ante Valhalla caído, `openWorldHint: true` y `status="degraded"` en `simulate_mortgage_prepayment`, clasificación exacta de los 52 prefijos postales (`28013` → `peninsula`), aviso Art. 22.3 LCS en `oposicion-subida` fuera de plazo, sugerencia por prefijo (`--zona` → `--zona-climatica`) y hint de ferry + `peseta ruta cerca`. Validado en 3 rondas ciegas (`0 P0 / 0 P1 / 0 P2`) y suite `tests/unit/test_v074_sandbox_dns_hardening.py` (`73` tests).

### Cambiado
- **Estabilidad, rendimiento y empaquetado:** estabilización de `test_corridor_spatial_grid_parity_and_speed` (mediana de 3 pasadas), `0` dependencias ML en los paquetes base, `0` binarios versionados en Git, `0` CVEs y bump integral a `0.8.0` (`peseta-core>=0.8.0,<0.9.0`, `uv.lock`, `docs/RELEASE_NOTES_v0.8.0.md`).

## [0.7.3] — 2026-12-28

### Añadido
- **Resiliencia en sandboxes cloud sin URLs ni allowlists manuales:**
  - Nomenclátor offline curado de España (`spain_places.json`: 235 municipios, capitales, nudos de autovía y 52 prefijos postales, 15,2 KB, cero PII) como fallback automático cuando Photon/ORS no resuelve DNS en `peseta ruta` y `peseta ruta cerca`, sin contaminar la caché SQLite.
  - Fallback de corredor geodésico (`x1,22`, exceso triangular por tramo, soporte `--ida-y-vuelta`, bloqueo de cruces marítimos, `has_toll=None`, enlaces Google/Apple Maps) cuando Valhalla no responde por red o DNS.
  - Cliente compartido seguro de espejos en GitHub Releases (`clients/mirror.py`: allowlist HTTPS, redirecciones acotadas y tope anti zip-bomb) extendido a **REE PVPC**, **CNMC (luz + gas)** y **Banco de España (Euríbor 12M)**, además de MITECO.
  - Generador unificado `scripts/build_data_snapshots.py` (`--feeds`, `--allow-partial`, `assert_no_pii`, topes `< 1 MB` gz / `< 64 KB` json) y workflow `miteco-snapshot.yml` actualizando la pre-release fija `data-miteco-latest` (`--prerelease --latest=false`).
- **`peseta hipoteca amortizar --diferencial`:** permite simular amortización parcial en hipotecas variables sin inventar ofertas en `cambiar`, consultando Euríbor 12M (BdE live / espejo GitHub / caché / referencia curada o `--euribor` / `--offline`).
- **5.º sistema en `peseta gas calefaccion` (`aire_aire`):** añade bomba de calor aire-aire / splits inverter con `--scop-aire-aire` y alias (`splits`, `aire-aire`, `air_to_air`, `ac`) en motor, CLI, MCP, ayuda y esquemas (`heating.schema.json`, `mortgage.schema.json`).

### Corregido
- **Preservación del espejo PVPC en `services/electricity.py`:** persiste y no sobrescribe `mirror:github_pvpc_snapshot` con caché caducada.
- **Corte HTTP 429 en Valhalla:** `_ValhallaRateLimitedError` hereda de `_ValhallaUnavailableError` para conservar la parada temprana en verificaciones de desvío.

## [0.7.2] — 2026-12-26

### Cambiado
- **Rendimiento core y CLI (15 mejoras verificadas en `docs/BENCHMARKS.md`):**
  - Proyección de corredor con grid espacial 2D (`1.287,85 ms` → `61,62 ms`, `20,9×`; `~22,6 ms` disperso).
  - Fuel Multi-Stop DP con arrays densos, poda Pareto + branch-and-bound, ranking por coste neto y propagación de `via_points` a URLs individuales (`56,02 ms` → `13,59 ms`, `4,1×`).
  - EV Multi-Stop DP con curva DC O(1) por prefijos y poda `min_suffix_price` (`318,97 ms` → `38,93 ms`, `8,2×`).
  - Pre-agregación eléctrica 8.760 h y pasada única en `compare_tariffs_with_simulations` (`107,63 ms` → `14,46 ms`, `7,4×`, `0,00 €` de diferencia).
  - Optimizador combinatorio Telco en céntimos enteros con deduplicación ligera (`4,35 ms` / `209 ops/s` → `1,46 ms` / `684 ops/s`, `3,3×`).
  - Eliminación de cascada ansiosa de imports (`clients/errors.py`, `httpx` lazy, `TYPE_CHECKING`), concurrencia de red segura con `ThreadPoolExecutor(max_workers=2)` y fast-path `peseta describe --json` sin Typer (`284,5 ms` → `51,7 ms`, `5,5×`).
  - Fast-path del redactor PII con resguardo Unicode (`U+0131`, `U+017F`, `U+212A`) (`assert_no_pii` 15 KB: `9,28 ms` → `3,88 ms`, `2,4×`; PII 2-pasos: `+45,8%` `ops/s`).
- **Precisión solar CTE 12 meses y batería virtual anual:** para CSV de `< 330` días, proyecta el perfil horario observado (laborable/festivo) sobre las 12 curvas mensuales CTE con tope RD 244/2019 mensual y acumulación anual de batería virtual (`jun7`: `-12,3%` → `-0,2%`, `dec7`: `-35,9%` → `+0,3%` frente a año completo; 8.760 h: `38,12 ms` → `16,98 ms`).
- **UX CLI/TUI y contexto MCP:** ayuda raíz sin truncamientos `...` y opciones en español, errores de validación en español con sugerencias difusas (`¿Quisiste decir ...?`), hints contextuales en `gas calefaccion`, etiquetas territoriales legibles (`Península/Baleares`, `Canarias`, `Ceuta`, `Melilla`), navegación `[`/`]` en TUI y recorte adicional de payloads MCP `compact` (`tools/list`: `18.665 B`, `MCP demo calls`: `-12,2%`, `telco`: `-44,5%`, `heating`: `-42,9%`, `report`: `-51,4%`).
- **Suite de benchmarks y aciertos (`scripts/bench_core.py --accuracy --strict-accuracy`):** ampliada a 8 cold-starts CLI, 15 motores core y 7 checks deterministas (`7/7 PASS`).
- **Bump de versión a `0.7.2`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.7.2,<0.8.0`, `__version__`, `uv.lock`, `packages/core/README.md` y `docs/RELEASE_NOTES_v0.7.2.md`.

### Corregido
- **Colisión ante `offer_id` duplicado o vacío en `compare_tariffs_with_simulations`:** devuelve la lista alineada por índice junto a `report.comparisons` y conserva la permanencia exacta por oferta sin sobrescrituras.
- **Redacción PII y truncado en errores de validación MCP:** `detail_level` y enums validados en español sin URLs de `errors.pydantic.dev`, con `redact_pii` y tope de 240 caracteres en `message`/`hint`.
- **Revisión cruzada patch-blind (`0 P0 / 0 P1`):** resguardo Unicode en `redactor.py` y acumulación anual de excedentes en batería virtual solar proyectada.
- **QA ciego «simulacro Instinct» (`0 P0 / 0 P1` en Ronda 2 Shell + MCP):** el cliente MITECO respeta `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` y `NO_PROXY` del entorno (manteniendo IPv4 directo sin proxy, recuperando vía espejo GitHub o degradando sin inventar precios), y `--no-input` se acepta globalmente en todos los subcomandos y fast-paths (`describe --json`, `--help`) sin dejar de bloquear la TUI raíz (`exit 2`).

## [0.7.1] — 2026-12-25

### Añadido
- **Comparador de calefacción (`peseta gas calefaccion` / `compare_heating_systems`):** motor determinista `Decimal` que compara gas natural (TUR BOE / libre), aerotermia (SCOP por zona CTE A-E o `--scop`), radiadores/acumuladores valle P3 y gasóleo C con cálculo de ahorro anual, *payback* y aviso explícito para Canarias/Ceuta/Melilla.
- **Simulador EV valle P3 y solar CTE en `peseta luz --csv` (`analyze_electricity_csv`):** distribuye carga EV nocturna (`00:00-08:00`) incorporando el pico P2 resultante en la recomendación de potencia sin tocar P1, y cruza una curva solar determinista CTE DB-HE4 (zonas I-V, batería física opcional, batería virtual comercial y *payback*) sobre el CSV horario real.
- **Histórico local 30d de gasolineras y `--pasando-por` en `peseta ruta`:** migración atómica SQLite `v11 -> v12` (`fuel_price_history`, poda automática a 30 días, tope duro de 8.000 filas, tendencia `"barata hoy"`/`"en media"`/`"cara hoy"` con >=3 días) y paradas intermedias repetibles `--pasando-por` / `via_points` (máx. 3, anti-SSRF, caché aislada, compatibles con `--sin-peajes`, `--ev` y DP multi-parada).
- **Calculadora de franquicia y todo riesgo vs terceros (`peseta seguros franquicia` / `analyze_insurance_deductible`):** análisis determinista 100% offline con punto de equilibrio, alerta de valor venal (`>= 12%`) y matriz `1/3/5` años x `0/1/2` partes culpables sin inventar probabilidades.
- **Espejo diario MITECO en GitHub (`data-miteco-latest`):** workflow `miteco-snapshot.yml` y fallback automático sin VPS (`miteco_snapshot.json.gz`, `< 1 MB`, cero PII) para entornos cloud restringidos.

### Cambiado
- **Rendimiento y hardening:** cold-start de `--help` reducido a `~22 ms` (`-76%`), recuperación automática de SQLite corrupto/solo-lectura + `busy_timeout`, cierre de los 12 hallazgos P2 MCP de `v0.6.1`, normalización tolerante (`mobile_lines` como lista o texto, `needs_input` en `optimize_telco_bundle {}`), cota finita contra `InvalidOperation` en decimales extremos y `exit 2` (`MISSING_CSV_FOR_SOLAR`) para `--placas-kwp` sin `--csv`.
- **Contratos y calidad:** `19/19` tools MCP anotadas (`tools/list` `19.182 B`, `0` `structuredContent`), `16` JSON Schemas (`heating.schema.json`, `insurance_deductible.schema.json`), `653` tests unitarios (`94%` cobertura), `0` ANSI con `NO_COLOR=1` y `0` PII.
- **Bump de versión a `0.7.1`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.7.1,<0.8.0`, `__version__`, `uv.lock`, `packages/core/README.md` y `docs/RELEASE_NOTES_v0.7.1.md`.

### Corregido
- **QA Ciego Ronda 1 -> Ronda 2 (`0 P0 / 0 P1`):** coherencia de recomendación de potencia P2 con carga EV (`F2`), protección contra decimales extremos (`F1`), validación de `--pasando-por "A,B,C,D"` (`F6`), esquema compacto de `payback` (`F8`) y etiquetas legibles de territorio (`F9`).

## [0.7.0] — 2026-12-24

### Añadido
- **Optimización de contexto MCP y descubrimiento:** reducción de `-28,8%` en `tools/list` (`23.680 → 16.867 B`, `17/17` tools con `ToolAnnotations`), `-54,5%` en respuestas con `detail_level="compact"` (`0/13` duplicación de `structuredContent`), server `instructions` (`_MCP_INSTRUCTIONS`, `523 B`), `5` MCP Prompts (`planificar_ruta`, `optimizar_luz`, `optimizar_telco`, `revisar_hipoteca`, `auditoria_hogar`) y `peseta describe [COMANDO] --json --compact` (`-51,1%` a `-90,6%`).
- **Flujo conversacional guiado y entradas tolerantes:** protocolo estructurado `needs_input` (`already_known`, `questions_for_user`, `never_ask_for`, `next_call_hint`), normalización de carburantes, niveles y separadores de miles españoles (`"gasolina 95"`, `"lleno"`, `"180.000 €"`, `"150k"`) y enrutado automático de URLs de Google Maps en `origin`/`destination`.
- **Accesibilidad CLI/TUI:** soporte estricto de `NO_COLOR=1`, `TERM=dumb` y `--no-color` sin escapes ANSI ni truncamientos `…` a 80 columnas, modal de ayuda TUI actualizado (`1..7` + `Tab`/`Shift+Tab`), foco de alto contraste y *tooltips* en español.

### Cambiado
- **Bump de versión a `0.7.0`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.7.0,<0.8.0`, `__version__`, `uv.lock`, `packages/core/README.md` y `docs/RELEASE_NOTES_v0.7.0.md`.

### Corregido
- **Privacidad, precisión y ciclo de vida `stdio`:** limpieza de calle antes de geocodificar con Photon, propagación de peajes en el caso de 1 parada dentro del motor multi-parada, etiquetado honesto `Degradado`/`Fallback`/`Referencia` en informes, filtro estricto en `lookup_insurer` y cierre limpio de transporte MCP `stdio`.

## [0.6.1] — 2026-12-24

### Añadido
- **Resiliencia IPv4 y diagnóstico estructurado en MITECO:** preferencia IPv4 (`local_address="0.0.0.0"`) con fallback automático a dual-stack en hosts solo IPv6, cabeceras HTTP limpias (`Accept: application/json`, `User-Agent`), 1 reintento corto (`0.5 s`) tras pasar ambos mirrors solo en errores transitorios (`timeout`, `connect_error`, `429`, `5xx`), `MitecoErrorDetail` (`http_status`, `timeout`, `connect_error`, `dns_error`, `tls_error`, `invalid_json`, `offline`) con endpoint resumido (`FiltroProvincia/XX` / `EstacionesTerrestres`) y fallback a caché SQLite caducada con antigüedad y causa.
- **Modo degradado elegante en `peseta ruta` (`exit 0`):** cuando Valhalla responde pero MITECO falla sin caché, devuelve `degraded_mode: true`, `degraded_reason`, distancia, tiempo, peajes, `estimated_trip_liters`, `min_stops_estimate` y enlaces base de Google/Apple Maps (con `&avoid=tolls` si `--sin-peajes`), dejando `stops: []`, `best_stop: null`, `corridor_avg_price_eur_l: null` y costes `null` (cero precios inventados). En `peseta ruta cerca` devuelve `exit 1` con `FUEL_OPTIMIZATION_FAILED` y `details.cause`.

### Cambiado
- **`peseta describe --json` (`ruta` y `ruta cerca`):** documenta soporte directo de enlaces cortos/largos de Google Maps (`maps.app.goo.gl`, `google.com/maps/...`) como 1 argumento o destino (`peseta ruta "Origen" "<url>"`), sanitización local de direcciones privadas y comportamiento en modo degradado.
- **Documentación y CI:** `README.md` y `packages/cli/README.md` recortados a 85 líneas con prompt corto de 5 líneas para agentes (sin badges inestables ni métricas promocionales; `RelLinks=0` y `0 PII`). Workflow `Evals` migrado a Node 24 con validación determinista offline + NER de 2 capas en `push`/`pull_request` y LLM en vivo reservado a `workflow_dispatch`/`schedule`.
- **Bump de versión a `0.6.1`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.6.1,<0.7.0`, `__version__`, `uv.lock`, `docs/RELEASE_NOTES_v0.6.1.md` y `docs/schemas/fuel.schema.json`.

## [0.6.0] — 2026-12-24

### Añadido
- **Combustión multi-parada inteligente:** Gas Station Problem en DP (`~29 ms` en 550 estaciones) con fricción anti-microparadas (`2,00 €/parada`), `--max-paradas` y `--penalizacion-parada`.
- **Uso diario en `peseta ruta`:** `peseta ruta cerca`, filtros de marca (`--sin-low-cost`, `--solo-primeras-marcas`, `--marca`, `--excluir-marca`), descuentos de fidelización (`Waylet`, `Moeve gow`, `Mi BP`, `Carrefour`, `Club Galp`, `Shell ClubSmart`) e `--ida-y-vuelta` tanto en combustión como en EV.
- **Detección/evitación de peajes y enlaces móviles de Google Maps:** metadatos de peaje desde Valhalla (`has_toll`, `toll_km`, `toll_roads`), `--sin-peajes` / `--con-peajes` (con persistencia en perfil `evitar_peajes`), enlaces generados con `&avoid=tolls` en Google/Apple Maps, y parser puro `peseta_core.fuel.maps_url` para enlaces cortos/largos de Google Maps y Apple Maps (`maps.app.goo.gl`, `goo.gl/maps`, `/maps/dir/`, `/maps/place/`, `?api=1`, unwrap de `consent.google.com`, soporte `!3d!4d` y `!1d!2d`, allowlist anti-SSRF con `HEAD` prioritario y sanitización sin PII).
- **`peseta luz --csv` + optimizador independiente `P1/P2`:** parser stdlib para Datadis, i-DE, e-distribución, UFD y E-REDES con descarte inmediato de `CUPS`/PII y recomendación independiente de potencia `P1` y `P2` (ahorro anual + coste RD 1955/2000 + amortización).
- **Simulador de permanencia en `peseta telco`:** veredicto *cambiar hoy vs. esperar* (`switch_now` vs `wait`) con prorrateo art. 67 LGTel y *break-even* exacto.

### Cambiado
- **Plataforma:** SQLite `v11` (`< 250 KiB`), `17` tools MCP (`serverInfo.version` dinámico `0.6.0`), `14` JSON Schemas (`nearby_fuel.schema.json`), arranque `--help` en `~86 ms`, `564` tests unitarios y `94%` de cobertura global.
- **Bump de versión a `0.6.0`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.6.0,<0.7.0`, `__version__`, `uv.lock`, `docs/RELEASE_NOTES_v0.6.0.md`, `README.md` y READMEs de PyPI (`RelLinks=0`).

### Corregido
- **Estabilidad de `test_g95e5_regression_and_dp_performance_550_stations`:** detección de instrumentación (`sys.gettrace()`, `sys.monitoring`, `CI`/coverage) y `gc.collect()` previo al cronometraje para evitar pausas de GC cíclico gen2 (`~64 ms`) y mantener el umbral estricto `< 50 ms` en ejecuciones sin cobertura.
- **Anti-SSRF y privacidad en URLs de Maps:** rechazo con código de salida `2` (`INVALID_MAPS_URL`) ante hosts/redirecciones fuera de allowlist, resolución local sin enviar URLs crudas al backend ni guardar direcciones postales literales en `cache_geocode`/`cache_routes`/`recent_analyses`.

## [0.5.1] — 2026-12-23

### Cambiado
- **Descarga paralela acotada de MITECO REVE (`max_workers=4`):** `_fetch_from_reve` usa `ThreadPoolExecutor(max_workers=4)` y `httpx.Limits` cuando el cliente es propio (mantiene ejecución secuencial si se inyecta `http_client`), fusionando resultados en orden determinista `0..N-1` y abortando inmediatamente las cajas pendientes con `threading.Event` ante `HTTP 429`.
- **Benchmark EV 30 rutas actualizado** ([`docs/EV_BENCHMARK_30_ROUTES.md`](docs/EV_BENCHMARK_30_ROUTES.md)): mediana en frío **`33.183,6 ms → 6.045,2 ms` (`-81,8%`, `5,5×`)**, `EV-09 Palencia → Madrid` **`38.010,0 → 6.327,7 ms` (`-83,4%`)**, `EV-14 Bilbao → Zaragoza` **`68.370,1 → 4.504,3 ms` (`-93,4%`)**, `EV-29 Bilbao → Málaga` **`93.736,9 → 23.071,6 ms` (`-75,4%`)**, **`30/30` OK**, **`0` HTTP 429**, cobertura `reve_live` **`51/52` (`98,1%`)** y `bench.db` **`548.864 B` (`536,0 KiB`)**.
- **Bump de versión a `0.5.1`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.5.1,<0.6.0`, `__version__`, `uv.lock`, `docs/RELEASE_NOTES_v0.5.1.md`, `README.md` y READMEs de PyPI (`RelLinks=0`).

### Corregido
- **Sobretroceado por densidad de vértices en `_build_corridor_tiles`:** se elimina `(len(polyline) // 80) + 1` (que saturaba siempre a `14` cajas en rutas con `~3.000` puntos de Valhalla y solapaba tramos urbanos). Ahora `tile_count` escala únicamente por distancia real acumulada (`ceil(route_km / 90.0)`, mín. `4` si `span > 1.2°`) y particiona equitativamente con `bisect_left` sobre kilómetros acumulados.

## [0.5.0] — 2026-12-23

### Añadido
- **6.º vertical `peseta hipoteca` (100% local-first):**
  - Motor financiero determinista `Decimal` en `peseta_core.mortgage` (`bonificaciones` exacto `2^k` + `switch_off_after_year`, `amortizar` cuota vs plazo + inversión alternativa neta de IRPF ahorro en 5 tramos 19/21/23/27/30% + topes LCCI Ley 5/2019 Art. 23 y 23.6, y `cambiar` subrogación/novación con sensibilidad Euríbor ±1 pp).
  - Cliente oficial del **Banco de España** (`ti_1_7.csv`, serie `D_DNBAF172`) con caché diaria de 24 h en `cache_euribor` y soporte `--offline` / override manual (`source_url: ""`).
  - Nueva pestaña TUI **`7 · Hipoteca`** (`docs/screenshots/mortgage.svg`), `docs/schemas/mortgage.schema.json` (**13** JSON Schemas) y **3 nuevas tools MCP** (`analyze_mortgage_bonuses`, `simulate_mortgage_prepayment`, `compare_mortgage_switch`).
- **Rutas EV multi-parada `0..N` (`peseta ruta --ev`):**
  - Optimizador exacto DP sobre DAG con curva de carga DC realista en 4 tramos (`0–60/60–80/80–95/95–100%`), deduplicación colocalizada por operador, verificador `Decimal` y política anti-parada gratuita.
  - Integración live con **MITECO REVE (`mapareve.es`)** mediante tiling dinámico (`<= 14` cajas, `<= 240` cargadores) + fallback Overpass, verificación multi-parada en Valhalla, URLs multi-parada Google/Apple Maps y comparativa vs combustión.
  - Benchmark empírico reproducible de **30 rutas reales en España** en [`docs/EV_BENCHMARK_30_ROUTES.md`](docs/EV_BENCHMARK_30_ROUTES.md): **`30/30` OK**, **`51/53` paradas `reve_live` (`96,2%`)**, `0` HTTP 429.
- **Profundización en Luz, Telco y Seguros:**
  - **Luz:** PVPC insular (Canarias IGIC, Ceuta/Melilla IPSI), autoconsumo RD 244/2019 con **batería virtual comercial** (`--bateria-virtual`, cuota ex-IVA y bloqueada en PVPC) y cruce doméstico de **recarga EV en P3 valle** (`--km-mensuales-ev`).
  - **Telco:** catálogo auditado con `scripts/audit_telco_catalog.py` (**17 operadores / 106 ofertas**), optimización combinatoria de **streaming** (`--streaming`) y guardia histórica (`--incluir-historicas` para operadores descatalogados como Silbö).
  - **Seguros:** auditoría de renovaciones en los 4 ramos (`AUTO`/`HOME`/`HEALTH`/`LIFE`), **directorio verificado de 14 aseguradoras** (`peseta seguros directorio --buscar`) con allowlist corporativa SAC en `redactor.py`, cartas de oposición a subida art. 22.3 LCS y reclamación **DGSFP**.
- **`peseta informe` real sobre SQLite v8 comprimido (`Z1`):** consolidación de los **6 verticales** desde `recent_analyses`, `cache_ev_chargers`, `cache_euribor`, migración atómica `v7 -> v8` y compresión transparente `zlib` (`Z1`) dejando `peseta.db` en **`503.808 B` (`492,0 KiB`)** tras uso completo live.
- **Prompt listo para copiar y pegar en tu agente de IA** al principio de `README.md` y `packages/cli/README.md`, junto con la instalación manual `uvx peseta`.
- **Informe ejecutivo y QA ciega:** [`docs/DEEP_OPT_REPORT_v0.5.0.md`](docs/DEEP_OPT_REPORT_v0.5.0.md) y `docs/RELEASE_NOTES_v0.5.0.md`.

### Cambiado
- **Cold-start `-62,2%` y DP `telco` `-42,8%`:** imports estrictamente diferidos (`--version` `13,5 ms`, `--help` **`96,0 ms`**, `ruta --help` `199,7 ms`, `BAD_IMPORTS: []`) y optimización del DP `telco` (`12,55 -> 7,18 ms`).
- **Superficie MCP ampliada a `15` tools** sobre `stdio` (con `serverInfo.version` dinámico `0.5.0`, `100%` stdout limpio y puerta *fail-closed* `assert_no_pii`).
- **Bump de versión a `0.5.0`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.5.0,<0.6.0`, `__version__`, `User-Agent` dinámicos, `uv.lock`, `README.md` y READMEs de PyPI (`RelLinks=0`).
- **Cobertura elevada a `94,91%` global** (`peseta_core` `97,89%`, `peseta_cli` `93,04%`, `peseta_server` `93,70%`) con suites adversariales de PII/parsers y E2E Textual Pilot sobre las **7 pestañas**.

### Corregido
- **Auditoría ciega Ronda 1 y revisión cross-model (`Claude Sonnet 5.5`):**
  - Residuo de céntimos en la última cuota de `simulate_french_schedule` (`240` meses exactos en vez de `241`) y tramo superior IRPF ahorro actualizado al **`30%`** (`>300k EUR`).
  - `virtual_battery_fee_eur` movido a base ex-IVA con conciliación exacta `0,00 €` al céntimo.
  - Recálculo de la factura base con EV incluido cuando se combina `--km-mensuales-ev` con factura o `--importe-actual`.
  - Migración SQLite `v7 -> v8` atómica sin `executescript(...)` implícito, `source_url: ""` en override manual de Euríbor y precisión de 3 decimales (`3.314` / `4.414`).
  - Renderizado Rich a 80 columnas sin truncamiento `…` en `hipoteca bonificaciones` y `seguros directorio`.
  - Corrección de geocodificación homónima en Photon (`Valencia -> Castellón`), aviso redundante de SoC `> 80%`, `overpass_live:cache` con `degraded_mode: false`, detección HTTP 429, aviso de fecha futura en `generate_cancellation_letter` y textos actualizados de `5` a `6 verticales`.

## [0.4.0] — 2026-12-22

### Añadido
- **Arquitectura 100% local-first sin servidor ni API keys:**
  - `peseta ruta` funciona sin `PESETA_API_URL` ni `ORS_API_KEY` mediante **Valhalla FOSSGIS** (`valhalla1.openstreetmap.de`, atribución OSM), **Photon** en paralelo y **MITECO `FiltroProvinciaProducto`** descargando únicamente las provincias del corredor (`52` *bboxes* saneadas, corrigiendo Barcelona `(0,0)`). Rechaza rutas con ferry y hace failover al espejo secundario de MITECO ante respuesta vacía/error.
  - **`peseta_core.cnmc` + `CnmcPublicClient`:** parser CNMC puro compartido en `peseta-core` reutilizado por CLI y servidor. **1 descarga cada 24 h** puebla en local las cachés de **`luz`** (`127+` ofertas 2.0TD) y **`gas`** (`193+` ofertas + TUR BOE) con `catalog_source: "cnmc_live"` y `degraded_mode: false` (desactivable con `PESETA_CNMC_LIVE=off`).
  - **Precisión real en ruta (`--verificar-desvio` / `verify_detour`):** conservación de `Margen` MITECO (`D`/`I`/`N`), offset lateral con signo en vías rápidas divididas y verificación opt-in con **Branch-and-Bound exacto** (`min(litros × precio) >= mejor_coste_real`, máx. 5 paradas, `preferred_side="same"`, caché en `cache_routes` con polilínea vacía `"[]"` y parada inmediata ante `HTTP 429`).
- **Perfil unificado en CLI, TUI (`6 · Perfil`) y MCP (`10` tools):**
  - Nueva pestaña `6 · Perfil` en Textual (`--tui` y `--politica-mcp` en `peseta perfil`) y captura `docs/screenshots/profile.svg` en `scripts/generate_screenshots.py`.
  - MCP ampliado de `6` a **`10` tools**: añade `generate_cancellation_letter`, `get_user_profile`, `save_user_profile`, `reset_user_profile` y `profile_mode` (`ask` / `use_saved` / `always` / `new`) en `luz`, `gas` y `ruta`.
- **SQLite v6 liviano autogestionado:** `PRAGMA auto_vacuum = INCREMENTAL` (antes de `WAL` en BDs nuevas), JSON compacto, coordenadas a 5 decimales (~1,1 m), poda automática por TTL y topes (`cache_cnmc_lkg` solo snapshot activo, `cache_pvpc` 90 d, `cache_miteco` 24 h, `all_stations` 60 min, `cache_geocode` ≤ 200 / 30 d, `cache_routes` ≤ 100 / 7 d) y `compact_caches()`.

### Cambiado
- **UI y mensajes local-first:** sin `PESETA_API_URL`, `source` usa prefijo `"local:..."` con `degraded_mode: false` (solo marca `fallback:`/`degraded_mode: true` si había un VPS configurado y cayó). Se retiran menciones a `VPS`/`PESETA_API_URL` del modal `?` de la TUI, `peseta ayuda` y errores locales.
- **Política de `User-Agent` en todos los clientes HTTP directos:** `MitecoClient`, `ReePvpcClient`, `CnmcPublicClient`, `resolve_short_maps_url`, `VpsClient`, Photon y Valhalla envían `User-Agent: peseta-cli/0.4.0 (+https://github.com/FabioBuron/peseta-cli)` (y `peseta-server/0.4.0` en `geocoder.py`).
- **Aislamiento de `fpdf2` en `evals`:** eliminada la duplicidad de `fpdf2>=2.8` en `dependency-groups.dev` (permanece en `evals` para `generate_golden_pdfs.py`), retirando `pillow 13.0.0` (`CVE-2026-137940`) del entorno por defecto sin excepciones en `pip-audit`.
- **Bump de versión a `0.4.0`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.4.0,<0.5.0`, `uv.lock`, READMEs PyPI (0 enlaces relativos), `docs/RELEASE_NOTES_v0.4.0.md`, `docs/ARCHITECTURE_DEEP_DIVE.md`, `docs/BENCHMARKS.md` y `docs/SECURITY_AUDIT.md`.

### Corregido
- **Auditoría a ciegas (CLI / MCP / TUI):** filtrado estricto de red dual en `telco` (excluir Movistar descarta Digi convergente pero conserva Digi solo fibra), placeholder neutral `[NOMBRE_ASEGURADORA]` y aviso art. 22.3 LCS con `--fecha-aviso` en `seguros baja`, ocultación de `28013` inventado en `luz` manual sin `--cp`, deduplicación de avisos PVPC/`toll_mismatch`, conflicto `peseta --demo --json` en TTY, tamaño de `QrModalScreen` y escape de `[LOCALIDAD]` en Rich/Textual.
- **Falsos positivos de sentido de calzada:** retirados `_ROAD_KM_ADDR_RE` y `margen in {"D", "I"}` fuera de autovía tras el benchmark real de 50 rutas españolas (donde Branch-and-Bound tope 5 logró `4,16` llamadas medias, `94%` de acierto al céntimo y optimalidad demostrada en `84%`).

## [0.3.1] — 2026-12-20

### Añadido
- **Despliegue HTTPS en Coolify:** manifiestos [`infra/docker-compose.coolify-https.yml`](infra/docker-compose.coolify-https.yml) y [`infra/coolify-traefik-dynamic.example.yaml`](infra/coolify-traefik-dynamic.example.yaml) junto con guía [`docs/DEPLOY_COOLIFY_HTTPS.md`](docs/DEPLOY_COOLIFY_HTTPS.md) conectando únicamente `api` a la red externa `coolify`.
- **Publicación PyPI con OIDC Trusted Publishing:** metadatos **Core Metadata 2.5** (`License-Expression: MIT`, `License-File: LICENSE`, `README.md`, `authors`, `keywords`, `classifiers`, `[project.urls]`) en `peseta-core` y `peseta`, workflow `.github/workflows/release.yml` con `pypa/gh-action-pypi-publish@release/v1` (`id-token: write`, publicando `peseta-core` antes que `peseta`) y guía [`docs/PYPI_TRUSTED_PUBLISHING.md`](docs/PYPI_TRUSTED_PUBLISHING.md).
- **Informe Hard Eval y auditoría actualizada:** [`docs/HARD_EVAL_REPORT_v0.3.1.md`](docs/HARD_EVAL_REPORT_v0.3.1.md) y [`docs/RELEASE_NOTES_v0.3.1.md`](docs/RELEASE_NOTES_v0.3.1.md).

### Cambiado
- **Endurecimiento de `peseta-server` (FastAPI):** `PESETA_FORWARDED_ALLOW_IPS` acotado (`127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12`), *sliding-window rate limiter* por coste (`fuel`: 15/min, `geocode`: 30/min, `read`: 120/min → `429` + `Retry-After`), `BodySizeLimitMiddleware` ASGI puro (`64 KiB` → `413`), cabeceras de seguridad (`nosniff`, `DENY`, `no-referrer`, `permissions-policy`), timeout de ruta `25s` (`504`) y cotas de entrada (`waypoints <= 5`, `origin/destination <= 256`, `maps_url <= 4096`).
- **Optimización DP en `peseta telco` (HE-09):** `_solve_lines_for_base` sustituido de DFS `3^N` por programación dinámica exacta memoizada (`O(N * inc * ext)`), reduciendo el peor caso de 10 líneas heterogéneas a **`1,81 ms` de media**.
- **GitHub Actions en Node 24:** actualizado `.github/workflows/release.yml` (`actions/checkout@v7`, `astral-sh/setup-uv@v10.4.2`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`).
- **Bump de versión a `0.3.1`:** `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.3.1,<0.4.0`, `_DEFAULT_USER_AGENT` en geocodificador, `uv.lock` y los 11 JSON Schemas regenerados sin *drift*.

### Corregido
- **HE-01 (Critical) — Rutas largas en Valhalla:** preselección por precio en corredor PostGIS para estaciones `> 350 km` y fallback ante `FuelError` en `/sources_to_targets` (evita `error_code: 154` / `422` en rutas `> 400 km`).
- **HE-02 (High) — Fallback Nominatim en producción:** flag explícito `enable_nominatim_fallback=True` independiente de `owns_client` + segundo intento ibérico (`countrycodes="es,pt,ad,fr"`).
- **HE-03 (High) — Build Docker de `api`/`worker`:** copia de `README.md` y `LICENSE` de `packages/{core,cli}` en `infra/Dockerfile.server`.
- **HE-04 / HE-05 / HE-06 (High/Medium) — Parser CNMC live:** selección de periodo eléctrico activo (`_select_active_electricity_period`), suma del recargo diario oculto de gestión en gas (`_extract_gas_management_fee`), filtrado de clones administrativos y persistencia de `servicios_obligatorios` y `territorio` en `conditions_json`.
- **HE-07 (High) — Symlinks en `seguros baja`:** rechazo explícito `expanded.is_symlink()` en `validate_safe_output_path`.
- **HE-08 (Medium) — Bono social con PVPC negativo:** clamp `max(0, sub_power + sub_energy)` y aviso de tope anual RD 897/2017 (`1.587 kWh/año`).
- **HE-10 (Medium) — Concurrencia SQLite WAL:** `timeout=30.0`, `busy_timeout=10000`, `synchronous=NORMAL`, `WAL` únicamente en `_init_schema` y evicción automática de JSON corrupto en `cache_catalogs`.
- **HE-11 (Low/Med) — SSRF, QR gas, grounding PDF e IBAN:** detección de IPv4 ofuscadas (`0x7f000001`, `0177.0.0.1`, `127.1`), `unquote` defensivo de 1 pasada en QR gas, saltos de línea a mitad de cifra en PDFs y span `{0,8}` en IBAN multilínea.
- **HE-12 (High) — PCS `0` en QR gas:** comparación explícita `is None` para rechazar `pcs=0` con `GasQrParseError` en vez de sustituir por `11,85`.
- **HE-13 (Medium) — `subtract_calendar_months` en año 1:** umbral corregido a `total_months < 12` lanzando `InsuranceError` en lugar de `ValueError`.
- **HE-14 (High) — Propagación explícita de HTTP `429` + `Retry-After`:** `VpsRateLimitedError` con lectura de `Retry-After` y `CliErrorEnvelope` (`rate_limited`) para no confundir *rate limiting* con caída del backend de rutas.
- **Hotfix auditoría end-to-end `v0.3.1` (P0/P1/P2):**
  - **P0 `MATRICULA`:** *denylist* explícita de unidades/códigos de 3 letras (`kwh`, `mwh`, `kwp`, `rpm`, `glp`, `gbp`, `pdf`, etc.) en `is_valid_spanish_plate` evitando falsos positivos en avisos `3893 kWh` / `3650 kWh` sin debilitar matrículas reales o adversariales (`NNNN LLL`, `NNNN-LLL`).
  - **P0 Bono Social (RD 897/2017):** `bono_social_discount_eur` restringido exclusivamente a `tariff.mode == "pvpc"` (manteniendo financiación obligatoria en todas las tarifas y emitiendo nota explícita en salida humana/JSON).
  - **P0 Art. 22 LCS y `seguros comparar`:** plazo calculado sobre `prev_pc.expiry_date` (no `curr_pc.expiry_date`), soporte de archivos `.json` validados con protección anti-symlink/traversal, argumentos posicionales y `--fecha-aviso YYYY-MM-DD` (alerta art. 22.3 LCS) en CLI y MCP.
  - **P1 MITECO y `/v1/health`:** rechazo de respuestas `HTTP 200` con `ListaEESSPrecio` ausente/`< 1000` estaciones para forzar failover o preservar LKG sin pisar frescura; warning `MITECO fuel snapshot stale (>120 min)` en `/v1/health`.
  - **P1 Catálogos 2026 y flags `telco`:** `gas_tariffs_curated.toml` actualizado a TUR BOE oct-2026 (`RL.1: 3.83/0.052526`, `RL.2: 8.17/0.050428`, `RL.3: 19.32/0.046988`); `telco_catalog_curated.json` (`2026-12-21`) con campo `network` y separación Digi SMART vs red Movistar, O2, Lowi, Pepephone y Simyo; flags `--red`, `--solo-un-operador`, `--movil` (repetible) y `--gasto-actual`.
  - **P1 Cron diario CNMC `07:00 Europe/Madrid`:** cálculo exacto de la última ventana local (`ZoneInfo`) sin deriva de `24h` en reinicios (CET/CEST).
  - **P2 Valhalla, ferry, desvíos y deduplicación:** sanitización de URL interna `http://valhalla:8002/...` en errores al cliente, aviso explícito ante tramos marítimos/ferry, aviso de desvío desproporcionado (`> 10 min` por `< 0,50 €` con `time_value=0`), deduplicación de `(marketer, tariff_name)` en CNMC luz y eliminación de warning duplicado `> 350 km`.

## [0.3.0] — 2026-12-20

### Añadido
- **Bloque 1 — UX en español, perfil local y mapas seguros:**
  - Perfil persistente `UserProfile` en SQLite (`PRAGMA user_version = 2`) con `peseta perfil` (`mostrar`, `configurar`, `reset`) y cascada `flag CLI > perfil > fábrica`.
  - Parser puro de Google Maps y Apple Maps (`peseta_core.maps_url`) con *allowlist* estricta y resolución segura de acortadores salto a salto (anti-SSRF).
  - Comandos principales en español (`luz`, `gas`, `ruta`, `seguros`, `perfil`, `informe`, `describe`, `ayuda`) manteniendo los comandos ingleses `v0.2.0` como alias ocultos (`hidden=True`).
  - Ayuda progresiva, `peseta describe [COMANDO] --json` compacto (`< 4.000` bytes en índice) y guardia `--no-input` automática fuera de TTY.
- **Bloque 2 — QR oficial de gas CNMC y Worker diario de tarifas Luz + Gas:**
  - Parser puro `parse_cnmc_gas_qr` (`packages/core/src/peseta_core/gas/qr.py`) con validación anti-*host spoofing* (`.cnmc.gob.es` + `https`), enmascarado de CUPS/CIF, soporte `RL1`/`RL2`/`RL3`, `m3`/`PCS` y autodetección en `peseta gas [ENTRADA]`.
  - Ingesta en vivo de la API pública OpenAPI 3.0.1 de la CNMC (`/api/APIPublica/ofertas` y `/parametros?fecha=dd/MM/yyyy`) con `CnmcCircuitBreaker`, preservación LKG y scheduler diario `07:00 Europe/Madrid`.
  - Tablas PostgreSQL `gas_tariff_snapshots` y `gas_tariff_offers`, endpoints `/v1/electricity/tariffs` y `/v1/gas/tariffs?peaje=...` (`ETag`/`304`/TTL), métricas ampliadas en `/v1/health` y caché local SQLite `user_version = 3` (`cache_catalogs`).
  - Flags `--top`, `--sin-permanencia`, `--solo-regulada` y `--offline` en `luz` y `gas` con etiquetado honesto `catalog_source` (`cnmc_live` | `vps_lkg` | `curated_fallback` | `demo`).
- **Bloque 3 — Optimizador combinatorio `peseta telco` (11 operadores):**
  - Catálogo curado de 60 ofertas en 11 operadores españoles (`O2`, `Digi`, `Lowi`, `Pepephone`, `Simyo`, `Finetwork`, `Jazztel`, `MásMóvil`, `Movistar`, `Orange`, `Vodafone`) en `telco_catalog_curated.json`.
  - Motor exacto y determinista `optimize_telco_bundle` (`0..10` líneas móviles, estrategias convergente único operador, unbundled y multioperador split, `Decimal` + `ROUND_HALF_UP`, 1er año con promos vs definitivo) validado con fuerza bruta en Hypothesis.
  - Endpoint `GET /v1/telco/catalog` (`ETag`/`304`), `telco_offers_count` en `/v1/health`, SQLite `user_version = 4` (`telco_optimizations`), CLI `peseta telco` y `docs/schemas/telco.schema.json`.
- **Bloque 4 — Renovaciones y bajas de seguros + Integración transversal:**
  - Comparador interanual `compare_insurance_renewals` (`peseta seguros comparar`) y generador formal de cartas de no renovación art. 22 Ley 50/1980 (LCS) (`peseta seguros baja` con marcadores seguros, aviso `fuera_de_plazo` y `validate_safe_output_path` anti-*traversal*/symlinks).
  - Unificación en `peseta informe --demo` (`724,79 + 72,53 + 737,18 + 125,00 + 504,00 = 2.163,50 EUR/año`), 6 tools MCP sobre `stdio`, 5.ª pestaña `Telco` en TUI Textual + `docs/screenshots/telco.svg` y 11 JSON Schemas versionados sin *drift*.

### Corregido
- Priorizada la captura de `PiiLeakError` sobre `ValueError` en `seguros baja` para garantizar código de salida `1` (`PII_LEAK_BLOCKED`) ante intentos de inyectar PII en `--motivo`.
- Regex CNMC gas para soportar el formato real `Precio Término Energía (€/kWh): 0,089500` con unidad previa a `:`.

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
