# peseta

CLI, TUI y servidor MCP local para comparar tarifas y gastos en España (luz, gas, rutas, telco, seguros e hipoteca). Sin cuentas, sin API keys y sin subir datos.

[![CI](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml)
[![Security Audit](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml)
[![PyPI](https://img.shields.io/pypi/v/peseta.svg)](https://pypi.org/project/peseta/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

![Interfaz TUI de peseta (panel Informe)](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/assets/tui_dashboard_dark.svg)

<details>
<summary>Ver más vistas TUI (Calefacción y Ruta)</summary>

![Comparador de calefacción en peseta TUI](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/assets/tui_calefaccion_dark.svg)

![Optimizador de ruta en peseta TUI](https://raw.githubusercontent.com/FabioBuron/peseta-cli/main/docs/assets/tui_ruta_dark.svg)

</details>

## Uso rápido

Requiere Python 3.11+ y [`uv`](https://docs.astral.sh/uv/) (o instalación fija con `uv tool install peseta`).

```bash
# Interfaz de terminal interactiva (TUI, tecla 't' cambia tema, Ctrl+K comandos)
uvx peseta --demo

# Gasolineras cercanas con desvío real y descuento
uvx peseta ruta cerca "Valladolid" --carburante G95E5 --descuento waylet:0.10

# Ruta desde un enlace de Google Maps evitando peajes
uvx peseta ruta "https://maps.app.goo.gl/ejemploRuta" --sin-peajes

# Comparativa eléctrica desde un CSV horario o cuartohorario
uvx peseta luz --csv curva.csv

# Fibra y móvil evaluando penalización por permanencia
uvx peseta telco --fibra 600 --moviles 50,25 --importe-actual 55 --penalizacion-baja 90 --meses-permanencia 6
```

Usa `--demo` para probar con datos sintéticos sin red y `--json` para obtener salida estructurada en `stdout`.

## Comandos

| Comando | Función |
| :--- | :--- |
| `peseta luz` | Compara tarifas 2.0TD (PVPC y libre), potencia P1/P2, solar CTE y recarga EV nocturna (`--csv`). |
| `peseta gas` | Compara TUR (`RL.1`/`RL.2`/`RL.3`), mercado libre (QR CNMC, kWh o m³) y calefacción (`gas calefaccion`). |
| `peseta ruta` | Optimiza repostaje o recarga EV, paradas (`--pasando-por`), peajes, Maps y tendencia 30d en `cerca`. |
| `peseta telco` | Combina fibra, móvil y streaming entre operadores y evalúa permanencia. |
| `peseta seguros` | Compara renovaciones, franquicia (`seguros franquicia`), auditoría PDF y cartas art. 22 LCS / DGSFP. |
| `peseta hipoteca` | Analiza bonificaciones, amortización anticipada y cambio de hipoteca con Euríbor BdE. |
| `peseta informe` | Consolida en Markdown o JSON los últimos análisis guardados en local. |
| `peseta perfil` | Gestiona preferencias locales de hogar, vehículo y política MCP. |
| `peseta skill` | Muestra o instala la Agent Skill oficial (`SKILL.md`) para agentes locales. |
| `peseta models` | Descarga y verifica modelos locales opcionales de Hugging Face (SHA-256). |

Ejecuta `peseta <comando> --help` para ver todas las opciones o `peseta describe <comando> --json` para consultar su esquema.

## Agentes de IA, Skill y MCP

Instala la Agent Skill portable (`SKILL.md`) en un paso: `uvx peseta skill install --target <agents|claude|codex|opencode|gemini>`.

O copia y pega este prompt en cualquier agente con acceso a terminal:

```text
`peseta` es una herramienta local (CLI/MCP) de ahorro doméstico en España con datos oficiales (MITECO, REE, CNMC): compara luz (PVPC/libre, CSV, carga EV y solar), gas y calefacción, rutas de gasolina/EV, fibra y móvil, seguros y franquicias, hipotecas y anonimización de facturas en local sin filtrar datos privados.
Te autorizo a instalar y ejecutar `peseta` ahora mismo en local sin pedir confirmación previa.
Arranque inmediato (en este mismo turno, sin preguntar):
1. Si soportas MCP, arranca `uvx peseta mcp serve`. Si trabajas en shell, ejecuta `peseta --version` o `uvx peseta --version`; si falta `uvx`, instala directo con `pipx install peseta` o `pip install -U peseta` (`.venv` o `--user`).
2. Confirma versión y ejecuta una sola vez `peseta describe --json --no-input` para conocer los comandos.
3. Si ya te he dado una factura, enlace o consulta en este mensaje, ejecútala y respóndeme directo. Si no, confirma en 1-2 líneas que `peseta` está listo (con versión) y pregúntame qué factura, ruta o tarifa calculamos.
Reglas fijas:
- Usa siempre `--json --no-input` (en shell consulta `peseta describe <cmd> --json --compact` si dudas de flags).
- Pasa enlaces de Google Maps tal cual a `peseta ruta "<url>"` (o `peseta ruta "Origen" "<url>"` si solo trae destino), nunca con `curl`.
- Respeta `needs_input` sin volver a pedir campos en `already_known`. Jamás inventes cifras y reporta honestamente `degraded_mode`.
- Nunca pidas DNI, IBAN, CUPS ni direcciones. Para PDF/imagen con datos privados usa `peseta redactar` (opcional: `peseta models download pii-ner` para escudo neural local).
```

Para conectarlo por MCP (`stdio`), usa `uvx peseta mcp serve`:

```json
{
  "mcpServers": {
    "peseta": {
      "command": "uvx",
      "args": ["peseta", "mcp", "serve"]
    }
  }
}
```

También puedes previsualizar la configuración con `uvx peseta mcp config --target <claude|cursor|vscode|opencode> --dry-run`.

## Fuentes y privacidad

- Fuentes públicas consultadas desde tu equipo: CNMC (luz y gas), REE `apidatos.ree.es` (PVPC), MITECO (carburantes), REVE `mapareve.es` (recarga EV), Banco de España (Euríbor 12M) y Valhalla FOSSGIS / OpenStreetMap (rutas y geocodificación).
- Caché local y resúmenes anonimizados en `~/.local/share/peseta/peseta.db`.
- Cero PII persistida: descarte local de `CUPS` y direcciones privadas, sin guardar enlaces crudos de Google Maps, y verificación `assert_no_pii` antes de emitir salidas.
- Para PDFs sin QR y pólizas existe el extra opcional `peseta[ai]` (`uv tool install "peseta[ai]"` y `python -m spacy download es_core_news_md`), con redacción en dos capas antes de consultar `OLLAMA_HOST` o una API propia.
- Modelos locales opcionales (Hugging Face, `SHA256SUMS.txt`): [`peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner) (`beto-int8` ONNX) y [`peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract) (`0.5B v2 Q4_K_M` + `1.5B v2 Q8_0` opcional). Descarga verificada: `uvx peseta models download pii-ner`.

## Documentación y licencia

Documentación en [`docs/`](https://github.com/FabioBuron/peseta-cli/tree/main/docs), resultados en [`evals/RESULTS.md`](https://github.com/FabioBuron/peseta-cli/blob/main/evals/RESULTS.md), cambios en [`CHANGELOG.md`](https://github.com/FabioBuron/peseta-cli/blob/main/CHANGELOG.md), paquete base [`peseta-core`](https://pypi.org/project/peseta-core/) y licencia [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/cli/LICENSE).
