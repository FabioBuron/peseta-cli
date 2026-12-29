"""Redacción visual fail-closed para imágenes y PDFs escaneados (imports 100% lazy)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from peseta_core.privacy.shield import (
    PiiRedactionFailedError,
    assert_shield_clean,
    find_shield_spans,
)

DEFAULT_MARGIN_PX = 4
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
_CNMC_HOST = "comparador.cnmc.gob.es"


class OcrWordBox(BaseModel):
    """Caja de palabra devuelta por OCR local."""

    text: str
    left: int
    top: int
    width: int
    height: int
    confidence: float = 100.0
    line_id: int = 0


class DetectedCodeBox(BaseModel):
    """Caja de código QR o código de barras detectado localmente."""

    left: int
    top: int
    width: int
    height: int
    payload: str = ""
    code_type: str = "QR"


class VisualRegion(BaseModel):
    """Región rectangular opaca que debe taparse en negro."""

    left: int
    top: int
    right: int
    bottom: int
    reason: str


class VisualShieldResult(BaseModel):
    """Resumen de redacción visual (sin PII ni rutas originales persistidas)."""

    sanitized_path: Path | None = None
    regions_masked: int = 0
    masked_reasons: list[str] = Field(default_factory=list)
    pages_processed: int = 1
    verified_clean: bool = False


class LocalOcrBackend(Protocol):
    """Contrato para motores OCR locales (Tesseract o mock determinista)."""

    def is_available(self) -> bool: ...

    def unavailable_reason(self) -> str: ...

    def extract_word_boxes(self, image_path: Path) -> list[OcrWordBox]: ...


class LocalCodeDetector(Protocol):
    """Contrato opcional para detección local de QR y códigos de barras."""

    def is_available(self) -> bool: ...

    def detect_codes(self, image_path: Path) -> list[DetectedCodeBox]: ...


class ImageBoxDrawer(Protocol):
    """Contrato para dibujar cajas negras opacas sobre una copia temporal saneada."""

    def is_available(self) -> bool: ...

    def unavailable_reason(self) -> str: ...

    def draw_black_boxes(
        self,
        source_path: Path,
        boxes: list[tuple[int, int, int, int]],
        output_path: Path,
    ) -> None: ...


def is_cnmc_qr_payload(payload: str) -> bool:
    """Devuelve True solo si el QR corresponde exactamente al comparador oficial CNMC."""
    cleaned = payload.strip()
    if not cleaned:
        return False
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower()
    return parsed.scheme in {"http", "https"} and host == _CNMC_HOST


class PytesseractOcrBackend:
    """OCR local basado en pytesseract + Pillow, cargado estrictamente bajo demanda."""

    def __init__(self, lang: str = "spa") -> None:
        self._lang = lang
        self._probed = False
        self._error: str | None = None

    def _probe(self) -> None:
        if self._probed:
            return
        self._probed = True
        try:
            import PIL.Image  # type: ignore[import-not-found]  # noqa: F401
            import pytesseract  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            self._error = (
                "Faltan paquetes locales 'pillow' y/o 'pytesseract'. "
                "Instala: pip install pillow pytesseract && "
                "apt install tesseract-ocr tesseract-ocr-spa"
            )

    def is_available(self) -> bool:
        self._probe()
        return self._error is None

    def unavailable_reason(self) -> str:
        self._probe()
        return self._error or "OCR local no disponible."

    def extract_word_boxes(self, image_path: Path) -> list[OcrWordBox]:
        if not self.is_available():
            raise PiiRedactionFailedError(self.unavailable_reason())
        import pytesseract
        from PIL import Image

        with Image.open(image_path) as img:
            data = pytesseract.image_to_data(
                img, lang=self._lang, output_type=pytesseract.Output.DICT
            )
        boxes: list[OcrWordBox] = []
        total = len(data.get("text", ()))
        for idx in range(total):
            word = str(data["text"][idx] or "").strip()
            if not word:
                continue
            conf_raw = data.get("conf", [100])[idx]
            try:
                conf = float(conf_raw)
            except (TypeError, ValueError):
                conf = 0.0
            line_key = (
                int(data.get("block_num", [0])[idx]) * 10000
                + int(data.get("par_num", [0])[idx]) * 100
                + int(data.get("line_num", [0])[idx])
            )
            boxes.append(
                OcrWordBox(
                    text=word,
                    left=int(data["left"][idx]),
                    top=int(data["top"][idx]),
                    width=int(data["width"][idx]),
                    height=int(data["height"][idx]),
                    confidence=conf,
                    line_id=line_key,
                )
            )
        return boxes


class PillowBoxDrawer:
    """Dibuja rectángulos negros opacos (0, 0, 0) y elimina metadatos EXIF."""

    def __init__(self) -> None:
        self._probed = False
        self._error: str | None = None

    def _probe(self) -> None:
        if self._probed:
            return
        self._probed = True
        try:
            import PIL.Image
            import PIL.ImageDraw  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            self._error = (
                "Falta el paquete local 'pillow' para dibujar cajas negras sobre imágenes. "
                "Instala: pip install pillow"
            )

    def is_available(self) -> bool:
        self._probe()
        return self._error is None

    def unavailable_reason(self) -> str:
        self._probe()
        return self._error or "Motor gráfico local no disponible."

    def draw_black_boxes(
        self,
        source_path: Path,
        boxes: list[tuple[int, int, int, int]],
        output_path: Path,
    ) -> None:
        if not self.is_available():
            raise PiiRedactionFailedError(self.unavailable_reason())
        from PIL import Image, ImageDraw

        with Image.open(source_path) as raw_img:
            rgb_img = raw_img.convert("RGB")
            width, height = rgb_img.size
            clean_img = Image.new("RGB", (width, height))
            clean_img.paste(rgb_img)
            draw = ImageDraw.Draw(clean_img)
            for left, top, right, bottom in boxes:
                clamped_l = max(0, min(left, width))
                clamped_t = max(0, min(top, height))
                clamped_r = max(0, min(right, width))
                clamped_b = max(0, min(bottom, height))
                if clamped_r > clamped_l and clamped_b > clamped_t:
                    draw.rectangle((clamped_l, clamped_t, clamped_r, clamped_b), fill=(0, 0, 0))
            clean_img.save(output_path, format="PNG")
        os.chmod(output_path, 0o600)


def _group_boxes_by_line(word_boxes: list[OcrWordBox]) -> list[list[OcrWordBox]]:
    if not word_boxes:
        return []
    distinct_line_ids = {b.line_id for b in word_boxes}
    if len(distinct_line_ids) > 1 or any(b.line_id != 0 for b in word_boxes):
        groups: dict[int, list[OcrWordBox]] = {}
        for box in word_boxes:
            groups.setdefault(box.line_id, []).append(box)
        return [sorted(items, key=lambda b: b.left) for _, items in sorted(groups.items())]

    sorted_boxes = sorted(word_boxes, key=lambda b: (b.top, b.left))
    lines: list[list[OcrWordBox]] = []
    for box in sorted_boxes:
        cy = box.top + box.height / 2.0
        placed = False
        for line in lines:
            ref = line[0]
            ref_cy = ref.top + ref.height / 2.0
            tol = max(8.0, min(ref.height, box.height) * 0.6)
            if abs(cy - ref_cy) <= tol:
                line.append(box)
                placed = True
                break
        if not placed:
            lines.append([box])
    for line in lines:
        line.sort(key=lambda b: b.left)
    return lines


def _union_box(boxes: list[OcrWordBox], *, margin_px: int, reason: str) -> VisualRegion:
    left = max(0, min(b.left for b in boxes) - margin_px)
    top = max(0, min(b.top for b in boxes) - margin_px)
    right = max(b.left + b.width for b in boxes) + margin_px
    bottom = max(b.top + b.height for b in boxes) + margin_px
    return VisualRegion(left=left, top=top, right=right, bottom=bottom, reason=reason)


def detect_pii_visual_regions(
    word_boxes: list[OcrWordBox],
    *,
    margin_px: int = DEFAULT_MARGIN_PX,
    code_boxes: list[DetectedCodeBox] | None = None,
) -> list[VisualRegion]:
    """Calcula cajas rectangulares expandidas (+margin_px) sobre PII y códigos no-CNMC."""
    regions: list[VisualRegion] = []
    safe_margin = max(0, margin_px)

    for line in _group_boxes_by_line(word_boxes):
        offsets: list[tuple[int, int, OcrWordBox]] = []
        parts: list[str] = []
        cursor = 0
        for idx, box in enumerate(line):
            if idx > 0:
                parts.append(" ")
                cursor += 1
            start = cursor
            parts.append(box.text)
            cursor += len(box.text)
            offsets.append((start, cursor, box))
        line_text = "".join(parts)

        for span in find_shield_spans(line_text):
            hit_boxes = [
                box for w_start, w_end, box in offsets if w_start < span.end and w_end > span.start
            ]
            if hit_boxes:
                regions.append(_union_box(hit_boxes, margin_px=safe_margin, reason=span.reason))

    for code in code_boxes or ():
        if not is_cnmc_qr_payload(code.payload):
            regions.append(
                VisualRegion(
                    left=max(0, code.left - safe_margin),
                    top=max(0, code.top - safe_margin),
                    right=code.left + code.width + safe_margin,
                    bottom=code.top + code.height + safe_margin,
                    reason=f"PRIVATE_{code.code_type.upper()}",
                )
            )
    return regions


def _make_secure_temp_png() -> Path:
    fd, raw_path = tempfile.mkstemp(prefix="peseta_redacted_", suffix=".png")
    os.close(fd)
    path = Path(raw_path)
    os.chmod(path, 0o600)
    return path


def _safe_unlink(path: Path | None) -> None:
    if path is None:
        return
    with suppress(OSError):
        path.unlink(missing_ok=True)


def is_image_path(path: Path) -> bool:
    """Indica si el archivo corresponde a un formato de imagen soportado."""
    return path.suffix.lower() in _IMAGE_SUFFIXES


def _require_visual_engines(
    ocr_backend: LocalOcrBackend,
    box_drawer: ImageBoxDrawer,
) -> None:
    if not ocr_backend.is_available():
        raise PiiRedactionFailedError(
            "Bloqueo fail-closed: no se puede enviar ni procesar una imagen/PDF escaneado "
            f"sin OCR local operativo. {ocr_backend.unavailable_reason()}"
        )
    if not box_drawer.is_available():
        raise PiiRedactionFailedError(
            "Bloqueo fail-closed: no se puede aplicar redacción visual opaca "
            f"sin motor gráfico local. {box_drawer.unavailable_reason()}"
        )


def redact_image_fail_closed(
    source_path: Path,
    *,
    ocr_backend: LocalOcrBackend | None = None,
    box_drawer: ImageBoxDrawer | None = None,
    code_detector: LocalCodeDetector | None = None,
    margin_px: int = DEFAULT_MARGIN_PX,
    verify_after_redact: bool = True,
) -> VisualShieldResult:
    """Genera una copia temporal PNG con cajas negras opacas sobre PII y la verifica."""
    if not source_path.is_file():
        raise PiiRedactionFailedError(f"Archivo de imagen no encontrado: {source_path.name}")

    ocr = ocr_backend or PytesseractOcrBackend()
    drawer = box_drawer or PillowBoxDrawer()
    _require_visual_engines(ocr, drawer)

    word_boxes = ocr.extract_word_boxes(source_path)
    code_boxes = (
        code_detector.detect_codes(source_path)
        if code_detector is not None and code_detector.is_available()
        else None
    )
    regions = detect_pii_visual_regions(word_boxes, margin_px=margin_px, code_boxes=code_boxes)
    raw_boxes = [(r.left, r.top, r.right, r.bottom) for r in regions]
    reasons = list(dict.fromkeys(r.reason for r in regions))

    output_path = _make_secure_temp_png()
    try:
        drawer.draw_black_boxes(source_path, raw_boxes, output_path)
        if verify_after_redact:
            after_boxes = ocr.extract_word_boxes(output_path)
            after_lines = [
                " ".join(box.text for box in line) for line in _group_boxes_by_line(after_boxes)
            ]
            assert_shield_clean("\n".join(after_lines), context="imagen redactada (re-OCR)")
    except Exception:
        _safe_unlink(output_path)
        raise

    return VisualShieldResult(
        sanitized_path=output_path,
        regions_masked=len(regions),
        masked_reasons=reasons,
        pages_processed=1,
        verified_clean=verify_after_redact,
    )


@contextmanager
def sanitized_image_context(
    source_path: Path,
    *,
    ocr_backend: LocalOcrBackend | None = None,
    box_drawer: ImageBoxDrawer | None = None,
    code_detector: LocalCodeDetector | None = None,
    margin_px: int = DEFAULT_MARGIN_PX,
    verify_after_redact: bool = True,
) -> Iterator[VisualShieldResult]:
    """Context manager que garantiza el borrado de la copia temporal saneada al salir."""
    result = redact_image_fail_closed(
        source_path,
        ocr_backend=ocr_backend,
        box_drawer=box_drawer,
        code_detector=code_detector,
        margin_px=margin_px,
        verify_after_redact=verify_after_redact,
    )
    try:
        yield result
    finally:
        _safe_unlink(result.sanitized_path)


def render_pdf_pages_to_temp_pngs(pdf_path: Path, *, max_pages: int = 20) -> list[Path]:
    """Renderiza páginas de PDF escaneado a PNG temporales (pypdfium2 o PyMuPDF lazy)."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        pdfium = None

    if pdfium is not None:
        temp_paths: list[Path] = []
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            total = min(len(doc), max_pages)
            for idx in range(total):
                page = doc[idx]
                bitmap = page.render(scale=2.0)
                pil_img = bitmap.to_pil()
                out_path = _make_secure_temp_png()
                pil_img.save(out_path, format="PNG")
                temp_paths.append(out_path)
                page.close()
        except Exception as exc:
            for p in temp_paths:
                _safe_unlink(p)
            raise PiiRedactionFailedError(
                f"No se pudo renderizar el PDF escaneado '{pdf_path.name}': {exc}"
            ) from exc
        finally:
            doc.close()
        return temp_paths

    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError as exc:
        raise PiiRedactionFailedError(
            "Bloqueo fail-closed: falta motor local para renderizar PDF escaneado "
            "(instala 'pypdfium2' o 'pymupdf')."
        ) from exc

    temp_paths = []
    doc = fitz.open(str(pdf_path))
    try:
        total = min(len(doc), max_pages)
        for idx in range(total):
            pix = doc[idx].get_pixmap(dpi=150)
            out_path = _make_secure_temp_png()
            pix.save(str(out_path))
            temp_paths.append(out_path)
    except Exception as exc:
        for p in temp_paths:
            _safe_unlink(p)
        raise PiiRedactionFailedError(
            f"No se pudo renderizar el PDF escaneado '{pdf_path.name}': {exc}"
        ) from exc
    finally:
        doc.close()
    return temp_paths


__all__ = [
    "DEFAULT_MARGIN_PX",
    "DetectedCodeBox",
    "ImageBoxDrawer",
    "LocalCodeDetector",
    "LocalOcrBackend",
    "OcrWordBox",
    "PillowBoxDrawer",
    "PytesseractOcrBackend",
    "VisualRegion",
    "VisualShieldResult",
    "detect_pii_visual_regions",
    "is_cnmc_qr_payload",
    "is_image_path",
    "redact_image_fail_closed",
    "render_pdf_pages_to_temp_pngs",
    "sanitized_image_context",
]
