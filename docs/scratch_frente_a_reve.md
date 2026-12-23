# Frente A — Sondeo en vivo de MITECO REVE (`mapareve.es`)

Fecha de verificación: `2026-12-23`
User-Agent utilizado: `peseta-cli/0.4.0 (+https://github.com/FabioBuron/peseta-cli)`

## 1. Endpoints sondeados y respuestas observadas

| URL | Método | HTTP | `Content-Type` | Comportamiento Auth / CORS / WAF |
|-----|--------|------|----------------|----------------------------------|
| `https://mapareve.es` -> `https://www.mapareve.es/` | GET | 200 | `text/html` | SPA Vite tras CloudFront + Imperva (`x-cdn: Imperva`, cookies `visid_incap_*`, `incap_ses_*`). Sin CAPTCHA ni bloqueo al User-Agent respetuoso. |
| `https://www.mapareve.es/api/public/v1/cpos?per_page=500` | GET | 200 | `application/json` | Público sin autenticación (`cache-control: no-store`, CloudFront/Imperva). Devuelve 157 CPOs oficiales (`source_type`: `OCPI` o `RIPREE`). |
| `https://www.mapareve.es/api/public/v1/connector_types` | GET | 200 | `application/json` | Público sin autenticación. Lista estándar OCPI (`IEC_62196_T2_COMBO` = CCS2, `CHADEMO`, `IEC_62196_T2`, etc.). |
| `https://www.mapareve.es/api/public/v1/markers` | POST | 200 / 400 | `application/json` | Requiere `latitude_ne`, `longitude_ne`, `latitude_sw`, `longitude_sw`, `zoom`. Devuelve clústeres (`type: "cluster"`) a zoom bajo y rechaza `bbox` grande a zoom alto (`400: Bounding box too large for this zoom level`). |
| `https://www.mapareve.es/api/public/v1/locations?page=1&per_page=25` | POST | 200 | `application/json` | **Endpoint principal viable.** Público sin autenticación. Acepta filtros `latitude_ne`, `longitude_ne`, `latitude_sw`, `longitude_sw`, `power_min`, `connector_types` y `cpo_ids`. Límite `per_page <= 25` (`per_page=50` o `100` devuelve HTTP 400 `per_page no tiene un valor válido`). |
| `https://www.mapareve.es/api/public/v1/locations/{id}` | GET | 200 | `application/json` | Público sin autenticación. Detalle completo del emplazamiento (EVSEs, conectores, horarios y tarifas). |

## 2. Muestra de payload (`POST /api/public/v1/locations?page=1&per_page=25`)

Petición:
```json
{
  "latitude_ne": 40.55,
  "longitude_ne": -0.25,
  "latitude_sw": 39.35,
  "longitude_sw": -3.80,
  "power_min": 50,
  "connector_types": ["IEC_62196_T2_COMBO"]
}
```

Respuesta (extracto saneado):
```json
{
  "data": [
    {
      "id": "00262546-1919-438c-b762-3872b4dec68b",
      "status": "AVAILABLE",
      "name": "Repsol ES, CRED Avda De Los Rosales",
      "address": "Avda De Los Rosales",
      "postal_code": "28041",
      "state": null,
      "country": "ESP",
      "owner": {
        "name": "REPSOL SOLUCIONES ENERGÉTICAS SA"
      },
      "coordinates": {
        "latitude": "40.3612",
        "longitude": "-3.6891"
      },
      "evses": [
        {
          "evse_id": "ES*REP*E0001",
          "status": "AVAILABLE",
          "connectors": [
            {
              "standard": "IEC_62196_T2_COMBO",
              "format": "CABLE",
              "max_electric_power": 50000,
              "tariffs": [
                {
                  "human": ["0.48 EUR/kWh"],
                  "tariff": {
                    "currency": "EUR",
                    "elements": [
                      {
                        "price_components": [
                          {
                            "type": "ENERGY",
                            "price": 0.48,
                            "vat": 21.0,
                            "step_size": 1
                          }
                        ],
                        "restrictions": null
                      }
                    ]
                  }
                }
              ]
            }
          ]
        }
      ],
      "source_type": "OCPI"
    }
  ],
  "pagination": {
    "page": 1,
    "per_page": 25,
    "next": 2,
    "prev": null,
    "total_count": 911,
    "total_pages": 37
  }
}
```

## 3. Tarifas OCPI en vivo observadas en REVE (`2026-12-23`)

| CPO en REVE (`owner.name`) | Emplazamientos >=50 kW CCS2 | 50–100 kW DC observado | >=150 kW DC observado | Notas |
|---|---|---|---|---|
| `Tesla Spain SLU` | 107 | — | `0.53 EUR/kWh` (`human`; tramos `0.28` valle / `0.61` punta) | Supercharger abierto a no-Tesla sin suscripción. |
| `Zunder` | 257 | `0.45 EUR/kWh` | `0.70 EUR/kWh` | Precio dinámico por estación/franja. |
| `IONITY GmbH` | 45 | — | `0.66 EUR/kWh` (350 kW) | Pago directo sin suscripción (IONITY Direct/Go). |
| `IBERDROLA CLIENTES S.A.U` / `Iberdrola \| bp pulse` | 866 / 488 | `0.54 EUR/kWh` (50 kW) | `0.60 EUR/kWh` (150 kW bp pulse; hasta `0.68` en 180 kW) | Red pública sin plan mensual. |
| `ENDESA X WAY, S.L.` | 967 | `0.45 EUR/kWh` diurno (`0.38` noche) | `0.57 EUR/kWh` diurno (`0.48` noche) | Tarifas OCPI con franjas horarias y `max_power`. |
| `Wenea Services Spain, S.L.` | 102 | `0.49 EUR/kWh` | `0.59 EUR/kWh` (240 kW) | Pago por uso sin suscripción Everyday. |
| `REPSOL SOLUCIONES ENERGÉTICAS SA` | 1215 | `0.48 EUR/kWh` | `0.56 EUR/kWh` (150 kW) | Waylet pago por uso sin tarifa plana. |
| `EDP CLIENTES SAU` | 113 | `0.51 EUR/kWh` (60 kW) | `0.53 EUR/kWh` (185–200 kW) | Pago por uso público. |

## 4. Decisión de arquitectura para `clients/ev_chargers.py`

1. **Fuente primaria (`reve_live`)**: `POST https://www.mapareve.es/api/public/v1/locations?page=1&per_page=25` con `power_min=50` y `connector_types=["IEC_62196_T2_COMBO"]`.
   - Para evitar descargar cientos de emplazamientos urbanos irrelevantes de grandes ciudades, se trocea la polilínea de la ruta en ventanas compactas a lo largo del corredor (máx. 6 cajas acotadas, máx. 2 páginas por caja, timeouts cortos de 12 s).
   - Cuando un conector CCS2 incluye precio `ENERGY` en `tariffs`, se usa directamente con `price_source="reve_live"`; cuando `tariffs` está vacío o es ambiguo, se aplica el catálogo curado `ev_cpo_catalog.json` con `price_source="cpo_curated"`.
   - Los cargadores compactados se persisten en SQLite `cache_ev_chargers` (TTL 24 h).
2. **Fallback secundario (`overpass_live`)**: si REVE falla (HTTP 403/429/5xx, timeout o desafío Imperva inesperado), se consulta Overpass (`https://overpass-api.de/api/interpreter`) buscando `amenity=charging_station` con `socket:type2_combo` y potencia DC `>= 50 kW` en la caja del corredor, asignando tarifas desde `ev_cpo_catalog.json` (`price_source="cpo_curated"`) y cacheando en `cache_ev_chargers`.
3. **Degradación offline / caché stale**: en `--offline` o fallo total de red, se recupera `db.get_stale_ev_chargers_cache(cache_key)` marcando `degraded_mode=True` y aviso explícito.
