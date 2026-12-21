# Publicación automática en PyPI con Trusted Publishing (OIDC)

## Disponibilidad real comprobada (2026-12-20)
| Paquete | `pypi.org` | `test.pypi.org` | Decisión |
| --- | --- | --- | --- |
| `peseta` | **HTTP 404 (libre)** | **HTTP 404 (libre)** | Mantener nombre `peseta` (`uvx peseta`) |
| `peseta-core` | **HTTP 404 (libre)** | **HTTP 404 (libre)** | Mantener nombre `peseta-core` |
| `peseta-cli` | HTTP 404 (libre) | HTTP 404 (libre) | No necesario salvo colisión futura |

Ambos paquetes cumplen **Core Metadata 2.3+** (SPDX `license = "MIT"`, `license-files = ["LICENSE"]`, `readme = "README.md"`, `authors`, `keywords`, `classifiers`, `[project.urls]`) y `peseta` fija `peseta-core>=0.3.1,<0.4.0` sin rutas locales de workspace.

---

## Pasos exactos en `pypi.org` (30 segundos, cero tokens)

Entra en **https://pypi.org/manage/account/publishing/** → *Add a new pending publisher* y añade **DOS** entradas (una por paquete). **PyPI exige unicidad sobre la tupla `(owner, repo, workflow, environment)`**, por lo que ambos paquetes publicados desde el mismo `release.yml` deben usar *environments* distintos (`pypi` y `pypi-cli`):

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
- **Environment name:** `pypi-cli`

*(Opcional para ensayos previos: repite ambos registros en **https://test.pypi.org/manage/account/publishing/** usando Environment name `testpypi` y lanza `workflow_dispatch` con `target: testpypi` desde GitHub Actions.)*

---

## Environments en GitHub
En `FabioBuron/peseta-cli` → **Settings → Environments**:
- `pypi` (usado exclusivamente por `publish-pypi-core` para `peseta-core`).
- `pypi-cli` (usado exclusivamente por `publish-pypi-cli` para `peseta`).
- `testpypi` (opcional, para ensayos manuales).

## Orden de publicación garantizado en `.github/workflows/release.yml`
1. El job `build` compila por separado `dist/core/*` y `dist/cli/*`, audita `METADATA` (cero `file://`, cero `@ `, cero deps prohibidas fuera de `extra == "ai"`, pin de `peseta-core`) y ejecuta `uvx` aislado.
2. `github-release` crea el borrador de GitHub Release con los 4 artefactos + `SHA256SUMS.txt`.
3. `publish-pypi-core` (`environment: pypi`, `permissions: id-token: write`) publica **`peseta-core` primero** con `pypa/gh-action-pypi-publish@release/v1` y `skip-existing: true`.
4. `publish-pypi-cli` (`needs: publish-pypi-core`, `environment: pypi-cli`, `permissions: id-token: write`) publica **`peseta` después** garantizando que la dependencia `peseta-core` ya está disponible en PyPI.

Una vez publicado un tag estable (por ejemplo `v0.3.1`), cualquier usuario podrá ejecutar:

```bash
uvx peseta --demo
```
