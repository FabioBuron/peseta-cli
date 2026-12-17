"""Extracción de texto PDF página a página usando pypdfium2 (extra peseta[ai])."""

from pathlib import Path
from typing import Any

from peseta_cli.ai.errors import AiExtraMissingError, AiPipelineError


def _import_pypdfium2() -> Any:
    """Importa pypdfium2 bajo demanda sin acoplar la instalación base peseta."""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise AiExtraMissingError("No se encontró el paquete 'pypdfium2'.") from exc
    return pdfium


def extract_pdf_pages(pdf_path: Path) -> dict[int, str]:
    """Extrae texto por página (1..N) de un PDF mediante pypdfium2."""
    if not pdf_path.is_file():
        raise AiPipelineError(f"No se encontró el archivo PDF: {pdf_path}")

    pdfium = _import_pypdfium2()
    pages: dict[int, str] = {}
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(doc)
        if total_pages == 0:
            raise AiPipelineError(f"El PDF '{pdf_path.name}' no contiene páginas.")
        for zero_idx in range(total_pages):
            page = doc[zero_idx]
            textpage = page.get_textpage()
            try:
                text = str(textpage.get_text_bounded() or "")
            finally:
                textpage.close()
                page.close()
            pages[zero_idx + 1] = text
    finally:
        doc.close()

    if not any(content.strip() for content in pages.values()):
        raise AiPipelineError(
            f"El PDF '{pdf_path.name}' no contiene capa de texto extraíble "
            "(puede ser un documento escaneado sin OCR)."
        )
    return pages
