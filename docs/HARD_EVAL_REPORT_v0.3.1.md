# Informe Técnico Hard Eval — `peseta v0.3.1-hardening`

Fecha: `2026-12-20` · Rama: `v0.3.1-hardening` (creada desde `main` `v0.3.0`) · Sin merge a `main` ni tags nuevos.

---

## 1. Catálogo de bugs y edge cases cazados y corregidos

| ID | Severidad | Módulo | Reproducción / Hallazgo real | Fix aplicado | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **HE-01** | **Critical** | `peseta_server/routing/optimizer.py` | Valhalla aplica por defecto un límite de `400.000 m` en `/sources_to_targets` (`error_code: 154`), rompiendo con `422` **todas** las rutas largas de España (`A Coruña -> Almería` 1.133 km, `Málaga -> Logroño` 849 km, `A Coruña -> San Sebastián` 640 km). | Preselección por precio en corredor PostGIS para estaciones `> 350 km` y fallback ante `FuelError` en matriz, manteniendo la validación exacta de desvío `/route` en Pasada 2. | `6f1fa0f` |
| **HE-02** | **High** | `peseta_server/routing/geocoder.py` | El respaldo a Nominatim estaba protegido con `if owns_client and ...`, pero `main.py` inyecta `shared_http_client` (`owns_client=False`). Ante los `503` reales de Photon, **el fallback era código muerto en producción**. | Flag explícito `enable_nominatim_fallback: bool = True` independiente de `owns_client` + segundo intento ibérico (`countrycodes="es,pt,ad,fr"`). | `6f1fa0f` |
| **HE-03** | **High** | `infra/Dockerfile.server` | Al añadir `readme = "README.md"` y `license-files = ["LICENSE"]` en `packages/{core,cli}` (PyPI Metadata 2.5), el rebuild Docker de `api`/`worker` falló con `OSError: Readme file does not exist`. | Copiar `README.md` y `LICENSE` de `core` y `cli` en `infra/Dockerfile.server`. | `6f1fa0f` |
| **HE-04** | **High** | `peseta_server/workers/cnmc.py` | En ofertas CNMC multiperiodo (`41` ofertas activas), el parser tomaba ciegamente `periodos[0]`. En `TARIFA HOGAR`, `periodos[0].fechaHasta` expiró el **`2023-06-06`** mientras `periodos[1]` estaba vigente. | Nuevo `_select_active_electricity_period`: descarta periodos con `fechaHasta < reference_date` (fallback al último periodo válido). | `6f1fa0f` |
| **HE-05** | **High** | `peseta_server/workers/cnmc.py` | En `Gas a precio de coste RL1/RL2/RL3` (Adelfas), la descripción incluía un recargo de gestión oculto (`Gestión de compra Adelfas: 0,15€/día`, `~4,57 €/mes`) que el parser ignoraba (`RL1`: `5,167` en vez de `9,732625 €/mes`). | Nuevo `_extract_gas_management_fee`: detecta `€/día` y `€/mes`, lo suma al término fijo real (`* 30,4375`) y lo anota en `conditions_json["notes"]`. | `6f1fa0f` |
| **HE-06** | **Medium** | `peseta_server/workers/cnmc.py` | Se ingestaban clones administrativos de CNMC (`clon Plan Estrella Dúo`, `131 -> 130` ofertas luz) y se descartaban `serviciosObligatorios=True` (`21` luz / `16` gas) y restricciones de `territorio` (`07***`, `35***,38***`, CPs únicos). | Filtrado de ofertas `clon `, persistencia de `servicios_obligatorios` y `territorio` en `conditions_json` con notas legibles. | `6f1fa0f` |
| **HE-07** | **High** | `peseta_cli/services/insurance.py` | `validate_safe_output_path` bloqueaba `..`, extensiones y escapes relativos fuera de `cwd`, pero permitía un *symlink* absoluto directo hacia un fichero permitido. | Comprobación explícita `if expanded.is_symlink(): raise InsuranceError(...)`. | `1f3f1ea` |
| **HE-08** | **Medium** | `peseta_core/electricity/simulator.py` | Con precios PVPC negativos (`-0,05 €/kWh`) que dejaban `sub_power + sub_energy < 0`, el descuento de bono social podía resultar negativo (encareciendo la factura). Además faltaba aviso de topes anuales RD 897/2017. | Clamp `max(0, sub_power + sub_energy)` en base del descuento + aviso informativo cuando el consumo anualizado supera `1.587 kWh/año` y confirmación de exclusión sobre financiación obligatoria. | `1f3f1ea` |
| **HE-09** | **Medium** | `peseta_core/telco/optimizer.py` | `_solve_lines_for_base` usaba DFS recursivo `3^N` para asignar líneas móviles a slots incluidos/extra/standalone. | Sustituido por DP exacto memoizado sobre `(pos, inc_left, ext_left)` (`O(N * inc * ext)`): **`1,81 ms` de media** en peor caso de 10 líneas heterogéneas + 1000 Mbps + fijo (límite 250 ms). | `1f3f1ea` |
| **HE-10** | **Medium** | `peseta_cli/storage/db.py` | `PRAGMA journal_mode = WAL` se ejecutaba antes de `busy_timeout` en cada conexión (incluso lecturas) y un JSON truncado en `cache_catalogs` rompía a los consumidores. | `timeout=30.0`, `busy_timeout=10000`, `synchronous=NORMAL`, `WAL` únicamente en `_init_schema`, y `_validate_or_evict_catalog_json` que descarta filas corruptas con warning. | `937ea59` |
| **HE-11** | **Low/Med** | `maps_url.py`, `gas/qr.py`, `grounding.py`, `redactor.py` | IPv4 ofuscadas (`0x7f000001`, `0177.0.0.1`, `127.1`) caían en error genérico de allowlist; QRs de gas doblemente codificados (`%252C`); saltos de línea a mitad de cifra en PDFs; IBAN partido en 3 líneas indentadas. | `_is_obfuscated_ipv4`, `unquote` defensivo de 1 pasada, regex `_MID_NUMBER_BREAK_RE` (manteniendo rechazo de 1 céntimo) y span `{0,8}` en IBAN. | `6f1fa0f` / `1f3f1ea` |
| **HE-12** | **High** | `peseta_core/gas/qr.py` | `pcs_val = _parse_decimal_aliases(...) or DEFAULT_PCS_KWH_PER_M3` trataba `Decimal("0")` como falso y sustituía silenciosamente `pcs=0` por `11,85` en vez de lanzar `GasQrParseError`. | Comparación explícita `is None` antes de aplicar el PCS por defecto. | `ee622c7` |
| **HE-13** | **Medium** | `peseta_core/insurance/legal.py` | `subtract_calendar_months(date(1, 1, 1), 12)` comprobaba `total_months < 0` en lugar de `total_months < 12`, lanzando `ValueError: year 0 is out of range` en lugar de `InsuranceError`. | Umbral corregido a `total_months < 12`. | `ee622c7` |
| **HE-14** | **High (Ops)** | `infra_default` NAT / `PESETA_FORWARDED_ALLOW_IPS` / `peseta_cli` | El tráfico loopback `127.0.0.1:8010->8000` llega al contenedor `infra-api-1` desde el gateway NAT `10.0.5.1` (`infra_default`), fuera de `10.0.1.0/24` (`coolify`). Detrás de Coolify HTTPS (`10.0.1.5`) **sí** se confía en `X-Forwarded-For`; pero por loopback NAT sin Traefik todos los tests comparten un único cubo (`429` tras 15 rutas/min) y la CLI absorbía el `429`. | **Resuelto en `v0.3.1`**: se mantiene la configuración conservadora de `PESETA_FORWARDED_ALLOW_IPS` (no se abre `10.0.0.0/8`) y el cliente propaga explícitamente `VpsRateLimitedError` + `Retry-After` + `CliErrorEnvelope` (`rate_limited`). | `141155e` |

---

## 2. Auditoría forense del catálogo CNMC live (`130` luz + `193` gas)

Se inspeccionó el JSON crudo de `https://comparador.cnmc.gob.es/api/APIPublica/ofertas` (`377` registros, `158` electricidad activas, `197` gas activas) junto con la base PostgreSQL local:

- **Bugs reales de parser corregidos:** periodos caducados (`TARIFA HOGAR`, `fechaHasta=2023-06-06`), clones administrativos (`clon Plan Estrella Dúo`, `131 -> 130`), omisión de `serviciosObligatorios` (`21` luz, `16` gas) y ámbito `territorio`, y recargo diario oculto de gestión en gas (`Adelfas: 0,15 €/día` → `RL1 9,732625 €/mes`, `RL2 14,868625 €/mes`, `RL3 23,282625 €/mes`).
- **Anomalías reales de origen CNMC confirmadas (no bugs del parser):**
  - `ENERGIA NUFRI - SIN/CON HORARIOS`: publica `P2 (32,225485) > P1 (32,204315)` directamente en `APIPublica`.
  - `Tarifa web RL.1` (`2,133659 €/mes`): precio fijo real indexado TTF, no confusión `€/día` vs `€/mes`.
  - `preciofijo = 0,750941` en `126` ofertas eléctricas: corresponde al alquiler mensual de contador sin IVA; el filtro `_MAX_NON_INDEXED_FIXED_FEE_EUR_MONTH = 1,00` lo excluye correctamente (`Máis Estable` conserva `2,48 €/mes`).
  - `125/130` pares `(marketer, tariff_name)` únicos en luz tras deduplicación (variantes territoriales o revisiones vigentes); `193/193` únicos por `(marketer, tariff_name, toll)` en gas.
  - `101` ofertas eléctricas en Postgres muestran ahora notas explícitas de ámbito territorial / servicios obligatorios.
- **Refresco en vivo ejecutado:** `CNMC_REFRESH: live_ok elec=130 gas=193` y `scripts/hard_eval_live.py` → **`HARD_EVAL_LIVE_OK=True`** (`0` anomalías, `8/8` homónimos LATAM en España, `14/14` vectores SSRF bloqueados).

---

## 3. Estado HTTPS en Coolify (sin tocar Coolify, `n8n`, `postgres` ni `valhalla`)

### Endurecimiento activo en `infra-api-1` (`version: "0.3.0"`)
- `PESETA_FORWARDED_ALLOW_IPS=127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12` (confía en `coolify-proxy` `10.0.1.5`).
- Rate limiter en memoria con cota de `10.000` IPs: `POST /v1/fuel/optimize-route` (`15/min`), `GET /v1/geocode` (`30/min`), lecturas `/v1/*` (`120/min`) → `429` + `Retry-After` verificado en vivo.
- `BodySizeLimitMiddleware` ASGI puro (`64 KiB`) → `413 Payload Too Large` verificado en vivo (`70 KB` POST).
- Cabeceras de seguridad (`nosniff`, `DENY`, `no-referrer`, `permissions-policy`), preservación de `Cache-Control` en GET cacheados y `no-store` en errores.
- Timeout `25s` en rutas (`504`) y cota `waypoints <= 5`, `origin/destination <= 256`, `maps_url <= 4096`.
- Aislamiento intacto: `infra-postgres-1`, `infra-valhalla-1` y `infra-worker-1` no publican puertos al host.

### Manifiestos creados y activación en 30 segundos
- Override Compose: [`infra/docker-compose.coolify-https.yml`](../infra/docker-compose.coolify-https.yml) (conecta **únicamente** `api` a la red externa `coolify`).
- Alternativa file-provider: [`infra/coolify-traefik-dynamic.example.yaml`](../infra/coolify-traefik-dynamic.example.yaml).
- Guía completa: [`docs/DEPLOY_COOLIFY_HTTPS.md`](DEPLOY_COOLIFY_HTTPS.md).

```bash
# Tras crear DNS A -> IP del VPS y añadir en infra/.env:
#   PESETA_PUBLIC_DOMAIN=api-peseta.tu-dominio.es
#   PESETA_ALLOWED_HOSTS=api-peseta.tu-dominio.es,127.0.0.1,localhost
cd /home/fabio/projects/peseta-cli
docker compose --env-file infra/.env \
  -f infra/docker-compose.yml \
  -f infra/docker-compose.coolify-https.yml \
  up -d api
curl -fsSi https://api-peseta.tu-dominio.es/v1/health
export PESETA_API_URL=https://api-peseta.tu-dominio.es
```

---

## 4. Estado PyPI Trusted Publishing (OIDC)

### Disponibilidad real verificada (`2026-12-20`)
- `https://pypi.org/pypi/peseta/json`: **HTTP 404 (libre)** · `test.pypi.org`: **HTTP 404 (libre)**.
- `https://pypi.org/pypi/peseta-core/json`: **HTTP 404 (libre)** · `test.pypi.org`: **HTTP 404 (libre)**.
- `https://pypi.org/pypi/peseta-cli/json`: HTTP 404 (libre) — no necesario.

### Empaquetado y workflow OIDC listos
- `packages/core` y `packages/cli` cumplen **Core Metadata 2.5** (`License-Expression: MIT`, `License-File: LICENSE`, `README.md`, `authors`, `keywords`, `classifiers`, `[project.urls]`).
- `peseta` fija `Requires-Dist: peseta-core<0.4.0,>=0.3.1` sin `file://` ni referencias `@ ` de workspace. Verificado en wheels aislados: `uvx --no-cache --from dist/peseta-0.3.1-py3-none-any.whl --with dist/peseta_core-0.3.1-py3-none-any.whl peseta --version` → `peseta 0.3.1`.
- [`.github/workflows/release.yml`](../.github/workflows/release.yml) actualizado a Node 24 (`actions/checkout@v7`, `astral-sh/setup-uv@v10.4.2`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`) y `pypa/gh-action-pypi-publish@release/v1` con `id-token: write`, publicando **`peseta-core` primero** y **`peseta` después** (`skip-existing: true`).
- Guía con los campos exactos a copiar en `pypi.org`: [`docs/PYPI_TRUSTED_PUBLISHING.md`](PYPI_TRUSTED_PUBLISHING.md).

---

## 5. Backlog priorizado para `v0.4.0` (basado exclusivamente en evidencia del Hard Eval)

1. **Prioridad alta — Ranking Nominatim para destinos transfronterizos:** `Badajoz -> Lisboa` resolvió `"Lisboa"` a una calle/núcleo de Tarragona (`el Romaní, el Vendrell, 43820, España`, `959 km`) porque `_fetch_nominatim` consulta `countrycodes="es"` sin valorar `addresstype`/`importance`. Priorizar coincidencias `city`/`town`/`municipality` o `importance` alta evita falsos positivos ibéricos manteniendo los 8/8 homónimos LATAM dentro de España.
2. **Prioridad alta — Filtrado y badges de `serviciosObligatorios` / `territorio` en CLI y TUI:** hoy `cnmc.py` ya los persiste en `conditions_json["notes"]`, pero `compare_tariffs` aún puede posicionar en Top 3 una oferta con `servicios_obligatorios=True` o restringida a otro código postal (`07***`, `35***,38***`). Añadir flag `--solo-sin-servicios` y filtrado por `territorio` de `peseta perfil`.
3. **Prioridad media — Aislamiento de rate limit en tests de integración locales:** hoy `test_hard_eval_geospatial_live.py` (8 rutas) + `test_live_stack_e2e.py` (8 rutas) suman 16 peticiones desde el gateway NAT `10.0.5.1` (`> 15/min`). Separar la batería o configurar una ventana/override explícito para CI/staging sin relajar producción.
4. **Prioridad media — Tiles transfronterizos opcionales (Portugal/Andorra):** `valhalla_tiles.tar` cubre únicamente España. Añadir un profile opcional `iberia` en `infra/valhalla/build_tiles.sh` si se quieren rutas `Badajoz -> Lisboa` reales.
5. **Prioridad media — Descomposición de `packages/cli/src/peseta_cli/cli.py` (`88%` cobertura, `823` stmts):** extraer renderers de tablas Rich a módulos propios para mejorar mantenibilidad y acercar `peseta_cli` al `95%`.
6. **~~Prioridad media — Propagación explícita de `429` en `peseta_cli/services/fuel.py`~~ (Resuelto en `v0.3.1`):** implementado `VpsRateLimitedError` + lectura de `Retry-After` + `CliErrorEnvelope` (`rate_limited`) para no confundir *rate limiting* con caída del backend de rutas.
7. **Prioridad baja — Vigilancia de dependencias transitivas de `fastmcp`:** `jsonschema` y `pyyaml` siguen presentes en `uv export --package peseta --no-dev` únicamente como transitivas de `fastmcp`/`mcp` (cero deps prohibidas de servidor, ML/NLP/PDF, Langfuse o dev). Revisar en futuras releases de `fastmcp`.
