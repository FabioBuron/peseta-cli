# Guía de Contribución (`CONTRIBUTING.md`)

¡Gracias por contribuir a **`peseta`**!

## Arquitectura del monorepo

El repositorio usa un *workspace* de `uv` dividido en tres paquetes:

- `packages/core` (`peseta-core`): motores deterministas puros (Luz 2.0TD, Gas TUR, Carburantes, Seguros Art. 22, PII/Privacidad, Grounding y Reporting) sin I/O de red ni dependencias ML/servidor.
- `packages/cli` (`peseta`): CLI (`Typer`), TUI (`Textual`), almacenamiento SQLite local, clientes públicos/VPS, servidor MCP `stdio` y *extra* opcional `peseta[ai]`.
- `packages/server` (`peseta-server`): backend opcional FastAPI + workers + PostGIS + Valhalla (`infra/`).

## Preparación del entorno local

Requiere Python `>= 3.12` y [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync --all-packages --locked
```

Si vas a ejecutar los Evals de extracción PDF con IA:

```bash
uv run --extra ai --group evals --with https://github.com/explosion/spacy-models/releases/download/es_core_news_md-3.8.0/es_core_news_md-3.8.0-py3-none-any.whl pytest -m evals -v
```

## Puertas de calidad obligatorias antes de abrir PR

Todos los *commits* siguen **Conventional Commits** (`feat:`, `fix:`, `perf:`, `test:`, `security:`, `docs:`, `ci:`, `chore:`) y deben pasar en verde:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/core/src packages/cli/src packages/server/src
uv run pytest -m "not evals and not integration" --cov=peseta_core --cov=peseta_cli --cov=peseta_server --cov-fail-under=90
uv run bandit -r packages/core/src packages/cli/src packages/server/src -ll
```

Si modificas modelos de salida CLI/MCP, regenera los contratos versionados y verifica que no hay *drift*:

```bash
uv run python scripts/export_schemas.py
uv run pytest tests/unit/test_json_schemas.py -v
```

Para cambios en cálculos regulatorios, privacidad o *grounding*, ejecuta también el perfil Hypothesis extendido:

```bash
HYPOTHESIS_PROFILE=nightly uv run pytest tests/unit/test_properties_core.py -v
```

## Invariantes estrictos

1. **Árbol base limpio:** `uv export --package peseta --no-dev --no-hashes --no-header` no puede incluir dependencias de servidor (`fastapi`, `asyncpg`), ML/NLP/PDF (`torch`, `spacy`, `presidio`, `pypdfium2`), observabilidad (`langfuse`) ni desarrollo (`hypothesis`, `pytest-cov`, `bandit`, `pip-audit`).
2. **Privacidad *fail-closed*:** nunca añadas datos personales reales (DNI, NIE, IBAN, CUPS, matrículas o PDFs reales) ni `.env` en tests, fixtures o commits. Todas las salidas `--json`, Markdown y MCP deben validar `assert_no_pii`.
