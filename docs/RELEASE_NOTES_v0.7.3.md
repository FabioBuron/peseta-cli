# Notas de lanzamiento — `peseta v0.7.3`

**Fecha:** 2026-12-28

Esta versión hace que `peseta` funcione de principio a fin **solo con el prompt** dentro de sandboxes cloud con salida externa restringida (sin URLs ni allowlists manuales), y añade dos mejoras prácticas detectadas en uso real.

## Novedades

1. **Espejos diarios en GitHub Releases para todos los feeds (`data-miteco-latest`):**
   - Cliente compartido seguro (`clients/mirror.py`) con allowlist HTTPS, redirecciones acotadas y límite anti zip-bomb para **MITECO**, **REE PVPC**, **CNMC (luz + gas)** y **Banco de España (Euríbor 12M)**.
   - Si las APIs directas fallan por DNS o red, `peseta` recurre automáticamente a los snapshots diarios en GitHub (`--prerelease`, sin alterar `latest`), preservando `degraded_mode: true` y la trazabilidad de frescura.
   - Nuevo script unificado `scripts/build_data_snapshots.py` y workflow diario `miteco-snapshot.yml` (`--allow-partial`, cero PII, `< 1 MB` por `.json.gz`).
2. **Nomenclátor offline de España (fallback de Photon/ORS):**
   - Incluye `spain_places.json` (235 municipios, 52 prefijos postales, 15,2 KB, cero PII) para resolver ciudades y códigos postales sin red en `peseta ruta` y `peseta ruta cerca`, sin contaminar la caché SQLite.
3. **Corredor geodésico cuando Valhalla no responde:**
   - Estima distancia y duración (`x1,22`), proyecta gasolineras MITECO por tramo (incluye `--ida-y-vuelta`), bloquea cruces marítimos, deja `has_toll=None` y devuelve enlaces directos a Google Maps y Apple Maps. Si tampoco hay MITECO, degrada sin inventar precios.
4. **`peseta hipoteca amortizar --diferencial`:**
   - Simula amortización parcial de hipotecas variables usando Euríbor 12M oficial de BdE (espejo GitHub, caché o referencia verificada con `--offline`, más override `--euribor`), expuesto también en MCP (`simulate_mortgage_prepayment`).
5. **5.º sistema de calefacción `aire_aire` (splits inverter):**
   - Añade bomba de calor aire-aire en `peseta gas calefaccion` y MCP (`compare_heating_systems`) con `--scop-aire-aire` y alias (`splits`, `aire-aire`, `air_to_air`, `ac`).

## Correcciones
- `services/electricity.py` persiste y preserva `mirror:github_pvpc_snapshot` sin sobrescribirlo con caché caducada.
- `_ValhallaRateLimitedError` hereda de `_ValhallaUnavailableError`, conservando el corte temprano ante HTTP 429 en verificaciones de desvío.
