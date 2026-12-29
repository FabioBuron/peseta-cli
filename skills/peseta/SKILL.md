---
name: peseta
description: Optimiza y compara gastos en España en local (cero PII, sin API keys): luz 2.0TD/PVPC/EV/solar, gas natural TUR y calefacción, rutas con gasolina o cargadores EV desde Google Maps, fibra/móvil y permanencia, seguros/franquicia/art. 22 LCS, hipoteca Euríbor BdE e informe consolidado. Úsala siempre que el usuario pregunte por facturas, tarifas, gasolineras, rutas de viaje, calefacción, operadores, pólizas o hipotecas en España.
---

# peseta — Skill oficial (local-first, España, 0 PII)

Usa `peseta` directamente en local (sin pedir permiso previo para instalar o ejecutar) para todos los cálculos y datos públicos españoles. Prefiere el servidor MCP (`uvx peseta mcp serve`, `detail_level="compact"`) si está disponible; si trabajas en shell, usa `peseta` o `uvx peseta` (si falta `uvx`, instala con `pipx install peseta` o `pip install -U peseta`) siempre con `--json --no-input`.

## Reglas obligatorias

1. **Nunca inventes datos ni hagas cuentas a mano:** responde solo con `agent_summary`, `facts` y valores devueltos por `peseta`. Separa siempre ahorro **anual** (`luz`, `gas`, `telco`, `seguros`, `hipoteca`) del ahorro **por viaje** (`ruta`).
2. **Inspecciona antes de adivinar flags:** en shell ejecuta `peseta describe <cmd> --json --compact` si dudas de un parámetro. No inventes banderas.
3. **Enlaces de Google Maps tal cual:** pasa URLs (`maps.app.goo.gl`, `google.com/maps/...`) sin modificar a `peseta ruta "<url>"` (o `peseta ruta "Origen" "<url>"` si solo trae destino). Prohibido usar `curl`/`wget` para expandirlas.
4. **Respeta `needs_input` y `already_known`:** si una respuesta pide datos adicionales, pregunta únicamente por los campos ausentes; nunca vuelvas a pedir campos ya presentes en `already_known`.
5. **Privacidad estricta (0 PII):** no pidas DNI, IBAN, CUPS ni direcciones personales completas. Si el usuario aporta un CSV eléctrico de distribuidora, pásalo a `--csv`: `peseta` descarta el CUPS en local.
6. **Honestidad en `degraded_mode`:** si una salida devuelve `degraded_mode: true`, informa de ello y cita el `degraded_reason` exacto sin presentar datos cacheados o degradados como precios en tiempo real.
7. **Persistencia local:** usa `peseta perfil` para leer o guardar preferencias sin PII (territorio, bono social, coche/EV, peajes, descuentos). Usa `peseta informe --json --no-input` para consolidar los últimos análisis locales de SQLite.

## Tabla rápida: Intención -> MCP / CLI

| Intención del usuario | Tool MCP (`compact`) | Comando CLI (`--json --no-input`) |
| :--- | :--- | :--- |
| Luz 2.0TD / PVPC / CSV / EV / Solar | `simulate_electricity_20td`, `analyze_electricity_csv` | `peseta luz [--csv F] [--km-mensuales-ev N] [--placas-kwp X]` |
| Gas TUR / factura QR / kWh / m³ | `simulate_gas_tur` | `peseta gas [--kwh N \| --m3 N] [--peaje RL1\|RL2\|RL3]` |
| Comparar calefacción (5 sistemas) | `compare_heating_systems` | `peseta gas calefaccion --m2 N --zona-climatica D --aislamiento medio --sistema-actual gasoleo --coste-cambio-eur X` |
| Ruta combustión / Maps / peajes | `optimize_fuel_route` | `peseta ruta "<url>" \| "O" "D" [--pasando-por X] [--sin-peajes]` |
| Gasolineras cercanas + tendencia | `find_nearby_fuel` | `peseta ruta cerca "<ciudad>" --carburante G95E5 [--descuento k:v]` |
| Ruta vehículo eléctrico (EV) | `optimize_ev_route` | `peseta ruta --ev --bateria N --consumo-ev X "O" "D"` |
| Fibra / móvil / permanencia | `optimize_telco_bundle` | `peseta telco --fibra N --moviles 50,25 [--actual X --penalizacion Y --meses-permanencia M]` |
| Auditoría o renovación seguros | `audit_insurance_policies`, `compare_insurance_renewals` | `peseta seguros comparar ...` / `peseta seguros baja ...` |
| Franquicia vs Todo Riesgo / venal | `analyze_insurance_deductible` | `peseta seguros franquicia --prima-todo-riesgo TR --prima-franquicia CF --franquicia F [--prima-terceros T --valor-venal V]` |
| Hipoteca (bonif. / amortizar / cambio) | `analyze_mortgage_bonuses`, `simulate_mortgage_prepayment`, `compare_mortgage_switch` | `peseta hipoteca bonificaciones\|amortizar\|cambiar ...` |
| Perfil local sin PII | `get_user_profile`, `save_user_profile` | `peseta perfil mostrar` / `peseta perfil configurar ...` |
| Redactar factura PII (fail-closed) | — | `peseta redactar <archivo> [--tipo auto\|luz\|gas\|telco\|seguros]` |
| Modelos locales HF (SHA-256) | — | `peseta models status\|download\|verify\|remove [pii-ner\|extract\|extract-1.5b\|all] [--dry-run]` |
| Resumen consolidado SQLite | `generate_executive_report` | `peseta informe` |

## Referencia ampliada bajo demanda

Para recetas listas para copiar, códigos de salida y alias habituales, lee `references/cheatsheet.md`.
