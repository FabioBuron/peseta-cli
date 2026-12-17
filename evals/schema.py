"""Esquema Pydantic del Golden Dataset para evaluación de extracción PDF."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.insurance.models import (
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    LegalNoticeDeadlines,
    PolicyLineOfBusiness,
)

GoldenDocumentType = Literal["INSURANCE_POLICY", "ELECTRICITY_INVOICE"]


class GoldenCaseSpec(BaseModel):
    """Especificación ground-truth de un documento del Golden Dataset."""

    case_id: str
    pdf_filename: str
    document_type: GoldenDocumentType
    line_of_business: PolicyLineOfBusiness | None = None
    reference_date: date
    expected_policy: InsurancePolicyExtracted | None = None
    expected_legal_deadlines: LegalNoticeDeadlines | None = None
    expected_invoice: InvoicePdfExtracted | None = None
    injected_pii: dict[str, list[str]] = Field(default_factory=dict)
