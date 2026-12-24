"""Tests unitarios del espejo diario MITECO en GitHub Releases (cero VPS, anti-bloqueo cloud)."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from peseta_cli.clients.miteco import (
    MITECO_MIRROR_CACHE_KEY,
    MITECO_MIRROR_MAX_COMPRESSED_BYTES,
    MITECO_MIRROR_MAX_DECOMPRESSED_BYTES,
    MITECO_MIRROR_URL,
    MitecoClient,
    _validate_mirror_url,
    is_mirror_disabled,
)
from peseta_cli.storage.db import LocalDatabase
from peseta_core.privacy import assert_no_pii


def _load_snapshot_script():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "build_miteco_snapshot.py"
    spec = importlib.util.spec_from_file_location("build_miteco_snapshot", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_miteco_snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


def _sample_raw_miteco() -> dict[str, object]:
    return {
        "Fecha": "24/12/2026 06:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "1001",
                "Rótulo": "ESTACION DEMO",
                "Provincia": "PALENCIA",
                "Municipio": "Palencia",
                "Dirección": "CALLE PRIVADA SECRETA 99",
                "Margen": "D",
                "Latitud": "42,0100",
                "Longitud (WGS84)": "-4,5300",
                "Horario": "L-D: 24H",
                "Precio Gasolina 95 E5": "1,499",
                "Precio Gasolina 98 E5": "",
                "Precio Gasoleo A": "1,389",
                "Precio Gasoleo Premium": "",
                "Precio Gases licuados del petróleo": "0,929",
                "Precio Hidrogeno": "",
                "C.P.": "34001",
            },
            {
                "IDEESS": "1002",
                "Rótulo": "SIN PRECIO",
                "Provincia": "MADRID",
                "Municipio": "Madrid",
                "Latitud": "40,4168",
                "Longitud (WGS84)": "-3,7038",
                "Precio Gasolina 95 E5": "",
            },
        ],
    }


def test_build_miteco_snapshot_script_minimal_zero_pii(tmp_path: Path) -> None:
    mod = _load_snapshot_script()
    in_file = tmp_path / "raw.json"
    in_file.write_text(json.dumps(_sample_raw_miteco()), encoding="utf-8")
    out_dir = tmp_path / "out"

    rc = mod.main(["--input-json", str(in_file), "--output-dir", str(out_dir)])
    assert rc == 0

    gz_path = out_dir / "miteco_snapshot.json.gz"
    meta_path = out_dir / "miteco_snapshot_meta.json"
    assert gz_path.exists() and meta_path.exists()
    gz_bytes = gz_path.read_bytes()
    assert len(gz_bytes) < 1_048_576

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["station_count"] == 1
    assert meta["gzip_bytes"] == len(gz_bytes)
    assert meta["sha256"] == hashlib.sha256(gz_bytes).hexdigest()

    decoded = gzip.decompress(gz_bytes).decode("utf-8")
    assert "CALLE PRIVADA SECRETA" not in decoded
    assert "C.P." not in decoded
    assert_no_pii(decoded, context="miteco snapshot")
    parsed = json.loads(decoded)
    assert parsed["station_count"] == 1
    assert parsed["ListaEESSPrecio"][0]["IDEESS"] == "1001"
    assert "Dirección" not in parsed["ListaEESSPrecio"][0]
    assert "Precio Gasolina 98 E5" not in parsed["ListaEESSPrecio"][0]


def test_miteco_mirror_fallback_redirect_and_sqlite_cache(tmp_path: Path) -> None:
    mod = _load_snapshot_script()
    snap = mod.build_minimal_snapshot_payload(
        _sample_raw_miteco(),
        fetched_at_utc=datetime(2026, 12, 24, 6, 15, tzinfo=UTC),
    )
    gz_bytes = gzip.compress(json.dumps(snap).encode("utf-8"), compresslevel=9)
    db = LocalDatabase(tmp_path / "mirror.db")
    calls: list[str] = []

    def _live_handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"live:{req.url.host}")
        return httpx.Response(403, request=req)

    def _mirror_handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"mirror:{req.url.host}")
        if req.url.host == "github.com":
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://release-assets.githubusercontent.com/assets/miteco_snapshot.json.gz"
                    )
                },
                request=req,
            )
        return httpx.Response(200, content=gz_bytes, request=req)

    now = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    client = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(_live_handler)),
        mirror_http_client=httpx.Client(transport=httpx.MockTransport(_mirror_handler)),
        retry_delay_seconds=0.0,
    )
    res1 = client.fetch_stations(now_utc=now)
    assert res1.source == "mirror:github_miteco_snapshot"
    assert res1.degraded_mode is True
    assert len(res1.stations) == 1
    assert res1.error_detail is not None and res1.error_detail.http_status == 403
    assert any("HTTP 403" in w and "snapshot espejo" in w for w in res1.warnings)
    assert "mirror:github.com" in calls
    assert "mirror:release-assets.githubusercontent.com" in calls

    # Segunda llamada dentro de 6 h sale de caché SQLite local con 0 llamadas de red.
    calls.clear()
    res2 = client.fetch_stations(now_utc=now + timedelta(hours=2))
    assert res2.source == "mirror:github_miteco_snapshot"
    assert res2.degraded_mode is True
    assert len(res2.stations) == 1
    assert calls == []
    assert (
        db.get_cached_miteco(
            now_utc=now + timedelta(hours=2),
            cache_key=MITECO_MIRROR_CACHE_KEY,
            ttl_minutes=360,
        )
        is not None
    )


def test_miteco_mirror_security_allowlist_and_zip_bomb(tmp_path: Path) -> None:
    for bad in (
        "http://github.com/FabioBuron/peseta-cli/releases/download/data-miteco-latest/a.gz",
        "https://evil.example/miteco_snapshot.json.gz",
        "https://user:pass@github.com/a.gz",
        "https://github.com:8443/a.gz",
    ):
        with pytest.raises(ValueError):
            _validate_mirror_url(bad)

    # Redirección hacia host fuera de allowlist bloqueada limpiamente.
    db = LocalDatabase(tmp_path / "sec.db")
    seen_hosts: list[str] = []

    def _evil_redir(req: httpx.Request) -> httpx.Response:
        seen_hosts.append(req.url.host)
        return httpx.Response(
            302,
            headers={"Location": "https://evil.example/payload.gz"},
            request=req,
        )

    c_redir = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, request=r))
        ),
        mirror_http_client=httpx.Client(transport=httpx.MockTransport(_evil_redir)),
        retry_delay_seconds=0.0,
    )
    res_redir = c_redir.fetch_stations()
    assert res_redir.stations == []
    assert res_redir.source == "unavailable"
    assert seen_hosts == ["github.com"]

    # Límite comprimido (> 2 MB).
    big_compressed = b"x" * (MITECO_MIRROR_MAX_COMPRESSED_BYTES + 1)
    c_big = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(503, request=r))
        ),
        mirror_http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    content=big_compressed,
                    headers={"Content-Length": str(len(big_compressed))},
                    request=r,
                )
            )
        ),
        retry_delay_seconds=0.0,
    )
    assert c_big.fetch_stations().source == "unavailable"

    # Anti zip-bomb (> 15 MB descomprimido).
    bomb_raw = b" " * (MITECO_MIRROR_MAX_DECOMPRESSED_BYTES + 2048)
    bomb_gz = gzip.compress(bomb_raw, compresslevel=9)
    assert len(bomb_gz) < MITECO_MIRROR_MAX_COMPRESSED_BYTES
    c_bomb = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(503, request=r))
        ),
        mirror_http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=bomb_gz, request=r))
        ),
        retry_delay_seconds=0.0,
    )
    assert c_bomb.fetch_stations().source == "unavailable"


def test_miteco_mirror_disabled_and_stale_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = LocalDatabase(tmp_path / "prio.db")
    mirror_called = False

    def _mirror_spy(req: httpx.Request) -> httpx.Response:
        nonlocal mirror_called
        mirror_called = True
        return httpx.Response(404, request=req)

    # Desactivado por flag (equivalente a --sin-espejo).
    assert is_mirror_disabled(disable_mirror=True) is True
    c_off = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, request=r))
        ),
        mirror_http_client=httpx.Client(transport=httpx.MockTransport(_mirror_spy)),
        allow_mirror=False,
        retry_delay_seconds=0.0,
    )
    assert c_off.fetch_stations().source == "unavailable"
    assert mirror_called is False

    # Desactivado por variable de entorno.
    monkeypatch.setenv("PESETA_DISABLE_MIRROR", "1")
    assert is_mirror_disabled() is True
    c_env = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, request=r))
        ),
        mirror_http_client=httpx.Client(transport=httpx.MockTransport(_mirror_spy)),
        retry_delay_seconds=0.0,
    )
    assert c_env.fetch_stations().source == "unavailable"
    assert mirror_called is False
    monkeypatch.delenv("PESETA_DISABLE_MIRROR", raising=False)

    # Caché SQLite caducada tiene prioridad sobre el espejo remoto.
    old_dt = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    db.save_miteco_cache(json.dumps(_sample_raw_miteco()), fetched_at=old_dt)
    c_stale = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, request=r))
        ),
        mirror_http_client=httpx.Client(transport=httpx.MockTransport(_mirror_spy)),
        retry_delay_seconds=0.0,
    )
    res_stale = c_stale.fetch_stations(now_utc=old_dt + timedelta(hours=4))
    assert res_stale.source == "sqlite_stale_cache:miteco"
    assert res_stale.degraded_mode is True
    assert mirror_called is False
    assert _validate_mirror_url(MITECO_MIRROR_URL) == MITECO_MIRROR_URL


def test_miteco_snapshot_workflow_structure() -> None:
    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "miteco-snapshot.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    # PyYAML 1.1 convierte "on" a True
    triggers = wf.get("on") or wf.get(True)
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    assert triggers["schedule"][0]["cron"] == "15 6 * * *"
    assert wf["permissions"] == {"contents": "write"}
    raw_txt = wf_path.read_text(encoding="utf-8")
    assert "actions/checkout@v7" in raw_txt
    assert "astral-sh/setup-uv@" in raw_txt
    assert "data-miteco-latest" in raw_txt
    assert "--prerelease" in raw_txt
    assert "--latest=false" in raw_txt
