"""Harness de benchmark local: `deterministic` vs `local-slm` vs `hybrid-shield`.

Evalúa sobre `test_unseen_layouts.jsonl` (y opcionalmente los PDFs de `evals/golden_dataset`):
- json_valid_rate
- field_exact_match (±0,01 € en importes/floats, exacto en enteros/bools/strings)
- hallucination_rate (inventar un campo ausente en lugar de dejarlo en missing_fields)
- pii_leak_rate (objetivo estricto: 0.00%, revisa salida JSON y payload hacia fallback)
- local_resolution_rate (% resuelto 100% en local sin tocar LLM externo)
- p50_ms / p95_ms
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from peseta_cli.ai.hybrid_extractor import (
    ExternalFallbackClient,
    HybridInvoiceExtractor,
    OllamaLocalSlmClient,
    VerticalKind,
    audit_local_extraction,
    extract_deterministic_local,
    validate_local_slm_url,
)
from peseta_core.privacy import PiiShield, assert_shield_clean, contains_pii, find_shield_residuals

ModeName = Literal["deterministic", "local-slm", "hybrid-shield"]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


def _strip_user_header(user_prompt: str) -> str:
    marker = ":\n\n"
    if marker in user_prompt:
        return user_prompt.split(marker, 1)[1]
    return user_prompt


def _parse_eu_float_bench(raw: str) -> float | None:
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "")
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


class OfflineMockFallbackClient:
    """Simulador offline de LLM externo que SOLO recibe texto redactado y missing_fields."""

    def __init__(self) -> None:
        self.calls: int = 0
        self.outgoing_leaks: int = 0

    @property
    def provider_name(self) -> str:
        return "offline-mock-fallback"

    def complete_missing_fields(
        self,
        *,
        redacted_text: str,
        vertical: VerticalKind,
        extracted_local: dict[str, Any],
        missing_fields: list[str],
    ) -> dict[str, Any]:
        self.calls += 1
        outgoing_bundle = json.dumps(
            {
                "vertical": vertical,
                "extracted_local": extracted_local,
                "missing_fields": missing_fields,
                "redacted_text": redacted_text,
            },
            ensure_ascii=False,
        )
        if contains_pii(outgoing_bundle) or find_shield_residuals(outgoing_bundle):
            self.outgoing_leaks += 1
        assert_shield_clean(redacted_text, context="benchmark mock fallback payload")

        filled: dict[str, Any] = {}
        first_line = redacted_text.splitlines()[0] if redacted_text.splitlines() else ""

        if vertical == "luz":
            if "kwh_p1" in missing_fields:
                m = re.search(r"\bP\s*1\s*=\s*([\d.,]+)\s*k\s*W\s*h", redacted_text, re.I)
                if m and (val := _parse_eu_float_bench(m.group(1))) is not None:
                    filled["kwh_p1"] = val
            if "kwh_p2" in missing_fields:
                m = re.search(r"\bP\s*2\s*=\s*([\d.,]+)\s*k\s*W\s*h", redacted_text, re.I)
                if m and (val := _parse_eu_float_bench(m.group(1))) is not None:
                    filled["kwh_p2"] = val
            if "kwh_p3" in missing_fields:
                m = re.search(r"\bP\s*3\s*=\s*([\d.,]+)\s*k\s*W\s*h", redacted_text, re.I)
                if m and (val := _parse_eu_float_bench(m.group(1))) is not None:
                    filled["kwh_p3"] = val
            if "potencia_p1_kw" in missing_fields:
                m = re.search(r"Potencia\s*P\s*1\s*=\s*([\d.,]+)\s*k\s*W", redacted_text, re.I)
                if m and (val := _parse_eu_float_bench(m.group(1))) is not None:
                    filled["potencia_p1_kw"] = val
            if "potencia_p2_kw" in missing_fields:
                m = re.search(r"Potencia\s*P\s*2\s*=\s*([\d.,]+)\s*k\s*W", redacted_text, re.I)
                if m and (val := _parse_eu_float_bench(m.group(1))) is not None:
                    filled["potencia_p2_kw"] = val
        elif vertical == "telco" and "operador" in missing_fields:
            m = re.search(r"FACTURA\s+(.+?)\s*·", first_line)
            if m:
                filled["operador"] = m.group(1).strip()
        elif vertical == "seguros" and "aseguradora" in missing_fields:
            m = re.search(r"RECIBO\s+P[OÓ]LIZA\s*·\s*(.+?)\s*·", first_line, re.I)
            if m:
                filled["aseguradora"] = m.group(1).strip()

        return filled


def _load_eval_rows(dataset_path: Path, evals_dir: Path | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if dataset_path.is_file():
        for line in dataset_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get("task") != "extract_invoice":
                continue
            raw_text = _strip_user_header(item["messages"][1]["content"])
            rows.append(
                {
                    "id": item["id"],
                    "vertical": item["vertical"],
                    "raw_text": raw_text,
                    "expected": item.get("expected_json") or {},
                }
            )
    if evals_dir is not None and evals_dir.is_dir():
        from peseta_cli.ai.pdf import extract_pdf_pages

        for pdf_file in sorted(evals_dir.glob("*.pdf")):
            exp_file = pdf_file.with_suffix(".expected.json")
            if not exp_file.is_file():
                continue
            try:
                pages = extract_pdf_pages(pdf_file)
            except Exception:
                continue
            vertical: VerticalKind = "luz" if "electricity" in pdf_file.name else "seguros"
            rows.append(
                {
                    "id": pdf_file.stem,
                    "vertical": vertical,
                    "raw_text": "\n\n".join(pages[p] for p in sorted(pages)),
                    "expected": json.loads(exp_file.read_text(encoding="utf-8")),
                }
            )
    return rows


def _score_prediction(
    *,
    pred: dict[str, Any],
    expected: dict[str, Any],
) -> tuple[int, int, int, int]:
    """Devuelve (field_hits, field_total, hallucinations, absent_total)."""
    field_hits = 0
    field_total = 0
    hallucinations = 0
    absent_total = 0
    expected_missing = set(expected.get("missing_fields") or ())

    for key, exp_val in expected.items():
        if key == "missing_fields":
            continue
        # Solo puntúa campos escalares comparables directamente
        if isinstance(exp_val, (dict, list)):
            continue
        field_total += 1
        pred_val = pred.get(key)
        if key in expected_missing or exp_val is None:
            absent_total += 1
            if pred_val is not None:
                hallucinations += 1
            else:
                field_hits += 1
        elif isinstance(exp_val, bool):
            if pred_val is exp_val:
                field_hits += 1
        elif isinstance(exp_val, (int, float)):
            if (
                isinstance(pred_val, (int, float))
                and not isinstance(pred_val, bool)
                and abs(float(pred_val) - float(exp_val)) <= 0.01
            ):
                field_hits += 1
        elif (
            isinstance(pred_val, str)
            and isinstance(exp_val, str)
            and pred_val.strip().lower() == exp_val.strip().lower()
        ):
            field_hits += 1

    return field_hits, field_total, hallucinations, absent_total


def run_mode(
    mode: ModeName,
    rows: list[dict[str, Any]],
    *,
    slm_url: str,
    slm_model: str,
    mock_fallback: bool,
) -> dict[str, Any]:
    latencies_ms: list[float] = []
    json_ok = 0
    pii_leaks = 0
    local_resolved = 0
    total_hits = 0
    total_fields = 0
    total_halluc = 0
    total_absent = 0

    local_slm: OllamaLocalSlmClient | None = None
    if mode == "local-slm":
        validated = validate_local_slm_url(slm_url)
        local_slm = OllamaLocalSlmClient(base_url=validated, model=slm_model)

    shield = PiiShield()

    for row in rows:
        vertical: VerticalKind = row["vertical"]
        raw_text: str = row["raw_text"]
        expected: dict[str, Any] = row["expected"]

        t0 = time.perf_counter()
        pred: dict[str, Any] | None = None
        resolved_locally = False
        outgoing_leak = False

        if mode == "deterministic":
            extracted, _ = extract_deterministic_local(raw_text, vertical)
            missing, issues, _ = audit_local_extraction(vertical, extracted)
            pred = {**extracted, "missing_fields": missing}
            resolved_locally = not missing and not issues
        elif mode == "local-slm":
            assert local_slm is not None
            try:
                raw_pred = local_slm.extract_invoice(raw_text, vertical)
                pred, _ = shield.sanitize_structured_dict(raw_pred)
                missing, issues, _ = audit_local_extraction(vertical, pred)
                resolved_locally = not missing and not issues
            except Exception:
                pred = None
        else:
            fallback: ExternalFallbackClient | None = None
            mock_fb = OfflineMockFallbackClient() if mock_fallback else None
            if mock_fb is not None:
                fallback = mock_fb
            extractor = HybridInvoiceExtractor(shield=shield, external_fallback=fallback)
            res = extractor.extract(
                raw_text,
                vertical=vertical,
                solo_local=not mock_fallback,
                solo_enmascarar=not mock_fallback,
                extraer_local=True,
                include_redacted_text=True,
            )
            pred = {**res.extracted_final, "missing_fields": res.missing_fields}
            resolved_locally = not res.llm_fallback_used
            if mock_fb is not None and mock_fb.outgoing_leaks > 0:
                outgoing_leak = True
            if res.redacted_text is not None and (
                contains_pii(res.redacted_text) or find_shield_residuals(res.redacted_text)
            ):
                outgoing_leak = True

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        if resolved_locally:
            local_resolved += 1

        if pred is None:
            if outgoing_leak:
                pii_leaks += 1
            continue

        serialized = json.dumps(pred, ensure_ascii=False)
        json_ok += 1
        if outgoing_leak or contains_pii(serialized) or find_shield_residuals(serialized):
            pii_leaks += 1

        h, f_tot, hal, abs_tot = _score_prediction(pred=pred, expected=expected)
        total_hits += h
        total_fields += f_tot
        total_halluc += hal
        total_absent += abs_tot

    n = len(rows)
    return {
        "mode": mode,
        "samples": n,
        "json_valid_rate": round(json_ok / n, 4) if n else 0.0,
        "field_exact_match": round(total_hits / total_fields, 4) if total_fields else 0.0,
        "hallucination_rate": round(total_halluc / total_absent, 4) if total_absent else 0.0,
        "pii_leak_rate": round(pii_leaks / n, 4) if n else 0.0,
        "local_resolution_rate": round(local_resolved / n, 4) if n else 0.0,
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
    }


def format_markdown_table(results: list[dict[str, Any]]) -> str:
    header = (
        "| Modo | Muestras | JSON válido | Exact match | Alucinación | "
        "Fuga PII | Resolución local | p50 ms | p95 ms |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    lines = [header]
    for r in results:
        lines.append(
            f"| `{r['mode']}` | {r['samples']} | "
            f"{r['json_valid_rate'] * 100:.1f}% | "
            f"{r['field_exact_match'] * 100:.1f}% | "
            f"{r['hallucination_rate'] * 100:.1f}% | "
            f"{r['pii_leak_rate'] * 100:.2f}% | "
            f"{r['local_resolution_rate'] * 100:.1f}% | "
            f"{r['p50_ms']:.2f} | {r['p95_ms']:.2f} |"
        )
    return "\n".join(lines)


def _parse_modes(raw: str) -> list[ModeName]:
    valid: dict[str, ModeName] = {
        "deterministic": "deterministic",
        "local-slm": "local-slm",
        "hybrid-shield": "hybrid-shield",
    }
    modes: list[ModeName] = []
    for tok in raw.split(","):
        key = tok.strip().lower()
        if not key:
            continue
        if key not in valid:
            raise ValueError(
                f"Modo inválido: {tok!r}. Usa: deterministic, local-slm, hybrid-shield."
            )
        modes.append(valid[key])
    if not modes:
        raise ValueError("Debes indicar al menos un modo en --modes.")
    return modes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark offline: deterministic vs local-slm vs hybrid-shield."
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("ml/data/test_unseen_layouts.jsonl"),
        help="Ruta a test_unseen_layouts.jsonl.",
    )
    parser.add_argument(
        "--evals-dir",
        type=Path,
        default=None,
        help="Directorio opcional de PDFs golden (ej. evals/golden_dataset).",
    )
    parser.add_argument(
        "--modes",
        default="deterministic,hybrid-shield",
        help="Lista separada por coma: deterministic,local-slm,hybrid-shield.",
    )
    parser.add_argument(
        "--slm-url",
        default="http://127.0.0.1:11434",
        help="URL loopback del SLM local (validada anti-SSRF).",
    )
    parser.add_argument(
        "--slm-model",
        default="peseta-extract",
        help="Nombre del modelo local en Ollama.",
    )
    parser.add_argument(
        "--mock-fallback",
        action="store_true",
        help="Simula un fallback externo offline estrictamente sobre texto redactado.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Imprime salida JSON en stdout en vez de tabla Markdown.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Guarda resultados JSON en archivo.",
    )
    args = parser.parse_args(argv)

    modes = _parse_modes(args.modes)
    rows = _load_eval_rows(args.dataset, args.evals_dir)
    if not rows:
        raise SystemExit(f"No se encontraron casos de evaluación en {args.dataset}.")

    results = [
        run_mode(
            mode,
            rows,
            slm_url=args.slm_url,
            slm_model=args.slm_model,
            mock_fallback=args.mock_fallback,
        )
        for mode in modes
    ]

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(results, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if args.emit_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(format_markdown_table(results))


if __name__ == "__main__":
    main()
