"""Tests unitarios de PostgresServerRepository (pool mockeado), NER Presidio, VPS y MCP config."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest

from peseta_cli.ai.errors import NerUnavailableError
from peseta_cli.ai.privacy import (
    NerEntitySpan,
    PresidioSpacyNerRedactor,
    _apply_ner_spans,
    redact_document_two_layer,
)
from peseta_cli.clients.vps import VpsClient, VpsUnavailableError
from peseta_cli.mcp.configurator import configure_mcp_client, resolve_target_config_path
from peseta_core.fuel.models import FuelError, FuelRouteRequest, GeoPoint
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.db.repository import (
    CnmcOfferRecord,
    GeocodeCacheEntry,
    MitecoStationRecord,
    PostgresServerRepository,
    PvpcRow,
)
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary
from peseta_server.workers.runner import run_worker_cycle, seed_cnmc_lkg_if_empty

pytestmark = pytest.mark.unit


class _FakeConn:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.executemany_calls: list[tuple[str, int]] = []
        self.pvpc_rows: list[dict[str, Any]] = []
        self.cnmc_lkg_row: dict[str, Any] | None = None
        self.cnmc_last_row: dict[str, Any] | None = None
        self.cnmc_offers: list[dict[str, Any]] = []
        self.corridor_rows: list[dict[str, Any]] = []
        self.geocode_row: dict[str, Any] | None = None
        self._snapshot_seq = 0

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield self

    async def execute(self, sql: str, *args: Any) -> str:
        self.executed.append(sql)
        return "OK"

    async def executemany(self, sql: str, records: list[Any]) -> None:
        self.executemany_calls.append((sql, len(records)))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        now = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)
        if "INSERT INTO cnmc_snapshots" in sql:
            self._snapshot_seq += 1
            if "rejected" in sql:
                self.cnmc_last_row = {"status": "rejected", "error_detail": str(args[2])}
            else:
                self.cnmc_last_row = {"status": "valid", "error_detail": None}
                self.cnmc_lkg_row = {
                    "snapshot_id": self._snapshot_seq,
                    "fetched_at": args[0],
                    "offer_count": args[1],
                }
            return self._snapshot_seq
        return now

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        if "FROM cnmc_snapshots" in sql and "is_lkg = TRUE" in sql:
            return self.cnmc_lkg_row
        if "FROM cnmc_snapshots" in sql:
            return self.cnmc_last_row
        if "FROM geocode_cache" in sql:
            return self.geocode_row
        return None

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "FROM pvpc_hourly" in sql:
            return self.pvpc_rows
        if "FROM cnmc_offers" in sql:
            return self.cnmc_offers
        if "FROM fuel_stations" in sql:
            return self.corridor_rows
        return []


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self.conn


def test_postgres_server_repository_crud_queries_with_mock_pool() -> None:
    """Cubre DDL, health, PVPC, CNMC LKG/rejected, MITECO ANALYZE, corredor y geocache."""
    conn = _FakeConn()
    repo = PostgresServerRepository(_FakePool(conn))  # type: ignore[arg-type]
    now = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)

    async def _exercise() -> None:
        await repo.ensure_schema()
        assert any("CREATE EXTENSION IF NOT EXISTS postgis" in q for q in conn.executed)

        assert await repo.upsert_pvpc_rows([]) == 0
        rows_in = [PvpcRow(ts_utc=now, geo_id=8741, price_eur_kwh=Decimal("0.1450"), period="P2")]
        assert await repo.upsert_pvpc_rows(rows_in) == 1
        conn.pvpc_rows = [
            {"ts_utc": now, "geo_id": 8741, "price_eur_kwh": "0.145000", "period": "P2 "}
        ]
        got_pvpc = await repo.get_pvpc_rows(
            8741, now - timedelta(hours=1), now + timedelta(hours=1)
        )
        assert len(got_pvpc) == 1 and got_pvpc[0].period == "P2"

        assert await repo.get_active_cnmc_lkg() is None
        offer = CnmcOfferRecord(
            offer_id="o1",
            marketer="M",
            tariff_name="T",
            mode="three_periods",
            energy_p1=Decimal("0.15"),
            energy_p2=Decimal("0.11"),
            energy_p3=Decimal("0.08"),
            power_p1_day=Decimal("0.08"),
            power_p2_day=Decimal("0.01"),
            conditions_json={"notes": "ok"},
        )
        sid = await repo.record_cnmc_valid_snapshot([offer], fetched_at=now)
        assert sid == 1
        conn.cnmc_offers = [
            {
                "offer_id": "o1",
                "marketer": "M",
                "tariff_name": "T",
                "mode": "three_periods",
                "energy_p1": "0.15",
                "energy_p2": "0.11",
                "energy_p3": "0.08",
                "power_p1_day": "0.08",
                "power_p2_day": "0.01",
                "indexed_fee_eur_month": "0.00",
                "conditions_json": '{"notes": "ok"}',
                "valid_from": None,
            }
        ]
        rid = await repo.record_cnmc_rejected_snapshot("parse fail", offer_count=0, fetched_at=now)
        assert rid == 2

        lkg = await repo.get_active_cnmc_lkg()
        assert lkg is not None
        assert lkg.last_attempt_status == "rejected"
        assert lkg.last_attempt_error == "parse fail"
        assert len(lkg.offers) == 1

        health = await repo.get_health()
        assert health.db_ok and health.cnmc_last_status == "rejected"

        assert await repo.upsert_miteco_stations([], now.date()) == 0
        st = MitecoStationRecord(
            station_id="5170",
            rotulo="REPSOL",
            municipality="Chinchilla",
            province="ALBACETE",
            address="A-31 KM 86",
            schedule="24H",
            lat=38.937583,
            lon=-1.758,
            latest_prices={"G95E5": "1.459"},
            updated_at=now,
        )
        assert await repo.upsert_miteco_stations([st], now.date()) == 1
        assert any("ANALYZE fuel_stations" in q for q in conn.executed)

        empty_corridor, empty_avg, empty_ts = await repo.query_corridor_stations(
            "LINESTRING(-4.5 42.0, -3.7 40.4)",
            "G95E5",
            4000,
            Decimal("240.0"),
        )
        assert empty_corridor == [] and empty_avg is None and empty_ts is None

        conn.corridor_rows = [
            {
                "station_id": "5170",
                "rotulo": "REPSOL",
                "municipality": "Chinchilla",
                "province": "ALBACETE",
                "address": "A-31 KM 86",
                "schedule": "24H",
                "lat": 38.937583,
                "lon": -1.758,
                "price_eur_l": "1.459",
                "route_progress": "0.42",
                "segment_azimuth_deg": 180.0,
                "corridor_avg_price": "1.512",
                "updated_at": now,
            }
        ]
        stations, avg, updated_ts = await repo.query_corridor_stations(
            "LINESTRING(-4.5 42.0, -3.7 40.4)",
            "G95E5",
            4000,
            Decimal("240.0"),
        )
        assert len(stations) == 1 and avg == Decimal("1.5120") and updated_ts == now

        assert await repo.get_geocode_cache("madrid", now_utc=now) is None
        entry = GeocodeCacheEntry(
            query_norm="madrid",
            lat=40.4168,
            lon=-3.7038,
            display_name="Madrid, España",
            provider="photon",
            expires_at=now + timedelta(days=30),
        )
        await repo.put_geocode_cache(entry)
        conn.geocode_row = {
            "query_norm": "madrid",
            "lat": 40.4168,
            "lon": -3.7038,
            "display_name": "Madrid, España",
            "provider": "photon",
            "expires_at": now + timedelta(days=30),
        }
        hit = await repo.get_geocode_cache("madrid", now_utc=now)
        assert hit is not None and hit.display_name == "Madrid, España"

    asyncio.run(_exercise())


def test_presidio_spacy_ner_redactor_branches_with_mock_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre PresidioSpacyNerRedactor: modelo disponible, ausente, ImportError y spans NER."""
    # 1. Falta presidio_analyzer -> fail closed con NerUnavailableError si allow_external_llm
    monkeypatch.setitem(sys.modules, "presidio_analyzer", None)
    red_missing = PresidioSpacyNerRedactor()
    assert not red_missing.is_available()
    assert "peseta[ai]" in red_missing.unavailable_reason()
    with pytest.raises(NerUnavailableError):
        red_missing.detect_entities("Carlos Pérez")

    # 2. Falta modelo español de spaCy
    fake_spacy = ModuleType("spacy")
    fake_spacy.util = SimpleNamespace(is_package=lambda _name: False)  # type: ignore[attr-defined]
    fake_presidio = ModuleType("presidio_analyzer")
    fake_nlp_mod = ModuleType("presidio_analyzer.nlp_engine")

    class _FakeAnalyzer:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def analyze(self, text: str, language: str, entities: list[str]) -> list[Any]:
            idx = text.find("Laura Gómez")
            items: list[Any] = []
            if idx >= 0:
                items.append(
                    SimpleNamespace(entity_type="PERSON", start=idx, end=idx + 11, score=0.9)
                )
            loc = text.find("Sevilla")
            if loc >= 0:
                items.append(
                    SimpleNamespace(entity_type="LOCATION", start=loc, end=loc + 7, score=0.8)
                )
            return items

    class _FakeProvider:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def create_engine(self) -> object:
            return object()

    fake_presidio.AnalyzerEngine = _FakeAnalyzer  # type: ignore[attr-defined]
    fake_nlp_mod.NlpEngineProvider = _FakeProvider  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "spacy", fake_spacy)
    monkeypatch.setitem(sys.modules, "presidio_analyzer", fake_presidio)
    monkeypatch.setitem(sys.modules, "presidio_analyzer.nlp_engine", fake_nlp_mod)

    red_no_model = PresidioSpacyNerRedactor()
    assert not red_no_model.is_available()
    assert "spaCy" in red_no_model.unavailable_reason()

    # 3. Modelo es_core_news_md disponible: PERSON -> PERSONA, LOCATION -> DIRECCION + calle regex
    fake_spacy.util = SimpleNamespace(  # type: ignore[attr-defined]
        is_package=lambda name: name == "es_core_news_md"
    )
    red_ok = PresidioSpacyNerRedactor()
    assert red_ok.is_available()
    sample = "Titular Laura Gómez en Calle Alcalá 42 de Sevilla."
    spans = red_ok.detect_entities(sample)
    assert any(s.entity_type == "PERSONA" for s in spans)
    assert any(s.entity_type == "DIRECCION" for s in spans)

    two_layer = redact_document_two_layer(sample, allow_external_llm=True, ner_redactor=red_ok)
    assert "[PERSONA_1]" in two_layer.redacted_text
    assert "[DIRECCION_1]" in two_layer.redacted_text

    # Solapes, fuera de rango y espacios en _apply_ner_spans
    applied, cnt = _apply_ner_spans(
        "[PERSONA_1] abc ",
        [
            NerEntitySpan(entity_type="PERSONA", start=-1, end=3),
            NerEntitySpan(entity_type="PERSONA", start=0, end=5),  # solapa placeholder
            NerEntitySpan(entity_type="DIRECCION", start=15, end=16),  # solo blanco
            NerEntitySpan(entity_type="PERSONA", start=12, end=15),  # válido
        ],
    )
    assert cnt == 1 and applied == "[PERSONA_1] [PERSONA_1] "


def test_mcp_configurator_all_targets_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cubre rutas XDG/HOME para claude/cursor/vscode/opencode y errores de JSON raíz/clave."""
    fake_home = tmp_path / "home"
    xdg_cfg = tmp_path / "xdg_cfg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    assert resolve_target_config_path("claude").name == "claude_desktop_config.json"
    assert resolve_target_config_path("cursor") == fake_home / ".cursor" / "mcp.json"
    assert resolve_target_config_path("vscode") == xdg_cfg / "Code" / "User" / "mcp.json"
    assert resolve_target_config_path("opencode") == xdg_cfg / "opencode" / "opencode.json"

    for tgt in ("claude", "vscode", "opencode"):
        cfg_file = tmp_path / f"{tgt}.json"
        res = configure_mcp_client(tgt, config_path=cfg_file)  # type: ignore[arg-type]
        assert res.changed and cfg_file.exists()

    bad_root = tmp_path / "bad_root.json"
    bad_root.write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(ValueError, match="objeto JSON"):
        configure_mcp_client("cursor", config_path=bad_root)

    for tgt, key in (("cursor", "mcpServers"), ("vscode", "servers"), ("opencode", "mcp")):
        bad_sec = tmp_path / f"bad_{tgt}.json"
        bad_sec.write_text(json.dumps({key: "invalid"}), encoding="utf-8")
        with pytest.raises(ValueError, match=key):
            configure_mcp_client(tgt, config_path=bad_sec)  # type: ignore[arg-type]


def test_vps_client_endpoints_errors_workers_and_optimizer_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cubre VpsClient (pvpc/cnmc/fuel/geocode/errores), workers/runner y Maps URL en optimizer."""
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    assert VpsClient.from_env() is None
    monkeypatch.setenv("PESETA_API_URL", "http://127.0.0.1:8010/")
    env_client = VpsClient.from_env()
    assert env_client is not None and env_client.base_url == "http://127.0.0.1:8010"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/pvpc":
            return httpx.Response(
                200,
                json={
                    "rows": [{"ts_utc": "2026-12-18T00:00:00Z", "price_eur_kwh": "0.145"}],
                    "data_freshness": "2026-12-18T01:00:00Z",
                    "warnings": ["w1"],
                },
            )
        if path == "/v1/tariffs/cnmc":
            return httpx.Response(
                200,
                json={
                    "snapshot_id": 7,
                    "fetched_at": "2026-12-18T01:00:00Z",
                    "offers": [
                        {
                            "offer_id": "o1",
                            "marketer": "M",
                            "tariff_name": "T",
                            "mode": "three_periods",
                            "power_p1_day": "0.08",
                            "power_p2_day": "0.01",
                            "energy_p1": "0.15",
                            "energy_p2": "0.11",
                            "energy_p3": "0.08",
                        }
                    ],
                },
            )
        if path == "/v1/geocode":
            return httpx.Response(
                200,
                json={"lat": 42.0, "lon": -4.5, "display_name": "Palencia", "cached": True},
            )
        if path == "/v1/fuel/optimize-route":
            return httpx.Response(422, json={"detail": "Ruta fuera de España"})
        return httpx.Response(503)

    vps = VpsClient(
        "http://vps.local",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    prices, fresh, warns = vps.get_pvpc(date(2026, 12, 18), date(2026, 12, 18))
    assert len(prices) == 1 and fresh is not None and warns == ["w1"]

    snap_id, tariffs, _, _ = vps.get_cnmc_tariffs()
    assert snap_id == "7" and len(tariffs) == 1

    pt, src, cached = vps.geocode("Palencia")
    assert abs(pt.lat - 42.0) < 1e-4 and cached is True and src == "vps:geocode"

    with pytest.raises(FuelError, match="Ruta fuera de España"):
        vps.optimize_fuel_route(FuelRouteRequest(origin="48.8,2.3", destination="48.9,2.4"))

    bad_vps = VpsClient(
        "http://vps.local",
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=["not-dict"]))
        ),
    )
    with pytest.raises(VpsUnavailableError):
        bad_vps.geocode("Madrid")

    # Worker seeding + error isolation y FuelRouteOrchestrator con maps_url + waypoints
    class _StubValhalla:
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

    async def _worker_and_orch() -> None:
        repo = InMemoryServerRepository()
        assert await seed_cnmc_lkg_if_empty(repo) is True
        assert await seed_cnmc_lkg_if_empty(repo) is False

        # run_worker_cycle debe aislar errores de red sin abortar (sin red real en unit tests)
        async def _boom_miteco(_repo: Any) -> Any:
            raise OSError("MITECO offline mock")

        async def _boom_pvpc(_repo: Any, _s: Any, _e: Any) -> int:
            raise TimeoutError("REE offline mock")

        async def _boom_cnmc(_repo: Any, **_kw: Any) -> Any:
            raise OSError("CNMC offline mock")

        monkeypatch.setattr("peseta_server.workers.runner.fetch_and_ingest_cnmc_live", _boom_cnmc)
        monkeypatch.setattr("peseta_server.workers.runner.ingest_miteco", _boom_miteco)
        monkeypatch.setattr("peseta_server.workers.runner.ingest_pvpc_range", _boom_pvpc)
        await run_worker_cycle(repo)

        orch = FuelRouteOrchestrator(
            repo=repo, valhalla=_StubValhalla(), geocoder=GeocoderService(repo)
        )
        res = await orch.optimize(
            FuelRouteRequest(
                maps_url="https://www.google.com/maps/dir/42.0,-4.5/41.6,-4.7/40.4,-3.7",
                fuel_type="G95E5",
                liters_to_refuel=Decimal("40"),
            )
        )
        assert res.best_stop is None
        assert res.assumptions

    asyncio.run(_worker_and_orch())

    # Cobertura adicional ORS / Maps short URL error & consent branches
    from peseta_cli.services.fuel import _ors_geocode, _ors_route, expand_maps_short_url

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                302, headers={"Location": "https://consent.google.com/m?x=1"}
            )
        )
    ) as exp_client:
        assert "consent.google." in expand_maps_short_url(
            "https://maps.app.goo.gl/abc", http_client=exp_client
        )

    def _ors_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"features": []})

    with httpx.Client(transport=httpx.MockTransport(_ors_err)) as ors_client:
        with pytest.raises(FuelError):
            _ors_geocode("99.0,-3.7", "k", ors_client)
        with pytest.raises(FuelError, match="no encontró coordenadas"):
            _ors_geocode("DesconocidaXYZ", "k", ors_client)
        with pytest.raises(FuelError, match="OpenRouteService"):
            _ors_route(
                [GeoPoint(lat=40.4, lon=-3.7), GeoPoint(lat=41.6, lon=-4.7)],
                "k",
                ors_client,
            )

    # MitecoClient: cache hit, espejo oficial tras 503 primario, raíz no-objeto y fallback offline
    import tempfile

    from peseta_cli.clients.miteco import MitecoClient, MitecoFetchResult
    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_cli.storage.db import LocalDatabase
    from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
    from peseta_core.electricity.simulator import HourlyPricePoint
    from peseta_core.privacy import DNI_LETTERS

    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "cli_cov.db"
        db = LocalDatabase(db_path)
        calls = 0

        def _miteco_mirror_handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "Fecha": "18/12/2026 01:00:00",
                    "ListaEESSPrecio": [
                        {
                            "IDEESS": "9001",
                            "Rótulo": "LOWCOST",
                            "Municipio": "Palencia",
                            "Provincia": "PALENCIA",
                            "Dirección": "AVDA CASTILLA 1",
                            "Horario": "24H",
                            "Latitud": "42,0100",
                            "Longitud (WGS84)": "-4,5300",
                            "Precio Gasolina 95 E5": "1,299",
                            "Precio Gasoleo A": "",
                        },
                        {
                            "IDEESS": "BAD",
                            "Latitud": "",
                            "Longitud (WGS84)": "",
                        },
                    ],
                },
            )

        mc = MitecoClient(
            db=db,
            http_client=httpx.Client(transport=httpx.MockTransport(_miteco_mirror_handler)),
        )
        res_mirror: MitecoFetchResult = mc.fetch_stations(offline=False)
        assert res_mirror.source == "miteco_direct"
        assert res_mirror.warnings and "espejo" in res_mirror.warnings[0]
        assert len(res_mirror.stations) == 1

        # Segundo hit devuelve caché SQLite (0 HTTP adicionales)
        res_cached = mc.fetch_stations(offline=False)
        assert res_cached.source == "sqlite_cache:miteco"

        # Sin caché fresca + offline -> modo degradado vacío o cache stale
        mc_offline = MitecoClient(db=LocalDatabase(Path(td) / "empty_m.db"))
        res_off = mc_offline.fetch_stations(offline=True)
        assert res_off.degraded_mode is True and res_off.stations == []

        # Combinación Datadis horario + maxímetro + offline sin QR (toma ref_tariff[0])
        hourly_csv = Path(td) / "hourly.csv"
        maxi_csv = Path(td) / "maxi.csv"
        rem = int("0021000000000101") % 529
        cups = f"ES0021000000000101{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
        h_lines = ["CUPS;Fecha;Hora;Consumo_kWh"]
        for h_idx in range(1, 25):
            h_lines.append(f"{cups};2026/12/15;{h_idx};0,50")
        hourly_csv.write_text("\n".join(h_lines), encoding="utf-8")
        maxi_csv.write_text(
            f"CUPS;Fecha;Hora;Potencia_Maxima_kW\n{cups};2026/12/15;12:00;3,80\n",
            encoding="utf-8",
        )
        pts = [
            HourlyPricePoint(ts_utc=dt.astimezone(UTC), price_eur_kwh=Decimal("0.12"))
            for dt in hours_in_local_day(date(2026, 12, 15), MADRID_TZ)
        ]
        db.upsert_pvpc_prices(8741, pts, fetched_at=datetime.now(UTC))
        elec_bundle = run_electricity_simulation(
            datadis_hourly_path=hourly_csv,
            datadis_maximeter_path=maxi_csv,
            offline=True,
            db=db,
        )
        assert elec_bundle.output.input_mode == "datadis"
        assert elec_bundle.output.report.power_recommendation.confidence == "exact"

    # Worker ingest_miteco: failover entre mirrors y rechazo de raíz JSON no-objeto
    from peseta_server.workers.miteco import ingest_miteco

    async def _miteco_worker_failover() -> None:
        repo = InMemoryServerRepository()
        m_calls = 0

        def m_handler(request: httpx.Request) -> httpx.Response:
            nonlocal m_calls
            m_calls += 1
            if m_calls == 1:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={
                    "Fecha": "18/12/2026 01:00:00",
                    "ListaEESSPrecio": [
                        {
                            "IDEESS": "5170",
                            "Rótulo": "REPSOL",
                            "Municipio": "Chinchilla",
                            "Provincia": "ALBACETE",
                            "Dirección": "A-31 KM 86",
                            "Horario": "24H",
                            "Latitud": "38,937583",
                            "Longitud (WGS84)": "-1,758000",
                            "Precio Gasolina 95 E5": "1,459",
                        }
                    ],
                },
            )

        res = await ingest_miteco(
            repo,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(m_handler)),
            urls=["https://m1.local/miteco", "https://m2.local/miteco"],
            retry_delay=0.0,
            min_stations=1,
        )
        assert res.persisted_count == 1
        assert any("failover" in w for w in res.warnings)

        with pytest.raises(ValueError, match="no es objeto"):
            await ingest_miteco(
                repo,
                http_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[1, 2]))
                ),
                url="https://m-bad.local",
                retry_delay=0.0,
            )

    asyncio.run(_miteco_worker_failover())

    # parse_ree_pvpc_rows errores + HttpValhallaClient HTTP 400 / shape inválido
    from peseta_server.routing.valhalla import HttpValhallaClient
    from peseta_server.workers.pvpc import ingest_pvpc_range, parse_ree_pvpc_rows

    with pytest.raises(ValueError, match="included"):
        parse_ree_pvpc_rows({"included": []})
    with pytest.raises(ValueError, match=r"attributes\.values"):
        parse_ree_pvpc_rows({"included": [{"id": "999", "attributes": {}}]})
    with pytest.raises(ValueError, match="puntos horarios"):
        parse_ree_pvpc_rows(
            {"included": [{"id": "1001", "attributes": {"values": [{"value": None}]}}]}
        )

    async def _valhalla_and_pvpc_errors() -> None:
        repo = InMemoryServerRepository()
        with pytest.raises(ValueError, match="raíz no es objeto"):
            await ingest_pvpc_range(
                repo,
                date(2026, 12, 17),
                date(2026, 12, 17),
                http_client=httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[]))
                ),
                retry_delay=0.0,
            )

        bad_valhalla = HttpValhallaClient(
            "http://valhalla.local",
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(400, json={"error": "no route"})
                )
            ),
            max_retries=0,
        )
        assert await bad_valhalla.health() is False
        with pytest.raises(FuelError):
            await bad_valhalla.base_route(
                [GeoPoint(lat=40.4, lon=-3.7), GeoPoint(lat=42.0, lon=-4.5)]
            )
        with pytest.raises(FuelError):
            await bad_valhalla.sources_to_targets(
                [GeoPoint(lat=40.4, lon=-3.7)], [GeoPoint(lat=42.0, lon=-4.5)]
            )

    asyncio.run(_valhalla_and_pvpc_errors())
