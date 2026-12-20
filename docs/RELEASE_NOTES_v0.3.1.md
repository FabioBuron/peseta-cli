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
- `ruff check`, `ruff format --check` y `mypy --strict` limpios.
- *(Los recuentos finales consolidados de tests, cobertura, `bandit` y `pip-audit` se actualizarán por el coordinador tras la integración y ejecución post-merge.)*
