# Auditoría de Seguridad y Privacidad (`peseta v0.2.0`)

Este documento resume el modelo de amenazas, los controles fail-closed y los resultados reproducibles de la auditoría Red-Team ejecutada sobre los tres paquetes del monorepo (`peseta-core`, `peseta`, `peseta-server`).

## 1. Modelo de amenazas y frontera de confianza

| Superficie | Activo protegido | Vector de amenaza | Mitigación verificada |
|---|---|---|---|
| **Salida a LLMs (`peseta[ai]`)** | DNI/NIE, CIF, IBAN ES, CUPS, matrículas, teléfonos, emails, nombres (NER) | Ofuscación con caracteres invisibles (`\u200b`, `\u00ad`, `\ufeff`), puntos OCR en DNI/NIF, prefijos pegados (`NIF:12.345.678Z`), IBAN multilínea, fuga tras capa 2 NER | Capa 1 determinista (`peseta_core.privacy`) + Capa 2 Presidio/spaCy + puerta fail-closed `assert_no_pii` antes de invocar al proveedor LLM |
| **Parser QR CNMC** | Integridad del comparador eléctrico | *Domain spoofing* (`cnmc.gob.es.attacker.example`), URLs > 4 KiB, caracteres de control, tarifas fuera de 2.0TD | Comprobación estricta de sufijo (`host == "cnmc.gob.es"` o `.cnmc.gob.es`), cota de 4096 caracteres y rechazo de ASCII de control (`QrParseError`) |
| **Extractor PDF (`pypdfium2`)** | CLI y memoria del proceso local | PDFs de 0 bytes, truncados/corruptos, path traversal, PDFs gigantes o con cientos de páginas | Validación previa de fichero existente, límite 50 MiB / 200 páginas y encapsulación de errores nativos en `AiPipelineError` sin *tracebacks* crudos |
| **SQLite local y PostgreSQL/PostGIS** | Datos privados de consumo (`cups_hash`) y LKG público | Inyección SQL en parámetros de consulta o campos de comercializadora/ubicación | Consultas 100% parametrizadas (`?` en `sqlite3`, `$1..$n` en `asyncpg`), `PRAGMA foreign_keys=ON`, `WAL` + `busy_timeout=5000`, `cups` nunca en claro |
| **FastAPI (`peseta-server`) y MCP (`stdio`)** | Credenciales (`POSTGRES_PASSWORD`, DSN), puertos del VPS, salidas para agentes | Enlace accidental `0.0.0.0` sin proxy, exposición de secretos/PII en logs o JSON de error, fuga MCP | Enlace por defecto `127.0.0.1` (`PESETA_BIND_HOST`), puerto `127.0.0.1:8010->8000` en Compose, `sanitize_log_text`, `X-Request-ID`, `McpToolResponse.to_safe_json()` |

## 2. Hallazgos reales detectados y corregidos

1. **QR CNMC *host spoofing* (`B` lógico encontrado en Red-Team):** `qr.py` validaba `"cnmc.gob.es" in host`, lo que habría aceptado dominios como `cnmc.gob.es.evil.example`. Sustituido por comprobación exacta de dominio/subdominio + cota de 4096 bytes y rechazo de caracteres de control.
2. **Bandit `B104` en `peseta_server/main.py`:** `uvicorn.run(..., host="0.0.0.0")` en el entrypoint CLI pasó a usar `PESETA_BIND_HOST` con valor seguro por defecto `127.0.0.1`, manteniendo `PESETA_BIND_HOST="0.0.0.0"` únicamente dentro de la red interna Docker en [infra/docker-compose.yml](../infra/docker-compose.yml).
3. **Evasiones OCR de PII en `privacy/redactor.py` y `validators.py`:** ampliado para detectar identificadores fragmentados con `\u200b`/`\u00ad`/`\ufeff`, DNI/NIF con puntos (`12.345.678-Z`) o prefijo pegado (`NIF12345678Z`), IBAN multilínea, teléfonos seguidos de punto/coma final de frase y correos con espacios alrededor de `@`.
4. **PDFs corruptos/vacíos/gigantes en `peseta_cli/ai/pdf.py`:** encapsuladas excepciones de `pypdfium2` y añadidos límites de 50 MiB y 200 páginas bajo `AiPipelineError`.

## 3. Resultados de análisis estático y dependencias

| Herramienta | Alcance | Resultado tras mitigación |
|---|---|---|
| `uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll` | 12.634 líneas Python | **0 High, 0 Medium** (29 Low `B101` por estrechamiento de tipos `assert x is not None` exigido por `mypy --strict`; 0 `#nosec`) |
| `uv run pip-audit --desc` | Dependencias resueltas en `uv.lock` | **0 vulnerabilidades conocidas (CVEs)** |
| `tests/unit/test_security_and_adversarial_pii.py` | 19 casos adversariales + SQLi + QR + PDF + MCP | Todos verificados en CI local junto con idempotencia de `redact_pii` |
| `uv export --package peseta --no-dev --no-hashes --no-header` | Árbol de instalación del cliente base | **0 dependencias prohibidas** (`fastapi`, `asyncpg`, `psycopg`, `torch`, `spacy`, `presidio`, `pypdfium2`, `fpdf2`, `langfuse`, `bandit`, `pip-audit`, `hypothesis`, `pytest-cov`) |

---

## 4. Re-auditoría `v0.3.0-dev` (Bloques 1–4)

| Superficie nueva `v0.3.0-dev` | Control aplicado | Verificación |
| :--- | :--- | :--- |
| **Parser QR Gas CNMC (`gas/qr.py`)** | `https` obligatorio, dominio exacto `.cnmc.gob.es`, rechazo de credenciales/`@`/control chars y enmascarado de CUPS/CIF en errores y JSON saliente | `test_gas_qr_and_properties.py` + `test_security_and_adversarial_pii.py` |
| **URLs Google Maps / Apple Maps (`maps_url.py`)** | *Allowlist* estricta anti-SSRF en cada salto de redirección (`follow_redirects=False`, máx. 5 saltos), rechazo de `http`/`file`/`localhost`/IPs privadas | `test_maps_url_security.py` |
| **Optimizador `peseta telco` y `/v1/telco/catalog`** | Sin CUPS ni identificadores personales; validación estricta `0..10` líneas y `assert_no_pii` antes de persistir o emitir JSON | `test_telco_cli_and_api.py` + `test_security_and_adversarial_pii.py` |
| **Cartas de baja art. 22 LCS (`seguros baja`)** | Marcadores seguros entre corchetes (`[DNI/NIE]`), `validate_safe_output_path` (bloquea `..`, rutas `/etc`..`/sbin`, extensiones no `.md`/`.txt` y *symlinks* relativos salientes), `PiiLeakError` priorizado con código `1` | `test_insurance_renewal_and_cancellation.py` + `test_security_and_adversarial_pii.py` |

Resultados actuales (`v0.3-dev`):
- `uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll`: **`21.938` líneas escaneadas — `0 High`, `0 Medium`, `26 Low`, `0 #nosec`**.
- `uv run pip-audit --desc`: **`No known vulnerabilities found` (`0 CVEs`)**.
- `uv export --package peseta --no-dev --no-hashes --no-header`: **`BASE_EXPORT_CLEAN=True`**.

---

## 5. Re-auditoría `v0.3.1` (Endurecimiento HTTPS, SSRF, SQLite WAL, Fuzzing y HE-14)

| Superficie endurecida en `v0.3.1` | Control verificado | Evidencia |
| :--- | :--- | :--- |
| **FastAPI / Reverse Proxy (`peseta_server/security.py`)** | `PESETA_FORWARDED_ALLOW_IPS` acotado (`127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12`), *sliding-window rate limiter* por coste (`fuel`: 15/min, `geocode`: 30/min, `read`: 120/min, cota 10.000 claves → `429` + `Retry-After`), `BodySizeLimitMiddleware` ASGI puro `64 KiB` (`413`), cabeceras `nosniff`/`DENY`/`no-referrer`/`permissions-policy`, timeout de ruta `25s` (`504`), CORS/TrustedHost opt-in; **HE-14 resuelto en `v0.3.1`** (`VpsRateLimitedError` + `Retry-After` + `CliErrorEnvelope` `rate_limited`) | `test_server_security.py` + `test_hard_eval_live_chaos.py` + verificación en vivo `413`/`429` en `127.0.0.1:8010` |
| **Anti-SSRF Maps (`maps_url.py`)** | `_is_obfuscated_ipv4` bloquea explícitamente IPv4 hex (`0x7f000001`), octal (`0177.0.0.1`) y abreviadas (`127.1`) con error anti-SSRF explícito; 14 vectores adversariales + bucle 6 saltos + redirect a `http://127.0.0.1:8010` bloqueados | `test_hard_eval_cnmc_and_ssrf.py` + `scripts/hard_eval_live.py` |
| **Grounding, PII y Carta Art. 22 LCS** | Unión de saltos de línea a mitad de cifra sin perder rechazo exacto al céntimo (`492,00` vs `492,01`); IBAN partido en 3 líneas indentadas (`{0,8}`); rechazo explícito de *symlinks* (`is_symlink()`) y *path traversal* en `validate_safe_output_path` | `test_hard_eval_edge_cases.py` (Hypothesis `max_examples=500`) |
| **SQLite WAL y Contratos CLI/MCP** | `timeout=30.0`, `busy_timeout=10000`, `synchronous=NORMAL`, `WAL` en `_init_schema`, descarte automático de JSON corrupto en `cache_catalogs`; 20 hilos concurrentes sin `database is locked` e `integrity_check == ok`; 0-drift Click/`describe`/JSON Schema Draft 2020-12; 15/15 errores CLI `--json` en `stderr` limpio; fuzzing MCP `stdio` (6 tools, 0 PII) | `test_hard_eval_systems.py` |

Resultados finales verificados (`v0.3.1` tras hotfix de auditoría end-to-end):
- `uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll`: **`23.296` líneas escaneadas — `0 High`, `0 Medium`, `31 Low`, `0 #nosec`**.
- `uv run pip-audit --desc`: **`No known vulnerabilities found` (`0 CVEs`)**.
- `uv export --package peseta --no-dev --no-hashes --no-header`: **`BASE_EXPORT_CLEAN=True`** (`TREE_CLEAN=True`; *(nota: `jsonschema` y `pyyaml` aparecen únicamente como dependencias transitivas de `fastmcp`/`mcp`, sin deps prohibidas de servidor, ML/NLP/PDF, Langfuse ni dev).*).
- Controles añadidos en hotfix `v0.3.1`: *denylist* de unidades de 3 letras (`kwh`, `mwh`, `rpm`, etc.) sin debilitar detección adversarial de matrículas; validación segura anti-symlink/traversal/límite `5 MiB` para entradas `.json` en `peseta seguros comparar`; sanitización de URL interna `http://valhalla:8002/...` en errores HTTP/CLI de rutas; rechazo de snapshots MITECO vacíos (`< 1000` estaciones).
- Cobertura (`397 passed, 36 deselected` unitarios + `30/30` integración live): **`peseta_core`: `97,42%`** (`3.288/3.375`), `peseta_cli`: `92,05%` (`3.844/4.176`), `peseta_server`: `93,33%` (`2.056/2.203`), **global: `94,20%`** (`9.188/9.754` stmts).
