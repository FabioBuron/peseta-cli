# Notas de lanzamiento — `peseta v0.6.0`

Fecha: `2026-12-24`

**`peseta v0.6.0` consolida el uso diario en los verticales clave**: combustión multi-parada inteligente en DP, `peseta ruta cerca`, filtros y descuentos de fidelización, detección/evitación de peajes con `&avoid=tolls` y entrada directa de enlaces móviles de Google Maps, `peseta luz --csv` multi-distribuidora con optimizador independiente `P1/P2` y simulador de permanencia en `peseta telco`.

---

## Novedades principales (`v0.5.1 → v0.6.0`)

- **Combustión multi-parada inteligente:** Gas Station Problem en DP (`~29 ms` en 550 estaciones) con fricción anti-microparadas (`2,00 €/parada`), `--max-paradas` y `--penalizacion-parada`.
- **Uso diario en `peseta ruta`:** `peseta ruta cerca`, filtros de marca (`--sin-low-cost`, `--solo-primeras-marcas`, `--marca`, `--excluir-marca`), descuentos de fidelización (`Waylet`, `Moeve gow`, `Mi BP`, `Carrefour`, `Club Galp`, `Shell ClubSmart`) e `--ida-y-vuelta` en combustión y EV.
- **Peajes y enlaces móviles de Google Maps:**
  - Detección automática de peajes desde Valhalla (`has_toll`, `toll_km`, `toll_roads`), `--sin-peajes` / `--con-peajes` (con soporte en perfil y TUI) y enlaces generados con `&avoid=tolls` tanto en Google Maps como en Apple Maps.
  - Entrada directa de enlaces cortos y largos de Google Maps (`https://maps.app.goo.gl/ejemploRuta`, `goo.gl/maps`, `/maps/dir/`, `/maps/place/`, `?api=1`) y Apple Maps, con unwrap de `consent.google.com`, soporte `!3d!4d` / `!1d!2d`, sin falsos positivos en `!11b1` (eco-routing), allowlist cerrada anti-SSRF (`exit 2`, sin traceback) y sanitización sin PII (sin persistir URLs crudas ni direcciones postales).
- **`peseta luz --csv` + optimizador `P1/P2`:** parser stdlib para Datadis, i-DE, e-distribución, UFD y E-REDES con descarte inmediato de `CUPS`/PII y recomendación independiente de potencia `P1` y `P2` (ahorro anual + coste RD 1955/2000 + amortización).
- **Simulador de permanencia en `peseta telco`:** veredicto *cambiar hoy vs. esperar* (`switch_now` vs `wait`) con prorrateo art. 67 LGTel y *break-even* exacto.
- **Plataforma:** SQLite `v11` (`< 250 KiB`), `17` tools MCP (`serverInfo.version` dinámico `0.6.0`), `14` JSON Schemas (`nearby_fuel.schema.json`), arranque `--help` en `~86 ms`, `564` tests y `94%` de cobertura.

---

## Instalación rápida (`uvx peseta`)

```bash
uvx --no-cache --refresh peseta --version
uvx --no-cache --refresh peseta ruta cerca "Palencia" --carburante G95E5 --litros 45 --sin-low-cost --descuento waylet:0.10 --json
uvx --no-cache --refresh peseta ruta "Palencia" "Madrid" --carburante G95E5 --litros 45 --sin-peajes --json
uvx --no-cache --refresh peseta ruta "https://maps.app.goo.gl/ejemploRuta" --sin-peajes --json
uvx --no-cache --refresh peseta telco --fibra 600 --moviles 50,25 --sin-fijo --importe-actual 78 --penalizacion-baja 120 --meses-permanencia 5 --json
```

---

## Verificación

- Versiones sincronizadas a `0.6.0` (`peseta-core>=0.6.0,<0.7.0`), `uv.lock` y `14` JSON Schemas sin *drift*.
- `ruff check --no-cache .`, `ruff format --check .` (`219` archivos) y `mypy --strict` (`108` archivos) en verde.
- Suite unitaria: **`564 passed, 36 deselected in 237.35s`** · Cobertura global: **`94%`** (`16.819/17.977` stmts).
- Seguridad y empaquetado: `bandit -ll` (`43.490` LOC: **`0 High`, `0 Medium`**, `38 Low`, `0 #nosec`), `pip-audit --desc` (**`0 CVEs`**), `BASE_EXPORT_CLEAN=True`, `RelLinks=0`, `BAD_IMPORTS: []`.
- Wheels `0.6.0`: `peseta-0.6.0-py3-none-any.whl` (`230.599 B`) y `peseta_core-0.6.0-py3-none-any.whl` (`194.216 B`) con `Metadata-Version: 2.5`, `License-Expression: MIT`, `Requires-Dist: peseta-core<0.7.0,>=0.6.0`, sin `file://` ni `@ ` y smoke `uvx --no-cache` → `peseta 0.6.0`.
- Cold-start (`.venv/bin/peseta`, 5 ejecuciones): `--version` **`12,7 ms` mediana** (`12,5 ms` mín.), `--help` **`102,7 ms` mediana** (`93,4 ms` mín.).
