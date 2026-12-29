# peseta v0.8.0

Lanzamiento mayor **100 % local-first** que consolida cinco pilares sobre `v0.7.3` (`main`):

## 1. TUI de marca (`peseta-dark` / `peseta-light`) y capturas SVG
- Las **7 pestañas** incorporan tarjetas KPI, gráficas Unicode, paleta de comandos `Ctrl+K` y cambio de tema en vivo (`t`).
- Cobertura completa de `gas calefaccion` (incluyendo `aire_aire`), simulador EV valle P3 y solar CTE en `luz --csv`, paradas intermedias `--pasando-por` y comparativa `seguros franquicia`.
- Galería SVG en claro/oscuro integrada en el `README.md`.

## 2. Agent Skill oficial (`SKILL.md` + `peseta skill`) y MCP *open-weight*
- Nueva **Agent Skill** portable (`peseta skill show` / `peseta skill install --target <agents|claude|codex|opencode|gemini>`).
- `tools/list` compacto (`~16,2 KB`), **`19/19` tools anotadas** y **`0` `$defs`/`$ref`/`anyOf`/`oneOf`/`allOf`**, validado en 4 rondas ciegas con `helium low`.

## 3. Escudo PII *fail-closed*, `peseta redactar` y modelos locales en Hugging Face
- Nuevo comando **`peseta redactar`** para texto, PDFs sin QR e imágenes escaneadas (`+4 px`, filtro QR solo CNMC, limpieza EXIF) con escudo determinista *fail-closed* (`PiiShield` + `assert_no_pii`).
- Soporte estrictamente *lazy* (`OnnxPiiMasker`) y modelos locales publicados bajo la cuenta verificada `FABIOLO222` en Hugging Face con `SHA256SUMS.txt` (**0 dependencias ML en el paquete base**, **0 binarios en Git**):
  - **[`FABIOLO222/peseta-pii-ner`](https://huggingface.co/FABIOLO222/peseta-pii-ner)** (`beto-int8` ONNX INT8, `105,68 MB`): **`100,0 %` recall**, **`95,43 %` F1** y **`0,00 %` fugas verbatim** sobre 300 docs adversariales / 1.808 entidades.
  - **[`FABIOLO222/peseta-extract`](https://huggingface.co/FABIOLO222/peseta-extract)** (`peseta-extract-0.5b-v2-q4_k_m.gguf` por defecto, `379,38 MB`, `~511–577 MB` RAM en `low-ram-nommap`, `4/6` PDFs reales OOD, `0` timeouts; más `1.5b-v2-q8_0.gguf` opcional). Se excluyen deliberadamente `1.5b-v2-q4_k_m.gguf` (fuga standalone del `2,08 %`) y `SmolLM2-135M/360M-v3` como recomendados (`2/6` OOD).

## 4. Resiliencia en *sandboxes* sin DNS y airgap total
- Procedencia honesta sin blanqueo en cachés SQLite (`cnmc_mirror`, `ree:sqlite_stale:mirror:github_pvpc_snapshot`, `bde_mirror`) y enum aditivo `"cnmc_mirror"` en `electricity`, `gas` y `heating` schemas.
- Degradación elegante en `ruta --ev` / `optimize_ev_route` sin cargadores DC accesibles (`local:geodesic_fallback+chargers_unavailable`, sin inventar precios DC), rechazo limpio de cruces marítimos, aviso en `ruta cerca --verificar-desvio` ante Valhalla inaccesible, `openWorldHint: true` + `status="degraded"` en `simulate_mortgage_prepayment`, clasificación exacta de los 52 prefijos postales (`28013` → `peninsula`), aviso Art. 22.3 LCS en `oposicion-subida` fuera de plazo, sugerencia por prefijo (`--zona` → `--zona-climatica`) y hint de ferry + `peseta ruta cerca`.
- Validado en **3 rondas ciegas** (Perfil A allowlist solo GitHub + Perfil B airgap total, CLI y MCP `stdio`) con veredicto final **`0 P0 / 0 P1 / 0 P2`** y `73` tests deterministas en `tests/unit/test_v074_sandbox_dns_hardening.py`.

## 5. Rendimiento, seguridad y calidad
- Cold-start `--version < 20 ms` y `--help < 40 ms`, `BASE_EXPORT_CLEAN=True`, `BAD_IMPORTS: []`, `RelLinks=0` en READMEs de PyPI.
- `0` CVEs (`pip-audit`), `0` hallazgos High/Medium (`bandit -ll`), `0` drift en los 16 esquemas JSON y `0` fugas PII (`assert_no_pii`).
- `test_corridor_spatial_grid_parity_and_speed` estabilizado midiendo la mediana de 3 pasadas manteniendo intacta la verificación de paridad exacta.
