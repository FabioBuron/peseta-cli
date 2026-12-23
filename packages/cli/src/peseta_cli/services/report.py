"""Orquestación de `peseta informe` (modo real desde SQLite `recent_analyses` y modo --demo)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from peseta_core.privacy import assert_no_pii
from peseta_core.reporting import (
    ALL_REPORT_VERTICALS,
    ReportJsonOutput,
    _electricity_savings,
    _fuel_savings,
    _gas_savings,
    _insurance_savings,
    _mortgage_savings,
    _telco_savings,
    render_markdown_report,
    render_recent_analyses_report,
)

if TYPE_CHECKING:
    from pathlib import Path

    from peseta_cli.storage.db import LocalDatabase


class EmptyReportError(ValueError):
    """No existen análisis recientes en SQLite para consolidar un informe real."""


def generate_executive_report(
    *,
    demo: bool = False,
    output: Path | None = None,
    db: LocalDatabase | None = None,
    generated_at: datetime | None = None,
) -> ReportJsonOutput:
    """Genera el informe ejecutivo consolidado en Markdown + JSON verificado sin PII."""
    if demo:
        from peseta_cli.services.electricity import run_electricity_simulation
        from peseta_cli.services.fuel import run_fuel_optimization
        from peseta_cli.services.gas import run_gas_simulation
        from peseta_cli.services.insurance import (
            run_insurance_audit,
            run_insurance_renewal_comparison,
        )
        from peseta_cli.services.mortgage import run_mortgage_bonuses
        from peseta_cli.services.telco import run_telco_optimization

        elec_bundle = run_electricity_simulation(demo=True)
        gas_bundle = run_gas_simulation(demo=True)
        fuel_bundle = run_fuel_optimization(demo=True, include_qr=False)
        ins_bundle = run_insurance_audit(demo=True)
        ins_renewal = run_insurance_renewal_comparison(demo=True)
        telco_out = run_telco_optimization(demo=True)
        mortgage_out = run_mortgage_bonuses(demo=True)
        markdown = render_markdown_report(
            electricity=elec_bundle.output,
            gas=gas_bundle.output,
            fuel=fuel_bundle.result,
            insurance=ins_bundle.result,
            telco=telco_out,
            mortgage=mortgage_out,
            insurance_renewal=ins_renewal,
            generated_at=generated_at,
        )
        elec_sav = _electricity_savings(elec_bundle.output)
        gas_sav = _gas_savings(gas_bundle.output)
        ins_sav = _insurance_savings(ins_bundle.result)
        telco_sav = _telco_savings(telco_out)
        mortgage_sav = _mortgage_savings(mortgage_out)
        fuel_sav = _fuel_savings(fuel_bundle.result)
        payload = ReportJsonOutput(
            demo=True,
            is_partial=False,
            included_verticals=list(ALL_REPORT_VERTICALS),
            missing_verticals=[],
            saved_to=str(output) if output is not None else None,
            total_annual_savings_eur=elec_sav + gas_sav + ins_sav + telco_sav + mortgage_sav,
            electricity_savings_eur=elec_sav,
            gas_savings_eur=gas_sav,
            insurance_savings_eur=ins_sav,
            telco_savings_eur=telco_sav,
            mortgage_savings_eur=mortgage_sav,
            fuel_route_savings_eur=fuel_sav,
            markdown=markdown,
        )
        assert_no_pii(payload.model_dump_json(), context="report --demo JSON")
        return payload

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    analyses = database.get_recent_analyses()
    if not analyses:
        raise EmptyReportError(
            "No hay análisis recientes guardados en SQLite. Ejecuta al menos una vertical "
            "(`peseta luz`, `gas`, `ruta`, `telco`, `seguros` o `hipoteca`) o usa `--demo`."
        )

    _, payload = render_recent_analyses_report(analyses, generated_at=generated_at)
    if output is not None:
        payload = payload.model_copy(update={"saved_to": str(output)})
    assert_no_pii(payload.model_dump_json(), context="report real JSON")
    return payload
