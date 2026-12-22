"""Tests unitarios de ingesta CNMC live, circuit breaker, scheduler matinal y /v1/*/tariffs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.vps import VpsClient
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.gas import run_gas_simulation
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity import ElectricitySimulationOutput
from peseta_core.fuel import GeoPoint
from peseta_core.gas import GasSimulationOutput
from peseta_core.privacy import assert_no_pii
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary
from peseta_server.workers.cnmc import (
    CnmcCircuitBreaker,
    fetch_and_ingest_cnmc_live,
    parse_cnmc_public_electricity_offers,
    parse_cnmc_public_gas_offers,
)
from peseta_server.workers.runner import seed_cnmc_lkg_if_empty, should_refresh_daily_tariffs

pytestmark = pytest.mark.unit


def _sample_cnmc_params() -> list[dict[str, Any]]:
    return [
        {"grupo": "SICOMP", "nombre": "TUR1f", "valor": "3.83"},
        {"grupo": "SICOMP", "nombre": "TUR1g", "valor": "0.05252590"},
        {"grupo": "SICOMP", "nombre": "TUR2f", "valor": "8.17"},
        {"grupo": "SICOMP", "nombre": "TUR2g", "valor": "0.05042762"},
        {"grupo": "SICOMP", "nombre": "TUR3f", "valor": "19.32"},
        {"grupo": "SICOMP", "nombre": "TUR3g", "valor": "0.04698799"},
    ]


def _sample_cnmc_offers() -> list[dict[str, Any]]:
    def _elec_offer(
        name: str,
        url: str,
        e1: float,
        e2: float,
        e3: float,
        p1: float = 31.0,
        p2: float = 12.0,
        perm: bool = False,
        preciofijo: float = 0.7509,
    ) -> dict[str, Any]:
        return {
            "nombreEmpresa": None,
            "nombreMarca": None,
            "nombreOferta": name,
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "webOferta": url,
            "fechaDesde": "2026-12-01T00:00:00.000+00:00",
            "electricidad": {
                "potenciaContratadaMinima": 0,
                "potenciaContratadaMaxima": 15,
                "tipoPlanElectricidad": "Precio fijo",
                "permanenciaElec": perm,
                "energiaVerde": True,
            },
            "periodos": [
                {
                    "preciofijo": preciofijo,
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": p1, "energia": 0}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": p2, "energia": 0}},
                        {"refParams": "3HORAPUNTA", "precio": {"potencia": 0, "energia": e1}},
                        {"refParams": "4HORALLANO", "precio": {"potencia": 0, "energia": e2}},
                        {"refParams": "5HORAVALLE", "precio": {"potencia": 0, "energia": e3}},
                    ],
                }
            ],
        }

    def _gas_offer(name: str, url: str, desc: str, cmax: int, perm: bool = False) -> dict[str, Any]:
        return {
            "nombreEmpresa": None,
            "nombreMarca": None,
            "nombreOferta": name,
            "tipoOferta": "Gas",
            "estado": "Activa",
            "webOferta": url,
            "descripcion": desc,
            "fechaDesde": "2026-12-01T00:00:00.000+00:00",
            "gas": {
                "consumoGasMinimo": 0,
                "consumoGasMaximo": cmax,
                "tipoPlanGas": "Precio fijo",
                "permanenciaGas": perm,
            },
        }

    return [
        # Domésticas 2.0TD válidas
        _elec_offer("Octopus Relax", "https://octopusenergy.es/tarifas", 0.119, 0.119, 0.119),
        _elec_offer("Niba Zen", "https://niba.es/zen", 0.125, 0.125, 0.125),
        _elec_offer("Repsol Ahorro", "https://www.repsol.es/luz", 0.132, 0.132, 0.132, perm=True),
        _elec_offer("Naturgy Por Uso", "https://www.naturgy.es/luz", 0.148, 0.148, 0.148),
        _elec_offer("Endesa One 3P", "https://www.endesa.com/one", 0.184, 0.132, 0.092),
        _elec_offer(
            "Iberdrola Online", "https://www.iberdrola.es/luz", 0.191, 0.135, 0.096, perm=True
        ),
        # No doméstica (>15kW) + COR (se excluyen de mercado libre 2.0TD)
        {
            "nombreOferta": "Empresa 3.0TD",
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "electricidad": {"potenciaContratadaMaxima": 50, "tipoPlanElectricidad": "Precio fijo"},
            "periodos": [{"franjasElectricidad": []}],
        },
        {
            "nombreOferta": "PVPC",
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "electricidad": {"potenciaContratadaMaxima": 15, "tipoPlanElectricidad": "COR"},
            "periodos": [{"franjasElectricidad": []}],
        },
        # Gas mercado libre (variantes reales de formato CNMC en descripcion)
        _gas_offer(
            "Gas RL1 Digital",
            "https://www.totalenergies.es/gas",
            "Término Fijo: 7 €/mes \nTérmino variable: 0,1129 €/kWh",
            5000,
        ),
        _gas_offer(
            "Gas Nufri RL2",
            "https://www.energianufri.com/gas",
            "Término fijo: 9,85 €/mes\nTérmino variable: 0,091474/kWh",
            15000,
        ),
        _gas_offer(
            "Gas Descuento RL2",
            "https://www.repsol.es/gas",
            "Permanencia 12 meses. Término Fijo: 11,40 €/mes\n"
            "Precio con descuento aplicado: 0.082916€/kw/h.",
            15000,
            perm=True,
        ),
        _gas_offer(
            "Gas Estable RL3",
            "https://www.acsolenergia.es/gas",
            "Precio Término Fijo (€/mes) sin IVA = 20,10\nPrecio Término Energía (€/kWh): 0,089500",
            50000,
            perm=True,
        ),
        # TUR de APIPublica/ofertas sin cifras se ignora porque /parametros aporta TUR1/2/3
        _gas_offer("TUR de gas", "https://www.boe.es/tur", "Tarifa regulada BOE", 50000),
    ]


class _FakeValhalla:
    async def health(self) -> bool:
        return True

    async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
        return ValhallaRouteSummary(
            distance_km=Decimal("200"),
            duration_min=Decimal("120"),
            linestring_wkt="LINESTRING(-4.5 42.0, -3.7 40.4)",
            coordinates=[(42.0, -4.5), (40.4, -3.7)],
        )

    async def sources_to_targets(
        self, s: list[GeoPoint], t: list[GeoPoint]
    ) -> list[ValhallaMatrixEntry]:
        return []

    async def route_with_fuel_stop(
        self, o: GeoPoint, st: GeoPoint, d: GeoPoint
    ) -> ValhallaRouteSummary:
        return await self.base_route([o, d])


def test_parse_cnmc_public_electricity_and_gas_offers() -> None:
    """Parsea ofertas CNMC reales anonimizadas (2.0TD sin bono doble, TUR1/2/3 y gas RL1..3)."""
    offers = _sample_cnmc_offers()
    params = _sample_cnmc_params()

    elec = parse_cnmc_public_electricity_offers(offers)
    assert len(elec) == 6
    by_marketer = {o.marketer: o for o in elec}
    assert by_marketer["Octopus Energy"].mode == "fixed_24h"
    assert by_marketer["Octopus Energy"].indexed_fee_eur_month == Decimal("0")
    assert by_marketer["Repsol"].permanence_months == 12
    assert by_marketer["Endesa"].mode == "three_periods"

    gas = parse_cnmc_public_gas_offers(offers, params)
    # 3 TUR oficiales (/parametros) + 4 ofertas libres
    assert len(gas) == 7
    tur2 = next(g for g in gas if g.tariff_type == "TUR" and g.toll == "RL2")
    assert tur2.fixed_eur_month == Decimal("8.170000")
    assert tur2.variable_eur_kwh == Decimal("0.050428")
    nufri_rl2 = next(g for g in gas if g.marketer == "Nufri")
    assert nufri_rl2.variable_eur_kwh == Decimal("0.091474")
    repsol_rl2 = next(g for g in gas if g.marketer == "Repsol")
    assert repsol_rl2.variable_eur_kwh == Decimal("0.082916")
    assert repsol_rl2.permanence_months == 12


def test_cnmc_live_ingest_circuit_breaker_and_daily_morning_scheduler() -> None:
    """Circuit breaker protege tras 3 fallos, preserva LKG y scheduler refresca tras 07:00 MAD."""
    breaker = CnmcCircuitBreaker(failure_threshold=3, cooldown_seconds=3600.0)
    assert breaker.can_attempt(now_monotonic=100.0)
    breaker.record_failure(now_monotonic=100.0)
    breaker.record_failure(now_monotonic=101.0)
    assert breaker.can_attempt(now_monotonic=102.0)
    breaker.record_failure(now_monotonic=103.0)
    assert not breaker.can_attempt(now_monotonic=200.0)
    assert breaker.can_attempt(now_monotonic=3800.0)  # half-open tras 3600s
    breaker.record_success()
    assert breaker.can_attempt(now_monotonic=3801.0)

    # Scheduler diario (07:00 Europe/Madrid)
    # Ya refrescado hoy tras 07:00 MAD -> no repite;
    # refrescado a las 02:00 MAD -> sí refresca tras 07:00 MAD.
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 18, 8, 0, tzinfo=UTC),  # 09:00 CET
            datetime(2026, 12, 18, 6, 5, tzinfo=UTC),  # 07:05 CET
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is False
    )
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 18, 8, 0, tzinfo=UTC),  # 09:00 CET
            datetime(2026, 12, 18, 1, 0, tzinfo=UTC),  # 02:00 CET (antes de ventana 07:00)
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is True
    )
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 19, 6, 30, tzinfo=UTC),  # 07:30 Europe/Madrid
            datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is True
    )
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
            datetime(2026, 12, 18, 9, 50, tzinfo=UTC),
            current_source="curated_fallback",
        )
        is True
    )

    repo = InMemoryServerRepository()

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert "fecha=" in str(request.url)
        if request.url.path.endswith("/ofertas"):
            return httpx.Response(200, json=_sample_cnmc_offers())
        return httpx.Response(200, json=_sample_cnmc_params())

    async def _run() -> None:
        # 1. Seed fallback inicial
        assert await seed_cnmc_lkg_if_empty(repo) is True

        # 2. Live ingest promociona a cnmc_live
        async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as hc:
            res_live = await fetch_and_ingest_cnmc_live(repo, http_client=hc, breaker=breaker)
        assert res_live.status == "live_ok"
        elec_lkg = await repo.get_active_cnmc_lkg()
        gas_lkg = await repo.get_active_gas_lkg()
        assert elec_lkg is not None and elec_lkg.source == "cnmc_live" and elec_lkg.offer_count == 6
        assert gas_lkg is not None and gas_lkg.source == "cnmc_live" and gas_lkg.offer_count == 7

        # 3. Error HTTP 403 WAF -> conserva LKG cnmc_live sin borrar ofertas
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(403, text="Forbidden"))
        ) as hc_bad:
            res_waf = await fetch_and_ingest_cnmc_live(repo, http_client=hc_bad, breaker=breaker)
        assert res_waf.status == "rejected"
        assert (await repo.get_active_cnmc_lkg()) is not None
        assert (await repo.get_active_cnmc_lkg()).offer_count == 6  # type: ignore[union-attr]

    asyncio.run(_run())


def test_server_tariffs_endpoints_etag_and_cli_vps_sqlite_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prueba /v1/electricity/tariffs, /v1/gas/tariffs con ETag/304 y filtros CLI luz/gas."""
    repo = InMemoryServerRepository()

    async def _seed_live() -> None:
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/ofertas"):
                return httpx.Response(200, json=_sample_cnmc_offers())
            return httpx.Response(200, json=_sample_cnmc_params())

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as hc:
            await fetch_and_ingest_cnmc_live(repo, http_client=hc)

    asyncio.run(_seed_live())

    api_app = create_app(
        repo=repo,
        valhalla=_FakeValhalla(),
        geocoder=GeocoderService(repo),
        cache_ttl_seconds=30.0,
    )
    with TestClient(api_app) as client:
        r_health = client.get("/v1/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["electricity_tariffs_count"] == 6
        assert h["gas_tariffs_count"] == 7
        assert h["electricity_catalog_source"] == "cnmc_live"
        assert h["gas_catalog_source"] == "cnmc_live"

        r_elec = client.get("/v1/electricity/tariffs")
        assert r_elec.status_code == 200
        assert r_elec.json()["offer_count"] == 6
        etag = r_elec.headers["ETag"]
        assert (
            client.get("/v1/electricity/tariffs", headers={"If-None-Match": etag}).status_code
            == 304
        )

        r_elec_noperm = client.get("/v1/electricity/tariffs", params={"sin_permanencia": "true"})
        assert r_elec_noperm.status_code == 200
        assert r_elec_noperm.json()["offer_count"] == 4

        r_gas = client.get("/v1/gas/tariffs", params={"peaje": "RL.2"})
        assert r_gas.status_code == 200
        assert r_gas.json()["toll_filter"] == "RL2"
        assert r_gas.json()["offer_count"] == 3  # TUR2 + Nufri + Repsol
        gas_etag = r_gas.headers["ETag"]
        assert (
            client.get(
                "/v1/gas/tariffs", params={"peaje": "RL.2"}, headers={"If-None-Match": gas_etag}
            ).status_code
            == 304
        )

        r_gas_bad = client.get("/v1/gas/tariffs", params={"peaje": "RL9"})
        assert r_gas_bad.status_code == 422

        # Bridge VPS client via FastAPI TestClient transport -> SQLite cache + offline fallback
        db = LocalDatabase(tmp_path / "vps_tariffs.db")

        def _tc_transport(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            qs = request.url.query.decode("ascii")
            full = f"{path}?{qs}" if qs else path
            resp = client.request(request.method, full, content=request.content)
            clean_headers = {
                k: v
                for k, v in resp.headers.items()
                if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            }
            return httpx.Response(resp.status_code, content=resp.content, headers=clean_headers)

        vps = VpsClient(
            "http://vps.local",
            http_client=httpx.Client(transport=httpx.MockTransport(_tc_transport)),
        )
        # Seed PVPC para evitar red REE
        from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
        from peseta_core.electricity.simulator import HourlyPricePoint

        today = datetime.now(MADRID_TZ).date()
        pts = [
            HourlyPricePoint(ts_utc=dt.astimezone(UTC), price_eur_kwh=Decimal("0.12"))
            for dt in hours_in_local_day(today, MADRID_TZ)
        ]
        db.upsert_pvpc_prices(8741, pts, fetched_at=datetime.now(UTC))

        elec_bundle = run_electricity_simulation(
            kwh_p1=Decimal("100"),
            kwh_p2=Decimal("100"),
            kwh_p3=Decimal("150"),
            billing_days=1,
            top_n=3,
            sin_permanencia=True,
            db=db,
            vps_client=vps,
        )
        assert elec_bundle.output.catalog_source == "cnmc_live"
        assert len(elec_bundle.output.report.comparisons) == 3
        assert all(c.permanence_months == 0 for c in elec_bundle.output.report.comparisons)

        gas_bundle = run_gas_simulation(
            kwh=Decimal("1850"),
            days=60,
            toll="RL2",
            sin_permanencia=True,
            db=db,
            vps_client=vps,
        )
        assert gas_bundle.output.catalog_source == "cnmc_live"
        assert all(c.permanence_months == 0 for c in gas_bundle.output.comparisons)

        # Offline conserva el catalog_source almacenado en caché SQLite
        gas_offline = run_gas_simulation(
            kwh=Decimal("1850"), days=60, toll="RL2", offline=True, db=db
        )
        assert gas_offline.output.catalog_source == "cnmc_live"

    # CLI flags --top / --sin-permanencia / --solo-regulada / error --top 0
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_filters.db"))
    runner = CliRunner()
    res_luz = runner.invoke(app, ["luz", "--demo", "--top", "3", "--sin-permanencia", "--json"])
    assert res_luz.exit_code == 0, res_luz.stderr
    assert_no_pii(res_luz.stdout, context="luz top3 noperm")
    out_luz = ElectricitySimulationOutput.model_validate_json(res_luz.stdout)
    assert out_luz.catalog_source == "demo"
    assert len(out_luz.report.comparisons) == 3

    res_gas_tur = runner.invoke(app, ["gas", "--demo", "--solo-regulada", "--json"])
    assert res_gas_tur.exit_code == 0, res_gas_tur.stderr
    out_gas = GasSimulationOutput.model_validate_json(res_gas_tur.stdout)
    assert len(out_gas.comparisons) == 1
    assert out_gas.comparisons[0].tariff_type == "TUR"

    assert runner.invoke(app, ["luz", "--demo", "--top", "0", "--json"]).exit_code == 2
    assert runner.invoke(app, ["gas", "--demo", "--top", "0", "--json"]).exit_code == 2
