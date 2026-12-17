# SCOPING — `peseta`

> **Versión:** 1.0 (Diseño cerrado) | **Licencia:** Open Source | **Distribución:** `uvx peseta` / Docker Compose

---

## 1. Propósito y diferenciación

`peseta` es un auditor y optimizador *open source*, *local-first*, de gastos fijos, suministros y rutas en España con triple interfaz:
- **TUI interactiva (`Textual`)** con resumen anual y pestañas por vertical.
- **CLI scriptable (`Typer` + `--json`)** para automatizaciones y *scripts*.
- **Servidor MCP (`stdio`)** para agentes de IA con metadatos obligatorios de frescura, impuestos y supuestos.

**Diferenciación clave:** no es un *wrapper* de datos públicos crudos. El valor está en **cruzar datos privados locales** (consumos horarios/maxímetro, códigos QR de facturas, rutas reales, pólizas PDF) contra **datos oficiales y ofertas comerciales**, mediante motores 100% deterministas e IA quirúrgica validada con Evals.

---

## 2. Alcance cerrado por fases

| Fase | Vertical / Bloque | Entradas y fuentes | Capacidades y salidas clave |
| :--- | :--- | :--- | :--- |
| **Fase 1A** *(Vertical Slice)* | **Core + Electricidad 2.0TD** | QR CNMC (`tests/fixtures/qr/`, 6–8 variantes anonimizadas), CSV horario y maxímetro de Datadis, PVPC live (`apidatos.ree.es`), catálogo curado YAML/TOML. | Workspace `uv`, CLI `--json`, primera vista TUI (`Textual`), modo `--demo` offline. Simulación al céntimo (`Decimal`, `ROUND_HALF_UP`) con tabla fiscal por fecha, potencia óptima y redactor PII base. Cero IA en cálculos. |
| **Fase 1B** *(Rutas + VPS + MCP)* | **Carburantes + CNMC Live + VPS** | `--from`/`--to`/`--via` (Photon/Nominatim), `--url` Maps (*best-effort*), MITECO (+11.400 EESS), ingesta CNMC live con LKG. | Doble pasada real en autovía (PostGIS → `sources_to_targets` → 5× `/route` con `type: break`). Coste neto real, deep link + QR terminal. MCP `stdio` (cero PII) + `peseta mcp config`. VPS: PostGIS, FastAPI y Valhalla (`tiles` compilados offline sin elevación en `:ro`). |
| **Fase 2** *(IA + Evals)* | **Seguros PDF + Fallback Facturas** | Póliza actual PDF + 1–3 presupuestos (Coche, Hogar, Salud) y facturas PDF sin QR. | Extra `peseta[ai]` (NER local + BYOK/Ollama). Extracción `Pydantic` con cita literal y página, preaviso legal (art. 22 Ley 50/1980, 1 mes), tabla comparativa TUI, Golden Dataset anonimizado, `pytest -m evals` y Langfuse. |

---

## 3. Explícitamente fuera de v1

- **Diferido a v1.1:** vertical de **Gas natural** (peajes RL.1 / RL.2 / RL.3, tarifa regulada TUR, hidrocarburos y comparativa de mercado libre).
- **Fuera de alcance:** fibra/móvil, hipotecas, banca abierta / PSD2, *scraping* de tarificadores web de seguros, tarifas eléctricas no 2.0TD (ej. 3.0TD) e inferencia LLM en el VPS.

---

## 4. Principios y restricciones no negociables

- ***Local-first* y degradación elegante:** el SQLite privado permanece en local; si cae el VPS, el cliente hace *fallback* a `apidatos.ree.es`, MITECO directo, catálogo curado local y `ORS_API_KEY` (BYOK) opcional.
- **Cero IA en cálculos financieros/regulatorios:** facturas, desvíos kilométricos y plazos legales usan `Decimal` y reglas versionadas por fecha.
- **`uvx peseta` instantáneo vs. `peseta[ai]`:** la redacción PII por regex + *checksum* (DNI/NIE, CIF, IBAN mod-97, CUPS mod-529, matrícula) vive en el paquete base; el NER local (`Presidio`/`GLiNER`/`spaCy`) queda aislado en `peseta[ai]`.
- **Cero fugas de PII (*fail-closed*):** ninguna entidad detectada sale hacia LLMs externos ni aparece en respuestas del servidor MCP.
- **VPS de 10 GB RAM protegido:** los tiles de Valhalla (`spain-latest.osm.pbf`) se compilan offline en local (sin elevación/terreno) y se montan en el VPS como volumen `:ro`.
- **Calidad verificable:** CI determinista (`0 €`) en cada PR con *fixtures* reales de QR CNMC, y 4 *gates* en Evals de Fase 2 (`0,00 €` error numérico, `100%` fechas, `100%` *grounding* literal, `0` fugas PII).
