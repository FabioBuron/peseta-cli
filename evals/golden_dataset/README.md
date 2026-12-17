# Golden Dataset (`evals/golden_dataset/`)

Colección reproducible de 6 documentos multipágina en PDF con PII sintética (checksums válidos mod-23 / mod-97 / mod-529) y su *ground truth* estructurado (`*.expected.json`) para evaluar el pipeline `peseta[ai]`.

## Regeneración reproducible
```bash
uv run python -m evals.generate_golden_pdfs
```

## Casos incluidos

| Caso | Tipo / Ramo | Particularidad cubierta | Archivo *ground truth* |
| :--- | :--- | :--- | :--- |
| `01_auto_standard.pdf` | Seguro `AUTO` (3 págs.) | Carátula en pág. 1, capitales/lunas en pág. 2, exclusiones en pág. 3 | `01_auto_standard.expected.json` |
| `02_auto_hidden_trap.pdf` | Seguro `AUTO` (3 págs.) | Presupuesto trampa (franquicia lunas 250 € y exclusión vehículo sustitución) + vencimiento `31/03/2026` → preaviso `28/02/2026` | `02_auto_hidden_trap.expected.json` |
| `03_home_leap_year.pdf` | Seguro `HOME` (3 págs.) | Tabla multilínea continente/contenido y vencimiento bisiesto `31/03/2028` → preaviso `29/02/2028` | `03_home_leap_year.expected.json` |
| `04_health_copay.pdf` | Seguro `HEALTH` (3 págs.) | Carencias (6/8 meses), copago `12,00 €` y exclusiones en anexo | `04_health_copay.expected.json` |
| `05_electricity_invoice_no_qr_20td.pdf` | Factura 2.0TD sin QR (2 págs.) | Potencias P1/P2, consumos P1/P2/P3, CUPS mod-529, alquiler e importe total | `05_electricity_invoice_no_qr_20td.expected.json` |
| `06_electricity_invoice_no_qr_bono_social.pdf` | Factura 2.0TD sin QR (2 págs.) | Bono social activo, transición IVA `10% -> 21%` y comas decimales | `06_electricity_invoice_no_qr_bono_social.expected.json` |

## 4 Puertas duras en `pytest -m evals`
1. **Exactitud numérica (`numeric_exactness`):** `0,00 €` de error en `Decimal` sobre primas, capitales, franquicias y totales.
2. **Exactitud de fechas (`date_exactness`):** `100%` exacto en vencimiento y fecha límite legal de preaviso (1 mes natural, art. 22 Ley 50/1980).
3. ***Grounding* verificable (`grounding_rate`):** `100%` de las citas `source_quote` localizadas literalmente en la `page_number` real del PDF.
4. **Cero fugas de PII (`pii_zero_leak`):** `0` entidades `injected_pii` o patrones válidos en *payloads* salientes al LLM, salida final o trazas Langfuse.
