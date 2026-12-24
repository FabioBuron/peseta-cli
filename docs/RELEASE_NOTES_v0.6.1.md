# Notas de lanzamiento — `peseta v0.6.1`

Fecha: `2026-12-24`

`peseta v0.6.1` mejora la resiliencia de MITECO y el diagnóstico ante fallos de red/HTTP, introduce degradación controlada en `peseta ruta`, aclara `describe --json` para enlaces de Google Maps y simplifica los READMEs junto al workflow `Evals`.

## Cambios (`v0.6.0 → v0.6.1`)

- **Resiliencia IPv4 y diagnóstico en MITECO:** transporte HTTP con prioridad IPv4 y fallback automático a dual-stack si el host es solo IPv6, cabeceras limpias, 1 reintento corto (`0.5 s`) tras intentar ambos mirrors solo en fallos transitorios (`timeout`, `connect_error`, `429`, `5xx`), fallback a caché SQLite caducada con antigüedad legible y `MitecoErrorDetail` (`http_status`, `timeout`, `connect_error`, `dns_error`, `tls_error`, `invalid_json`, `offline`) por endpoint (`FiltroProvincia/XX` o `EstacionesTerrestres`).
- **Modo degradado en `peseta ruta` (`exit 0`):** si Valhalla responde pero MITECO cae sin caché local, conserva ruta base, peajes, `estimated_trip_liters`, `min_stops_estimate` y enlaces Google/Apple Maps (incluyendo `&avoid=tolls` con `--sin-peajes`), con `degraded_mode: true`, `degraded_reason`, `stops: []`, `best_stop: null`, `corridor_avg_price_eur_l: null` y costes `null` (sin inventar precios). En `peseta ruta cerca` devuelve `exit 1` con `FUEL_OPTIMIZATION_FAILED` y `details.cause`.
- **Mejoras en `peseta describe --json`:** fichas de `ruta` y `ruta cerca` actualizadas con el uso directo de enlaces cortos/largos de Google Maps (`maps.app.goo.gl`, `google.com/maps/...`) como 1 argumento o destino (`peseta ruta "Origen" "<url>"`), sanitización local de direcciones privadas y degradación/errores.
- **READMEs y CI:** `README.md` y `packages/cli/README.md` recortados a 85 líneas (tono técnico directo, 5 badges deterministas y prompt corto de 5 líneas para agentes, manteniendo `RelLinks=0` y `0 PII`). `.github/workflows/evals.yml` actualizado a Node 24 con validación offline determinista + NER 2 capas en `push`/`pull_request` y LLM en vivo solo en `workflow_dispatch`/`schedule` con secret.

## Instalación / comprobación rápida

```bash
uvx --no-cache --refresh peseta --version
uvx --no-cache --refresh peseta describe ruta --json
uvx --no-cache --refresh peseta ruta "Palencia" "Madrid" --sin-peajes --json
```
