# Fuentes verificadas — Frente B (Telco OMVs, Streaming/TV, Directorio Aseguradoras y DGSFP)

Fecha de verificación: **2026-12-23**  
Regla aplicada: **Cero datos inventados**. Todo campo no verificable en una fuente pública abierta figura explícitamente como `[CANAL_NO_VERIFICADO]`.

---

## 1. Telco OMVs añadidos a `telco_catalog_curated.json`

| Operador | `fiber_network` | `mobile_network` | Estado / Notas de verificación | Fuentes de referencia |
| :--- | :--- | :--- | :--- | :--- |
| **Adamo** | `adamo` (FTTH propia rural) | `masorange` (5G) | Tarifas Caaalma y Solo Móvil/Fibra verificadas (IVA incl.). Perm. 12m en fibra, 0m en solo móvil. | `https://www.adamo.es/`, Roams, RedesTelecom, Selectra |
| **Avatel** | `avatel` (FTTH propia rural/semiurbana) | `masorange` (migración 5G) | No comercializa solo móvil independiente. Incluye promoción Prime 12m en convergente; subida IPC +3,1% aplicada desde feb 2026. | `https://www.avatel.es/`, Europa Press, Comparaiso, BandaAncha |
| **Silbö** | `masorange` (Aire/Suma mayorista) | `masorange` | **AVISO**: Autorización de desconexión de la CNMC por impagos mayoristas. Tarifa registrada exclusivamente como **referencia histórica** con aviso explícito en `notes`. | Selectra, Xataka Móvil, BandaAncha, Economía Digital |
| **Suop** | `orange` | `orange` (5G) | Convergentes incluyen 2 líneas móviles gratis, sin teléfono fijo, permanencia 3m en fibra; solo móvil desde 3,50 €/mes sin permanencia. | `https://www.suop.es/`, Roams, ADSLZone |
| **Hits** | `masorange` | `masorange` (5G) | Integrado en Grupo MasOrange. Fibra incluye fijo; perm. 12m en fibra. | `https://www.hitsmobile.es/`, Kelisto, Xataka Móvil |
| **Lemmon** | `orange` | `orange` (5G) | Solo Fibra 600 (19,90 €/mes, perm. 12m), Solo Móvil 100 GB (5,00 €/mes), 150 GB (12,00 €/mes), Convergente 1 Gbps + 200 GB (28,90 €/mes, línea adicional 5 €/mes). | `https://www.lemmon.es/`, SinComisiones, Comparaiso, BandaAncha |

### Nota sobre test heredado `test_v032_ux_and_valhalla_fallback.py`
En `tests/unit/test_v032_ux_and_valhalla_fallback.py:272`, una aserción previa fija `primary_operator in {"Finetwork", "Lowi", "Simyo", "Pepephone"}` cuando se excluye la red `movistar`. Con los precios reales verificados de **Lemmon** (`lemmon-fibra-600` 19,90 € + `lemmon-movil-100` 5,00 € = 24,90 € o `lemmon-conv-1000-200` 28,90 € + 2 líneas extra 5 € = 38,90 € sobre red `orange`), Lemmon supera realmente a Finetwork (39,70 €). No se han alterado precios reales ni se ha editado ese test fuera del alcance de Frente B.

---

## 2. Catálogo público de Streaming/TV (`streaming_catalog_curated.json`)

| Servicio (`service_id`) | Plan base de referencia | Precio mensual (IVA incl.) | Fuente oficial | Notas |
| :--- | :--- | ---: | :--- | :--- |
| `netflix` | Estándar con anuncios | 8,99 € | `https://www.netflix.com/es/` | Sin anuncios: 14,99 €/mes; Premium 4K: 21,99 €/mes. |
| `dazn` | Fútbol o Motor (sin permanencia) | 29,99 € | `https://www.dazn.com/es-ES/welcome` | Baloncesto desde 9,99 €/mes; Total/Premium sin permanencia: 44,99 €/mes. |
| `prime` | Amazon Prime mensual | 4,99 € | `https://www.amazon.es/prime` | Anual: 49,90 €/año (~4,15 €/mes); sin anuncios +1,99 €/mes. |
| `max` | Básico con anuncios | 6,99 € | `https://www.hbomax.com/es/es` | Estándar: 10,99 €/mes; Premium 4K: 15,99 €/mes. |
| `disney` | Estándar con anuncios | 6,99 € | `https://www.disneyplus.com/es-es` | Estándar sin anuncios: 10,99 €/mes; Premium 4K: 15,99 €/mes. |
| `movistar_plus` | OTT independiente | 9,99 € | `https://www.movistarplus.es/` | Anual: 99,90 €/año (~8,33 €/mes). |

### Paquetes convergentes con streaming/TV verificado añadidos
- **Pepephone**: `pepephone-conv-600-60-streaming` (60,00 €/mes) y `pepephone-conv-1000-375-streaming` (68,00 €/mes) — incluyen `netflix`, `prime`, `max`, `disney` (planes con anuncios; sin permanencia). Fuentes: `pepephone.com`, Kelisto, Roams.
- **Orange**: `orange-conv-cine-series-600` (73,00 €/mes, `netflix`) y `orange-conv-cine-series-2-1000` (93,00 €/mes, `netflix`, `prime`, `disney`, `max`). Fuentes: `orange.es`, Comparaiso, MundoPlus.
- **Vodafone**: `vodafone-conv-600-tv-streaming` (68,00 €/mes, `netflix`, `prime`, `max`, `disney`). Fuentes: `vodafone.es`, TeComparoTodo.

No se incluyó paquete miMovistar con Netflix+DAZN al no confirmarse una tarifa plana vigente única sin configuraciones modulares adicionales.

---

## 3. Directorio de 14 Aseguradoras (`insurers_spain.json`) y DGSFP

Sin teléfonos ni CIFs almacenados para preservar estrictamente la política cero-PII. Los correos corporativos SAC verificados se permiten únicamente mediante coincidencia literal exacta (minúsculas) en `packages/core/src/peseta_core/privacy/redactor.py` cargada de forma perezosa desde `insurers_spain.json`.

| Aseguradora | Razón social | Correo SAC | Correo Bajas | Dirección postal SAC | Motivo `[CANAL_NO_VERIFICADO]` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Mapfre | MAPFRE ESPAÑA, COMPAÑÍA DE SEGUROS Y REASEGUROS, S.A. | `reclamaciones@mapfre.com` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos 281, 28220 Majadahonda (Madrid) | Bajas canalizadas vía Área de Clientes, app u oficina física; sin buzón público único de bajas. |
| Mutua Madrileña | Mutua Madrileña Automovilista, Sociedad de Seguros a Prima Fija | `reclamaciones@mutua.es` | `[CANAL_NO_VERIFICADO]` | Paseo de la Castellana, 33, 28046 Madrid | Sin buzón público único de bajas (Área Personal / burofax). |
| Línea Directa | Línea Directa Aseguradora, S.A., Compañía de Seguros y Reaseguros | `reclamaciones@lineadirecta.es` | `[CANAL_NO_VERIFICADO]` | Isaac Newton, n.º 7, 28760 Tres Cantos (Madrid) | Sin email específico de bajas (Área de Cliente / escrito certificado). |
| AXA | AXA Seguros Generales, S.A. de Seguros y Reaseguros | `centro.reclamaciones@axa.es` | `[CANAL_NO_VERIFICADO]` | Calle Emilio Vargas, 6, 28043 Madrid | Bajas vía My AXA o burofax/carta certificada. |
| Allianz | Allianz, Compañía de Seguros y Reaseguros, S.A. | `ddc@allianz.es` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos n.º 38, 08080 Barcelona | Bajas vía myAllianz, teléfono o escrito fehaciente. |
| Verti | Verti Aseguradora, Compañía de Seguros y Reaseguros, S.A. | `[CANAL_NO_VERIFICADO]` | `[CANAL_NO_VERIFICADO]` | Apdo. Correos 61202, 28080 Madrid | Verti no publica email abierto de SAC ni de bajas; centraliza en Oficina Internet y postal. |
| Pelayo | Pelayo, Mutua de Seguros y Reaseguros a Prima Fija | `garantia@pelayo.com` | `[CANAL_NO_VERIFICADO]` | Calle Santa Engracia 67-69, 28010 Madrid | Sin buzón exclusivo de bajas verificado (Oficina Online / Servicios Centrales). |
| Reale | Reale Seguros Generales, S.A. | `serviciodeatencionydefensa.clientes@reale.es` | `contactcenter.ret@reale.es` | C/ Príncipe de Vergara, 125, 28002 Madrid | Ambos correos verificados en fuentes públicas (se recomienda acompañar con medio fehaciente si urge). |
| Adeslas | SegurCaixa Adeslas, S.A. de Seguros y Reaseguros | `titsac@segurcaixaadeslas.es` | `[CANAL_NO_VERIFICADO]` | Torre de Cristal, P.º Castellana 259-C, 28046 Madrid | Sin email abierto exclusivo de bajas (Área de Cliente / SAC postal). |
| Sanitas | Sanitas, S.A. de Seguros | `reclamaciones@sanitas.es` | `[CANAL_NO_VERIFICADO]` | C/ Ribera del Loira, 52, 28042 Madrid | Bajas por canales oficiales o escrito postal; sin buzón exclusivo de bajas verificado. |
| Caser | Caja de Seguros Reunidos, Compañía de Seguros y Reaseguros, S.A. (CASER) | `defensa-asegurado@caser.es` | `[CANAL_NO_VERIFICADO]` | Avda. de Burgos, 109, 28050 Madrid | Sin correo abierto exclusivo de bajas. |
| Zurich | Zurich Insurance Europe AG, Sucursal en España | `defensacliente-es@zurich.com` | `[CANAL_NO_VERIFICADO]` | C/ Acanto, 22, 28045 Madrid | Formulario oficial verificado en `https://www.zurich.es/seguros/defensa-cliente`. Sin email de bajas abierto. |
| Generali | GENERALI España de Seguros y Reaseguros, S.A. | `reclamaciones.es@generali.com` | `[CANAL_NO_VERIFICADO]` | Plaza de Manuel Gómez-Moreno, 5, 28020 Madrid | Sin buzón abierto exclusivo de bajas. |
| Occident | Occident GCO, S.A.U. de Seguros y Reaseguros | `defensa.cliente@occident.com` | `[CANAL_NO_VERIFICADO]` | Avda. Alcalde Barnils, 63, 08174 Sant Cugat del Vallès, Barcelona | Marca unificada de Catalana Occidente (GCO). Sin email abierto único de bajas. |

### DGSFP (Servicio de Reclamaciones)
- **Nombre oficial:** Dirección General de Seguros y Fondos de Pensiones (DGSFP) — Servicio de Reclamaciones
- **Dirección postal:** Paseo de la Castellana, 44, 28046 Madrid
- **Sede Electrónica:** `https://www.sededgsfp.gob.es`
- **Portal institucional:** `https://dgsfp.mineco.gob.es`
- **Normativa previa obligatoria:** Orden ECO/734/2004, de 11 de marzo (reclamación previa ante SAC / Defensor del Cliente).
