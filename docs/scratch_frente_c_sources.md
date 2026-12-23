# Frente C — Live Source Probes (REE Islands + CNMC Offers)

Date: 2026-12-23
User-Agent: `peseta-cli/0.4.0 (+https://github.com/FabioBuron/peseta-cli)`

## 1. REE `apidatos.ree.es` PVPC (`precios-mercados-tiempo-real`)

Endpoint: `https://apidatos.ree.es/es/datos/mercados/precios-mercados-tiempo-real`
Test window: `2026-04-01T00:00` .. `2026-04-01T23:59`, `time_trunc=hour` (1 day per territory).

| Territory | `geo_id` | `geo_limit` | HTTP | Series | Points | Sum (€/MWh) | First (`00:00+02:00`) | Last (`23:00+02:00`) |
| --- | ---: | --- | ---: | --- | ---: | ---: | ---: | ---: |
| Península | `8741` | `peninsular` | 200 | `1001` (`PVPC`) | 24 | `2990.94` | `79.33` | `109.79` |
| Canarias | `8742` | `canarias` | 200 | `1001` (`PVPC`) | 24 | `2990.94` | `79.33` | `109.79` |
| Baleares | `8743` | `baleares` | 200 | `1001` (`PVPC`) | 24 | `2990.94` | `79.33` | `109.79` |
| Ceuta | `8744` | `ceuta` | 200 | `1001` (`PVPC`) | 24 | `2991.07` | `79.33` | `109.79` |
| Melilla | `8745` | `melilla` | 200 | `1001` (`PVPC`) | 24 | `2991.07` | `79.33` | `109.79` |

### Observed differences (`8741` Península vs `8744` Ceuta)
- `2026-04-01T10:00:00.000+02:00`: `173.89` vs `104.56`
- `2026-04-01T14:00:00.000+02:00`: `109.22` vs `178.57`
- `2026-04-01T18:00:00.000+02:00`: `181.75` vs `112.39`
- `2026-04-01T22:00:00.000+02:00`: `115.96` vs `185.43`

### Parameter variants tested
- Omitting `geo_limit` with `geo_ids=8742` -> HTTP 200
- `geo_limit=peninsular&geo_ids=8743` -> HTTP 200
- `geo_limit=baleares&geo_ids=8743` -> HTTP 200
- `geo_limit=ccaa&geo_ids=8742` -> HTTP 200

All 5 canonical `(geo_id, geo_limit)` pairs (`8741/peninsular`, `8742/canarias`, `8743/baleares`, `8744/ceuta`, `8745/melilla`) return HTTP 200 and 24 hourly PVPC points with Ceuta/Melilla showing distinct hourly series.

## 2. CNMC `APIPublica` (`ofertas` & `parametros`)

- `GET https://comparador.cnmc.gob.es/api/APIPublica/ofertas` (without `?fecha=...`): HTTP 500 (`Se ha producido un error interno`).
- `GET https://comparador.cnmc.gob.es/api/APIPublica/ofertas?fecha=23/12/2026`: HTTP 200, `1,538,961` bytes, `380` offers.
- `GET https://comparador.cnmc.gob.es/api/APIPublica/parametros?fecha=23/12/2026`: HTTP 200, `21,356` bytes.
  - Observed TUR keys: `TUR1f=3.83`, `TUR1g=0.05252590`, `TUR2f=8.17`, `TUR2g=0.05042762`, `TUR3f=19.32`, `TUR3g=0.04698799`.
  - No surplus/excedentes key exists in `parametros`.

### Observed `territorio` field values across all 380 offers
CNMC exposes a single top-level geo field `territorio` using comma-separated 5-character postal code wildcard masks (12 unique values):

| `territorio` pattern | Count | Meaning |
| --- | ---: | --- |
| `0****,1****,2****,30***,31***,32***,33***,34***,36***,37***,39***,4****,50***,07***,35***,38***` | 128 | Península + Baleares + Canarias (excluye Ceuta `51***` y Melilla `52***`) |
| `01***,02***,03***,04***,05***,06***,08***,09***,1****,2****,30***,31***,32***,33***,34***,36***,37***,39***,4****,50***` | 119 | Solo Península (excluye Baleares, Canarias, Ceuta, Melilla) |
| `0****,1****,2****,30***,31***,32***,33***,34***,36***,37***,39***,4****,50***` | 59 | Península + Baleares (`0****` incluye `07***`; excluye Canarias, Ceuta, Melilla) |
| `*****` | 58 | Nacional completo |
| `07***` | 5 | Solo Baleares (`Luz Fija`, `Luz Eficiente`, `TARIFA RL.1/2/3 BALEARES`) |
| `02***,03***,...,22***` (30 provincias) | 3 | Multi-provincia regional |
| `46610` | 2 | Municipio específico (`2.0TD FIJA`, `3.0TD`) |
| `08***,17***,25***,43***` | 2 | Solo Cataluña (`CONSTANTE`, `CONSTANTE 3 PERIODOS`) |
| `28999` | 1 | `clon Plan Estrella Dúo` (CP específico) |
| `35***,38***` | 1 | Solo Canarias (`DISA ALISIOS`) |
| `33***,39***,30***,01***,20***,48***` | 1 | Regional (Asturias/Cantabria/Murcia/País Vasco) |
| `08001,08002,...` | 1 | Área metropolitana de Barcelona (`TARIFA FIJA CLÁSICA - 2.0TD`) |

No structured fields exist for `ambitoGeografico`, `provincias`, `comunidades`, or `islas`. All `electricidad` keys observed: `potenciaContratadaMinima`, `potenciaContratadaMaxima`, `consumoEnergiaMinimo`, `consumoEnergiaMaximo`, `energiaVerde`, `tipoPlanElectricidad`, `permanenciaElec`.

### Observed solar surplus / autoconsumo mentions in `descripcion`
13 offers mention `excedente`, `autoconsumo`, or `compensación` (no dedicated JSON field exists):

- `Batería Virtual`: `Precio energía excedentaria del autoconsumo 0,06 €/kWh`
- `Plan Ahorro solar`: mentions autoconsumo sin tarifa explícita de excedentes
- `DISA ALISIOS`: `No compatible con puntos de suministro con Autoconsumo.`
- `ENERGIA NUFRI - UNIVERSAL SIN HORARIOS` / `CON HORARIOS` / `SIN HORARIOS` / `CON HORARIOS`: `compensada a un precio fijo de 40€/MWh` (`0.04 €/kWh`)
- `ENERGIA NUFRI - SOLAR`: `compensada a 60 €/MWh` (`0.06 €/kWh`)
- `Tarifa Facil`: `Compensación de excedentes: 0.03 €/kWh`
- `SOLAR` (Iner): `compensación de excedentes a 0,03 €/kWh` (o `0,08 €/kWh` con instalación propia)
- `Por Uso Luz` / `Noche Luz`: `Compensación de Excedentes generados a 0,06€/kWh`
- `LORENZO`: `Precio Excedentes 0,045€/kWh`

Conservative default reference rate chosen when CNMC does not disclose an explicit surplus price: `0.05 €/kWh` (midpoint of observed live range `0.03–0.06 €/kWh`).
