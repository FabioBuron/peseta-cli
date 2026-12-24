"""Tests unitarios de Fase 2 v0.7.2: simulador EV valle P3 y solar CTE sobre CSV horario."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.server import analyze_electricity_csv as mcp_analyze_csv
from peseta_cli.mcp.server import create_mcp_server
from peseta_cli.services.electricity import run_electricity_simulation
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity.errors import ElectricityError
from peseta_core.electricity.simulator import (
    ElectricitySimulationOutput,
    ElectricityTariff,
    HourlyConsumptionPoint,
)
from peseta_core.energy.solar_ev_sim import (
    build_ev_hourly_charging_simulation,
    infer_solar_zone_from_postal_code,
    inject_ev_valley_charging_hourly,
    normalize_solar_zone,
    simulate_solar_self_consumption,
)
from peseta_core.privacy import assert_no_pii

_FAKE_CUPS = "ES0021000000000001ZZ"


def _make_hourly_points(
    start_day_str: str = "2026-06-01", days: int = 7
) -> list[HourlyConsumptionPoint]:
    base = datetime.fromisoformat(f"{start_day_str}T00:00:00+02:00").astimezone(UTC)
    pts: list[HourlyConsumptionPoint] = []
    for h in range(days * 24):
        ts = base + timedelta(hours=h)
        local_hour = (h) % 24
        # Perfil doméstico típico: valle bajo (0.35), día medio (0.75), punta tarde (1.10).
        if 0 <= local_hour < 8:
            kwh = Decimal("0.35")
        elif 10 <= local_hour < 18:
            kwh = Decimal("0.75")
        elif 18 <= local_hour < 22:
            kwh = Decimal("1.10")
        else:
            kwh = Decimal("0.55")
        pts.append(HourlyConsumptionPoint(ts_utc=ts, kwh=kwh))
    return pts


def _write_datadis_csv(path: Path, *, days: int = 7, cups: str = _FAKE_CUPS) -> None:
    lines = ["CUPS;Fecha;Hora;Consumo_kWh;Metodo_obtencion"]
    start = datetime(2026, 6, 1)
    for d in range(days):
        cur = start + timedelta(days=d)
        date_str = cur.strftime("%Y/%m/%d")
        for hour in range(1, 25):
            if 1 <= hour <= 8:
                val = "0,350"
            elif 11 <= hour <= 18:
                val = "0,750"
            elif 19 <= hour <= 22:
                val = "1,100"
            else:
                val = "0,550"
            lines.append(f"{cups};{date_str};{hour};{val};R")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sample_tariff() -> ElectricityTariff:
    return ElectricityTariff(
        offer_id="solar-test",
        marketer="Demo",
        tariff_name="2.0TD Test",
        mode="three_periods",
        power_p1_eur_kw_year=Decimal("26.90"),
        power_p2_eur_kw_year=Decimal("1.50"),
        energy_p1_eur_kwh=Decimal("0.20"),
        energy_p2_eur_kwh=Decimal("0.14"),
        energy_p3_eur_kwh=Decimal("0.08"),
        surplus_compensation_eur_kwh=Decimal("0.07"),
    )


def test_solar_zone_helpers_and_validation() -> None:
    assert normalize_solar_zone(" iv ") == "IV"
    assert normalize_solar_zone("1") == "I"
    assert normalize_solar_zone("Zona V") == "V"
    assert infer_solar_zone_from_postal_code("48001") == "I"
    assert infer_solar_zone_from_postal_code("41001") == "V"
    assert infer_solar_zone_from_postal_code("28013") == "IV"
    assert infer_solar_zone_from_postal_code("34001") == "III"
    with pytest.raises(ElectricityError):
        normalize_solar_zone("IX")


def test_ev_valley_charging_p2_impact_and_p1_untouched() -> None:
    pts = _make_hourly_points(days=5)
    updated, added, proj_p2, warns = inject_ev_valley_charging_hourly(
        pts,
        monthly_ev_kwh=Decimal("300"),
        charger_power_kw=Decimal("3.7"),
        baseline_max_p2_kw=Decimal("1.10"),
    )
    assert added == Decimal("50.00")  # 300/30 * 5 = 50 kWh
    assert proj_p2 > Decimal("3.45")
    assert proj_p2 == Decimal("4.05")  # 0.35 base + 3.70 charger
    assert warns == []
    # Todas las horas diurnas (no 0..7 en Madrid) permanecen idénticas.
    from peseta_core.electricity.calendar import MADRID_TZ

    assert all(
        o.kwh == n.kwh
        for o, n in zip(pts, updated, strict=True)
        if n.ts_utc.astimezone(MADRID_TZ).hour >= 8
    )

    # No cabe en P2=3.45 kW -> recomienda subir solo P2, P1=0.00 impacto.
    sim_over = build_ev_hourly_charging_simulation(
        monthly_ev_kwh=Decimal("300"),
        period_ev_kwh=added,
        monthly_ev_km=Decimal("1765"),
        consumption_kwh_per_100km=Decimal("17.0"),
        charger_power_kw=Decimal("3.7"),
        contracted_p1_kw=Decimal("4.6"),
        contracted_p2_kw=Decimal("3.45"),
        baseline_max_p2_kw=Decimal("1.10"),
        projected_max_p2_kw=proj_p2,
        p3_energy_eur_kwh=Decimal("0.08"),
        p2_power_eur_kw_year=Decimal("1.50"),
        territory="PENINSULA_BALEARES",
        reference_date=datetime(2026, 6, 5).date(),
    )
    assert sim_over.fits_current_p2 is False
    assert sim_over.p1_impact_kw == Decimal("0.00")
    assert sim_over.recommended_p2_kw > Decimal("4.05")
    assert sim_over.p2_upgrade_annual_cost_eur < Decimal("10.00")
    assert sim_over.home_p3_eur_per_100km < sim_over.public_fast_eur_per_100km
    assert sim_over.home_p3_eur_per_100km < sim_over.gasoline_eur_per_100km

    # Cabe holgadamente en P2=5.75 kW.
    sim_ok = build_ev_hourly_charging_simulation(
        monthly_ev_kwh=Decimal("300"),
        period_ev_kwh=added,
        monthly_ev_km=Decimal("1765"),
        consumption_kwh_per_100km=Decimal("17.0"),
        charger_power_kw=Decimal("3.7"),
        contracted_p1_kw=Decimal("4.6"),
        contracted_p2_kw=Decimal("5.75"),
        baseline_max_p2_kw=Decimal("1.10"),
        projected_max_p2_kw=proj_p2,
        p3_energy_eur_kwh=Decimal("0.08"),
        p2_power_eur_kw_year=Decimal("1.50"),
        territory="PENINSULA_BALEARES",
        reference_date=datetime(2026, 6, 5).date(),
    )
    assert sim_ok.fits_current_p2 is True
    assert sim_ok.p2_increase_kw == Decimal("0.00")


def test_solar_cte_zones_battery_virtual_battery_and_payback() -> None:
    pts = _make_hourly_points(days=10)
    tariff = _sample_tariff()

    z1 = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="I",
        install_cost_eur=Decimal("6000"),
    )
    z5 = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="V",
        install_cost_eur=Decimal("6000"),
    )
    assert z5.kwh_generated_period > z1.kwh_generated_period
    assert z5.annual_savings_eur > z1.annual_savings_eur
    assert z5.payback_years is not None and z5.payback_years > Decimal("0")
    assert any("CTE DB-HE4" in a for a in z5.assumptions)

    z5_bat = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("4.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="V",
        battery_kwh=Decimal("5.0"),
        install_cost_eur=Decimal("8500"),
    )
    assert z5_bat.kwh_battery_discharged > Decimal("0")
    assert z5_bat.self_consumption_pct > z5.self_consumption_pct
    assert z5_bat.solar_coverage_pct > z5.solar_coverage_pct

    # Batería virtual permite compensar excedentes por encima del tope de energía.
    z5_vb = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("8.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="V",
        virtual_battery=True,
        virtual_battery_fee_eur_month=Decimal("2.00"),
    )
    z5_cap = simulate_solar_self_consumption(
        pts,
        installed_kwp=Decimal("8.0"),
        tariff=tariff,
        territory="PENINSULA_BALEARES",
        solar_zone="V",
        virtual_battery=False,
    )
    assert z5_vb.surplus_compensation_period_eur >= z5_cap.surplus_compensation_period_eur


def test_luz_csv_ev_solar_cli_mcp_and_zero_cups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_path = tmp_path / "consumo.csv"
    _write_datadis_csv(csv_path, days=7, cups=_FAKE_CUPS)
    db = LocalDatabase(tmp_path / "test_luz.db")

    # --placas-kwp sin --csv -> error claro
    with pytest.raises(ElectricityError, match="requiere una curva horaria"):
        run_electricity_simulation(
            kwh_p1=Decimal("100"),
            placas_kwp=Decimal("3.0"),
            offline=True,
            db=db,
        )

    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "cli_luz.db"))
    runner = CliRunner()

    r_json = runner.invoke(
        app,
        [
            "luz",
            "--csv",
            str(csv_path),
            "--potencia-p1",
            "4.6",
            "--potencia-p2",
            "3.45",
            "--kwh-ev-mes",
            "250",
            "--potencia-cargador-kw",
            "3.7",
            "--placas-kwp",
            "4.0",
            "--zona-solar",
            "IV",
            "--coste-instalacion-eur",
            "6000",
            "--bateria-kwh",
            "2.5",
            "--offline",
            "--json",
        ],
    )
    assert r_json.exit_code == 0, r_json.output
    assert _FAKE_CUPS not in r_json.output
    assert_no_pii(r_json.output, context="luz csv ev+solar json")
    parsed = ElectricitySimulationOutput.model_validate_json(r_json.output)
    assert parsed.ev_charging_simulation is not None
    assert parsed.ev_charging_simulation.fits_current_p2 is False
    assert parsed.solar_simulation is not None
    assert parsed.solar_simulation.solar_zone == "IV"
    assert parsed.solar_simulation.payback_years is not None

    r_hum = runner.invoke(
        app,
        [
            "luz",
            "--csv",
            str(csv_path),
            "--potencia-p1",
            "4.6",
            "--potencia-p2",
            "3.45",
            "--kwh-ev-mes",
            "250",
            "--placas-kwp",
            "4.0",
            "--zona-solar",
            "IV",
            "--coste-instalacion-eur",
            "6000",
            "--offline",
        ],
    )
    assert r_hum.exit_code == 0, r_hum.output
    assert "\x1b[" not in r_hum.output
    assert "…" not in r_hum.output
    assert _FAKE_CUPS not in r_hum.output
    assert "EV valle P3" in r_hum.output
    assert "Solar CTE zona IV" in r_hum.output

    # MCP analyze_electricity_csv con EV + solar y cero fugas CUPS.
    mcp_res = mcp_analyze_csv(
        csv_path=str(csv_path),
        power_p1_kw=4.6,
        power_p2_kw=3.45,
        ev_monthly_kwh=250,
        ev_charger_kw=3.7,
        solar_kwp=4.0,
        solar_zone="IV",
        solar_install_cost_eur=6000,
        offline=True,
        profile_mode="new",
        detail_level="compact",
    )
    assert mcp_res["status"] in {"ok", "degraded"}
    raw_mcp = json.dumps(mcp_res, ensure_ascii=False)
    assert _FAKE_CUPS not in raw_mcp
    assert mcp_res["data"]["ev_charging_simulation"]["p1_impact_kw"] == "0.00"
    assert mcp_res["data"]["solar_simulation"]["solar_zone"] == "IV"
    assert "EV P2:" in mcp_res["agent_summary"]
    assert "Solar zona IV:" in mcp_res["agent_summary"]

    # Verificar tamaño compacto de tools/list.
    async def _check_size() -> int:
        srv = create_mcp_server()
        tools = await srv.list_tools()
        payload = json.dumps(
            [t.to_mcp_tool().model_dump(mode="json", exclude_none=True) for t in tools],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return len(payload.encode("utf-8"))

    assert asyncio.run(_check_size()) <= 18_900
