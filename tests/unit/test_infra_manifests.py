"""Tests unitarios de validación estática de manifiestos Docker y scripts de infra."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
INFRA_DIR = ROOT_DIR / "infra"


def _parse_mem_limit_mib(raw: str) -> int:
    text = raw.strip().lower()
    if match := re.fullmatch(r"(\d+)\s*m", text):
        return int(match.group(1))
    if match := re.fullmatch(r"(\d+)\s*g", text):
        return int(match.group(1)) * 1024
    raise AssertionError(f"Formato mem_limit inesperado: {raw!r}")


def test_docker_compose_manifest_valhalla_ro_and_vps_memory_budget() -> None:
    """docker-compose.yml monta Valhalla :ro, desactiva build/elevación y acota RAM <= 6 GiB."""
    compose_path = INFRA_DIR / "docker-compose.yml"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))

    services = data["services"]
    assert {"postgres", "valhalla", "api", "worker"}.issubset(services.keys())

    total_mib = 0
    for name in ("postgres", "valhalla", "api", "worker"):
        svc = services[name]
        assert "mem_limit" in svc, f"Falta mem_limit en servicio {name}"
        assert "healthcheck" in svc or name == "worker", f"Falta healthcheck en {name}"
        total_mib += _parse_mem_limit_mib(str(svc["mem_limit"]))

    # Presupuesto holgado dentro de un VPS de 10 GB RAM dejando margen al SO y cachés.
    assert total_mib <= 6144, f"Suma de mem_limit demasiado alta para VPS 10 GB: {total_mib} MiB"

    valhalla = services["valhalla"]
    env = valhalla["environment"]
    assert str(env["build_tiles"]) == "False"
    assert str(env["use_tiles_ignore_pbf"]) == "True"
    assert str(env["build_tar"]) == "False"
    assert str(env["update_existing_config"]) == "False"
    assert str(env["build_elevation"]) == "False"
    assert str(env["use_elevation"]).lower() == "false"
    assert str(env["serve_tiles"]) == "True"

    assert "entrypoint" in valhalla
    command_str = "\n".join(str(c) for c in valhalla["command"])
    assert "/custom_files/valhalla_tiles.tar" in command_str
    assert "valhalla_service /tmp/valhalla.json" in command_str

    volumes = [str(v) for v in valhalla["volumes"]]
    assert any(":ro" in v and "/custom_files" in v for v in volumes)

    # Postgres y Valhalla permanecen en red interna Docker sin publicar puertos en el host.
    assert "ports" not in services["postgres"]
    assert "ports" not in valhalla

    # La API solo enlaza en loopback 127.0.0.1 y evita el puerto 8000 ocupado por Coolify.
    api_ports = [str(p) for p in services["api"]["ports"]]
    assert len(api_ports) == 1
    assert api_ports[0].startswith("127.0.0.1:")
    assert ":8000:" not in api_ports[0]
    assert "8010" in api_ports[0]


def test_valhalla_build_script_and_dockerfile_server() -> None:
    """build_tiles.sh tiene sintaxis bash válida, desactiva elevación y Dockerfile existe."""
    script_path = INFRA_DIR / "valhalla" / "build_tiles.sh"
    assert script_path.is_file()
    syntax = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    script_text = script_path.read_text(encoding="utf-8")
    assert 'build_elevation="False"' in script_text
    assert 'use_elevation="false"' in script_text
    assert 'serve_tiles="False"' in script_text

    dockerfile = INFRA_DIR / "Dockerfile.server"
    assert dockerfile.is_file()
    df_text = dockerfile.read_text(encoding="utf-8")
    assert "peseta-server" in df_text or "peseta_server" in df_text
