# Notas de lanzamiento — `peseta v0.7.1`

Fecha: `2026-12-25`

`peseta v0.7.1` consolida mejoras de rendimiento, resiliencia local/cloud y cuatro utilidades diarias de alto valor en gas, luz, rutas y seguros, todo en aritmética exacta `Decimal`, local-first y con cero PII.

## Novedades (`v0.7.0 -> v0.7.1`)

- **Hardening y rendimiento:**
  - Arranque de `peseta --help` reducido a `~22 ms` (`-76%`) y `--version` en `~13 ms`.
  - Recuperación automática de SQLite corrupto o de solo lectura con `busy_timeout` reforzado.
  - Cierre de los 12 hallazgos P2 MCP pendientes y protección frente a decimales extremos (`InvalidOperation` -> `exit 2` / `INVALID_INPUT`).
  - Espejo diario de respaldo del feed público MITECO en GitHub (`data-miteco-latest`, `miteco_snapshot.json.gz < 1 MB`, cero PII) para entornos cloud con acceso restringido a `sedeaplicaciones.minetur.gob.es`.
- **Nuevas utilidades diarias:**
  - **`peseta gas calefaccion` / `compare_heating_systems`:** compara coste anual real (energía, fijo e impuestos) entre gas natural (TUR/libre), aerotermia (SCOP por zona CTE A-E o `--scop`), radiadores/acumuladores valle P3 y gasóleo C con cálculo de *payback* y aviso explícito para Canarias/Ceuta/Melilla.
  - **Simulador EV nocturno y solar CTE en `peseta luz --csv` / `analyze_electricity_csv`:** modela recarga EV en valle P3 (`00:00-08:00`) incorporando su impacto real en potencia `P2` (sin contradecir la recomendación general de potencia ni tocar `P1`) y autoconsumo solar determinista CTE DB-HE4 (zonas I-V, batería física opcional, batería virtual comercial y *payback*).
  - **Histórico local 30d + `--pasando-por` en `peseta ruta`:** tabla compacta `fuel_price_history` (`v11 -> v12`, poda a 30 días, tope 8.000 filas, tendencia `"barata hoy"`/`"en media"`/`"cara hoy"` con >=3 días) y paradas intermedias repetibles `--pasando-por` / `via_points` (máx. 3, anti-SSRF, caché aislada, compatibles con `--sin-peajes`, `--ev` y DP multi-parada).
  - **`peseta seguros franquicia` / `analyze_insurance_deductible`:** análisis determinista 100% offline entre todo riesgo sin franquicia, con franquicia y terceros ampliado, con equilibrio en años/meses sin parte culpable, alerta de valor venal (`>= 12%`) y escenarios `1/3/5` años x `0/1/2` partes.
- **MCP y calidad:**
  - **`19/19` tools MCP anotadas** (`0` `structuredContent` duplicado), `needs_input` en `optimize_telco_bundle {}` y soporte de `mobile_lines` como lista o texto.
  - **`16` JSON Schemas** exportados sin *drift*, **`653` tests** (`~94%` de cobertura global), `0` escapes ANSI con `NO_COLOR=1`, `0` truncamientos `…` a 80 columnas y `0` fugas PII (`assert_no_pii`).
  - Validado con 2 rondas de QA ciego conversacional de 25 escenarios (`0 P0 / 0 P1`).

## Comprobación rápida

```bash
uvx --no-cache --refresh peseta --version
uvx --no-cache --refresh peseta gas calefaccion --demo
uvx --no-cache --refresh peseta seguros franquicia --demo
uvx --no-cache --refresh peseta mcp serve
```
