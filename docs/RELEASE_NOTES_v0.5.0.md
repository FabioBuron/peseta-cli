# Notas de lanzamiento — `peseta v0.5.0`

Fecha: `2026-12-23`

**`peseta v0.5.0` amplía el ecosistema 100% local-first a 6 verticales completos** (añadiendo **`hipoteca`** con Euríbor oficial del Banco de España), **rutas EV multi-parada `0..N`** con precios live de MITECO REVE, optimizador **`telco` + streaming** (106 ofertas / 17 operadores), **directorio verificado de 14 aseguradoras + art. 22.3 LCS / DGSFP**, **solar con batería virtual y recarga EV doméstica**, **`informe` real sobre SQLite v8 comprimido (`492 KiB`)** y un **cold-start `--help` un `62%` más rápido (`96 ms`)**.

---

## Aspectos destacados

- **Nuevo 6.º vertical `peseta hipoteca` (100% local-first):**
  - `bonificaciones`: evaluación exacta `2^k` de productos vinculados con análisis `switch_off_after_year`.
  - `amortizar`: comparativa cuota vs plazo, inversión alternativa neta de IRPF del ahorro en **5 tramos (`19/21/23/27/30%`)** y topes LCCI Ley 5/2019 (Art. 23 y Art. 23.6).
  - `cambiar`: subrogación/novación con **Euríbor 12M oficial del Banco de España** (`ti_1_7.csv`, serie `D_DNBAF172`, caché diaria de 24 h), modo `--offline` con override manual y sensibilidad ±1 pp.
  - Nueva pestaña TUI **`7 · Hipoteca`** (`docs/screenshots/mortgage.svg`), `mortgage.schema.json` (**13** JSON Schemas) y **3 nuevas tools MCP**.
- **Rutas EV multi-parada `0..N` + benchmark de 30 rutas en España:**
  - Curva de carga DC por tramos (`0–60/60–80/80–95/95–100%`), deduplicación colocalizada por operador, DP exacto sobre DAG con verificador `Decimal` y política anti-parada gratuita.
  - Tiling dinámico contra **MITECO REVE (`mapareve.es`)** (`<= 14` cajas, `<= 240` cargadores) con fallback Overpass, verificación multi-parada en Valhalla y enlaces multi-parada Google/Apple Maps.
  - Reproducible en `docs/EV_BENCHMARK_30_ROUTES.md`: **`30/30` rutas OK**, **`51/53` paradas `reve_live` (`96,2%`)**, `0` HTTP 429.
- **Optimizador `telco` ampliado (`106` ofertas, `17` operadores, `--streaming`):**
  - DP memoizado acelerado **`-42,8%` (`12,55 -> 7,18 ms`)**, optimización combinatoria de **streaming** (`--streaming netflix,prime,...`) y guardia histórica (`--incluir-historicas` para operadores descatalogados como Silbö).
- **Seguros multirramo, directorio de 14 aseguradoras y DGSFP:**
  - Alertas de renovación específicas en los 4 ramos (`AUTO`/`HOME`/`HEALTH`/`LIFE`), nuevo subcomando **`peseta seguros directorio --buscar`** con 14 aseguradoras verificadas y allowlist SAC en `redactor.py`, cartas art. 22.2/22.3 LCS y reclamación **DGSFP**.
- **Luz (PVPC insular + solar / batería virtual + recarga EV doméstica):**
  - 4 territorios fiscales (Península, Baleares, Canarias IGIC, Ceuta/Melilla IPSI), autoconsumo RD 244/2019 con **`--bateria-virtual`** (cuota ex-IVA, bloqueada en PVPC) y cruce doméstico **`--km-mensuales-ev`** en P3 valle con recálculo *apples-to-apples* de la factura base.
- **`peseta informe` real sobre SQLite v8 comprimido (`Z1`):**
  - Consolidación real sin `--demo` de los **6 verticales** en `peseta.db` con migración atómica `v7 -> v8` y compresión transparente `zlib` (`Z1`), manteniéndose en **`492 KiB` (`503.808 B`)** tras uso completo live (`< 1 MB`, `0` PII).
- **Cold-start `-62,2%` y ecosistema MCP/calidad:**
  - Imports estrictamente diferidos: `--version` **`13,5 ms`**, `--help` **`96,0 ms`**, `BAD_IMPORTS: []`.
  - **`15` tools MCP** sobre `stdio` (con `serverInfo.version` dinámico `0.5.0`, stdout limpio y `assert_no_pii` *fail-closed*).
  - **Cobertura `94,91%`** (`peseta_core` `97,89%`, `peseta_cli` `93,04%`, `peseta_server` `93,70%`) y **`0 P0 / 0 P1`** abiertos tras Blind Adversarial QA Ronda 2 y revisión cross-model.

---

## Instalación rápida (`uvx peseta`) o prompt para tu agente de IA

```bash
# Directo desde PyPI sin clonar ni configurar variables de entorno
uvx peseta --demo
uvx peseta luz --kwh-p1 85 --kwh-p2 95 --kwh-p3 140 --dias 30 --excedentes-kwh 60 --json
uvx peseta gas --kwh 460 --dias 60 --json
uvx peseta ruta "Palencia" "Madrid" --ev --bateria-kwh 60 --consumo-ev 17 --potencia-dc 150 --json
uvx peseta telco --fibra 600 --moviles 50,25 --sin-fijo --streaming netflix --json
uvx peseta seguros directorio --buscar mapfre --json
uvx peseta hipoteca bonificaciones --demo --json
uvx peseta informe --json
```

También incluye un **prompt listo para copiar y pegar en tu agente de IA** (Claude Code, Codex, Cursor, Antigravity, OpenCode, Gemini CLI…) al inicio de `README.md` y de la página de `peseta` en PyPI.

---

## Verificación

- Versiones sincronizadas a `0.5.0` en `pyproject.toml`, `packages/{core,cli,server}`, pin `peseta-core>=0.5.0,<0.6.0`, `__version__`, `User-Agent` dinámicos, `serverInfo.version` MCP y `uv.lock`.
- `13` JSON Schemas sin *drift* (`scripts/export_schemas.py` + `tests/unit/test_json_schemas.py`).
- `8` capturas SVG TUI deterministas sin PII en `docs/screenshots/` (incluyendo `mortgage.svg`).
- `ruff check --no-cache .`, `ruff format --check .` (`208` archivos) y `mypy --strict` (`103` archivos) en verde.
- Suite unitaria: **`514 passed, 36 deselected in 175.52s`** · Cobertura global: **`94,91%`** (`14.438/15.213` stmts; `peseta_core` `97,89%`, `peseta_cli` `93,04%`, `peseta_server` `93,70%`).
- Seguridad y empaquetado: `bandit -ll` (`36.348` LOC: **`0 High`, `0 Medium`**, `36 Low`, `0 #nosec`), `pip-audit --desc` (**`0 CVEs`**), `BASE_EXPORT_CLEAN=True`, `TREE_CLEAN=True`, `RelLinks=0`.
- Wheels `0.5.0`: `peseta-0.5.0-py3-none-any.whl` (`201.525 B`) y `peseta_core-0.5.0-py3-none-any.whl` (`159.433 B`) con `Metadata-Version: 2.5`, `License-Expression: MIT`, `Requires-Dist: peseta-core<0.6.0,>=0.5.0`, sin `file://` ni `@ ` y smoke `uvx --no-cache` → `peseta 0.5.0`.
- Cold-start (`.venv/bin/peseta`, 5 ejecuciones): `--version` **`14,3 ms` mediana** (`13,5–14,9 ms`), `--help` **`94,7 ms` mediana** (`88,6–101,9 ms`), `BAD_IMPORTS: []`.
