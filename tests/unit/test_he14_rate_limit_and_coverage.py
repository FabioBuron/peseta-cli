"""Tests unitarios HE-14 (HTTP 429 + Retry-After) y cobertura adicional CLI/servidor."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import TypeAdapter
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients import ReePvpcClient, VpsClient, VpsRateLimitedError
from peseta_cli.clients.vps import VpsUnavailableError
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.services.gas import _resolve_period, run_gas_simulation
from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
from peseta_cli.storage import LocalDatabase
from peseta_core.data import (
    load_curated_catalog,
    load_curated_gas_catalog,
    load_curated_telco_catalog,
)
from peseta_core.describe import CliErrorEnvelope
from peseta_core.electricity import ElectricityError, ElectricityTariff
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel import FuelError, FuelRouteRequest
from peseta_core.gas import GasError, GasTariff
from peseta_core.telco import TelcoTariffOffer
from peseta_server.db.repository import GasOfferRecord, PostgresServerRepository
from peseta_server.http_retry import request_with_retry
from peseta_server.workers.runner import _worker_loop, run_worker_cycle

pytestmark = pytest.mark.unit

ROOT_DIR = Path(__file__).resolve().parents[2]
QR_STANDARD_PATH = ROOT_DIR / "tests" / "fixtures" / "qr" / "01_standard_20td.qr.txt"


def _mock_ree_payload(start_day: date, end_day: date) -> dict[str, object]:
    values: list[dict[str, object]] = []
    cur = start_day
    while cur <= end_day:
        for dt in hours_in_local_day(cur, MADRID_TZ):
            values.append({"value": 130.0, "datetime": dt.isoformat()})
        cur += timedelta(days=1)
    return {
        "included": [
            {
                "id": "1001",
                "attributes": {"title": "PVPC (€/MWh)", "values": values},
            }
        ]
    }


def _make_vps_client(handler: Any) -> VpsClient:
    return VpsClient(
        "http://vps.test",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _sample_fuel_request() -> FuelRouteRequest:
    return FuelRouteRequest(
        origin="Palencia",
        destination="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        consumption_l_per_100km=Decimal("6.5"),
    )


# ---------------------------------------------------------------------------
# HE-14: VpsClient HTTP 429 + Retry-After parsing
# ---------------------------------------------------------------------------


def test_vps_client_429_integer_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "45"},
            json={"error": "rate_limit_exceeded", "detail": "Too many requests"},
        )

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.optimize_fuel_route(_sample_fuel_request())

    err = exc_info.value
    assert isinstance(err, VpsUnavailableError)
    assert err.status_code == 429
    assert err.retry_after_seconds == 45
    assert err.path == "/v1/fuel/optimize-route"
    assert err.detail == "Too many requests"
    assert "HTTP 429" in str(err)
    assert "45" in str(err)


def test_vps_client_429_rfc7231_http_date_header() -> None:
    future_dt = datetime.now(UTC) + timedelta(seconds=60)
    http_date = format_datetime(future_dt, usegmt=True)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": http_date}, text="rate limited")

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.optimize_fuel_route(_sample_fuel_request())

    err = exc_info.value
    assert err.retry_after_seconds is not None
    assert 1 <= err.retry_after_seconds <= 65
    assert "HTTP 429" in str(err)


def test_vps_client_429_past_http_date_clamps_to_one() -> None:
    past_dt = datetime.now(UTC) - timedelta(seconds=120)
    http_date = format_datetime(past_dt, usegmt=True)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": http_date}, json={})

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.geocode("Madrid")

    assert exc_info.value.retry_after_seconds == 1


@pytest.mark.parametrize(
    ("headers", "body", "expected_seconds", "expected_detail"),
    [
        (
            {},
            {"retry_after_seconds": 30, "detail": "Límite excedido"},
            30,
            "Límite excedido",
        ),
        (
            {"Retry-After": "not-a-date"},
            {"retry_after": 12},
            12,
            None,
        ),
        (
            {"Retry-After": "   "},
            {"retry_after_seconds": True, "retry_after": 18.2},
            19,
            None,
        ),
        (
            {},
            {"retry_after": "22"},
            22,
            None,
        ),
    ],
)
def test_vps_client_429_json_fallback(
    headers: dict[str, str],
    body: dict[str, Any],
    expected_seconds: int,
    expected_detail: str | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=headers, json=body)

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.get_gas_tariffs()

    err = exc_info.value
    assert err.retry_after_seconds == expected_seconds
    assert err.detail == expected_detail
    assert "HTTP 429" in str(err)


def test_vps_client_429_without_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="plain text body")

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.get_telco_catalog()

    err = exc_info.value
    assert err.retry_after_seconds is None
    assert err.detail is None
    assert "HTTP 429" in str(err)


def test_vps_client_get_electricity_tariffs_propagates_429_without_legacy_fallback() -> None:
    called_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        return httpx.Response(429, headers={"Retry-After": "20"}, json={"detail": "rate limit"})

    client = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        client.get_electricity_tariffs()

    assert exc_info.value.retry_after_seconds == 20
    assert called_paths == ["/v1/electricity/tariffs"]


def test_vps_rate_limited_default_messages() -> None:
    err_with_sec = VpsRateLimitedError(retry_after_seconds=15)
    assert "HTTP 429" in str(err_with_sec)
    assert "15" in str(err_with_sec)

    err_no_sec = VpsRateLimitedError()
    assert "HTTP 429" in str(err_no_sec)
    assert err_no_sec.retry_after_seconds is None


# ---------------------------------------------------------------------------
# HE-14: fuel.py propagation without ORS_API_KEY
# ---------------------------------------------------------------------------


def test_fuel_service_propagates_429_without_ors_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "45"},
            json={"retry_after_seconds": 45, "detail": "Límite de rutas"},
        )

    vps = _make_vps_client(handler)
    with pytest.raises(VpsRateLimitedError) as exc_info:
        run_fuel_optimization(
            origin="Palencia",
            destination="Madrid",
            vps_client=vps,
            ors_api_key="",
        )

    assert exc_info.value.retry_after_seconds == 45
    assert "No hay backend de rutas disponible" not in str(exc_info.value)


# ---------------------------------------------------------------------------
# HE-14: CLI human and --json error formatting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("retry_after", [45, None])
def test_cli_ruta_429_json_mode(
    monkeypatch: pytest.MonkeyPatch,
    retry_after: int | None,
) -> None:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=headers, json={"detail": "rate limit"})

    monkeypatch.setattr(VpsClient, "from_env", classmethod(lambda cls: _make_vps_client(handler)))
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    runner = CliRunner()
    result = runner.invoke(app, ["ruta", "Palencia", "Madrid", "--json"])
    assert result.exit_code == 1
    assert result.stdout == ""

    envelope = CliErrorEnvelope.model_validate_json(result.stderr)
    assert envelope.error.code == "rate_limited"
    assert "el servidor de rutas" in envelope.error.message
    assert "HTTP 429" in envelope.error.message
    assert "No hay backend de rutas disponible" not in result.stderr
    if retry_after is not None:
        assert f"{retry_after} segundos" in envelope.error.hint
    else:
        assert "Espera unos segundos" in envelope.error.hint


@pytest.mark.parametrize("retry_after", [45, None])
def test_cli_ruta_429_human_mode(
    monkeypatch: pytest.MonkeyPatch,
    retry_after: int | None,
) -> None:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=headers, json={})

    monkeypatch.setattr(VpsClient, "from_env", classmethod(lambda cls: _make_vps_client(handler)))
    monkeypatch.delenv("ORS_API_KEY", raising=False)

    runner = CliRunner()
    result = runner.invoke(app, ["ruta", "Palencia", "Madrid"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "el servidor de rutas" in result.stderr
    assert "HTTP 429" in result.stderr
    assert "No hay backend de rutas disponible" not in result.stderr
    assert result.stderr.count("HTTP 429") == 1
    if retry_after is not None:
        assert f"{retry_after} segundos" in result.stderr
    else:
        assert "Espera unos segundos" in result.stderr


@pytest.mark.parametrize(
    ("args", "target", "expected_label"),
    [
        (
            ["luz", "--demo", "--json"],
            "peseta_cli.services.electricity.run_electricity_simulation",
            "el servidor eléctrico",
        ),
        (
            ["gas", "--demo", "--json"],
            "peseta_cli.services.gas.run_gas_simulation",
            "el servidor de gas",
        ),
        (
            ["telco", "--demo", "--json"],
            "peseta_cli.services.telco.run_telco_optimization",
            "el servidor de telecomunicaciones",
        ),
    ],
)
def test_cli_other_commands_rate_limited_handler(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    target: str,
    expected_label: str,
) -> None:
    def raise_429(*_args: Any, **_kwargs: Any) -> Any:
        raise VpsRateLimitedError(retry_after_seconds=33)

    monkeypatch.setattr(target, raise_429)
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert result.stdout == ""
    env = CliErrorEnvelope.model_validate_json(result.stderr)
    assert env.error.code == "rate_limited"
    assert expected_label in env.error.message
    assert "33 segundos" in env.error.hint


# ---------------------------------------------------------------------------
# HE-14: Consistency tests for electricity, gas, and telco services
# ---------------------------------------------------------------------------


def test_electricity_service_429_degrades_with_explicit_warning(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "elec_429.db")

    def rate_limited_vps(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/pvpc":
            return httpx.Response(429, headers={"Retry-After": "45"}, json={})
        return httpx.Response(429, json={})

    def ok_ree(request: httpx.Request) -> httpx.Response:
        s_day = date.fromisoformat(request.url.params["start_date"][:10])
        e_day = date.fromisoformat(request.url.params["end_date"][:10])
        return httpx.Response(200, json=_mock_ree_payload(s_day, e_day))

    bundle = run_electricity_simulation(
        qr_input=str(QR_STANDARD_PATH),
        db=db,
        vps_client=_make_vps_client(rate_limited_vps),
        ree_client=ReePvpcClient(
            db=db,
            http_client=httpx.Client(transport=httpx.MockTransport(ok_ree)),
        ),
    )
    out = bundle.output
    assert out.degraded_mode is True
    assert any("HTTP 429" in w and "45 s" in w and "PVPC" in w for w in out.warnings)
    assert any("HTTP 429" in w and "CNMC" in w for w in out.warnings)
    assert not any("VPS no disponible" in w for w in out.warnings)


def test_gas_service_429_degrades_with_cache_and_explicit_warning(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "gas_429.db")
    curated = load_curated_gas_catalog()
    db.save_catalog_cache(
        "gas",
        snapshot_id="snap-gas-1",
        catalog_source="vps_lkg",
        payload_json=TypeAdapter(list[GasTariff]).dump_json(curated.tariffs).decode(),
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )

    def rate_limited_vps(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "60"}, json={})

    bundle = run_gas_simulation(
        kwh=Decimal("450"),
        days=60,
        db=db,
        vps_client=_make_vps_client(rate_limited_vps),
    )
    out = bundle.output
    assert out.degraded_mode is True
    assert out.catalog_source == "vps_lkg"
    assert any("HTTP 429" in w and "60 s" in w for w in out.warnings)
    assert not any("VPS no disponible" in w for w in out.warnings)


def test_telco_service_429_degrades_with_cache_and_explicit_warning(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "telco_429.db")
    curated = load_curated_telco_catalog()
    db.save_catalog_cache(
        "telco",
        snapshot_id="snap-telco-1",
        catalog_source="vps_lkg",
        payload_json=TypeAdapter(list[TelcoTariffOffer]).dump_json(curated.offers).decode(),
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )

    def rate_limited_vps(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "25"}, json={})

    out = run_telco_optimization(
        min_fiber_mbps=600,
        mobile_lines=parse_mobile_lines_spec("50"),
        db=db,
        vps_client=_make_vps_client(rate_limited_vps),
    )
    assert out.degraded_mode is True
    assert out.catalog_source == "vps_lkg"
    assert any("HTTP 429" in w and "25 s" in w for w in out.warnings)
    assert not any("VPS no disponible" in w for w in out.warnings)


# ---------------------------------------------------------------------------
# High-value coverage tests for peseta_cli & peseta_server
# ---------------------------------------------------------------------------


def test_vps_client_endpoints_and_error_branches() -> None:
    curated_elec = load_curated_catalog()
    curated_gas = load_curated_gas_catalog()
    curated_telco = load_curated_telco_catalog()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/electricity/tariffs":
            return httpx.Response(404, json={"detail": "Not Found"})
        if path == "/v1/tariffs/cnmc":
            return httpx.Response(
                200,
                json={
                    "snapshot_id": "42",
                    "fetched_at": "2026-12-01T10:00:00Z",
                    "offers": [
                        {
                            "offer_id": "o1",
                            "marketer": "Test",
                            "tariff_name": "Sin Perm",
                            "power_p1_day": "0.08",
                            "power_p2_day": "0.02",
                            "energy_p1": "0.15",
                            "energy_p2": "0.12",
                            "energy_p3": "0.09",
                            "permanence_months": 0,
                        },
                        {
                            "offer_id": "o2",
                            "marketer": "Test",
                            "tariff_name": "Con Perm",
                            "power_p1_day": "0.08",
                            "power_p2_day": "0.02",
                            "energy_p1": "0.14",
                            "energy_p2": "0.11",
                            "energy_p3": "0.08",
                            "permanence_months": 12,
                        },
                        "not-a-dict",
                    ],
                },
            )
        if path == "/v1/gas/tariffs":
            return httpx.Response(
                200,
                json={
                    "as_of": "2026-12-01T10:00:00Z",
                    "catalog_source": "cnmc_live",
                    "tariffs": [t.model_dump(mode="json") for t in curated_gas.tariffs[:2]],
                    "warnings": ["w-gas"],
                },
            )
        if path == "/v1/telco/catalog":
            return httpx.Response(
                200,
                json={
                    "as_of": "2026-12-01T10:00:00Z",
                    "catalog_source": "vps_lkg",
                    "version": "2026.12",
                    "offers": [o.model_dump(mode="json") for o in curated_telco.offers[:2]],
                },
            )
        if path == "/v1/geocode":
            return httpx.Response(
                200,
                json={
                    "lat": 40.4168,
                    "lon": -3.7038,
                    "display_name": "Madrid",
                    "source": "nominatim",
                    "cached": True,
                },
            )
        if path == "/v1/pvpc":
            return httpx.Response(200, json={"rows": "bad"})
        if path == "/v1/fuel/optimize-route":
            return httpx.Response(422, json={"detail": "Ruta inválida"})
        return httpx.Response(200, json=["not-a-dict"])

    client = _make_vps_client(handler)

    snap_id, src, filtered, _, _ = client.get_electricity_tariffs(sin_permanencia=True)
    assert snap_id == "42"
    assert src == "vps_lkg"
    assert len(filtered) == 1
    assert filtered[0].offer_id == "o1"

    g_snap, g_src, g_tariffs, _, g_warns = client.get_gas_tariffs(toll="RL.2", sin_permanencia=True)
    assert g_snap == "20261201T100000Z"
    assert g_src == "cnmc_live"
    assert len(g_tariffs) == 2
    assert g_warns == ["w-gas"]

    t_ver, t_src, t_offers, _, _ = client.get_telco_catalog()
    assert t_ver == "2026.12"
    assert t_src == "vps_lkg"
    assert len(t_offers) == 2

    pt, geo_src, cached = client.geocode("Madrid")
    assert pt.label == "Madrid"
    assert geo_src == "nominatim"
    assert cached is True

    with pytest.raises(VpsUnavailableError, match="rows"):
        client.get_pvpc(date(2026, 12, 1), date(2026, 12, 2))

    with pytest.raises(FuelError, match="Ruta inválida"):
        client.optimize_fuel_route(_sample_fuel_request())

    # Validate non-list payloads on tariff/catalog endpoints and non-dict root JSON
    assert curated_elec.tariffs
    bad_client = _make_vps_client(lambda req: httpx.Response(200, json={}))
    with pytest.raises(VpsUnavailableError, match="offers"):
        bad_client.get_cnmc_tariffs()
    with pytest.raises(VpsUnavailableError, match="tariffs"):
        bad_client.get_electricity_tariffs()
    with pytest.raises(VpsUnavailableError, match="tariffs"):
        bad_client.get_gas_tariffs()
    with pytest.raises(VpsUnavailableError, match="offers"):
        bad_client.get_telco_catalog()

    list_root_client = _make_vps_client(lambda req: httpx.Response(200, json=[]))
    with pytest.raises(VpsUnavailableError, match="raíz"):
        list_root_client.get_cnmc_tariffs()


def test_services_offline_cache_and_validation_edges(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "offline_edges.db")
    curated_elec = load_curated_catalog()
    curated_gas = load_curated_gas_catalog()

    # Electricity offline fallback via active CNMC LKG (when catalog_cache is empty)
    db.save_cnmc_lkg_snapshot(
        "lkg-99",
        TypeAdapter(list[ElectricityTariff]).dump_json(curated_elec.tariffs).decode(),
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    bundle_lkg = run_electricity_simulation(
        kwh_p1=Decimal("50"),
        kwh_p2=Decimal("50"),
        kwh_p3=Decimal("100"),
        offline=True,
        db=db,
    )
    assert bundle_lkg.output.catalog_source == "vps_lkg"

    # Electricity offline fallback via catalog_cache
    db.save_catalog_cache(
        "electricity",
        snapshot_id="cat-100",
        catalog_source="vps_lkg",
        payload_json=TypeAdapter(list[ElectricityTariff]).dump_json(curated_elec.tariffs).decode(),
        fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
    )
    bundle_cat = run_electricity_simulation(
        kwh_p1=Decimal("50"),
        kwh_p2=Decimal("50"),
        kwh_p3=Decimal("100"),
        offline=True,
        db=db,
    )
    assert "sqlite:vps_lkg:cat-100" in bundle_cat.output.source

    # Gas offline fallback via catalog_cache
    db.save_catalog_cache(
        "gas",
        snapshot_id="gas-cache-1",
        catalog_source="vps_lkg",
        payload_json=TypeAdapter(list[GasTariff]).dump_json(curated_gas.tariffs).decode(),
        fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
    )
    gas_bundle = run_gas_simulation(kwh=Decimal("300"), days=30, offline=True, db=db)
    assert gas_bundle.output.catalog_source == "vps_lkg"

    # Validation edges
    with pytest.raises(ElectricityError):
        run_electricity_simulation(top_n=0)
    with pytest.raises(ElectricityError):
        run_electricity_simulation()
    with pytest.raises(ElectricityError):
        run_electricity_simulation(kwh_p1=Decimal("10"), billing_days=0)
    with pytest.raises(ElectricityError):
        run_electricity_simulation(kwh_p1=Decimal("-1"))
    with pytest.raises(ElectricityError):
        run_electricity_simulation(kwh_p1=Decimal("10"), current_bill_eur=Decimal("-5"))
    with pytest.raises(ElectricityError):
        run_electricity_simulation(qr_input=str(tmp_path / "missing.txt"))

    with pytest.raises(GasError):
        run_gas_simulation(top_n=0)
    with pytest.raises(GasError):
        run_gas_simulation()
    with pytest.raises(GasError):
        run_gas_simulation(qr_input=str(tmp_path / "missing_gas.txt"))
    with pytest.raises(GasError):
        _resolve_period(days=0, start_date=None, end_date=None)
    assert _resolve_period(days=10, start_date=date(2026, 1, 1), end_date=date(2026, 1, 15)) == (
        date(2026, 1, 1),
        date(2026, 1, 15),
    )
    assert _resolve_period(days=10, start_date=date(2026, 1, 1), end_date=None) == (
        date(2026, 1, 1),
        date(2026, 1, 10),
    )


def test_server_postgres_repository_gas_lkg_lifecycle() -> None:
    class _FakeGasConn:
        def __init__(self) -> None:
            self.seq = 0
            self.lkg_row: dict[str, Any] | None = None
            self.last_row: dict[str, Any] | None = None
            self.offers: list[dict[str, Any]] = []

        @asynccontextmanager
        async def transaction(self) -> Any:
            yield self

        async def execute(self, sql: str, *args: Any) -> str:
            return "OK"

        async def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
            for r in rows:
                self.offers.append(
                    {
                        "snapshot_id": r[0],
                        "offer_id": r[1],
                        "marketer": r[2],
                        "tariff_name": r[3],
                        "tariff_type": r[4],
                        "pricing_mode": r[5],
                        "toll": r[6],
                        "fixed_eur_month": r[7],
                        "fixed_eur_day": r[8],
                        "variable_eur_kwh": r[9],
                        "permanence_months": r[10],
                        "conditions_json": r[11],
                        "valid_from": r[12],
                    }
                )

        async def fetchval(self, sql: str, *args: Any) -> int:
            self.seq += 1
            if "rejected" in sql:
                self.last_row = {"status": "rejected", "error_detail": str(args[2])}
            else:
                self.last_row = {"status": "valid", "error_detail": None}
                self.lkg_row = {
                    "snapshot_id": self.seq,
                    "fetched_at": args[0],
                    "source": args[1],
                    "offer_count": args[2],
                }
            return self.seq

        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
            if "is_lkg = TRUE" in sql:
                return self.lkg_row
            return self.last_row

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            snap_id = args[0]
            if len(args) == 2:
                toll = args[1]
                return [o for o in self.offers if o["snapshot_id"] == snap_id and o["toll"] == toll]
            return [o for o in self.offers if o["snapshot_id"] == snap_id]

    class _FakePool:
        def __init__(self) -> None:
            self.conn = _FakeGasConn()

        @asynccontextmanager
        async def acquire(self) -> Any:
            yield self.conn

    async def _run() -> None:
        pool = _FakePool()
        repo = PostgresServerRepository(pool)  # type: ignore[arg-type]

        assert await repo.get_active_gas_lkg() is None

        offers = [
            GasOfferRecord(
                offer_id="gas-1",
                marketer="TUR BOE",
                tariff_name="TUR RL1",
                tariff_type="TUR",
                pricing_mode="tur",
                toll="RL1",
                fixed_eur_month=Decimal("4.20"),
                fixed_eur_day=None,
                variable_eur_kwh=Decimal("0.045000"),
                permanence_months=0,
                conditions_json={"boe": True},
                valid_from=date(2026, 10, 1),
            ),
            GasOfferRecord(
                offer_id="gas-2",
                marketer="TUR BOE",
                tariff_name="TUR RL2",
                tariff_type="TUR",
                pricing_mode="tur",
                toll="RL2",
                fixed_eur_month=None,
                fixed_eur_day=Decimal("0.200000"),
                variable_eur_kwh=Decimal("0.044000"),
                permanence_months=0,
                conditions_json={"boe": True},
                valid_from=date(2026, 10, 1),
            ),
        ]
        snap_id = await repo.record_gas_valid_snapshot(
            offers,
            fetched_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
            source="cnmc_live",
        )
        assert snap_id == 1

        rej_id = await repo.record_gas_rejected_snapshot(
            "bad payload",
            offer_count=0,
            fetched_at=datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
        )
        assert rej_id == 2

        full = await repo.get_active_gas_lkg()
        assert full is not None
        assert full.offer_count == 2
        assert full.last_attempt_status == "rejected"
        assert full.last_attempt_error == "bad payload"

        filtered = await repo.get_active_gas_lkg(toll="RL2")
        assert filtered is not None
        assert filtered.offer_count == 1
        assert filtered.offers[0].offer_id == "gas-2"
        assert json.loads(json.dumps(filtered.offers[0].conditions_json)) == {"boe": True}

    asyncio.run(_run())


def test_server_http_retry_and_worker_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run_retry() -> None:
        calls = 0

        def flaky_503(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(503, text="unavailable")
            return httpx.Response(200, json={"ok": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(flaky_503)) as client:
            resp = await request_with_retry(
                client,
                "GET",
                "http://example.test/data",
                max_retries=1,
                retry_delay=0.001,
                timeout=2.0,
            )
            assert resp.status_code == 200
            assert calls == 2

        err_calls = 0

        def always_timeout(request: httpx.Request) -> httpx.Response:
            nonlocal err_calls
            err_calls += 1
            raise httpx.ConnectError("down", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(always_timeout)) as client:
            with pytest.raises(httpx.ConnectError):
                await request_with_retry(
                    client,
                    "GET",
                    "http://example.test/down",
                    max_retries=1,
                    retry_delay=0.001,
                )
            assert err_calls == 2

    asyncio.run(_run_retry())

    # _worker_loop requires PESETA_DATABASE_URL
    monkeypatch.delenv("PESETA_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="PESETA_DATABASE_URL"):
        asyncio.run(_worker_loop())

    # run_worker_cycle logs MITECO success and survives seed failure
    async def _fail_seed(_repo: Any) -> None:
        raise RuntimeError("seed boom")

    async def _ok_miteco(_repo: Any) -> Any:
        return SimpleNamespace(persisted_count=5, skipped_count=1)

    async def _ok_pvpc(*_args: Any, **_kwargs: Any) -> int:
        return 24

    monkeypatch.setattr("peseta_server.workers.runner.seed_cnmc_lkg_if_empty", _fail_seed)
    monkeypatch.setattr("peseta_server.workers.runner.ingest_miteco", _ok_miteco)
    monkeypatch.setattr("peseta_server.workers.runner.ingest_pvpc_range", _ok_pvpc)

    class _DummyRepo:
        async def get_active_cnmc_lkg(self) -> None:
            return None

        async def get_active_gas_lkg(self) -> None:
            return None

    async def _no_cnmc(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("cnmc skip")

    monkeypatch.setattr("peseta_server.workers.runner.fetch_and_ingest_cnmc_live", _no_cnmc)
    asyncio.run(run_worker_cycle(_DummyRepo()))  # type: ignore[arg-type]
