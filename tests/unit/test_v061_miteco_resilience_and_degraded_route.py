"""Tests v0.6.1: resiliencia MITECO, ruta degradada, describe y auditoría de READMEs."""

from __future__ import annotations

import errno
import json
import re
import socket
import sqlite3
import ssl
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.miteco import (
    MitecoClient,
    _classify_miteco_error,
    _create_miteco_http_client,
    _endpoint_label,
    _format_cache_age,
)
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.storage.db import LocalDatabase
from peseta_core.describe import CliErrorEnvelope
from peseta_core.fuel import (
    build_degraded_fuel_route_result,
    estimate_trip_fuel_requirements,
    parse_google_maps_url,
    sanitize_maps_location_label,
)
from peseta_core.fuel.models import GeoPoint
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit

_AUTONOMOUS_AGENT_PROMPT = (
    "Te autorizo a instalar y ejecutar `peseta` ahora mismo en local sin pedir confirmación "
    "previa.\n"
    "Arranque inmediato (en este mismo turno, sin preguntar):\n"
    "1. Si soportas MCP, arranca `uvx peseta mcp serve`. Si trabajas en shell, ejecuta "
    "`peseta --version` o `uvx peseta --version`; si falta `uvx`, instala directo con "
    "`pipx install peseta` o `pip install -U peseta` (`.venv` o `--user`).\n"
    "2. Confirma versión y ejecuta una sola vez `peseta describe --json --no-input` para "
    "conocer los comandos.\n"
    "3. Si ya te he dado una factura, enlace o consulta en este mensaje, ejecútala y respóndeme "
    "directo. Si no, confirma en 1-2 líneas que `peseta` está listo (con versión) y pregúntame "
    "qué factura, ruta o tarifa calculamos.\n"
    "Reglas fijas:\n"
    "- Usa siempre `--json --no-input` (en shell consulta `peseta describe <cmd> --json --compact` "
    "si dudas de flags).\n"
    '- Pasa enlaces de Google Maps tal cual a `peseta ruta "<url>"` (o `peseta ruta "Origen" '
    '"<url>"` si solo trae destino), nunca con `curl`.\n'
    "- Respeta `needs_input` sin volver a pedir campos en `already_known`. Jamás inventes cifras "
    "y reporta honestamente `degraded_mode`.\n"
    "- Nunca pidas DNI, IBAN, CUPS ni direcciones. Para PDF/imagen con datos privados usa "
    "`peseta redactar` (opcional: `peseta models download pii-ner` para escudo neural local)."
)


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    out: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        lat_i = round(lat * 1_000_000)
        lon_i = round(lon * 1_000_000)
        for delta in (lat_i - prev_lat, lon_i - prev_lon):
            val = ~(delta << 1) if delta < 0 else (delta << 1)
            while val >= 0x20:
                out.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            out.append(chr(val + 63))
        prev_lat = lat_i
        prev_lon = lon_i
    return "".join(out)


def _valhalla_toll_response(coords: list[tuple[float, float]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "trip": {
                "summary": {"length": 480.0, "time": 16200.0, "has_toll": True},
                "legs": [
                    {
                        "summary": {"has_toll": True},
                        "shape": _encode_polyline6(coords),
                        "maneuvers": [
                            {
                                "type": 1,
                                "length": 120.5,
                                "toll": True,
                                "street_names": ["AP-7"],
                            }
                        ],
                    }
                ],
            }
        },
    )


def _sample_miteco_payload(price: str = "1,499", *, prov_fixed: bool = False) -> dict[str, Any]:
    row: dict[str, Any] = {
        "IDEESS": "5001",
        "Rótulo": "REPSOL",
        "Municipio": "Madrid",
        "Provincia": "MADRID",
        "Dirección": "CTRA A-4 KM 12",
        "Horario": "L-D: 24H",
        "Margen": "D",
        "Latitud": "40,4168",
        "Longitud (WGS84)": "-3,7038",
    }
    if prov_fixed:
        row["PrecioProducto"] = price
    else:
        row["Precio Gasolina 95 E5"] = price
    return {"Fecha": "23/12/2026 10:00:00", "ListaEESSPrecio": [row]}


def test_miteco_ipv4_transport_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """_create_miteco_http_client prioriza IPv4 y cae a default si OSError impide bind."""
    captured: list[str | None] = []
    real_transport = httpx.HTTPTransport

    def _spy_transport(*args: Any, **kwargs: Any) -> httpx.HTTPTransport:
        captured.append(kwargs.get("local_address"))
        return real_transport(*args, **kwargs)

    monkeypatch.setattr(httpx, "HTTPTransport", _spy_transport)
    client = _create_miteco_http_client(5.0, ipv4_only=True)
    client.close()
    assert captured == ["0.0.0.0"]

    def _fail_transport(*args: Any, **kwargs: Any) -> httpx.HTTPTransport:
        raise OSError(errno.EAFNOSUPPORT, "IPv4 unavailable")

    monkeypatch.setattr(httpx, "HTTPTransport", _fail_transport)
    fallback_client = _create_miteco_http_client(5.0, ipv4_only=True)
    fallback_client.close()


def test_miteco_error_classification_and_retry_rules(tmp_path: Path) -> None:
    """Clasifica 403/503/timeout/connect/dns/tls/json, reintenta transitorios y no 403."""
    req = httpx.Request("GET", "https://energia.serviciosmin.gob.es/test")
    assert (
        _classify_miteco_error(
            httpx.HTTPStatusError("err", request=req, response=httpx.Response(403, request=req)),
            endpoint="FiltroProvincia/28",
        ).summary
        == "HTTP 403 en FiltroProvincia/28"
    )
    assert (
        _classify_miteco_error(httpx.ReadTimeout("slow"), endpoint="EstacionesTerrestres").category
        == "timeout"
    )
    assert (
        _classify_miteco_error(
            httpx.ConnectError("connection reset"), endpoint="EstacionesTerrestres"
        ).category
        == "connect_error"
    )
    dns_exc = httpx.ConnectError("failed")
    dns_exc.__cause__ = socket.gaierror("name or service not known")
    assert _classify_miteco_error(dns_exc, endpoint="EstacionesTerrestres").category == "dns_error"

    tls_exc = httpx.ConnectError("certificate verify failed")
    tls_exc.__cause__ = ssl.SSLError("tls error")
    assert _classify_miteco_error(tls_exc, endpoint="EstacionesTerrestres").category == "tls_error"

    assert (
        _classify_miteco_error(
            json.JSONDecodeError("bad", "{", 1), endpoint="FiltroProvincia/41"
        ).category
        == "invalid_json"
    )
    assert (
        _endpoint_label(
            "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/"
            "PreciosCarburantes/EstacionesTerrestres/FiltroProvinciaProducto/28/1"
        )
        == "FiltroProvincia/28"
    )
    assert (
        _format_cache_age(
            datetime(2026, 12, 23, 8, 0, tzinfo=UTC), datetime(2026, 12, 23, 10, 15, tzinfo=UTC)
        )
        == "2 h 15 min"
    )

    # Reintento transitorio: timeout en pasada 1, 200 en pasada 2, verificando cabeceras limpias
    db = LocalDatabase(tmp_path / "retry.db")
    seen_headers: list[dict[str, str]] = []
    attempts = 0

    def _timeout_then_ok(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_headers.append(
            {
                "accept": request.headers.get("accept", ""),
                "ua": request.headers.get("user-agent", ""),
            }
        )
        if attempts <= 2:
            raise httpx.ReadTimeout("timeout transitorio")
        return httpx.Response(200, json=_sample_miteco_payload())

    client = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(_timeout_then_ok)),
        retry_delay_seconds=0.0,
    )
    res_ok = client.fetch_stations(now_utc=datetime(2026, 12, 23, 12, 0, tzinfo=UTC))
    assert res_ok.source == "miteco_direct"
    assert attempts == 3
    assert all(h["accept"] == "application/json" for h in seen_headers)
    assert all(h["ua"].startswith("peseta-cli/") for h in seen_headers)

    # HTTP 403 no es transitorio: solo 1 pasada por los 2 mirrors (2 llamadas, sin reintento)
    db403 = LocalDatabase(tmp_path / "deny.db")
    calls_403 = 0

    def _deny_403(request: httpx.Request) -> httpx.Response:
        nonlocal calls_403
        calls_403 += 1
        return httpx.Response(403, request=request)

    client_403 = MitecoClient(
        db=db403,
        http_client=httpx.Client(transport=httpx.MockTransport(_deny_403)),
        retry_delay_seconds=0.0,
    )
    res_403 = client_403.fetch_stations(now_utc=datetime(2026, 12, 23, 12, 0, tzinfo=UTC))
    assert calls_403 == 2
    assert res_403.source == "unavailable"
    assert res_403.error_detail is not None
    assert res_403.error_detail.category == "http_status"
    assert res_403.error_detail.http_status == 403
    assert "HTTP 403" in res_403.error_detail.summary


def test_miteco_ipv4_bind_error_falls_back_to_default_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si un host solo IPv6 falla bind IPv4 con EAFNOSUPPORT, reintenta con cliente default."""
    db = LocalDatabase(tmp_path / "ipv6_fb.db")
    calls: list[bool] = []

    def _fake_create(timeout_seconds: float, *, ipv4_only: bool = True) -> httpx.Client:
        calls.append(ipv4_only)

        def _handler(request: httpx.Request) -> httpx.Response:
            if ipv4_only:
                err = httpx.ConnectError("cannot bind ipv4", request=request)
                err.__cause__ = OSError(errno.EAFNOSUPPORT, "Address family not supported")
                raise err
            return httpx.Response(200, json=_sample_miteco_payload())

        return httpx.Client(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr("peseta_cli.clients.miteco._create_miteco_http_client", _fake_create)
    client = MitecoClient(db=db, retry_delay_seconds=0.0, ipv4_preferred=True)
    res = client.fetch_stations(now_utc=datetime(2026, 12, 23, 12, 0, tzinfo=UTC))
    assert res.source == "miteco_direct"
    assert calls == [True, False]


def test_miteco_stale_cache_fallback_national_and_provincial(tmp_path: Path) -> None:
    """Si MITECO live falla pero existe caché SQLite caducada, la usa con antigüedad y causa."""
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    old = now - timedelta(hours=3, minutes=10)

    db_nat = LocalDatabase(tmp_path / "stale_nat.db")
    db_nat.save_miteco_cache(json.dumps(_sample_miteco_payload("1,459")), fetched_at=old)
    mc_nat = MitecoClient(
        db=db_nat,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(403, request=req))
        ),
        retry_delay_seconds=0.0,
    )
    res_nat = mc_nat.fetch_stations(now_utc=now)
    assert res_nat.degraded_mode is True
    assert res_nat.source == "sqlite_stale_cache:miteco"
    assert len(res_nat.stations) == 1
    assert res_nat.error_detail is not None and res_nat.error_detail.http_status == 403
    assert any("3 h 10 min" in w and "HTTP 403" in w for w in res_nat.warnings)

    db_prov = LocalDatabase(tmp_path / "stale_prov.db")
    db_prov.save_miteco_cache(
        json.dumps(_sample_miteco_payload("1,469", prov_fixed=True)),
        fetched_at=old,
        cache_key="prov:28:prod:1",
    )
    mc_prov = MitecoClient(
        db=db_prov,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(403, request=req))
        ),
        retry_delay_seconds=0.0,
    )
    res_prov = mc_prov.fetch_stations_for_corridor([(40.42, -3.70)], "G95E5", now_utc=now)
    assert res_prov.degraded_mode is True
    assert res_prov.source == "sqlite_stale_cache:miteco_provincial"
    assert len(res_prov.stations) == 1
    assert (
        res_prov.error_detail is not None and res_prov.error_detail.endpoint == "FiltroProvincia/28"
    )
    assert any("3 h 10 min" in w and "HTTP 403" in w for w in res_prov.warnings)


def test_estimate_and_build_degraded_route_pure() -> None:
    """Cálculo Decimal puro de litros estimados, paradas mínimas y URLs base con peajes."""
    liters, stops = estimate_trip_fuel_requirements(
        distance_km=Decimal("480.00"),
        consumption_l_per_100km=Decimal("7.0"),
        tank_capacity_l=Decimal("40"),
        initial_fuel_pct=Decimal("100"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
    )
    assert liters == Decimal("33.60")
    assert stops == 0

    liters2, stops2 = estimate_trip_fuel_requirements(
        distance_km=Decimal("600.00"),
        consumption_l_per_100km=Decimal("7.0"),
        tank_capacity_l=Decimal("40"),
        initial_fuel_pct=Decimal("50"),
        reserve_margin_pct=15,
        arrival_fuel_pct=15,
    )
    assert liters2 == Decimal("42.00")
    assert stops2 == 1

    res = build_degraded_fuel_route_result(
        origin=GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid"),
        destination=GeoPoint(lat=39.4699, lon=-0.3763, label="Valencia"),
        fuel_type="G95E5",
        base_distance_km=Decimal("355.00"),
        base_duration_min=Decimal("215.0"),
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
        degraded_reason="MITECO no disponible (timeout en FiltroProvincia/28) y sin caché local",
        source="local:valhalla_public+miteco_unavailable",
        avoid_tolls=True,
        has_toll=False,
        toll_km=Decimal("0.00"),
    )
    assert res.degraded_mode is True
    assert res.best_stop is None
    assert res.corridor_avg_price_eur_l is None
    assert res.total_trip_fuel_cost_eur is None
    assert res.total_trip_net_cost_eur is None
    assert res.google_maps_itinerary_url is not None
    assert "avoid=tolls" in res.google_maps_itinerary_url
    assert res.apple_maps_itinerary_url is not None
    assert "&avoid=tolls" in res.apple_maps_itinerary_url


@pytest.mark.parametrize("failure_mode", ["http_403", "timeout"])
def test_ruta_degrades_gracefully_exit_0_when_miteco_fails_without_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    """`peseta ruta` devuelve exit 0 degradado (ruta, peajes, litros, Maps) sin inventar precios."""
    db_path = tmp_path / f"degraded_{failure_mode}.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    coords = [(40.4168, -3.7038), (39.4699, -0.3763)]
    valhalla_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: _valhalla_toll_response(coords))
    )

    def _miteco_fail(request: httpx.Request) -> httpx.Response:
        if failure_mode == "http_403":
            return httpx.Response(403, request=request)
        raise httpx.ReadTimeout("timeout simulado", request=request)

    miteco = MitecoClient(
        db=LocalDatabase(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(_miteco_fail)),
        retry_delay_seconds=0.0,
    )

    # Capturar bundle real vía servicio y también probar CLI JSON + Rich 80 cols
    def _patched_run(**kwargs: Any) -> Any:
        return run_fuel_optimization(
            **{
                **kwargs,
                "db": LocalDatabase(db_path),
                "valhalla_http_client": valhalla_client,
                "miteco_client": miteco,
            }
        )

    monkeypatch.setattr("peseta_cli.services.fuel.run_fuel_optimization", _patched_run)
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "80"})
    res_json = runner.invoke(
        app,
        [
            "ruta",
            "40.4168,-3.7038",
            "39.4699,-0.3763",
            "--carburante",
            "G95E5",
            "--deposito-litros",
            "40",
            "--consumo",
            "7",
            "--combustible-inicial-pct",
            "100",
            "--sin-peajes",
            "--json",
        ],
    )
    assert res_json.exit_code == 0, res_json.output + res_json.stderr
    assert_no_pii(res_json.stdout, context=f"degraded ruta {failure_mode}")
    payload = json.loads(res_json.stdout)
    fuel_schema = json.loads(Path("docs/schemas/fuel.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=payload, schema=fuel_schema)

    assert payload["degraded_mode"] is True
    expected_token = "HTTP 403" if failure_mode == "http_403" else "timeout"
    assert expected_token in payload["degraded_reason"]
    assert payload["base_distance_km"] == "480.00"
    assert payload["base_duration_min"] == "270.0"
    assert payload["has_toll"] is True
    assert payload["toll_km"] == "120.50"
    assert payload["toll_roads"] == ["AP-7"]
    assert payload["avoid_tolls"] is True
    assert payload["estimated_trip_liters"] == "33.60"
    assert payload["min_stops_estimate"] == 0
    assert payload["stops"] == []
    assert payload["best_stop"] is None
    assert payload["corridor_avg_price_eur_l"] is None
    assert payload["total_trip_fuel_cost_eur"] is None
    assert payload["total_trip_net_cost_eur"] is None
    assert "avoid=tolls" in payload["google_maps_itinerary_url"]
    assert "&avoid=tolls" in payload["apple_maps_itinerary_url"]

    # Salida Rich a 80 columnas sin '…'
    res_human = runner.invoke(
        app,
        [
            "ruta",
            "40.4168,-3.7038",
            "39.4699,-0.3763",
            "--carburante",
            "G95E5",
            "--deposito-litros",
            "40",
            "--consumo",
            "7",
            "--combustible-inicial-pct",
            "100",
            "--sin-peajes",
            "--sin-qr",
        ],
    )
    assert res_human.exit_code == 0, res_human.output
    assert "Modo degradado:" in res_human.stdout
    assert expected_token in res_human.stdout
    assert "33.60 L" in res_human.stdout
    assert "…" not in res_human.stdout


@pytest.mark.parametrize(
    ("failure_mode", "expected_cause", "expected_status"),
    [
        ("http_403", "http_status", 403),
        ("timeout", "timeout", None),
        ("connect_error", "connect_error", None),
    ],
)
def test_ruta_cerca_fails_with_structured_miteco_cause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
    expected_cause: str,
    expected_status: int | None,
) -> None:
    """`peseta ruta cerca` devuelve FUEL_OPTIMIZATION_FAILED con details.cause exacto."""
    db_path = tmp_path / f"nearby_fail_{failure_mode}.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))

    def _miteco_fail(request: httpx.Request) -> httpx.Response:
        if failure_mode == "http_403":
            return httpx.Response(403, request=request)
        if failure_mode == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        raise httpx.ConnectError("reset", request=request)

    miteco = MitecoClient(
        db=LocalDatabase(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(_miteco_fail)),
        retry_delay_seconds=0.0,
    )

    def _patched_nearby(**kwargs: Any) -> Any:
        return run_nearby_fuel(**{**kwargs, "db": LocalDatabase(db_path), "miteco_client": miteco})

    monkeypatch.setattr("peseta_cli.services.fuel.run_nearby_fuel", _patched_nearby)
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "80"})
    res_json = runner.invoke(app, ["ruta", "cerca", "40.4168,-3.7038", "--json"])
    assert res_json.exit_code == 1
    assert res_json.stdout == ""
    env = CliErrorEnvelope.model_validate_json(res_json.stderr)
    assert env.error.code == "FUEL_OPTIMIZATION_FAILED"
    assert env.error.details is not None
    assert env.error.details["cause"] == expected_cause
    assert env.error.details["http_status"] == expected_status

    res_human = runner.invoke(app, ["ruta", "cerca", "40.4168,-3.7038", "--sin-qr"])
    assert res_human.exit_code == 1
    assert "FUEL_OPTIMIZATION_FAILED" not in res_human.stderr
    assert env.error.details["summary"] in res_human.stderr


def test_synthetic_mobile_maps_short_url_pattern_and_no_pii_persisted(tmp_path: Path) -> None:
    """Replica el patrón móvil real (!3d!4d + !2m2!2b1!11b1!3e0 + utm_source) sin PII real."""
    short_url = "https://maps.app.goo.gl/ejemploMovilSintetico"
    expanded_url = (
        "https://www.google.com/maps/dir/C.+Mayor,+12/Sevilla/"
        "data=!4m14!4m13!1m5!1m1!1s0x0:0x1!8m2!3d40.4168!4d-3.7038"
        "!1m5!1m1!1s0x0:0x2!8m2!3d37.3891!4d-5.9845!2m2!2b1!11b1!3e0"
        "?utm_source=mstt_0&g_ep=SYNTHETIC&skid=00000000-0000-0000-0000-000000000000"
    )
    parsed = parse_google_maps_url(expanded_url)
    assert parsed.kind == "route"
    assert parsed.avoid_tolls is True
    assert parsed.origin_coords == pytest.approx((40.4168, -3.7038))
    assert parsed.destination_coords == pytest.approx((37.3891, -5.9845))
    assert sanitize_maps_location_label(parsed.origin, fallback="Origen (Maps)") == "Origen (Maps)"
    assert sanitize_maps_location_label(parsed.destination, fallback="Destino (Maps)") == "Sevilla"

    db_path = tmp_path / "mobile_pattern.db"
    db = LocalDatabase(db_path)

    def _expand_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": expanded_url})

    valhalla_coords = [(40.4168, -3.7038), (37.3891, -5.9845)]
    bundle = run_fuel_optimization(
        maps_url=short_url,
        fuel_type="G95E5",
        tank_capacity_l=Decimal("40"),
        consumption_l_per_100km=Decimal("7"),
        initial_fuel_pct=Decimal("100"),
        db=db,
        ors_api_key="",
        expand_http_client=httpx.Client(transport=httpx.MockTransport(_expand_handler)),
        valhalla_url="https://valhalla1.openstreetmap.de",
        valhalla_http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: _valhalla_toll_response(valhalla_coords))
        ),
        miteco_client=MitecoClient(
            db=db,
            http_client=httpx.Client(
                transport=httpx.MockTransport(lambda req: httpx.Response(403, request=req))
            ),
            retry_delay_seconds=0.0,
        ),
        include_qr=False,
    )
    raw_json = bundle.result.model_dump_json()
    assert_no_pii(raw_json, context="synthetic mobile maps")
    assert "C. Mayor" not in raw_json
    assert "ejemploMovilSintetico" not in raw_json
    assert bundle.result.degraded_mode is True
    assert bundle.result.avoid_tolls is True
    assert bundle.result.origin.label == "Origen (Maps)"
    assert bundle.result.destination.label == "Sevilla"

    conn = sqlite3.connect(db_path)
    try:
        dump = "\n".join(conn.iterdump())
    finally:
        conn.close()
    assert "C. Mayor" not in dump
    assert "ejemploMovilSintetico" not in dump


def test_describe_ruta_and_cerca_expose_maps_and_privacy_hints() -> None:
    """`describe ruta` y `describe "ruta cerca"` detallan enlaces Maps y sanitización local."""
    runner = CliRunner()
    res_ruta = runner.invoke(app, ["describe", "ruta", "--json"])
    assert res_ruta.exit_code == 0
    txt_ruta = res_ruta.stdout
    assert "maps.app.goo.gl" in txt_ruta
    assert 'peseta ruta "Origen" "<url>"' in txt_ruta or "Origen" in txt_ruta
    assert "sanitiz" in txt_ruta.lower()

    res_cerca = runner.invoke(app, ["describe", "ruta cerca", "--json"])
    assert res_cerca.exit_code == 0
    txt_cerca = res_cerca.stdout
    assert "maps.app.goo.gl" in txt_cerca
    assert "FUEL_OPTIMIZATION_FAILED" in txt_cerca
    assert "sanitiz" in txt_cerca.lower()


def test_readmes_length_tone_prompt_links_and_zero_pii() -> None:
    """READMEs cumplen 85-115 líneas, RelLinks=0 en PyPI, 0 PII y prompt autónomo exacto."""
    root_readme = Path("README.md").read_text(encoding="utf-8")
    cli_readme = Path("packages/cli/README.md").read_text(encoding="utf-8")
    core_readme = Path("packages/core/README.md").read_text(encoding="utf-8")

    root_lines = root_readme.splitlines()
    assert 85 <= len(root_lines) <= 115, f"README.md tiene {len(root_lines)} líneas"
    assert _AUTONOMOUS_AGENT_PROMPT in root_readme
    assert _AUTONOMOUS_AGENT_PROMPT in cli_readme
    assert "evals.yml/badge.svg" not in root_readme
    assert "evals.yml/badge.svg" not in cli_readme
    assert_no_pii(root_readme, context="README.md")
    assert_no_pii(cli_readme, context="packages/cli/README.md")

    rel_re = re.compile(r"\]\((?!https?://|mailto:|#)([^)]+)\)")
    assert rel_re.findall(cli_readme) == []
    assert rel_re.findall(core_readme) == []
