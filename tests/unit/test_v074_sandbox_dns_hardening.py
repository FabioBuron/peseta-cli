"""Suite determinista v0.7.4: QA sin DNS (Perfil A espejos GitHub + Perfil B airgap).

Valida las correcciones derivadas de la auditoría Ronda 1 (CLI + MCP stdio) sin depender de red:
- Sin blanqueo de procedencia en caché SQLite (CNMC, REE PVPC, BdE).
- `ruta --ev` y `optimize_ev_route` con nomenclátor offline, fallback geodésico y degradación
  elegante sin cargadores DC accesibles (y rechazo de cruces marítimos).
- `ruta cerca --verificar-desvio` avisa y corta rápido ante fallo de Valhalla.
- `simulate_mortgage_prepayment` devuelve `status='degraded'` cuando `degraded_mode=True`
  y declara `openWorldHint=True`.
- `resolve_territory_label` clasifica correctamente los 52 prefijos provinciales de España.
- Cero flags CLI filtrados en `next_steps` de `generate_cancellation_letter` y en el Markdown
  MCP de `generate_executive_report`.
- `summarize_fuel_route` resume la parada ganadora cuando existe `best_stop`.
- `seguros baja --tipo oposicion-subida` avisa cuando el plazo ordinario ha vencido.
- CLI: hint de ferry en Madrid->Palma y sugerencia `--zona` -> `--zona-climatica`.
- `peseta.db < 1 MB` y cero PII en todas las respuestas y tablas SQLite.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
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
from peseta_cli.clients.ev_chargers import EvChargersClient, EvChargersFetchResult
from peseta_cli.clients.miteco import MitecoClient
from peseta_cli.clients.ree import ReePvpcClient
from peseta_cli.mcp.compact import (
    compact_report,
    rewrite_cli_flags_for_mcp,
    summarize_ev_route,
    summarize_fuel_route,
)
from peseta_cli.mcp.server import (
    create_mcp_server,
    generate_cancellation_letter,
    simulate_mortgage_prepayment,
)
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.ev_route import run_ev_route_optimization
from peseta_cli.services.fuel import run_fuel_optimization, run_nearby_fuel
from peseta_cli.services.gas import run_gas_simulation, run_heating_comparison
from peseta_cli.storage.db import LocalDatabase
from peseta_core.cnmc import resolve_territory_label
from peseta_core.data import load_curated_catalog, load_curated_gas_catalog
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import HourlyPricePoint
from peseta_core.ev import EvRouteError
from peseta_core.insurance.cancellation import CancellationLetterInput
from peseta_core.insurance.cancellation import (
    generate_cancellation_letter as core_generate_cancellation_letter,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.reporting import render_recent_analyses_report

pytestmark = pytest.mark.unit


def _dns_error_transport(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(
        "[Errno -2] Name or service not known",
        request=request,
    )


def _sample_miteco_json() -> dict[str, Any]:
    return {
        "Fecha": "28/12/2026 20:00:00",
        "ListaEESSPrecio": [
            {
                "IDEESS": "9001",
                "Rótulo": "PLENERGY",
                "Municipio": "Valladolid",
                "Provincia": "VALLADOLID",
                "Dirección": "CTRA MADRID KM 2",
                "Horario": "L-D: 24H",
                "Margen": "D",
                "Latitud": "41,6520",
                "Longitud (WGS84)": "-4,7240",
                "Precio Gasolina 95 E5": "1,299",
                "Precio Gasoleo A": "1,249",
            },
            {
                "IDEESS": "9002",
                "Rótulo": "REPSOL",
                "Municipio": "Cuenca",
                "Provincia": "CUENCA",
                "Dirección": "AVDA CASTILLA 10",
                "Horario": "L-D: 24H",
                "Margen": "N",
                "Latitud": "40,0700",
                "Longitud (WGS84)": "-2,1370",
                "Precio Gasolina 95 E5": "1,499",
                "Precio Gasoleo A": "1,419",
            },
        ],
    }


def _make_cnmc_mirror_client(fetched_iso: str = "2026-12-28T19:22:26+00:00") -> httpx.Client:
    import gzip

    elec_list = [
        t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        for t in load_curated_catalog().tariffs[:8]
    ]
    gas_list = [
        t.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        for t in load_curated_gas_catalog().tariffs[:8]
    ]
    body = gzip.compress(
        json.dumps(
            {
                "snapshot_id": "cnmc-2026-12-28",
                "fetched_at_utc": fetched_iso,
                "electricity": elec_list,
                "gas": gas_list,
            }
        ).encode("utf-8")
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"Content-Type": "application/gzip"})

    return httpx.Client(transport=httpx.MockTransport(_handler))


def _make_pvpc_mirror_client(
    day: date,
    *,
    geo_id: int = 8741,
    fetched_iso: str = "2026-12-28T19:22:26+00:00",
) -> httpx.Client:
    import gzip

    rows = [[h.astimezone(UTC).isoformat(), 120.5] for h in hours_in_local_day(day, MADRID_TZ)]
    body = gzip.compress(
        json.dumps({"fetched_at_utc": fetched_iso, "geos": {str(geo_id): rows}}).encode("utf-8")
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"Content-Type": "application/gzip"})

    return httpx.Client(transport=httpx.MockTransport(_handler))


def _make_bde_mirror_client() -> httpx.Client:
    payload = {
        "fetched_at_utc": "2026-12-28T19:22:26+00:00",
        "euribor_12m": {
            "rate_pct": "3.314",
            "reference_period": "2026-11",
            "latest_daily_pct": "3.368",
            "latest_daily_date": "2026-12-21",
            "verified_at": "2026-12-28",
            "source_url": "https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv",
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return httpx.Client(transport=httpx.MockTransport(_handler))


# ---------------------------------------------------------------------------
# 1. Resolve territory label across all 52 Spanish postal code prefixes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", [f"{i:02d}" for i in range(1, 53)])
def test_resolve_territory_label_all_52_provinces(prefix: str) -> None:
    """Cada prefijo provincial español 01..52 se etiqueta sin confundir península con baleares."""
    expected = {
        "07": "baleares",
        "35": "canarias",
        "38": "canarias",
        "51": "ceuta",
        "52": "melilla",
    }.get(prefix, "peninsula")
    assert resolve_territory_label(postal_code=f"{prefix}001", territory="PENINSULA_BALEARES") == (
        expected
    )


def test_resolve_territory_label_text_peninsula_before_baleares() -> None:
    """Texto compuesto 'PENINSULA_BALEARES' sin CP devuelve 'peninsula', no 'baleares'."""
    assert resolve_territory_label(postal_code=None, territory="PENINSULA_BALEARES") == "peninsula"
    assert resolve_territory_label(postal_code=None, territory="baleares") == "baleares"
    assert resolve_territory_label(postal_code=None, territory="Illes Balears") == "baleares"
    assert resolve_territory_label(postal_code=None, territory="canarias") == "canarias"
    assert resolve_territory_label(postal_code=None, territory="ceuta") == "ceuta"
    assert resolve_territory_label(postal_code=None, territory="melilla") == "melilla"


# ---------------------------------------------------------------------------
# 2. Cache provenance honesty: CNMC, REE PVPC, BdE (no *_live laundering)
# ---------------------------------------------------------------------------


def test_bde_mirror_provenance_preserved_across_cache_and_offline(tmp_path: Path) -> None:
    """Un snapshot espejo BdE sigue reportándose bde_mirror y degraded_mode=True en caché."""
    db = LocalDatabase(tmp_path / "bde_prov.db")
    now = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
    client = BdeEuriborClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(_dns_error_transport)),
        mirror_http_client=_make_bde_mirror_client(),
    )
    snap1, _, deg1, warns1 = client.fetch_euribor_12m(now_utc=now)
    assert snap1.source == "bde_mirror"
    assert deg1 is True
    assert any("espejo" in w.lower() for w in warns1)

    # 2.ª llamada (caché fresca)
    snap2, _, deg2, warns2 = client.fetch_euribor_12m(now_utc=now + timedelta(minutes=10))
    assert snap2.source == "bde_mirror"
    assert deg2 is True
    assert any("espejo" in w.lower() for w in warns2)

    # 3.ª llamada (offline con caché caducada)
    snap3, _, deg3, _ = client.fetch_euribor_12m(
        offline=True,
        now_utc=now + timedelta(hours=30),
    )
    assert snap3.source == "bde_mirror"
    assert deg3 is True


def test_cnmc_mirror_provenance_preserved_in_electricity_gas_and_heating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Caché CNMC de espejo conserva origen mirror, fecha real y degraded_mode=True."""
    monkeypatch.setenv("PESETA_CNMC_LIVE", "on")
    db = LocalDatabase(tmp_path / "cnmc_prov.db")
    now = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
    dns_client = httpx.Client(transport=httpx.MockTransport(_dns_error_transport))
    cnmc_cli = CnmcPublicClient(
        db=db,
        http_client=dns_client,
        mirror_http_client=_make_cnmc_mirror_client(),
    )
    # 1.ª descarga (espejo)
    res_e1, warns_e1, deg_e1 = cnmc_cli.fetch_electricity_tariffs(now_utc=now)
    assert res_e1 is not None
    assert res_e1.catalog_source == "cnmc_mirror"
    assert res_e1.source == "mirror:github_cnmc_snapshot:cnmc-2026-12-28"
    assert deg_e1 is True and warns_e1

    # 2.ª lectura fresca (caché SQLite de espejo)
    res_e2, warns_e2, deg_e2 = cnmc_cli.fetch_electricity_tariffs(now_utc=now)
    assert res_e2 is not None
    assert res_e2.catalog_source == "cnmc_mirror"
    assert res_e2.source == "sqlite_cache:mirror:github_cnmc_snapshot:cnmc-2026-12-28"
    assert "cnmc_live" not in res_e2.source
    assert deg_e2 is True and warns_e2

    res_g2, warns_g2, deg_g2 = cnmc_cli.fetch_gas_tariffs(now_utc=now)
    assert res_g2 is not None
    assert res_g2.catalog_source == "cnmc_mirror"
    assert res_g2.source == "sqlite_cache:mirror:github_cnmc_snapshot:cnmc-2026-12-28"
    assert "cnmc_live" not in res_g2.source
    assert deg_g2 is True and warns_g2

    # Gas offline y calefacción offline también preservan origen espejo
    gas_off = run_gas_simulation(kwh=Decimal("500"), days=60, offline=True, db=db)
    assert gas_off.output.catalog_source == "cnmc_mirror"
    assert "mirror:github_cnmc_snapshot:cnmc-2026-12-28" in gas_off.output.source
    assert gas_off.output.degraded_mode is True

    heat_off = run_heating_comparison(
        surface_m2=Decimal("95"), climate_zone="D", offline=True, db=db
    )
    assert heat_off.gas_catalog_source == "cnmc_mirror"
    assert heat_off.electricity_catalog_source == "cnmc_mirror"
    assert "mirror:github_cnmc_snapshot:cnmc-2026-12-28" in heat_off.source
    assert heat_off.degraded_mode is True

    # Electricidad con servicio preserva snap_id real del espejo (no la fecha del reloj local)
    db2 = LocalDatabase(tmp_path / "cnmc_elec_svc.db")
    cnmc_worker = CnmcPublicClient(
        db=db2,
        http_client=dns_client,
        mirror_http_client=_make_cnmc_mirror_client("2026-12-28T19:22:26+00:00"),
    )
    ree_worker = ReePvpcClient(
        db=db2,
        http_client=dns_client,
        mirror_http_client=_make_pvpc_mirror_client(date(2026, 12, 28)),
    )
    elec_res = run_electricity_simulation(
        power_p1_kw=Decimal("4.6"),
        power_p2_kw=Decimal("4.6"),
        kwh_p1=Decimal("100"),
        kwh_p2=Decimal("100"),
        kwh_p3=Decimal("150"),
        billing_days=2,
        current_bill_eur=Decimal("50"),
        postal_code="28013",
        db=db2,
        cnmc_client=cnmc_worker,
        ree_client=ree_worker,
    )
    assert elec_res.output.degraded_mode is True
    assert elec_res.output.catalog_source == "cnmc_mirror"
    assert "cnmc-2026-12-28" in elec_res.output.source
    # Comprueba que en electricidad Madrid CP 28013 no aparece como 'baleares'
    assert all("28013 / baleares" not in a for a in elec_res.output.assumptions)


def test_ree_pvpc_mirror_provenance_preserved_on_cache_hit(tmp_path: Path) -> None:
    """PVPC descargado desde espejo GitHub mantiene degraded_mode=True en la 2.ª lectura."""
    db = LocalDatabase(tmp_path / "ree_prov.db")
    day = date(2026, 12, 28)
    now = datetime(2026, 12, 28, 20, 0, tzinfo=UTC)
    client = ReePvpcClient(
        db=db,
        http_client=httpx.Client(transport=httpx.MockTransport(_dns_error_transport)),
        mirror_http_client=_make_pvpc_mirror_client(day),
    )
    r1 = client.fetch_pvpc(day, day, postal_code="28013", now_utc=now)
    assert r1.source == "mirror:github_pvpc_snapshot"
    assert r1.degraded_mode is True

    r2 = client.fetch_pvpc(day, day, postal_code="28013", now_utc=now + timedelta(minutes=5))
    assert r2.source == "sqlite_cache:mirror:github_pvpc_snapshot"
    assert r2.degraded_mode is True
    assert any("espejo" in w.lower() for w in r2.warnings)

    r3 = client.fetch_pvpc(
        day, day, postal_code="28013", offline=True, now_utc=now + timedelta(hours=30)
    )
    assert r3.source == "sqlite_stale:mirror:github_pvpc_snapshot"
    assert r3.degraded_mode is True
    assert any("espejo" in w.lower() for w in r3.warnings)


def test_ree_live_pvpc_cache_stays_non_degraded(tmp_path: Path) -> None:
    """PVPC descargado en vivo de REE conserva degraded_mode=False al leerse de caché."""
    db = LocalDatabase(tmp_path / "ree_live.db")
    day = date(2026, 12, 28)
    now = datetime(2026, 12, 28, 20, 0, tzinfo=UTC)
    pts = [
        HourlyPricePoint(
            ts_utc=h.astimezone(UTC),
            price_eur_kwh=Decimal("0.15"),
        )
        for h in hours_in_local_day(day, MADRID_TZ)
    ]
    db.upsert_pvpc_prices(8741, pts, fetched_at=now)
    db.save_catalog_cache(
        "pvpc_meta:8741",
        snapshot_id="pvpc-2026-12-28",
        catalog_source="ree_live",
        payload_json="{}",
        fetched_at=now,
    )
    client = ReePvpcClient(
        db=db, http_client=httpx.Client(transport=httpx.MockTransport(_dns_error_transport))
    )
    r = client.fetch_pvpc(day, day, postal_code="28013", now_utc=now)
    assert r.source == "sqlite_cache"
    assert r.degraded_mode is False


# ---------------------------------------------------------------------------
# 3. EV route offline gazetteer, geodesic fallback, sea crossing, chargers unavailable
# ---------------------------------------------------------------------------


def test_ev_route_dns_blocked_uses_gazetteer_geodesic_and_degrades_gracefully(
    tmp_path: Path,
) -> None:
    """EV route con Photon/Valhalla/REVE caídos degrada sin traceback ni precios inventados."""
    db = LocalDatabase(tmp_path / "ev_dns.db")
    dns_client = httpx.Client(transport=httpx.MockTransport(_dns_error_transport))

    class _EmptyChargersClient(EvChargersClient):
        def fetch_chargers_for_corridor(self, *args: Any, **kwargs: Any) -> EvChargersFetchResult:
            return EvChargersFetchResult(
                chargers=[],
                source="unavailable",
                degraded_mode=True,
                warnings=["REVE y Overpass no disponibles (DNS bloqueado)."],
            )

    # Caso 1: batería suficiente (0 paradas) -> geodesic_fallback+no_stop_needed
    b_short = run_ev_route_optimization(
        origin="Madrid",
        destination="Segovia",
        bateria_kwh=Decimal("77"),
        consumo_ev_kwh_100km=Decimal("16"),
        soc_inicial_pct=Decimal("80"),
        db=db,
        geocoder_http_client=dns_client,
        valhalla_http_client=dns_client,
        chargers_client=_EmptyChargersClient(db=db),
    )
    assert b_short.result.degraded_mode is True
    assert b_short.result.source == "local:geodesic_fallback+no_stop_needed"
    assert b_short.result.has_toll is None
    assert b_short.result.stops_required == 0
    assert any("geodésico" in w.lower() for w in b_short.result.warnings)

    # Caso 2: trayecto largo que necesita carga pero no hay cargadores -> degradado elegante
    b_long = run_ev_route_optimization(
        origin="Madrid",
        destination="Valencia",
        bateria_kwh=Decimal("45"),
        consumo_ev_kwh_100km=Decimal("18"),
        soc_inicial_pct=Decimal("60"),
        db=db,
        geocoder_http_client=dns_client,
        valhalla_http_client=dns_client,
        chargers_client=_EmptyChargersClient(db=db),
    )
    assert b_long.result.degraded_mode is True
    assert b_long.result.source == "local:geodesic_fallback+chargers_unavailable"
    assert b_long.result.best_stop is None
    assert b_long.result.stops == []
    assert b_long.result.total_charge_cost_eur == Decimal("0.00")
    assert any("cargadores" in w.lower() for w in b_long.result.warnings)
    assert "sin cargadores DC disponibles" in summarize_ev_route(b_long.result)
    assert_no_pii(b_long.result.model_dump_json(), context="ev_dns_long")

    # Caso 3: cruce marítimo Madrid -> Palma rechazado limpiamente
    with pytest.raises(EvRouteError, match=r"ferry|carretera"):
        run_ev_route_optimization(
            origin="Madrid",
            destination="Palma",
            bateria_kwh=Decimal("60"),
            consumo_ev_kwh_100km=Decimal("17"),
            db=db,
            geocoder_http_client=dns_client,
            valhalla_http_client=dns_client,
            chargers_client=_EmptyChargersClient(db=db),
        )


# ---------------------------------------------------------------------------
# 4. ruta cerca: offline_gazetteer / coords provenance + Valhalla verify warning
# ---------------------------------------------------------------------------


def test_nearby_fuel_provenance_and_valhalla_verify_warning(tmp_path: Path) -> None:
    """ruta cerca informa origen real (offline_gazetteer/coords) y avisa si Valhalla falla."""
    db = LocalDatabase(tmp_path / "nearby_prov.db")
    dns_client = httpx.Client(transport=httpx.MockTransport(_dns_error_transport))
    miteco_ok = MitecoClient(
        db=db,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json=_sample_miteco_json())
            )
        ),
    )
    # 1. Ciudad con Photon caído + --verificar-desvio con Valhalla caído
    b_city = run_nearby_fuel(
        location_query="Valladolid",
        fuel_type="G95E5",
        verify_detour=True,
        db=db,
        miteco_client=miteco_ok,
        geocoder_http_client=dns_client,
        valhalla_http_client=dns_client,
    )
    assert b_city.result.source.startswith("local:offline_gazetteer+")
    assert b_city.result.degraded_mode is True
    assert any(
        "No se pudo verificar el desvío real en Valhalla" in w for w in b_city.result.warnings
    )

    # 2. Coordenadas directas reportan local:coords+...
    b_coords = run_nearby_fuel(
        location_query="41.6523,-4.7245",
        fuel_type="G95E5",
        db=db,
        miteco_client=miteco_ok,
        geocoder_http_client=dns_client,
    )
    assert b_coords.result.source.startswith("local:coords+")


# ---------------------------------------------------------------------------
# 5. MCP contracts: mortgage prepayment degraded/annotation, CLI flags, summaries
# ---------------------------------------------------------------------------


def test_mcp_mortgage_prepayment_status_and_open_world_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """simulate_mortgage_prepayment declara openWorldHint=True y status='degraded' offline."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "mort_mcp.db"))

    async def _check_annotation() -> None:
        srv = create_mcp_server()
        tools = {t.name: t for t in await srv.list_tools()}
        assert tools["simulate_mortgage_prepayment"].annotations is not None
        assert tools["simulate_mortgage_prepayment"].annotations.open_world_hint is True

    asyncio.run(_check_annotation())

    res = simulate_mortgage_prepayment(
        capital_pendiente_eur=140000,
        diferencial_pct=0.80,
        plazo_meses=216,
        importe_amortizar_eur=10000,
        offline=True,
    )
    assert res["degraded_mode"] is True
    assert res["status"] == "degraded"


def test_mcp_no_cli_flags_in_cancellation_or_executive_report() -> None:
    """Elimina flags CLI en next_steps de baja/oposición y en informe MCP parcial."""
    assert rewrite_cli_flags_for_mcp("aporta (--fecha-aviso)") == "aporta (notice_date)"
    letter = generate_cancellation_letter(
        expiry_date="2027-01-15",
        reference_date="2026-12-22",
        insurer="Mapfre",
        document_type="oposicion-subida",
    )
    joined_steps = " ".join(letter["data"]["checklist"])
    assert "--tipo" not in joined_steps
    assert 'document_type="reclamacion-dgsfp"' in joined_steps
    assert any("PLAZO ORDINARIO VENCIDO" in w for w in letter["warnings"])
    assert all("--fecha-aviso" not in w for w in letter["warnings"])

    # Informe parcial vía compact_report no filtra `peseta seguros poliza.pdf --presupuesto`
    md, _ = render_recent_analyses_report(
        {
            "gas": {
                "executed_at": datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
                "source": "curated_tur_cnmc_gas:2026-10-01",
                "degraded_mode": True,
                "estimated_annual_savings_eur": Decimal("120.00"),
                "summary_label": "Gas RL2",
                "payload_json": "{}",
            }
        },
        generated_at=datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
    )

    class _FakeReport:
        markdown = md

        def model_copy(self, *, update: dict[str, Any]) -> Any:
            obj = _FakeReport()
            obj.markdown = update["markdown"]
            return obj

    comp_full = compact_report(_FakeReport(), detail_level="full")
    assert "peseta seguros" not in comp_full.markdown
    assert "--presupuesto" not in comp_full.markdown
    assert "audit_insurance_policies" in comp_full.markdown


def test_core_cancellation_oposicion_subida_out_of_window_warning() -> None:
    """oposicion-subida fuera de plazo ordinario sin preaviso tardío avisa al usuario."""
    res = core_generate_cancellation_letter(
        CancellationLetterInput(
            insurer="Mapfre",
            document_type="oposicion-subida",
            expiry_date=date(2027, 1, 15),
            reference_date=date(2026, 12, 22),
        )
    )
    assert res.window_status == "fuera_de_plazo"
    assert res.legal_deadlines.status == "WINDOW_CLOSED"
    assert any("PLAZO ORDINARIO VENCIDO" in w for w in res.warnings)


def test_summarize_fuel_route_reports_best_stop_even_when_degraded() -> None:
    """Con best_stop presente en modo degradado no imprime 'litros n/d' ni 'Sin precios'."""
    bundle = run_fuel_optimization(demo=True)
    deg_with_stop = bundle.result.model_copy(
        update={
            "degraded_mode": True,
            "source": "local:geodesic_fallback+mirror:github_miteco_snapshot",
        }
    )
    summary = summarize_fuel_route(deg_with_stop)
    assert "[degradado]" in summary
    assert "litros n/d" not in summary
    assert deg_with_stop.best_stop is not None
    assert deg_with_stop.best_stop.rotulo in summary

    deg_no_stop = bundle.result.model_copy(
        update={
            "degraded_mode": True,
            "best_stop": None,
            "stops": [],
            "degraded_reason": "MITECO no disponible",
            "estimated_trip_liters": Decimal("22.9"),
        }
    )
    s2 = summarize_fuel_route(deg_no_stop)
    assert "22.9 L est." in s2
    assert "Sin precios inventados" in s2


# ---------------------------------------------------------------------------
# 6. CLI hints (ferry + --zona -> --zona-climatica) + real subprocess airgap check
# ---------------------------------------------------------------------------


def test_cli_zona_typo_suggests_zona_climatica() -> None:
    """gas calefaccion --zona es alias válido y --zon sugiere '--zona-climatica' (no '--json')."""
    runner = CliRunner()
    ok = runner.invoke(
        app, ["gas", "calefaccion", "--m2", "95", "--zona", "D", "--json", "--no-input"]
    )
    assert ok.exit_code == 0
    res = runner.invoke(
        app, ["gas", "calefaccion", "--m2", "95", "--zon", "D", "--json", "--no-input"]
    )
    assert res.exit_code == 2
    assert "--zona-climatica" in res.output or "--zona" in res.output
    assert "'--json'" not in res.output


def test_cli_ferry_hint_mentions_ferry_and_ruta_cerca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Error de ruta imposible Madrid->Palma incluye pista útil sobre ferry y ruta cerca."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "ferry.db"))
    monkeypatch.setenv("NO_COLOR", "1")

    orig_getaddrinfo = socket.getaddrinfo
    orig_create_conn = socket.create_connection

    def _safe_gai(host: Any, *args: Any, **kwargs: Any) -> Any:
        if str(host) not in {"127.0.0.1", "localhost", "::1"}:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return orig_getaddrinfo(host, *args, **kwargs)

    def _safe_conn(address: Any, *args: Any, **kwargs: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else str(address)
        if str(host) not in {"127.0.0.1", "localhost", "::1"}:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return orig_create_conn(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _safe_gai)
    monkeypatch.setattr(socket, "create_connection", _safe_conn)

    runner = CliRunner()
    res = runner.invoke(app, ["ruta", "Madrid", "Palma", "--json", "--no-input"])
    assert res.exit_code == 1
    assert "ferry" in res.output.lower()
    assert "peseta ruta cerca" in res.output.lower()


@pytest.mark.parametrize(
    "argv",
    [
        ["ruta", "Madrid", "Valencia", "--json", "--no-input"],
        ["ruta", "--ev", "Madrid", "Valencia", "--bateria-kwh", "60", "--json", "--no-input"],
        ["luz", "--kwh-p1", "100", "--kwh-p2", "100", "--kwh-p3", "150", "--json", "--no-input"],
        ["gas", "--m3", "120", "--dias", "60", "--cp", "28013", "--json", "--no-input"],
        [
            "gas",
            "calefaccion",
            "--m2",
            "95",
            "--zona-climatica",
            "D",
            "--json",
            "--no-input",
        ],
        ["telco", "--fibra", "600", "--moviles", "50,25", "--json", "--no-input"],
        [
            "hipoteca",
            "amortizar",
            "--capital",
            "140000",
            "--diferencial",
            "0.80",
            "--plazo-meses",
            "216",
            "--importe",
            "10000",
            "--json",
            "--no-input",
        ],
        [
            "hipoteca",
            "cambiar",
            "--capital",
            "150000",
            "--diferencial-actual",
            "1.10",
            "--nuevo-tin",
            "2.40",
            "--plazo-meses",
            "240",
            "--json",
            "--no-input",
        ],
    ],
)
def test_subprocess_total_airgap_all_verticals_exit_zero_and_zero_pii(
    tmp_path: Path, argv: list[str]
) -> None:
    """Subproceso real con DNS totalmente bloqueado completa las 8 consultas clave con rc=0."""
    blocker_dir = tmp_path / "blocker"
    blocker_dir.mkdir(exist_ok=True)
    (blocker_dir / "sitecustomize.py").write_text(
        "import socket\n"
        "_orig_gai = socket.getaddrinfo\n"
        "_orig_conn = socket.create_connection\n"
        "_LOOP = {'127.0.0.1', 'localhost', '::1'}\n"
        "def _gai(host, *a, **kw):\n"
        "    if host is not None and str(host) not in _LOOP:\n"
        "        raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')\n"
        "    return _orig_gai(host, *a, **kw)\n"
        "def _conn(addr, *a, **kw):\n"
        "    h = addr[0] if isinstance(addr, tuple) else str(addr)\n"
        "    if str(h) not in _LOOP:\n"
        "        raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')\n"
        "    return _orig_conn(addr, *a, **kw)\n"
        "socket.getaddrinfo = _gai\n"
        "socket.create_connection = _conn\n",
        encoding="utf-8",
    )
    import os

    env = os.environ.copy()
    env.pop("PESETA_API_URL", None)
    env.pop("ORS_API_KEY", None)
    env.pop("PESETA_VALHALLA_URL", None)
    env.pop("PESETA_DISABLE_MIRROR", None)
    env["PYTHONPATH"] = str(blocker_dir)
    env["HOME"] = str(tmp_path)
    env["XDG_DATA_HOME"] = str(tmp_path / "share")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
    env["PESETA_DB_PATH"] = str(tmp_path / "airgap.db")
    env["NO_COLOR"] = "1"
    env["COLUMNS"] = "80"

    proc = subprocess.run(
        [sys.executable, "-m", "peseta_cli", *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"argv={argv} stderr={proc.stderr}"
    assert "Traceback" not in proc.stderr
    assert "\x1b[" not in proc.stdout
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, dict)
    assert_no_pii(proc.stdout, context=f"airgap:{argv}")
    db_file = tmp_path / "airgap.db"
    if db_file.exists():
        assert db_file.stat().st_size < 1_048_576
