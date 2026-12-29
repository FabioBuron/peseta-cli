# peseta v0.8.1

Lanzamiento de endurecimiento, ergonomía de agentes y gestión local segura de modelos opcionales sobre `v0.8.0` (`main`):

## 1. Nuevo subcomando `peseta models` (`status`, `download`, `verify`, `remove`)
- Descarga directa y verificada desde Hugging Face sin añadir `huggingface_hub` ni dependencias ML (`peseta-core`: 2 deps base, `peseta`: 6 deps base; `httpx` estrictamente *lazy*):
  - **[`FABIOLO222/peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner)** (`beto-int8` ONNX INT8, en `all`).
  - **[`FABIOLO222/peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract)** (`0.5B v2 Q4_K_M` en `all`; `1.5B v2 Q8_0` opcional).
- Controles de seguridad: *allowlist* HTTPS cerrada (`huggingface.co`, `hf.co`, `*.hf.co`, `*.huggingface.co`, manejando redirecciones `307` relativas y `302` CDN LFS/Xet con `follow_redirects=False`), validación anti *path-traversal*/anti-*symlink*, descarga en *streaming* a `.part` con tope `max_bytes`, verificación SHA-256 exacta antes de `os.replace()` atómico, idempotencia `already_verified`, sonda `--check-runtime` limitada a *loopback* (`<= 1 s`) y `remove` acotado a ficheros conocidos del registro.
- Autodetección integrada en `OnnxPiiMasker` y `peseta redactar` vía `PESETA_MODELS_DIR` y `XDG_DATA_HOME/peseta/models`, además de soporte en `describe --json` (`4.939` B), `SKILL.md` / `references/cheatsheet.md` y READMEs (`RelLinks=0`).
- Smoke real verificado contra `FABIOLO222/peseta-pii-ner` (4/4 descargados, 4/4 SHA-256 `verified`, re-descarga idempotente `already_verified`, `0` ficheros `.part`).

## 2. Prompt de `README.md` reestructurado para instalación autónoma
- Autorización explícita desde la primera línea para instalar y ejecutar `peseta` en local sin turnos intermedios de confirmación.
- Secuencia de arranque en 1 paso: MCP (`uvx peseta mcp serve`) o shell (`peseta --version` / `uvx peseta --version`, con fallback `pipx install peseta` o `pip install -U peseta`), seguida de `peseta describe --json --no-input` y respuesta directa en 1–2 líneas (o ejecución inmediata si la consulta ya viene en el mensaje).
- Sincronizado en `README.md` (`109` líneas), `packages/cli/README.md` (`RelLinks=0`) y ambas copias 1:1 de `SKILL.md`. Validado en caja negra con `gemini-helium (low)` en 2 casos (solo prompt y prompt + consulta real) sin preguntas previas.

## 3. Certificación QA en 6 dimensiones (`0 P0 / 0 P1 / 0 P2`)
- **Escudo PII (`PiiShield`):** nueva regla `_LABELED_CUPS_RE` en `shield.py` para enmascarar `CUPS:` etiquetados sintéticos o alterados por OCR (`[CUPS_N]`) y detectar residuos `CUPS_ETIQUETADO`.
- **Redactor determinista (`redactor.py`):** `_is_inside_sha256_hex` evita falsos positivos `TELEFONO` en digests SHA-256 de 64 hex; `[ \t]`, lookahead negativo con tildes (`ÁÉÍÓÚÜÑ`) y `_ISO_DATE_PREFIX_RE` eliminan el falso positivo `DNI_NIE` sobre fechas ISO seguidas de salto de línea o texto acentuado.
- **MCP y accesibilidad CLI:** `optimize_fuel_route` devuelve en `missing_fields` únicamente los campos ausentes (sin repetir `origin` si ya figura en `already_known`); `peseta models --help` y `peseta ayuda models` cumplen `max_col=79`, `0` ANSI y `0` `…` bajo `COLUMNS=80`.
- **Higiene documental y calidad:** `docs/FINAL_QA_CERTIFICATION_REPORT.md` (dictamen **GO**), barrido `assert_no_pii` limpio en `README.md`, `packages/cli/README.md`, `CHANGELOG.md`, `SKILL.md`, SVGs y `docs/`, **`846+` tests** (`90,82%` cobertura global), `bench_core` `7/7 PASS`, `19/19` tools MCP planas (`16.333 B`), `0` CVEs (`pip-audit`), `0 High/Medium` (`bandit -ll`), `0` drift en los 16 esquemas JSON, `BASE_EXPORT_CLEAN=True`, `BAD_IMPORTS=[]` y cold-start `--version ~15 ms` / `--help ~23 ms`.
