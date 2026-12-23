"""Tests de regresión UX (blind user audit) y fallback directo Valhalla público + Photon."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.miteco import MITECO_STATIONS_URLS, MitecoClient
from peseta_cli.clients.ree import ReePvpcClient
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization
from peseta_cli.storage import LocalDatabase
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel import FuelError
from peseta_core.privacy import assert_no_pii
from peseta_core.telco import TelcoOptimizationOutput

pytestmark = pytest.mark.unit


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    """Codifica pares (lat, lon) en formato polyline6 de Valhalla para tests offline."""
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


def _miteco_single_station_payload() -> dict[str, object]:
    return {
        "Fecha": "22/12/2026 12:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "V-101",
                "Rótulo": "ESTACION A62",
                "Municipio": "Dueñas",
                "Provincia": "Palencia",
                "Dirección": "A-62 km 96",
                "Horario": "L-D: 24H",
                "Latitud": "41,870000",
                "Longitud (WGS84)": "-4,540000",
                "Precio Gasolina 95 E5": "1,449",
            }
        ],
    }


def test_fuel_direct_valhalla_public_photon_and_miteco_cache(tmp_path: Path) -> None:
    """Sin PESETA_API_URL ni ORS_API_KEY usa Valhalla FOSSGIS (1 /route) + Photon + MITECO."""
    db = LocalDatabase(tmp_path / "valhalla_pub.db")
    valhalla_calls: list[httpx.Request] = []
    miteco_calls = 0

    def photon_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("User-Agent", "").startswith("peseta-cli/")
        assert request.url.params.get("bbox") == "-18.5,27.5,4.5,43.9"
        q = request.url.params["q"].lower()
        if "palencia" in q:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-4.5288, 42.0096]},
                            "properties": {
                                "name": "Palencia",
                                "state": "Castilla y León",
                                "countrycode": "ES",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "geometry": {"coordinates": [-3.7038, 40.4168]},
                        "properties": {
                            "name": "Madrid",
                            "state": "Comunidad de Madrid",
                            "countrycode": "ES",
                        },
                    }
                ]
            },
        )

    encoded_shape = _encode_polyline6([(42.0096, -4.5288), (41.8700, -4.5400), (40.4168, -3.7038)])

    def valhalla_handler(request: httpx.Request) -> httpx.Response:
        valhalla_calls.append(request)
        assert request.url.path == "/route"
        assert request.headers.get("X-Client-Id") == "peseta-cli"
        assert request.headers.get("User-Agent", "").startswith("peseta-cli/")
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 260.54, "time": 9489.0, "has_ferry": False},
                    "legs": [{"summary": {"has_ferry": False}, "shape": encoded_shape}],
                }
            },
        )

    def miteco_handler(request: httpx.Request) -> httpx.Response:
        nonlocal miteco_calls
        miteco_calls += 1
        return httpx.Response(200, json=_miteco_single_station_payload())

    photon_client = httpx.Client(transport=httpx.MockTransport(photon_handler))
    valhalla_client = httpx.Client(transport=httpx.MockTransport(valhalla_handler))
    miteco = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(miteco_handler)),
    )

    b1 = run_fuel_optimization(
        origin="Palencia",
        destination="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
        db=db,
        ors_api_key="",
        miteco_client=miteco,
        valhalla_url="https://valhalla1.openstreetmap.de",
        valhalla_http_client=valhalla_client,
        geocoder_url="https://photon.komoot.io/api",
        geocoder_http_client=photon_client,
    )
    assert len(valhalla_calls) == 1
    assert miteco_calls >= 1
    calls_after_b1 = miteco_calls
    assert b1.result.degraded_mode is False
    assert b1.result.source == "local:valhalla_public+miteco_provincial"
    assert b1.result.best_stop is not None
    assert b1.result.best_stop.station_id == "V-101"
    assert any("OpenStreetMap contributors" in a for a in b1.result.assumptions)
    assert any("valhalla1.openstreetmap.de" in w for w in b1.result.warnings)
    assert_no_pii(b1.result.model_dump_json(), context="valhalla direct local")

    b2 = run_fuel_optimization(
        origin="Palencia",
        destination="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
        db=db,
        ors_api_key="",
        miteco_client=miteco,
        valhalla_url="https://valhalla1.openstreetmap.de",
        valhalla_http_client=valhalla_client,
        geocoder_url="https://photon.komoot.io/api",
        geocoder_http_client=photon_client,
    )
    assert len(valhalla_calls) == 1
    assert miteco_calls == calls_after_b1
    assert b2.result.source == "local:valhalla_public+sqlite_cache:miteco_provincial"


def test_fuel_valhalla_direct_rejects_ferry_and_http_400(tmp_path: Path) -> None:
    """Ruta con ferry o HTTP 400 en Valhalla directo lanza FuelError claro."""
    db = LocalDatabase(tmp_path / "valhalla_ferry.db")
    shape = _encode_polyline6([(40.4168, -3.7038), (39.5696, 2.6502)])

    def ferry_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trip": {
                    "summary": {"length": 620.0, "time": 28000.0, "has_ferry": True},
                    "legs": [{"summary": {"has_ferry": True}, "shape": shape}],
                }
            },
        )

    def http_400_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "No path could be found"})

    miteco = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=_miteco_single_station_payload())
            )
        ),
    )

    for handler in (ferry_handler, http_400_handler):
        with pytest.raises(FuelError, match=r"ferry|carretera"):
            run_fuel_optimization(
                origin="40.4168,-3.7038",
                destination="39.5696,2.6502",
                db=db,
                ors_api_key="",
                miteco_client=miteco,
                valhalla_url="https://valhalla1.openstreetmap.de",
                valhalla_http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            )


def test_miteco_empty_200_fails_over_to_mirror(tmp_path: Path) -> None:
    """HTTP 200 con ListaEESSPrecio: [] se rechaza y activa failover al espejo secundario."""
    db = LocalDatabase(tmp_path / "miteco_empty.db")
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "energia.serviciosmin.gob.es":
            return httpx.Response(200, json={"Fecha": "22/12/2026 12:00:00", "ListaEESSPrecio": []})
        return httpx.Response(200, json=_miteco_single_station_payload())

    client = MitecoClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        urls=MITECO_STATIONS_URLS,
    )
    res = client.fetch_stations(offline=False, now_utc=datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    assert hosts == ["energia.serviciosmin.gob.es", "sedeaplicaciones.minetur.gob.es"]
    assert res.source == "miteco_direct"
    assert len(res.stations) == 1
    assert any("espejo oficial" in w for w in res.warnings)


def test_telco_dual_network_excludes_digi_convergent_without_movistar() -> None:
    """Excluir movistar o filtrar --red sin movistar descarta Digi convergente (móvil Movistar)."""
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})

    res_excl = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25,10",
            "--sin-fijo",
            "--solo-un-operador",
            "--excluir-red",
            "movistar",
            "--actual",
            "68",
            "--top",
            "10",
            "--json",
            "--no-input",
        ],
    )
    assert res_excl.exit_code == 0, res_excl.output
    out_excl = TelcoOptimizationOutput.model_validate_json(res_excl.stdout)
    assert all("Digi" not in combo.operators for combo in out_excl.top_combinations)
    assert all("Movistar" not in combo.operators for combo in out_excl.top_combinations)
    assert all("O2" not in combo.operators for combo in out_excl.top_combinations)
    assert out_excl.best_overall.primary_operator in {
        "Finetwork",
        "Lowi",
        "Simyo",
        "Pepephone",
        "Lemmon",
        "Suop",
        "Hits",
    }

    res_inc = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50,25,10",
            "--sin-fijo",
            "--solo-un-operador",
            "--red",
            "orange,vodafone,masorange,digi",
            "--top",
            "10",
            "--json",
            "--no-input",
        ],
    )
    assert res_inc.exit_code == 0, res_inc.output
    out_inc = TelcoOptimizationOutput.model_validate_json(res_inc.stdout)
    assert all("Digi" not in combo.operators for combo in out_inc.top_combinations)

    res_fiber_only = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "0",
            "--sin-fijo",
            "--red",
            "digi",
            "--json",
            "--no-input",
        ],
    )
    assert res_fiber_only.exit_code == 0, res_fiber_only.output
    out_fiber = TelcoOptimizationOutput.model_validate_json(res_fiber_only.stdout)
    assert out_fiber.best_overall.primary_operator == "Digi"

    res_conflict = runner.invoke(
        app,
        ["telco", "--red", "movistar", "--excluir-red", "movistar", "--json"],
    )
    assert res_conflict.exit_code == 2


def test_seguros_baja_neutral_insurer_fecha_aviso_and_clean_usage() -> None:
    """seguros baja usa placeholder neutral, eleva art. 22.3 LCS y limpia usage del subcomando."""
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})

    import re

    res_help = runner.invoke(app, ["seguros", "baja", "--help"])
    assert res_help.exit_code == 0
    plain_help = re.sub(r"\x1b\[[0-9;]*m", "", res_help.stdout)
    assert "[pdf_actual]" not in plain_help
    assert "Usage: peseta seguros baja" in plain_help

    res_json = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--vencimiento",
            "2027-01-15",
            "--fecha-referencia",
            "2026-12-22",
            "--fecha-aviso",
            "2026-12-22",
            "--json",
        ],
    )
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.stdout)
    assert payload["insurer"] == "[NOMBRE_ASEGURADORA]"
    assert "Aseguradora Demo S.A." not in payload["letter_markdown"]
    assert payload["window_status"] == "fuera_de_plazo"
    assert payload["notice_date"] == "2026-12-22"
    assert payload["insurer_notice_breach"] is True
    assert any("INCUMPLIMIENTO ART. 22.3 LCS" in w for w in payload["warnings"])
    assert "art. 22.3 Ley 50/1980, LCS" in payload["letter_markdown"]
    assert "**artículo 22.3 de la Ley 50/1980" in payload["letter_markdown"]


def test_electricity_manual_without_cp_hides_default_28013_and_deduplicates_pvpc_warning(
    tmp_path: Path,
) -> None:
    """Sin --cp explícito muestra Península/Baleares y evita doble aviso PVPC."""
    db = LocalDatabase(tmp_path / "elec_manual.db")

    def ok_ree(request: httpx.Request) -> httpx.Response:
        s_day = date.fromisoformat(request.url.params["start_date"][:10])
        e_day = date.fromisoformat(request.url.params["end_date"][:10])
        values: list[dict[str, object]] = []
        cur = s_day
        while cur <= e_day:
            for dt in hours_in_local_day(cur, MADRID_TZ):
                values.append({"value": 120.0, "datetime": dt.isoformat()})
            cur += timedelta(days=1)
        return httpx.Response(
            200,
            json={"included": [{"id": "1001", "attributes": {"title": "PVPC", "values": values}}]},
        )

    ree = ReePvpcClient(db=db, http_client=httpx.Client(transport=httpx.MockTransport(ok_ree)))
    bundle = run_electricity_simulation(
        kwh_p1=Decimal("85"),
        kwh_p2=Decimal("95"),
        kwh_p3=Decimal("140"),
        billing_days=30,
        power_p1_kw=Decimal("3.45"),
        power_p2_kw=Decimal("3.45"),
        territorio="peninsula",
        offline=True,
        db=db,
        ree_client=ree,
    )
    assert "28013" not in bundle.profile_label
    assert "Península/Baleares" in bundle.profile_label
    pvpc_warnings = [w for w in bundle.output.warnings if w.startswith("PVPC ")]
    assert len(pvpc_warnings) <= 1


def test_project_miteco_stations_on_corridor_scales_with_11400_stations() -> None:
    """Proyectar 11.400 estaciones sobre 3.000 puntos tarda < 1.0 s y acierta el corredor."""
    import time

    from peseta_cli.clients.miteco import MitecoStation
    from peseta_cli.services.fuel import _project_miteco_stations_on_corridor
    from peseta_core.fuel import FuelRouteRequest

    n_pts = 3000
    polyline = [
        (
            42.0096 + (40.4168 - 42.0096) * (i / (n_pts - 1)),
            -4.5288 + (-3.7038 + 4.5288) * (i / (n_pts - 1)),
        )
        for i in range(n_pts)
    ]
    mid_lat, mid_lon = polyline[n_pts // 2]
    stations: list[object] = [
        MitecoStation(
            station_id=f"OUT-{i}",
            rotulo="LEJOS",
            municipality="Otra",
            province="Otra",
            lat=37.0 + (i % 100) * 0.01,
            lon=-6.0 + (i // 100) * 0.01,
            prices={"G95E5": Decimal("1.499")},
        )
        for i in range(11_399)
    ]
    stations.append(
        MitecoStation(
            station_id="TARGET-MID",
            rotulo="ESTACION CORREDOR",
            municipality="Medina",
            province="Valladolid",
            lat=mid_lat + 0.002,
            lon=mid_lon,
            prices={"G95E5": Decimal("1.419")},
        )
    )
    req = FuelRouteRequest(
        origin="Palencia",
        destination="Madrid",
        fuel_type="G95E5",
        liters_to_refuel=Decimal("45"),
    )
    t0 = time.perf_counter()
    cands = _project_miteco_stations_on_corridor(
        request=req,
        stations=stations,
        polyline=polyline,
        dist_km=Decimal("259.26"),
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"Proyección demasiado lenta: {elapsed:.2f}s"
    assert [c.station_id for c in cands] == ["TARGET-MID"]
    assert Decimal("0.45") <= cands[0].route_progress <= Decimal("0.55")


def test_mcp_7_tools_parity_manual_elec_qr_gas_5g_telco_and_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Las 10 tools MCP cubren luz manual/filtros, gas QR, 5G telco, baja 22.3 y perfil."""
    import asyncio

    from peseta_cli.mcp import create_mcp_server

    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mcp_parity.db"))

    async def _exercise() -> None:
        server = create_mcp_server()
        tools = await server.list_tools()
        assert len(tools) == 12

        # 1. Luz manual en MCP (offline sin llamar a REE)
        elec_manual = await server.call_tool(
            "simulate_electricity_20td",
            {
                "kwh_p1": 85.0,
                "kwh_p2": 95.0,
                "kwh_p3": 140.0,
                "billing_days": 30,
                "power_p1_kw": 3.45,
                "power_p2_kw": 3.45,
                "territory": "peninsula",
                "offline": True,
            },
        )
        assert not elec_manual.is_error
        elec_m_data = json.loads(elec_manual.content[0].text)["data"]  # type: ignore[union-attr]
        assert elec_m_data["territory"] == "PENINSULA_BALEARES"

        # 2. Luz QR Canarias + bono social + sin permanencia
        qr_url = (
            "https://comparador.cnmc.gob.es/comparador/QRE?"
            "cups=ES0031000000000707LY&cp=35001&tarifa=2.0TD&"
            "iniF=2026-10-01&finF=2026-10-31&pP1=4.6&pP2=4.6&"
            "cfP1=110.00&cfP2=125.00&cfP3=180.00&al=0.80&bs=1&imp=85.40"
        )
        elec_qr = await server.call_tool(
            "simulate_electricity_20td",
            {
                "qr_input": qr_url,
                "territory": "canarias",
                "bono_social": "vulnerable",
                "no_permanence_only": True,
                "offline": True,
            },
        )
        assert not elec_qr.is_error
        qr_raw = elec_qr.content[0].text  # type: ignore[union-attr]
        assert "ES0031000000000707LY" not in qr_raw
        qr_data = json.loads(qr_raw)["data"]
        assert qr_data["cups_masked"] == "ES00...07LY"
        assert qr_data["territory"] == "CANARIAS"
        assert all(c["permanence_months"] == 0 for c in qr_data["report"]["comparisons"])

        # 3. Gas QR con discrepancia RL1/RL2 y aviso único
        gas_qr = (
            "https://comparador.cnmc.gob.es/comparador/QRG?"
            "cups=ES0031000000000707LY&cp=34001&p=RL1&"
            "iniF=2026-10-01&finF=2026-11-30&cf=1900.00&imp=168.50"
        )
        gas_res = await server.call_tool(
            "simulate_gas_tur",
            {"qr_input": gas_qr, "offline": True},
        )
        assert not gas_res.is_error
        gas_env = json.loads(gas_res.content[0].text)  # type: ignore[union-attr]
        toll_warns = [w for w in gas_env["warnings"] if "peaje" in w.lower()]
        assert len(toll_warns) == 1, gas_env["warnings"]
        assert "--current-eur" not in json.dumps(gas_env)

        # 4. Telco con requires_5g=True
        telco_res = await server.call_tool(
            "optimize_telco_bundle",
            {
                "min_fiber_mbps": 1000,
                "mobile_lines": "ilimitada,100,50,20",
                "needs_landline": True,
                "requires_5g": True,
                "no_permanence_only": True,
                "include_promos": True,
                "offline": True,
            },
        )
        assert not telco_res.is_error
        telco_data = json.loads(telco_res.content[0].text)["data"]  # type: ignore[union-attr]
        assert telco_data["request"]["requires_5g"] is True

        # 5. Nueva tool generate_cancellation_letter art. 22.3 LCS
        cancel_res = await server.call_tool(
            "generate_cancellation_letter",
            {
                "expiry_date": "2027-01-15",
                "reference_date": "2026-12-22",
                "notice_date": "2026-12-22",
                "insurer": "Mapfre",
                "reason": "Subida de prima del 14%",
            },
        )
        assert not cancel_res.is_error
        cancel_raw = cancel_res.content[0].text  # type: ignore[union-attr]
        assert_no_pii(cancel_raw, context="mcp cancellation")
        cancel_env = json.loads(cancel_raw)
        assert cancel_env["data"]["insurer_notice_breach"] is True
        assert len(cancel_env["warnings"]) == 1
        assert "INCUMPLIMIENTO ART. 22.3 LCS" in cancel_env["warnings"][0]
        assert "art. 22.3 Ley 50/1980, LCS" in cancel_env["data"]["letter_markdown"]

    asyncio.run(_exercise())


def test_cli_polish_conflicts_deduped_warnings_and_tui_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida conflictos raíz --demo --json, errores limpios telco, avisos únicos y --tui."""
    from peseta_core.insurance.models import (
        CoverageItem,
        GroundedField,
        InsurancePolicyExtracted,
        PolicyGeneralConditions,
        PolicyParticularConditions,
    )

    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})

    # 1. peseta --demo --json en TTY simulada -> exit 2 CONFLICTING_OPTIONS
    monkeypatch.setattr("peseta_cli.cli._stdin_is_tty", lambda: True)
    root_conflict = runner.invoke(app, ["--demo", "--json"])
    assert root_conflict.exit_code == 2
    assert root_conflict.stdout == ""
    assert json.loads(root_conflict.stderr)["error"]["code"] == "CONFLICTING_OPTIONS"

    # 2. telco conflicto sin dump crudo Pydantic
    telco_conflict = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50",
            "--red",
            "movistar",
            "--excluir-red",
            "movistar",
        ],
    )
    assert telco_conflict.exit_code == 2
    assert "errors.pydantic.dev" not in telco_conflict.stderr
    assert "input_value" not in telco_conflict.stderr
    assert "movistar" in telco_conflict.stderr

    # 3. telco resumen muestra 5G, sin permanencia y promos
    telco_ok = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "1000",
            "--moviles",
            "50",
            "--5g",
            "--sin-permanencia",
            "--incluir-promos",
        ],
    )
    assert telco_ok.exit_code == 0, telco_ok.output
    telco_out = " ".join(telco_ok.stdout.replace("│", " ").split())
    assert "5G" in telco_out
    assert "sin permanencia" in telco_out
    assert "con promos" in telco_out

    # 4. gas QR con discrepancia RL1/RL2 -> 1 solo aviso y sin --current-eur
    gas_qr = (
        "https://comparador.cnmc.gob.es/comparador/QRG?"
        "cups=ES0031000000000707LY&cp=34001&p=RL1&"
        "iniF=2026-10-01&finF=2026-11-30&cf=1900.00&imp=168.50"
    )
    gas_res = runner.invoke(app, ["gas", gas_qr, "--offline"])
    assert gas_res.exit_code == 0, gas_res.output
    assert "--current-eur" not in gas_res.stdout
    assert gas_res.stdout.count("Posible peaje") == 1

    # 5. seguros comparar --fecha-aviso no duplica la alerta art. 22.3 LCS en salida humana
    prev = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Mapfre",
            product_name="Auto 2026",
            line_of_business="AUTO",
            annual_premium_eur=GroundedField(
                value=Decimal("520.00"), source_quote="520,00 EUR", page_number=1
            ),
            expiry_date=GroundedField(
                value=date(2027, 1, 15), source_quote="15/01/2027", page_number=1
            ),
            coverages=[
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    source_quote="Lunas incluidas",
                    page_number=1,
                )
            ],
        ),
        general_conditions=PolicyGeneralConditions(),
    )
    curr = prev.model_copy(
        update={
            "particular_conditions": prev.particular_conditions.model_copy(
                update={
                    "annual_premium_eur": GroundedField(
                        value=Decimal("592.80"), source_quote="592,80 EUR", page_number=1
                    ),
                    "expiry_date": GroundedField(
                        value=date(2028, 1, 15), source_quote="15/01/2028", page_number=1
                    ),
                }
            )
        }
    )
    p_file = tmp_path / "prev.json"
    c_file = tmp_path / "curr.json"
    p_file.write_text(prev.model_dump_json(), encoding="utf-8")
    c_file.write_text(curr.model_dump_json(), encoding="utf-8")
    cmp_res = runner.invoke(
        app,
        [
            "seguros",
            "comparar",
            str(p_file),
            str(c_file),
            "--fecha-referencia",
            "2026-12-22",
            "--fecha-aviso",
            "2026-12-22",
        ],
    )
    assert cmp_res.exit_code == 0, cmp_res.output
    assert cmp_res.stdout.count("ALERTA ART. 22.3 LCS") == 1
    assert (
        cmp_res.stdout.count("aviso de la aseguradora") == 0 or cmp_res.stdout.count("Aviso:") == 0
    )

    # 6. JSON de póliza inválido expone el campo fallido sin filtrar el valor crudo
    bad_payload = prev.model_dump(mode="json")
    bad_payload["particular_conditions"]["coverages"][0]["deductible_eur"] = "120.00"
    bad_file = tmp_path / "bad_policy.json"
    bad_file.write_text(json.dumps(bad_payload), encoding="utf-8")
    bad_cmp = runner.invoke(app, ["seguros", "comparar", str(bad_file), str(c_file)])
    assert bad_cmp.exit_code == 2
    assert "particular_conditions.coverages.0.deductible_eur" in bad_cmp.stderr
    assert "120.00" not in bad_cmp.stderr

    # 7. Guards --tui y --json --tui en telco, seguros comparar y seguros baja
    monkeypatch.setattr("peseta_cli.cli._stdin_is_tty", lambda: False)
    for args in (
        ["telco", "--demo", "--tui"],
        ["seguros", "comparar", "--demo", "--tui"],
        ["seguros", "baja", "--vencimiento", "2027-06-30", "--tui"],
    ):
        r_nontty = runner.invoke(app, args)
        assert r_nontty.exit_code == 2, f"{args}: {r_nontty.output}"
        r_conf = runner.invoke(app, [*args, "--json"])
        assert r_conf.exit_code == 2, f"{args} --json: {r_conf.output}"
        assert json.loads(r_conf.stderr)["error"]["code"] == "CONFLICTING_OPTIONS"


def test_tui_pilot_layout_parity_and_compact_qr() -> None:
    """TUI 120x36: Telco compacto, QR corto, cabecera real, renovación y carta de baja."""
    import asyncio

    from textual.widgets import Static

    from peseta_cli.services.fuel import render_qr_unicode
    from peseta_cli.services.insurance import (
        run_insurance_cancellation_letter,
        run_insurance_renewal_comparison,
    )
    from peseta_cli.services.telco import run_telco_optimization
    from peseta_cli.tui.app import PesetaApp, QrModalScreen

    qr_text = render_qr_unicode(
        "https://www.google.com/maps/dir/?api=1&origin=Madrid&destination=Valencia&waypoints=40.0,-2.0"
    )
    qr_lines = qr_text.splitlines()
    assert len(qr_lines) <= 24, f"QR demasiado alto ({len(qr_lines)} líneas)"

    async def _exercise() -> None:
        # Demo 120x36: etiquetas en español, altura KPI Telco = 5 y modal QR completo ('m')
        app_demo = PesetaApp(demo=True)
        async with app_demo.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert "Sesión vacía" not in app_demo.sub_title
            summary = str(app_demo.query_one("#global-summary-bar", Static).render())
            assert len(summary) <= 116, f"Barra global demasiado ancha ({len(summary)}): {summary}"
            assert summary.endswith("? Ayuda")
            telco_kpi_row = app_demo.query_one("#telco-kpi-row")
            assert telco_kpi_row.styles.height is not None
            assert telco_kpi_row.styles.height.value == 5

            await pilot.press("2")
            await pilot.pause()
            qr_panel = str(app_demo.query_one("#fuel-qr-panel", Static).render())
            assert "tecla 'm'" in qr_panel
            await pilot.press("m")
            await pilot.pause()
            assert isinstance(app_demo.screen, QrModalScreen)
            dlg = app_demo.screen.query_one("#qr-dialog")
            qr_body_widget = app_demo.screen.query_one("#qr-modal-body", Static)
            assert dlg.region.width >= 44 and dlg.region.height >= 24, (
                f"Modal QR colapsado: {dlg.region}"
            )
            assert qr_body_widget.region.width >= 40 and qr_body_widget.region.height >= 22, (
                f"Body QR colapsado: {qr_body_widget.region}"
            )
            qr_modal_body = str(qr_body_widget.render())
            assert any(ch in qr_modal_body for ch in ("█", "▄", "▀"))
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app_demo.screen, QrModalScreen)

        # Telco live directo
        telco_out = run_telco_optimization(demo=True)
        app_telco = PesetaApp(telco_output=telco_out, initial_tab="tab-telco")
        async with app_telco.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert "Sesión vacía" not in app_telco.sub_title
            assert "Telco:" in app_telco.sub_title

        # Renovación en pestaña Seguros
        ren_res = run_insurance_renewal_comparison(demo=True)
        app_ren = PesetaApp(renewal_result=ren_res, initial_tab="tab-insurance")
        async with app_ren.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert "Renovación:" in app_ren.sub_title

        # Carta de baja art. 22.3 LCS en pestaña Seguros
        cancel_res, _ = run_insurance_cancellation_letter(
            insurer="Mapfre",
            ramo="auto",
            expiry_date=date(2027, 1, 15),
            reference_date=date(2026, 12, 22),
            notice_date=date(2026, 12, 22),
        )
        app_cancel = PesetaApp(cancellation_result=cancel_res, initial_tab="tab-insurance")
        async with app_cancel.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert "Baja art. 22 LCS: Mapfre" in app_cancel.sub_title
            cancel_letter = str(app_cancel.query_one("#ins-detail-panel", Static).render())
            cancel_side = str(app_cancel.query_one("#ins-exclusions-panel", Static).render())
            assert "[LOCALIDAD]" in cancel_letter
            assert "[NUMERO_DE_POLIZA]" in cancel_letter
            assert "[NOMBRE Y APELLIDOS]" in cancel_letter
            assert "[NOMBRE Y APELLIDOS]" in cancel_side
            assert "[DNI/NIE]" in cancel_side

    asyncio.run(_exercise())
