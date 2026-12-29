# peseta — Chuleta rápida CLI y MCP

## Recetas listas para usar (añade `--json --no-input` en agentes)

```bash
# 1. Descubrir comandos y flags sin adivinar
peseta describe --json --compact
peseta describe ruta --json --compact

# 2. Luz con CSV de distribuidora (el CUPS se descarta en local) + EV + solar
peseta luz --csv curva.csv --km-mensuales-ev 1000 --potencia-cargador-kw 3.7 --placas-kwp 3.0 --zona-solar III --coste-instalacion-eur 4800 --json --no-input

# 3. Gas natural y comparativa de calefacción (5 sistemas + payback)
peseta gas --kwh 450 --dias 60 --json --no-input
peseta gas calefaccion --m2 90 --zona-climatica D --aislamiento medio --sistema-actual gasoleo --coste-cambio-eur 8500 --json --no-input

# 4. Ruta desde enlace de Google Maps (si solo trae destino, antepón origen)
peseta ruta "https://maps.app.goo.gl/ejemploRuta" --sin-peajes --json --no-input
peseta ruta "Valladolid" "https://maps.app.goo.gl/soloDestino" --carburante G95E5 --litros 40 --json --no-input
peseta ruta "Madrid" "Sevilla" --pasando-por "Córdoba" --descuento waylet:0.10 --json --no-input
peseta ruta cerca "Palencia" --carburante G95E5 --radio-km 10 --json --no-input

# 5. Fibra + móvil evaluando permanencia y penalización
peseta telco --fibra 600 --moviles 50,25 --actual 55 --penalizacion 90 --meses-permanencia 6 --json --no-input

# 6. Seguros: franquicia vs todo riesgo vs terceros (+ alerta >12% valor venal)
peseta seguros franquicia --prima-todo-riesgo 820 --prima-franquicia 490 --franquicia 300 --prima-terceros 260 --valor-venal 6000 --json --no-input

# 7. Hipoteca (bonificaciones, amortización parcial o cambio)
peseta hipoteca amortizar --capital 150000 --meses 240 --tin 3,2 --importe 15000 --json --no-input

# 8. Informe consolidado desde SQLite local (ejecuta antes al menos una vertical)
peseta informe --json --no-input

# 9. Redactar PII en factura local y gestionar modelos opcionales (SHA-256)
peseta redactar factura.txt --tipo luz --json --no-input
peseta models status --json --no-input
peseta models download pii-ner --json --no-input
```

## Alias útiles aceptados

- Combustibles: `G95E5` (`gasolina`, `sinplomo`, `e5`), `G98E5`, `GOA` (`gasoleo`, `diesela`), `GOA+` (`gasoleo+`, `dieselpremium`), `GLP`.
- Números españoles: decimales con coma (`3,2`, `50,25`) y miles con punto (`180.000`).
- Flags frecuentes: `--actual`, `--penalizacion`, `--permanencia-meses`, `--evitar-peajes`, `--p1`, `--p2`, `--prima-todo-riesgo`, `--prima-franquicia`, `--prima-terceros`, `--meses`.
- Calefacción: aislamiento `malo|medio|bueno` (también `low|medium|high`); sistema `gas|aerotermia|aire_aire|electrico|gasoleo`.

## Códigos de salida y modo demo

- `0`: éxito (JSON válido en `stdout` con `--json`).
- `1`: error operativo, de red sin caché o bloqueo PII (errores estructurados en `stderr`).
- `2`: error de validación o parámetros incompletos (lee `hint` y `suggested_command`).
- Usa `--demo` solo cuando el usuario pida una prueba offline con datos sintéticos.
