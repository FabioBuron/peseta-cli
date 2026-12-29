"""Tests unitarios y E2E simulado para resiliencia en sandboxes cloud (v0.7.3)."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.bde import BdeEuriborClient
from peseta_cli.clients.cnmc import CnmcPublicClient
from peseta_cli.clients.mirror import (
    BDE_MIRROR_URL,
    CNMC_MIRROR_URL,
    MITECO_MIRROR_URL,
    PVPC_MIRROR_URL,
    download_mirror_json,
    validate_mirror_url,
)
from peseta_cli.clients.miteco import MitecoClient
from peseta_cli.clients.ree import ReePvpcClient
from peseta_cli.mcp.server import (
    compare_heating_systems as mcp_compare_heating,
)
from peseta_cli.mcp.server import (
    simulate_mortgage_prepayment as mcp_simulate_prepayment,
)
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.services.gas import run_gas_simulation, run_heating_comparison
from peseta_cli.services.mortgage import run_mortgage_prepayment
from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import load_curated_catalog, load_curated_gas_catalog
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.fuel import (
    FuelError,
    resolve_spain_place_offline,
)
from peseta_core.gas import (
    HeatingComparisonOutput,
    compare_heating_systems,
    normalize_heating_system,
)
from peseta_core.mortgage import MortgageError
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit


def _dns_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)


def _sample_miteco_payload() -> dict[str, Any]:
    return {
        "Fecha": "28/12/2026 06:15:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "1001",
                "Rótulo": "PLENERGY",
                "Municipio": "Tarancón",
                "Provincia": "CUENCA",
                "Dirección": "AUTOVIA A-3 KM 82",
                "Margen": "D",
                "Horario": "L-D: 24H",
                "Latitud": "40,011000",
                "Longitud (WGS84)": "-3,005000",
                "Precio Gasolina 95 E5": "1,239",
                "Precio Gasoleo A": "1,199",
            },
            {
                "IDEESS": "1002",
                "Rótulo": "BALLENOIL",
                "Municipio": "Cuenca",
                "Provincia": "CUENCA",
                "Dirección": "POLIGONO INDUSTRIAL",
                "Margen": "N",
                "Horario": "L-D: 24H",
                "Latitud": "40,059222",
                "Longitud (WGS84)": "-2,138750",
                "Precio Gasolina 95 E5": "1,249",
                "Precio Gasoleo A": "1,219",
            },
            {
                "IDEESS": "1003",
                "Rótulo": "REPSOL",
                "Municipio": "Madrid",
                "Provincia": "MADRID",
                "Dirección": "AVENIDA DE TEST 10",
                "Margen": "N",
                "Horario": "L-D: 24H",
                "Latitud": "40,418000",
                "Longitud (WGS84)": "-3,700000",
                "Precio Gasolina 95 E5": "1,529",
                "Precio Gasoleo A": "1,479",
            },
        ],
    }


def _sample_cnmc_offers() -> list[dict[str, Any]]:
    offers: list[dict[str, Any]] = []
    for idx in range(6):
        offers.append(
            {
                "tipoOferta": "Electricidad",
                "estado": "activa",
                "nombreMarca": f"MarketerE{idx}",
                "nombreOferta": f"Luz {idx}",
                "fechaDesde": "2026-12-01",
                "electricidad": {
                    "tipoPlanElectricidad": "LIBRE",
                    "potenciaContratadaMaxima": "15",
                    "permanenciaElec": False,
                    "energiaVerde": True,
                },
                "periodos": [
                    {
                        "fechaHasta": "2027-12-31",
                        "preciofijo": "0",
                        "franjasElectricidad": [
                            {"refParams": "1HORAPUNTA", "precio": {"potencia": "28.50"}},
                            {"refParams": "2HORAVALLE", "precio": {"potencia": "4.20"}},
                            {"refParams": "3HORAPUNTA", "precio": {"energia": f"0.1{idx + 2}"}},
                            {"refParams": "4HORALLANO", "precio": {"energia": "0.11"}},
                            {"refParams": "5HORAVALLE", "precio": {"energia": "0.08"}},
                        ],
                    }
                ],
            }
        )
    for idx in range(4):
        offers.append(
            {
                "tipoOferta": "Gas",
                "estado": "activa",
                "nombreMarca": f"MarketerG{idx}",
                "nombreOferta": f"Gas RL2 {idx}",
                "fechaDesde": "2026-12-01",
                "descripcion": f"Término fijo: 7,50 €/mes. Término variable: 0,06{idx} €/kWh.",
                "gas": {
                    "tipoPlanGas": "fija",
                    "consumoGasMinimo": "5001",
                    "consumoGasMaximo": "15000",
                    "permanenciaGas": False,
                },
            }
        )
    return offers


def _sample_cnmc_params() -> list[dict[str, str]]:
    return [
        {"nombre": "TUR1f", "valor": "4.01"},
        {"nombre": "TUR1g", "valor": "0.045"},
        {"nombre": "TUR2f", "valor": "6.02"},
        {"nombre": "TUR2g", "valor": "0.043"},
        {"nombre": "TUR3f", "valor": "12.50"},
        {"nombre": "TUR3g", "valor": "0.042"},
    ]


def _sample_bde_csv() -> bytes:
    lines = [
        '"CÓDIGO DE LA SERIE",D_DNBAA572,D_DNBAF172',
        '"DESCRIPCIÓN DE LA SERIE",STR,Euríbor 12 meses',
        "15 NOV 2026,2.400,3.250",
        "30 NOV 2026,2.410,3.350",
        "21 DIC 2026,2.440,3.400",
    ]
    return "\n".join(lines).encode("utf-8")


def _sample_pvpc_geos(start_day: date, end_day: date) -> dict[str, list[list[Any]]]:
    rows: list[list[Any]] = []
    cur = start_day
    while cur <= end_day:
        for dt in hours_in_local_day(cur, MADRID_TZ):
            rows.append([dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), 118.5])
        cur += timedelta(days=1)
    return {"8741": rows}


def _gz_json(payload: dict[str, Any]) -> bytes:
    return gzip.compress(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )


def test_offline_places_lookup_and_photon_fallback_without_caching(tmp_path: Path) -> None:
    mad = resolve_spain_place_offline("Madrid, España")
    assert mad is not None and 40.3 < mad.lat < 40.5 and -3.8 < mad.lon < -3.6
    val = resolve_spain_place_offline("València")
    assert val is not None and val.label == "Valencia"
    tar = resolve_spain_place_offline("tarancon")
    assert tar is not None and tar.label == "Tarancón"
    cp = resolve_spain_place_offline("47001")
    assert cp is not None and cp.label == "Valladolid"
    don = resolve_spain_place_offline("Donostia / San Sebastián")
    assert don is not None and don.label == "San Sebastián"
    assert resolve_spain_place_offline("CiudadInexistenteXYZ99") is None

    db = LocalDatabase(tmp_path / "places.db")
    miteco_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "miteco_official_snapshot",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "station_count": 3,
            **_sample_miteco_payload(),
        }
    )
    with (
        httpx.Client(transport=httpx.MockTransport(_dns_error)) as dns_client,
        httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=miteco_gz))
        ) as mir_client,
    ):
        mc = MitecoClient(db=db, http_client=dns_client, mirror_http_client=mir_client)
        bundle = run_nearby_fuel(
            location_query="Cuenca",
            fuel_type="G95E5",
            radius_km=Decimal("10"),
            db=db,
            geocoder_http_client=dns_client,
            miteco_client=mc,
        )
    assert bundle.result.best_stop is not None
    assert bundle.result.best_stop.rotulo == "BALLENOIL"
    assert any("referencia local" in w for w in bundle.result.warnings)
    # Coordenada aproximada offline NO debe contaminar la caché SQLite de geocodificación.
    assert db.get_cached_geocode("Cuenca") is None


def test_geodesic_route_fallback_corridor_roundtrip_and_cross_sea_guard(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "route.db")
    miteco_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "miteco_official_snapshot",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "station_count": 3,
            **_sample_miteco_payload(),
        }
    )
    with (
        httpx.Client(transport=httpx.MockTransport(_dns_error)) as dns_client,
        httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=miteco_gz))
        ) as mir_client,
    ):
        mc = MitecoClient(db=db, http_client=dns_client, mirror_http_client=mir_client)
        bundle = run_fuel_optimization(
            origin="Madrid",
            destination="Cuenca",
            fuel_type="G95E5",
            liters_to_refuel=Decimal("40"),
            db=db,
            geocoder_http_client=dns_client,
            valhalla_http_client=dns_client,
            miteco_client=mc,
            verify_detour=True,
        )
        res = bundle.result
        assert res.degraded_mode is True
        assert res.source == "local:geodesic_fallback+mirror:github_miteco_snapshot"
        assert res.has_toll is None
        assert res.best_stop is not None
        assert res.best_stop.rotulo in {"PLENERGY", "BALLENOIL"}
        assert res.google_maps_itinerary_url and "google.com/maps" in res.google_maps_itinerary_url
        assert res.apple_maps_itinerary_url and "maps.apple.com" in res.apple_maps_itinerary_url
        assert res.degraded_reason and "geodésico" in res.degraded_reason
        assert any("geodésico" in w for w in res.warnings)
        assert_no_pii(res.model_dump_json(), context="geodesic fallback route")

        # Ida y vuelta geodésica
        rt_bundle = run_fuel_optimization(
            origin="Madrid",
            destination="Cuenca",
            fuel_type="G95E5",
            round_trip=True,
            db=db,
            geocoder_http_client=dns_client,
            valhalla_http_client=dns_client,
            miteco_client=mc,
        )
        assert rt_bundle.result.degraded_mode is True
        assert rt_bundle.result.round_trip is True
        assert rt_bundle.result.base_distance_km > res.base_distance_km * Decimal("1.9")

        # Cruce marítimo Madrid -> Palma debe fallar limpiamente sin inventar ruta.
        with pytest.raises(FuelError, match=r"ferry|carretera"):
            run_fuel_optimization(
                origin="Madrid",
                destination="Palma",
                db=db,
                geocoder_http_client=dns_client,
                valhalla_http_client=dns_client,
                miteco_client=mc,
            )


def test_mirror_security_guards_and_ree_cnmc_bde_roundtrips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for bad in (
        "http://github.com/a/b.json",
        "https://evil.example/a.json",
        "https://user:pass@github.com/a.json",
        "https://github.com:8443/a.json",
    ):
        with pytest.raises(ValueError):
            validate_mirror_url(bad)
    assert validate_mirror_url(MITECO_MIRROR_URL) == MITECO_MIRROR_URL

    # Demasiados redirects (> 5) -> None
    def loop_redir(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": MITECO_MIRROR_URL})

    with httpx.Client(transport=httpx.MockTransport(loop_redir)) as hc:
        assert (
            download_mirror_json(
                MITECO_MIRROR_URL,
                gzipped=True,
                max_compressed_bytes=1024 * 1024,
                max_decompressed_bytes=2 * 1024 * 1024,
                user_agent="test",
                http_client=hc,
            )
            is None
        )

    # Zip-bomb cap -> None
    bomb_gz = gzip.compress(b" " * 10000)
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=bomb_gz))
    ) as hc:
        assert (
            download_mirror_json(
                PVPC_MIRROR_URL,
                gzipped=True,
                max_compressed_bytes=1024 * 1024,
                max_decompressed_bytes=512,
                user_agent="test",
                http_client=hc,
            )
            is None
        )

    # PESETA_DISABLE_MIRROR=1 desactiva el espejo
    monkeypatch.setenv("PESETA_CNMC_LIVE", "on")
    monkeypatch.setenv("PESETA_DISABLE_MIRROR", "1")
    db = LocalDatabase(tmp_path / "mirror.db")
    with httpx.Client(transport=httpx.MockTransport(_dns_error)) as dns_c:
        res_off = ReePvpcClient(db=db, http_client=dns_c).fetch_pvpc(
            date(2026, 12, 27), date(2026, 12, 28)
        )
    assert res_off.source == "unavailable"
    monkeypatch.delenv("PESETA_DISABLE_MIRROR", raising=False)

    # REE fallback a espejo + servicio electricity preserva mirror sin pisarlo con stale.
    today = datetime.now(MADRID_TZ).date()
    start_d = today - timedelta(days=1)
    recent_iso = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    pvpc_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "ree_pvpc_official_snapshot",
            "fetched_at_utc": recent_iso,
            "geos": _sample_pvpc_geos(start_d, today),
        }
    )
    cnmc_elec_and_gas = {
        "schema_version": 1,
        "source": "cnmc_official_snapshot",
        "snapshot_id": "cnmc-2026-12-28",
        "fetched_at_utc": recent_iso,
        "electricity": [
            t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
            for t in load_curated_catalog().tariffs
        ],
        "gas": [
            t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
            for t in load_curated_gas_catalog().tariffs
        ],
    }
    cnmc_gz = _gz_json(cnmc_elec_and_gas)
    bde_json = json.dumps(
        {
            "schema_version": 1,
            "source": "bde_official_snapshot",
            "fetched_at_utc": recent_iso,
            "euribor_12m": {
                "rate_pct": "3.290",
                "reference_period": "2026-11",
                "source": "bde_live",
                "verified_at": "2026-12-28",
                "source_url": "https://www.bde.es/",
            },
        }
    ).encode("utf-8")

    def mir_router(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url == PVPC_MIRROR_URL:
            return httpx.Response(200, content=pvpc_gz)
        if url == CNMC_MIRROR_URL:
            return httpx.Response(200, content=cnmc_gz)
        if url == BDE_MIRROR_URL:
            return httpx.Response(200, content=bde_json)
        return httpx.Response(404)

    with (
        httpx.Client(transport=httpx.MockTransport(_dns_error)) as dns_c,
        httpx.Client(transport=httpx.MockTransport(mir_router)) as mir_c,
    ):
        ree_c = ReePvpcClient(db=db, http_client=dns_c, mirror_http_client=mir_c)
        cnmc_c = CnmcPublicClient(db=db, http_client=dns_c, mirror_http_client=mir_c)
        bde_c = BdeEuriborClient(db=db, http_client=dns_c, mirror_http_client=mir_c)

        pvpc_res = ree_c.fetch_pvpc(start_d, today)
        assert pvpc_res.source == "mirror:github_pvpc_snapshot"
        assert pvpc_res.degraded_mode is True
        assert pvpc_res.prices

        elec_bundle = run_electricity_simulation(
            power_p1_kw=Decimal("4.6"),
            power_p2_kw=Decimal("4.6"),
            kwh_p1=Decimal("80"),
            kwh_p2=Decimal("90"),
            kwh_p3=Decimal("120"),
            billing_days=2,
            current_bill_eur=Decimal("10"),
            db=db,
            ree_client=ree_c,
            cnmc_client=cnmc_c,
        )
        assert elec_bundle.output.degraded_mode is True
        assert "mirror:github_cnmc_snapshot" in elec_bundle.output.source
        assert any(c.mode == "pvpc" for c in elec_bundle.output.report.comparisons)

        # La descarga CNMC espejo de luz también puebla la caché SQLite de gas.
        gas_cached_bundle = run_gas_simulation(
            kwh=Decimal("450"),
            days=30,
            db=db,
            cnmc_client=cnmc_c,
        )
        assert (
            gas_cached_bundle.output.source
            == "sqlite_cache:mirror:github_cnmc_snapshot:cnmc-2026-12-28"
        )

        # En DB vacía, gas también cae directamente al espejo GitHub en modo degradado.
        gas_db = LocalDatabase(tmp_path / "gas_mirror.db")
        cnmc_gas_c = CnmcPublicClient(db=gas_db, http_client=dns_c, mirror_http_client=mir_c)
        gas_bundle = run_gas_simulation(
            kwh=Decimal("450"),
            days=30,
            db=gas_db,
            cnmc_client=cnmc_gas_c,
        )
        assert gas_bundle.output.degraded_mode is True
        assert "mirror:github_cnmc_snapshot" in gas_bundle.output.source

        eur_snap, _, eur_deg, eur_warns = bde_c.fetch_euribor_12m()
        assert eur_snap.source == "bde_mirror"
        assert eur_snap.rate_pct == Decimal("3.290")
        assert eur_deg is True and eur_warns


def test_build_data_snapshots_offline_and_allow_partial(tmp_path: Path) -> None:
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "build_data_snapshots.py"
    spec = importlib.util.spec_from_file_location("build_data_snapshots", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    in_dir = tmp_path / "inputs"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "miteco.json").write_text(json.dumps(_sample_miteco_payload()), encoding="utf-8")
    (in_dir / "pvpc.json").write_text(
        json.dumps({"geos": _sample_pvpc_geos(date(2026, 12, 27), date(2026, 12, 28))}),
        encoding="utf-8",
    )
    (in_dir / "cnmc_offers.json").write_text(json.dumps(_sample_cnmc_offers()), encoding="utf-8")
    (in_dir / "cnmc_params.json").write_text(json.dumps(_sample_cnmc_params()), encoding="utf-8")
    (in_dir / "bde.csv").write_bytes(_sample_bde_csv())

    rc = mod.main(
        [
            "--output-dir",
            str(out_dir),
            "--feeds",
            "all",
            "--input-miteco-json",
            str(in_dir / "miteco.json"),
            "--input-pvpc-json",
            str(in_dir / "pvpc.json"),
            "--input-cnmc-offers-json",
            str(in_dir / "cnmc_offers.json"),
            "--input-cnmc-params-json",
            str(in_dir / "cnmc_params.json"),
            "--input-bde-csv",
            str(in_dir / "bde.csv"),
        ]
    )
    assert rc == 0
    for fn in (
        "miteco_snapshot.json.gz",
        "pvpc_snapshot.json.gz",
        "cnmc_snapshot.json.gz",
        "bde_euribor_snapshot.json",
        "data_snapshots_meta.json",
    ):
        assert (out_dir / fn).is_file()
    meta = json.loads((out_dir / "data_snapshots_meta.json").read_text(encoding="utf-8"))
    assert all(meta["feeds"][k]["status"] == "ok" for k in ("miteco", "pvpc", "cnmc", "bde"))

    # Partial mode succeeds if >= 1 feed succeeds.
    (in_dir / "bad_bde.csv").write_bytes(b"corrupt")
    out_partial = tmp_path / "partial"
    rc_partial = mod.main(
        [
            "--output-dir",
            str(out_partial),
            "--allow-partial",
            "--feeds",
            "bde,pvpc",
            "--input-bde-csv",
            str(in_dir / "bad_bde.csv"),
            "--input-pvpc-json",
            str(in_dir / "pvpc.json"),
        ]
    )
    assert rc_partial == 0
    partial_meta = json.loads(
        (out_partial / "data_snapshots_meta.json").read_text(encoding="utf-8")
    )
    assert partial_meta["feeds"]["bde"]["status"] == "error"
    assert partial_meta["feeds"]["pvpc"]["status"] == "ok"


def test_mortgage_amortizar_diferencial_and_heating_aire_aire(tmp_path: Path) -> None:
    db = LocalDatabase(tmp_path / "mort.db")
    # 1. Live BdE mock + diferencial
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=_sample_bde_csv()))
    ) as hc:
        res_live = run_mortgage_prepayment(
            capital_pendiente_eur=Decimal("150000"),
            diferencial_pct=Decimal("0.80"),
            plazo_meses=240,
            importe_amortizar_eur=Decimal("10000"),
            tipo_hipoteca="variable",
            db=db,
            bde_client=BdeEuriborClient(db=db, http_client=hc),
        )
    assert res_live.tin_pct == Decimal("4.10")
    assert res_live.source == "local:bde_live"

    # 2. Override manual --euribor y --tipo fija rechazado
    res_ovr = run_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        diferencial_pct=Decimal("0.90"),
        euribor_override_pct=Decimal("2.50"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="variable",
        db=LocalDatabase(tmp_path / "mort2.db"),
    )
    assert res_ovr.tin_pct == Decimal("3.40")
    with pytest.raises(MortgageError, match="variables"):
        run_mortgage_prepayment(
            capital_pendiente_eur=Decimal("150000"),
            diferencial_pct=Decimal("0.80"),
            plazo_meses=240,
            importe_amortizar_eur=Decimal("10000"),
            tipo_hipoteca="fija",
            db=LocalDatabase(tmp_path / "mort3.db"),
        )

    # 3. CLI --offline --diferencial y MCP simulate_mortgage_prepayment
    runner = CliRunner()
    r_cli = runner.invoke(
        app,
        [
            "hipoteca",
            "amortizar",
            "--capital",
            "150000",
            "--diferencial",
            "0.80",
            "--plazo-meses",
            "240",
            "--importe",
            "10000",
            "--offline",
            "--json",
        ],
    )
    assert r_cli.exit_code == 0, r_cli.output
    cli_data = json.loads(r_cli.output)
    assert cli_data["degraded_mode"] is True
    assert Decimal(cli_data["tin_pct"]) == Decimal("4.11")

    mcp_res = mcp_simulate_prepayment(
        capital_pendiente_eur=150000,
        diferencial_pct=0.80,
        plazo_meses=240,
        importe_amortizar_eur=10000,
        offline=True,
    )
    assert mcp_res["status"] == "ok" or mcp_res["status"] == "degraded"
    assert mcp_res["data"]["source"] == "local:bde_curated"

    # 4. Calefacción 5 sistemas con aire_aire y alias splits
    assert normalize_heating_system("splits") == "aire_aire"
    assert normalize_heating_system("bomba de calor aire-aire") == "aire_aire"
    heat_out = compare_heating_systems(
        gas_tariffs=load_curated_gas_catalog().tariffs,
        electricity_tariffs=load_curated_catalog().tariffs,
        surface_m2=Decimal("90"),
        climate_zone="D",
        current_system="splits",
        scop_aire_aire=Decimal("4.10"),
    )
    assert len(heat_out.systems) == 5
    a2a = next(s for s in heat_out.systems if s.system_id == "aire_aire")
    assert a2a.efficiency_or_cop == Decimal("4.10")
    assert heat_out.payback is not None and heat_out.payback.current_system == "aire_aire"

    r_heat = runner.invoke(
        app,
        [
            "gas",
            "calefaccion",
            "--m2",
            "90",
            "--zona-climatica",
            "D",
            "--sistema-actual",
            "splits",
            "--scop-aire-aire",
            "3.8",
            "--offline",
            "--json",
        ],
    )
    assert r_heat.exit_code == 0, r_heat.output
    parsed_heat = HeatingComparisonOutput.model_validate_json(r_heat.output)
    assert len(parsed_heat.systems) == 5
    mcp_heat = mcp_compare_heating(
        surface_m2=90,
        climate_zone="D",
        current_system="aire_aire",
        scop_aire_aire=4.0,
        offline=True,
    )
    assert mcp_heat["status"] == "ok"
    assert len(mcp_heat["data"]["systems"]) == 5


def test_simulated_cloud_sandbox_all_verticals_via_github_mirrors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simula un sandbox cloud: DNS bloqueado para APIs directas, solo espejos GitHub vivos."""
    monkeypatch.setenv("PESETA_CNMC_LIVE", "on")
    db = LocalDatabase(tmp_path / "sandbox.db")
    today = datetime.now(MADRID_TZ).date()
    start_d = today - timedelta(days=1)

    miteco_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "miteco_official_snapshot",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "station_count": 3,
            **_sample_miteco_payload(),
        }
    )
    pvpc_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "ree_pvpc_official_snapshot",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "geos": _sample_pvpc_geos(start_d, today),
        }
    )
    cnmc_gz = _gz_json(
        {
            "schema_version": 1,
            "source": "cnmc_official_snapshot",
            "snapshot_id": "cnmc-2026-12-28",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "electricity": [
                t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
                for t in load_curated_catalog().tariffs
            ],
            "gas": [
                t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
                for t in load_curated_gas_catalog().tariffs
            ],
        }
    )
    bde_bytes = json.dumps(
        {
            "schema_version": 1,
            "source": "bde_official_snapshot",
            "fetched_at_utc": "2026-12-28T06:15:00+00:00",
            "euribor_12m": {
                "rate_pct": "3.314",
                "reference_period": "2026-11",
                "source": "bde_live",
                "verified_at": "2026-12-28",
                "source_url": "https://www.bde.es/",
            },
        }
    ).encode("utf-8")

    def mirror_handler(req: httpx.Request) -> httpx.Response:
        mapping = {
            MITECO_MIRROR_URL: miteco_gz,
            PVPC_MIRROR_URL: pvpc_gz,
            CNMC_MIRROR_URL: cnmc_gz,
            BDE_MIRROR_URL: bde_bytes,
        }
        body = mapping.get(str(req.url))
        if body is None:
            raise httpx.ConnectError("blocked", request=req)
        return httpx.Response(200, content=body)

    with (
        httpx.Client(transport=httpx.MockTransport(_dns_error)) as blocked,
        httpx.Client(transport=httpx.MockTransport(mirror_handler)) as mirrors,
    ):
        mc = MitecoClient(db=db, http_client=blocked, mirror_http_client=mirrors)
        rc = ReePvpcClient(db=db, http_client=blocked, mirror_http_client=mirrors)
        cc = CnmcPublicClient(db=db, http_client=blocked, mirror_http_client=mirrors)
        bc = BdeEuriborClient(db=db, http_client=blocked, mirror_http_client=mirrors)

        # 1. Ruta Madrid -> Cuenca (sin Photon ni Valhalla, con espejo MITECO)
        route_b = run_fuel_optimization(
            origin="Madrid",
            destination="Cuenca",
            fuel_type="G95E5",
            db=db,
            geocoder_http_client=blocked,
            valhalla_http_client=blocked,
            miteco_client=mc,
        )
        assert route_b.result.best_stop is not None
        assert route_b.result.degraded_mode is True

        # 2. Cerca Madrid (sin Photon, con espejo MITECO)
        nearby_b = run_nearby_fuel(
            location_query="Madrid",
            fuel_type="G95E5",
            db=db,
            geocoder_http_client=blocked,
            miteco_client=mc,
        )
        assert nearby_b.result.best_stop is not None

        # 3. Luz (sin REE ni CNMC live, con espejos GitHub -> PVPC incluido)
        elec_b = run_electricity_simulation(
            power_p1_kw=Decimal("4.6"),
            power_p2_kw=Decimal("4.6"),
            kwh_p1=Decimal("90"),
            kwh_p2=Decimal("100"),
            kwh_p3=Decimal("140"),
            billing_days=2,
            current_bill_eur=Decimal("12"),
            db=db,
            ree_client=rc,
            cnmc_client=cc,
        )
        assert any(c.mode == "pvpc" for c in elec_b.output.report.comparisons)

        # 4. Calefacción (5 sistemas incluyendo aire_aire, con espejo CNMC)
        heat_o = run_heating_comparison(
            surface_m2=Decimal("90"),
            climate_zone="D",
            current_system="gas",
            db=db,
            cnmc_client=cc,
        )
        assert len(heat_o.systems) == 5
        assert any(s.system_id == "aire_aire" for s in heat_o.systems)

        # 5. Hipoteca amortizar con diferencial (sin BdE live, con espejo BdE)
        mort_o = run_mortgage_prepayment(
            capital_pendiente_eur=Decimal("150000"),
            diferencial_pct=Decimal("0.80"),
            plazo_meses=240,
            importe_amortizar_eur=Decimal("10000"),
            tipo_hipoteca="variable",
            db=db,
            bde_client=bc,
        )
        assert mort_o.source == "local:bde_mirror"
        assert mort_o.tin_pct == Decimal("4.11")

    # 6. Telco & Seguros franquicia (100% locales en sandbox)
    runner = CliRunner()
    r_telco = runner.invoke(
        app,
        ["telco", "--fibra", "600", "--movil", "50,50", "--offline", "--json"],
    )
    assert r_telco.exit_code == 0, r_telco.output
    r_seg = runner.invoke(
        app,
        [
            "seguros",
            "franquicia",
            "--prima-todo-riesgo",
            "780",
            "--prima-franquicia",
            "490",
            "--franquicia",
            "300",
            "--json",
        ],
    )
    assert r_seg.exit_code == 0, r_seg.output
