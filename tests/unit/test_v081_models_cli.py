"""Tests unitarios y de seguridad para `peseta models` y registro SHA-256 de Hugging Face."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from peseta_cli.ai.model_registry import (
    MODEL_REGISTRY,
    ModelChecksumMismatchError,
    ModelDownloadBlockedError,
    ModelFileSpec,
    ModelPathError,
    ModelSpec,
    check_local_slm_runtime,
    download_model_file,
    download_models,
    get_models_status,
    remove_models,
    resolve_models_root_dir,
    safe_model_file_path,
    validate_hf_download_url,
    verify_models,
)
from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker, resolve_onnx_pii_model_dir
from peseta_cli.cli import app
from peseta_core.privacy import PiiLeakError, assert_no_pii

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        *,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        json_data: Any = None,
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = chunks or []
        self._json_data = json_data

    def iter_bytes(self, chunk_size: int = 65_536) -> Any:
        _ = chunk_size
        yield from self._chunks

    def json(self) -> Any:
        return self._json_data


class _FakeClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str, bool]] = []

    @contextmanager
    def stream(
        self,
        method: str,
        url: str,
        *,
        follow_redirects: bool = False,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _ = headers
        self.calls.append((method, url, follow_redirects))
        yield self._handler(url)

    def get(self, url: str, *, timeout: float = 1.0) -> _FakeResponse:
        _ = timeout
        self.calls.append(("GET", url, False))
        return self._handler(url)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_spec(
    filename: str, payload: bytes, *, max_bytes: int = 10_000
) -> tuple[ModelSpec, ModelFileSpec]:
    fspec = ModelFileSpec(
        filename=filename,
        repo_id="FABIOLO222/peseta-pii-ner",
        sha256=_sha256_bytes(payload),
        max_bytes=max_bytes,
        approx_bytes=len(payload),
    )
    mspec = ModelSpec(
        key="pii-ner",
        aliases=(),
        repo_id="FABIOLO222/peseta-pii-ner",
        subdir="peseta-pii-ner",
        include_in_all=True,
        description="fake",
        files=(fspec,),
    )
    return mspec, fspec


def test_sha256_registry_digests_pass_assert_no_pii_while_real_phones_fail() -> None:
    """Los 8 SHA-256 oficiales pasan assert_no_pii; teléfonos reales siguen bloqueados."""
    for spec in MODEL_REGISTRY.values():
        for fspec in spec.files:
            assert_no_pii(f'"sha256": "{fspec.sha256}"', context=f"{spec.key}/{fspec.filename}")
    for real_phone in ("628891654", "Tel:612345678", "+34 628 891 654", "628 89 16 54"):
        with pytest.raises(PiiLeakError):
            assert_no_pii(real_phone, context="real-phone")


def test_validate_hf_download_url_allowlist_and_ssrf_blocks() -> None:
    for ok_url in (
        "https://huggingface.co/FABIOLO222/peseta-pii-ner/resolve/main/model_int8.onnx",
        "https://hf.co/FABIOLO222/peseta-extract/resolve/main/Modelfile",
        "https://us.aws.cdn.hf.co/xet-bridge-us/abc123",
        "https://cas-bridge.xethub.hf.co/token",
        "https://cdn-lfs-us-1.huggingface.co/repos/xyz",
    ):
        assert validate_hf_download_url(ok_url) == ok_url

    for bad_url in (
        "http://huggingface.co/FABIOLO222/peseta-pii-ner/resolve/main/model_int8.onnx",
        "https://evil.example.com/model_int8.onnx",
        "https://huggingface.co.evil.com/model.onnx",
        "https://user:pass@huggingface.co/model.onnx",
        "https://huggingface.co:8443/model.onnx",
        "https://127.0.0.1/model.onnx",
        "https://[::1]/model.onnx",
        "file:///etc/passwd",
        "https://hf.co/bad\nheader",
    ):
        with pytest.raises(ModelDownloadBlockedError):
            validate_hf_download_url(bad_url)


def test_download_follows_relative_307_and_cdn_302_and_is_idempotent(tmp_path: Path) -> None:
    payload = b"hello-onnx-weights"
    mspec, fspec = _make_fake_spec("model_int8.onnx", payload)

    def handler(url: str) -> _FakeResponse:
        if url.endswith("/resolve/main/model_int8.onnx"):
            return _FakeResponse(
                307,
                headers={"location": "/api/resolve-cache/models/FABIOLO222/model_int8.onnx"},
            )
        if "resolve-cache" in url:
            return _FakeResponse(
                302,
                headers={"location": "https://us.aws.cdn.hf.co/xet-bridge-us/blob"},
            )
        return _FakeResponse(
            200,
            headers={"content-length": str(len(payload))},
            chunks=[payload[:6], payload[6:]],
        )

    client = _FakeClient(handler)
    res1 = download_model_file(mspec, fspec, tmp_path, http_client=client)
    assert res1["status"] == "downloaded"
    assert res1["bytes"] == len(payload)
    assert all(not follow for _, _, follow in client.calls)
    dest = Path(res1["path"])
    assert dest.read_bytes() == payload
    assert not (dest.parent / "model_int8.onnx.part").exists()

    # Segunda llamada sin --force: idempotente, cero llamadas HTTP
    client2 = _FakeClient(lambda _u: (_ for _ in ()).throw(AssertionError("No debe pedir red")))
    res2 = download_model_file(mspec, fspec, tmp_path, http_client=client2)
    assert res2["status"] == "already_verified"
    assert client2.calls == []

    # Con force=True vuelve a descargar
    client3 = _FakeClient(handler)
    res3 = download_model_file(mspec, fspec, tmp_path, force=True, http_client=client3)
    assert res3["status"] == "downloaded"
    assert len(client3.calls) == 3


def test_download_rejects_checksum_mismatch_and_cleans_part(tmp_path: Path) -> None:
    mspec, fspec = _make_fake_spec("model_int8.onnx", b"expected-bytes")
    client = _FakeClient(lambda _u: _FakeResponse(200, chunks=[b"corrupted-bytes"]))
    with pytest.raises(ModelChecksumMismatchError) as exc_info:
        download_model_file(mspec, fspec, tmp_path, http_client=client)
    assert exc_info.value.code == "MODEL_CHECKSUM_MISMATCH"
    subdir = tmp_path / "peseta-pii-ner"
    assert not (subdir / "model_int8.onnx").exists()
    assert not (subdir / "model_int8.onnx.part").exists()


def test_download_rejects_oversize_and_malicious_redirect_without_part(tmp_path: Path) -> None:
    mspec, fspec = _make_fake_spec("model_int8.onnx", b"0123456789", max_bytes=5)
    oversize_client = _FakeClient(lambda _u: _FakeResponse(200, chunks=[b"0123456789"]))
    with pytest.raises(ModelDownloadBlockedError):
        download_model_file(mspec, fspec, tmp_path, http_client=oversize_client)
    assert not list((tmp_path / "peseta-pii-ner").glob("*.part"))

    evil_client = _FakeClient(
        lambda _u: _FakeResponse(302, headers={"location": "https://evil.example.org/pwn"})
    )
    with pytest.raises(ModelDownloadBlockedError):
        download_model_file(mspec, fspec, tmp_path, http_client=evil_client)
    assert not list((tmp_path / "peseta-pii-ner").glob("*.part"))

    downgrade_client = _FakeClient(
        lambda _u: _FakeResponse(302, headers={"location": "http://huggingface.co/model"})
    )
    with pytest.raises(ModelDownloadBlockedError):
        download_model_file(mspec, fspec, tmp_path, http_client=downgrade_client)
    assert not list((tmp_path / "peseta-pii-ner").glob("*.part"))


def test_path_traversal_and_symlink_rejected(tmp_path: Path) -> None:
    with pytest.raises(ModelPathError):
        resolve_models_root_dir("../../etc")
    with pytest.raises(ModelPathError):
        resolve_models_root_dir("bad\x00dir")

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ModelPathError):
        resolve_models_root_dir(link_dir)

    mspec, fspec = _make_fake_spec("../escape.onnx", b"x")
    with pytest.raises(ModelPathError):
        safe_model_file_path(tmp_path, mspec, fspec)

    # Symlink en subdirectorio de modelo también se rechaza
    models_root = tmp_path / "models"
    models_root.mkdir()
    target_outside = tmp_path / "outside"
    target_outside.mkdir()
    (models_root / "peseta-pii-ner").symlink_to(target_outside)
    mspec_ok, fspec_ok = _make_fake_spec("model_int8.onnx", b"x")
    with pytest.raises(ModelPathError):
        safe_model_file_path(models_root, mspec_ok, fspec_ok)


def test_status_verify_remove_and_dry_run_keep_unrelated_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # dry-run no crea ficheros ni abre red
    dry = download_models("all", root_dir=tmp_path, dry_run=True)
    assert dry["models"] == ["pii-ner", "extract"]
    assert "extract-1.5b" not in dry["models"]
    assert not (tmp_path / "peseta-pii-ner").exists()

    # Simula instalación parcial de pii-ner + archivo ajeno del usuario
    pii_dir = tmp_path / "peseta-pii-ner"
    pii_dir.mkdir()
    unrelated = pii_dir / "mi_nota_personal.txt"
    unrelated.write_text("no borrar", encoding="utf-8")
    (pii_dir / "metrics.json").write_bytes(b"wrong-content")

    st = get_models_status(root_dir=tmp_path, check_runtime=False)
    by_key = {m["key"]: m for m in st["models"]}
    assert by_key["pii-ner"]["state"] == "partial"
    assert by_key["extract"]["state"] == "missing"
    assert by_key["extract-1.5b"]["state"] == "missing"

    ver = verify_models("pii-ner", root_dir=tmp_path)
    assert ver["ok"] is False
    ver_files = {f["filename"]: f["status"] for f in ver["files"]}
    assert ver_files["metrics.json"] == "corrupted"
    assert ver_files["model_int8.onnx"] == "missing"

    rem = remove_models("pii-ner", root_dir=tmp_path)
    assert rem["ok"] is True
    assert not (pii_dir / "metrics.json").exists()
    assert unrelated.exists()
    assert unrelated.read_text(encoding="utf-8") == "no borrar"

    # check_local_slm_runtime bloquea URL no loopback
    monkeypatch.setenv("PESETA_LOCAL_SLM_URL", "https://remote.example.org")
    rt_bad = check_local_slm_runtime()
    assert rt_bad["configured_url_loopback"] is False
    assert rt_bad["ollama_reachable"] is False

    # check_local_slm_runtime consulta loopback con mock
    monkeypatch.setenv("PESETA_LOCAL_SLM_URL", "http://127.0.0.1:11434")
    fake_slm = _FakeClient(
        lambda u: _FakeResponse(
            200,
            json_data={"models": [{"name": "peseta-extract"}]}
            if u.endswith("/api/tags")
            else {"data": [{"id": "peseta-extract.gguf"}]},
        )
    )
    rt_ok = check_local_slm_runtime(http_client=fake_slm)
    assert rt_ok["ollama_reachable"] is True
    assert "peseta-extract" in rt_ok["models_loaded"]


def test_onnx_pii_masker_autodetects_peseta_models_dir_and_xdg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PESETA_PII_ONNX_DIR", raising=False)
    models_root = tmp_path / "custom_models"
    (models_root / "peseta-pii-ner").mkdir(parents=True)
    monkeypatch.setenv("PESETA_MODELS_DIR", str(models_root))
    assert resolve_onnx_pii_model_dir() == models_root / "peseta-pii-ner"

    monkeypatch.delenv("PESETA_MODELS_DIR", raising=False)
    xdg_dir = tmp_path / "xdg"
    (xdg_dir / "peseta" / "models" / "peseta-pii-ner").mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))
    assert resolve_onnx_pii_model_dir() == xdg_dir / "peseta" / "models" / "peseta-pii-ner"

    # Cuando no existe, sugiere `peseta models download pii-ner`
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "empty_xdg"))
    masker = OnnxPiiMasker()
    assert masker.is_available() is False
    assert "peseta models download pii-ner" in (masker.unavailable_reason or "")


def test_cli_models_commands_a11y_and_remove_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PESETA_MODELS_DIR", str(tmp_path))

    # status --json + humano NO_COLOR/80 cols
    res_st_json = runner.invoke(app, ["models", "status", "--json", "--no-input"])
    assert res_st_json.exit_code == 0, res_st_json.output
    data = json.loads(res_st_json.stdout)
    assert_no_pii(res_st_json.stdout, context="cli models status json")
    assert {m["key"] for m in data["models"]} == {"pii-ner", "extract", "extract-1.5b"}

    res_st_txt = runner.invoke(app, ["models", "status", "--no-input"])
    assert res_st_txt.exit_code == 0
    assert not _ANSI_RE.search(res_st_txt.stdout)
    assert "…" not in res_st_txt.stdout
    assert max(len(line) for line in res_st_txt.stdout.splitlines()) <= 80

    # download --dry-run --json
    res_dry = runner.invoke(app, ["models", "download", "all", "--dry-run", "--json", "--no-input"])
    assert res_dry.exit_code == 0, res_dry.output
    dry_data = json.loads(res_dry.stdout)
    assert dry_data["dry_run"] is True
    assert dry_data["models"] == ["pii-ner", "extract"]

    # verify en vacío -> exit 1 + JSON con ok=false
    res_ver = runner.invoke(app, ["models", "verify", "pii-ner", "--json", "--no-input"])
    assert res_ver.exit_code == 1
    assert json.loads(res_ver.stdout)["ok"] is False

    # remove en modo no interactivo sin --yes ni --no-input -> exit 2
    res_rem_blocked = runner.invoke(app, ["models", "remove", "pii-ner", "--json"])
    assert res_rem_blocked.exit_code == 2
    assert "CONFIRMATION_REQUIRED" in res_rem_blocked.stderr

    # remove con --yes -> exit 0
    res_rem_ok = runner.invoke(app, ["models", "remove", "pii-ner", "--yes", "--json"])
    assert res_rem_ok.exit_code == 0
    assert json.loads(res_rem_ok.stdout)["ok"] is True

    # path traversal por CLI -> exit 2
    res_bad_dir = runner.invoke(app, ["models", "status", "--dir", "../../etc", "--json"])
    assert res_bad_dir.exit_code == 2
    assert "INVALID_MODELS_DIR" in res_bad_dir.stderr

    # Cold-start: `models --help` no importa httpx ni deps pesadas
    code = (
        "import sys; from typer.testing import CliRunner; from peseta_cli.cli import app; "
        "r = CliRunner().invoke(app, ['models', '--help']); assert r.exit_code == 0; "
        "bad = [m for m in ('httpx', 'onnxruntime', 'tokenizers', 'numpy', 'torch', 'spacy') "
        "if m in sys.modules]; print(bad); assert bad == []"
    )
    env = dict(os.environ)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert "[]" in proc.stdout


def test_qa_regressions_labeled_cups_iso_date_dni_help_width_and_mcp_missing_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regresiones de QA final: CUPS etiquetado, DNI/fecha ISO, ancho <=80 y MCP needs_input."""
    from peseta_core.privacy.shield import PiiShield, find_shield_residuals

    # 1. CUPS etiquetado con checksum inválido/sintético siempre se enmascara y detecta como residuo
    raw_cups = "CUPS: ES0021000000000000ZZ9A"
    assert "CUPS_ETIQUETADO" in find_shield_residuals(raw_cups)
    shield_res = PiiShield().redact_text(f"Titular: Laura\n{raw_cups}\nPotencia: 4,6 kW")
    assert "ES0021000000000000ZZ9A" not in shield_res.redacted_text
    assert "[CUPS_1]" in shield_res.redacted_text
    assert shield_res.verified_clean is True

    # CLI redactar también enmascara el CUPS etiquetado
    inv = tmp_path / "factura.txt"
    inv.write_text(f"FACTURA 2.0TD\n{raw_cups}\nImporte total: 50,00 EUR\n", encoding="utf-8")
    runner = CliRunner()
    res_red = runner.invoke(app, ["redactar", str(inv), "--tipo", "luz", "--json", "--no-input"])
    assert res_red.exit_code == 0, res_red.output
    red_json = json.loads(res_red.stdout)
    assert "ES0021000000000000ZZ9A" not in (red_json["redacted_text"] or "")
    assert "[CUPS_1]" in (red_json["redacted_text"] or "")

    # 2. Fechas ISO seguidas de salto de línea o palabra acentuada no disparan DNI_NIE
    assert_no_pii("2025-05-30\nLímites:\n2025-05-30 Ley", context="iso-date-ok")
    for real_dni in ("12345678Z", "12.345.678-Z", "NIF:12345678Z", "12345678 Z"):
        with pytest.raises(PiiLeakError):
            assert_no_pii(real_dni, context="real-dni")

    # 3. `peseta models --help` y `peseta ayuda models` respetan COLUMNS=80
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    for args in (["models", "--help"], ["ayuda", "models"]):
        res = runner.invoke(app, args)
        assert res.exit_code == 0
        assert not _ANSI_RE.search(res.stdout)
        assert "…" not in res.stdout
        assert max((len(line) for line in res.stdout.splitlines()), default=0) <= 80

    # 4. MCP optimize_fuel_route con solo origin no repite origin en missing_fields
    from peseta_cli.mcp.server import create_mcp_server

    server = create_mcp_server()
    import asyncio

    async def _call() -> dict[str, Any]:
        result = await server.call_tool("optimize_fuel_route", {"origin": "Palencia"})
        text_blocks = result.content if hasattr(result, "content") else result[0]
        return json.loads(text_blocks[0].text)

    mcp_payload = asyncio.run(_call())
    body = mcp_payload["data"]
    missing_names = [m["field"] for m in body["missing_fields"]]
    assert missing_names == ["destination"]
    assert body["already_known"]["origin"] == "Palencia"
