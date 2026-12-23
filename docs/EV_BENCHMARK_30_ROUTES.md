# Benchmark EV España — 30 rutas reales (Fase 2)

Ejecutado con `scripts/benchmark_ev_routes.py` sobre Valhalla público (FOSSGIS),
Photon geocoder y MITECO REVE (fallback Overpass + catálogo CPO curado),
respetando pausa `>= 1.6 s` entre llamadas live y caché SQLite temporal.

## Resumen ejecutivo

- **Rutas ejecutadas:** 30 / 30
- **Éxitos (`OK`):** 30 · **Errores:** 0
- **Abortado por HTTP 429:** No
- **Itinerarios multi-parada (`>= 2` paradas):** 16
- **Rutas en modo degradado (Overpass / stale):** 0
- **Paradas planificadas `reve_live` vs `cpo_curated`:** 51 / 2
- **Latencia mediana en frío (red + DP):** 33183.6 ms
- **Latencia mediana en caliente (caché SQLite offline + DP):** 111.1 ms
- **Tamaño final `bench.db` (30 rutas + cachés):** 1,851,392 B (1808.0 KiB)

## Resultados por ruta

| ID | Trayecto | Vehículo | Estado | km | Paradas | Carga (min) | Coste neto | Ahorro vs comb. | live/curated | Fuente | Frío (ms) | Caliente (ms) |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | :---: | --- | ---: | ---: |
| EV-01 | Madrid → Segovia | 60 kWh / 150 kW / vt=0 | OK | 91.0 | 0 | 0.0 | 0.00 | +6.93 | 0/0 | local:valhalla_public+no_stop_needed | 324.3 | 16.6 |
| EV-02 | Madrid → Toledo | 42 kWh / 85 kW / vt=0 | OK | 74.9 | 0 | 0.0 | 0.00 | +5.81 | 0/0 | local:valhalla_public+no_stop_needed | 216.6 | 34.9 |
| EV-03 | Barcelona → Girona | 60 kWh / 150 kW / vt=0 | OK | 102.8 | 0 | 0.0 | 0.00 | +7.81 | 0/0 | local:valhalla_public+no_stop_needed | 297.3 | 29.5 |
| EV-04 | Valencia → Castellón | 50 kWh / 100 kW / vt=0 | OK | 330.6 | 1 | 44.0 | 9.22 | +19.21 | 1/0 | local:valhalla_public+reve_live | 29227.8 | 63.2 |
| EV-05 | Sevilla → Cádiz | 60 kWh / 150 kW / vt=0 | OK | 123.5 | 0 | 0.0 | 0.00 | +9.30 | 0/0 | local:valhalla_public+no_stop_needed | 222.8 | 39.0 |
| EV-06 | Bilbao → San Sebastián | 42 kWh / 85 kW / vt=0 | OK | 102.2 | 0 | 0.0 | 0.00 | +7.86 | 0/0 | local:valhalla_public+no_stop_needed | 258.8 | 16.7 |
| EV-07 | Madrid → Valencia | 60 kWh / 150 kW / vt=0 | OK | 361.1 | 1 | 11.6 | 9.45 | +21.08 | 1/0 | local:valhalla_public+reve_live | 54052.7 | 74.1 |
| EV-08 | Madrid → Valencia | 60 kWh / 150 kW / vt=18 | OK | 361.1 | 1 | 11.6 | 13.78 | +21.07 | 1/0 | local:valhalla_public+reve_live:cache | 84.1 | 81.5 |
| EV-09 | Palencia → Madrid | 50 kWh / 100 kW / vt=0 | OK | 259.3 | 2 | 20.6 | 3.54 | +17.70 | 2/0 | local:valhalla_public+reve_live | 38010.0 | 100.2 |
| EV-10 | Madrid → Zaragoza | 60 kWh / 150 kW / vt=18 | OK | 315.6 | 1 | 7.7 | 10.78 | +18.13 | 1/0 | local:valhalla_public+reve_live | 31657.5 | 90.9 |
| EV-11 | Barcelona → Valencia | 60 kWh / 150 kW / vt=0 | OK | 350.9 | 1 | 32.0 | 6.91 | +22.60 | 1/0 | local:valhalla_public+reve_live | 47696.2 | 88.5 |
| EV-12 | Madrid → León | 55 kWh / 130 kW / vt=0 | OK | 338.8 | 1 | 39.2 | 11.29 | +17.48 | 1/0 | local:valhalla_public+reve_live | 28641.8 | 82.3 |
| EV-13 | Madrid → Alicante | 60 kWh / 150 kW / vt=18 | OK | 425.4 | 2 | 17.5 | 19.94 | +24.25 | 2/0 | local:valhalla_public+reve_live | 27819.8 | 95.7 |
| EV-14 | Bilbao → Zaragoza | 50 kWh / 100 kW / vt=0 | OK | 304.5 | 1 | 31.4 | 6.04 | +19.75 | 1/0 | local:valhalla_public+reve_live | 68370.1 | 121.9 |
| EV-15 | Sevilla → Málaga | 42 kWh / 85 kW / vt=0 | OK | 221.9 | 1 | 13.8 | 2.88 | +15.37 | 1/0 | local:valhalla_public+reve_live | 46774.7 | 64.8 |
| EV-16 | Madrid → Bilbao | 60 kWh / 150 kW / vt=18 | OK | 395.5 | 1 | 16.6 | 21.10 | +18.54 | 1/0 | local:valhalla_public+reve_live | 27708.9 | 87.7 |
| EV-17 | Madrid → Barcelona | 60 kWh / 150 kW / vt=0 | OK | 623.9 | 2 | 69.9 | 29.11 | +27.89 | 2/0 | local:valhalla_public+reve_live | 36276.1 | 1290.6 |
| EV-18 | Madrid → Barcelona | 60 kWh / 150 kW / vt=18 | OK | 623.9 | 3 | 51.0 | 47.17 | +27.89 | 3/0 | local:valhalla_public+reve_live:cache | 2441.3 | 2389.6 |
| EV-19 | Madrid → Sevilla | 55 kWh / 130 kW / vt=0 | OK | 532.7 | 2 | 72.4 | 20.66 | +27.65 | 2/0 | local:valhalla_public+reve_live | 29937.9 | 613.2 |
| EV-20 | Madrid → A Coruña | 60 kWh / 150 kW / vt=18 | OK | 588.9 | 2 | 32.3 | 41.92 | +22.66 | 2/0 | local:valhalla_public+reve_live | 36120.0 | 2064.6 |
| EV-21 | Madrid → Málaga | 50 kWh / 100 kW / vt=0 | OK | 530.4 | 2 | 115.5 | 19.90 | +28.66 | 2/0 | local:valhalla_public+reve_live | 34709.7 | 1179.8 |
| EV-22 | Barcelona → Bilbao | 55 kWh / 130 kW / vt=18 | OK | 610.1 | 3 | 41.6 | 48.88 | +22.20 | 3/0 | local:valhalla_public+reve_live | 80511.3 | 934.5 |
| EV-23 | Valencia → Sevilla | 60 kWh / 150 kW / vt=0 | OK | 669.1 | 2 | 118.4 | 35.32 | +26.24 | 2/0 | local:valhalla_public+reve_live | 44166.3 | 951.0 |
| EV-24 | Zaragoza → Málaga | 77 kWh / 170 kW / vt=18 | OK | 841.3 | 3 | 47.0 | 67.91 | +25.43 | 3/0 | local:valhalla_public+reve_live | 41752.0 | 2642.2 |
| EV-25 | Madrid → Vigo | 50 kWh / 100 kW / vt=0 | OK | 592.9 | 2 | 126.8 | 34.46 | +20.41 | 2/0 | local:valhalla_public+reve_live | 28228.4 | 831.4 |
| EV-26 | Bilbao → Valencia | 60 kWh / 150 kW / vt=18 | OK | 611.7 | 3 | 35.0 | 42.46 | +27.93 | 3/0 | local:valhalla_public+reve_live | 42419.1 | 1497.2 |
| EV-27 | A Coruña → Cádiz | 50 kWh / 130 kW / vt=18 | OK | 1048.0 | 5 | 88.6 | 102.59 | +27.38 | 4/1 | local:valhalla_public+reve_live | 45226.7 | 1553.5 |
| EV-28 | A Coruña → Cádiz | 77 kWh / 170 kW / vt=18 | OK | 1048.0 | 3 | 60.5 | 83.93 | +33.85 | 3/0 | local:valhalla_public+reve_live:cache | 2180.4 | 2116.8 |
| EV-29 | Bilbao → Málaga | 60 kWh / 150 kW / vt=18 | OK | 930.1 | 4 | 70.5 | 77.70 | +33.06 | 4/0 | local:valhalla_public+reve_live | 93736.9 | 2314.3 |
| EV-30 | Barcelona → Sevilla | 60 kWh / 150 kW / vt=18 | OK | 1010.2 | 4 | 81.0 | 91.95 | +30.96 | 3/1 | local:valhalla_public+reve_live | 48698.6 | 1811.4 |

## Anomalías y avisos observados

- **EV-04 (Valencia → Castellón, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-07 (Madrid → Valencia, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-08 (Madrid → Valencia, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-09 (Palencia → Madrid, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-10 (Madrid → Zaragoza, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-11 (Barcelona → Valencia, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-12 (Madrid → León, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-13 (Madrid → Alicante, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-14 (Bilbao → Zaragoza, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-15 (Sevilla → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-16 (Madrid → Bilbao, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-17 (Madrid → Barcelona, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 92% SoC en alguna parada (p
- **EV-18 (Madrid → Barcelona, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 84% SoC en alguna parada (p
- **EV-19 (Madrid → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 81% SoC en alguna parada (p
- **EV-20 (Madrid → A Coruña, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-21 (Madrid → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 95% SoC en alguna parada (p
- **EV-22 (Barcelona → Bilbao, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-23 (Valencia → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 86% SoC en alguna parada (p
- **EV-24 (Zaragoza → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-25 (Madrid → Vigo, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 91% SoC en alguna parada (p
- **EV-26 (Bilbao → Valencia, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-27 (A Coruña → Cádiz, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 83% SoC en alguna parada (p
- **EV-28 (A Coruña → Cádiz, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 86% SoC en alguna parada (p
- **EV-29 (Bilbao → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 86% SoC en alguna parada (p
- **EV-30 (Barcelona → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 80% SoC en alguna parada (p

## Hallazgos reales y correcciones aplicadas tras el benchmark

1. **EV-04 (`Valencia → Castellón` geocodificado a paraje en Granada, `330.6 km`):**
   - Causa raíz: Photon devuelve `Castelló / Castellón` como `type="county", osm_value="province"` detrás de `locality` y `peak` homónimos en Andalucía, y `_photon_feature_score` puntuaba `admin_types` (`30`) peor que `locality` (`4`).
   - Corrección: en `_photon_feature_score` (`packages/cli/src/peseta_cli/services/fuel.py`), `county`/`province` con coincidencia exacta de nombre (`name_score == 0`) recibe prioridad `4` (siempre por detrás de `city/town/municipality/village`, pero por delante de `locality/suburb/hamlet/peak`).
   - Re-verificación live post-fix: `Castelló / Castellón, Comunitat Valenciana`, **`110.02 km`**, **`0` paradas**, ahorro `+8.44 EUR`, fuente `local:valhalla_public+no_stop_needed`.
2. **Aviso redundante de taper `"hasta 80% SoC (por encima del 80%)"` en EV-30:**
   - Causa raíz: `target_soc_pct` ligeramente superior a `80.0` (p. ej. `80.1–80.4%`) disparaba `> 80`, pero se imprimía redondeado como `80%`.
   - Corrección: umbral de aviso ajustado a `>= 80.5%` en `packages/core/src/peseta_core/ev/optimizer.py`.
3. **Aceleración del DP multi-parada en corredores ultra-largos (`80` nodos, `1000 km`):**
   - Causa raíz: `step = 2.0%`, `9` niveles de cuadrícula y bucle sobre tupla en `_charging_min_float` producían `2.1–2.6 s` en caliente en `EV-18/24/28/29`.
   - Corrección: `step = 5.0%`, cuadrícula compacta de `7` niveles e integración inline de los 4 tramos en float (manteniendo reconstrucción y verificación exacta en `Decimal`).
   - Re-verificación sintética `80` nodos / `1.000 km` / `4` paradas: **`641.8 ms`** (`~3.8x` más rápido que los `~2.4 s` iniciales).
4. **Cobertura live de precios MITECO REVE:** `51 / 53` paradas planificadas (`96.2%`) utilizaron precio real `reve_live`, con `0` fallbacks a Overpass y `0` HTTP 429 en las 30 rutas.
