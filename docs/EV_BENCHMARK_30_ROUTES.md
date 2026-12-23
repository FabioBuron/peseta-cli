# Benchmark EV España — 30 rutas reales (Fase 2)

Ejecutado con `scripts/benchmark_ev_routes.py` sobre Valhalla público (FOSSGIS),
Photon geocoder y MITECO REVE (fallback Overpass + catálogo CPO curado),
respetando pausa `>= 1.6 s` entre llamadas live y caché SQLite temporal.

## Resumen ejecutivo

- **Rutas ejecutadas:** 30 / 30
- **Éxitos (`OK`):** 30 · **Errores:** 0
- **Abortado por HTTP 429:** No
- **Itinerarios multi-parada (`>= 2` paradas):** 15
- **Rutas en modo degradado (Overpass / stale):** 0
- **Paradas `reve_live` vs `cpo_curated`:** 51 / 1
- **Latencia mediana en frío (red + DP):** 6045.2 ms
- **Latencia mediana en caliente (caché SQLite offline + DP):** 204.9 ms
- **Tamaño `bench.db` (30 rutas + cachés):** 548,864 B (536.0 KiB)

## Resultados por ruta

| ID | Trayecto | Vehículo | Estado | km | Paradas | Carga (min) | Coste neto | Ahorro vs comb. | live/curated | Fuente | Frío (ms) | Caliente (ms) |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | :---: | --- | ---: | ---: |
| EV-01 | Madrid → Segovia | 60 kWh / 150 kW / vt=0 | OK | 91.0 | 0 | 0.0 | 0.00 | +6.93 | 0/0 | local:valhalla_public+no_stop_needed | 7751.1 | 37.1 |
| EV-02 | Madrid → Toledo | 42 kWh / 85 kW / vt=0 | OK | 74.9 | 0 | 0.0 | 0.00 | +5.81 | 0/0 | local:valhalla_public+no_stop_needed | 404.7 | 92.0 |
| EV-03 | Barcelona → Girona | 60 kWh / 150 kW / vt=0 | OK | 102.8 | 0 | 0.0 | 0.00 | +7.81 | 0/0 | local:valhalla_public+no_stop_needed | 408.7 | 75.6 |
| EV-04 | Valencia → Castellón | 50 kWh / 100 kW / vt=0 | OK | 110.0 | 0 | 0.0 | 0.00 | +8.44 | 0/0 | local:valhalla_public+no_stop_needed | 420.8 | 89.2 |
| EV-05 | Sevilla → Cádiz | 60 kWh / 150 kW / vt=0 | OK | 123.5 | 0 | 0.0 | 0.00 | +9.30 | 0/0 | local:valhalla_public+no_stop_needed | 438.4 | 51.1 |
| EV-06 | Bilbao → San Sebastián | 42 kWh / 85 kW / vt=0 | OK | 102.2 | 0 | 0.0 | 0.00 | +7.86 | 0/0 | local:valhalla_public+no_stop_needed | 475.7 | 48.3 |
| EV-07 | Madrid → Valencia | 60 kWh / 150 kW / vt=0 | OK | 361.1 | 1 | 11.6 | 9.45 | +21.08 | 1/0 | local:valhalla_public+reve_live | 5380.5 | 96.9 |
| EV-08 | Madrid → Valencia | 60 kWh / 150 kW / vt=18 | OK | 361.1 | 1 | 11.6 | 13.78 | +21.07 | 1/0 | local:valhalla_public+reve_live:cache | 96.5 | 114.1 |
| EV-09 | Palencia → Madrid | 50 kWh / 100 kW / vt=0 | OK | 259.3 | 1 | 29.7 | 5.28 | +15.97 | 1/0 | local:valhalla_public+reve_live | 6327.7 | 302.8 |
| EV-10 | Madrid → Zaragoza | 60 kWh / 150 kW / vt=18 | OK | 315.6 | 1 | 7.7 | 10.78 | +18.13 | 1/0 | local:valhalla_public+reve_live | 4993.3 | 101.2 |
| EV-11 | Barcelona → Valencia | 60 kWh / 150 kW / vt=0 | OK | 350.9 | 1 | 16.7 | 6.55 | +22.96 | 1/0 | local:valhalla_public+reve_live | 4799.2 | 105.4 |
| EV-12 | Madrid → León | 55 kWh / 130 kW / vt=0 | OK | 338.8 | 1 | 39.2 | 11.29 | +17.48 | 1/0 | local:valhalla_public+reve_live | 4772.4 | 70.2 |
| EV-13 | Madrid → Alicante | 60 kWh / 150 kW / vt=18 | OK | 425.4 | 2 | 17.5 | 19.94 | +24.25 | 2/0 | local:valhalla_public+reve_live | 7065.6 | 67.1 |
| EV-14 | Bilbao → Zaragoza | 50 kWh / 100 kW / vt=0 | OK | 304.5 | 1 | 31.4 | 6.04 | +19.75 | 1/0 | local:valhalla_public+reve_live | 4504.3 | 101.6 |
| EV-15 | Sevilla → Málaga | 42 kWh / 85 kW / vt=0 | OK | 221.9 | 1 | 13.8 | 2.88 | +15.37 | 1/0 | local:valhalla_public+reve_live | 5393.9 | 81.6 |
| EV-16 | Madrid → Bilbao | 60 kWh / 150 kW / vt=18 | OK | 395.5 | 1 | 16.6 | 21.10 | +18.54 | 1/0 | local:valhalla_public+reve_live | 5815.9 | 103.6 |
| EV-17 | Madrid → Barcelona | 60 kWh / 150 kW / vt=0 | OK | 623.9 | 2 | 69.9 | 29.11 | +27.89 | 2/0 | local:valhalla_public+reve_live | 7387.5 | 416.3 |
| EV-18 | Madrid → Barcelona | 60 kWh / 150 kW / vt=18 | OK | 623.9 | 3 | 41.3 | 47.20 | +24.98 | 3/0 | local:valhalla_public+reve_live:cache | 772.6 | 783.1 |
| EV-19 | Madrid → Sevilla | 55 kWh / 130 kW / vt=0 | OK | 532.7 | 2 | 72.4 | 20.66 | +27.65 | 2/0 | local:valhalla_public+reve_live | 9010.9 | 384.8 |
| EV-20 | Madrid → A Coruña | 60 kWh / 150 kW / vt=18 | OK | 588.9 | 2 | 32.3 | 41.92 | +22.66 | 2/0 | local:valhalla_public+reve_live | 11075.1 | 715.3 |
| EV-21 | Madrid → Málaga | 50 kWh / 100 kW / vt=0 | OK | 530.4 | 2 | 115.5 | 19.90 | +28.66 | 2/0 | local:valhalla_public+reve_live | 8072.6 | 421.2 |
| EV-22 | Barcelona → Bilbao | 55 kWh / 130 kW / vt=18 | OK | 610.1 | 3 | 41.6 | 48.88 | +22.20 | 3/0 | local:valhalla_public+reve_live | 8191.3 | 405.5 |
| EV-23 | Valencia → Sevilla | 60 kWh / 150 kW / vt=0 | OK | 669.1 | 2 | 118.4 | 35.32 | +26.24 | 2/0 | local:valhalla_public+reve_live | 7816.5 | 339.8 |
| EV-24 | Zaragoza → Málaga | 77 kWh / 170 kW / vt=18 | OK | 841.3 | 3 | 48.1 | 69.36 | +25.27 | 3/0 | local:valhalla_public+reve_live | 11637.5 | 807.0 |
| EV-25 | Madrid → Vigo | 50 kWh / 100 kW / vt=0 | OK | 592.9 | 2 | 126.8 | 34.46 | +20.41 | 2/0 | local:valhalla_public+reve_live | 6274.5 | 295.7 |
| EV-26 | Bilbao → Valencia | 60 kWh / 150 kW / vt=18 | OK | 611.7 | 3 | 33.0 | 43.42 | +24.66 | 3/0 | local:valhalla_public+reve_live | 7437.5 | 569.3 |
| EV-27 | A Coruña → Cádiz | 50 kWh / 130 kW / vt=18 | OK | 1048.0 | 5 | 88.6 | 102.59 | +27.38 | 4/1 | local:valhalla_public+reve_live | 19942.4 | 532.9 |
| EV-28 | A Coruña → Cádiz | 77 kWh / 170 kW / vt=18 | OK | 1048.0 | 4 | 55.2 | 83.43 | +33.42 | 4/0 | local:valhalla_public+reve_live:cache | 819.1 | 961.2 |
| EV-29 | Bilbao → Málaga | 60 kWh / 150 kW / vt=18 | OK | 930.1 | 4 | 70.5 | 77.70 | +33.06 | 4/0 | local:valhalla_public+reve_live | 23071.6 | 710.2 |
| EV-30 | Barcelona → Sevilla | 60 kWh / 150 kW / vt=18 | OK | 1010.2 | 4 | 74.2 | 90.18 | +30.81 | 4/0 | local:valhalla_public+reve_live | 24199.9 | 604.1 |

## Anomalías y avisos observados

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
- **EV-18 (Madrid → Barcelona, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-19 (Madrid → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 81% SoC en alguna parada (p
- **EV-20 (Madrid → A Coruña, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-21 (Madrid → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 95% SoC en alguna parada (p
- **EV-22 (Barcelona → Bilbao, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-23 (Valencia → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 86% SoC en alguna parada (p
- **EV-24 (Zaragoza → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-25 (Madrid → Vigo, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 91% SoC en alguna parada (p
- **EV-26 (Bilbao → Valencia, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-27 (A Coruña → Cádiz, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 83% SoC en alguna parada (p
- **EV-28 (A Coruña → Cádiz, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; Apple Maps tiene soporte limitado e inconsistente de múltiples paradas
- **EV-29 (Bilbao → Málaga, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 86% SoC en alguna parada (p
- **EV-30 (Barcelona → Sevilla, OK):** Sentido de calzada estimado localmente; usa --verificar-desvio para co; El itinerario óptimo requiere cargar hasta 80% SoC en alguna parada (p

## Mejora de latencia en frío (`v0.5.0 → v0.5.1`) y hallazgos

### Comparativa directa sobre las 30 rutas reales de España

| Métrica | `v0.5.0` (tiling por vértices + serie) | `v0.5.1` (tiling por distancia + `max_workers=4`) | Mejora |
| :--- | ---: | ---: | :--- |
| Éxitos / Errores / HTTP 429 | `30 / 30` · `0` · `No` | **`30 / 30` · `0` · `No`** | Estable |
| Rutas en modo degradado | `0` | **`0`** | Estable |
| Cobertura precios live `reve_live` | `51 / 53` (`96,2%`) | **`51 / 52` (`98,1%`)** | **`+1,9 pp`** |
| **Latencia mediana en frío** | `33.183,6 ms` | **`6.045,2 ms`** | **`-81,8%` (`5,5×`)** |
| `EV-07` Madrid → Valencia (361 km) | `54.052,7 ms` | **`5.380,5 ms`** | **`-90,0%` (`10,0×`)** |
| `EV-09` Palencia → Madrid (259 km) | `38.010,0 ms` | **`6.327,7 ms`** | **`-83,4%` (`6,0×`)** |
| `EV-14` Bilbao → Zaragoza (305 km) | `68.370,1 ms` | **`4.504,3 ms`** | **`-93,4%` (`15,2×`)** |
| `EV-29` Bilbao → Málaga (930 km) | `93.736,9 ms` | **`23.071,6 ms`** | **`-75,4%` (`4,1×`)** |
| `EV-30` Barcelona → Sevilla (1.010 km) | `48.698,6 ms` | **`24.199,9 ms`** | **`-50,3%` (`2,0×`)** |
| Tamaño `bench.db` (30 rutas + cachés) | `1.851.392 B` (`1.808,0 KiB`) | **`548.864 B` (`536,0 KiB`)** | **`-70,4%`** (zlib `Z1`) |

*(Nota: la API pública de MITECO REVE rechaza `per_page=50` y `per_page=100` con `HTTP 400`, por lo que `_REVE_PER_PAGE = 25` se mantiene.)*

### Causa raíz corregida en `v0.5.1`

- `_build_corridor_tiles` (`packages/cli/src/peseta_cli/clients/ev_chargers.py`) calculaba `tile_count` con `(len(polyline) // 80) + 1` y partía por índice de vértice. Como Valhalla devuelve `~3.000` vértices incluso en `259 km`, saturaba siempre el tope de `14` cajas en serie (y solapaba varias en entornos urbanos densos).
- En `v0.5.1`, `tile_count` escala únicamente por distancia real acumulada (`ceil(route_km / 90.0)`, mín. `4` si `span > 1.2°`), particiona con `bisect_left` sobre kilómetros acumulados y descarga en paralelo acotado (`max_workers=4`, `httpx.Limits`, fusión determinista por índice `0..N-1` y corte inmediato vía `threading.Event` ante `HTTP 429`).

### Hallazgos previos preservados (Fase 2)

1. **EV-04 (`Valencia → Castellón`):** `_photon_feature_score` prioriza `county`/`province` con coincidencia exacta de nombre sobre `locality`/`peak` homónimos (`110,02 km`, `0` paradas).
2. **Umbral de aviso taper (`>= 80,5%`):** evita avisos redundantes `"hasta 80% SoC (por encima del 80%)"` cuando el SoC cae en `80,1–80,4%`.
3. **DP multi-parada `3,8×` más rápido:** cuadrícula compacta de `7` niveles (`step = 5,0%`) e integración inline de 4 tramos en float con verificación final exacta en `Decimal`.
