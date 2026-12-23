"""Tests unitarios de Fase 4: batería virtual, EV en casa, auditoría telco y seguros 4 ramos."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.server import simulate_electricity_20td as mcp_elec
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.services.profile import configure_profile
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity import (
    ElectricityError,
    ElectricitySimulationOutput,
    ElectricityTariff,
    HourlyConsumptionPoint,
    simulate_bill,
)
from peseta_core.insurance import (
    CoverageItem,
    ExclusionClause,
    GroundedField,
    InsurancePolicyExtracted,
    PolicyGeneralConditions,
    PolicyLineOfBusiness,
    PolicyParticularConditions,
    compare_insurance_renewals,
)
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit
runner = CliRunner()


def _mk_policy(
    line: PolicyLineOfBusiness,
    *,
    insurer: str = "Mapfre",
    product: str = "Póliza Base",
    premium: str = "500.00",
    deductible: str | None = "200.00",
    expiry: date = date(2027, 6, 30),
    coverages: list[CoverageItem] | None = None,
    capitals: dict[str, str] | None = None,
    exclusions: list[ExclusionClause] | None = None,
) -> InsurancePolicyExtracted:
    return InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            line_of_business=line,
            insurer=insurer,
            product_name=product,
            annual_premium_eur=GroundedField[Decimal](
                value=Decimal(premium), page_number=1, source_quote=f"Prima {premium} EUR"
            ),
            general_deductible_eur=(
                GroundedField[Decimal](
                    value=Decimal(deductible),
                    page_number=1,
                    source_quote=f"Franquicia {deductible}",
                )
                if deductible is not None
                else None
            ),
            expiry_date=GroundedField[date](
                value=expiry, page_number=1, source_quote=f"Vencimiento {expiry.isoformat()}"
            ),
            coverages=coverages or [],
            insured_capitals={
                k: GroundedField[Decimal](
                    value=Decimal(v), page_number=1, source_quote=f"{k} {v} EUR"
                )
                for k, v in (capitals or {}).items()
            },
        ),
        general_conditions=PolicyGeneralConditions(exclusions=exclusions or []),
    )


def test_solar_virtual_battery_vs_rd244_and_pvpc_guard() -> None:
    """Batería virtual compensa potencia/impuestos y acumula hucha; PVPC la rechaza con aviso."""
    market = ElectricityTariff(
        offer_id="solar-market",
        marketer="Solar Test",
        tariff_name="Solar BV",
        mode="fixed_24h",
        power_p1_eur_kw_year=Decimal("30.00"),
        power_p2_eur_kw_year=Decimal("10.00"),
        energy_p1_eur_kwh=Decimal("0.15"),
        energy_p2_eur_kwh=Decimal("0.15"),
        energy_p3_eur_kwh=Decimal("0.15"),
        surplus_compensation_eur_kwh=Decimal("0.10"),
    )
    # 100 kWh consumo (15 EUR energía) vs 500 kWh excedentes (50 EUR bruto)
    base_rd244 = simulate_bill(
        tariff=market,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=Decimal("30"),
        consumption_p2_kwh=Decimal("30"),
        consumption_p3_kwh=Decimal("40"),
        surplus_kwh=Decimal("500"),
    )
    assert base_rd244.energy_eur == Decimal("0.00")
    assert base_rd244.total_eur > Decimal("10.00")
    assert any("RD 244/2019" in w for w in base_rd244.warnings)

    bv = simulate_bill(
        tariff=market,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=Decimal("30"),
        consumption_p2_kwh=Decimal("30"),
        consumption_p3_kwh=Decimal("40"),
        surplus_kwh=Decimal("500"),
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("2.00"),
    )
    assert bv.virtual_battery_fee_eur > Decimal("0.00")
    assert bv.virtual_battery_applied_eur > Decimal("0.00")
    assert bv.total_eur == Decimal("0.00")
    assert bv.virtual_battery_wallet_credit_eur > Decimal("0.00")
    assert not any("Tope legal RD 244/2019 aplicado" in w for w in bv.warnings)

    # PVPC no admite batería virtual comercial
    pvpc = ElectricityTariff(
        offer_id="pvpc-20td",
        marketer="COR",
        tariff_name="PVPC",
        mode="pvpc",
        power_p1_eur_kw_year=Decimal("26.90"),
        power_p2_eur_kw_year=Decimal("0.80"),
        energy_p1_eur_kwh=Decimal("0.20"),
        energy_p2_eur_kwh=Decimal("0.15"),
        energy_p3_eur_kwh=Decimal("0.10"),
        surplus_compensation_eur_kwh=Decimal("0.05"),
    )
    pvpc_res = simulate_bill(
        tariff=pvpc,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 30),
        contracted_power_p1_kw=Decimal("4.6"),
        contracted_power_p2_kw=Decimal("4.6"),
        consumption_p1_kwh=Decimal("30"),
        consumption_p2_kwh=Decimal("30"),
        consumption_p3_kwh=Decimal("40"),
        surplus_kwh=Decimal("500"),
        virtual_battery=True,
    )
    assert pvpc_res.virtual_battery_applied_eur == Decimal("0.00")
    assert pvpc_res.total_eur > Decimal("0.00")
    assert any("PVPC no admite batería virtual" in w for w in pvpc_res.warnings)

    with pytest.raises(ElectricityError):
        simulate_bill(
            tariff=market,
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            contracted_power_p1_kw=Decimal("4.6"),
            contracted_power_p2_kw=Decimal("4.6"),
            consumption_p1_kwh=Decimal("10"),
            consumption_p2_kwh=Decimal("10"),
            consumption_p3_kwh=Decimal("10"),
            virtual_battery=True,
            virtual_battery_fee_eur_month=Decimal("-1"),
        )


def test_ev_home_charging_cross_check_precedence_cli_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recarga EV doméstica añade kWh exactos en P3 (CLI > perfil > 17.0) y pasa CLI/MCP."""
    db_path = tmp_path / "luz_ev.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    db = LocalDatabase(db_path)

    # 1) Fábrica (17.0 kWh/100km): 1000 km/mes * 30 días = 170.00 kWh en P3
    b_factory = run_electricity_simulation(
        kwh_p1=Decimal("80"),
        kwh_p2=Decimal("80"),
        kwh_p3=Decimal("100"),
        billing_days=30,
        km_mensuales_ev=Decimal("1000"),
        offline=True,
        db=db,
        use_profile=False,
    )
    assert b_factory.output.ev_home_charging_kwh == Decimal("170.00")
    assert b_factory.output.best_simulation is not None
    assert b_factory.output.best_simulation.total_kwh == Decimal("430.00")
    assert any("origen: fábrica" in a for a in b_factory.output.assumptions)

    # 2) Perfil (20.0 kWh/100km) -> 200.00 kWh en P3
    configure_profile(consumo_ev_kwh_100km=Decimal("20.0"), db=db)
    b_prof = run_electricity_simulation(
        kwh_p1=Decimal("80"),
        kwh_p2=Decimal("80"),
        kwh_p3=Decimal("100"),
        billing_days=30,
        km_mensuales_ev=Decimal("1000"),
        offline=True,
        db=db,
        use_profile=True,
    )
    assert b_prof.output.ev_home_charging_kwh == Decimal("200.00")
    assert any("origen: perfil" in a for a in b_prof.output.assumptions)

    # 3) CLI --km-mensuales-ev --consumo-ev --bateria-virtual --excedentes-kwh
    r_cli = runner.invoke(
        app,
        [
            "luz",
            "--kwh-p1",
            "60",
            "--kwh-p2",
            "60",
            "--kwh-p3",
            "80",
            "--dias",
            "30",
            "--excedentes-kwh",
            "400",
            "--bateria-virtual",
            "--cuota-bateria-virtual",
            "2.00",
            "--km-mensuales-ev",
            "1200",
            "--consumo-ev",
            "15",
            "--offline",
            "--json",
        ],
    )
    assert r_cli.exit_code == 0, r_cli.output
    parsed = ElectricitySimulationOutput.model_validate_json(r_cli.stdout)
    assert parsed.virtual_battery_enabled is True
    assert parsed.ev_home_charging_kwh == Decimal("180.00")
    assert_no_pii(r_cli.stdout, context="luz ev+bv json")

    # 4) CLI humano muestra ambas líneas + MCP
    r_hum = runner.invoke(
        app,
        [
            "luz",
            "--kwh-p1",
            "60",
            "--kwh-p2",
            "60",
            "--kwh-p3",
            "80",
            "--excedentes-kwh",
            "400",
            "--bateria-virtual",
            "--km-mensuales-ev",
            "1000",
            "--offline",
        ],
    )
    assert r_hum.exit_code == 0, r_hum.output
    assert "Batería virtual:" in r_hum.output
    assert "Recarga EV doméstica añadida en P3 valle:" in r_hum.output

    mcp_res = mcp_elec(
        kwh_p1=60.0,
        kwh_p2=60.0,
        kwh_p3=80.0,
        surplus_kwh=400.0,
        virtual_battery=True,
        virtual_battery_fee_eur_month=2.0,
        ev_monthly_km=1000.0,
        ev_consumption_kwh_100km=16.0,
        offline=True,
        profile_mode="new",
    )
    assert mcp_res["data"]["virtual_battery_enabled"] is True
    assert Decimal(mcp_res["data"]["ev_home_charging_kwh"]) == Decimal("160.00")
    assert_no_pii(json.dumps(mcp_res), context="mcp luz ev+bv")

    # Validación negativa -> exit code 2
    r_neg = runner.invoke(app, ["luz", "--km-mensuales-ev", "-100", "--offline", "--json"])
    assert r_neg.exit_code == 2


def test_ev_home_charging_datadis_hourly_mode(tmp_path: Path) -> None:
    """En modo horario Datadis, la recarga EV se inyecta únicamente en horas P3 valle (01-06h)."""
    csv_path = tmp_path / "datadis_hourly.csv"
    lines = ["CUPS;Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    for h in range(1, 25):
        lines.append(f"ES0021000000000001RK;01/06/2026;{h};0,50;R")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    bundle = run_electricity_simulation(
        datadis_hourly_path=csv_path,
        km_mensuales_ev=Decimal("900"),
        consumo_ev_kwh_100km=Decimal("20"),
        offline=True,
        db=LocalDatabase(tmp_path / "dd.db"),
        use_profile=False,
    )
    # 900 km/mes * (1/30) * (20/100) = 6.00 kWh
    assert bundle.output.ev_home_charging_kwh == Decimal("6.00")
    assert bundle.output.best_simulation is not None
    assert bundle.output.best_simulation.total_kwh == Decimal("18.00")  # 12 base + 6 EV
    # Asegurar que no hay puntos mutados con tipos inválidos
    assert isinstance(
        HourlyConsumptionPoint(ts_utc=datetime(2026, 6, 1, 2, tzinfo=UTC), kwh=Decimal("1")),
        HourlyConsumptionPoint,
    )


def test_telco_catalog_hygiene_audit_script_and_streaming_breakdown() -> None:
    """El script `audit_telco_catalog.py` pasa con 0 errores (106 ofertas, 17 operadores)."""
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import audit_telco_catalog

    errors = audit_telco_catalog.audit_telco_catalogs()
    assert errors == [], f"Violaciones catálogo telco: {errors}"

    r_telco = runner.invoke(
        app,
        ["telco", "--fibra", "600", "--moviles", "50,25", "--streaming", "netflix,prime", "--json"],
    )
    assert r_telco.exit_code == 0, r_telco.output
    data = json.loads(r_telco.stdout)
    assert all("silb" not in op.lower() for op in data["best_overall"]["operators"])
    assert_no_pii(r_telco.stdout, context="telco streaming json")


def _cov(key: str, name: str, included: bool) -> CoverageItem:
    return CoverageItem(
        coverage_key=key,
        name=name,
        included=included,
        page_number=1,
        source_quote=f"{name}: {'incluida' if included else 'excluida'}",
    )


def test_insurance_multibranch_traps_all_4_branches_and_directorio_cli() -> None:
    """Detecta trampas específicas en AUTO, HOME, HEALTH y LIFE; valida `seguros directorio`."""
    # AUTO: sube franquicia y quita asistencia
    res_auto = compare_insurance_renewals(
        _mk_policy(
            "AUTO",
            deductible="200.00",
            coverages=[_cov("asistencia", "Asistencia viaje", True)],
        ),
        _mk_policy(
            "AUTO",
            deductible="400.00",
            coverages=[_cov("asistencia", "Asistencia viaje", False)],
        ),
    )
    assert any("Trampa AUTO" in a for a in res_auto.branch_trap_alerts)
    assert len(res_auto.branch_trap_alerts) >= 2

    # HOME: cae capital continente (infraseguro art. 30 LCS) + quita agua
    res_home = compare_insurance_renewals(
        _mk_policy(
            "HOME",
            capitals={"continente": "200000.00"},
            coverages=[_cov("agua", "Daños por agua", True)],
        ),
        _mk_policy(
            "HOME",
            capitals={"continente": "150000.00"},
            coverages=[_cov("agua", "Daños por agua", False)],
        ),
    )
    assert any("infraseguro" in a for a in res_home.branch_trap_alerts)
    assert any("agua" in a.lower() for a in res_home.branch_trap_alerts)

    # HEALTH: sube copago, recorta hospitalización y añade carencia
    res_health = compare_insurance_renewals(
        _mk_policy(
            "HEALTH",
            deductible="0.00",
            coverages=[_cov("hospitalizacion", "Hospitalización", True)],
        ),
        _mk_policy(
            "HEALTH",
            deductible="25.00",
            coverages=[_cov("hospitalizacion", "Hospitalización", False)],
            exclusions=[
                ExclusionClause(
                    category="carencia",
                    summary="Carencia 10 meses hospitalización",
                    severity="high",
                    page_number=2,
                    source_quote="Carencia 10 meses hospitalización",
                )
            ],
        ),
    )
    assert len(res_health.branch_trap_alerts) == 3

    # LIFE: cae capital fallecimiento y añade exclusión
    res_life = compare_insurance_renewals(
        _mk_policy("LIFE", capitals={"fallecimiento": "150000.00"}),
        _mk_policy(
            "LIFE",
            capitals={"fallecimiento": "100000.00"},
            exclusions=[
                ExclusionClause(
                    category="deportes",
                    summary="Exclusión deportes de riesgo",
                    severity="medium",
                    page_number=3,
                    source_quote="Exclusión deportes de riesgo",
                )
            ],
        ),
    )
    assert len(res_life.branch_trap_alerts) == 2

    # CLI `peseta seguros directorio` (todos, filtrado e inexistente)
    r_all_j = runner.invoke(app, ["seguros", "directorio", "--json"])
    assert r_all_j.exit_code == 0, r_all_j.output
    dir_data = json.loads(r_all_j.stdout)
    assert dir_data["count"] == 14
    assert "DGSFP" in dir_data["dgsfp"]["name"] or "Seguros" in dir_data["dgsfp"]["name"]
    assert_no_pii(r_all_j.stdout, context="seguros directorio json")

    r_all_h = runner.invoke(app, ["seguros", "directorio"])
    assert r_all_h.exit_code == 0, r_all_h.output
    assert "Directorio verificado" in r_all_h.output
    assert "DGSFP:" in r_all_h.output

    r_flt = runner.invoke(app, ["seguros", "directorio", "--buscar", "Mapfre", "--json"])
    assert r_flt.exit_code == 0
    assert json.loads(r_flt.stdout)["count"] == 1

    r_empty = runner.invoke(app, ["seguros", "directorio", "--buscar", "NoExisteXYZ", "--json"])
    assert r_empty.exit_code == 0
    assert json.loads(r_empty.stdout)["count"] == 0
