"""Exporta JSON Schemas oficiales de los contratos públicos CLI/MCP a docs/schemas/."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from peseta_core.describe import DescribeDocument
from peseta_core.electricity.simulator import ElectricitySimulationOutput
from peseta_core.ev.models import EvRouteOptimizationResult
from peseta_core.fuel.models import FuelRouteOptimizationResult, NearbyFuelResult
from peseta_core.gas.heating import HeatingComparisonOutput
from peseta_core.gas.models import GasSimulationOutput
from peseta_core.insurance import (
    CancellationLetterResult,
    InsuranceAuditResult,
    InsuranceDeductibleAnalysisResult,
    InsuranceRenewalComparisonResult,
)
from peseta_core.models.mcp import McpToolResponse
from peseta_core.mortgage.models import MortgageOutputDocument
from peseta_core.profile import ProfileSnapshot
from peseta_core.reporting import ReportJsonOutput
from peseta_core.telco import TelcoOptimizationOutput

ROOT_DIR = Path(__file__).resolve().parents[1]
SCHEMAS_DIR = ROOT_DIR / "docs" / "schemas"

SCHEMA_SPECS: tuple[tuple[str, type[BaseModel]], ...] = (
    ("electricity.schema.json", ElectricitySimulationOutput),
    ("gas.schema.json", GasSimulationOutput),
    ("heating.schema.json", HeatingComparisonOutput),
    ("fuel.schema.json", FuelRouteOptimizationResult),
    ("nearby_fuel.schema.json", NearbyFuelResult),
    ("ev_route.schema.json", EvRouteOptimizationResult),
    ("telco.schema.json", TelcoOptimizationOutput),
    ("insurance.schema.json", InsuranceAuditResult),
    ("insurance_renewal.schema.json", InsuranceRenewalComparisonResult),
    ("insurance_deductible.schema.json", InsuranceDeductibleAnalysisResult),
    ("cancellation.schema.json", CancellationLetterResult),
    ("mortgage.schema.json", MortgageOutputDocument),
    ("report.schema.json", ReportJsonOutput),
    ("mcp.schema.json", McpToolResponse[dict[str, Any]]),
    ("profile.schema.json", ProfileSnapshot),
    ("describe.schema.json", DescribeDocument),
)


def build_schema_document(model: type[BaseModel]) -> dict[str, Any]:
    """Construye un JSON Schema Draft 2020-12 determinista desde un modelo Pydantic."""
    schema = model.model_json_schema(mode="serialization")
    schema.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
    return schema


def export_all_schemas(output_dir: Path = SCHEMAS_DIR) -> list[Path]:
    """Escribe todos los esquemas JSON ordenados y con formato reproducible."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, model in SCHEMA_SPECS:
        target = output_dir / filename
        payload = json.dumps(
            build_schema_document(model), indent=2, ensure_ascii=False, sort_keys=True
        )
        target.write_text(f"{payload}\n", encoding="utf-8")
        written.append(target)
    return written


def main() -> None:
    """Punto de entrada CLI del exportador de JSON Schemas."""
    paths = export_all_schemas()
    for path in paths:
        print(path.relative_to(ROOT_DIR))


if __name__ == "__main__":
    main()
