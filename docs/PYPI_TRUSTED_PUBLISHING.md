# Publicación automática en PyPI con Trusted Publishing (OIDC)

## Disponibilidad real comprobada (2026-12-20)
| Paquete | `pypi.org` | `test.pypi.org` | Decisión |
| --- | --- | --- | --- |
| `peseta` | **HTTP 404 (libre)** | **HTTP 404 (libre)** | Mantener nombre `peseta` (`uvx peseta`) |
| `peseta-core` | **HTTP 404 (libre)** | **HTTP 404 (libre)** | Mantener nombre `peseta-core` |
| `peseta-cli` | HTTP 404 (libre) | HTTP 404 (libre) | No necesario salvo colisión futura |

Ambos paquetes cumplen **Core Metadata 2.3+** (SPDX `license = "MIT"`, `license-files = ["LICENSE"]`, `readme = "README.md"`, `authors`, `keywords`, `classifiers`, `[project.urls]`) y `peseta` fija `peseta-core>=0.3.0,<0.4.0` sin rutas locales de workspace.

---

## Pasos exactos en `pypi.org` (30 segundos, cero tokens)

Entra en **https://pypi.org/manage/account/publishing/** → *Add a new pending publisher* y añade **DOS** entradas (una por paquete):

### Entrada 1 — `peseta-core`
- **PyPI Project Name:** `peseta-core`
- **Owner:** `FabioBuron`
- **Repository name:** `peseta-cli`
- **Workflow name:** `release.yml`
- **Environment name:** `pypi`

### Entrada 2 — `peseta`
- **PyPI Project Name:** `peseta`
- **Owner:** `FabioBuron`
- **Repository name:** `peseta-cli`
- **Workflow name:** `release.yml`
- **Environment name:** `pypi`

*(Opcional para ensayos previos: repite ambos registros en **https://test.pypi.org/manage/account/publishing/** usando Environment name `testpypi` y lanza `workflow_dispatch` con `target: testpypi` desde GitHub Actions.)*

---

## Environments en GitHub (opcional, recomendado)
En `FabioBuron/peseta-cli` → **Settings → Environments**, crea:
- `pypi` (puedes activar *Required reviewers* si deseas aprobación manual antes de publicar).
- `testpypi`.

## Orden de publicación garantizado en `.github/workflows/release.yml`
1. El job `build` compila por separado `dist/core/*` y `dist/cli/*`, audita `METADATA` (cero `file://`, cero `@ `, cero deps prohibidas fuera de `extra == "ai"`, pin de `peseta-core`) y ejecuta `uvx` aislado.
2. `github-release` crea el borrador de GitHub Release con los 4 artefactos + `SHA256SUMS.txt`.
3. `publish-pypi` (o `publish-testpypi`) usa `permissions: id-token: write` y `pypa/gh-action-pypi-publish@release/v1` publicando **`peseta-core` primero** y **`peseta` después**, con `skip-existing: true` para reintentos idempotentes.

Una vez publicado un tag estable (por ejemplo `v0.3.1`), cualquier usuario podrá ejecutar:

```bash
uvx peseta --demo
```
