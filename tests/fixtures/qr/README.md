# Fixtures de códigos QR CNMC (`tests/fixtures/qr/`)

Directorio reservado para **6–8 *fixtures* reales anonimizados** de facturas eléctricas 2.0TD que blindan el parser y el simulador de `peseta-core` en Fase 1A.

## Política estricta de privacidad
- **Prohibido subir PII real:** todo CUPS, código postal identificable u otro dato sensible debe estar anonimizado sintéticamente manteniendo únicamente validez de formato / *checksum* cuando corresponda.

## Formato emparejado de fixtures
El código QR oficial de la CNMC **no contiene los precios unitarios** de los contratos de mercado libre (únicamente consumos, potencias e importe total). Por ello, para validar el cuadre exacto a `0,00 €`:

- **Facturas PVPC:** `<nombre>.qr.txt` (URL QR anonimizada) + serie PVPC pública de referencia.
- **Facturas de mercado libre:** `<nombre>.qr.txt` (URL QR anonimizada) + `<nombre>.tariff.toml` declarando los precios unitarios de energía/potencia y margen aplicados en esa factura.

## Casos previstos para Fase 1A
1. `01_standard_20td.*` — Mercado libre estándar con punto decimal.
2. `02_pvpc_comma_decimals.*` — PVPC con comas decimales y *encoding* mixto.
3. `03_empty_optional_fields.*` — Campos opcionales vacíos (`bs=`, `al=`, excedentes ausentes).
4. `04_bono_social_active.*` — PVPC con bono social activo.
5. `05_tax_bracket_transition.*` — Cruce de cambio de tipo de IVA / IEE dentro del periodo.
6. `06_leap_year_cross.*` — Periodo que cruza año bisiesto (`365`/`366` días).
7. `07_igic_ipsi_territory.*` — Territorio Canarias (`35`/`38`) o Ceuta/Melilla (`51`/`52`).
8. `08_non_20td_rejection.qr.txt` — Rechazo tipado de tarifa no 2.0TD (`3.0TD`) o URL incompleta.
