"""Extracción de texto PDF página a página usando pypdfium2 (extra peseta[ai])."""

from pathlib import Path
from typing import Any

from peseta_cli.ai.errors import AiExtraMissingError, AiPipelineError

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 200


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
    file_size = pdf_path.stat().st_size
    if file_size == 0:
        raise AiPipelineError(f"El PDF '{pdf_path.name}' está vacío.")
    if file_size > MAX_PDF_BYTES:
        max_mib = MAX_PDF_BYTES // (1024 * 1024)
        raise AiPipelineError(f"El PDF '{pdf_path.name}' supera el límite seguro de {max_mib} MiB.")

    pdfium = _import_pypdfium2()
    pages: dict[int, str] = {}
    try:
        doc = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:
        raise AiPipelineError(f"No se pudo abrir el PDF '{pdf_path.name}': {exc}") from exc
    try:
        total_pages = len(doc)
        if total_pages == 0:
            raise AiPipelineError(f"El PDF '{pdf_path.name}' no contiene páginas.")
        if total_pages > MAX_PDF_PAGES:
            raise AiPipelineError(
                f"El PDF '{pdf_path.name}' supera el límite seguro de {MAX_PDF_PAGES} páginas."
            )
        for zero_idx in range(total_pages):
            page = doc[zero_idx]
            textpage = page.get_textpage()
            try:
                text = str(textpage.get_text_bounded() or "")
            finally:
                textpage.close()
                page.close()
            pages[zero_idx + 1] = text
    except AiPipelineError:
        raise
    except Exception as exc:
        raise AiPipelineError(f"Error leyendo páginas de '{pdf_path.name}': {exc}") from exc
    finally:
        doc.close()

    if not any(content.strip() for content in pages.values()):
        raise AiPipelineError(
            f"El PDF '{pdf_path.name}' no contiene capa de texto extraíble "
            "(puede ser un documento escaneado sin OCR)."
        )
    return pages
