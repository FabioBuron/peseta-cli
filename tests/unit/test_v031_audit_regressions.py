"""Tests de regresión para los hallazgos P0/P1/P2 de la auditoría end-to-end v0.3.1."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import load_curated_gas_tariffs, load_curated_telco_catalog
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import (
    ElectricityTariff,
    HourlyPricePoint,
    compare_tariffs,
    simulate_bill,
)
from peseta_core.fuel.models import FuelError, GeoPoint, StationCandidate
from peseta_core.fuel.optimizer import optimize_fuel_stops
from peseta_core.insurance import (
    CoverageItem,
    GroundedField,
    InsurancePolicyExtracted,
    InsuranceRenewalComparisonResult,
    PolicyGeneralConditions,
    PolicyParticularConditions,
    compare_insurance_renewals,
)
from peseta_core.privacy import assert_no_pii, is_valid_spanish_plate, redact_pii
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    optimize_telco_bundle,
)
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.main import create_app
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import (
    HttpValhallaClient,
    ValhallaMatrixEntry,
    ValhallaRouteSummary,
    _parse_valhalla_route_response,
)
from peseta_server.workers.cnmc import ingest_cnmc_payload, parse_cnmc_public_electricity_offers
from peseta_server.workers.miteco import ingest_miteco
from peseta_server.workers.runner import should_refresh_daily_tariffs

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# P0 1.1 — Falso positivo MATRICULA en unidades físicas / códigos 3 letras
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sample",
    [
        "Consumo anualizado: 3893 kWh/año",
        "Umbral RL1: 3650 kWh",
        "Producción anual: 1200 MWh",
        "Planta solar de 5000 kWp",
        "Motor a 4500 RPM",
        "Referencia 2026 PDF y 3000 GLP",
        "Importe 1500 GBP / 1000 CHF",
    ],
)
def test_p0_1_1_units_not_flagged_as_spanish_plate(sample: str) -> None:
    """Unidades y códigos comunes de 3 letras jamás disparan falso positivo MATRICULA."""
    assert assert_no_pii(sample, context="unit-regression") == sample
    assert not redact_pii(sample).has_pii


@pytest.mark.parametrize(
    "plate",
    ["1234 bcd", "4821-kzt", "4821 KZT", "1234BCD", "M-1234-AB"],
)
def test_p0_1_1_real_and_adversarial_plates_still_redacted(plate: str) -> None:
    """Matrículas reales y adversariales en minúsculas o con separadores siguen bloqueándose."""
    assert is_valid_spanish_plate(plate) is True
    res = redact_pii(f"Vehículo con matrícula {plate}")
    assert res.has_pii
    assert any(f.entity_type == "MATRICULA" for f in res.findings)


def test_p0_1_1_cli_luz_bono_social_and_gas_rl2_no_pii_false_positive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Los comandos reales luz (3893 kWh) y gas (3650 kWh) salen 0 sin falso positivo."""
    db_path = tmp_path / "audit_p011.db"
    db = LocalDatabase(db_path)
    today = datetime.now(MADRID_TZ).date()
    for offset in range(32):
        day = today - timedelta(days=offset)
        pts = [
            HourlyPricePoint(ts_utc=dt.astimezone(UTC), price_eur_kwh=Decimal("0.12"))
            for dt in hours_in_local_day(day, MADRID_TZ)
        ]
        db.upsert_pvpc_prices(8741, pts, fetched_at=datetime.now(UTC))

    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    monkeypatch.delenv("PESETA_API_URL", raising=False)
    runner = CliRunner()

    res_luz = runner.invoke(
        app,
        [
            "luz",
            "--kwh-p1",
            "100",
            "--kwh-p2",
            "100",
            "--kwh-p3",
            "120",
            "--dias",
            "30",
            "--bono-social",
            "vulnerable",
            "--sin-permanencia",
            "--offline",
            "--json",
        ],
    )
    assert res_luz.exit_code == 0, res_luz.stderr
    luz_data = json.loads(res_luz.stdout)
    assert any("RD 897/2017" in w for w in luz_data["warnings"])
    assert any("exclusivamente a la tarifa regulada PVPC" in w for w in luz_data["warnings"])

    res_gas = runner.invoke(
        app,
        ["gas", "--kwh", "600", "--dias", "60", "--peaje", "RL2", "--offline", "--json"],
    )
    assert res_gas.exit_code == 0, res_gas.stderr
    gas_data = json.loads(res_gas.stdout)
    assert gas_data["toll_mismatch"] is True


# ---------------------------------------------------------------------------
# P0 1.2 — Bono Social exclusivo de PVPC (RD 897/2017)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("discount_rate", "severe"),
    [
        (Decimal("0.35"), False),
        (Decimal("0.50"), True),
    ],
)
def test_p0_1_2_bono_social_discount_only_applies_to_pvpc(
    discount_rate: Decimal,
    severe: bool,
) -> None:
    """RD 897/2017: el descuento aplica solo a PVPC; la financiación obligatoria a todas."""
    tariffs = [
        ElectricityTariff(
            offer_id="pvpc-20td",
            marketer="COR Referencia",
            tariff_name="PVPC 2.0TD",
            mode="pvpc",
            power_p1_eur_kw_year=Decimal("26.90"),
            power_p2_eur_kw_year=Decimal("0.80"),
            energy_p1_eur_kwh=Decimal("0.18"),
            energy_p2_eur_kwh=Decimal("0.13"),
            energy_p3_eur_kwh=Decimal("0.09"),
        ),
        ElectricityTariff(
            offer_id="free-fixed",
            marketer="Barcelona Energia",
            tariff_name="Fija 24h",
            mode="fixed_24h",
            power_p1_eur_kw_year=Decimal("26.90"),
            power_p2_eur_kw_year=Decimal("0.80"),
            energy_p1_eur_kwh=Decimal("0.12"),
            energy_p2_eur_kwh=Decimal("0.12"),
            energy_p3_eur_kwh=Decimal("0.12"),
        ),
        ElectricityTariff(
            offer_id="free-3p",
            marketer="Libre 3P",
            tariff_name="Tres Periodos",
            mode="three_periods",
            power_p1_eur_kw_year=Decimal("26.90"),
            power_p2_eur_kw_year=Decimal("0.80"),
            energy_p1_eur_kwh=Decimal("0.17"),
            energy_p2_eur_kwh=Decimal("0.12"),
            energy_p3_eur_kwh=Decimal("0.08"),
        ),
        ElectricityTariff(
            offer_id="free-idx",
            marketer="Libre Indexada",
            tariff_name="Indexada",
            mode="indexed",
            power_p1_eur_kw_year=Decimal("26.90"),
            power_p2_eur_kw_year=Decimal("0.80"),
            energy_p1_eur_kwh=Decimal("0.13"),
            energy_p2_eur_kwh=Decimal("0.10"),
            energy_p3_eur_kwh=Decimal("0.07"),
            indexed_fee_eur_month=Decimal("3.00"),
        ),
    ]

    for tariff in tariffs:
        sim = simulate_bill(
            tariff=tariff,
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            territory="PENINSULA_BALEARES",
            consumption_p1_kwh=Decimal("100"),
            consumption_p2_kwh=Decimal("100"),
            consumption_p3_kwh=Decimal("120"),
            bono_social_active=True,
            bono_social_discount_rate=discount_rate,
            bono_social_severe=severe,
        )
        assert sim.bono_social_financing_eur > Decimal("0.00")
        if tariff.mode == "pvpc":
            assert sim.bono_social_discount_eur > Decimal("0.00")
        else:
            assert sim.bono_social_discount_eur == Decimal("0.00")

    report = compare_tariffs(
        baseline_total_eur=Decimal("80.00"),
        tariffs=tariffs,
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        territory="PENINSULA_BALEARES",
        consumption_p1_kwh=Decimal("100"),
        consumption_p2_kwh=Decimal("100"),
        consumption_p3_kwh=Decimal("120"),
        bono_social_active=True,
        bono_social_discount_rate=discount_rate,
        bono_social_severe=severe,
    )
    assert any("exclusivamente a la tarifa regulada PVPC" in w for w in report.warnings)


# ---------------------------------------------------------------------------
# P0 1.3 — Art. 22 LCS sobre prev_pc.expiry_date + JSON + --fecha-aviso
# ---------------------------------------------------------------------------


def _audit_renewal_pair() -> tuple[InsurancePolicyExtracted, InsurancePolicyExtracted]:
    prev = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Aseguradora Audit S.A.",
            product_name="Auto Clásica",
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
                    deductible_eur=GroundedField(
                        value=Decimal("0.00"), source_quote="0,00 EUR", page_number=1
                    ),
                    source_quote="Lunas sin franquicia",
                    page_number=1,
                )
            ],
        ),
        general_conditions=PolicyGeneralConditions(),
    )
    curr = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Aseguradora Audit S.A.",
            product_name="Auto Clásica Renovación",
            line_of_business="AUTO",
            annual_premium_eur=GroundedField(
                value=Decimal("592.80"), source_quote="592,80 EUR", page_number=1
            ),
            expiry_date=GroundedField(
                value=date(2028, 1, 15), source_quote="15/01/2028", page_number=1
            ),
            coverages=[
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("120.00"), source_quote="120,00 EUR", page_number=1
                    ),
                    source_quote="Lunas franquicia 120 EUR",
                    page_number=1,
                )
            ],
        ),
        general_conditions=PolicyGeneralConditions(),
    )
    return prev, curr


def test_p0_1_3_renewal_art22_deadline_json_and_notice_date_cli(tmp_path: Path) -> None:
    """Reproduce caso exacto auditoría: 520->592.80, lunas 0->120, prev=2027-01-15, aviso tardío."""
    prev, curr = _audit_renewal_pair()
    res = compare_insurance_renewals(
        prev,
        curr,
        reference_date=date(2026, 12, 21),
        notice_date=date(2026, 12, 21),
    )
    assert res.legal_deadlines.expiry_date == date(2027, 1, 15)
    assert res.legal_deadlines.policyholder_cancel_deadline == date(2026, 12, 15)
    assert res.legal_deadlines.insurer_notice_deadline == date(2026, 11, 15)
    assert res.legal_deadlines.status == "WINDOW_CLOSED"
    assert res.insurer_notice_violation is True
    assert res.insurer_notice_alert is not None
    assert "art. 22.3 LCS" in res.insurer_notice_alert
    assert any("art. 22.3 LCS" in w for w in res.warnings)

    prev_file = tmp_path / "prev.json"
    curr_file = tmp_path / "curr.json"
    prev_file.write_text(prev.model_dump_json(), encoding="utf-8")
    curr_file.write_text(curr.model_dump_json(), encoding="utf-8")

    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        [
            "seguros",
            "comparar",
            str(prev_file),
            str(curr_file),
            "--fecha-aviso",
            "2026-12-21",
            "--fecha-referencia",
            "2026-12-21",
            "--json",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.stderr
    parsed = InsuranceRenewalComparisonResult.model_validate_json(cli_res.stdout)
    assert parsed.legal_deadlines.policyholder_cancel_deadline == date(2026, 12, 15)
    assert parsed.legal_deadlines.status == "WINDOW_CLOSED"
    assert parsed.insurer_notice_violation is True
    assert parsed.source == "json_local"

    # Protección anti-symlink en JSON de entrada
    sym = tmp_path / "sym.json"
    sym.symlink_to(prev_file)
    bad = runner.invoke(
        app,
        ["seguros", "comparar", str(sym), str(curr_file), "--json"],
    )
    assert bad.exit_code == 2


# ---------------------------------------------------------------------------
# P1 2.1 — MITECO ListaEESSPrecio vacía + warning stale en /v1/health
# ---------------------------------------------------------------------------


def _build_miteco_stations(count: int) -> list[dict[str, Any]]:
    return [
        {
            "IDEESS": str(1000 + i),
            "Rótulo": f"EESS {i}",
            "Municipio": "Palencia",
            "Provincia": "PALENCIA",
            "Dirección": f"C/ Demo {i}",
            "Horario": "L-D: 24H",
            "Latitud": "42,0100",
            "Longitud (WGS84)": "-4,5300",
            "Precio Gasolina 95 E5": "1,499",
        }
        for i in range(count)
    ]


def test_p1_2_1_miteco_empty_200_failover_preserves_lkg_and_health_warns() -> None:
    """HTTP 200 con ListaEESSPrecio: [] activa failover; si ambos fallan, LKG intacto + warning."""
    repo = InMemoryServerRepository()
    calls: list[str] = []

    def _failover_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "primary.local":
            return httpx.Response(200, json={"Fecha": "21/12/2026 10:00:00", "ListaEESSPrecio": []})
        return httpx.Response(
            200,
            json={
                "Fecha": "21/12/2026 10:00:00",
                "ListaEESSPrecio": _build_miteco_stations(1000),
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_failover_handler)) as hc:
            res = await ingest_miteco(
                repo,
                http_client=hc,
                urls=["https://primary.local/m", "https://backup.local/m"],
                retry_delay=0.0,
            )
        assert res.persisted_count == 1000
        assert calls == ["primary.local", "backup.local"]
        assert any("failover" in w for w in res.warnings)

        # Ambos espejos vacíos -> error sin sobrescribir LKG previo
        before = await repo.get_health()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200, json={"Fecha": "21/12/2026 12:00:00", "ListaEESSPrecio": []}
                )
            )
        ) as hc_empty:
            with pytest.raises(ValueError, match="insuficiente"):
                await ingest_miteco(
                    repo,
                    http_client=hc_empty,
                    urls=["https://primary.local/m", "https://backup.local/m"],
                    max_retries=0,
                    retry_delay=0.0,
                )
        after = await repo.get_health()
        assert after.last_miteco_at == before.last_miteco_at

    asyncio.run(_run())

    # Health warning cuando MITECO tiene > 120 min (mantiene status='ok')
    stale_repo = InMemoryServerRepository()
    stale_ts = datetime.now(UTC) - timedelta(minutes=185)

    class _OkValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
            return ValhallaRouteSummary(
                distance_km=Decimal("10"),
                duration_min=Decimal("10"),
                linestring_wkt="LINESTRING(-4.5 42.0, -4.4 42.1)",
                coordinates=[(42.0, -4.5), (42.1, -4.4)],
            )

        async def sources_to_targets(
            self, s: list[GeoPoint], t: list[GeoPoint]
        ) -> list[ValhallaMatrixEntry]:
            return []

        async def route_with_fuel_stop(
            self, o: GeoPoint, st: GeoPoint, d: GeoPoint
        ) -> ValhallaRouteSummary:
            return await self.base_route([o, d])

    async def _seed_stale() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200,
                    json={
                        "Fecha": stale_ts.astimezone(MADRID_TZ).strftime("%d/%m/%Y %H:%M:%S"),
                        "ListaEESSPrecio": _build_miteco_stations(1),
                    },
                )
            )
        ) as hc:
            await ingest_miteco(stale_repo, http_client=hc, url="https://m.local", min_stations=1)

    asyncio.run(_seed_stale())
    api_app = create_app(
        repo=stale_repo,
        valhalla=_OkValhalla(),
        geocoder=GeocoderService(stale_repo),
        miteco_stale_minutes=120,
    )
    with TestClient(api_app) as client:
        r = client.get("/v1/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert any("MITECO fuel snapshot stale (>120 min" in w for w in body["warnings"])


# ---------------------------------------------------------------------------
# P1 2.2 — TUR BOE oct-2026 en gas_tariffs_curated.toml
# ---------------------------------------------------------------------------


def test_p1_2_2_curated_gas_tur_matches_boe_oct_2026() -> None:
    """TUR.1/2/3 offline coinciden exactamente con los valores oficiales BOE oct-2026."""
    tariffs = {t.offer_id: t for t in load_curated_gas_tariffs()}
    assert tariffs["tur-rl1"].fixed_eur_month == Decimal("3.830000")
    assert tariffs["tur-rl1"].variable_eur_kwh == Decimal("0.052526")
    assert tariffs["tur-rl2"].fixed_eur_month == Decimal("8.170000")
    assert tariffs["tur-rl2"].variable_eur_kwh == Decimal("0.050428")
    assert tariffs["tur-rl3"].fixed_eur_month == Decimal("19.320000")
    assert tariffs["tur-rl3"].variable_eur_kwh == Decimal("0.046988")


# ---------------------------------------------------------------------------
# P1 2.3 — Catálogo telco 2026-12-21 + --red, --solo-un-operador, --movil, --gasto-actual
# ---------------------------------------------------------------------------


def test_p1_2_3_telco_catalog_2026_and_new_cli_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida Digi SMART vs red Movistar, precios oct-dic 2026 y nuevos flags de peseta telco."""
    catalog = load_curated_telco_catalog()
    assert str(catalog.updated_at) == "2026-12-21"
    by_id = {o.offer_id: o for o in catalog.offers}
    assert all(o.network is not None for o in catalog.offers)
    assert by_id["digi-smart-fibra-500"].network == "digi"
    assert by_id["digi-smart-fibra-500"].monthly_eur == Decimal("10.00")
    assert by_id["digi-movistar-fibra-300"].network == "movistar"
    assert by_id["digi-movistar-fibra-300"].monthly_eur == Decimal("25.00")
    assert by_id["o2-conv-600-60"].monthly_eur == Decimal("35.00")
    assert by_id["pepephone-conv-1000-120"].monthly_eur == Decimal("38.00")
    assert by_id["simyo-conv-600-100"].monthly_eur == Decimal("33.99")

    # Filtro red + solo un operador en core
    opt = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[
                MobileLineRequirement(min_gb=50),
                MobileLineRequirement(min_gb=25),
                MobileLineRequirement(min_gb=10),
            ],
            networks=["movistar"],
            single_operator_only=True,
            current_monthly_eur=Decimal("72.00"),
        ),
        catalog.offers,
    )
    assert opt.best_split is None
    assert opt.best_overall.operator_count == 1
    assert opt.best_overall.fiber_offer is not None
    assert opt.best_overall.fiber_offer.network == "movistar"

    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "telco_p123.db"))
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--movil",
            "50",
            "--movil",
            "25",
            "--movil",
            "10",
            "--sin-fijo",
            "--red",
            "movistar",
            "--solo-un-operador",
            "--gasto-actual",
            "72",
            "--offline",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.stderr
    parsed = TelcoOptimizationOutput.model_validate_json(res.stdout)
    assert parsed.best_split is None
    assert parsed.best_overall.operator_count == 1
    assert parsed.best_overall.fiber_offer is not None
    assert parsed.best_overall.fiber_offer.network == "movistar"
    assert len(parsed.best_overall.line_assignments) == 3

    # Conflicto --moviles y --movil devuelve exit code 2
    conflict = runner.invoke(
        app,
        ["telco", "--moviles", "50", "--movil", "25", "--offline", "--json"],
    )
    assert conflict.exit_code == 2


# ---------------------------------------------------------------------------
# P1 2.4 — Cron CNMC 07:00 Europe/Madrid sin deriva CET/CEST
# ---------------------------------------------------------------------------


def test_p1_2_4_cnmc_scheduler_strict_0700_madrid_cet_and_cest() -> None:
    """Refresca una vez al día tras las 07:00 local en invierno (CET) y verano (CEST)."""
    # Invierno CET (UTC+1): 07:00 CET == 06:00 UTC
    # Reinicio a las 04:48 CET dejó last_lkg_at = 03:48 UTC -> a las 07:05 CET SÍ refresca
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 21, 6, 5, tzinfo=UTC),
            datetime(2026, 12, 21, 3, 48, tzinfo=UTC),
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is True
    )
    # Ya ejecutado a las 07:01 CET -> no repite a las 22:00 CET
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 12, 21, 21, 0, tzinfo=UTC),
            datetime(2026, 12, 21, 6, 1, tzinfo=UTC),
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is False
    )
    # Verano CEST (UTC+2): 07:00 CEST == 05:00 UTC
    # Antes de las 07:00 CEST (06:50 CEST = 04:50 UTC) no repite el slot de ayer (05:01 UTC)
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 7, 15, 4, 50, tzinfo=UTC),
            datetime(2026, 7, 14, 5, 1, tzinfo=UTC),
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is False
    )
    # Tras las 07:00 CEST (07:05 CEST = 05:05 UTC) SÍ refresca
    assert (
        should_refresh_daily_tariffs(
            datetime(2026, 7, 15, 5, 5, tzinfo=UTC),
            datetime(2026, 7, 14, 5, 1, tzinfo=UTC),
            target_hhmm="07:00",
            tz_name="Europe/Madrid",
            current_source="cnmc_live",
        )
        is True
    )


# ---------------------------------------------------------------------------
# P2 — Valhalla URL sanitizada, ferry, desvío desproporcionado, deduplicación
# ---------------------------------------------------------------------------


def test_p2_valhalla_error_sanitization_and_ferry_warning() -> None:
    """No filtra http://valhalla:8002 y detecta tramos marítimos/ferry."""

    async def _run() -> None:
        client = HttpValhallaClient(
            "http://valhalla:8002",
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(400, json={"error": "No path"})
                )
            ),
            max_retries=0,
        )
        with pytest.raises(FuelError) as exc_info:
            await client.base_route([GeoPoint(lat=40.4, lon=-3.7), GeoPoint(lat=48.8, lon=2.3)])
        assert "valhalla:8002" not in str(exc_info.value)
        assert "http://" not in str(exc_info.value)
        assert "trayecto por carretera válido" in str(exc_info.value)

    asyncio.run(_run())

    ferry_payload = {
        "trip": {
            "summary": {"length": 550.0, "time": 36000.0},
            "legs": [
                {
                    "shape": "u{~vFvyys@fS]",
                    "maneuvers": [
                        {"type": 28, "travel_type": "ferry", "instruction": "Take the ferry"}
                    ],
                }
            ],
        }
    }
    parsed = _parse_valhalla_route_response(ferry_payload)
    assert parsed.uses_ferry is True


def test_p2_disproportionate_detour_warning_and_cnmc_dedup_and_no_dup_350km() -> None:
    """Detecta +17.8 min por 0.30 EUR, deduplica CNMC luz y evita warning doble >350 km."""
    origin = GeoPoint(lat=42.0, lon=-4.53, label="Palencia")
    dest = GeoPoint(lat=41.65, lon=-4.72, label="Valladolid")
    cands = [
        StationCandidate(
            station_id="s1",
            rotulo="LOWCOST LEJANA",
            municipality="Desvio",
            province="PALENCIA",
            address="Km 10",
            schedule="24H",
            lat=41.8,
            lon=-4.6,
            price_eur_l=Decimal("1.289"),
            route_progress=Decimal("0.5"),
            distance_from_origin_km=Decimal("25.0"),
            extra_km=Decimal("5.0"),
            extra_min=Decimal("19.0"),
        ),
        StationCandidate(
            station_id="s2",
            rotulo="EN RUTA",
            municipality="Dueñas",
            province="PALENCIA",
            address="A-62",
            schedule="24H",
            lat=41.87,
            lon=-4.55,
            price_eur_l=Decimal("1.300"),
            route_progress=Decimal("0.4"),
            distance_from_origin_km=Decimal("20.0"),
            extra_km=Decimal("0.5"),
            extra_min=Decimal("1.2"),
        ),
    ]
    res_zero = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="GOA",
        base_distance_km=Decimal("50"),
        base_duration_min=Decimal("35"),
        liters_to_refuel=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        candidates=cands,
        time_value_eur_h=Decimal("0"),
    )
    assert any("Desvío desproporcionado" in w for w in res_zero.warnings)

    res_tv = optimize_fuel_stops(
        origin=origin,
        destination=dest,
        fuel_type="GOA",
        base_distance_km=Decimal("50"),
        base_duration_min=Decimal("35"),
        liters_to_refuel=Decimal("50"),
        consumption_l_per_100km=Decimal("6.0"),
        candidates=cands,
        time_value_eur_h=Decimal("12.00"),
    )
    assert not any("Desvío desproporcionado" in w for w in res_tv.warnings)

    # Deduplicación (marketer, tariff_name) en CNMC luz
    raw_dups = [
        {
            "nombreMarca": "Plenitude",
            "nombreOferta": "Tarifa Fácil Plus Luz",
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "fechaDesde": "2026-10-01T00:00:00.000+00:00",
            "electricidad": {"potenciaContratadaMaxima": 15, "tipoPlanElectricidad": "Precio fijo"},
            "periodos": [
                {
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": 30, "energia": 0}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": 10, "energia": 0}},
                        {"refParams": "3HORAPUNTA", "precio": {"potencia": 0, "energia": 0.14}},
                        {"refParams": "4HORALLANO", "precio": {"potencia": 0, "energia": 0.14}},
                        {"refParams": "5HORAVALLE", "precio": {"potencia": 0, "energia": 0.14}},
                    ]
                }
            ],
        },
        {
            "nombreMarca": "Plenitude",
            "nombreOferta": "Tarifa Fácil Plus Luz",
            "tipoOferta": "Electricidad",
            "estado": "Activa",
            "fechaDesde": "2026-12-01T00:00:00.000+00:00",
            "electricidad": {"potenciaContratadaMaxima": 15, "tipoPlanElectricidad": "Precio fijo"},
            "periodos": [
                {
                    "franjasElectricidad": [
                        {"refParams": "1HORAPUNTA", "precio": {"potencia": 30, "energia": 0}},
                        {"refParams": "2HORAVALLE", "precio": {"potencia": 10, "energia": 0}},
                        {"refParams": "3HORAPUNTA", "precio": {"potencia": 0, "energia": 0.12}},
                        {"refParams": "4HORALLANO", "precio": {"potencia": 0, "energia": 0.12}},
                        {"refParams": "5HORAVALLE", "precio": {"potencia": 0, "energia": 0.12}},
                    ]
                }
            ],
        },
    ]
    deduped = parse_cnmc_public_electricity_offers(raw_dups)
    assert len(deduped) == 1
    assert deduped[0].valid_from == date(2026, 12, 1)
    assert deduped[0].energy_p1 == Decimal("0.120000")

    async def _check_ingest_dedup_and_long_route() -> None:
        repo = InMemoryServerRepository()
        payload = [
            {
                "offer_id": "dup-1",
                "marketer": "Plenitude",
                "tariff_name": "Tarifa Fácil Plus Luz",
                "energy_p1": "0.14",
                "energy_p2": "0.14",
                "energy_p3": "0.14",
                "power_p1_day": "0.08",
                "power_p2_day": "0.02",
                "valid_from": "2026-10-01",
            },
            {
                "offer_id": "dup-2",
                "marketer": "Plenitude",
                "tariff_name": "Tarifa Fácil Plus Luz",
                "energy_p1": "0.12",
                "energy_p2": "0.12",
                "energy_p3": "0.12",
                "power_p1_day": "0.08",
                "power_p2_day": "0.02",
                "valid_from": "2026-12-01",
            },
        ]
        res = await ingest_cnmc_payload(repo, payload, min_valid_offers=1)
        assert res.offer_count == 1

        # Ruta > 350 km + fallo de matriz -> solo warning de > 350 km (sin duplicar matriz)
        from peseta_server.db.repository import MitecoStationRecord

        await repo.upsert_miteco_stations(
            [
                MitecoStationRecord(
                    station_id="st-far",
                    rotulo="FAR",
                    municipality="M",
                    province="P",
                    address="A",
                    schedule="24H",
                    lat=40.0,
                    lon=-3.0,
                    latest_prices={"GOA": "1.399"},
                    updated_at=datetime.now(UTC),
                )
            ],
            date(2026, 12, 21),
        )

        class _LongFerryValhalla:
            async def health(self) -> bool:
                return True

            async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
                return ValhallaRouteSummary(
                    distance_km=Decimal("500.00"),
                    duration_min=Decimal("300.0"),
                    linestring_wkt="LINESTRING(-4.0 40.0, -2.0 40.0)",
                    coordinates=[(40.0, -4.0), (40.0, -2.0)],
                    uses_ferry=True,
                )

            async def sources_to_targets(
                self, s: list[GeoPoint], t: list[GeoPoint]
            ) -> list[ValhallaMatrixEntry]:
                raise FuelError("matrix skipped")

            async def route_with_fuel_stop(
                self, o: GeoPoint, st: GeoPoint, d: GeoPoint
            ) -> ValhallaRouteSummary:
                return await self.base_route([o, d])

        from peseta_core.fuel.models import FuelRouteRequest
        from peseta_server.db.repository import CorridorStation

        class _LongRepo(InMemoryServerRepository):
            async def query_corridor_stations(
                self,
                linestring_wkt: str,
                fuel_type: str,
                radius_m: int,
                base_distance_km: Decimal,
                limit: int = 30,
            ) -> tuple[list[CorridorStation], Decimal, datetime | None]:
                return (
                    [
                        CorridorStation(
                            station_id="near-1",
                            rotulo="NEAR",
                            municipality="M",
                            province="P",
                            address="A",
                            schedule="24H",
                            lat=40.0,
                            lon=-3.5,
                            price_eur_l=Decimal("1.35"),
                            route_progress=Decimal("0.2"),
                            distance_from_origin_km=Decimal("100.0"),
                        ),
                        CorridorStation(
                            station_id="far-1",
                            rotulo="FAR",
                            municipality="M",
                            province="P",
                            address="A",
                            schedule="24H",
                            lat=40.0,
                            lon=-2.2,
                            price_eur_l=Decimal("1.32"),
                            route_progress=Decimal("0.8"),
                            distance_from_origin_km=Decimal("410.0"),
                        ),
                    ],
                    Decimal("1.35"),
                    datetime.now(UTC),
                )

        orch = FuelRouteOrchestrator(
            repo=_LongRepo(),
            valhalla=_LongFerryValhalla(),
            geocoder=GeocoderService(repo),
        )
        out = await orch.optimize(
            FuelRouteRequest(
                origin="40.0,-4.0",
                destination="40.0,-2.0",
                fuel_type="GOA",
                liters_to_refuel=Decimal("40"),
            )
        )
        assert any("tramo marítimo/ferry" in w for w in out.warnings)
        assert any("Ruta superior a 350 km" in w for w in out.warnings)
        assert not any("Matriz rápida Valhalla omitida" in w for w in out.warnings)

    asyncio.run(_check_ingest_dedup_and_long_route())
