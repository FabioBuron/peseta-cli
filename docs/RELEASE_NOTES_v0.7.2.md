# Notas de lanzamiento — `peseta v0.7.2`

Fecha: `2026-12-26`

`peseta v0.7.2` acelera los motores principales y el arranque para agentes, corrige el sesgo estacional en autoconsumo solar con CSVs cortos, recorta los payloads MCP `compact` y endurece la ergonomía y privacidad en CLI, TUI y MCP.

## Novedades (`v0.7.1 -> v0.7.2`)

- **Rendimiento core y CLI (15 mejoras medidas en `docs/BENCHMARKS.md`):**
  - **Proyección de corredor 2D:** `1.287,85 ms` → **`61,62 ms`** (**`20,9×`**; `~22,6 ms` en escenario disperso) preservando paridad exacta con fuerza bruta.
  - **Fuel Multi-Stop DP:** `56,02 ms` → **`13,59 ms`** (**`4,1×`**), ranking por coste neto efectivo y propagación de `via_points` (`--pasando-por`) a las URLs individuales de cada parada.
  - **EV Multi-Stop DP:** `318,97 ms` → **`38,93 ms`** (**`8,2×`**) con reconstrucción exacta en `Decimal` y poda `min_suffix_price`.
  - **Electricidad 8.760 h × 8 tarifas:** `107,63 ms` → **`14,46 ms`** (**`7,4×`**, `0,00 €` de diferencia) en una sola pasada mediante `compare_tariffs_with_simulations`.
  - **Telco combinatorio (106 ofertas):** `4,35 ms` (`209 ops/s`) → **`1,46 ms` (`684 ops/s`, `3,3×`)**.
  - **Arranque y concurrencia CLI:** `peseta describe --json` sin Typer (`284,5 ms` → **`51,7 ms`**, **`5,5×`**), eliminación de cascada ansiosa de imports (`clients/errors.py`, `httpx` lazy, `TYPE_CHECKING`) y descargas paralelas seguras (`ThreadPoolExecutor(max_workers=2)`) en luz y calefacción.
  - **Redactor PII:** `assert_no_pii` sobre JSON limpio de 15 KB (`9,28 ms` → **`3,88 ms`**, **`2,4×`**; PII 2-pasos `+45,8%` `ops/s`) con resguardo Unicode (`U+0131`, `U+017F`, `U+212A`).
- **Precisión solar CTE 12 meses y batería virtual anual:**
  - Los CSVs de `< 330` días proyectan ahora el perfil horario observado (laborable/festivo) sobre las 12 curvas mensuales CTE con tope RD 244/2019 mensual y acumulación anual de excedentes en batería virtual (`jun7`: `-12,3%` → **`-0,2%`**, `dec7`: `-35,9%` → **`+0,3%`** frente a año completo; 8.760 h: `38,12 ms` → **`16,98 ms`**).
- **UX en español, TUI y MCP `compact`:**
  - Ayuda raíz limpia sin truncamientos `...` y errores Click/Typer en español con sugerencias difusas (`¿Quisiste decir 'luz'?`, `exit 2`, `stdout` vacío con `--json`).
  - Etiquetas territoriales legibles (`Península/Baleares`, `Canarias`, `Ceuta`, `Melilla`) en CLI, TUI e informes Markdown, y navegación `[`/`]` entre las 7 pestañas de la TUI.
  - Payloads MCP `compact` más ligeros (`tools/list`: **`18.665 B`**, `19/19` anotadas; `MCP demo calls`: **`-12,2%`**; `telco`: **`-44,5%`**; `heating`: **`-42,9%`**; `report`: **`-51,4%`**) y errores de validación en español con `redact_pii` + tope de 240 caracteres (sin URLs de `errors.pydantic.dev`).
- **Corrección `offer_id` duplicado/vacío:**
  - `compare_tariffs_with_simulations` devuelve las simulaciones alineadas por índice junto a `report.comparisons`, eliminando colisiones de `offer_id` y de permanencia.
- **Proxies de entorno en MITECO y `--no-input` global (QA ciego «simulacro Instinct» `0 P0 / 0 P1`):**
  - El cliente MITECO respeta `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` y `NO_PROXY` del entorno (manteniendo IPv4 directo cuando no hay proxy), permitiendo recuperación automática vía espejo GitHub o modo degradado limpio sin precios inventados.
  - `--no-input` se acepta globalmente en todos los subcomandos (`seguros franquicia`, `gas calefaccion`, etc.) y en los fast-paths (`describe --json`, `--help`), manteniendo el bloqueo de la TUI raíz (`exit 2`).
- **Benchmarks y verificación determinista:**
  - `scripts/bench_core.py --accuracy --strict-accuracy` cubre 8 cold-starts CLI, 15 motores core y 7 checks deterministas (`7/7 PASS`), sin *drift* en los 16 JSON Schemas y `0` PII.

## Comprobación rápida

```bash
uvx --no-cache --refresh peseta --version
uvx --no-cache --refresh peseta describe --json
uvx --no-cache --refresh peseta ruta "Palencia" "Madrid" --sin-peajes --json
uvx --no-cache --refresh peseta gas calefaccion --demo --json
uvx --no-cache --refresh peseta seguros franquicia --demo --json
uvx --no-cache --refresh peseta mcp serve
```
