"""Verificador determinista y literal de citas (grounding) sobre páginas PDF."""

import re
from collections.abc import Mapping, Sequence

from peseta_core.insurance.models import (
    GasInvoicePdfExtracted,
    GroundingCheckItem,
    GroundingReport,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
)

_HYPHEN_BREAK_RE = re.compile(r"-\s*(?:\r\n|\r|\n)\s*")
_MID_NUMBER_BREAK_RE = re.compile(r"([.,])\s*(?:\r\n|\r|\n)\s*(\d)")
_WHITESPACE_RE = re.compile(r"\s+")
_LIGATURE_CHARS = "\ufb00\ufb01\ufb02\ufb03\ufb04\u00ad\xa0"
_LIGATURE_TRANS = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\u00ad": "",
        "\xa0": " ",
    }
)


def normalize_grounding_text(text: str) -> str:
    """Normaliza ligaduras PDF, guiones de salto y espacios múltiples sin lógica difusa."""
    joined = text.translate(_LIGATURE_TRANS) if any(ch in text for ch in _LIGATURE_CHARS) else text
    if "-" in joined:
        joined = _HYPHEN_BREAK_RE.sub("", joined)
    if "\n" in joined or "\r" in joined:
        joined = _MID_NUMBER_BREAK_RE.sub(r"\1\2", joined)
    return _WHITESPACE_RE.sub(" ", joined).strip()


def verify_grounding(
    pages: Mapping[int, str],
    quotes: Sequence[tuple[str, str, int]],
) -> GroundingReport:
    """Comprueba que cada cita literal existe en la página declarada tras normalización."""
    needed_pages = {page_number for _, _, page_number in quotes}
    normalized_pages = {
        page_num: normalize_grounding_text(pages[page_num])
        for page_num in needed_pages
        if page_num in pages
    }
    verified_items: list[GroundingCheckItem] = []
    failed_items: list[GroundingCheckItem] = []

    for field_path, source_quote, page_number in quotes:
        clean_quote = normalize_grounding_text(source_quote)
        page_text = normalized_pages.get(page_number)

        if not clean_quote:
            failed_items.append(
                GroundingCheckItem(
                    field_path=field_path,
                    page_number=page_number,
                    source_quote=source_quote,
                    verified=False,
                    reason="La cita literal está vacía tras normalizar.",
                )
            )
            continue

        if page_text is None:
            failed_items.append(
                GroundingCheckItem(
                    field_path=field_path,
                    page_number=page_number,
                    source_quote=source_quote,
                    verified=False,
                    reason=f"La página {page_number} no existe en el documento.",
                )
            )
            continue

        if clean_quote in page_text:
            verified_items.append(
                GroundingCheckItem(
                    field_path=field_path,
                    page_number=page_number,
                    source_quote=source_quote,
                    verified=True,
                )
            )
        else:
            failed_items.append(
                GroundingCheckItem(
                    field_path=field_path,
                    page_number=page_number,
                    source_quote=source_quote,
                    verified=False,
                    reason=(
                        f"Cita literal no encontrada en la página {page_number} "
                        "(posible alucinación o página incorrecta)."
                    ),
                )
            )

    total = len(verified_items) + len(failed_items)
    return GroundingReport(
        total_checked=total,
        verified_count=len(verified_items),
        failed_count=len(failed_items),
        all_verified=len(failed_items) == 0,
        verified_items=verified_items,
        failed_items=failed_items,
    )


def extract_policy_grounding_quotes(
    policy: InsurancePolicyExtracted,
) -> list[tuple[str, str, int]]:
    """Extrae todas las citas declaradas en una póliza estructurada para verificarlas."""
    pc = policy.particular_conditions
    gc = policy.general_conditions
    quotes: list[tuple[str, str, int]] = [
        (
            "particular_conditions.annual_premium_eur",
            pc.annual_premium_eur.source_quote,
            pc.annual_premium_eur.page_number,
        ),
        (
            "particular_conditions.expiry_date",
            pc.expiry_date.source_quote,
            pc.expiry_date.page_number,
        ),
    ]

    if pc.start_date is not None:
        quotes.append(
            (
                "particular_conditions.start_date",
                pc.start_date.source_quote,
                pc.start_date.page_number,
            )
        )
    if pc.general_deductible_eur is not None:
        quotes.append(
            (
                "particular_conditions.general_deductible_eur",
                pc.general_deductible_eur.source_quote,
                pc.general_deductible_eur.page_number,
            )
        )

    for key, capital in pc.insured_capitals.items():
        quotes.append(
            (
                f"particular_conditions.insured_capitals.{key}",
                capital.source_quote,
                capital.page_number,
            )
        )

    for idx, cov in enumerate(pc.coverages):
        quotes.append(
            (
                f"particular_conditions.coverages[{idx}]",
                cov.source_quote,
                cov.page_number,
            )
        )
        if cov.insured_capital_eur is not None:
            quotes.append(
                (
                    f"particular_conditions.coverages[{idx}].insured_capital_eur",
                    cov.insured_capital_eur.source_quote,
                    cov.insured_capital_eur.page_number,
                )
            )
        if cov.deductible_eur is not None:
            quotes.append(
                (
                    f"particular_conditions.coverages[{idx}].deductible_eur",
                    cov.deductible_eur.source_quote,
                    cov.deductible_eur.page_number,
                )
            )

    for idx, exc in enumerate(gc.exclusions):
        quotes.append(
            (
                f"general_conditions.exclusions[{idx}]",
                exc.source_quote,
                exc.page_number,
            )
        )
    for idx, wait in enumerate(gc.waiting_periods):
        quotes.append(
            (
                f"general_conditions.waiting_periods[{idx}]",
                wait.source_quote,
                wait.page_number,
            )
        )
    for idx, lim in enumerate(gc.special_limits):
        quotes.append(
            (
                f"general_conditions.special_limits[{idx}]",
                lim.source_quote,
                lim.page_number,
            )
        )

    return quotes


def verify_policy_grounding(
    policy: InsurancePolicyExtracted,
    pages: Mapping[int, str],
) -> GroundingReport:
    """Verifica todas las citas literales de una póliza contra sus páginas de origen."""
    return verify_grounding(pages, extract_policy_grounding_quotes(policy))


def extract_invoice_pdf_grounding_quotes(
    invoice: InvoicePdfExtracted,
) -> list[tuple[str, str, int]]:
    """Extrae las citas declaradas en una factura eléctrica PDF sin QR."""
    quotes: list[tuple[str, str, int]] = [
        ("start_date", invoice.start_date.source_quote, invoice.start_date.page_number),
        ("end_date", invoice.end_date.source_quote, invoice.end_date.page_number),
        (
            "contracted_power_p1_kw",
            invoice.contracted_power_p1_kw.source_quote,
            invoice.contracted_power_p1_kw.page_number,
        ),
        (
            "contracted_power_p2_kw",
            invoice.contracted_power_p2_kw.source_quote,
            invoice.contracted_power_p2_kw.page_number,
        ),
        (
            "consumption_p1_kwh",
            invoice.consumption_p1_kwh.source_quote,
            invoice.consumption_p1_kwh.page_number,
        ),
        (
            "consumption_p2_kwh",
            invoice.consumption_p2_kwh.source_quote,
            invoice.consumption_p2_kwh.page_number,
        ),
        (
            "consumption_p3_kwh",
            invoice.consumption_p3_kwh.source_quote,
            invoice.consumption_p3_kwh.page_number,
        ),
        (
            "billed_total_eur",
            invoice.billed_total_eur.source_quote,
            invoice.billed_total_eur.page_number,
        ),
    ]
    if invoice.postal_code is not None:
        quotes.append(
            (
                "postal_code",
                invoice.postal_code.source_quote,
                invoice.postal_code.page_number,
            )
        )
    if invoice.meter_rental_eur is not None:
        quotes.append(
            (
                "meter_rental_eur",
                invoice.meter_rental_eur.source_quote,
                invoice.meter_rental_eur.page_number,
            )
        )
    return quotes


def verify_invoice_pdf_grounding(
    invoice: InvoicePdfExtracted,
    pages: Mapping[int, str],
) -> GroundingReport:
    """Verifica todas las citas literales de una factura PDF contra sus páginas."""
    return verify_grounding(pages, extract_invoice_pdf_grounding_quotes(invoice))


def extract_gas_invoice_pdf_grounding_quotes(
    invoice: GasInvoicePdfExtracted,
) -> list[tuple[str, str, int]]:
    """Extrae las citas declaradas en una factura de gas PDF sin QR."""
    quotes: list[tuple[str, str, int]] = [
        ("start_date", invoice.start_date.source_quote, invoice.start_date.page_number),
        ("end_date", invoice.end_date.source_quote, invoice.end_date.page_number),
        (
            "consumption_kwh",
            invoice.consumption_kwh.source_quote,
            invoice.consumption_kwh.page_number,
        ),
    ]
    if invoice.postal_code is not None:
        quotes.append(
            (
                "postal_code",
                invoice.postal_code.source_quote,
                invoice.postal_code.page_number,
            )
        )
    if invoice.billed_total_eur is not None:
        quotes.append(
            (
                "billed_total_eur",
                invoice.billed_total_eur.source_quote,
                invoice.billed_total_eur.page_number,
            )
        )
    if invoice.meter_rental_eur is not None:
        quotes.append(
            (
                "meter_rental_eur",
                invoice.meter_rental_eur.source_quote,
                invoice.meter_rental_eur.page_number,
            )
        )
    return quotes


def verify_gas_invoice_pdf_grounding(
    invoice: GasInvoicePdfExtracted,
    pages: Mapping[int, str],
) -> GroundingReport:
    """Verifica todas las citas literales de una factura de gas PDF contra sus páginas."""
    return verify_grounding(pages, extract_gas_invoice_pdf_grounding_quotes(invoice))
