"""Tests unitarios de fallback VPS, MITECO/ORS y CLI de carburantes."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients import (
    MITECO_STATIONS_URLS,
    MitecoClient,
    ReePvpcClient,
    VpsClient,
)
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import expand_maps_short_url, run_fuel_optimization
from peseta_cli.storage import LocalDatabase
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel import FuelError, FuelRouteOptimizationResult, MapUrlParseError
from peseta_core.privacy import assert_no_pii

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


def test_electricity_vps_unreachable_falls_back_to_ree_and_curated(
    tmp_path: Path,
) -> None:
    """Con VPS inalcanzable, electricidad degrada a apidatos.ree.es + catálogo curado."""
    db = LocalDatabase(tmp_path / "fallback_elec.db")

    def unreachable_vps(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("VPS down", request=request)

    def ok_ree(request: httpx.Request) -> httpx.Response:
        s_day = date.fromisoformat(request.url.params["start_date"][:10])
        e_day = date.fromisoformat(request.url.params["end_date"][:10])
        return httpx.Response(200, json=_mock_ree_payload(s_day, e_day))

    vps = VpsClient(
        "http://vps.unreachable",
        http_client=httpx.Client(transport=httpx.MockTransport(unreachable_vps)),
    )
    ree = ReePvpcClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_ree)),
    )

    bundle = run_electricity_simulation(
        qr_input=str(QR_STANDARD_PATH),
        db=db,
        vps_client=vps,
        ree_client=ree,
    )
    out = bundle.output
    assert out.degraded_mode is True
    assert any("VPS no disponible" in w for w in out.warnings)
    assert len(out.report.comparisons) == 9  # PVPC (REE fallback) + 8 curadas


def test_electricity_vps_healthy_caches_cnmc_lkg_in_sqlite(tmp_path: Path) -> None:
    """Con VPS saludable, guarda el snapshot CNMC LKG recibido en SQLite."""
    db = LocalDatabase(tmp_path / "healthy_vps.db")

    def ok_vps(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/pvpc":
            return httpx.Response(
                200,
                json={
                    "geo_id": 8741,
                    "start_date": "2025-02-01",
                    "end_date": "2025-03-02",
                    "count": 1,
                    "rows": [
                        {
                            "ts_utc": "2025-02-01T10:00:00Z",
                            "geo_id": 8741,
                            "price_eur_kwh": "0.140000",
                            "period": "P3",
                        }
                    ],
                    "data_freshness": "2025-02-01T10:00:00Z",
                    "warnings": [],
                },
            )
        if request.url.path == "/v1/tariffs/cnmc":
            return httpx.Response(
                200,
                json={
                    "snapshot_id": 42,
                    "fetched_at": "2025-02-15T12:00:00Z",
                    "is_lkg": True,
                    "offer_count": 1,
                    "offers": [
                        {
                            "offer_id": "vps-offer-1",
                            "marketer": "VPS Luz",
                            "tariff_name": "Plan VPS",
                            "mode": "three_periods",
                            "energy_p1": "0.150000",
                            "energy_p2": "0.110000",
                            "energy_p3": "0.080000",
                            "power_p1_day": "0.080000",
                            "power_p2_day": "0.015000",
                            "indexed_fee_eur_month": "0",
                        }
                    ],
                    "last_attempt_status": "valid",
                    "data_freshness": "2025-02-15T12:00:00Z",
                    "warnings": [],
                },
            )
        return httpx.Response(404)

    vps = VpsClient(
        "http://vps.local",
        http_client=httpx.Client(transport=httpx.MockTransport(ok_vps)),
    )
    bundle = run_electricity_simulation(
        qr_input=str(QR_STANDARD_PATH),
        db=db,
        vps_client=vps,
    )
    assert bundle.output.degraded_mode is False
    assert "vps:cnmc_lkg:42" in bundle.output.source
    assert db.get_active_cnmc_lkg() is not None


def test_fuel_vps_down_ors_miteco_fallback_and_cache_ttl(tmp_path: Path) -> None:
    """Con VPS caído y ORS_API_KEY, usa ORS + MITECO cacheado (TTL 60m) marcando degradado."""
    db = LocalDatabase(tmp_path / "fuel_fb.db")

    def unreachable_vps(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("VPS down", request=request)

    miteco_calls = 0

    def miteco_handler(request: httpx.Request) -> httpx.Response:
        nonlocal miteco_calls
        miteco_calls += 1
        return httpx.Response(
            200,
            json={
                "Fecha": "16/12/2026 12:00:00",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "M-1",
                        "Rótulo": "ESTACION A3",
                        "Municipio": "Motilla",
                        "Provincia": "Cuenca",
                        "Dirección": "A-3 km 178",
                        "Horario": "L-D: 24H",
                        "Latitud": "39,561200",
                        "Longitud (WGS84)": "-1,912400",
                        "Precio Gasolina 95 E5": "1,459",
                    }
                ],
            },
        )

    def ors_handler(request: httpx.Request) -> httpx.Response:
        if "/v2/directions/driving-car/geojson" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {"summary": {"distance": 355000.0, "duration": 12720.0}},
                            "geometry": {
                                "coordinates": [
                                    [-3.703790, 40.416775],
                                    [-1.912400, 39.561200],
                                    [-0.376288, 39.469907],
                                ]
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    vps = VpsClient(
        "http://vps.unreachable",
        http_client=httpx.Client(transport=httpx.MockTransport(unreachable_vps)),
    )
    miteco = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(miteco_handler)),
    )
    ors_client = httpx.Client(transport=httpx.MockTransport(ors_handler))

    bundle1 = run_fuel_optimization(
        origin="40.416775,-3.703790",
        destination="39.469907,-0.376288",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db,
        vps_client=vps,
        miteco_client=miteco,
        ors_api_key="test-ors-key",
        ors_http_client=ors_client,
    )
    assert bundle1.result.degraded_mode is True
    assert bundle1.result.best_stop is not None
    assert bundle1.result.best_stop.station_id == "M-1"
    assert any("doble pasada Valhalla" in w for w in bundle1.result.warnings)
    assert miteco_calls >= 1
    calls_after_b1 = miteco_calls

    # Segunda invocación usa caché SQLite cache_miteco (TTL 60 min -> 0 HTTP a MITECO)
    bundle2 = run_fuel_optimization(
        origin="40.416775,-3.703790",
        destination="39.469907,-0.376288",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("40"),
        db=db,
        vps_client=vps,
        miteco_client=miteco,
        ors_api_key="test-ors-key",
        ors_http_client=ors_client,
    )
    assert miteco_calls == calls_after_b1
    assert "sqlite_cache:miteco" in bundle2.result.source

    # Sin VPS, ORS_API_KEY ni Valhalla devuelve error accionable
    with pytest.raises(FuelError, match="ORS_API_KEY"):
        run_fuel_optimization(
            origin="40.416775,-3.703790",
            destination="39.469907,-0.376288",
            ors_api_key="",
            valhalla_url="",
        )


def test_short_maps_url_consent_redirect_raises_actionable_error() -> None:
    """Si maps.app.goo.gl redirige a consent.google.com, lanza MapUrlParseError accionable."""

    def consent_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"location": "https://consent.google.com/m?continue=https://maps.google.com"},
        )

    short_client = httpx.Client(transport=httpx.MockTransport(consent_handler))
    expanded = expand_maps_short_url("https://maps.app.goo.gl/abc123", http_client=short_client)
    assert expanded == "https://maps.google.com"

    with pytest.raises(MapUrlParseError, match="no contiene una ruta"):
        run_fuel_optimization(
            maps_url="https://maps.app.goo.gl/abc123",
            expand_http_client=short_client,
        )


def test_cli_fuel_optimize_demo_json_and_qr_terminal() -> None:
    """peseta fuel optimize --demo --json cumple Pydantic y sin --json renderiza QR segno."""
    runner = CliRunner()

    res_json = runner.invoke(app, ["fuel", "optimize", "--demo", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert_no_pii(res_json.stdout, context="fuel --demo --json")
    parsed = FuelRouteOptimizationResult.model_validate_json(res_json.stdout)
    assert parsed.best_stop is not None
    assert parsed.best_stop.station_id == "MITECO-16001"
    assert parsed.data_freshness == datetime(2026, 12, 1, tzinfo=UTC)

    res_qr = runner.invoke(app, ["fuel", "optimize", "--demo"])
    assert res_qr.exit_code == 0, res_qr.output
    assert any(ch in res_qr.stdout for ch in ("█", "▄", "▀"))

    res_no_qr = runner.invoke(app, ["fuel", "optimize", "--demo", "--no-qr"])
    assert res_no_qr.exit_code == 0, res_no_qr.output
    assert "█" not in res_no_qr.stdout


def test_miteco_client_failover_from_503_to_mirror_and_fecha_freshness(
    tmp_path: Path,
) -> None:
    """Regresión MITECO: si un espejo oficial devuelve 503 HTML, conmuta al espejo operativo."""
    db = LocalDatabase(tmp_path / "miteco_failover.db")
    requested_hosts: list[str] = []

    def failover_handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host)
        if request.url.host == "energia.serviciosmin.gob.es":
            return httpx.Response(
                503,
                headers={"Content-Type": "text/html"},
                text="<html><title>Service Unavailable</title></html>",
            )
        return httpx.Response(
            200,
            json={
                "Fecha": "17/12/2026 9:25:57",
                "ListaEESSPrecio": [
                    {
                        "IDEESS": "4375",
                        "C.P.": "02250",
                        "Rótulo": "ESTACION TEST",
                        "Municipio": "Abengibre",
                        "Provincia": "ALBACETE",
                        "Dirección": "AVENIDA CASTILLA LA MANCHA, 26",
                        "Horario": "L-D: 07:00-22:00",
                        "Latitud": "39,211417",
                        "Longitud (WGS84)": "-1,539167",
                        "Precio Gasolina 95 E5": "1,399",
                        "Precio Gasolina 98 E5": "1,549",
                        "Precio Gasoleo A": "1,599",
                        "Precio Gasoleo Premium": "1,679",
                        "Precio Gases licuados del petróleo": "0,949",
                    }
                ],
                "Nota": "Archivo oficial MITECO",
                "ResultadoConsulta": "OK",
            },
        )

    client = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(failover_handler)),
        urls=MITECO_STATIONS_URLS,
    )
    res = client.fetch_stations(
        offline=False,
        now_utc=datetime(2026, 12, 18, 9, 0, tzinfo=UTC),
    )
    assert requested_hosts == [
        "energia.serviciosmin.gob.es",
        "sedeaplicaciones.minetur.gob.es",
    ]
    assert res.degraded_mode is False
    assert res.source == "miteco_direct"
    assert res.data_freshness == datetime(2026, 12, 17, 8, 25, 57, tzinfo=UTC)
    assert len(res.stations) == 1
    assert set(res.stations[0].prices.keys()) == {"G95E5", "G98E5", "GOA", "GOA_PLUS", "GLP"}
    assert any("espejo oficial" in w for w in res.warnings)

    # Si ambos espejos fallan (503) y hay caché previa en SQLite, degrada usando caché stale.
    def all_503_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    down_client = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(all_503_handler)),
        urls=MITECO_STATIONS_URLS,
    )
    stale_res = down_client.fetch_stations(
        offline=False,
        now_utc=datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
    )
    assert stale_res.degraded_mode is True
    assert stale_res.source == "sqlite_stale_cache:miteco"
    assert len(stale_res.stations) == 1
