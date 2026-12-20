"""Tests smoke de aislamiento y estructura del workspace en Fase 0."""

import re
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

import peseta_cli
import peseta_core
import peseta_server
from peseta_cli.cli import app

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]


def _normalized_dep_names(pyproject_path: Path) -> set[str]:
    """Extrae nombres normalizados de dependencias base de un pyproject.toml."""
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps: list[str] = data["project"]["dependencies"]
    names: set[str] = set()
    for spec in deps:
        pkg = re.split(r"[<>=!~;\[\s]", spec, maxsplit=1)[0].strip().lower()
        if pkg:
            names.add(pkg.replace("_", "-"))
    return names


def test_packages_importable() -> None:
    """Los tres paquetes del workspace se importan y exponen la misma versión."""
    assert peseta_core.__version__ == "0.3.0"
    assert peseta_cli.__version__ == "0.3.0"
    assert peseta_server.__version__ == "0.3.0"


def test_core_dependency_isolation() -> None:
    """peseta-core no debe declarar dependencias de red, servidor ni ML."""
    deps = _normalized_dep_names(ROOT_DIR / "packages" / "core" / "pyproject.toml")
    forbidden = {
        "httpx",
        "requests",
        "fastapi",
        "uvicorn",
        "asyncpg",
        "psycopg",
        "torch",
        "spacy",
        "presidio-analyzer",
        "pypdfium2",
        "gliner",
        "langfuse",
        "fpdf2",
        "reportlab",
    }
    assert deps.isdisjoint(forbidden), f"Dependencias prohibidas en peseta-core: {deps & forbidden}"


def test_cli_base_dependency_isolation() -> None:
    """El paquete base peseta no debe arrastrar servidor ni librerías ML/NLP/PDF."""
    deps = _normalized_dep_names(ROOT_DIR / "packages" / "cli" / "pyproject.toml")
    forbidden = {
        "fastapi",
        "asyncpg",
        "psycopg",
        "torch",
        "spacy",
        "presidio-analyzer",
        "pypdfium2",
        "gliner",
        "langfuse",
        "fpdf2",
        "reportlab",
    }
    assert deps.isdisjoint(forbidden), f"Dependencias prohibidas en peseta base: {deps & forbidden}"


def test_cli_version_command() -> None:
    """El comando peseta --version responde con la versión esperada."""
    runner = CliRunner()
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "peseta 0.3.0" in result.stdout
