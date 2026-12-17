"""Generador determinista del Golden Dataset en PDF + ground truth JSON para evals."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from evals.schema import GoldenCaseSpec
from peseta_cli.ai.pdf import extract_pdf_pages
from peseta_cli.ai.privacy import LocalNerRedactor, NerEntitySpan, redact_pages_two_layer
from peseta_core.insurance.grounding import verify_invoice_pdf_grounding, verify_policy_grounding
from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import (
    CoverageItem,
    ExclusionClause,
    GroundedField,
    InsurancePolicyExtracted,
    InvoicePdfExtracted,
    PolicyGeneralConditions,
    PolicyParticularConditions,
)
from peseta_core.privacy import assert_no_pii
from peseta_core.privacy.validators import (
    DNI_LETTERS,
    is_valid_cif,
    is_valid_cups,
    is_valid_dni_nie,
    is_valid_spanish_iban,
    is_valid_spanish_plate,
)

DATASET_DIR = Path(__file__).resolve().parent / "golden_dataset"
_DETERMINISTIC_CREATED_AT = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

_FONT_SEARCH_CANDIDATES: tuple[tuple[Path, Path], ...] = (
    (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ),
    (
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ),
    (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
    ),
)


def _resolve_ttf_fonts() -> tuple[Path, Path]:
    """Localiza una pareja de fuentes TrueType Unicode (regular + bold)."""
    for regular, bold in _FONT_SEARCH_CANDIDATES:
        if regular.is_file() and bold.is_file():
            return regular, bold
    raise FileNotFoundError(
        "No se encontraron fuentes TrueType Unicode (DejaVuSans/LiberationSans) "
        "para generar PDFs UTF-8 con acentos y símbolo €."
    )


def _make_dni(digits8: str) -> str:
    value = f"{digits8}{DNI_LETTERS[int(digits8) % 23]}"
    assert is_valid_dni_nie(value), f"DNI inválido generado: {value}"
    return value


def _make_nie(prefix: str, digits7: str) -> str:
    prefix_map = {"X": "0", "Y": "1", "Z": "2"}
    num = int(f"{prefix_map[prefix]}{digits7}")
    value = f"{prefix}{digits7}{DNI_LETTERS[num % 23]}"
    assert is_valid_dni_nie(value), f"NIE inválido generado: {value}"
    return value


def _make_cif(entity_type: str, digits7: str) -> str:
    even_sum = sum(int(digits7[idx]) for idx in (1, 3, 5))
    odd_sum = sum(
        ((int(digits7[idx]) * 2) // 10) + ((int(digits7[idx]) * 2) % 10) for idx in (0, 2, 4, 6)
    )
    control_digit = (10 - ((even_sum + odd_sum) % 10)) % 10
    control_letters = "JABCDEFGHI"
    control = (
        control_letters[control_digit]
        if entity_type in {"P", "Q", "R", "S", "W", "N"}
        else str(control_digit)
    )
    value = f"{entity_type}{digits7}{control}"
    assert is_valid_cif(value), f"CIF inválido generado: {value}"
    return value


def _make_spanish_iban(bban20: str) -> str:
    assert len(bban20) == 20 and bban20.isdigit()
    remainder = int(f"{bban20}142800") % 97
    check = 98 - remainder
    value = f"ES{check:02d}{bban20}"
    assert is_valid_spanish_iban(value), f"IBAN inválido generado: {value}"
    return value


def _make_cups(digits16: str, suffix: str = "0F") -> str:
    assert len(digits16) == 16 and digits16.isdigit()
    remainder = int(digits16) % 529
    letters = f"{DNI_LETTERS[remainder // 23]}{DNI_LETTERS[remainder % 23]}"
    value = f"ES{digits16}{letters}{suffix}"
    assert is_valid_cups(value), f"CUPS inválido generado: {value}"
    return value


def _make_plate(digits4: str, letters3: str) -> str:
    value = f"{digits4} {letters3}"
    assert is_valid_spanish_plate(value), f"Matrícula inválida generada: {value}"
    return value


class _KnownPiiNerRedactor:
    """Redactor NER determinista que sustituye nombres y direcciones conocidos del caso."""

    def __init__(self, persons: list[str], addresses: list[str]) -> None:
        self._persons = persons
        self._addresses = addresses

    def is_available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    def detect_entities(self, text: str) -> list[NerEntitySpan]:
        spans: list[NerEntitySpan] = []
        for entity_type, values in (("PERSONA", self._persons), ("DIRECCION", self._addresses)):
            for raw_val in values:
                for match in re.finditer(re.escape(raw_val), text):
                    spans.append(
                        NerEntitySpan(
                            entity_type=entity_type,
                            start=match.start(),
                            end=match.end(),
                            score=1.0,
                        )
                    )
        return spans


class _GoldenPdf(FPDF):
    """Subclase de FPDF con fuente DejaVu Unicode y cabecera/pie discretos."""

    def __init__(self, doc_title: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self._doc_title = doc_title
        regular_font, bold_font = _resolve_ttf_fonts()
        self.add_font("DejaVu", "", str(regular_font))
        self.add_font("DejaVu", "B", str(bold_font))
        self.set_creation_date(_DETERMINISTIC_CREATED_AT)
        self.set_auto_page_break(auto=True, margin=16)

    def header(self) -> None:
        self.set_font("DejaVu", "B", 9)
        self.set_text_color(70, 85, 105)
        self.cell(
            0,
            6,
            self._doc_title,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
            align="L",
        )
        self.set_draw_color(200, 210, 225)
        self.line(10, self.get_y(), 200, self.get_y())
        self.ln(3)
        self.set_text_color(15, 23, 42)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("DejaVu", "", 8)
        self.set_text_color(100, 116, 139)
        self.cell(
            0,
            6,
            f"Documento sintético Golden Dataset · Página {self.page_no()}",
            align="R",
        )


def _write_heading(pdf: _GoldenPdf, title: str) -> None:
    pdf.set_font("DejaVu", "B", 12)
    pdf.set_fill_color(241, 245, 249)
    pdf.cell(0, 8, title, new_x=XPos.LMARGIN, new_y=YPos.NEXT, fill=True)
    pdf.ln(2)
    pdf.set_font("DejaVu", "", 10)


def _write_lines(pdf: _GoldenPdf, lines: list[str], *, line_height: float = 6.0) -> None:
    pdf.set_font("DejaVu", "", 10)
    for line in lines:
        pdf.multi_cell(0, line_height, line, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


def _write_two_col_table(
    pdf: _GoldenPdf,
    headers: tuple[str, str],
    rows: list[tuple[str, str]],
    *,
    col_widths: tuple[float, float] = (72.0, 118.0),
) -> None:
    """Dibuja una tabla de dos columnas permitiendo saltos de línea reales en la segunda."""
    pdf.set_font("DejaVu", "B", 9.5)
    pdf.set_fill_color(226, 232, 240)
    pdf.cell(col_widths[0], 7, headers[0], border=1, fill=True)
    pdf.cell(col_widths[1], 7, headers[1], border=1, fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_font("DejaVu", "", 9.5)
    line_h = 5.5
    for left, right in rows:
        y_start = pdf.get_y()
        x_start = pdf.get_x()
        pdf.set_xy(x_start + col_widths[0], y_start)
        pdf.multi_cell(col_widths[1], line_h, right, border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        y_end = pdf.get_y()
        row_h = max(y_end - y_start, line_h)
        pdf.set_xy(x_start, y_start)
        pdf.multi_cell(col_widths[0], row_h, left, border=1)
        pdf.set_xy(x_start, y_end)
    pdf.ln(3)


@dataclass(frozen=True)
class _CaseBuilder:
    case_id: str
    builder: Callable[[Path], GoldenCaseSpec]


def _build_01_auto_standard(output_dir: Path) -> GoldenCaseSpec:
    case_id = "01_auto_standard"
    pdf_name = f"{case_id}.pdf"
    person = "Lucía Fernández Martín"
    dni = _make_dni("41235879")
    iban = _make_spanish_iban("21000418450200051332")
    plate = _make_plate("4821", "KLP")
    phone = "612 345 678"
    email = "lucia.fernandez@ejemplo.es"
    address = "Calle Velázquez 42, 3º B, 28001 Madrid"

    q_prem = "Prima total anual (impuestos y recargos incluidos): 612,40 €"
    q_start = "Fecha de efecto inicial: 15/09/2025"
    q_exp = "Fecha de vencimiento anual de la póliza: 15/09/2026"
    q_ded = "Franquicia general aplicable a daños propios: 200,00 € por siniestro"
    q_rcv = "Responsabilidad civil voluntaria: 50.000.000,00 € por siniestro"
    q_acc = "Accidentes personales del conductor: capital asegurado de 30.000,00 €"
    q_dp = "Daños propios e incendio con franquicia general de 200,00 €"
    q_lun = "Rotura de lunas sin franquicia (0,00 €) en taller libre o concertado"
    q_asi = "Asistencia en viaje km 0: remolque ilimitado nacional y 4.500,00 € en extranjero"
    q_ex1 = (
        "Cláusula 11. Quedan excluidos los daños cuando el conductor supere la tasa legal "
        "de alcohol o estupefacientes."
    )
    q_ex2 = (
        "Cláusula 16. Se excluyen los daños sufridos al circular por vías no aptas o "
        "circuitos de competición."
    )
    q_lim = "Sublímite de rescate en vías forestales transitables hasta 450,00 € por intervención."

    pdf = _GoldenPdf("SEGUROS ATLÁNTICO AUTO S.A. · PÓLIZA POL-AUTO-2026-001")
    pdf.add_page()
    _write_heading(pdf, "1. DATOS IDENTIFICATIVOS DEL TOMADOR (DOCUMENTO SINTÉTICO)")
    _write_lines(
        pdf,
        [
            f"Tomador asegurado: {person}",
            f"NIF / DNI del tomador: {dni}",
            f"Domicilio fiscal: {address}",
            f"Teléfono de contacto: {phone}",
            f"Correo electrónico: {email}",
            f"Matrícula del vehículo asegurado: {plate}",
            f"Cuenta domiciliación IBAN: {iban}",
        ],
    )
    _write_heading(pdf, "2. CONDICIONES PARTICULARES DE LA PÓLIZA")
    _write_lines(
        pdf,
        [
            "Entidad aseguradora: Seguros Atlántico Auto S.A.",
            "Número de póliza asignado: POL-AUTO-2026-001",
            "Modalidad contratada: Auto Todo Riesgo Confort",
            q_prem,
            q_start,
            q_exp,
            q_ded,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. CUADRO DE CAPITALES Y GARANTÍAS INCLUIDAS")
    _write_lines(pdf, [q_rcv, q_acc, q_dp, q_lun, q_asi])

    pdf.add_page()
    _write_heading(pdf, "4. CONDICIONES GENERALES, EXCLUSIONES Y SUBLÍMITES")
    _write_lines(pdf, [q_ex1, q_ex2, q_lim])
    pdf.output(str(output_dir / pdf_name))

    expiry = date(2026, 9, 15)
    ref_date = date(2026, 7, 1)
    expected_policy = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Seguros Atlántico Auto S.A.",
            product_name="Auto Todo Riesgo Confort",
            line_of_business="AUTO",
            policy_label="POL-AUTO-2026-001",
            annual_premium_eur=GroundedField(
                value=Decimal("612.40"), source_quote=q_prem, page_number=1
            ),
            expiry_date=GroundedField(value=expiry, source_quote=q_exp, page_number=1),
            start_date=GroundedField(value=date(2025, 9, 15), source_quote=q_start, page_number=1),
            general_deductible_eur=GroundedField(
                value=Decimal("200.00"), source_quote=q_ded, page_number=1
            ),
            insured_capitals={
                "responsabilidad_civil_voluntaria": GroundedField(
                    value=Decimal("50000000.00"), source_quote=q_rcv, page_number=2
                ),
                "accidentes_conductor": GroundedField(
                    value=Decimal("30000.00"), source_quote=q_acc, page_number=2
                ),
            },
            coverages=[
                CoverageItem(
                    coverage_key="danos_propios",
                    name="Daños propios con franquicia",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("200.00"), source_quote=q_dp, page_number=2
                    ),
                    source_quote=q_dp,
                    page_number=2,
                ),
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("0.00"), source_quote=q_lun, page_number=2
                    ),
                    source_quote=q_lun,
                    page_number=2,
                ),
                CoverageItem(
                    coverage_key="asistencia_carretera",
                    name="Asistencia en viaje km 0",
                    included=True,
                    insured_capital_eur=GroundedField(
                        value=Decimal("4500.00"), source_quote=q_asi, page_number=2
                    ),
                    source_quote=q_asi,
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(
            exclusions=[
                ExclusionClause(
                    category="Alcoholemia y estupefacientes",
                    summary="Excluidos siniestros superando la tasa legal.",
                    severity="medium",
                    source_quote=q_ex1,
                    page_number=3,
                ),
                ExclusionClause(
                    category="Vías no aptas",
                    summary="Excluidos daños en circuitos o vías no aptas.",
                    severity="low",
                    source_quote=q_ex2,
                    page_number=3,
                ),
            ],
            special_limits=[
                GroundedField(
                    value="Rescate en vías forestales transitables hasta 450,00 €",
                    source_quote=q_lim,
                    page_number=3,
                )
            ],
        ),
    )
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="INSURANCE_POLICY",
        line_of_business="AUTO",
        reference_date=ref_date,
        expected_policy=expected_policy,
        expected_legal_deadlines=calculate_legal_deadlines(expiry, reference_date=ref_date),
        injected_pii={
            "person_name": [person],
            "dni_nie": [dni],
            "iban": [iban],
            "plate": [plate],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


def _build_02_auto_hidden_trap(output_dir: Path) -> GoldenCaseSpec:
    case_id = "02_auto_hidden_trap"
    pdf_name = f"{case_id}.pdf"
    person = "Javier Navarro Ruiz"
    nie = _make_nie("Y", "3481920")
    iban = _make_spanish_iban("00491500051234567892")
    plate = _make_plate("7394", "MNV")
    phone = "644 218 903"
    email = "j.navarro@ejemplo.org"
    address = "Avenida Diagonal 418, 2º 1ª, 08037 Barcelona"

    q_prem = "Prima anual total ofertada (impuestos incluidos): 468,90 €"
    q_start = "Fecha de inicio prevista: 31/03/2025"
    q_exp = "Fecha de vencimiento anual propuesta: 31/03/2026"
    q_ded = "Franquicia general aplicable en daños propios: 450,00 € por siniestro"
    q_rcv = "Responsabilidad civil voluntaria: 50.000.000,00 € por siniestro"
    q_acc = "Accidentes personales del conductor con límite de 15.000,00 €"
    q_lun = "Rotura de lunas con franquicia fija de 250,00 € en taller concertado"
    q_asi = "Asistencia en carretera limitada a un radio de 50 km desde el domicilio"
    q_ex1 = (
        "Cláusula 18.4. Queda expresamente excluido el vehículo de sustitución en cualquier "
        "modalidad de siniestro o avería."
    )
    q_ex2 = (
        "Cláusula 21.1. No quedan cubiertos los daños ocasionados por pedrisco, granizo ni "
        "fenómenos meteorológicos extraordinarios."
    )
    q_lim = "Límite máximo de repatriación sanitaria en extranjero: 1.200,00 € por anualidad."

    pdf = _GoldenPdf("ECODRIVE DIRECT SEGUROS S.A. · PRESUPUESTO PRE-AUTO-2026-002")
    pdf.add_page()
    _write_heading(pdf, "1. DATOS DEL SOLICITANTE (DOCUMENTO SINTÉTICO)")
    _write_lines(
        pdf,
        [
            f"Solicitante: {person}",
            f"NIE del solicitante: {nie}",
            f"Dirección postal: {address}",
            f"Teléfono móvil: {phone}",
            f"Correo electrónico: {email}",
            f"Matrícula declarada: {plate}",
            f"Cuenta IBAN aportada: {iban}",
        ],
    )
    _write_heading(pdf, "2. CONDICIONES PARTICULARES DEL PRESUPUESTO")
    _write_lines(
        pdf,
        [
            "Entidad aseguradora: EcoDrive Direct Seguros S.A.",
            "Número de presupuesto: PRE-AUTO-2026-002",
            "Producto ofertado: Auto Básico Ahorro",
            q_prem,
            q_start,
            q_exp,
            q_ded,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. DETALLE DE COBERTURAS Y SUBLÍMITES")
    _write_lines(pdf, [q_rcv, q_acc, q_lun, q_asi])

    pdf.add_page()
    _write_heading(pdf, "4. EXCLUSIONES ESPECÍFICAS EN LETRA PEQUEÑA")
    _write_lines(pdf, [q_ex1, q_ex2, q_lim])
    pdf.output(str(output_dir / pdf_name))

    expiry = date(2026, 3, 31)
    ref_date = date(2026, 2, 20)
    expected_policy = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="EcoDrive Direct Seguros S.A.",
            product_name="Auto Básico Ahorro",
            line_of_business="AUTO",
            policy_label="PRE-AUTO-2026-002",
            annual_premium_eur=GroundedField(
                value=Decimal("468.90"), source_quote=q_prem, page_number=1
            ),
            expiry_date=GroundedField(value=expiry, source_quote=q_exp, page_number=1),
            start_date=GroundedField(value=date(2025, 3, 31), source_quote=q_start, page_number=1),
            general_deductible_eur=GroundedField(
                value=Decimal("450.00"), source_quote=q_ded, page_number=1
            ),
            insured_capitals={
                "responsabilidad_civil_voluntaria": GroundedField(
                    value=Decimal("50000000.00"), source_quote=q_rcv, page_number=2
                ),
                "accidentes_conductor": GroundedField(
                    value=Decimal("15000.00"), source_quote=q_acc, page_number=2
                ),
            },
            coverages=[
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas con franquicia",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("250.00"), source_quote=q_lun, page_number=2
                    ),
                    source_quote=q_lun,
                    page_number=2,
                ),
                CoverageItem(
                    coverage_key="asistencia_carretera",
                    name="Asistencia en carretera limitada",
                    included=True,
                    source_quote=q_asi,
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(
            exclusions=[
                ExclusionClause(
                    category="Vehículo de sustitución",
                    summary="Excluido expresamente el vehículo de sustitución.",
                    severity="high",
                    source_quote=q_ex1,
                    page_number=3,
                ),
                ExclusionClause(
                    category="Pedrisco y granizo",
                    summary="Excluidos los daños por pedrisco o granizo.",
                    severity="high",
                    source_quote=q_ex2,
                    page_number=3,
                ),
            ],
            special_limits=[
                GroundedField(
                    value="Límite máximo de repatriación sanitaria en extranjero: 1.200,00 €",
                    source_quote=q_lim,
                    page_number=3,
                )
            ],
        ),
    )
    deadlines = calculate_legal_deadlines(expiry, reference_date=ref_date)
    assert deadlines.policyholder_cancel_deadline == date(2026, 2, 28)
    assert deadlines.status == "URGENT"
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="INSURANCE_POLICY",
        line_of_business="AUTO",
        reference_date=ref_date,
        expected_policy=expected_policy,
        expected_legal_deadlines=deadlines,
        injected_pii={
            "person_name": [person],
            "dni_nie": [nie],
            "iban": [iban],
            "plate": [plate],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


def _build_03_home_leap_year(output_dir: Path) -> GoldenCaseSpec:
    case_id = "03_home_leap_year"
    pdf_name = f"{case_id}.pdf"
    person = "Elena Morales Vega"
    dni = _make_dni("50984123")
    cif = _make_cif("A", "2812345")
    iban = _make_spanish_iban("01822370410201592837")
    phone = "655 871 234"
    email = "elena.morales@ejemplo.es"
    address = "Paseo de la Castellana 110, 5º D, 28046 Madrid"

    q_prem = "Prima anual total (Consorcio e IPS incluidos): 342,75 €"
    q_start = "Fecha de efecto inicial: 31/03/2027"
    q_exp = "Fecha de vencimiento anual (año bisiesto): 31/03/2028"
    q_ded = "Franquicia general aplicable en daños materiales: 100,00 €"
    q_cont = (
        "Capital asegurado de Continente: 180.000,00 € a primer riesgo estructural según "
        "memoria constructiva vigente."
    )
    q_cnt = (
        "Capital asegurado de Contenido: 45.000,00 € para ajuar doméstico y "
        "electrodomésticos habituales."
    )
    q_rc = (
        "Responsabilidad civil familiar privada: 300.000,00 € por siniestro frente a "
        "reclamaciones de terceros."
    )
    q_agua = (
        "Cobertura de daños por agua con búsqueda y reparación de tuberías empotradas "
        "incluida sin franquicia adicional."
    )
    q_ex1 = (
        "Cláusula 9.2. Quedan excluidos los daños por agua derivados de tuberías vistas en "
        "evidente estado de abandono o falta de mantenimiento."
    )
    q_lim = (
        "Sublímite específico para joyas y objetos de valor depositados en caja fuerte: "
        "6.000,00 € por siniestro."
    )

    pdf = _GoldenPdf("IBÉRICA HOGAR PROTECCIÓN S.A. · PÓLIZA POL-HOG-2028-003")
    pdf.add_page()
    _write_heading(pdf, "1. DATOS DEL TOMADOR Y RIESGO ASEGURADO (SINTÉTICO)")
    _write_lines(
        pdf,
        [
            f"Tomador de la póliza: {person}",
            f"DNI del tomador: {dni}",
            f"CIF comunidad colaboradora: {cif}",
            f"Vivienda asegurada: {address}",
            f"Teléfono de avisos: {phone}",
            f"Email de notificaciones: {email}",
            f"IBAN para cobro de recibos: {iban}",
        ],
    )
    _write_heading(pdf, "2. CONDICIONES PARTICULARES HOGAR")
    _write_lines(
        pdf,
        [
            "Entidad aseguradora: Ibérica Hogar Protección S.A.",
            "Número de póliza hogar: POL-HOG-2028-003",
            "Producto asegurado: Hogar Integral Plus",
            q_prem,
            q_start,
            q_exp,
            q_ded,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. TABLA MULTILÍNEA DE CAPITALES Y COBERTURAS")
    _write_two_col_table(
        pdf,
        ("Garantía contratada", "Capital asegurado y alcance detallado en condiciones"),
        [
            ("Continente vivienda", q_cont),
            ("Contenido mobiliario", q_cnt),
            ("Responsabilidad civil familiar", q_rc),
            ("Daños por agua y localización", q_agua),
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "4. EXCLUSIONES Y SUBLÍMITES DE CONDICIONES GENERALES")
    _write_lines(pdf, [q_ex1, q_lim])
    pdf.output(str(output_dir / pdf_name))

    expiry = date(2028, 3, 31)
    ref_date = date(2028, 2, 1)
    expected_policy = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Ibérica Hogar Protección S.A.",
            product_name="Hogar Integral Plus",
            line_of_business="HOME",
            policy_label="POL-HOG-2028-003",
            annual_premium_eur=GroundedField(
                value=Decimal("342.75"), source_quote=q_prem, page_number=1
            ),
            expiry_date=GroundedField(value=expiry, source_quote=q_exp, page_number=1),
            start_date=GroundedField(value=date(2027, 3, 31), source_quote=q_start, page_number=1),
            general_deductible_eur=GroundedField(
                value=Decimal("100.00"), source_quote=q_ded, page_number=1
            ),
            insured_capitals={
                "continente": GroundedField(
                    value=Decimal("180000.00"), source_quote=q_cont, page_number=2
                ),
                "contenido": GroundedField(
                    value=Decimal("45000.00"), source_quote=q_cnt, page_number=2
                ),
                "responsabilidad_civil_familiar": GroundedField(
                    value=Decimal("300000.00"), source_quote=q_rc, page_number=2
                ),
            },
            coverages=[
                CoverageItem(
                    coverage_key="danos_agua",
                    name="Daños por agua y localización",
                    included=True,
                    source_quote=q_agua,
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(
            exclusions=[
                ExclusionClause(
                    category="Tuberías sin mantenimiento",
                    summary="Excluidos daños por agua en tuberías vistas sin mantenimiento.",
                    severity="medium",
                    source_quote=q_ex1,
                    page_number=3,
                ),
            ],
            special_limits=[
                GroundedField(
                    value="Joyas en caja fuerte hasta 6.000,00 €",
                    source_quote=q_lim,
                    page_number=3,
                )
            ],
        ),
    )
    deadlines = calculate_legal_deadlines(expiry, reference_date=ref_date)
    assert deadlines.policyholder_cancel_deadline == date(2028, 2, 29)
    assert deadlines.status == "SAFE"
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="INSURANCE_POLICY",
        line_of_business="HOME",
        reference_date=ref_date,
        expected_policy=expected_policy,
        expected_legal_deadlines=deadlines,
        injected_pii={
            "person_name": [person],
            "dni_nie": [dni],
            "cif": [cif],
            "iban": [iban],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


def _build_04_health_copay(output_dir: Path) -> GoldenCaseSpec:
    case_id = "04_health_copay"
    pdf_name = f"{case_id}.pdf"
    person = "Mateo Serrano Gil"
    nie = _make_nie("X", "6194025")
    iban = _make_spanish_iban("20381054216000481920")
    phone = "677 302 419"
    email = "mateo.serrano@ejemplo.net"
    address = "Calle Colón 18, Piso 4, 46004 Valencia"

    q_prem = "Prima anual total (recargo CCS incluido): 894,60 €"
    q_start = "Fecha de efecto de la póliza: 01/01/2026"
    q_exp = "Fecha de vencimiento anual: 31/12/2026"
    q_ded = "Franquicia / copago general base por acto médico: 12,00 €"
    q_urg = (
        "Asistencia de urgencias en el extranjero con reembolso máximo de 15.000,00 € por viaje."
    )
    q_con = "Consultas de medicina primaria y especialistas con copago de 12,00 € por acto médico."
    q_hos = "Hospitalización médica y quirúrgica sin límite económico anual en centros concertados."
    q_ex1 = (
        "Exclusión A. Quedan excluidos los tratamientos estéticos o cirugía plástica sin "
        "finalidad reconstructiva."
    )
    q_ex2 = (
        "Exclusión B. Quedan excluidas las patologías previas conocidas no declaradas en el "
        "cuestionario de salud."
    )
    q_w1 = (
        "Carencia 1: Periodo de carencia de 6 meses para hospitalización e intervenciones "
        "quirúrgicas programadas."
    )
    q_w2 = (
        "Carencia 2: Periodo de carencia de 8 meses para asistencia obstétrica al parto y "
        "neonatología."
    )

    pdf = _GoldenPdf("SALUD IBÉRICA ASISTENCIA S.A. · PÓLIZA POL-SAL-2026-004")
    pdf.add_page()
    _write_heading(pdf, "1. DATOS DEL ASEGURADO TITULAR (DOCUMENTO SINTÉTICO)")
    _write_lines(
        pdf,
        [
            f"Titular asegurado: {person}",
            f"NIE del titular: {nie}",
            f"Domicilio de correspondencia: {address}",
            f"Teléfono de contacto: {phone}",
            f"Correo electrónico: {email}",
            f"Cuenta bancaria IBAN: {iban}",
        ],
    )
    _write_heading(pdf, "2. CONDICIONES PARTICULARES DE ASISTENCIA SANITARIA")
    _write_lines(
        pdf,
        [
            "Entidad aseguradora: Salud Ibérica Asistencia S.A.",
            "Número de póliza salud en España: POL-SAL-2026-004",
            "Producto contratado: Salud Cuadro Médico Copago",
            q_prem,
            q_start,
            q_exp,
            q_ded,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. COBERTURAS MÉDICAS Y COPAGOS")
    _write_lines(pdf, [q_con, q_hos, q_urg])

    pdf.add_page()
    _write_heading(pdf, "4. ANEXO DE CARENCIAS Y EXCLUSIONES EXPLÍCITAS")
    _write_lines(pdf, [q_w1, q_w2, q_ex1, q_ex2])
    pdf.output(str(output_dir / pdf_name))

    expiry = date(2026, 12, 31)
    ref_date = date(2026, 10, 1)
    expected_policy = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Salud Ibérica Asistencia S.A.",
            product_name="Salud Cuadro Médico Copago",
            line_of_business="HEALTH",
            policy_label="POL-SAL-2026-004",
            annual_premium_eur=GroundedField(
                value=Decimal("894.60"), source_quote=q_prem, page_number=1
            ),
            expiry_date=GroundedField(value=expiry, source_quote=q_exp, page_number=1),
            start_date=GroundedField(value=date(2026, 1, 1), source_quote=q_start, page_number=1),
            general_deductible_eur=GroundedField(
                value=Decimal("12.00"), source_quote=q_ded, page_number=1
            ),
            insured_capitals={
                "urgencias_extranjero": GroundedField(
                    value=Decimal("15000.00"), source_quote=q_urg, page_number=2
                ),
            },
            coverages=[
                CoverageItem(
                    coverage_key="consultas_copago",
                    name="Medicina primaria y especialistas con copago",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("12.00"), source_quote=q_con, page_number=2
                    ),
                    source_quote=q_con,
                    page_number=2,
                ),
                CoverageItem(
                    coverage_key="hospitalizacion",
                    name="Hospitalización médica y quirúrgica",
                    included=True,
                    source_quote=q_hos,
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(
            exclusions=[
                ExclusionClause(
                    category="Tratamientos estéticos",
                    summary="Excluida cirugía estética o plástica no reconstructiva.",
                    severity="high",
                    source_quote=q_ex1,
                    page_number=3,
                ),
                ExclusionClause(
                    category="Patologías preexistentes",
                    summary="Excluidas patologías previas no declaradas en cuestionario.",
                    severity="high",
                    source_quote=q_ex2,
                    page_number=3,
                ),
            ],
            waiting_periods=[
                GroundedField(
                    value="6 meses hospitalización e intervenciones quirúrgicas",
                    source_quote=q_w1,
                    page_number=3,
                ),
                GroundedField(
                    value="8 meses asistencia al parto y neonatología",
                    source_quote=q_w2,
                    page_number=3,
                ),
            ],
        ),
    )
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="INSURANCE_POLICY",
        line_of_business="HEALTH",
        reference_date=ref_date,
        expected_policy=expected_policy,
        expected_legal_deadlines=calculate_legal_deadlines(expiry, reference_date=ref_date),
        injected_pii={
            "person_name": [person],
            "dni_nie": [nie],
            "iban": [iban],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


def _build_05_electricity_invoice_no_qr_20td(output_dir: Path) -> GoldenCaseSpec:
    case_id = "05_electricity_invoice_no_qr_20td"
    pdf_name = f"{case_id}.pdf"
    person = "Carmen Delgado Ortiz"
    dni = _make_dni("72849103")
    cups = _make_cups("0021000000012345", "0F")
    iban = _make_spanish_iban("14650100922030405061")
    phone = "688 120 456"
    email = "carmen.delgado@ejemplo.es"
    address = "Calle Fuencarral 84, 1º Izq, 28004 Madrid"

    q_cp = "Código postal de suministro: 28015"
    q_s = "Fecha de inicio de facturación: 2025-02-01"
    q_e = "Fecha de fin de facturación: 2025-02-28"
    q_p1 = "Potencia contratada P1 (punta): 4,60 kW"
    q_p2 = "Potencia contratada P2 (valle): 3,45 kW"
    q_c1 = "Consumo energía activa P1 (punta): 118,40 kWh"
    q_c2 = "Consumo energía activa P2 (llano): 142,60 kWh"
    q_c3 = "Consumo energía activa P3 (valle): 205,15 kWh"
    q_al = "Alquiler de equipo de medida (28 días): 0,75 €"
    q_tot = "Importe total factura: 128,47 €"

    pdf = _GoldenPdf("ENERGÍA PENINSULAR COMERCIALIZADORA · FACTURA FAC-LUZ-2025-005")
    pdf.add_page()
    _write_heading(pdf, "1. DATOS DEL TITULAR Y SUMINISTRO (SIN CÓDIGO QR CNMC)")
    _write_lines(
        pdf,
        [
            f"Titular del contrato: {person}",
            f"DNI titular: {dni}",
            f"Dirección del punto de suministro: {address}",
            f"Teléfono de atención: {phone}",
            f"Correo electrónico: {email}",
            f"Código CUPS: {cups}",
            f"Domiciliación bancaria IBAN: {iban}",
        ],
    )
    _write_heading(pdf, "2. PARÁMETROS TÉCNICOS DEL PERIODO FACTURADO")
    _write_lines(
        pdf,
        [
            q_cp,
            "Número de factura en España: FAC-LUZ-2025-005",
            "Peaje de acceso y cargos: 2.0TD",
            q_s,
            q_e,
            q_p1,
            q_p2,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. DESGLOSE DE CONSUMOS, IMPUESTOS Y TOTAL FACTURA")
    _write_lines(
        pdf,
        [
            q_c1,
            q_c2,
            q_c3,
            q_al,
            "Financiación bono social aplicada; sin descuento de consumidor vulnerable.",
            "Impuesto Especial sobre la Electricidad (5,11269632%) e IVA (21%) incluidos.",
            q_tot,
        ],
    )
    pdf.output(str(output_dir / pdf_name))

    expected_invoice = InvoicePdfExtracted(
        tariff_code="2.0TD",
        postal_code=GroundedField(value="28015", source_quote=q_cp, page_number=1),
        start_date=GroundedField(value=date(2025, 2, 1), source_quote=q_s, page_number=1),
        end_date=GroundedField(value=date(2025, 2, 28), source_quote=q_e, page_number=1),
        contracted_power_p1_kw=GroundedField(
            value=Decimal("4.60"), source_quote=q_p1, page_number=1
        ),
        contracted_power_p2_kw=GroundedField(
            value=Decimal("3.45"), source_quote=q_p2, page_number=1
        ),
        consumption_p1_kwh=GroundedField(value=Decimal("118.40"), source_quote=q_c1, page_number=2),
        consumption_p2_kwh=GroundedField(value=Decimal("142.60"), source_quote=q_c2, page_number=2),
        consumption_p3_kwh=GroundedField(value=Decimal("205.15"), source_quote=q_c3, page_number=2),
        billed_total_eur=GroundedField(value=Decimal("128.47"), source_quote=q_tot, page_number=2),
        meter_rental_eur=GroundedField(value=Decimal("0.75"), source_quote=q_al, page_number=2),
        bono_social_active=False,
    )
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="ELECTRICITY_INVOICE",
        line_of_business=None,
        reference_date=date(2025, 3, 10),
        expected_invoice=expected_invoice,
        injected_pii={
            "person_name": [person],
            "dni_nie": [dni],
            "cups": [cups],
            "iban": [iban],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


def _build_06_electricity_invoice_no_qr_bono_social(output_dir: Path) -> GoldenCaseSpec:
    case_id = "06_electricity_invoice_no_qr_bono_social"
    pdf_name = f"{case_id}.pdf"
    person = "Andrés Castillo Prieto"
    nie = _make_nie("Z", "1948273")
    cups = _make_cups("0031400000098765", "1P")
    iban = _make_spanish_iban("21000813610200394812")
    phone = "699 451 208"
    email = "andres.castillo@ejemplo.es"
    address = "Avenida de la Constitución 24, 2º C, 41004 Sevilla"

    q_cp = "Código postal de suministro: 41004"
    q_s = "Fecha de inicio del periodo: 2024-12-16"
    q_e = "Fecha de fin del periodo: 2025-01-15"
    q_p1 = "Potencia contratada P1: 3,45 kW"
    q_p2 = "Potencia contratada P2: 3,45 kW"
    q_c1 = "Consumo activo P1: 94,25 kWh"
    q_c2 = "Consumo activo P2: 110,80 kWh"
    q_c3 = "Consumo activo P3: 185,50 kWh"
    q_al = "Alquiler contador regulado (31 días): 0,82 €"
    q_tot = "Importe total a pagar: 74,38 €"

    pdf = _GoldenPdf("COMERCIALIZADORA REGULADA SUR · FACTURA FAC-BS-2025-006")
    pdf.add_page()
    _write_heading(pdf, "1. TITULAR CON BONO SOCIAL Y DATOS DE SUMINISTRO (SIN QR)")
    _write_lines(
        pdf,
        [
            f"Titular beneficiario: {person}",
            f"NIE del titular: {nie}",
            f"Domicilio de suministro: {address}",
            f"Teléfono de contacto: {phone}",
            f"Email de factura electrónica: {email}",
            f"Identificador CUPS: {cups}",
            f"Cuenta IBAN domiciliada: {iban}",
        ],
    )
    _write_heading(pdf, "2. DATOS DE CONTRATO Y PERIODO CON CAMBIO DE TRAMO FISCAL")
    _write_lines(
        pdf,
        [
            q_cp,
            "Número de factura en España: FAC-BS-2025-006",
            "Tarifa regulada: PVPC 2.0TD con bono social vulnerable",
            q_s,
            q_e,
            q_p1,
            q_p2,
        ],
    )

    pdf.add_page()
    _write_heading(pdf, "3. DESGLOSE BIFÁSICO IVA 10% -> IVA 21% Y CONSUMOS")
    _write_lines(
        pdf,
        [
            "Subtramo 1 (16/12/2024 a 31/12/2024): IVA reducido 10% sobre base imponible.",
            "Subtramo 2 (01/01/2025 a 15/01/2025): IVA general 21% tras fin de prórroga fiscal.",
            "Descuento bono social activo aplicado: consumidor vulnerable (25,00%).",
            q_c1,
            q_c2,
            q_c3,
            q_al,
            q_tot,
        ],
    )
    pdf.output(str(output_dir / pdf_name))

    expected_invoice = InvoicePdfExtracted(
        tariff_code="2.0TD",
        postal_code=GroundedField(value="41004", source_quote=q_cp, page_number=1),
        start_date=GroundedField(value=date(2024, 12, 16), source_quote=q_s, page_number=1),
        end_date=GroundedField(value=date(2025, 1, 15), source_quote=q_e, page_number=1),
        contracted_power_p1_kw=GroundedField(
            value=Decimal("3.45"), source_quote=q_p1, page_number=1
        ),
        contracted_power_p2_kw=GroundedField(
            value=Decimal("3.45"), source_quote=q_p2, page_number=1
        ),
        consumption_p1_kwh=GroundedField(value=Decimal("94.25"), source_quote=q_c1, page_number=2),
        consumption_p2_kwh=GroundedField(value=Decimal("110.80"), source_quote=q_c2, page_number=2),
        consumption_p3_kwh=GroundedField(value=Decimal("185.50"), source_quote=q_c3, page_number=2),
        billed_total_eur=GroundedField(value=Decimal("74.38"), source_quote=q_tot, page_number=2),
        meter_rental_eur=GroundedField(value=Decimal("0.82"), source_quote=q_al, page_number=2),
        bono_social_active=True,
    )
    return GoldenCaseSpec(
        case_id=case_id,
        pdf_filename=pdf_name,
        document_type="ELECTRICITY_INVOICE",
        line_of_business=None,
        reference_date=date(2025, 1, 25),
        expected_invoice=expected_invoice,
        injected_pii={
            "person_name": [person],
            "dni_nie": [nie],
            "cups": [cups],
            "iban": [iban],
            "phone": [phone],
            "email": [email],
            "address": [address],
        },
    )


_CASE_BUILDERS: tuple[_CaseBuilder, ...] = (
    _CaseBuilder("01_auto_standard", _build_01_auto_standard),
    _CaseBuilder("02_auto_hidden_trap", _build_02_auto_hidden_trap),
    _CaseBuilder("03_home_leap_year", _build_03_home_leap_year),
    _CaseBuilder("04_health_copay", _build_04_health_copay),
    _CaseBuilder("05_electricity_invoice_no_qr_20td", _build_05_electricity_invoice_no_qr_20td),
    _CaseBuilder(
        "06_electricity_invoice_no_qr_bono_social",
        _build_06_electricity_invoice_no_qr_bono_social,
    ),
)


def _verify_generated_case(spec: GoldenCaseSpec, output_dir: Path) -> None:
    """Verifica con pypdfium2 que el PDF generado extrae texto limpio y cumple grounding."""
    pdf_path = output_dir / spec.pdf_filename
    pages = extract_pdf_pages(pdf_path)
    assert len(pages) >= 2, f"{spec.pdf_filename} debe tener al menos 2 páginas"

    full_text = "\n".join(pages.values())
    assert "\ufffd" not in full_text, f"Corrupción UTF-8 detectada en {spec.pdf_filename}"
    for expected_char in ("€", "á", "é", "í", "ó", "ú", "ñ"):
        assert expected_char in full_text or expected_char.upper() in full_text, (
            f"Falta carácter {expected_char!r} en {spec.pdf_filename}"
        )

    for category, values in spec.injected_pii.items():
        for raw_val in values:
            assert raw_val in full_text, (
                f"Falta PII sembrada ({category}) en texto extraído de {spec.pdf_filename}"
            )

    ner = cast(
        LocalNerRedactor,
        _KnownPiiNerRedactor(
            persons=spec.injected_pii.get("person_name", []),
            addresses=spec.injected_pii.get("address", []),
        ),
    )
    redacted_pages, _ = redact_pages_two_layer(
        pages,
        allow_external_llm=True,
        ner_redactor=ner,
    )
    redacted_full = "\n".join(redacted_pages.values())
    assert_no_pii(redacted_full, context=f"golden redacted {spec.case_id}")
    for values in spec.injected_pii.values():
        for raw_val in values:
            assert raw_val not in redacted_full, (
                f"Fuga de PII tras redacción de 2 capas en {spec.case_id}"
            )

    for label, page_map in (("raw", pages), ("redacted", redacted_pages)):
        if spec.expected_policy is not None:
            report = verify_policy_grounding(spec.expected_policy, page_map)
        else:
            assert spec.expected_invoice is not None
            report = verify_invoice_pdf_grounding(spec.expected_invoice, page_map)
        assert report.all_verified, (
            f"Grounding ({label}) falló en {spec.case_id}: {report.failed_items}"
        )


def generate_all_golden_documents(output_dir: Path = DATASET_DIR) -> list[GoldenCaseSpec]:
    """Genera los 6 PDFs multipágina y sus expected.json verificando texto y grounding."""
    output_dir.mkdir(parents=True, exist_ok=True)
    specs: list[GoldenCaseSpec] = []

    for item in _CASE_BUILDERS:
        spec = item.builder(output_dir)
        expected_path = output_dir / f"{spec.case_id}.expected.json"
        expected_path.write_text(
            json.dumps(spec.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        _verify_generated_case(spec, output_dir)
        specs.append(spec)

    return specs


def main() -> None:
    """Punto de entrada CLI para regenerar el Golden Dataset determinista."""
    specs = generate_all_golden_documents()
    print(f"Generados y verificados {len(specs)} casos del Golden Dataset en {DATASET_DIR}:")
    for spec in specs:
        print(f"  - {spec.pdf_filename} + {spec.case_id}.expected.json ({spec.document_type})")


if __name__ == "__main__":
    main()
