# Reporte Nocturno `peseta v0.7.2` — Daily Power-Ups y QA Ciego

Fecha de cierre: `2026-12-25`
Rama activa: `feat/v0.7.2-daily-powerups`
Rama base: `feat/v0.7.1-hardening-and-cloud-fallback` (`8eea07c`)
Rama `main`: intacta en `3225ac9`

## 1. Resumen ejecutivo y trazabilidad Git

Campaña autónoma ejecutada de principio a fin en local cumpliendo todas las restricciones de aislamiento:

- **Sin `git push`**, **sin tags**, **sin PRs**, **sin bump de versión** en `pyproject.toml` (permanece en `0.7.0`) y **sin publicación en PyPI**.
- **`0` cambios en Docker o servicios del VPS** y **`0` dependencias pesadas o APIs externas nuevas**.
- **Aritmética financiera estricta en `Decimal`**, `BASE_EXPORT_CLEAN=True`, `BAD_IMPORTS: []` y `peseta.db < 1 MB`.

### Commits en `feat/v0.7.2-daily-powerups` (sobre `8eea07c`)

| Commit | Fase | Descripción |
| :--- | :--- | :--- |
| `d87e3a7` | Fase 1 | `feat(gas): add heating systems cost and payback comparator (TUR gas vs aerotermia vs electric vs heating oil)` |
| `bf1d1f9` | Fase 2 | `feat(energy): add hourly CSV EV P2-impact and CTE solar self-consumption simulator` |
| `cda89dd` | Fase 3 | `feat(fuel,ev): add bounded local 30d station price history trend and --pasando-por waypoints` |
| `53645ac` | Fase 4 | `feat(insurance): add deductible and comprehensive vs third-party break-even analyzer` |
| `6b59482` | Fase 5 | `test,docs(v0.7.2): add full powerups test suite, schemas and context audit` |
| `7783c20` | Fase 6 | `fix(v0.7.2): resolve Round 1 blind QA P1 and P2 UX findings` |
| *(final)* | Fase 6 | `docs(v0.7.2): add overnight campaign report and 2-round blind QA results` |

## 2. Las 4 novedades implementadas y salidas reales verificadas

Todas las muestras se capturaron en un `$TMP_HOME` aislado (`NO_COLOR=1`, `COLUMNS=80`, eliminado al finalizar) con `0` escapes ANSI, `0` truncamientos `…` y `max_col <= 80`.

### 2.1 Comparador de calefacción (`peseta gas calefaccion` / `compare_heating_systems`)

- Motor puro `Decimal` en `packages/core/src/peseta_core/gas/heating.py` + esquema `docs/schemas/heating.schema.json`.
- Compara gas natural (TUR/libre), aerotermia (SCOP por zona CTE A-E o `--scop`), radiadores/acumuladores valle P3 y gasóleo C con cálculo de ahorro anual y *payback*.
- En Canarias, Ceuta y Melilla añade aviso explícito indicando que el gas canalizado TUR es solo una referencia teórica.

```text
Comparativa de calefacción (coste anual real)
Demanda: 7380 kWh/año (90 m²) · Zona CTE: D · Aislamiento: medio · Territorio: 
Península/Baleares
Catálogos: gas=demo, luz=demo · Peaje gas: RL2
                         Sistemas comparados (EUR/año)                          
┏━━━┳━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━━━━┳━━━━━━━━┓
┃ # ┃ Sistema               ┃ Rend. ┃ Energía ┃ Fijo ┃ Imp. ┃   Total ┃ Ahorro ┃
┡━━━╇━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━╇━━━━━━╇━━━━━━╇━━━━━━━━━╇━━━━━━━━┩
│ 1 │ Aerotermia / bomba de │  3.30 │     264 │   36 │   81 │  381.04 │   +617 │
│   │ calor                 │       │         │      │      │         │        │
│ 2 │ Caldera de gas        │  0.92 │     405 │  107 │  130 │  641.86 │   +357 │
│   │ natural               │       │         │      │      │         │        │
│ 3 │ Caldera de gasóleo C  │  0.85 │     825 │    0 │  173 │  998.48 │     +0 │
│ 4 │ Radiadores eléctricos │  1.00 │     871 │   54 │  251 │ 1175.70 │   -177 │
└───┴───────────────────────┴───────┴─────────┴──────┴──────┴─────────┴────────┘
Más barata: Aerotermia / bomba de calor (381.04 EUR/año · 0.0516 EUR/kWh 
térmico)
Payback: Cambiar a Aerotermia / bomba de calor ahorra 617.44 EUR/año y amortiza 
8500.00 EUR en 13.8 años.
```

### 2.2 Simulador EV valle P3 y solar CTE sobre CSV horario (`peseta luz --csv` / `analyze_electricity_csv`)

- Motor offline `Decimal` en `packages/core/src/peseta_core/energy/solar_ev_sim.py` + `docs/schemas/electricity.schema.json` actualizado.
- Inyecta recarga EV nocturna (`00:00-08:00`) priorizando las horas de menor carga base, incorpora el pico P2 resultante en `optimize_contracted_power` (tras el fix F2, sin contradicción entre recomendación general y bloque EV) y modela autoconsumo solar determinista CTE DB-HE4 (zonas I-V, batería física opcional, batería virtual comercial y *payback*).

```text
Potencia: 4.6/3.45 kW → 1.3/4.7 kW (confianza: orientativo, ahorro estimado: 
108.41 EUR/año)
Ahorro anual combinado: Tarifa 141.83 EUR + Potencia (orientativo) 108.41 EUR = 
250.24 EUR/año
Optimización de Potencia P1/P2
  Origen: datadis (horario 60m, margen 15.0%) · Acción: Ajustar P1/P2
  Picos: P1 1.10 kW · P2 4.05 kW · Rec.: 1.3/4.7 kW
  Coste cambio (RD 1955/2000): 15.43 EUR · Impacto: +108.41 EUR/año · 
Amortización: 1.7 meses
  Base potencia: TotalEnergies — Programa Tu Ahorro 3P (27.80/5.20 €/kW·año) (en
tarifa regulada PVPC: +111.63 EUR/año)
Recarga EV doméstica añadida en P3 valle: +58.33 kWh
EV valle P3 (3.7 kW): pico P2 1.10 -> 4.05 kW (Conviene subir P2 en +0.85 kW 
(hasta 4.30 kW, ~5.62 EUR/año imp. incl.) sin tocar P1.)
Coste por 100 km: casa P3 1.90 EUR · rápida pública 9.35 EUR · gasolina 10.08 
EUR
Solar CTE zona IV (4.00 kWp): autoconsumo 65 kWh (44.9%), cobertura 49.0%, 
excedentes 98 kWh
Ahorro solar est.: 1175.82 EUR/año · Payback: 5.1 años
Aviso: Ahorro solar anualizado linealmente desde 7 día(s) del CSV; para máxima 
precisión usa un CSV de 12 meses.
```

### 2.3 Histórico local 30d de gasolineras y `--pasando-por` (`peseta ruta` / `peseta ruta cerca`)

- Migración atómica SQLite `v11 -> v12` en `packages/cli/src/peseta_cli/storage/db.py` creando `fuel_price_history` con poda automática a `30` días y tope duro de `8.000` filas (`peseta.db` medido: `212.992 B` / `258.152 B` con WAL+SHM en la prueba real).
- Flag repetible `--pasando-por` / `via_points` (máx. `3`, anti-SSRF, caché aislada en `cache_routes`, compatible con `--sin-peajes`, `--ev` y DP multi-parada).

Salida real live (`peseta ruta "Madrid" "Palencia" --pasando-por "Burgos" --sin-peajes --sin-qr`):

```text
Madrid, Comunidad de Madrid → Palencia, Castilla y León
Combustible: G95E5 · Litros: 40 L · Ruta base: 333.23 km (216.2 min) · Media 
corredor: 1.482 EUR/L
Peajes: evitados (use_tolls=0) · Enlaces Maps incluyen avoid=tolls.
Pasando por: Burgos, Castilla y León
                Paradas recomendadas por coste neto real                
┏━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━┓
┃ # ┃ Estación  ┃ Loc.            ┃   €/L ┃   +km/m ┃   Neto ┃  Ahorro ┃
┡━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━┩
│ 1 │ PETROPRIX │ Aranda de Duero │ 1.219 │ +2.7/5m │ 48.98€ │ +10.30€ │
│ 2 │ BALLENOIL │ Aranda de Duero │ 1.219 │ +3.5/6m │ 49.04€ │ +10.24€ │
│ 3 │ ALCAMPO   │ Aranda de Duero │ 1.219 │ +4.7/7m │ 49.13€ │ +10.15€ │
│ 4 │ BALLENOIL │ Burgos          │ 1.259 │ +0.1/2m │ 50.37€ │  +8.91€ │
│ 5 │ BALLENOIL │ Burgos          │ 1.259 │ +3.9/6m │ 50.68€ │  +8.60€ │
└───┴───────────┴─────────────────┴───────┴─────────┴────────┴─────────┘
Parada óptima: PETROPRIX (Aranda de Duero) · Coste neto 48.98 EUR · Ahorro 
+10.30 EUR
Google Maps: 
https://www.google.com/maps/dir/?api=1&origin=40.416782%2C-3.703507&destination=
41.995157%2C-4.544268&travelmode=driving&waypoints=41.665556%2C-3.710611%7C42.34
4850%2C-3.681248&avoid=tolls
Apple Maps:  
https://maps.apple.com/?saddr=40.416782%2C-3.703507&daddr=41.665556%2C-3.710611+
to:42.344850%2C-3.681248+to:41.995157%2C-4.544268&dirflg=d&avoid=tolls
```

Salida real live con histórico local de 3 días (`peseta ruta cerca "Palencia" --carburante G95E5`):

```text
Gasolineras cerca de Palencia, Castilla y León (radio 10.0 km · G95E5 · 45 L · 
ida y vuelta (2x))
                 Top gasolineras (23 en radio)                 
┏━━━┳━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━┳━━━━━━━━┳━━━━━━━━┓
┃ # ┃ Estación / Loc.       ┃ Poste ┃   +km ┃   Neto ┃ Ahorro ┃
┡━━━╇━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━╇━━━━━━━━╇━━━━━━━━┩
│ 1 │ BEROIL (Palencia)     │ 1.299 │ +10.9 │ 59.38€ │ +5.06€ │
│ 2 │ BALLENOIL (Palencia)  │ 1.339 │  +5.9 │ 60.77€ │ +3.67€ │
│ 3 │ GASEXPRESS (Palencia) │ 1.339 │  +7.2 │ 60.89€ │ +3.55€ │
│ 4 │ PLENERGY (Palencia)   │ 1.339 │  +7.7 │ 60.93€ │ +3.51€ │
│ 5 │ BALLENOIL (Palencia)  │ 1.339 │  +7.8 │ 60.94€ │ +3.50€ │
└───┴───────────────────────┴───────┴───────┴────────┴────────┘
Mejor opción: BEROIL (1.299 €/L) · Neto 59.38 EUR · Ahorro +5.06 EUR
Tendencia local:
  #1 BEROIL: barata hoy (-0.053 vs media 30d 1.352, 7d 1.352, 3d)
```

### 2.4 Calculadora de franquicia y todo riesgo vs terceros (`peseta seguros franquicia` / `analyze_insurance_deductible`)

- Motor puro `Decimal` 100% offline en `packages/core/src/peseta_core/insurance/deductible.py` + `docs/schemas/insurance_deductible.schema.json`.
- Evalúa ahorro anual, equilibrio sin siniestro culpable, alerta de valor venal (`>= 12%`) y matriz determinista `1/3/5` años x `0/1/2` partes culpables sin inventar probabilidades.

```text
Seguros - Franquicia y todo riesgo vs terceros
Todo riesgo: 820.00 EUR · Franquicia: 490.00 EUR (+300/parte) · Terceros: 260.00
EUR/año
Ahorro franquicia vs TR: +330.00 EUR/año · Equilibrio: 0.91 años (~11 meses)
Valor venal: 5500 EUR · TR=14.9% / Franq=8.9%
               Coste acumulado (EUR)                
┏━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━━━━━┳━━━━━━━━┳━━━━━━━┓
┃ Horiz. ┃ Partes ┃   TR ┃ Franq. ┃ Terc.* ┃  Dif. ┃
┡━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━━━━━╇━━━━━━━━╇━━━━━━━┩
│     1a │      0 │  820 │    490 │    260 │  +330 │
│     1a │      1 │  820 │    790 │    260 │   +30 │
│     1a │      2 │  820 │   1090 │    260 │  -270 │
│     3a │      0 │ 2460 │   1470 │    780 │  +990 │
│     3a │      1 │ 2460 │   1770 │    780 │  +690 │
│     3a │      2 │ 2460 │   2070 │    780 │  +390 │
│     5a │      0 │ 4100 │   2450 │   1300 │ +1650 │
│     5a │      1 │ 4100 │   2750 │   1300 │ +1350 │
│     5a │      2 │ 4100 │   3050 │   1300 │ +1050 │
└────────┴────────┴──────┴────────┴────────┴───────┘
Conclusión: Con prima TR igual al 14.9% del valor venal, terceros ampliado 
ahorra 560.00 EUR/año frente a todo riesgo (asumiendo daños propios); si 
prefieres cobertura total, la franquicia ahorra 330.00 EUR/año (equilibrio: 0.91
años / ~11 meses sin parte culpable).
* Terceros no incluye reparación de daños propios culpables.
Aviso: La prima a todo riesgo sin franquicia supone el 14.9% del valor venal 
(5500 EUR, umbral 12%). Valora franquicia o terceros ampliado.
```

## 3. QA Ciego Conversacional (2 rondas x 25 escenarios)

Ambas rondas se ejecutaron como caja negra estricta (`claude-sonnet-5-5`, prohibido leer código/tests/docs/git) sobre una sesión persistente de `.venv/bin/peseta mcp serve` (`stdio`) y CLI en un `$TMP_HOME` aislado (eliminado al concluir), respetando pausas `>= 2,0 s` entre llamadas live (`0` HTTP 429).

| Ronda | Commit | P0 | P1 | P2 | `invalid_stdout` | EOF `rc` | `peseta.db` (total WAL/SHM) | Fugas PII / secretos |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
| **Ronda 1** | `6b59482` | 0 | **3** | 8 | 0 | 0 | 327.680 B (376.960 B) | **0** (158 salidas + stderr + DB) |
| **Ronda 2** | `7783c20` | **0** | **0** | **4** (cosméticos) | 0 | 0 | 245.760 B (332.120 B) | **0** (CLI + stderr + MCP clave + DB) |

### Hallazgos corregidos tras la Ronda 1 (commit `7783c20`)

- **F1 (P1) — Traceback con decimales extremos (`1e400`, `1e308`, 26 dígitos):** validación de finitud y cota superior en `normalize_decimal`, `deductible.py`, `heating.py`, `solar_ev_sim.py` y captura de `InvalidOperation` en CLI -> `exit 2` JSON limpio / `INVALID_INPUT` estructurado en MCP.
- **F2 (P1) — Consejo contradictorio de potencia P2 con carga EV:** `services/electricity.py` incorpora `ev_projected_p2_kw` en `optimize_contracted_power` antes de recomendar potencia (`Rec.: 1.3/4.7 kW >= 4.30 kW`).
- **F3 (P1) — `exit 1` y hint de red para `--placas-kwp` sin `--csv`:** validación temprana en CLI devolviendo `exit 2`, `MISSING_CSV_FOR_SOLAR` y hint de `--csv`.
- **F4 (P2) — `optimize_telco_bundle {}` sin elicitación:** devuelve `needs_input` pidiendo fibra, líneas móviles y cuota actual.
- **F5 (P2) — `mobile_lines` rechazaba arrays `[50, 25]`:** normalización tolerante aceptando `str | list[int | str]`.
- **F6 (P2) — `--pasando-por "A,B,C,D"` evadía el límite de 3:** rechazo con `exit 2` y `TOO_MANY_WAYPOINTS`.
- **F8 (P2) — `describe "gas calefaccion" --compact` listaba `payback` solo como `["null"]`:** `_compact_schema` mapea `$ref` dentro de `anyOf` a `"object"` (`["object", "null"]`).
- **F9 (P2) — Enum crudo `PENINSULA_BALEARES` y aviso gas TUR en Canarias:** etiqueta `"Península/Baleares"` en `_print_heating_summary` y warning explícito para Canarias/Ceuta/Melilla.

### Verificación de Ronda 2 (25/25 escenarios PASS, 8/8 regresiones PASS)

- Todos los 25 escenarios superados (`0 P0`, `0 P1`, `0` tracebacks, `0` fugas PII/secretos, `0` escapes ANSI, `0` `…`, `max_col <= 80`, `$TMP_HOME` borrado).
- **4 P2 cosméticos residuales (backlog opcional, no bloqueantes):**
  1. En `optimize_fuel_route` con `via_points`, el enlace por opción `google_maps_url` incluye solo la estación y omite el `via_point` (el enlace principal `google_maps_itinerary_url` sí está completo y ordenado).
  2. Hint genérico en `gas calefaccion --zona-climatica Z` (`--demanda-kwh-termicos` en lugar de mencionar `A-E`).
  3. Mensaje en inglés de Typer/Pydantic para decimal inválido (`"Invalid value for '--prima-todo-riesgo'..."`).
  4. Enum crudo `PENINSULA_BALEARES` en una línea del Markdown de `informe --demo --json`.

### Presupuesto wire bytes / tokens MCP (Ronda 2)

| Mensaje / Tool | Bytes | ~Tokens (`bytes // 4`) |
| :--- | ---: | ---: |
| `initialize` | 802 | 200 |
| `tools/list` (`19` tools, `19/19` anotadas, `0` `outputSchema`) | 19.183 | 4.795 |
| `prompts/list` (`5` prompts) | 1.178 | 294 |
| `describe --json` (índice) | 3.857 | 964 |
| `describe "gas calefaccion"` (full / `--compact`) | 18.000 / 6.523 | 4.500 / 1.630 |
| `describe "seguros franquicia"` (full / `--compact`) | 11.357 / 4.385 | 2.839 / 1.096 |
| `compare_heating_systems` (compact / full) | 4.304 / 5.016 | 1.076 / 1.254 |
| `analyze_electricity_csv` EV (compact) | 9.973 | 2.493 |
| `analyze_insurance_deductible` (compact / full) | 4.275 / 4.676 | 1.068 / 1.169 |
| `optimize_fuel_route` live (compact / full) | 7.153 / 11.230 | 1.788 / 2.807 |
| `optimize_telco_bundle` (compact / full) | 12.583 / 21.735 | 3.145 / 5.433 |

## 4. Métricas finales verificadas sobre `HEAD` (`7783c20`)

| Métrica / Puerta | Resultado | Estado |
| :--- | :--- | :---: |
| `ruff check --no-cache .` | `All checks passed!` | OK |
| `ruff format --check .` | `243 files already formatted` | OK |
| `mypy packages/{core,cli,server}/src` | `0` issues en `115` archivos | OK |
| `pytest -m "not evals and not integration"` | **`653 passed, 36 deselected`** (`318.12 s`) | OK |
| Cobertura global (`--cov`) | **`94.37%`** (`19.863 / 21.049` líneas) | OK |
| — `packages/core` | **`96.05%`** (`7.823 / 8.145`) | OK |
| — `packages/cli` | **`93.31%`** (`10.090 / 10.813`) | OK |
| — `packages/server` | **`93.26%`** (`1.950 / 2.091`) | OK |
| `bandit -r ... -ll` | `0 High / 0 Medium` | OK |
| `pip-audit --desc` | `0 CVEs` (`peseta-server` local omitido) | OK |
| `docs/schemas/` (`export_schemas.py`) | `16` esquemas, `0` drift | OK |
| `BASE_EXPORT_CLEAN` (`uv export --package peseta --no-dev`) | `True` (`hits=[]`) | OK |
| `RelLinks` (`packages/cli/README.md`, `packages/core/README.md`) | `0` | OK |
| Longitud `README.md` / `packages/cli/README.md` | `85` / `85` líneas | OK |
| `CLI_ROOT_BAD_IMPORTS` / `FAST_HELP_BAD_IMPORTS` | `[]` / `[]` | OK |
| Cold-start mediana de 5 (`--version` / `--help`) | **`13.6 ms`** (`< 20 ms`) / **`21.7 ms`** (`< 120 ms`) | OK |
| `scripts/audit_mcp_context.py` (`tools/list`) | `19` tools, `19/19` anotadas, `19.182 B` (`~4.789 tok`), `0` `structuredContent`, `0` errores, `rc=0` | OK |
| `cli_a11y` (`NO_COLOR=1`, `COLUMNS=80`) | `11/11` comandos `rc=0`, `0` ANSI, `0` `…`, `max_col <= 80` | OK |
| `peseta.db` (muestra real con histórico local) | `212.992 B` (`258.152 B` con WAL+SHM, `< 1 MB`) | OK |
| Verificación PII (`assert_no_pii`) | `0` fugas en salidas, DB y reporte | OK |
