# `peseta`

Auditor y optimizador **100% local-first** de gastos fijos, suministros, hipotecas y rutas en España. Funciona sin servidor propio, sin dominio y sin API keys desde el primer minuto: cruza tus datos privados reales (QR oficiales de la CNMC, CSV de Datadis, consumos de gas, rutas combustión/EV, pólizas PDF y condiciones hipotecarias) con APIs públicas oficiales mediante **motores deterministas al céntimo (`Decimal`)**, privacidad *fail-closed* y salida JSON tipada para humanos y agentes.

- **Repositorio:** https://github.com/FabioBuron/peseta-cli
- **Benchmark EV España (30 rutas):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/EV_BENCHMARK_30_ROUTES.md
- **Notas de lanzamiento (`v0.5.1`):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/RELEASE_NOTES_v0.5.1.md
- **Documentación y arquitectura:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/ARCHITECTURE_DEEP_DIVE.md
- **Seguridad y privacidad:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/SECURITY_AUDIT.md
- **Licencia:** [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/cli/LICENSE)

---

## Inicio rápido: prompt para tu agente de IA o uso manual (`uvx peseta`)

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

### Opción B — Instalación y uso manual (`uvx peseta`, sin claves ni servidor)

```bash
# Ejecutar la TUI interactiva (7 pestañas) con datos demo offline
uvx peseta --demo

# O instalarla de forma permanente en tu terminal
uv tool install peseta

# Simular directamente con datos vivos oficiales (sin env vars)
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --dias 30 --excedentes-kwh 300 --bateria-virtual
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --km-mensuales-ev 1000
uvx peseta gas --kwh 460 --dias 60
uvx peseta ruta "Palencia" "Madrid" --carburante G95E5 --litros 45 --verificar-desvio
uvx peseta ruta "https://maps.app.goo.gl/ejemploRuta" --sin-peajes
uvx peseta ruta cerca "https://maps.app.goo.gl/ejemploPin" --carburante G95E5
uvx peseta ruta "A Coruña" "Cádiz" --ev --bateria-kwh 77 --consumo-ev 18.5 --potencia-dc 170
uvx peseta telco --fibra 600 --moviles 50,25,10 --streaming netflix,prime --sin-fijo
uvx peseta seguros directorio --buscar Mapfre
uvx peseta hipoteca cambiar --capital 160000 --plazo-meses 240 --diferencial-actual 1.1 --nuevo-tin 2.65

# Salida JSON determinista por vertical (apta para scripts y agentes)
uvx peseta hipoteca bonificaciones --demo --json
uvx peseta informe --json
```

Atajos en la TUI (`Textual`): `1` Luz · `2` Ruta · `3` Seguros · `4` Gas · `5` Telco · `6` Perfil · `7` Hipoteca · `r` vista compacta/detallada · `m` modal QR Maps · `?` ayuda y estado del entorno · `q` salir. Arranque en frío: `--help` `< 100 ms`.

---

## Arquitectura 100% Local-First y SQLite v11 liviano

- **`luz`**: precios horarios PVPC reales de `apidatos.ree.es` + ofertas reales de la API pública de la **CNMC** (caché diaria compartida, `catalog_source: "cnmc_live"`, `degraded_mode: false`), 4 territorios fiscales (Península, Baleares, Canarias IGIC, Ceuta/Melilla IPSI), autoconsumo solar (RD 244/2019 + `--bateria-virtual`) y cruce doméstico de recarga EV en P3 valle (`--km-mensuales-ev`). Desactivable con `PESETA_CNMC_LIVE=off`.
- **`gas`**: tarifas **TUR BOE** (`RL.1`/`RL.2`/`RL.3`) y mercado libre reales de la **CNMC** reutilizando la misma caché diaria de 24 h.
- **`ruta` (combustión y `--ev` multi-parada)**:
  - **Combustión:** **Valhalla FOSSGIS** (`1` llamada `/route`), **Photon** y **MITECO `FiltroProvinciaProducto`** (`~1,5 s` frío / `~0,7 s` caliente; atribución © OpenStreetMap contributors), con detección automática de peajes, `--sin-peajes` / `--con-peajes` y `--verificar-desvio` (**Branch-and-Bound exacto**).
  - **Eléctrico (`--ev`):** optimizador **multi-parada `0..N`** con curva DC por tramos (`0–60/60–80/80–95/95–100%`), cargadores vivos **REVE (`mapareve.es`)** con fallback Overpass, verificación multi-parada en Valhalla y comparativa vs combustión (**30/30 rutas reales España**, `51/53` paradas `reve_live` en https://github.com/FabioBuron/peseta-cli/blob/main/docs/EV_BENCHMARK_30_ROUTES.md).
- **`telco`**: optimización combinatoria exacta (DP memoizado) entre **17 operadores (106 ofertas)** con filtrado de red dual, **streaming** (`--streaming`) y guardia histórica (`--incluir-historicas` para operadores descatalogados como Silbö).
- **`seguros`**: auditoría de pólizas PDF (`peseta[ai]`), comparativa de renovaciones multirramo (`AUTO`/`HOME`/`HEALTH`/`LIFE` con alertas específicas por ramo), cartas art. 22.2/22.3 LCS, reclamación **DGSFP** y **directorio verificado de 14 aseguradoras** (`peseta seguros directorio`).
- **`hipoteca`**: 100% local-first con `bonificaciones` (`2^k` exacto + `switch_off_after_year`), `amortizar` (cuota vs plazo + inversión alternativa neta de IRPF ahorro 5 tramos + topes LCCI Ley 5/2019) y `cambiar` (subrogación/novación con **Euríbor 12M oficial del Banco de España** + sensibilidad ±1 pp).
- **SQLite v8 autogestionado:** `PRAGMA auto_vacuum = INCREMENTAL`, JSON compacto, coordenadas a 5 decimales, TTL y topes automáticos (`< 1 MB` en uso habitual). Incluye `cache_ev_chargers`, `cache_euribor` y `recent_analyses` para los **6 verticales** que alimentan `peseta informe`.

---

## Capturas de la TUI (`--demo`, `120×36`)

| Pestaña | Vista |
| :--- | :--- |
| **1 · Luz (2.0TD)** | ![TUI Electricidad 2.0TD](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/electricity.svg) |
| **2 · Ruta (Carburantes)** | ![TUI Carburantes en ruta](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/fuel.svg) |
| **3 · Seguros (art. 22 LCS)** | ![TUI Seguros](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/insurance.svg) |
| **4 · Gas Natural (TUR/RL)** | ![TUI Gas Natural](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/gas.svg) |
| **5 · Telco (Fibra + Móvil + Streaming)** | ![TUI Telco](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/telco.svg) |
| **6 · Perfil (Preferencias locales)** | ![TUI Perfil](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/profile.svg) |
| **7 · Hipoteca (Bonificaciones / Amortizar / Cambio)** | ![TUI Hipoteca](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/mortgage.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/help_modal.svg) |

---

## Verticales y comandos principales

Todos los comandos analíticos aceptan `--json` (JSON estricto en `stdout` validado con Pydantic v2 y verificado contra PII) y `--no-input`. Los alias en inglés de `v0.2.0` se mantienen ocultos (`hidden=True`) por compatibilidad.

| Comando | Qué resuelve |
| :--- | :--- |
| `peseta luz` | Compara PVPC horario y mercado libre 2.0TD (`cnmc_live`) al céntimo, CSV multi-distribuidora sin `CUPS`/PII (`Datadis`/`i-DE`/`e-distribución`/`UFD`/`E-REDES`), optimización P1/P2 (`--margen-potencia-pct`, RD 1955/2000), solar RD 244/2019 + `--bateria-virtual` y recarga EV doméstica (`--km-mensuales-ev`). |
| `peseta gas` | QR oficial CNMC de gas, conversión `m³ → kWh`, TUR BOE (`RL.1`/`RL.2`/`RL.3`), IEH, contador e impuestos frente a mercado libre (`cnmc_live`). |
| `peseta ruta` | Repostaje en ruta (1 parada o **multi-parada DP**), enlaces Google/Apple Maps cortos y largos (rutas, pins y móvil sin origen, con anti-SSRF y cero PII), `ruta cerca UBICACIÓN` (ciudad, coords o pin Maps, ida/vuelta 2x), descuentos de fidelización (`--descuento waylet:0.10`, `--sin-descuentos`), `--ida-y-vuelta`, detección de peajes y `--sin-peajes` / `--con-peajes` (`&avoid=tolls` en salida Maps), filtros de marca (`--sin-low-cost`, `--solo-primeras-marcas`, `--marca`, `--excluir-marca`), `--verificar-desvio` y **EV multi-parada `0..N`** (`--ev`). |
| `peseta telco` | Optimizador combinatorio exacto (DP memoizado) entre **17 operadores (106 ofertas)** con filtrado de red dual, `--streaming`, `--incluir-historicas`, `--solo-un-operador` y simulador de permanencia (`--penalizacion-baja`, `--meses-permanencia`, `--penalizacion-fija`). |
| `peseta seguros` | Auditoría PDF con citas por página, `comparar` multirramo (`AUTO`/`HOME`/`HEALTH`/`LIFE`), `directorio` verificado de 14 aseguradoras y cartas (`baja`, `oposicion-subida` art. 22.3 LCS, `reclamacion-dgsfp`). |
| `peseta hipoteca` | Subcomandos `bonificaciones` (`2^k` exacto + `switch_off_after_year`), `amortizar` (cuota vs plazo + IRPF ahorro 5 tramos + LCCI) y `cambiar` (Euríbor 12M Banco de España + sensibilidad ±1 pp). |
| `peseta perfil` | Gestiona preferencias locales (hogar, combustión, EV y política MCP) en SQLite (CLI o pestaña `6 · Perfil` en TUI con `--tui`). |
| `peseta informe` | Consolida los análisis reales guardados en SQLite para los **6 verticales** en un único informe ejecutivo Markdown/JSON sin PII. |
| `peseta describe --json` | Inspecciona comandos, flags, defaults de perfil y los **14 JSON Schemas** versionados embebidos. |
| `peseta ayuda [COMANDO]` | Ayuda progresiva en español con formatos autodetectados y ejemplos. |

---

## Servidor MCP (`stdio`) — 17 tools tipadas

```bash
# Previsualizar sin modificar tu configuración existente
uvx peseta mcp config --target cursor --dry-run

# Arrancar el servidor MCP sobre transporte stdio estricto (logs a stderr)
uvx peseta mcp serve
```

Expone **17 tools** sobre `FastMCP` (`stdio`) envueltas en `McpToolResponse[T]` y filtradas por `assert_no_pii` (*fail-closed*):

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

Con `profile_mode` (`ask` / `use_saved` / `always` / `new`), si existe un perfil guardado con política `ask`, `luz`/`gas`/`ruta` piden confirmación previa (`action_required: "choose_profile_mode"`).

---

## Extra opcional `peseta[ai]` (PDFs sin QR y NER local)

El paquete base es ligero y no incluye dependencias de ML, NLP ni servidor. Para extraer facturas PDF sin QR o pólizas de seguros con redacción PII en 2 capas (Regex+checksum + NER local `Presidio`/`spaCy`):

```bash
uv tool install "peseta[ai]"
python -m spacy download es_core_news_md
```

Soporta BYOK (`OPENAI_API_KEY` con `OPENAI_BASE_URL`/`PESETA_AI_BASE_URL` opcional, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) o ejecución 100% local mediante `OLLAMA_HOST`. Si falta NER local al usar una API externa, el pipeline aborta en modo *fail-closed*.

---

## Enlaces útiles

- **Paquete base (`peseta-core`):** https://pypi.org/project/peseta-core/
- **Contratos JSON Schema (13 esquemas):** https://github.com/FabioBuron/peseta-cli/tree/main/docs/schemas
- **Benchmark EV 30 rutas España:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/EV_BENCHMARK_30_ROUTES.md
- **Self-hosting opcional VPS HTTPS (Coolify):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/DEPLOY_COOLIFY_HTTPS.md
- **Publicación PyPI OIDC:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/PYPI_TRUSTED_PUBLISHING.md
- **Benchmarks reproducibles:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/BENCHMARKS.md
- **Evals Golden Dataset:** https://github.com/FabioBuron/peseta-cli/blob/main/evals/RESULTS.md
- **Incidencias:** https://github.com/FabioBuron/peseta-cli/issues
