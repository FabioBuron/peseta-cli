# Notas de lanzamiento — `peseta v0.7.0`

Fecha: `2026-12-24`

`peseta v0.7.0` optimiza el presupuesto de contexto y la ergonomía conversacional del servidor MCP (`stdio`), añade anotaciones y prompts estándar, tolera entradas en español natural y endurece la accesibilidad CLI/TUI junto con correcciones de privacidad y precisión.

## Cambios (`v0.6.1 → v0.7.0`)

- **Optimización de contexto MCP:**
  - **`-28,8%` en `tools/list`** (`23.680 → 16.867 B`): las `17/17` tools incluyen `ToolAnnotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
  - **`-54,5%` en respuestas con `detail_level="compact"`** (`204.201 → 92.832 B` en 13 llamadas demo) y eliminación total de `structuredContent` duplicado (`0/13`).
  - **`_MCP_INSTRUCTIONS`** concisas (`523 B`), **`5` MCP Prompts** (`planificar_ruta`, `optimizar_luz`, `optimizar_telco`, `revisar_hipoteca`, `auditoria_hogar`) y **`peseta describe [COMANDO] --json --compact`** (`-51,1%` a `-90,6%`).
- **Flujo conversacional guiado y entradas tolerantes:**
  - Protocolo estructurado **`needs_input`** (`already_known`, `questions_for_user`, `never_ask_for`, `next_call_hint`) para evitar repreguntas y guiar flujos con perfil guardado o degradación.
  - Normalización tolerante de carburantes, niveles y miles españoles (`"gasolina 95"`, `"lleno"`, `"180.000 €"`, `"150k"`).
  - Enrutado automático de URLs de Google Maps pasadas directamente en `origin` o `destination` (con sanitización local anti-SSRF y cero PII).
- **Correcciones de privacidad, precisión y accesibilidad:**
  - Limpieza de calle antes de geocodificar con Photon.
  - Propagación de metadatos de peaje (`has_toll`, `toll_km`, `toll_roads`) en el caso de 1 parada dentro del motor multi-parada.
  - Etiquetado honesto `Degradado`/`Fallback`/`Referencia` en informes ejecutivos.
  - Filtro estricto en `lookup_insurer`.
  - Soporte `NO_COLOR=1`, `TERM=dumb` y `--no-color` con `0` escapes ANSI y `0` truncamientos `…` a 80 columnas, navegación por teclado `1..7` / `Tab` / `Shift+Tab` en TUI y ciclo de vida `stdio` limpio.

## Instalación / comprobación rápida

```bash
uvx --no-cache --refresh peseta --version
NO_COLOR=1 uvx --no-cache --refresh peseta telco --demo
uvx --no-cache --refresh peseta mcp serve
```
