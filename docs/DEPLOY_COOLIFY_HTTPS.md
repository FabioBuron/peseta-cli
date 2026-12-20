# Despliegue HTTPS público de `peseta-server` detrás de Coolify Proxy (Traefik)

Esta guía activa HTTPS con Let's Encrypt **sin tocar ni reiniciar Coolify, `coolify-proxy`, `n8n`, `postgres` ni `valhalla`**.

## Arquitectura verificada en este VPS
- **`coolify-proxy` (Traefik):** conectado a la red Docker externa `coolify` (`10.0.1.0/24`, IP proxy `10.0.1.5`).
- **Entrypoints activos:** `http` (`:80`) y `https` (`:443`).
- **CertResolver:** `letsencrypt` con desafío HTTP-01 en `http`.
- **Docker provider:** `--providers.docker=true` con `--providers.docker.exposedbydefault=false`.
- **File provider:** `--providers.file.directory=/traefik/dynamic/` (montado en `/data/coolify/proxy/dynamic/`).
- **Aislamiento actual:** `infra-postgres-1`, `infra-valhalla-1` y `infra-worker-1` no publican puertos en el host y solo viven en la red interna `infra_default`. `infra-api-1` enlaza únicamente en `127.0.0.1:8010:8000`.

## Endurecimiento activo en `peseta-server`
Antes de exponerlo a Internet, `peseta-server` ya incluye:
- **Proxy headers acotados:** `PESETA_FORWARDED_ALLOW_IPS=127.0.0.1,::1,10.0.1.0/24,172.16.0.0/12` (solo confía en `X-Forwarded-For` proveniente de loopback o red Docker de Coolify, nunca `*` por defecto).
- **Rate limiting en memoria (ventana deslizante, cota de 10.000 IPs):**
  - `POST /v1/fuel/optimize-route`: `15 req/min` por IP (`PESETA_RATE_LIMIT_FUEL_PER_MIN`) → `429` + `Retry-After`.
  - `GET /v1/geocode`: `30 req/min` por IP (`PESETA_RATE_LIMIT_GEOCODE_PER_MIN`) → `429` + `Retry-After`.
  - Resto de lecturas `/v1/*`: `120 req/min` por IP (`PESETA_RATE_LIMIT_READ_PER_MIN`) → `429` + `Retry-After`.
- **Límite de cuerpo:** `64 KiB` (`PESETA_MAX_BODY_BYTES=65536`) en middleware ASGI puro (verifica `Content-Length` y streaming chunked) → `413 Payload Too Large`.
- **Cabeceras de seguridad:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy: geolocation=(), microphone=(), camera=()`, preservando `Cache-Control` en respuestas cacheadas y `no-store` en el resto.
- **Timeout acotado en rutas:** `PESETA_ROUTE_TIMEOUT_SEC=25` → `504 Gateway Timeout` controlado.
- **CORS / TrustedHost opt-in:** desactivados/restrictivos por defecto; activables mediante `PESETA_CORS_ORIGINS` y `PESETA_ALLOWED_HOSTS`.

---

## Opción recomendada: override Compose (`docker-compose.coolify-https.yml`)

### Paso 1 — DNS
Crea un registro DNS `A` (y opcionalmente `AAAA`) apuntando tu subdominio (por ejemplo `api-peseta.tu-dominio.es`) a la IP pública del VPS. Si usas Cloudflare, deja inicialmente el proxy en *DNS only* (nube gris) para el primer desafío HTTP-01 de Let's Encrypt.

### Paso 2 — Configurar variables en `infra/.env`
Añade al final de `infra/.env` (no commitear):

```bash
PESETA_PUBLIC_DOMAIN=api-peseta.tu-dominio.es
PESETA_ALLOWED_HOSTS=api-peseta.tu-dominio.es,127.0.0.1,localhost
# Opcional: mantener vacío para API CLI/MCP pura; rellenar solo si añades frontend web
PESETA_CORS_ORIGINS=
```

### Paso 3 — Conectar únicamente `api` a la red `coolify`
Este comando recrea **solo** el contenedor `api`, dejando intactos `postgres`, `valhalla`, `worker`, Coolify y `n8n`:

```bash
cd /home/fabio/projects/peseta-cli
docker compose --env-file infra/.env \
  -f infra/docker-compose.yml \
  -f infra/docker-compose.coolify-https.yml \
  up -d api
```

### Paso 4 — Verificación HTTPS y aislamiento de puertos
```bash
# 1. Certificado TLS válido + cabeceras de seguridad + JSON 200
curl -fsSi https://api-peseta.tu-dominio.es/v1/health

# 2. Redirección HTTP -> HTTPS (debe devolver 301/308 a https://)
curl -sI http://api-peseta.tu-dominio.es/v1/health

# 3. Verificar que Postgres y Valhalla siguen sin puertos expuestos
docker ps --format "table {{.Names}}\t{{.Ports}}"
ss -tlnp | grep -E ':(5432|8002|8010)\b' || true
```

### Paso 5 — Configurar la CLI local / agentes
```bash
export PESETA_API_URL=https://api-peseta.tu-dominio.es
peseta ruta "Palencia" "Madrid" --json
```

---

## Alternativa: file-provider de Traefik
Si prefieres no conectar `infra-api-1` a la red `coolify`, puedes adaptar [`infra/coolify-traefik-dynamic.example.yaml`](../infra/coolify-traefik-dynamic.example.yaml) y copiarlo como root a `/data/coolify/proxy/dynamic/peseta-api.yaml` (siempre asegurando que el firewall permite tráfico desde `coolify-proxy` al gateway `10.0.1.1:8010`). El override Compose anterior suele ser más limpio y evita abrir `8010` en interfaces bridge adicionales.
