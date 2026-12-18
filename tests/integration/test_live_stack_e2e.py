"""Suite real de integración y E2E contra Docker Compose + PostGIS + Valhalla."""

from __future__ import annotations

import json
import math
import os
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from peseta_core.fuel.models import FuelError, GeoPoint
from peseta_core.privacy import assert_no_pii
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary

pytestmark = pytest.mark.integration

ROOT_DIR = Path(__file__).resolve().parents[2]
API_URL = os.getenv("PESETA_INTEGRATION_API_URL", "http://127.0.0.1:8010").rstrip("/")


def _psql_query(sql: str) -> str:
    """Ejecuta una consulta read-only dentro del contenedor postgres de Compose."""
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(ROOT_DIR / "infra" / ".env"),
            "-f",
            str(ROOT_DIR / "infra" / "docker-compose.yml"),
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "peseta",
            "-d",
            "peseta",
            "-t",
            "-A",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return proc.stdout.strip()


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * earth_r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _collect_plan_nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = [node]
    for child in node.get("Plans", []):
        if isinstance(child, dict):
            nodes.extend(_collect_plan_nodes(child))
    return nodes


def test_live_health_workers_lkg_and_zero_secret_leakage() -> None:
    """Verifica /v1/health, ingesta real PostGIS, PVPC, CNMC LKG y cero secretos expuestos."""
    with httpx.Client(base_url=API_URL, timeout=15.0) as client:
        resp = client.get("/v1/health")
        assert resp.status_code == 200
        assert resp.headers.get("x-request-id")
        health = resp.json()

        assert health["status"] == "ok"
        assert health["db_ok"] is True
        assert health["valhalla_ok"] is True
        assert health["cnmc_lkg_available"] is True
        assert health["cnmc_last_status"] == "valid"
        assert health["last_miteco_at"] is not None
        assert health["last_pvpc_at"] is not None

        body_lower = resp.text.lower()
        for forbidden in ("postgresql://", "postgres_password", "secret", "valhalla:8002"):
            assert forbidden not in body_lower

        cnmc_resp = client.get("/v1/tariffs/cnmc")
        assert cnmc_resp.status_code == 200
        cnmc = cnmc_resp.json()
        assert cnmc["is_lkg"] is True
        assert cnmc["offer_count"] >= 8
        assert len(cnmc["offers"]) == cnmc["offer_count"]

        today = datetime.now(UTC).date()
        start_d = (today - timedelta(days=2)).isoformat()
        end_d = today.isoformat()
        pvpc_resp = client.get("/v1/pvpc", params={"start_date": start_d, "end_date": end_d})
        assert pvpc_resp.status_code == 200
        pvpc = pvpc_resp.json()
        assert len(pvpc["rows"]) >= 24

    counts_raw = _psql_query(
        "SELECT (SELECT count(*) FROM fuel_stations) || '|' || "
        "(SELECT count(*) FROM pvpc_hourly) || '|' || "
        "(SELECT count(*) FROM cnmc_snapshots WHERE is_lkg);"
    )
    stations_str, pvpc_str, lkg_str = counts_raw.split("|")
    assert int(stations_str) > 10_000
    assert int(pvpc_str) >= 24
    assert int(lkg_str) == 1


def test_postgis_corridor_query_uses_gist_index() -> None:
    """EXPLAIN (ANALYZE, FORMAT JSON) debe usar índice GIST sin Seq Scan en fuel_stations."""
    explain_sql = (
        "EXPLAIN (ANALYZE, FORMAT JSON) "
        "WITH corridor AS ("
        "  SELECT "
        "    ST_GeogFromText("
        "      'LINESTRING(-4.544268 41.995157, -4.751611 41.660861, -3.703507 40.416782)'"
        "    ) AS geog_line,"
        "    ST_GeomFromText("
        "      'LINESTRING(-4.544268 41.995157, -4.751611 41.660861, -3.703507 40.416782)', 4326"
        "    ) AS geom_line"
        ") "
        "SELECT fs.station_id, "
        "  (fs.latest_prices ->> 'G95E5')::numeric AS price_eur_l, "
        "  ST_LineLocatePoint(c.geom_line, fs.geog::geometry) AS route_progress "
        "FROM fuel_stations fs CROSS JOIN corridor c "
        "WHERE fs.latest_prices ? 'G95E5' "
        "  AND (fs.latest_prices ->> 'G95E5')::numeric > 0 "
        "  AND ST_DWithin(fs.geog, c.geog_line, 4000) "
        "ORDER BY price_eur_l ASC, route_progress ASC "
        "LIMIT 30;"
    )
    raw = _psql_query(explain_sql)
    plan_doc = json.loads(raw)
    root_plan = plan_doc[0]["Plan"]
    nodes = _collect_plan_nodes(root_plan)

    gist_scans = [
        n
        for n in nodes
        if n.get("Node Type") in {"Index Scan", "Bitmap Index Scan"}
        and n.get("Index Name") == "idx_fuel_stations_geog"
    ]
    seq_scans_on_fuel = [
        n
        for n in nodes
        if n.get("Node Type") == "Seq Scan" and n.get("Relation Name") == "fuel_stations"
    ]
    assert gist_scans, f"Se esperaba índice GIST idx_fuel_stations_geog en el plan: {nodes}"
    assert not seq_scans_on_fuel, f"No debe haber Seq Scan en fuel_stations: {nodes}"


@pytest.mark.parametrize(
    ("origin", "destination", "min_distance_km"),
    [
        ("Palencia", "Madrid", Decimal("180")),
        ("Valladolid", "Burgos", Decimal("90")),
        ("Madrid", "Valencia", Decimal("300")),
        ("Sevilla", "Málaga", Decimal("150")),
        ("Bilbao", "Zaragoza", Decimal("240")),
    ],
)
def test_five_real_spanish_corridors_with_valhalla(
    origin: str, destination: str, min_distance_km: Decimal
) -> None:
    """5 corredores reales españoles contra PostGIS+Valhalla deben devolver desvíos coherentes."""
    with httpx.Client(base_url=API_URL, timeout=30.0) as client:
        resp = client.post(
            "/v1/fuel/optimize-route",
            json={
                "origin": origin,
                "destination": destination,
                "fuel_type": "G95E5",
                "liters_to_refuel": "45",
                "consumption_l_per_100km": "6.5",
                "corridor_radius_m": 4000,
            },
        )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("x-request-id")
    data = resp.json()

    assert data["degraded_mode"] is False
    assert data["source"] == "postgis+valhalla"
    assert Decimal(data["base_distance_km"]) >= min_distance_km
    assert Decimal(data["base_duration_min"]) > Decimal("30")
    assert data["best_stop"] is not None
    stops = data["stops"]
    assert 1 <= len(stops) <= 5

    net_costs = [Decimal(s["net_cost_eur"]) for s in stops]
    assert net_costs == sorted(net_costs)

    for stop in stops:
        assert Decimal(stop["extra_km"]) >= Decimal("0")
        assert Decimal(stop["extra_min"]) >= Decimal("0")
        price = Decimal(stop["price_eur_l"])
        assert Decimal("0.80") <= price <= Decimal("3.00")
        assert "maps.google.com" in stop["google_maps_url"] or (
            "www.google.com/maps" in stop["google_maps_url"]
        )


def test_opposite_carriageway_autovia_detour_trap_live() -> None:
    """Doble pasada con Valhalla penaliza el sentido contrario en la autovía A-31."""
    with httpx.Client(base_url=API_URL, timeout=30.0) as client:
        resp = client.post(
            "/v1/fuel/optimize-route",
            json={
                "origin": "38.955,-1.80",
                "destination": "38.875,-1.25",
                "fuel_type": "G95E5",
                "liters_to_refuel": "45",
                "consumption_l_per_100km": "6.5",
                "corridor_radius_m": 500,
            },
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["degraded_mode"] is False
    stops = data["stops"]
    assert len(stops) >= 2

    # Verificar que existen estaciones emparejadas en lados opuestos (< 350 m entre sí)
    # y que una presenta desvío mínimo mientras la del sentido opuesto sufre cambio de sentido.
    paired_penalties: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for i, a in enumerate(stops):
        for b in stops[i + 1 :]:
            sep_m = _haversine_m(float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"]))
            if sep_m <= 350.0:
                near, far = sorted(
                    [a, b],
                    key=lambda item: Decimal(item["extra_km"]),
                )
                paired_penalties.append((near, far))

    assert paired_penalties, f"No se encontró par en calzada opuesta en A-31: {stops}"
    near_stop, opposite_stop = paired_penalties[0]
    assert Decimal(near_stop["extra_km"]) <= Decimal("0.50")
    assert Decimal(opposite_stop["extra_km"]) >= Decimal("5.00")
    assert Decimal(near_stop["extra_km"]) * Decimal("10") < Decimal(opposite_stop["extra_km"])
    if Decimal(near_stop["price_eur_l"]) == Decimal(opposite_stop["price_eur_l"]):
        assert int(near_stop["rank"]) < int(opposite_stop["rank"])
        assert Decimal(near_stop["net_cost_eur"]) < Decimal(opposite_stop["net_cost_eur"])


def test_live_edge_cases_validation_headers_and_controlled_fallback() -> None:
    """Rutas fuera de España (422 limpio), corredor vacío (200), X-Request-ID y caída Valhalla."""
    custom_req_id = "integration-trace-001"
    with httpx.Client(base_url=API_URL, timeout=30.0) as client:
        # 1a. Coordenadas fuera de cobertura de tiles de España (París): 422 controlado sin 500.
        oob_resp = client.post(
            "/v1/fuel/optimize-route",
            headers={"X-Request-ID": custom_req_id},
            json={
                "origin": "48.8566,2.3522",
                "destination": "48.8606,2.3376",
                "fuel_type": "G95E5",
                "liters_to_refuel": "40",
            },
        )
        assert oob_resp.status_code == 422, oob_resp.text
        assert oob_resp.headers.get("x-request-id") == custom_req_id
        assert "detail" in oob_resp.json()
        assert "Traceback" not in oob_resp.text

        # 1b. Tramo corto dentro de España sin gasolineras en radio 500m: 200 con warnings.
        empty_resp = client.post(
            "/v1/fuel/optimize-route",
            headers={"X-Request-ID": custom_req_id},
            json={
                "origin": "41.325,-5.955",
                "destination": "41.335,-5.945",
                "fuel_type": "GLP",
                "liters_to_refuel": "40",
                "corridor_radius_m": 500,
            },
        )
        assert empty_resp.status_code == 200, empty_resp.text
        assert empty_resp.headers.get("x-request-id") == custom_req_id
        empty_data = empty_resp.json()
        assert empty_data["best_stop"] is None
        assert empty_data["stops"] == []
        assert empty_data["warnings"]

        # 2. Entradas inválidas -> 422 limpio con X-Request-ID.
        bad_payloads: list[dict[str, object]] = [
            {},
            {"origin": "Madrid", "destination": "Valencia", "liters_to_refuel": "-5"},
            {"origin": "Madrid", "destination": "Valencia", "fuel_type": "KEROSENE"},
            {"origin": "Madrid", "destination": "Valencia", "corridor_radius_m": 100},
        ]
        for bad in bad_payloads:
            bad_resp = client.post("/v1/fuel/optimize-route", json=bad)
            assert bad_resp.status_code == 422
            assert bad_resp.headers.get("x-request-id")

    # 3. Caída/timeout simulado de Valhalla en servidor FastAPI: HTTP controlado sin fuga interna.
    class _FailingValhalla:
        async def health(self) -> bool:
            return False

        async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
            raise FuelError("Valhalla timeout simulado tras reintentos")

        async def sources_to_targets(
            self, sources: list[GeoPoint], targets: list[GeoPoint]
        ) -> list[ValhallaMatrixEntry]:
            raise FuelError("Valhalla unreachable")

        async def route_with_fuel_stop(
            self, origin: GeoPoint, stop: GeoPoint, destination: GeoPoint
        ) -> ValhallaRouteSummary:
            raise FuelError("Valhalla unreachable")

    repo = InMemoryServerRepository()
    app = create_app(repo=repo, valhalla=_FailingValhalla(), geocoder=GeocoderService(repo))
    with TestClient(app) as client:
        fail_resp = client.post(
            "/v1/fuel/optimize-route",
            headers={"X-Request-ID": "valhalla-down-test"},
            json={
                "origin": "40.416775,-3.703790",
                "destination": "39.469907,-0.376288",
                "fuel_type": "G95E5",
                "liters_to_refuel": "40",
            },
        )
        assert fail_resp.status_code in {422, 502, 503}
        assert fail_resp.headers.get("x-request-id") == "valhalla-down-test"
        err_body = fail_resp.json()
        assert "detail" in err_body
        assert "Traceback" not in fail_resp.text


def test_live_cli_peseta_ruta_text_and_google_maps_url(tmp_path: Path) -> None:
    """peseta ruta con ORIGEN DESTINO y con URL de Google Maps contra 127.0.0.1:8010."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PESETA_API_URL": API_URL,
        "PESETA_DB_PATH": str(tmp_path / "live_cli.db"),
    }
    bin_path = str(ROOT_DIR / ".venv" / "bin" / "peseta")

    for args in (
        ["ruta", "Palencia", "Madrid", "--carburante", "G95E5", "--litros", "45", "--json"],
        ["ruta", "https://www.google.com/maps/dir/Palencia/Madrid", "--json"],
    ):
        proc = subprocess.run(
            [bin_path, *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        assert proc.returncode == 0, f"{args}: {proc.stderr}"
        assert proc.stderr == ""
        data = json.loads(proc.stdout)
        assert data["degraded_mode"] is False
        assert data["source"] == "postgis+valhalla"
        assert data["best_stop"] is not None


def test_live_tariffs_endpoints_and_cli_luz_gas(tmp_path: Path) -> None:
    """Verifica /v1/health, /v1/electricity/tariffs, /v1/gas/tariffs y CLI luz/gas reales."""
    with httpx.Client(base_url=API_URL, timeout=15.0) as client:
        r_health = client.get("/v1/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["electricity_tariffs_count"] >= 10
        assert h["gas_tariffs_count"] >= 10
        assert h["electricity_catalog_source"] in {"cnmc_live", "vps_lkg", "curated_fallback"}
        assert h["gas_catalog_source"] in {"cnmc_live", "vps_lkg", "curated_fallback"}
        assert "postgres://" not in r_health.text and "password" not in r_health.text.lower()

        r_elec = client.get("/v1/electricity/tariffs")
        assert r_elec.status_code == 200
        elec_body = r_elec.json()
        assert elec_body["offer_count"] == len(elec_body["tariffs"]) >= 10
        etag_e = r_elec.headers.get("ETag")
        assert etag_e
        assert (
            client.get("/v1/electricity/tariffs", headers={"If-None-Match": etag_e}).status_code
            == 304
        )

        r_gas = client.get("/v1/gas/tariffs", params={"peaje": "RL.2"})
        assert r_gas.status_code == 200
        gas_body = r_gas.json()
        assert gas_body["toll_filter"] == "RL2"
        assert gas_body["offer_count"] == len(gas_body["tariffs"]) >= 3
        etag_g = r_gas.headers.get("ETag")
        assert etag_g
        assert (
            client.get(
                "/v1/gas/tariffs",
                params={"peaje": "RL.2"},
                headers={"If-None-Match": etag_g},
            ).status_code
            == 304
        )

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PESETA_API_URL": API_URL,
        "PESETA_DB_PATH": str(tmp_path / "live_tariffs_cli.db"),
    }
    bin_path = str(ROOT_DIR / ".venv" / "bin" / "peseta")

    proc_luz = subprocess.run(
        [
            bin_path,
            "luz",
            "--kwh-p1",
            "100",
            "--kwh-p2",
            "100",
            "--kwh-p3",
            "150",
            "--dias",
            "30",
            "--top",
            "5",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc_luz.returncode == 0, proc_luz.stderr
    assert proc_luz.stderr == ""
    assert_no_pii(proc_luz.stdout, context="live luz cli")
    luz_data = json.loads(proc_luz.stdout)
    assert luz_data["catalog_source"] in {"cnmc_live", "vps_lkg"}
    assert len(luz_data["report"]["comparisons"]) <= 5

    proc_gas = subprocess.run(
        [bin_path, "gas", "--kwh", "1850", "--dias", "60", "--top", "5", "--json"],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc_gas.returncode == 0, proc_gas.stderr
    assert proc_gas.stderr == ""
    assert_no_pii(proc_gas.stdout, context="live gas cli")
    gas_data = json.loads(proc_gas.stdout)
    assert gas_data["degraded_mode"] is False
    assert gas_data["catalog_source"] in {"cnmc_live", "vps_lkg"}
    assert len(gas_data["comparisons"]) <= 5


def test_live_telco_catalog_endpoint_and_cli(tmp_path: Path) -> None:
    """Verifica /v1/telco/catalog (ETag/304), /v1/health y `peseta telco` contra el VPS."""
    with httpx.Client(base_url=API_URL, timeout=15.0) as client:
        r_health = client.get("/v1/health")
        assert r_health.status_code == 200
        assert r_health.json()["telco_offers_count"] >= 40

        r_cat = client.get("/v1/telco/catalog")
        assert r_cat.status_code == 200
        body = r_cat.json()
        assert body["offer_count"] == len(body["offers"]) >= 40
        assert body["catalog_source"] == "curated_fallback"
        etag = r_cat.headers.get("ETag")
        assert etag
        assert client.get("/v1/telco/catalog", headers={"If-None-Match": etag}).status_code == 304

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PESETA_API_URL": API_URL,
        "PESETA_DB_PATH": str(tmp_path / "live_telco_cli.db"),
    }
    bin_path = str(ROOT_DIR / ".venv" / "bin" / "peseta")
    proc = subprocess.run(
        [
            bin_path,
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,100",
            "--actual",
            "68",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert_no_pii(proc.stdout, context="live telco cli")
    data = json.loads(proc.stdout)
    assert data["degraded_mode"] is False
    assert data["source"].startswith("vps:/v1/telco/catalog")
    assert Decimal(str(data["annual_savings_eur"])) > Decimal("0")
