"""Tests unitarios de divulgación progresiva, `describe --json`, guardia no-TTY y errores JSON."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.help_catalog import VALID_COMMAND_NAMES
from peseta_core.describe import (
    CliErrorEnvelope,
    DescribeCommandResponse,
    DescribeIndexResponse,
)
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
DESCRIBE_SCHEMA_PATH = ROOT_DIR / "docs" / "schemas" / "describe.schema.json"
PROFILE_SCHEMA_PATH = ROOT_DIR / "docs" / "schemas" / "profile.schema.json"


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _normalize_help_text(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_ansi(text))


def _load_schema(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def test_root_help_progressive_disclosure_pointer_and_exit_codes() -> None:
    """peseta --help expone paneles limpios, contrato --json, --no-input, códigos y puntero."""
    runner = CliRunner(env={"COLUMNS": "140", "NO_COLOR": "1"})
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0, res.output

    out = _normalize_help_text(res.stdout)
    for expected in (
        "Comandos principales",
        "Perfil e Informes",
        "Integraciones y Agentes",
        "--json",
        "--no-input",
        "0",
        "1",
        "2",
        "Para detalle completo de un comando usa 'peseta COMANDO --help', "
        "'peseta ayuda COMANDO' o 'peseta describe COMANDO --json'.",
    ):
        assert expected in out


@pytest.mark.parametrize("cmd", ["luz", "gas", "ruta", "telco", "seguros"])
def test_command_help_and_ayuda_expose_deep_details_and_three_examples(cmd: str) -> None:
    """peseta COMANDO --help y peseta ayuda COMANDO incluyen formatos, perfil y 3 ejemplos."""
    runner = CliRunner(env={"COLUMNS": "140", "NO_COLOR": "1"})
    res_flag = runner.invoke(app, [cmd, "--help"])
    res_ayuda = runner.invoke(app, ["ayuda", cmd])
    assert res_flag.exit_code == 0, res_flag.output
    assert res_ayuda.exit_code == 0, res_ayuda.output

    for text in (_normalize_help_text(res_flag.stdout), _normalize_help_text(res_ayuda.stdout)):
        assert "Formatos autodetectados:" in text
        assert "peseta perfil" in text
        assert "Privacidad y fallback:" in text
        assert "Ejemplos:" in text
        assert text.count(f"peseta {cmd}") >= 3
        assert "--json" in text


def test_ayuda_root_alias_and_unknown_command_error_json() -> None:
    """peseta ayuda soporta raíz, alias legacy y devuelve código 2 con lista en desconocido."""
    runner = CliRunner(env={"COLUMNS": "140", "NO_COLOR": "1"})

    root_help = runner.invoke(app, ["--help"])
    ayuda_root = runner.invoke(app, ["ayuda"])
    assert ayuda_root.exit_code == 0
    assert ayuda_root.stdout == root_help.stdout

    ayuda_legacy = runner.invoke(app, ["ayuda", "fuel"])
    assert ayuda_legacy.exit_code == 0
    assert "peseta ruta" in ayuda_legacy.stdout

    err_human = runner.invoke(app, ["ayuda", "inventado"])
    assert err_human.exit_code == 2
    for valid_cmd in VALID_COMMAND_NAMES:
        assert valid_cmd in err_human.stderr

    err_json = runner.invoke(app, ["ayuda", "inventado", "--json"])
    assert err_json.exit_code == 2
    assert err_json.stdout == ""
    env = CliErrorEnvelope.model_validate_json(err_json.stderr)
    assert env.error.code == "UNKNOWN_COMMAND"


def test_describe_index_and_per_command_schemas_and_profile_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """peseta describe --json valida contra esquema, refleja perfil en vivo e incrusta schemas."""
    db_path = tmp_path / "describe_profile.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    describe_schema = _load_schema(DESCRIBE_SCHEMA_PATH)
    runner = CliRunner()

    # 1. Índice compacto (sin crear DB en disco)
    idx_res = runner.invoke(app, ["describe", "--json"])
    assert idx_res.exit_code == 0, idx_res.output
    assert_no_pii(idx_res.stdout, context="describe index --json")
    assert not db_path.exists()
    idx_payload = json.loads(idx_res.stdout)
    jsonschema.validate(instance=idx_payload, schema=describe_schema)
    idx_model = DescribeIndexResponse.model_validate(idx_payload)
    assert len(idx_model.commands) == len(VALID_COMMAND_NAMES)
    assert idx_model.profile_persisted is False
    assert idx_model.recommended_inspect_command == "peseta describe COMANDO --json"
    assert len(idx_res.stdout) < 4000

    # 2. Detalle por cada comando canónico + esquemas embebidos
    for cmd_name in VALID_COMMAND_NAMES:
        res_cmd = runner.invoke(app, ["describe", cmd_name, "--json"])
        assert res_cmd.exit_code == 0, f"describe {cmd_name}: {res_cmd.output}"
        assert_no_pii(res_cmd.stdout, context=f"describe {cmd_name}")
        cmd_payload = json.loads(res_cmd.stdout)
        jsonschema.validate(instance=cmd_payload, schema=describe_schema)
        cmd_model = DescribeCommandResponse.model_validate(cmd_payload)
        assert cmd_model.command == cmd_name
        assert "$schema" in cmd_model.output_schema
        assert "$schema" in cmd_model.error_schema
        assert len(cmd_model.examples) == 3

    # 3. Tras configurar perfil parcial, default_source pasa de 'fabrica' a 'perfil'
    ruta_before = DescribeCommandResponse.model_validate_json(
        runner.invoke(app, ["describe", "ruta", "--json"]).stdout
    )
    by_name_before = {p.name: p for p in ruta_before.parameters}
    assert by_name_before["carburante"].default_source == "fabrica"
    assert by_name_before["carburante"].default == "G95E5"

    cfg = runner.invoke(
        app,
        ["perfil", "configurar", "--carburante", "GOA+", "--litros", "55", "--json"],
    )
    assert cfg.exit_code == 0, cfg.output
    jsonschema.validate(instance=json.loads(cfg.stdout), schema=_load_schema(PROFILE_SCHEMA_PATH))

    ruta_after = DescribeCommandResponse.model_validate_json(
        runner.invoke(app, ["describe", "ruta", "--json"]).stdout
    )
    by_name_after = {p.name: p for p in ruta_after.parameters}
    assert by_name_after["carburante"].default == "GOA+"
    assert by_name_after["carburante"].default_source == "perfil"
    assert by_name_after["litros"].default == "55"
    assert by_name_after["litros"].default_source == "perfil"
    assert by_name_after["consumo"].default_source == "fabrica"

    # 4. Vistas legibles sin --json y error JSON en comando inexistente
    assert runner.invoke(app, ["describe"]).exit_code == 0
    assert runner.invoke(app, ["describe", "luz"]).exit_code == 0

    bad_desc = runner.invoke(app, ["describe", "fantasma", "--json"])
    assert bad_desc.exit_code == 2
    assert bad_desc.stdout == ""
    err_env = CliErrorEnvelope.model_validate_json(bad_desc.stderr)
    assert err_env.error.code == "UNKNOWN_COMMAND"


def test_non_tty_and_no_input_guard_never_mounts_textual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """En stdin no-TTY o --no-input nunca monta Textual y devuelve código 2 con pista."""

    def _forbidden_tui(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("No debía instanciarse PesetaApp fuera de TTY / con --no-input.")

    monkeypatch.setattr("peseta_cli.tui.app.PesetaApp.__init__", _forbidden_tui)
    runner = CliRunner()

    # En CliRunner stdin.isatty() es False automáticamente
    bare = runner.invoke(app, [])
    assert bare.exit_code == 2
    assert "peseta --help" in bare.stderr

    bare_json = runner.invoke(app, ["--json"])
    assert bare_json.exit_code == 2
    assert bare_json.stdout == ""
    assert CliErrorEnvelope.model_validate_json(bare_json.stderr).error.code == "MISSING_COMMAND"

    for tui_args in (
        ["--demo"],
        ["--demo", "--no-input"],
        ["--demo", "--json"],
        ["luz", "--demo", "--tui"],
        ["luz", "--demo", "--tui", "--no-input"],
        ["gas", "--demo", "--tui"],
        ["ruta", "--demo", "--tui"],
        ["seguros", "--demo", "--tui"],
    ):
        res = runner.invoke(app, tui_args)
        assert res.exit_code == 2, f"Esperado código 2 en {tui_args}: {res.output}"
        if "--json" in tui_args:
            assert res.stdout == ""
            env = CliErrorEnvelope.model_validate_json(res.stderr)
            assert env.error.code == "NON_INTERACTIVE_TTY_REQUIRED"

    # En una TTY simulada sin --no-input, peseta sin comando sí muestra ayuda (exit 0)
    monkeypatch.setattr("peseta_cli.cli._stdin_is_tty", lambda: True)
    tty_bare = runner.invoke(app, [])
    assert tty_bare.exit_code == 0
    assert "Comandos principales" in tty_bare.stdout


def test_structured_json_errors_on_stderr_and_empty_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Errores controlados (código 1 y 2) con --json escriben JSON en stderr y stdout vacío."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "err_json.db"))
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    runner = CliRunner()

    code2_cases = [
        ["luz", "--flag-desconocido", "--json"],
        ["comando-inexistente", "--json"],
        ["luz", "--json"],
        ["luz", "--potencia-p1", "-1", "--demo", "--json"],
        ["gas", "--json"],
        ["gas", "--kwh", "-5", "--json"],
        ["ruta", "Palencia", "--json"],
        ["ruta", "--demo", "--tui", "--json"],
        ["seguros", "--json"],
        ["informe", "--json"],
        ["perfil", "configurar", "--carburante", "keroseno", "--json"],
    ]
    for args in code2_cases:
        res = runner.invoke(app, args)
        assert res.exit_code == 2, f"Esperado code 2 en {args}: {res.stdout} {res.stderr}"
        assert res.stdout == "", f"stdout debe estar vacío en {args}: {res.stdout!r}"
        env = CliErrorEnvelope.model_validate_json(res.stderr)
        assert env.error.code and env.error.message and env.error.hint

    code1_cases = [
        ["ruta", "http://169.254.169.254/latest/meta-data", "--json"],
        ["luz", "https://no-cnmc.example/bad", "--json"],
        ["luz", "https://no-cnmc.example/bad", "--offline", "--json"],
    ]
    for args in code1_cases:
        res = runner.invoke(app, args)
        assert res.exit_code == 1, f"Esperado code 1 en {args}: {res.stdout} {res.stderr}"
        assert res.stdout == "", f"stdout debe estar vacío en {args}: {res.stdout!r}"
        env = CliErrorEnvelope.model_validate_json(res.stderr)
        assert env.error.code and env.error.message and env.error.hint


def test_real_subprocess_non_tty_and_describe_json(tmp_path: Path) -> None:
    """Ejecuta el binario real en subproceso comprobando no-TTY y describe --json."""
    env = {"PESETA_DB_PATH": str(tmp_path / "subproc.db"), "PATH": "/usr/bin:/bin"}
    bin_path = str(ROOT_DIR / ".venv" / "bin" / "peseta")

    proc_bare = subprocess.run(
        [bin_path],
        input="",
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc_bare.returncode == 2
    assert proc_bare.stdout == ""

    proc_desc = subprocess.run(
        [bin_path, "describe", "ruta", "--json"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc_desc.returncode == 0, proc_desc.stderr
    assert proc_desc.stderr == ""
    cmd_doc = DescribeCommandResponse.model_validate_json(proc_desc.stdout)
    assert cmd_doc.command == "ruta"
