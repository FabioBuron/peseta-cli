"""Tests de paridad de ayuda rápida y empuje de cobertura real en peseta_cli."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import warnings
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli._root_help import (
    ROOT_HELP_EPILOG,
    ROOT_HELP_OPTIONS,
    ROOT_HELP_PANELS,
    is_fast_root_help_argv,
    render_root_help,
)
from peseta_cli.cli import app
from peseta_cli.clients.maps_resolver import resolve_short_maps_url
from peseta_cli.clients.miteco import (
    MITECO_MIRROR_CACHE_KEY,
    MitecoClient,
    _format_cache_age,
    _is_ipv4_bind_unavailable,
    _parse_mirror_fetched_at,
)
from peseta_cli.mcp.compact import (
    compact_electricity,
    compact_ev_route,
    compact_fuel_route,
    compact_gas,
    compact_insurance_audit,
    compact_insurance_renewal,
    compact_json_schema,
    compact_mortgage_bonuses,
    compact_mortgage_switch,
    compact_nearby_fuel,
    compact_report,
    compact_report_markdown,
    compact_telco,
    dedupe_texts,
    summarize_electricity,
    summarize_ev_route,
    summarize_fuel_route,
    summarize_gas,
    summarize_nearby_fuel,
)
from peseta_cli.mcp.normalize import (
    McpInputValidationError,
    format_validation_hint,
    normalize_bono_social,
    normalize_brand_discounts,
    normalize_brands,
    normalize_decimal,
    normalize_fuel_type,
    normalize_int,
    normalize_number,
    normalize_percent_level,
    normalize_profile_mode,
    normalize_streaming,
    normalize_telco_networks,
    normalize_territory,
    route_embedded_maps_url,
)
from peseta_cli.mcp.server import (
    _sanitize_maps_place_label,
    _stderr_showwarning,
    analyze_electricity_csv,
    analyze_mortgage_bonuses,
    audit_insurance_policies,
    compare_insurance_renewals,
    compare_mortgage_switch,
    find_nearby_fuel,
    generate_cancellation_letter,
    generate_executive_report,
    optimize_ev_route,
    optimize_fuel_route,
    optimize_telco_bundle,
    save_user_profile,
    simulate_electricity_20td,
    simulate_gas_tur,
    simulate_mortgage_prepayment,
)
from peseta_cli.storage.db import (
    LocalDatabase,
    _compact_json_str,
    _decompress_cache_payload,
)
from peseta_core.fuel import GeoPoint, MapUrlParseError


def test_fast_root_help_matches_typer_root_help_strictly() -> None:
    """Garantiza paridad exacta entre render_root_help() (stdlib) y Typer `app --help`."""
    runner = CliRunner()
    typer_res = runner.invoke(app, ["--help"])
    assert typer_res.exit_code == 0
    fast_out = render_root_help(width=80)

    assert "Usage: peseta [OPTIONS] COMMAND [ARGS]..." in fast_out
    assert "Usage: peseta [OPTIONS] COMMAND [ARGS]..." in typer_res.stdout
    for opt_flag, _ in ROOT_HELP_OPTIONS:
        assert opt_flag in fast_out
        assert opt_flag in typer_res.stdout
    for panel_title, rows in ROOT_HELP_PANELS:
        assert f"{panel_title}:" in fast_out
        assert f"{panel_title}:" in typer_res.stdout
        for cmd_name, _ in rows:
            assert f"  {cmd_name} " in fast_out
            assert f"  {cmd_name} " in typer_res.stdout
    for line in ROOT_HELP_EPILOG.splitlines():
        if line == "\b" or not line.strip():
            continue
        assert line.strip() in fast_out
        assert line.strip() in typer_res.stdout

    assert is_fast_root_help_argv(["--help"]) is True
    assert is_fast_root_help_argv(["-h"]) is True
    assert is_fast_root_help_argv(["--no-color", "--help"]) is True
    assert is_fast_root_help_argv(["luz", "--help"]) is False
    assert is_fast_root_help_argv([]) is False

    exe = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "peseta"
    proc = subprocess.run([str(exe), "--help"], capture_output=True, text=True, check=True)
    assert "\x1b[" not in proc.stdout
    assert "Comandos principales:" in proc.stdout
    proc_nc = subprocess.run(
        [str(exe), "--no-color", "-h"], capture_output=True, text=True, check=True
    )
    assert proc_nc.stdout == proc.stdout
    proc_v = subprocess.run([str(exe), "--version"], capture_output=True, text=True, check=True)
    assert proc_v.stdout.startswith("peseta ")


def test_mcp_normalize_error_and_edge_branches() -> None:
    err = McpInputValidationError(
        field="fuel", value="agua", message="inválido", allowed_values=["G95E5"]
    )
    d = err.to_error_dict()
    assert d["code"] == "INVALID_INPUT" and d["allowed_values"] == ["G95E5"]
    assert "agua" in format_validation_hint("fuel", "agua", ["G95E5"])

    assert normalize_fuel_type(None) is None
    assert normalize_fuel_type("   ") is None
    with pytest.raises(McpInputValidationError):
        normalize_fuel_type("queroseno")

    assert normalize_decimal("", field="x") is None
    assert normalize_decimal(Decimal("3.5"), field="x") == Decimal("3.5")
    assert normalize_decimal("1,234.56", field="x") == Decimal("1234.56")
    assert normalize_number("4,5", field="x", min_value=1.0, max_value=10.0) == 4.5
    with pytest.raises(McpInputValidationError):
        normalize_decimal(True, field="x")
    with pytest.raises(McpInputValidationError):
        normalize_decimal("NaN", field="x")
    with pytest.raises(McpInputValidationError):
        normalize_decimal("no_num", field="x")
    with pytest.raises(McpInputValidationError):
        normalize_decimal(1, field="x", min_value=Decimal("5"))
    with pytest.raises(McpInputValidationError):
        normalize_decimal(10, field="x", max_value=Decimal("5"))
    with pytest.raises(McpInputValidationError):
        normalize_int("3.5", field="days")

    assert normalize_percent_level(None) is None
    assert normalize_percent_level("  ") is None
    assert normalize_percent_level("lleno") == 100
    assert normalize_percent_level("3/4") == 75
    assert normalize_percent_level("80%") == 80

    assert route_embedded_maps_url(
        "https://maps.app.goo.gl/abc", "https://maps.app.goo.gl/abc", None
    ) == (None, None, "https://maps.app.goo.gl/abc")
    assert route_embedded_maps_url(None, "https://maps.app.goo.gl/xyz", None) == (
        None,
        None,
        "https://maps.app.goo.gl/xyz",
    )

    assert normalize_brands(None) is None
    assert normalize_brands(" , ") is None
    assert normalize_brands(["Cepsa", "Plenoil", "cepsa"]) == ["moeve", "plenergy"]
    assert normalize_brand_discounts(None) is None
    assert normalize_brand_discounts(" , ") is None
    assert normalize_brand_discounts(["sin_dos_puntos"]) == ["sin_dos_puntos"]

    assert normalize_streaming(None) is None
    assert normalize_streaming(" , ") is None
    with pytest.raises(McpInputValidationError):
        normalize_streaming("plataforma_inexistente")

    assert normalize_telco_networks(None) is None
    assert normalize_telco_networks(" , ") is None
    with pytest.raises(McpInputValidationError):
        normalize_telco_networks("red_inventada")

    assert normalize_profile_mode(None) is None
    assert normalize_profile_mode(" ") is None
    assert normalize_profile_mode("ignore_saved") == "new"
    with pytest.raises(McpInputValidationError):
        normalize_profile_mode("modo_raro")

    assert normalize_territory(None) is None
    assert normalize_territory(" ") is None
    with pytest.raises(McpInputValidationError):
        normalize_territory("marte")

    assert normalize_bono_social(None) is None
    assert normalize_bono_social(" ") is None
    with pytest.raises(McpInputValidationError):
        normalize_bono_social("super_vip")


def test_mcp_compact_full_and_edge_branches() -> None:
    assert dedupe_texts([" a ", "a", "", "b"], limit=1) == ["a"]
    assert compact_json_schema("not_a_dict") == "not_a_dict"  # type: ignore[arg-type]
    weird_schema = {
        "anyOf": [
            {"type": "string", "minLength": 1},
            {"type": "null"},
        ]
    }
    assert "anyOf" in compact_json_schema(weird_schema)
    diff_items_schema = {
        "anyOf": [
            {"type": "array", "items": {"type": "string"}},
            {"type": "array", "items": {"type": "integer"}},
        ]
    }
    assert "anyOf" in compact_json_schema(diff_items_schema)
    assert compact_report_markdown("   \n  ") == "   \n  "

    class _Dummy:
        def __init__(self) -> None:
            self.assumptions = ["a", "a"]
            self.warnings = ["w"]
            self.report = SimpleNamespace(
                comparisons=[1],
                warnings=["rw"],
                best_offer=None,
                model_copy=lambda *, update: self.report,
            )
            self.comparisons = [1, 2]
            self.stops = [1, 2]
            self.stops_required = 1
            self.is_multistop = False
            self.planned_stops = []
            self.top_combinations = [1]
            self.coverage_changes = []
            self.sublimit_changes = []
            self.exclusion_changes = []
            self.branch_trap_alerts = []
            self.sensitivity = []
            self.markdown = "# H\n"
            self.source = "src"
            self.degraded_mode = False
            self.current_toll = "RL1"
            self.best_offer = None
            self.has_toll = False
            self.base_distance_km = Decimal("100")
            self.base_duration_min = Decimal("60")
            self.fuel_type = "G95E5"
            self.best_stop = None
            self.radius_km = Decimal("10")
            self.candidate_count = 0

        def model_copy(self, *, update: dict[str, Any]) -> Any:
            return self

    d = _Dummy()
    assert compact_electricity(d, detail_level="full")[0] is d
    assert compact_gas(d, detail_level="full")[0] is d
    assert compact_fuel_route(d, detail_level="full")[0] is d
    assert compact_nearby_fuel(d, detail_level="full")[0] is d
    assert compact_ev_route(d, detail_level="full")[0] is d
    assert compact_telco(d, detail_level="full")[0] is d
    assert compact_insurance_audit(d, detail_level="full")[0] is d
    assert compact_insurance_renewal(d, detail_level="full")[0] is d
    assert compact_mortgage_bonuses(d, detail_level="full")[0] is d
    assert compact_mortgage_switch(d, detail_level="full")[0] is d
    assert compact_report(d, detail_level="full") is d
    assert "sin ofertas" in summarize_electricity(d)
    assert "sin ofertas" in summarize_gas(d)
    assert "sin paradas" in summarize_fuel_route(d)
    assert "Sin gasolineras" in summarize_nearby_fuel(d)
    assert "0 parada/s DC" in summarize_ev_route(d)


def test_mcp_server_error_and_guidance_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "srv.db"))
    assert _sanitize_maps_place_label(None, fallback="F") == "F"
    assert _sanitize_maps_place_label("x" * 70, fallback="F") == "F"
    assert _sanitize_maps_place_label("Calle Mayor 1", fallback="F") == "F"

    assert simulate_electricity_20td(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert analyze_electricity_csv(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert optimize_fuel_route(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert find_nearby_fuel(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert optimize_ev_route(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert audit_insurance_policies(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert compare_insurance_renewals(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert simulate_gas_tur(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert optimize_telco_bundle(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert generate_executive_report(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert analyze_mortgage_bonuses(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert simulate_mortgage_prepayment(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]
    assert compare_mortgage_switch(detail_level="bad")["status"] == "error"  # type: ignore[arg-type]

    assert (
        optimize_ev_route(maps_url="https://evil.example/dir/a/b")["error"]["code"]
        == "INVALID_MAPS_URL"
    )
    ev_mob = optimize_ev_route(maps_url="https://www.google.com/maps/dir//Aranda+de+Duero")
    assert ev_mob["status"] == "needs_input"
    assert (
        optimize_ev_route(origin="Madrid", destination="Valencia", bateria_kwh=60, offline=True)[
            "status"
        ]
        == "error"
    )
    assert save_user_profile(territorio="marte")["status"] == "error"
    with pytest.raises(Exception, match="Conflicto"):
        save_user_profile(avoid_tolls=True, evitar_peajes=False)
    with pytest.raises(Exception, match="Fecha inválida"):
        simulate_gas_tur(kwh=100, start_date="bad-date")
    with pytest.raises(Exception, match="Canal no válido"):
        generate_cancellation_letter(expiry_date="2027-06-30", delivery_channel="paloma")
    # notice_date > reference_date genera warning
    r_let = generate_cancellation_letter(
        expiry_date="2027-06-30",
        reference_date="2027-01-10",
        notice_date="2027-02-01",
    )
    assert any("posterior" in w for w in r_let["warnings"])

    buf = io.StringIO()
    _stderr_showwarning("aviso_test", UserWarning, "x.py", 1, file=buf)
    assert "aviso_test" in buf.getvalue()


def test_miteco_and_maps_resolver_extra_branches(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    assert _format_cache_age(now - timedelta(seconds=15), now) == "15 s"
    assert _format_cache_age(now - timedelta(minutes=10), now) == "10 min"
    assert _format_cache_age(now - timedelta(hours=3), now) == "3 h"
    assert _format_cache_age(now - timedelta(days=2, hours=5), now) == "2 d 5 h"
    assert _parse_mirror_fetched_at({"fetched_at_utc": "bad"}, now) == now
    err_os = OSError(99, "addr not available")
    assert isinstance(_is_ipv4_bind_unavailable(err_os), bool)

    # Mirror con JSON corrupto y bucle > 5 redirecciones
    db = LocalDatabase(tmp_path / "m_extra.db")
    bad_gz = gzip.compress(b"not json at all")
    c_bad_json = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(503, request=r))
        ),
        mirror_http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=bad_gz, request=r))
        ),
        retry_delay_seconds=0.0,
    )
    assert c_bad_json.fetch_stations(now_utc=now).source == "unavailable"

    c_loop = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(503, request=r))
        ),
        mirror_http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    302,
                    headers={"Location": "https://github.com/loop"},
                    request=r,
                )
            )
        ),
        retry_delay_seconds=0.0,
    )
    assert c_loop.fetch_stations(now_utc=now).source == "unavailable"

    # Corrupt mirror cache key se descarta limpiamente
    db.save_miteco_cache("{}", fetched_at=now, cache_key=MITECO_MIRROR_CACHE_KEY)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE cache_miteco SET payload_json = ? WHERE cache_key = ?",
            (b"Z1corrupt_bytes", MITECO_MIRROR_CACHE_KEY),
        )
    assert db.get_cached_miteco(now_utc=now, cache_key=MITECO_MIRROR_CACHE_KEY) is None

    # maps_resolver: consent sin continue, HEAD 405 -> GET fallback, 200 sin redirect, HTTPError
    consent_no_cont = "https://consent.google.com/m?hl=es"
    assert resolve_short_maps_url(consent_no_cont) == consent_no_cont

    def _head405_get302(req: httpx.Request) -> httpx.Response:
        if req.method == "HEAD":
            return httpx.Response(405, request=req)
        return httpx.Response(
            302,
            headers={"Location": "https://www.google.com/maps/dir/Madrid/Valencia"},
            request=req,
        )

    with httpx.Client(transport=httpx.MockTransport(_head405_get302)) as hc:
        out_url = resolve_short_maps_url("https://maps.app.goo.gl/test405", http_client=hc)
    assert out_url == "https://www.google.com/maps/dir/Madrid/Valencia"

    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, request=r))
        ) as hc2,
        pytest.raises(MapUrlParseError, match="redirección"),
    ):
        resolve_short_maps_url("https://maps.app.goo.gl/noredir", http_client=hc2)

    def _boom(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with (
        httpx.Client(transport=httpx.MockTransport(_boom)) as hc3,
        pytest.raises(MapUrlParseError, match="expandir"),
    ):
        resolve_short_maps_url("https://maps.app.goo.gl/boom", http_client=hc3)


def test_db_helpers_and_cli_validation_error_branches(tmp_path: Path) -> None:
    assert _compact_json_str("{bad json") == "{bad json"
    assert _decompress_cache_payload(b"Z1invalid_zlib") is None
    assert _decompress_cache_payload(b"\xff\xfe\xfd") is None
    assert _decompress_cache_payload("plain") == "plain"

    # Read-only write raises PermissionError cleanly (skip if running as root).
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        ro_path = tmp_path / "ro_write.db"
        LocalDatabase(ro_path)
        orig = stat.S_IMODE(ro_path.stat().st_mode)
        os.chmod(ro_path, 0o444)
        try:
            ro_db = LocalDatabase(ro_path)
            with pytest.raises(PermissionError):
                ro_db.save_geocode_cache("x", GeoPoint(lat=40.0, lon=-3.0, label="X"))
            assert ro_db.read_only is True
        finally:
            os.chmod(ro_path, orig)

    runner = CliRunner()
    assert runner.invoke(app, ["ruta", "--sin-peajes", "--con-peajes", "--json"]).exit_code == 2
    assert runner.invoke(app, ["ruta", "--json", "--tui"]).exit_code == 2
    assert runner.invoke(app, ["ruta", "--demo", "--autonomia", "0", "--json"]).exit_code == 2
    assert (
        runner.invoke(app, ["ruta", "--demo", "--deposito-litros", "300", "--json"]).exit_code == 2
    )
    assert (
        runner.invoke(app, ["ruta", "--demo", "--combustible-inicial-pct", "0", "--json"]).exit_code
        == 2
    )
    assert runner.invoke(app, ["ruta", "--demo", "--valor-tiempo", "-1", "--json"]).exit_code == 2
    assert (
        runner.invoke(app, ["ruta", "cerca", "--demo", "--radio-km", "0", "--json"]).exit_code == 2
    )
    assert runner.invoke(app, ["ruta", "cerca", "--demo", "--top", "0", "--json"]).exit_code == 2
    assert runner.invoke(app, ["ayuda", "comando_inexistente", "--json"]).exit_code == 2
    assert runner.invoke(app, ["ruta", "--demo", "--sin-espejo", "--json"]).exit_code == 0
    assert runner.invoke(app, ["ruta", "cerca", "--demo", "--sin-espejo", "--json"]).exit_code == 0


def test_entrypoint_main_fast_paths_and_delegation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import peseta_cli

    monkeypatch.setattr(sys, "argv", ["peseta", "--version"])
    peseta_cli.main()
    assert capsys.readouterr().out.strip() == f"peseta {peseta_cli.__version__}"

    monkeypatch.setattr(sys, "argv", ["peseta", "--help"])
    peseta_cli.main()
    assert "peseta" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["peseta", "--help", "--no-color"])
    peseta_cli.main()
    help_out = capsys.readouterr().out
    assert "Usage: peseta" in help_out and "Comandos" in help_out

    called: list[str] = []
    import peseta_cli.cli as cli_mod

    monkeypatch.setattr(cli_mod, "app", lambda: called.append("app"))
    monkeypatch.setattr(sys, "argv", ["peseta", "luz", "--demo"])
    peseta_cli.main()
    assert called == ["app"]


def test_mcp_stdio_prompts_and_cancellation_adapter_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from peseta_cli.mcp import server as mcp_srv

    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_extra.db"))

    # 1. Prompts con todos los parámetros opcionales.
    srv = mcp_srv.create_mcp_server()
    p_ruta = asyncio.run(
        srv.render_prompt(
            "planificar_ruta",
            {
                "origen": "Madrid",
                "destino": "Valencia",
                "maps_url": "https://maps.google.com/?q=40.4,-3.7",
                "tipo": "ev",
            },
        )
    )
    assert "optimize_ev_route" in str(p_ruta)
    assert "maps_url=" in str(p_ruta)

    p_telco = asyncio.run(
        srv.render_prompt(
            "optimizar_telco",
            {"fibra_mbps": "600", "lineas": "2x30", "streaming": "netflix"},
        )
    )
    assert "min_fiber_mbps=600" in str(p_telco)
    assert "mobile_lines='2x30'" in str(p_telco)
    assert "streaming='netflix'" in str(p_telco)

    # 2. Adapter error envelopes con allowed_values en generate_cancellation_letter.
    res_tipo = asyncio.run(
        srv.call_tool(
            "generate_cancellation_letter",
            {"expiry_date": "2027-06-30", "document_type": "inventado"},
        )
    )
    payload_tipo = json.loads(res_tipo.content[0].text)
    assert payload_tipo["status"] == "error"
    assert payload_tipo["error"]["code"] == "INVALID_INPUT"
    assert "baja" in payload_tipo["error"]["allowed_values"]

    res_canal = asyncio.run(
        srv.call_tool(
            "generate_cancellation_letter",
            {"expiry_date": "2027-06-30", "delivery_channel": "paloma"},
        )
    )
    payload_canal = json.loads(res_canal.content[0].text)
    assert payload_canal["status"] == "error"
    assert payload_canal["error"]["code"] == "INVALID_INPUT"
    assert "burofax" in payload_canal["error"]["allowed_values"]

    # 3. run_mcp_stdio_server: captura EOFError / KeyboardInterrupt y warning -> stderr.
    class _FakeServer:
        def __init__(self, exc: BaseException | None = None) -> None:
            self._exc = exc

        def run(self, *, transport: str, show_banner: bool) -> None:
            assert transport == "stdio"
            assert show_banner is False
            warnings.warn("aviso_stdio_cerr", UserWarning, stacklevel=1)
            if self._exc is not None:
                raise self._exc

    for exc in (None, EOFError(), KeyboardInterrupt()):
        monkeypatch.setattr(mcp_srv, "create_mcp_server", lambda _e=exc: _FakeServer(_e))
        mcp_srv.run_mcp_stdio_server()
    captured = capsys.readouterr()
    assert "aviso_stdio_cerr" in captured.err
    assert captured.out == ""


def test_ai_providers_and_langfuse_tracer_edge_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import BaseModel

    from peseta_cli.ai.observability import LangfuseEvalTracer
    from peseta_cli.ai.providers import (
        HttpStructuredLlmClient,
        LlmProviderError,
        _normalize_eu_decimal_strings,
        _resolve_timeout_seconds,
        _unwrap_overgrounded_strings,
        resolve_llm_client,
    )

    assert _normalize_eu_decimal_strings([{"value": "1.234,56"}, {"other": "1,2"}]) == [
        {"value": "1234.56"},
        {"other": "1,2"},
    ]

    class _Mini(BaseModel):
        label: str
        amount: Decimal

    with pytest.raises(Exception) as exc_info:
        _Mini.model_validate({"label": {"value": "ok"}, "amount": "1.0"})
    data_mut: dict[str, Any] = {"label": {"value": "ok"}, "amount": "1.0"}
    _unwrap_overgrounded_strings(data_mut, exc_info.value)  # type: ignore[arg-type]
    assert data_mut["label"] == "ok"

    # Error sin loc / no indexable se ignora limpiamente.
    bad_empty = SimpleNamespace(
        errors=lambda: [
            {"type": "string_type", "loc": ()},
            {"type": "string_type", "loc": ("missing", "nested")},
            {"type": "value_error", "loc": ("label",)},
        ]
    )
    _unwrap_overgrounded_strings({"label": "x"}, bad_empty)  # type: ignore[arg-type]

    monkeypatch.setenv("PESETA_AI_TIMEOUT_SECONDS", "15")
    assert _resolve_timeout_seconds() == 15.0
    monkeypatch.setenv("PESETA_AI_TIMEOUT_SECONDS", "bad")
    assert _resolve_timeout_seconds() == 60.0
    monkeypatch.setenv("PESETA_AI_TIMEOUT_SECONDS", "-2")
    assert _resolve_timeout_seconds() == 60.0
    monkeypatch.delenv("PESETA_AI_TIMEOUT_SECONDS", raising=False)

    # _post_json: lista JSON no dict, ConnectError y JSON inválido.
    c_list = HttpStructuredLlmClient(
        provider="ollama",
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[1, 2], request=r))
        ),
    )
    with pytest.raises(LlmProviderError, match="objeto JSON"):
        c_list._post_json("http://localhost:11434/api/chat", headers={}, payload={})

    def _conn_err(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin red")

    c_err = HttpStructuredLlmClient(
        provider="ollama",
        http_client=httpx.Client(transport=httpx.MockTransport(_conn_err)),
    )
    with pytest.raises(LlmProviderError, match="red/HTTP"):
        c_err._post_json("http://localhost:11434/api/chat", headers={}, payload={})

    c_bad_json = HttpStructuredLlmClient(
        provider="ollama",
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text="{broken", request=r))
        ),
    )
    with pytest.raises(LlmProviderError, match="JSON inválida"):
        c_bad_json._post_json("http://localhost:11434/api/chat", headers={}, payload={})

    # extract_structured: KeyError en respuesta y fallo de validación tras unwrap.
    c_missing_key = HttpStructuredLlmClient(
        provider="ollama",
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}, request=r))
        ),
    )
    with pytest.raises(LlmProviderError, match="Estructura inesperada"):
        c_missing_key.extract_structured(system_prompt="s", user_prompt="u", response_model=_Mini)

    c_bad_schema = HttpStructuredLlmClient(
        provider="ollama",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    json={"message": {"content": '{"label": 123, "amount": "nope"}'}},
                    request=r,
                )
            )
        ),
    )
    with pytest.raises(LlmProviderError, match="no cumple el esquema"):
        c_bad_schema.extract_structured(system_prompt="s", user_prompt="u", response_model=_Mini)

    # resolve_llm_client via OLLAMA_HOST.
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OLLAMA_HOST", "http://localhost:11434")
    ollama_client = resolve_llm_client()
    assert ollama_client.provider_name.startswith("ollama:")
    assert ollama_client.is_local is True

    # LangfuseEvalTracer con módulo falso inyectado.
    captured_kwargs: dict[str, Any] = {}

    class _FakeLangfuse:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

    fake_mod = SimpleNamespace(Langfuse=_FakeLangfuse)
    monkeypatch.setitem(sys.modules, "langfuse", fake_mod)
    LangfuseEvalTracer(
        public_key="pk-test",
        secret_key="sk-test",
        host="https://cloud.langfuse.com",
    )
    assert captured_kwargs == {
        "public_key": "pk-test",
        "secret_key": "sk-test",
        "host": "https://cloud.langfuse.com",
    }


def test_miteco_fetch_corridor_cache_and_offline_branches(tmp_path: Path) -> None:
    from peseta_cli.clients.miteco import MitecoClient, provinces_for_polyline

    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    sample_payload = {
        "Fecha": "24/12/2026 11:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "101",
                "Rótulo": "DEMO OIL",
                "Municipio": "Madrid",
                "Provincia": "MADRID",
                "Latitud": "40,4168",
                "Longitud (WGS84)": "-3,7038",
                "Precio Gasolina 95 E5": "1,499",
            }
        ],
    }
    raw_json = json.dumps(sample_payload)
    poly = [(40.4168, -3.7038), (40.45, -3.65)]
    prov_ids = provinces_for_polyline(poly)
    assert prov_ids

    # 1. Caché nacional fresca.
    db_nat = LocalDatabase(tmp_path / "m_nat.db")
    db_nat.save_miteco_cache(raw_json, fetched_at=now)
    c_nat = MitecoClient(db=db_nat)
    res_nat = c_nat.fetch_stations_for_corridor(poly, "G95E5", now_utc=now)
    assert res_nat.source == "sqlite_cache:miteco"
    assert len(res_nat.stations) == 1

    # 2. Mirror fresco.
    db_mir = LocalDatabase(tmp_path / "m_mir.db")
    db_mir.save_miteco_cache(raw_json, fetched_at=now, cache_key=MITECO_MIRROR_CACHE_KEY)
    c_mir = MitecoClient(db=db_mir)
    res_mir = c_mir.fetch_stations_for_corridor(poly, "G95E5", now_utc=now)
    assert len(res_mir.stations) == 1

    # 3. URL personalizada != MITECO_STATIONS_URLS cae a fetch_stations.
    db_custom = LocalDatabase(tmp_path / "m_custom.db")
    db_custom.save_miteco_cache(raw_json, fetched_at=now - timedelta(hours=5))
    c_custom = MitecoClient(db=db_custom, urls=("https://example.test/miteco",))
    res_custom = c_custom.fetch_stations_for_corridor(poly, "G95E5", offline=True, now_utc=now)
    assert len(res_custom.stations) == 1

    # 4. Polilínea vacía cae a fetch_stations.
    res_empty = c_custom.fetch_stations_for_corridor([], "G95E5", offline=True, now_utc=now)
    assert len(res_empty.stations) == 1

    # 5. Offline con caché provincial caducada.
    db_prov = LocalDatabase(tmp_path / "m_prov.db")
    prov_payload = {
        "Fecha": "23/12/2026 10:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "202",
                "Rótulo": "PROV STALE",
                "Municipio": "Madrid",
                "Provincia": "MADRID",
                "Latitud": "40,4168",
                "Longitud (WGS84)": "-3,7038",
                "PrecioProducto": "1,459",
            }
        ],
    }
    stale_dt = now - timedelta(hours=5)
    for pid in prov_ids:
        db_prov.save_miteco_cache(
            json.dumps(prov_payload),
            fetched_at=stale_dt,
            cache_key=f"prov:{pid}:prod:1",
        )
    c_prov = MitecoClient(db=db_prov)
    res_prov = c_prov.fetch_stations_for_corridor(poly, "G95E5", offline=True, now_utc=now)
    assert res_prov.source == "sqlite_stale_cache:miteco_provincial"
    assert res_prov.degraded_mode is True
    assert any("offline" in w.lower() for w in res_prov.warnings)

    # 6. Offline sin caché provincial caducada cae a fetch_stations(offline=True).
    db_miss = LocalDatabase(tmp_path / "m_miss.db")
    c_miss = MitecoClient(db=db_miss, allow_mirror=False)
    res_miss = c_miss.fetch_stations_for_corridor(poly, "G95E5", offline=True, now_utc=now)
    assert res_miss.source == "unavailable"


def test_fuel_ors_degraded_and_verify_nearby_detours(tmp_path: Path) -> None:
    from peseta_cli.clients.miteco import MitecoFetchResult
    from peseta_cli.services.fuel import (
        _ResolvedEndpoint,
        _run_ors_miteco_fallback,
        _verify_nearby_with_valhalla,
    )
    from peseta_core.fuel import FuelRouteRequest, StationCandidate

    db = LocalDatabase(tmp_path / "fuel_cov.db")

    # ORS mock devolviendo ruta válida + MITECO vacío -> modo degradado (ida y vuelta).
    def _ors_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/geojson"):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {"summary": {"distance": 120000, "duration": 4200}},
                            "geometry": {"coordinates": [[-3.7038, 40.4168], [-4.5339, 42.0096]]},
                        }
                    ]
                },
                request=req,
            )
        return httpx.Response(404, request=req)

    class _EmptyMiteco:
        def fetch_stations_for_corridor(self, *_args: Any, **_kwargs: Any) -> MitecoFetchResult:
            return MitecoFetchResult(
                stations=[],
                source="unavailable",
                degraded_mode=True,
                data_freshness=None,
                warnings=["MITECO caído"],
            )

    for rt in (False, True):
        req_model = FuelRouteRequest(
            origin="Madrid",
            destination="Palencia",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            round_trip=rt,
        )
        with httpx.Client(transport=httpx.MockTransport(_ors_handler)) as ors_hc:
            res, cands = _run_ors_miteco_fallback(
                request=req_model,
                ors_api_key="test-key",
                db=db,
                miteco_client=_EmptyMiteco(),  # type: ignore[arg-type]
                ors_http_client=ors_hc,
                expand_http_client=None,
                initial_warnings=[],
                resolved_origin_ep=_ResolvedEndpoint(query="", coords=(40.4168, -3.7038)),
                resolved_dest_ep=_ResolvedEndpoint(query="", coords=(42.0096, -4.5339)),
            )
        assert res.degraded_mode is True
        assert res.source == "fallback:ors+miteco_unavailable"
        assert cands == []
        assert res.base_distance_km == (Decimal("240.00") if rt else Decimal("120.00"))

    # _verify_nearby_with_valhalla: cache hit, live save, 500 skip, 429 warning+break.
    loc = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    base_url = "https://valhalla.test"
    c1 = StationCandidate(
        station_id="s1",
        rotulo="CACHE",
        municipality="Madrid",
        province="MADRID",
        lat=40.42,
        lon=-3.70,
        price_eur_l=Decimal("1.40"),
        route_progress=0.0,
        distance_from_origin_km=Decimal("1.0"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("2.0"),
    )
    c2 = c1.model_copy(
        update={"station_id": "s2", "rotulo": "LIVE", "price_eur_l": Decimal("1.41")}
    )
    c3 = c1.model_copy(
        update={"station_id": "s3", "rotulo": "ERR500", "price_eur_l": Decimal("1.42")}
    )
    c4 = c1.model_copy(
        update={"station_id": "s4", "rotulo": "R429", "price_eur_l": Decimal("1.43")}
    )

    db.save_route_cache(
        f"nearby_detour:2w:{base_url}:{loc.lat:.5f},{loc.lon:.5f}|s1",
        Decimal("2.5"),
        Decimal("5.0"),
        [],
    )

    # Polyline6 válida para 2 puntos próximos (0,0 -> 0.01,0.01 ≈ "??_ibE_ibE").
    call_idx = {"n": 0}

    def _val_handler(req: httpx.Request) -> httpx.Response:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "trip": {
                        "summary": {"length": 3.4, "time": 420},
                        "legs": [{"shape": "??_ibE_ibE", "summary": {}}],
                    }
                },
                request=req,
            )
        if call_idx["n"] == 2:
            return httpx.Response(500, request=req)
        return httpx.Response(429, request=req)

    with httpx.Client(transport=httpx.MockTransport(_val_handler)) as val_hc:
        merged, verified_n, warns = _verify_nearby_with_valhalla(
            location=loc,
            candidates=[c1, c2, c3, c4],
            one_way_detour=False,
            liters=Decimal("40"),
            consumption=Decimal("6.5"),
            time_value_eur_h=Decimal("0"),
            safe_valhalla_url=base_url,
            is_public_fossgis=False,
            db=db,
            valhalla_http_client=val_hc,
            max_calls=5,
        )
    assert verified_n == 2
    assert any(c.station_id == "s1" and c.extra_km == Decimal("2.5") for c in merged)
    assert any(c.station_id == "s2" and c.extra_km == Decimal("3.40") for c in merged)
    assert any("429" in w for w in warns)


def test_db_readonly_init_lock_retry_and_corrupt_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Retry transitorio por "database is locked" en _init_schema.
    attempts = {"n": 0}
    orig_once = LocalDatabase._init_schema_once

    def _flaky_once(self: LocalDatabase) -> None:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        orig_once(self)

    monkeypatch.setattr(LocalDatabase, "_init_schema_once", _flaky_once)
    lock_db = LocalDatabase(tmp_path / "lock_retry.db")
    assert attempts["n"] == 2
    monkeypatch.setattr(LocalDatabase, "_init_schema_once", orig_once)

    # 2. DB sin migrar (user_version=0) de solo lectura -> marca read_only sin lanzar.
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        ro_old = tmp_path / "ro_v0.db"
        with sqlite3.connect(ro_old) as conn:
            conn.execute("CREATE TABLE dummy (id INTEGER PRIMARY KEY)")
            conn.execute("PRAGMA user_version = 0")
        orig_mode = stat.S_IMODE(ro_old.stat().st_mode)
        os.chmod(ro_old, 0o444)
        try:
            ro_db = LocalDatabase(ro_old)
            assert ro_db.read_only is True
            assert ro_db.recovery_warnings
        finally:
            os.chmod(ro_old, orig_mode)

    # 3. Corrupción JSON en listas/dicts de user_profile cae a []/{}.
    with sqlite3.connect(lock_db.db_path) as conn:
        conn.execute(
            """
            INSERT INTO user_profile (id, marcas_excluidas, descuentos_marca, updated_at)
            VALUES (1, '{bad-list', '{bad-dict', '2026-12-24T10:00:00+00:00')
            """
        )
    snap = lock_db.upsert_user_profile({"territorio": "peninsula"})
    assert snap.profile.territorio == "peninsula"

    # 4. Blob corrupto en get_stale_cached_miteco y fecha inválida en get_stale_ev_chargers_cache.
    with sqlite3.connect(lock_db.db_path) as conn:
        conn.execute(
            "INSERT INTO cache_miteco (cache_key, fetched_at, payload_json) VALUES (?, ?, ?)",
            ("corrupt_stale", "2026-12-24T10:00:00+00:00", b"Z1not_valid_zlib"),
        )
        conn.execute(
            """
            INSERT INTO cache_ev_chargers (cache_key, source, fetched_at, payload_json)
            VALUES (?, ?, ?, ?)
            """,
            ("bad_date_ev", "reve", "no-es-iso", "[]"),
        )
    assert lock_db.get_stale_cached_miteco(cache_key="corrupt_stale") is None
    assert lock_db.get_stale_ev_chargers_cache("bad_date_ev") is None


def test_insurance_path_validation_and_cli_extra_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from peseta_cli.cli import _print_fuel_summary, _resolve_gas_entrada
    from peseta_cli.services.fuel import FuelOptimizationBundle
    from peseta_cli.services.insurance import (
        InsuranceError,
        validate_safe_input_path,
        validate_safe_output_path,
    )
    from peseta_core.fuel import FuelRouteOptimizationResult

    # validate_safe_input_path: vacío/NUL, .., extensión, symlink, /etc, inexistente, tamaño máx.
    with pytest.raises(InsuranceError):
        validate_safe_input_path(Path("   "))
    with pytest.raises(InsuranceError):
        validate_safe_input_path(Path("a\x00b.json"))
    with pytest.raises(InsuranceError):
        validate_safe_input_path(Path("../escape.json"))
    with pytest.raises(InsuranceError):
        validate_safe_input_path(tmp_path / "file.exe")
    real_j = tmp_path / "real.json"
    real_j.write_text("{}", encoding="utf-8")
    link_j = tmp_path / "link.json"
    link_j.symlink_to(real_j)
    with pytest.raises(InsuranceError, match="symlink"):
        validate_safe_input_path(link_j)
    with pytest.raises(InsuranceError, match="sistema"):
        validate_safe_input_path(Path("/etc/peseta_nonexistent.json"))
    with pytest.raises(InsuranceError, match="No se encontró"):
        validate_safe_input_path(tmp_path / "missing.json")
    big_j = tmp_path / "big.json"
    big_j.write_text("x" * 64, encoding="utf-8")
    with pytest.raises(InsuranceError, match="grande"):
        validate_safe_input_path(big_j, max_json_bytes=16)

    # validate_safe_output_path: symlink de directorio relativo fuera de cwd.
    outside = tmp_path / "outside"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "ext").symlink_to(outside)
    monkeypatch.chdir(work)
    with pytest.raises(InsuranceError, match="fuera del directorio"):
        validate_safe_output_path(Path("ext/report.md"))

    # _resolve_gas_entrada: sin extensión detectando %PDF y URL.
    pdf_no_ext = tmp_path / "factura_sin_ext"
    pdf_no_ext.write_bytes(b"%PDF-1.7\nbody")
    qr_url, pdf_path = _resolve_gas_entrada(str(pdf_no_ext))
    assert qr_url is None and pdf_path == pdf_no_ext

    txt_url_no_ext = tmp_path / "qr_sin_ext"
    txt_url_no_ext.write_text("https://comparador.cnmc.gob.es/gas?c=1", encoding="utf-8")
    qr_url2, pdf_path2 = _resolve_gas_entrada(str(txt_url_no_ext))
    assert qr_url2 == str(txt_url_no_ext) and pdf_path2 is None

    # _print_fuel_summary con peajes detectados.
    res_toll = FuelRouteOptimizationResult(
        origin=GeoPoint(lat=40.4, lon=-3.7, label="Madrid"),
        destination=GeoPoint(lat=41.6, lon=-4.7, label="Valladolid"),
        fuel_type="G95E5",
        base_distance_km=Decimal("200.00"),
        base_duration_min=Decimal("120.0"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        candidate_count=0,
        source="demo",
        has_toll=True,
        toll_km=Decimal("45.2"),
        toll_roads=["AP-6"],
    )
    _print_fuel_summary(
        FuelOptimizationBundle(
            result=res_toll,
            scenario_label="Prueba peajes",
            all_candidates=[],
        )
    )
    out_toll = capsys.readouterr().out
    assert "45.2 km" in out_toll and "AP-6" in out_toll

    # hipoteca amortizar / cambiar: errores MortgageError y conflicto --tui --json.
    runner = CliRunner()
    assert runner.invoke(app, ["hipoteca", "amortizar", "--json"]).exit_code == 2
    assert (
        runner.invoke(
            app,
            [
                "hipoteca",
                "amortizar",
                "--capital",
                "-10",
                "--tin",
                "3",
                "--plazo-meses",
                "120",
                "--importe",
                "5000",
                "--json",
            ],
        ).exit_code
        == 2
    )
    assert runner.invoke(app, ["hipoteca", "cambiar", "--tui", "--json"]).exit_code == 2
    assert runner.invoke(app, ["hipoteca", "cambiar", "--json"]).exit_code == 2
    assert (
        runner.invoke(
            app, ["hipoteca", "cambiar", "--modalidad-actual", "rara", "--json"]
        ).exit_code
        == 2
    )
    assert (
        runner.invoke(app, ["hipoteca", "cambiar", "--nueva-modalidad", "rara", "--json"]).exit_code
        == 2
    )
