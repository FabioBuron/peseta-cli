# `peseta-core`

Núcleo determinista al céntimo (`Decimal`), contratos **Pydantic v2**, reglas fiscales españolas y redacción PII *fail-closed* para [`peseta`](https://pypi.org/project/peseta/).

Sin dependencias de servidor, CLI, TUI, ML ni red: diseñado para embeberse directamente en CLIs, servidores MCP, APIs y suites de evaluación.

- **Repositorio:** https://github.com/FabioBuron/peseta-cli
- **CLI / TUI / MCP (`peseta`):** https://pypi.org/project/peseta/
- **Contratos JSON Schema (16 esquemas):** https://github.com/FabioBuron/peseta-cli/tree/main/docs/schemas
- **Benchmark EV España (30 rutas):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/EV_BENCHMARK_30_ROUTES.md
- **Arquitectura:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/ARCHITECTURE_DEEP_DIVE.md
- **Seguridad y privacidad:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/SECURITY_AUDIT.md
- **Incidencias:** https://github.com/FabioBuron/peseta-cli/issues
- **Licencia:** [MIT](https://github.com/FabioBuron/peseta-cli/blob/main/packages/core/LICENSE)

---

## Instalación

```bash
uv add peseta-core
# o con pip
pip install peseta-core
```

Requiere **Python >= 3.11** y distribuye marcador `py.typed` (compatible con `mypy --strict`).

---

## Módulos públicos

| Módulo | Responsabilidad |
| :--- | :--- |
| `peseta_core.cnmc` | Parser puro compartido de la API pública OpenAPI 3.0.1 de la CNMC (electricidad 2.0TD, ámbito territorial, excedentes solares, gas RL.1–RL.3 y TUR BOE), reutilizado por CLI local y servidor. |
| `peseta_core.electricity` | Calendario tarifario 2.0TD, parser QR oficial CNMC (`qr.py`), lectura de CSV horarios y cuartohorarios de Datadis (`datadis.py`) y simulador exacto PVPC vs mercado libre con autoconsumo RD 244/2019 y **batería virtual** (`simulator.py`). |
| `peseta_core.gas` | Parser QR oficial CNMC de gas (`qr.py`), modelos (`models.py`) y simulador TUR BOE vs mercado libre para `RL.1`/`RL.2`/`RL.3` (`simulator.py`). |
| `peseta_core.fuel` | Modelos y optimizador económico de paradas de repostaje en ruta (`optimizer.py`, `maps.py`, URLs multi-parada Google/Apple Maps). |
| `peseta_core.ev` | Modelos y optimizador **multi-parada `0..N`** de rutas para vehículo eléctrico (`models.py`, `optimizer.py`): curva de carga DC por tramos (`0–60/60–80/80–95/95–100%`), deduplicación colocalizada, DP exacto sobre DAG con verificador `Decimal` y política anti-parada gratuita. |
| `peseta_core.telco` | Modelos y optimizador combinatorio exacto por programación dinámica memoizada (`optimizer.py`) de fibra, fijo, hasta 10 líneas móviles y **streaming** entre **17 operadores (106 ofertas)** con guardia histórica (`is_historical`). |
| `peseta_core.insurance` | Comparador de pólizas y renovaciones multirramo `AUTO`/`HOME`/`HEALTH`/`LIFE` (`comparator.py`, `renewal.py`), reglas de preaviso legal art. 22.2/22.3 LCS (`legal.py`), generador de cartas de baja, oposición a subida y reclamación DGSFP (`cancellation.py`), directorio verificado de **14 aseguradoras** (`directory.py`) y verificación de *grounding* literal por página (`grounding.py`). |
| `peseta_core.mortgage` | Motor financiero puro `Decimal` (`models.py`, `calculator.py`): cuadro francés, TAE orientativa por bisección, 5 tramos IRPF del ahorro (19/21/23/27/30%), topes LCCI Ley 5/2019 (Art. 23 y Art. 23.6), `bonificaciones` (`2^k` exacto + `switch_off_after_year`), `amortizar` (cuota vs plazo + inversión alternativa neta de IRPF) y `cambiar` (sensibilidad Euríbor ±1 pp). |
| `peseta_core.fiscal` | Reglas fiscales españolas para luz y gas en **4 territorios** (Península, Baleares, Canarias IGIC, Ceuta/Melilla IPSI): impuesto eléctrico, IEH, alquiler de contador y bono social (`rules.py`, `gas_rules.py`). |
| `peseta_core.privacy` | Validadores por *checksum* (DNI/NIE mod-23, CIF, IBAN mod-97, CUPS mod-529, matrículas con lista de exclusión de unidades físicas, teléfonos y emails con allowlist SAC verificada) y redactor PII idempotente (`validators.py`, `redactor.py`). |
| `peseta_core.models` | *Envelope* genérico `McpToolResponse[T]` y contratos tipados compartidos (`mcp.py`). |
| `peseta_core.data` | Cargador de catálogos offline y datos demo (`loader.py`). |
| `peseta_core.maps_url` | Parser y validación anti-SSRF con *allowlist* estricta para URLs de Google Maps y Apple Maps. |
| `peseta_core.profile` | Modelo de preferencias locales del usuario (territorio, CP, bono social, vehículo combustión/EV, potencia). |
| `peseta_core.describe` | Introspección de comandos, flags y contratos JSON Schema versionados. |
| `peseta_core.reporting` | Generación del informe ejecutivo consolidado en Markdown/JSON para los **6 verticales** libre de PII. |

---

## Contratos clave

1. **Aritmética `Decimal` al céntimo:** todos los importes, potencias, consumos, impuestos, cuotas hipotecarias, franquicias y ahorros evitan coma flotante binaria (`float`) en los cálculos financieros.
2. **Contratos Pydantic v2 sin *drift*:** los modelos alimentan directamente los **16 JSON Schemas** exportados en https://github.com/FabioBuron/peseta-cli/tree/main/docs/schemas.
3. **Privacidad *fail-closed* (`peseta_core.privacy`):** `redact_pii` y `assert_no_pii` bloquean DNI/NIE, CIF, IBAN, CUPS completos en claro, matrículas, teléfonos y correos personales antes de persistir o emitir salidas para agentes y LLMs.

---

## Documentación adicional

- **Benchmarks deterministas:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/BENCHMARKS.md
- **Benchmark EV 30 rutas España:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/EV_BENCHMARK_30_ROUTES.md
- **Notas de lanzamiento (`v0.7.1`):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/RELEASE_NOTES_v0.7.1.md
- **Informe Hard Eval (`v0.3.1`):** https://github.com/FabioBuron/peseta-cli/blob/main/docs/HARD_EVAL_REPORT_v0.3.1.md
- **Changelog:** https://github.com/FabioBuron/peseta-cli/blob/main/CHANGELOG.md
- **Publicación PyPI OIDC:** https://github.com/FabioBuron/peseta-cli/blob/main/docs/PYPI_TRUSTED_PUBLISHING.md
