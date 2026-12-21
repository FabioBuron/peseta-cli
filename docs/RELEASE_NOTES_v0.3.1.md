# Notas de lanzamiento — `peseta v0.3.1`

Fecha: `2026-12-20` · Rama base de endurecimiento: `v0.3.1-hardening`

`v0.3.1` es una release de endurecimiento, fiabilidad y empaquetado sobre `v0.3.0`: corrige los **14 hallazgos reales (`HE-01`..`HE-14`)** detectados en la evaluación *hard eval*, endurece el backend FastAPI para despliegue HTTPS detrás de Coolify y deja listo el empaquetado **Core Metadata 2.5** + **OIDC Trusted Publishing** en PyPI (`uvx peseta`) con GitHub Actions en **Node 24**.

---

## Aspectos destacados (`HE-01`..`HE-14`)

- **Rutas largas y geocodificación (`HE-01`, `HE-02`):** preselección por precio en corredor PostGIS para rutas `> 350 km` (evitando el límite de `400.000 m` / `error_code: 154` de Valhalla) y activación real del respaldo a Nominatim en producción con segundo intento ibérico (`es,pt,ad,fr`).
- **Ingesta CNMC en vivo (`HE-04`, `HE-05`, `HE-06`):** selección del periodo eléctrico activo (descartando periodos caducados), inclusión de recargos diarios ocultos de gestión en gas (`Adelfas: 0,15 €/día`), filtrado de ofertas `clon ` y persistencia de `servicios_obligatorios` y `territorio`.
- **Propagación explícita de `429` (`HE-14`):** `VpsRateLimitedError` con cabecera `Retry-After` y `CliErrorEnvelope` (`rate_limited`), evitando confundir *rate limiting* con indisponibilidad del servicio.
- **Seguridad, privacidad y grounding (`HE-07`, `HE-11`, `HE-12`, `HE-13`):** rechazo explícito de *symlinks* en `validate_safe_output_path`, bloqueo de IPv4 ofuscadas anti-SSRF (`0x7f000001`, `0177.0.0.1`, `127.1`), `unquote` defensivo de 1 pasada en QR gas, unión de saltos de línea a mitad de cifra en PDFs, span `{0,8}` en IBAN multilínea, rechazo de `pcs=0` (`GasQrParseError`) y corrección de `total_months < 12` en `subtract_calendar_months`.
- **Dominio, rendimiento y almacenamiento (`HE-03`, `HE-08`, `HE-09`, `HE-10`):** copia de `README.md`/`LICENSE` en `infra/Dockerfile.server`, clamp de bono social ante PVPC negativo + aviso RD 897/2017, DP memoizado en `peseta telco` (**`1,81 ms` de media** en peor caso de 10 líneas) y endurecimiento SQLite WAL (`timeout=30.0`, `busy_timeout=10000`, `synchronous=NORMAL`, evicción de JSON corrupto).

Consulta el detalle técnico completo en [`docs/HARD_EVAL_REPORT_v0.3.1.md`](HARD_EVAL_REPORT_v0.3.1.md).

---

## Coolify HTTPS y endurecimiento FastAPI

- `PESETA_FORWARDED_ALLOW_IPS` acotado (`127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12`).
- *Sliding-window rate limiter* por coste (`fuel`: 15/min, `geocode`: 30/min, `read`: 120/min → `429` + `Retry-After`).
- `BodySizeLimitMiddleware` ASGI puro (`64 KiB` → `413 Payload Too Large`), cabeceras de seguridad (`nosniff`, `DENY`, `no-referrer`, `permissions-policy`) y timeout de ruta `25s` (`504`).
- Manifiestos listos para activar HTTPS sin tocar Coolify, `n8n`, `postgres` ni `valhalla`: [`infra/docker-compose.coolify-https.yml`](../infra/docker-compose.coolify-https.yml), [`infra/coolify-traefik-dynamic.example.yaml`](../infra/coolify-traefik-dynamic.example.yaml) y [`docs/DEPLOY_COOLIFY_HTTPS.md`](DEPLOY_COOLIFY_HTTPS.md).

---

## PyPI Trusted Publishing (OIDC) y GitHub Actions Node 24

- `peseta-core` y `peseta` cumplen **Core Metadata 2.5** (`License-Expression: MIT`, `License-File: LICENSE`, `README.md`, `authors`, `keywords`, `classifiers`, `[project.urls]`).
- `peseta` fija `peseta-core>=0.3.1,<0.4.0` sin rutas locales de workspace.
- `.github/workflows/release.yml` migrado a **Node 24** (`actions/checkout@v7`, `astral-sh/setup-uv@v10.4.2`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`) y `pypa/gh-action-pypi-publish@release/v1` (`id-token: write`, publicando `peseta-core` antes que `peseta`).
- Guía de alta en PyPI sin tokens: [`docs/PYPI_TRUSTED_PUBLISHING.md`](PYPI_TRUSTED_PUBLISHING.md).

```bash
uvx peseta --demo
```

---

## Verificación

- Versiones sincronizadas a `0.3.1` en los 4 `pyproject.toml`, `__init__.py`, `_DEFAULT_USER_AGENT` y `uv.lock`.
- 11 JSON Schemas regenerados (`scripts/export_schemas.py`) y verificados sin *drift* (`tests/unit/test_json_schemas.py`).
- Smoke tests de workspace (`tests/unit/test_workspace_smoke.py`) confirmando `peseta 0.3.1`.
- `ruff check --no-cache .` (`All checks passed!`), `ruff format --check .` (`169 files already formatted`) y `mypy --strict` (`89 source files`) limpios.
- Suite unitaria (tras hotfix auditoría real P0/P1/P2): **`397 passed, 36 deselected in 109.60s`** · Cobertura: **`peseta_core` `97,42%`** (`3.288/3.375`), `peseta_cli` `92,05%` (`3.844/4.176`), `peseta_server` `93,33%` (`2.056/2.203`), **global `94,20%`** (`9.188/9.754` stmts).
- Integración en vivo contra `127.0.0.1:8010`: **`30/30 passed`** (`test_hard_eval_geospatial_live.py` `16/16`, `test_hard_eval_live_chaos.py` `2/2`, `test_live_stack_e2e.py` `12/12`).
- Seguridad y empaquetado: `bandit -ll` (`23.296` LOC: **`0 High`, `0 Medium`**, `31 Low`, `0 #nosec`), `pip-audit --desc` (**`0 CVEs`**), `BASE_EXPORT_CLEAN=True`, `TREE_CLEAN=True`.
- Wheels `0.3.1`: `peseta-core` y `peseta` con **`Metadata-Version: 2.5`**, `License-Expression: MIT`, `License-File: LICENSE`, `RelLinks=0`, `Requires-Dist: peseta-core<0.4.0,>=0.3.1` y smoke `uvx --no-cache` → `peseta 0.3.1`.
- Cold-start (`.venv/bin/peseta`, 5 ejecuciones): `--version` **`12,2 ms` media** (`11,8–12,8 ms`), `--help` **`204,9 ms` media** (`194,5–213,2 ms`).
