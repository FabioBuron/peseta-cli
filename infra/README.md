# Despliegue de `peseta-server` en VPS Debian (10 GB RAM)

Guía paso a paso para levantar el backend público/geoespacial de `peseta` (`PostgreSQL + PostGIS`, `Valhalla`, `FastAPI` y `workers`) sin riesgo de *OOM* durante la compilación del grafo viario de España.

---

## 1. Arquitectura de recursos (`infra/docker-compose.yml`)

| Servicio | Imagen / Build | `mem_limit` | Rol |
| :--- | :--- | ---: | :--- |
| `postgres` | `postgis/postgis:16-3.4-alpine` | `1536m` | Histórico PVPC, CNMC LKG, MITECO (`GIST`) y `geocode_cache` |
| `valhalla` | `ghcr.io/gis-ops/docker-valhalla/valhalla:latest` | `2048m` | Routing España montado en **`:ro`** (`valhalla_service /tmp/valhalla.json`, `use_elevation=false`) |
| `api` | `infra/Dockerfile.server` (`peseta-server`) | `512m` | API FastAPI *read-only* y doble pasada de carburantes |
| `worker` | `infra/Dockerfile.server` (`peseta-worker`) | `512m` | Ingesta periódica de MITECO, PVPC y CNMC LKG |

Suma total acotada: **4.608 MiB** (`4,5 GiB`), dejando más de la mitad de los 10 GB RAM libre para el sistema operativo, caché de página del kernel y el proxy inverso TLS.

---

## 2. Compilación offline de tiles de Valhalla (en tu máquina local)

Nunca compiles tiles OSM de España dentro del VPS de 10 GB RAM: la fase de grafo + elevación puede provocar un pico OOM. Compílalos en local **sin elevación** y transfiérelos ya empaquetados:

```bash
# Desde tu máquina de desarrollo (con Docker instalado)
bash infra/valhalla/build_tiles.sh ./infra/valhalla/tiles
```

El script descarga `spain-latest.osm.pbf` desde Geofabrik y genera los tiles con `build_elevation="False"` y `use_elevation="false"` en `./infra/valhalla/tiles`. En el VPS, `docker-compose.yml` invoca `valhalla_service` directamente usando un `/tmp/valhalla.json` efímero para leer `/custom_files/valhalla_tiles.tar` montado como `:ro` sin intentar escribir en el volumen.

### Transferencia inicial al VPS

Solo necesitas subir `valhalla_tiles.tar` y `valhalla.json` (no hace falta transferir `spain-latest.osm.pbf` ni la carpeta descomprimida `valhalla_tiles/`):

```bash
rsync -avz --include='valhalla_tiles.tar' --include='valhalla.json' --exclude='*' ./infra/valhalla/tiles/ usuario@tu-vps:/home/fabio/projects/peseta-cli/infra/valhalla/tiles/
```

### Actualización sin *downtime* (*swap* atómico de carpeta)

Cuando refresques los tiles mensualmente:

```bash
# 1. Sube los nuevos tiles a un directorio paralelo en el VPS
rsync -avz --delete ./infra/valhalla/tiles/ usuario@tu-vps:/opt/peseta/infra/valhalla/tiles.new/

# 2. En el VPS, intercambia carpetas y reinicia únicamente valhalla
ssh usuario@tu-vps 'cd /opt/peseta/infra && \
  mv valhalla/tiles valhalla/tiles.old && \
  mv valhalla/tiles.new valhalla/tiles && \
  docker compose restart valhalla && \
  rm -rf valhalla/tiles.old'
```

---

## 3. Arranque con Docker Compose (Debian / Coolify)

### Opción A — Docker Compose directo

```bash
# En el VPS (/opt/peseta)
cp infra/.env.example infra/.env
# Edita infra/.env con una POSTGRES_PASSWORD robusta
docker compose --env-file infra/.env -f infra/docker-compose.yml up -d --build
```

Para publicar con HTTPS delante (Caddy / Nginx / Traefik), enlaza el puerto `127.0.0.1:${PESETA_API_PORT:-8010}` al proxy inverso y expón `https://api.tu-dominio.es`.

### Opción B — Despliegue en Coolify

1. Crea un nuevo recurso **Docker Compose** apuntando al repositorio y ruta `infra/docker-compose.yml`.
2. Define las variables de `infra/.env.example` en el panel **Environment Variables** de Coolify.
3. Configura en el servidor anfitrión el volumen persistente `./valhalla/tiles` con los tiles precompilados subidos por `rsync` (manteniendo el montaje `:ro`).
4. Asigna el dominio HTTPS de Coolify al servicio `api` (puerto interno `8000`).

---

## 4. Verificación post-despliegue

```bash
# 1. Comprueba consumo de RAM en runtime (< 2 GB para Valhalla) y healthchecks
docker compose -f infra/docker-compose.yml ps
docker stats --no-stream

# 2. Verifica estado de API, PostGIS, Valhalla y frescura de workers
curl -fsS http://127.0.0.1:8010/v1/health | python3 -m json.tool

# 3. Comprueba la restricción de un único snapshot activo LKG (índice uq_cnmc_single_lkg)
docker compose -f infra/docker-compose.yml exec postgres \
  psql -U peseta -d peseta -c \
  "SELECT snapshot_id, status, offer_count, is_lkg, fetched_at FROM cnmc_snapshots ORDER BY snapshot_id DESC LIMIT 5;"
```

Para conectar tu cliente local al VPS:

```bash
export PESETA_API_URL="https://api.tu-dominio.es"
uv run peseta electricity simulate --qr "<URL_QR>"
```
