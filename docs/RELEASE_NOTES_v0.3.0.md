# Release Notes — `peseta v0.3.0` (Borrador en `v0.3-dev`)

> **Estado:** borrador listo para revisión y PR/merge hacia `main`. Aún **no** se ha creado el tag `v0.3.0` ni se ha alterado `v0.2.0`.

## Resumen

`peseta v0.3.0` completa la experiencia en español con autodetección inteligente, añade el comparador diario en vivo contra la API pública OpenAPI 3.0.1 de la CNMC (luz 2.0TD y gas natural), introduce el optimizador combinatorio de telecomunicaciones (`peseta telco` entre 11 operadores) y amplía seguros con comparativa interanual de renovaciones y cartas formales de baja conforme al art. 22 de la Ley 50/1980 (LCS).

## Novedades principales

1. **UX en español, perfil local y mapas anti-SSRF (`Bloque 1`):**
   - Comandos principales `luz`, `gas`, `ruta`, `telco`, `seguros`, `perfil`, `informe`, `describe` y `ayuda` (con alias ingleses ocultos `hidden=True`).
   - `peseta perfil` sobre SQLite (`user_version = 2 -> 4`) con cascada `flag CLI > perfil > fábrica`.
   - Parser puro de Google Maps y Apple Maps con *allowlist* estricta y seguimiento controlado de acortadores.
   - `peseta describe [COMANDO] --json` (índice `< 4.000` bytes) y `--no-input` automático fuera de TTY.
2. **QR de Gas CNMC + Worker diario en vivo (`Bloque 2`):**
   - `parse_cnmc_gas_qr` puro con validación `https` + `.cnmc.gob.es` y enmascarado de CUPS/CIF.
   - Worker CNMC en `peseta-server` (`07:00 Europe/Madrid`, *circuit breaker*, LKG) ingestando **128** ofertas eléctricas 2.0TD y **193** de gas en vivo.
   - Endpoints `GET /v1/electricity/tariffs` y `GET /v1/gas/tariffs?peaje=...` (`ETag`/`304`/TTL) y filtros CLI `--top`, `--sin-permanencia`, `--solo-regulada` y `--offline`.
3. **Optimizador combinatorio `peseta telco` (`Bloque 3`):**
   - 60 ofertas curadas de 11 operadores españoles (`O2`, `Digi`, `Lowi`, `Pepephone`, `Simyo`, `Finetwork`, `Jazztel`, `MásMóvil`, `Movistar`, `Orange`, `Vodafone`).
   - Comparativa exacta entre operador único y *split* multioperador (`0..10` líneas), 1er año con promos vs precio definitivo, endpoint `GET /v1/telco/catalog` y `docs/schemas/telco.schema.json`.
4. **Seguros interanual, baja art. 22 LCS e integración transversal (`Bloque 4`):**
   - `peseta seguros comparar` y `peseta seguros baja` (marcadores sin PII, aviso `fuera_de_plazo`, `validate_safe_output_path` y `exit 1` ante PII).
   - Informe consolidado `peseta informe --demo` (`2.163,50 EUR/año` en 5 verticales), **6 tools MCP `stdio`**, **5 pestañas TUI + 6 SVG** y **11 JSON Schemas** sin *drift*.

## Verificación observada en `v0.3-dev`

- `ruff check` / `ruff format --check` / `mypy --strict` (88 archivos): **0 errores**
- Unitarios offline + propiedades Hypothesis: **253 passed** (`peseta_core`: **96%+**, global: **93%**)
- Integración live PostGIS + Valhalla + CNMC + Telco (`127.0.0.1:8010`): **12 passed**
- Seguridad: `bandit -ll` (**0 High / 0 Medium**, `21.938` LOC), `pip-audit` (**0 CVEs**)
- Cold-start `.venv/bin/peseta`: `--version` **`17,6 ms`**, `--help` **`214,2 ms`**
- Paquete base (`uv export --package peseta --no-dev`): **`BASE_EXPORT_CLEAN=True`**
