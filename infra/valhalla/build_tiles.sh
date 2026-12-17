#!/usr/bin/env bash
set -euo pipefail

# Compila tiles de Valhalla para España en máquina local (offline para el VPS),
# desactivando elevación/terreno para evitar picos de RAM y montarlos :ro en el VPS.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TILES_DIR="${1:-${SCRIPT_DIR}/tiles}"
PBF_URL="${SPAIN_PBF_URL:-https://download.geofabrik.de/europe/spain-latest.osm.pbf}"
PBF_FILE="${TILES_DIR}/spain-latest.osm.pbf"
VALHALLA_IMAGE="${VALHALLA_IMAGE:-ghcr.io/gis-ops/docker-valhalla/valhalla:latest}"

mkdir -p "${TILES_DIR}"

if [[ ! -f "${PBF_FILE}" ]]; then
    echo "Descargando ${PBF_URL} -> ${PBF_FILE}..."
    curl -fL --retry 3 -o "${PBF_FILE}" "${PBF_URL}"
fi

echo "Compilando tiles de Valhalla SIN elevación (use_elevation=false)..."
docker run --rm \
    -v "${TILES_DIR}:/custom_files" \
    -e tile_urls="" \
    -e use_tiles_ignore_pbf="False" \
    -e build_elevation="False" \
    -e use_elevation="false" \
    -e build_admins="True" \
    -e build_time_zones="True" \
    -e build_tar="True" \
    -e serve_tiles="False" \
    -e force_rebuild="True" \
    "${VALHALLA_IMAGE}"

echo "Tiles listos en ${TILES_DIR}."
echo "Para desplegar en el VPS (montaje :ro, solo hacen falta valhalla_tiles.tar y valhalla.json;"
echo "no hace falta subir spain-latest.osm.pbf ni el directorio descomprimido valhalla_tiles/):"
echo "  rsync -avz --include='valhalla_tiles.tar' --include='valhalla.json' --exclude='*' ${TILES_DIR}/ user@tu-vps:/home/fabio/projects/peseta-cli/infra/valhalla/tiles/"
