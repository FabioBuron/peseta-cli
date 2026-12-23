# peseta

CLI y servidor MCP local para comparar tarifas y gastos en España sin API keys ni cuentas.

[![CI](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/ci.yml)
[![Security Audit](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/security.yml)
[![Release](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml/badge.svg)](https://github.com/FabioBuron/peseta-cli/actions/workflows/release.yml)
[![PyPI](https://img.shields.io/pypi/v/peseta.svg)](https://pypi.org/project/peseta/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

## Inicio rápido

Requiere Python 3.11+ y [`uv`](https://docs.astral.sh/uv/). También puedes instalarlo con `uv tool install peseta`.

```bash
# Interfaz de terminal interactiva (TUI)
uvx peseta

# Gasolineras cercanas considerando desvío y descuento
uvx peseta ruta cerca "Valladolid" --carburante G95E5 --descuento waylet:0.10

# Ruta desde un enlace de Google Maps evitando peajes
uvx peseta ruta "https://maps.app.goo.gl/ejemploRuta" --sin-peajes

# Comparativa eléctrica desde un CSV de Datadis o distribuidora
uvx peseta luz --csv consumo_datadis.csv

# Comparativa de fibra y móvil con penalización por permanencia
uvx peseta telco --fibra 600 --moviles 50,25 --importe-actual 55 --penalizacion-baja 90 --meses-permanencia 6
```

Añade `--demo` para usar datos de ejemplo sin red o `--json` para obtener salida estructurada en `stdout`.

## Comandos

| Comando | Función |
| :--- | :--- |
| `peseta luz` | Compara tarifas 2.0TD (PVPC y mercado libre), potencia P1/P2, solar y recarga EV doméstica. |
| `peseta gas` | Compara TUR (`RL.1`/`RL.2`/`RL.3`) y mercado libre desde QR CNMC, kWh o m³. |
| `peseta ruta` | Optimiza repostaje o recarga EV en ruta, búsquedas cercanas, peajes y enlaces de Maps. |
| `peseta telco` | Combina fibra, móvil y streaming entre operadores y evalúa permanencia. |
| `peseta seguros` | Compara renovaciones, directorio de aseguradoras, auditoría PDF y cartas art. 22 LCS / DGSFP. |
| `peseta hipoteca` | Analiza bonificaciones, amortización anticipada y cambio de hipoteca con Euríbor BdE. |
| `peseta informe` | Consolida en Markdown o JSON los últimos análisis guardados en local. |
| `peseta perfil` | Gestiona preferencias locales de hogar, vehículo y política MCP. |

Consulta `peseta <comando> --help` para ver todas las opciones o `peseta describe --json` para los esquemas de entrada y salida.

## Uso con agentes de IA (MCP)

Copia y pega este prompt en tu agente (Claude Code, Codex, Cursor, OpenCode, Gemini CLI) para que descargue y ejecute `peseta` por su cuenta sin clonar el repositorio ni pedir API keys:

```text
Usa `peseta` con `uvx peseta` (si falta `uv`, instálalo primero o usa `pipx run peseta`) para analizar mis gastos en España en local y sin API keys.
1. Consulta `uvx peseta describe --json` para ver los comandos y flags exactos, y ejecuta los análisis con `--json --no-input` (o conecta el servidor MCP `uvx peseta mcp serve`).
2. No inventes tarifas, peajes, impuestos, Euríbor ni precios: usa solo los datos devueltos por `peseta` e indica `source`, `degraded_mode` y `warnings` si existen.
3. Mantén los datos personales en local (sin copiar DNI, IBAN, CUPS completos, teléfonos ni direcciones).
4. Pregúntame por dónde empezar: luz, gas, ruta (combustión/EV), telco, seguros, hipoteca o informe.
```

Para conectarlo por MCP (`stdio`), arranca `uvx peseta mcp serve` o genera la configuración con `uvx peseta mcp config --target <claude|cursor|vscode|opencode> --dry-run`:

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

## Datos y privacidad

- Fuentes públicas consultadas desde tu equipo: CNMC (luz y gas), REE `apidatos.ree.es` (PVPC), MITECO (carburantes), REVE `mapareve.es` (recarga EV), Banco de España (Euríbor 12M) y Valhalla FOSSGIS / OpenStreetMap (rutas y geocodificación).
- Caché local y resúmenes anonimizados en `~/.local/share/peseta/peseta.db`, sin almacenar DNI, IBAN, CUPS completos, direcciones postales ni enlaces crudos de Maps.
- Los cálculos monetarios usan `Decimal` en local y pasan la comprobación `assert_no_pii` antes de emitir salidas.
- Para PDFs sin QR y pólizas de seguros existe el extra opcional `peseta[ai]`, que aplica redacción en dos capas (validadores deterministas y NER local con `Presidio`/`spaCy`) antes de consultar `OLLAMA_HOST` o una API configurada por el usuario.

## Documentación y licencia

- Repositorio: [github.com/FabioBuron/peseta-cli](https://github.com/FabioBuron/peseta-cli)
- Documentación técnica: [`docs/`](https://github.com/FabioBuron/peseta-cli/tree/main/docs)
- Resultados de evaluación: [`evals/RESULTS.md`](https://github.com/FabioBuron/peseta-cli/blob/main/evals/RESULTS.md)
- Historial de cambios: [`CHANGELOG.md`](https://github.com/FabioBuron/peseta-cli/blob/main/CHANGELOG.md)
- Paquete base: [`peseta-core`](https://pypi.org/project/peseta-core/)
- Extra opcional para PDFs sin QR: `uv tool install "peseta[ai]"` y `python -m spacy download es_core_news_md`

Licencia [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/cli/LICENSE).
