# `peseta`

Auditor y optimizador **local-first** de gastos fijos, suministros y rutas en España. Cruza tus datos privados reales (QR oficiales de la CNMC, CSV de Datadis, consumos de gas, enlaces de mapas y pólizas PDF) con reglas fiscales y tarifas oficiales mediante **motores deterministas al céntimo (`Decimal`)**, privacidad *fail-closed* y salida JSON tipada para humanos y agentes.

- **Repositorio:** https://github.com/FabioBuron/peseta-cli
- **Documentación y arquitectura:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/ARCHITECTURE_DEEP_DIVE.md
- **Notas y evaluación (`v0.3.1`):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/HARD_EVAL_REPORT_v0.3.1.md
- **Seguridad y privacidad:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/SECURITY_AUDIT.md
- **Licencia:** [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/cli/LICENSE)

---

## Inicio rápido (`--demo` 100% offline)

```bash
# Ejecutar la TUI interactiva sin clonar ni configurar claves
uvx peseta --demo

# Salida JSON determinista por vertical (apta para scripts y agentes)
uvx peseta luz --demo --json
uvx peseta gas --demo --json
uvx peseta ruta --demo --json
uvx peseta telco --demo --json
uvx peseta seguros --demo --json
uvx peseta informe --demo --json
```

Atajos en la TUI (`Textual`): `1` Luz · `2` Ruta · `3` Seguros · `4` Gas · `5` Telco · `r` vista compacta/detallada · `?` ayuda y estado del entorno · `q` salir.

---

## Capturas de la TUI (`--demo`, `120×36`)

| Pestaña | Vista |
| :--- | :--- |
| **1 · Luz (2.0TD)** | ![TUI Electricidad 2.0TD](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/electricity.svg) |
| **2 · Ruta (Carburantes)** | ![TUI Carburantes en ruta](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/fuel.svg) |
| **3 · Seguros (art. 22 LCS)** | ![TUI Seguros](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/insurance.svg) |
| **4 · Gas Natural (TUR/RL)** | ![TUI Gas Natural](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/gas.svg) |
| **5 · Telco (Fibra + Móvil + Fijo)** | ![TUI Telco](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/telco.svg) |
| **? · Modal de Ayuda y Entorno** | ![TUI Modal de Ayuda](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/screenshots/help_modal.svg) |

---

## Verticales y comandos principales

Todos los comandos analíticos aceptan `--json` (JSON estricto en `stdout` validado con Pydantic v2 y verificado contra PII) y `--no-input`. Los alias en inglés de `v0.2.0` se mantienen ocultos (`hidden=True`) por compatibilidad.

| Comando | Qué resuelve |
| :--- | :--- |
| `peseta luz` | Compara PVPC horario y mercado libre 2.0TD al céntimo, fiscalidad por territorio (Península, Baleares, Canarias, Ceuta/Melilla), bono social y potencia óptima (QR CNMC, CSV Datadis o PDF con `peseta[ai]`). |
| `peseta gas` | QR oficial CNMC de gas, conversión `m³ → kWh`, TUR BOE (`RL.1`/`RL.2`/`RL.3`), IEH, contador e impuestos frente a mercado libre. |
| `peseta ruta` | Optimiza el repostaje considerando desvío real, autonomía y sentido de marcha (origen/destino o enlaces Google Maps / Apple Maps con protección anti-SSRF). |
| `peseta telco` | Optimizador combinatorio exacto (programación dinámica memoizada) de fibra, fijo y hasta 10 líneas móviles entre 11 operadores. |
| `peseta seguros` | Auditoría de pólizas PDF con citas literales por página, comparativa de renovaciones (`peseta seguros comparar`) y carta de baja art. 22 LCS (`peseta seguros baja`). |
| `peseta perfil` | Gestiona preferencias locales en SQLite (territorio, código postal, bono social, vehículo y potencia). |
| `peseta informe` | Consolida el ahorro estimado en un único informe ejecutivo Markdown/JSON sin PII. |
| `peseta describe --json` | Inspecciona comandos, flags, defaults de perfil y los **11 JSON Schemas** versionados embebidos. |
| `peseta ayuda [COMANDO]` | Ayuda progresiva en español con formatos autodetectados y ejemplos. |

---

## Servidor MCP (`stdio`) — 6 tools tipadas

```bash
# Previsualizar sin modificar tu configuración existente
uvx peseta mcp config --target cursor --dry-run

# Arrancar el servidor MCP sobre transporte stdio estricto (logs a stderr)
uvx peseta mcp serve
```

Expone **6 tools** sobre `FastMCP` (`stdio`) envueltas en `McpToolResponse[T]` y filtradas por `assert_no_pii` (*fail-closed*):

1. `simulate_electricity_20td`
2. `simulate_gas_tur`
3. `optimize_fuel_route`
4. `optimize_telco_bundle`
5. `audit_insurance_policies`
6. `compare_insurance_renewals`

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
- **Despliegue VPS HTTPS (Coolify):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/DEPLOY_COOLIFY_HTTPS.md
- **Publicación PyPI OIDC:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/PYPI_TRUSTED_PUBLISHING.md
- **Benchmarks reproducibles:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/BENCHMARKS.md
- **Evals Golden Dataset:** https://github.com/FabioBuron/peseta-cli/blob/main/evals/RESULTS.md
- **Incidencias:** https://github.com/FabioBuron/peseta-cli/issues
