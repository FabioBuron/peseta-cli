# `peseta`

Auditor y optimizador **100% local-first** de gastos fijos, suministros y rutas en España. Funciona sin servidor propio, sin dominio y sin API keys desde el primer minuto: cruza tus datos privados reales (QR oficiales de la CNMC, CSV de Datadis, consumos de gas, rutas y pólizas PDF) con APIs públicas oficiales mediante **motores deterministas al céntimo (`Decimal`)**, privacidad *fail-closed* y salida JSON tipada para humanos y agentes.

- **Repositorio:** https://github.com/FabioBuron/peseta-cli
- **Notas de lanzamiento (`v0.4.0`):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/RELEASE_NOTES_v0.4.0.md
- **Documentación y arquitectura:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/ARCHITECTURE_DEEP_DIVE.md
- **Seguridad y privacidad:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/SECURITY_AUDIT.md
- **Licencia:** [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/cli/LICENSE)

---

## Inicio rápido (`uvx peseta`, sin claves ni servidor)

```bash
# Ejecutar la TUI interactiva con datos reales o demo offline
uvx peseta --demo

# Simular directamente con datos vivos oficiales (sin env vars)
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --dias 30
uvx peseta gas --kwh 460 --dias 60
uvx peseta ruta "Palencia" "Madrid" --carburante G95E5 --litros 45 --verificar-desvio
uvx peseta telco --fibra 600 --moviles 50,25,10 --sin-fijo
uvx peseta seguros baja --vencimiento 2027-06-30

# Salida JSON determinista por vertical (apta para scripts y agentes)
uvx peseta luz --demo --json
uvx peseta informe --demo --json
```

Atajos en la TUI (`Textual`): `1` Luz · `2` Ruta · `3` Seguros · `4` Gas · `5` Telco · `6` Perfil · `r` vista compacta/detallada · `?` ayuda y estado del entorno · `q` salir.

---

## Arquitectura 100% Local-First y SQLite liviano

- **`luz` y `gas`**: precios horarios PVPC reales de `apidatos.ree.es` + ofertas reales y **TUR BOE** desde la API pública de la **CNMC** (1 descarga compartida cada 24 h, `catalog_source: "cnmc_live"`, `degraded_mode: false`). Desactivable con `PESETA_CNMC_LIVE=off`.
- **`ruta`**: **Valhalla FOSSGIS** (`1` llamada `/route`), **Photon** en paralelo y **MITECO `FiltroProvinciaProducto`** descargando solo las provincias del corredor (`~1,5 s` frío / `~0,7 s` caliente; atribución © OpenStreetMap contributors). Con **`--verificar-desvio`**, ejecuta **Branch-and-Bound exacto** (parada temprana por cota inferior, `2–6` llamadas / `4,16` de media, óptimo global demostrado en `84%` de las rutas).
- **`telco` y `seguros`**: optimización combinatoria exacta (DP memoizado) de 11 operadores con filtrado estricto de red dual y cartas de baja art. 22.2/22.3 LCS, 100% en local.
- **SQLite v6 autogestionado:** `PRAGMA auto_vacuum = INCREMENTAL`, JSON compacto, coordenadas a 5 decimales, TTL y topes automáticos (`~660 KB` en uso habitual).

---

## Capturas de la TUI (`--demo`, `120×36`)

| Pestaña | Vista |
| :--- | :--- |
| **1 · Luz (2.0TD)** | ![TUI Electricidad 2.0TD](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/electricity.svg) |
| **2 · Ruta (Carburantes)** | ![TUI Carburantes en ruta](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/fuel.svg) |
| **3 · Seguros (art. 22 LCS)** | ![TUI Seguros](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/insurance.svg) |
| **4 · Gas Natural (TUR/RL)** | ![TUI Gas Natural](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/gas.svg) |
| **5 · Telco (Fibra + Móvil + Fijo)** | ![TUI Telco](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/telco.svg) |
| **6 · Perfil (Preferencias locales)** | ![TUI Perfil](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/profile.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/help_modal.svg) |

---

## Verticales y comandos principales

Todos los comandos analíticos aceptan `--json` (JSON estricto en `stdout` validado con Pydantic v2 y verificado contra PII) y `--no-input`. Los alias en inglés de `v0.2.0` se mantienen ocultos (`hidden=True`) por compatibilidad.

| Comando | Qué resuelve |
| :--- | :--- |
| `peseta luz` | Compara PVPC horario y mercado libre 2.0TD (`cnmc_live`) al céntimo, fiscalidad por territorio (Península, Baleares, Canarias, Ceuta/Melilla), bono social y potencia óptima (QR CNMC, CSV Datadis o PDF con `peseta[ai]`). |
| `peseta gas` | QR oficial CNMC de gas, conversión `m³ → kWh`, TUR BOE (`RL.1`/`RL.2`/`RL.3`), IEH, contador e impuestos frente a mercado libre (`cnmc_live`). |
| `peseta ruta` | Optimiza repostaje en ruta (Valhalla público + Photon + MITECO provincial) con heurística en vías rápidas divididas, `--verificar-desvio` (Branch-and-Bound, máx. 5) y protección anti-SSRF para URLs de Maps. |
| `peseta telco` | Optimizador combinatorio exacto (programación dinámica memoizada) de fibra, fijo y hasta 10 líneas móviles entre 11 operadores, con filtrado de red dual (`--red`, `--excluir-red`). |
| `peseta seguros` | Auditoría de pólizas PDF con citas literales por página, comparativa de renovaciones (`peseta seguros comparar` PDF/JSON) y carta de baja art. 22.2/22.3 LCS (`peseta seguros baja --fecha-aviso`). |
| `peseta perfil` | Gestiona preferencias locales y política MCP en SQLite (CLI o pestaña `6 · Perfil` en TUI con `--tui`). |
| `peseta informe` | Consolida el ahorro estimado en un único informe ejecutivo Markdown/JSON sin PII. |
| `peseta describe --json` | Inspecciona comandos, flags, defaults de perfil y los **11 JSON Schemas** versionados embebidos. |
| `peseta ayuda [COMANDO]` | Ayuda progresiva en español con formatos autodetectados y ejemplos. |

---

## Servidor MCP (`stdio`) — 10 tools tipadas

```bash
# Previsualizar sin modificar tu configuración existente
uvx peseta mcp config --target cursor --dry-run

# Arrancar el servidor MCP sobre transporte stdio estricto (logs a stderr)
uvx peseta mcp serve
```

Expone **10 tools** sobre `FastMCP` (`stdio`) envueltas en `McpToolResponse[T]` y filtradas por `assert_no_pii` (*fail-closed*):

1. `simulate_electricity_20td`
2. `simulate_gas_tur`
3. `optimize_fuel_route` (incluye `verify_detour` Branch-and-Bound)
4. `optimize_telco_bundle`
5. `audit_insurance_policies`
6. `compare_insurance_renewals`
7. `generate_cancellation_letter`
8. `get_user_profile`
9. `save_user_profile`
10. `reset_user_profile`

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
- **Contratos JSON Schema (11 esquemas):** https://github.com/FabioBuron/peseta-cli/tree/main/docs/schemas
- **Self-hosting opcional VPS HTTPS (Coolify):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/DEPLOY_COOLIFY_HTTPS.md
- **Publicación PyPI OIDC:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/PYPI_TRUSTED_PUBLISHING.md
- **Benchmarks reproducibles:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/BENCHMARKS.md
- **Evals Golden Dataset:** https://github.com/FabioBuron/peseta-cli/blob/main/evals/RESULTS.md
- **Incidencias:** https://github.com/FabioBuron/peseta-cli/issues
