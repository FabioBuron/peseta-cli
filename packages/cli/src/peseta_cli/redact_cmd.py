"""Implementación lazy del comando CLI `peseta redactar` (alias `peseta privacizar`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def run_redact_file(
    archivo: Path,
    *,
    tipo: str = "auto",
    extraer_local: bool = True,
    solo_local: bool = True,
    salida: Path | None = None,
) -> dict[str, Any]:
    """Ejecuta extracción local opcional + Escudo PII fail-closed sobre archivo o imagen."""
    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.ai.hybrid_extractor import (
        HybridInvoiceExtractor,
        OllamaLocalSlmClient,
        VerticalKind,
        detect_invoice_vertical,
    )
    from peseta_cli.ai.image_shield import is_image_path, sanitized_image_context
    from peseta_core.privacy.shield import PiiRedactionFailedError

    if not archivo.is_file():
        raise FileNotFoundError(f"No se encontró el archivo: {archivo}")

    valid_tipos = {"auto", "luz", "gas", "telco", "seguros"}
    tipo_norm = tipo.strip().lower()
    if tipo_norm not in valid_tipos:
        raise ValueError(f"Tipo inválido {tipo!r}. Usa: auto, luz, gas, telco o seguros.")

    suffix = archivo.suffix.lower()
    raw_text = ""
    source_kind = "text"

    if is_image_path(archivo):
        source_kind = "image"
        # Fail-closed: si no hay OCR/Pillow local, lanza PiiRedactionFailedError
        with sanitized_image_context(archivo) as vis_res:
            if salida is not None and vis_res.sanitized_path is not None:
                salida.parent.mkdir(parents=True, exist_ok=True)
                salida.write_bytes(vis_res.sanitized_path.read_bytes())
                os.chmod(salida, 0o600)
            payload = {
                "source_kind": source_kind,
                "status": "visual_redacted",
                "regions_masked": vis_res.regions_masked,
                "masked_reasons": vis_res.masked_reasons,
                "pages_processed": vis_res.pages_processed,
                "pii_verified_clean": vis_res.verified_clean,
                "output_file": str(salida) if salida is not None else None,
            }
            return payload
    elif suffix == ".pdf":
        source_kind = "pdf"
        from peseta_cli.ai.pdf import extract_pdf_pages

        try:
            pages = extract_pdf_pages(archivo)
        except AiPipelineError as exc:
            raise PiiRedactionFailedError(
                "Bloqueo fail-closed: el PDF no contiene capa de texto extraíble o falta "
                f"pypdfium2/OCR local para redactar páginas escaneadas. Detalle: {exc}"
            ) from exc
        raw_text = "\n\n".join(pages[p] for p in sorted(pages))
    else:
        raw_text = archivo.read_text(encoding="utf-8")

    vertical: VerticalKind
    if tipo_norm == "auto":
        vertical = detect_invoice_vertical(raw_text)
    elif tipo_norm == "gas":
        vertical = "gas"
    elif tipo_norm == "telco":
        vertical = "telco"
    elif tipo_norm == "seguros":
        vertical = "seguros"
    else:
        vertical = "luz"

    local_slm: OllamaLocalSlmClient | None = None
    if os.environ.get("PESETA_LOCAL_SLM_URL") or os.environ.get("PESETA_LOCAL_SLM_MODEL"):
        local_slm = OllamaLocalSlmClient()

    semantic_maskers: list[Any] = []
    from peseta_cli.ai.onnx_pii_masker import OnnxPiiMasker, resolve_onnx_pii_model_dir

    if resolve_onnx_pii_model_dir() is not None:
        onnx_masker = OnnxPiiMasker()
        if onnx_masker.is_available():
            semantic_maskers.append(onnx_masker)

    extractor = HybridInvoiceExtractor(
        local_slm=local_slm,
        semantic_maskers=semantic_maskers or None,
    )
    result = extractor.extract(
        raw_text,
        vertical=vertical,
        solo_local=solo_local,
        solo_enmascarar=True,
        extraer_local=extraer_local,
        include_redacted_text=True,
    )

    if salida is not None:
        salida.parent.mkdir(parents=True, exist_ok=True)
        out_text = result.redacted_text or ""
        salida.write_text(out_text, encoding="utf-8")
        os.chmod(salida, 0o600)

    payload = {
        "source_kind": source_kind,
        "vertical": result.vertical,
        "status": result.status,
        "extractor_stage": result.extractor_stage,
        "llm_fallback_used": result.llm_fallback_used,
        "extracted_local": result.extracted_local,
        "missing_fields": result.missing_fields,
        "coherence_issues": result.coherence_issues,
        "confidence": result.confidence,
        "redacted_text": result.redacted_text,
        "pii_masked_count": result.pii_masked_count,
        "pii_verified_clean": result.pii_verified_clean,
        "preserved_postal_codes": result.preserved_postal_codes,
        "layers_applied": result.layers_applied,
        "warnings": result.warnings,
        "output_file": str(salida) if salida is not None else None,
    }
    return payload
