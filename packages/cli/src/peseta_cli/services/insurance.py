"""Orquestación de auditoría de pólizas de seguros para CLI, TUI y MCP."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from peseta_core.data import load_demo_profile
from peseta_core.insurance import (
    CancellationDocumentType,
    CancellationLetterInput,
    CancellationLetterResult,
    CoverageItem,
    DeliveryChannel,
    ExclusionClause,
    GroundedField,
    InsuranceAuditResult,
    InsuranceDeductibleAnalysisResult,
    InsuranceError,
    InsurancePolicyExtracted,
    InsuranceRenewalComparisonResult,
    PolicyGeneralConditions,
    PolicyLineOfBusiness,
    PolicyParticularConditions,
    analyze_insurance_deductible,
    compare_insurance_policies,
    compare_insurance_renewals,
    generate_cancellation_letter,
    normalize_line_of_business,
    verify_policy_grounding,
)
from peseta_core.privacy import assert_no_pii

if TYPE_CHECKING:
    from peseta_cli.ai.privacy import LocalNerRedactor
    from peseta_cli.ai.providers import StructuredLlmClient
    from peseta_cli.storage.db import LocalDatabase


class InsuranceAuditBundle(BaseModel):
    """Paquete completo de auditoría de seguros con etiqueta para CLI y TUI."""

    result: InsuranceAuditResult
    scenario_label: str


def _run_demo_insurance_audit() -> InsuranceAuditBundle:
    """Ejecuta la auditoría de seguros 100% offline sobre demo.json."""
    demo = load_demo_profile()
    scenario = demo.insurance_demo
    if scenario is None:
        raise InsuranceError("demo.json no contiene el bloque insurance_demo.")

    current_report = verify_policy_grounding(scenario.current_policy, scenario.current_pages)
    quote_reports = [
        verify_policy_grounding(quote, pages)
        for quote, pages in zip(scenario.quotes, scenario.quote_pages, strict=True)
    ]
    all_verified = current_report.all_verified and all(rep.all_verified for rep in quote_reports)
    if not all_verified:
        raise InsuranceError("El escenario insurance_demo no supera la verificación de grounding.")

    assumptions = [
        f"Modo --demo 100% offline sobre escenario '{scenario.scenario_name}'.",
        f"Fecha de referencia demo: {scenario.reference_date.isoformat()} (ventana urgente).",
        "Preaviso legal calculado por meses naturales (art. 22 Ley 50/1980).",
        "Primas, franquicias, capitales y exclusiones con cita literal por página.",
    ]
    result = compare_insurance_policies(
        scenario.current_policy,
        scenario.quotes,
        reference_date=scenario.reference_date,
        source="demo.json",
        degraded_mode=False,
        data_freshness=datetime(
            scenario.reference_date.year,
            scenario.reference_date.month,
            scenario.reference_date.day,
            tzinfo=UTC,
        ),
        grounding_verified=all_verified,
        assumptions=assumptions,
    )
    assert_no_pii(result.model_dump_json(), context="insurance --demo output")
    return InsuranceAuditBundle(result=result, scenario_label=scenario.scenario_name)


def run_insurance_audit(
    *,
    demo: bool = False,
    current_pdf: Path | None = None,
    quote_pdfs: Sequence[Path] | None = None,
    line_of_business: str = "AUTO",
    provider: str | None = None,
    model: str | None = None,
    reference_date: date | None = None,
    db: LocalDatabase | None = None,
    llm_client: StructuredLlmClient | None = None,
    ner_redactor: LocalNerRedactor | None = None,
) -> InsuranceAuditBundle:
    """Audita póliza actual vs 1-3 presupuestos PDF con privacidad 2 capas y grounding."""
    if demo:
        return _run_demo_insurance_audit()

    if current_pdf is None:
        raise InsuranceError(
            "Debes indicar --demo o --current <poliza.pdf> junto con 1-3 --quote <presupuesto.pdf>."
        )
    quotes_list = list(quote_pdfs or ())
    if not quotes_list:
        raise InsuranceError("Debes indicar al menos 1 presupuesto mediante --quote <pdf>.")
    if len(quotes_list) > 3:
        raise InsuranceError("Se admiten como máximo 3 presupuestos (--quote) por auditoría.")

    from peseta_cli.ai.extractors import extract_policy_from_pdf
    from peseta_cli.ai.providers import resolve_llm_client
    from peseta_cli.storage.db import LocalDatabase

    normalized_line: PolicyLineOfBusiness = normalize_line_of_business(line_of_business)
    active_llm: StructuredLlmClient = llm_client or resolve_llm_client(
        provider=provider,
        model=model,
    )

    warnings: list[str] = []
    current_policy, _, curr_warnings = extract_policy_from_pdf(
        current_pdf,
        line_of_business=normalized_line,
        llm_client=active_llm,
        ner_redactor=ner_redactor,
    )
    warnings.extend(curr_warnings)

    extracted_quotes: list[InsurancePolicyExtracted] = []
    for quote_path in quotes_list:
        quote_policy, _, quote_warnings = extract_policy_from_pdf(
            quote_path,
            line_of_business=normalized_line,
            llm_client=active_llm,
            ner_redactor=ner_redactor,
        )
        extracted_quotes.append(quote_policy)
        warnings.extend(quote_warnings)

    assumptions = [
        f"Extracción PDF vía pypdfium2 + {active_llm.provider_name} tras redacción 2 capas.",
        "Preaviso legal calculado por meses naturales (art. 22 Ley 50/1980).",
        "Grounding literal verificado por página antes de comparar coberturas.",
    ]

    result = compare_insurance_policies(
        current_policy,
        extracted_quotes,
        reference_date=reference_date,
        source=f"pdf_ai:{active_llm.provider_name}",
        degraded_mode=False,
        data_freshness=datetime.now(UTC),
        grounding_verified=True,
        assumptions=assumptions,
        warnings=list(dict.fromkeys(warnings)),
    )

    serialized = result.model_dump_json()
    assert_no_pii(serialized, context="insurance audit output")

    database = db or LocalDatabase()
    curr_pc = result.current_policy.particular_conditions
    database.save_policy_audit(
        line_of_business=result.line_of_business,
        insurer=curr_pc.insurer,
        annual_premium_eur=Decimal(curr_pc.annual_premium_eur.value),
        expiry_date=curr_pc.expiry_date.value,
        cancellation_deadline=result.legal_deadlines.policyholder_cancel_deadline,
        audit_json=serialized,
    )
    database.save_recent_analysis(
        "seguros",
        source=result.source,
        degraded_mode=result.degraded_mode,
        estimated_annual_savings_eur=result.best_annual_savings_eur,
        summary_label=(
            f"Auditoría {_ramo_summary_label(result.line_of_business)} · {curr_pc.insurer}"
        ),
        payload_json=json.dumps(
            {
                "kind": "audit",
                "line_of_business": result.line_of_business,
                "insurer": curr_pc.insurer,
                "best_annual_savings_eur": str(result.best_annual_savings_eur),
                "cancel_deadline": result.legal_deadlines.policyholder_cancel_deadline.isoformat(),
                "window_status": result.legal_deadlines.status,
            },
            ensure_ascii=False,
        ),
    )

    label = f"Auditoría {result.line_of_business} · {curr_pc.insurer}"
    return InsuranceAuditBundle(result=result, scenario_label=label)


_RAMO_ES_SUMMARY: dict[str, str] = {
    "AUTO": "Automóvil",
    "HOME": "Hogar",
    "HEALTH": "Salud",
    "LIFE": "Vida",
}


def _ramo_summary_label(ramo: str) -> str:
    return _RAMO_ES_SUMMARY.get(ramo, ramo)


_FORBIDDEN_SYSTEM_PREFIXES = (
    Path("/etc"),
    Path("/proc"),
    Path("/sys"),
    Path("/dev"),
    Path("/boot"),
    Path("/usr"),
    Path("/bin"),
    Path("/sbin"),
)


def validate_safe_output_path(
    raw_path: Path,
    *,
    allowed_extensions: tuple[str, ...] = (".md", ".txt"),
) -> Path:
    """Valida una ruta de salida evitando path traversal, symlinks externos y rutas del sistema."""
    text = str(raw_path)
    if "\x00" in text or not text.strip():
        raise InsuranceError("Ruta de salida inválida.")
    if ".." in raw_path.parts:
        raise InsuranceError("Ruta de salida bloqueada: no se permite '..' (path traversal).")
    if raw_path.suffix.lower() not in allowed_extensions:
        allowed_txt = ", ".join(allowed_extensions)
        raise InsuranceError(
            f"Extensión no permitida '{raw_path.suffix}'. Usa únicamente: {allowed_txt}."
        )
    expanded = raw_path.expanduser()
    if expanded.is_symlink():
        raise InsuranceError(
            "Ruta de salida bloqueada: no se permiten enlaces simbólicos (symlinks)."
        )
    resolved = expanded.resolve(strict=False)
    for prefix in _FORBIDDEN_SYSTEM_PREFIXES:
        if resolved == prefix or resolved.is_relative_to(prefix):
            raise InsuranceError(f"Ruta de sistema no permitida: '{resolved}'.")
    if not expanded.is_absolute():
        cwd = Path.cwd().resolve()
        if not resolved.is_relative_to(cwd):
            raise InsuranceError("Ruta relativa fuera del directorio de trabajo (posible symlink).")
    return resolved


def validate_safe_input_path(
    raw_path: Path,
    *,
    allowed_extensions: tuple[str, ...] = (".pdf", ".json"),
    max_json_bytes: int = 5 * 1024 * 1024,
) -> Path:
    """Valida una ruta de entrada bloqueando symlinks, traversal, rutas de sistema y exceso."""
    text = str(raw_path)
    if "\x00" in text or not text.strip():
        raise InsuranceError("Ruta de entrada inválida.")
    if ".." in raw_path.parts:
        raise InsuranceError("Ruta de entrada bloqueada: no se permite '..' (path traversal).")
    if raw_path.suffix.lower() not in allowed_extensions:
        allowed_txt = ", ".join(allowed_extensions)
        raise InsuranceError(
            f"Extensión no permitida '{raw_path.suffix}'. Usa únicamente: {allowed_txt}."
        )
    expanded = raw_path.expanduser()
    if expanded.is_symlink():
        raise InsuranceError(
            "Ruta de entrada bloqueada: no se permiten enlaces simbólicos (symlinks)."
        )
    resolved = expanded.resolve(strict=False)
    for prefix in _FORBIDDEN_SYSTEM_PREFIXES:
        if resolved == prefix or resolved.is_relative_to(prefix):
            raise InsuranceError(f"Ruta de sistema no permitida: '{resolved}'.")
    if not resolved.is_file():
        raise InsuranceError(f"No se encontró el archivo '{raw_path}'.")
    if resolved.suffix.lower() == ".json" and resolved.stat().st_size > max_json_bytes:
        raise InsuranceError(f"Archivo JSON demasiado grande (máx. {max_json_bytes} bytes).")
    return resolved


def _load_policy_from_json(path: Path) -> InsurancePolicyExtracted:
    """Carga y valida estrictamente una póliza desde JSON (InsurancePolicyExtracted o Audit)."""
    import json

    from pydantic import ValidationError

    safe_path = validate_safe_input_path(path, allowed_extensions=(".json",))
    try:
        raw_text = safe_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InsuranceError(f"No se pudo leer el JSON '{path}': {exc}") from exc

    assert_no_pii(raw_text, context=f"insurance json input {safe_path.name}")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise InsuranceError(f"JSON inválido en '{path}': {exc}") from exc

    if not isinstance(payload, dict):
        raise InsuranceError(f"El archivo JSON '{path}' debe contener un objeto raíz.")

    target_payload = (
        payload["current_policy"]
        if "current_policy" in payload and isinstance(payload["current_policy"], dict)
        else payload
    )
    try:
        return InsurancePolicyExtracted.model_validate(target_payload)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'root'}: {err['msg']}"
            for err in exc.errors()[:3]
        )
        suffix = " (...)" if exc.error_count() > 3 else ""
        raise InsuranceError(
            f"Esquema de póliza inválido en '{path}': {exc.error_count()} error(es) "
            f"[{details}{suffix}]."
        ) from exc


def _build_demo_renewal_pair() -> tuple[InsurancePolicyExtracted, InsurancePolicyExtracted]:
    """Construye un par determinista de póliza previa vs renovación para --demo."""
    previous = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Aseguradora Demo S.A.",
            product_name="Auto Todo Riesgo Franquicia",
            line_of_business="AUTO",
            policy_label="POL-DEMO-2026",
            annual_premium_eur=GroundedField(
                value=Decimal("492.00"),
                source_quote="Prima total anual: 492,00 EUR",
                page_number=1,
            ),
            start_date=GroundedField(
                value=date(2026, 2, 1),
                source_quote="Fecha de efecto: 01/02/2026",
                page_number=1,
            ),
            expiry_date=GroundedField(
                value=date(2027, 2, 1),
                source_quote="Fecha de vencimiento: 01/02/2027",
                page_number=1,
            ),
            general_deductible_eur=GroundedField(
                value=Decimal("180.00"),
                source_quote="Franquicia general: 180,00 EUR",
                page_number=1,
            ),
            insured_capitals={
                "Defensa jurídica": GroundedField(
                    value=Decimal("3000.00"),
                    source_quote="Defensa jurídica hasta 3.000,00 EUR",
                    page_number=2,
                )
            },
            coverages=[
                CoverageItem(
                    coverage_key="rc_obligatoria",
                    name="Responsabilidad civil obligatoria",
                    included=True,
                    source_quote="RC obligatoria incluida",
                    page_number=1,
                ),
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("0.00"),
                        source_quote="Lunas sin franquicia",
                        page_number=1,
                    ),
                    source_quote="Lunas sin franquicia",
                    page_number=1,
                ),
                CoverageItem(
                    coverage_key="vehiculo_sustitucion",
                    name="Vehículo de sustitución",
                    included=True,
                    source_quote="Vehículo de sustitución hasta 7 días",
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(exclusions=[]),
    )
    renewal = InsurancePolicyExtracted(
        particular_conditions=PolicyParticularConditions(
            insurer="Aseguradora Demo S.A.",
            product_name="Auto Todo Riesgo Franquicia (Renovación)",
            line_of_business="AUTO",
            policy_label="POL-DEMO-2027",
            annual_premium_eur=GroundedField(
                value=Decimal("568.50"),
                source_quote="Prima total anual renovación: 568,50 EUR",
                page_number=1,
            ),
            start_date=GroundedField(
                value=date(2027, 2, 1),
                source_quote="Fecha de efecto: 01/02/2027",
                page_number=1,
            ),
            expiry_date=GroundedField(
                value=date(2028, 2, 1),
                source_quote="Fecha de vencimiento: 01/02/2028",
                page_number=1,
            ),
            general_deductible_eur=GroundedField(
                value=Decimal("300.00"),
                source_quote="Franquicia general: 300,00 EUR",
                page_number=1,
            ),
            insured_capitals={
                "Defensa jurídica": GroundedField(
                    value=Decimal("1500.00"),
                    source_quote="Defensa jurídica hasta 1.500,00 EUR",
                    page_number=2,
                )
            },
            coverages=[
                CoverageItem(
                    coverage_key="rc_obligatoria",
                    name="Responsabilidad civil obligatoria",
                    included=True,
                    source_quote="RC obligatoria incluida",
                    page_number=1,
                ),
                CoverageItem(
                    coverage_key="lunas",
                    name="Rotura de lunas",
                    included=True,
                    deductible_eur=GroundedField(
                        value=Decimal("60.00"),
                        source_quote="Lunas con franquicia de 60,00 EUR",
                        page_number=1,
                    ),
                    source_quote="Lunas con franquicia de 60,00 EUR",
                    page_number=1,
                ),
                CoverageItem(
                    coverage_key="vehiculo_sustitucion",
                    name="Vehículo de sustitución",
                    included=False,
                    source_quote="Vehículo de sustitución no incluido",
                    page_number=2,
                ),
            ],
        ),
        general_conditions=PolicyGeneralConditions(
            exclusions=[
                ExclusionClause(
                    category="asistencia",
                    summary="Exclusión de asistencia en vías no asfaltadas",
                    severity="medium",
                    source_quote="Queda excluida la asistencia en vías no asfaltadas",
                    page_number=3,
                )
            ]
        ),
    )
    return previous, renewal


def run_insurance_renewal_comparison(
    *,
    demo: bool = False,
    previous_pdf: Path | None = None,
    current_pdf: Path | None = None,
    line: str = "auto",
    reference_date: date | None = None,
    notice_date: date | None = None,
    provider: str | None = None,
    model: str | None = None,
    redactor: LocalNerRedactor | None = None,
    llm_client: StructuredLlmClient | None = None,
    db: LocalDatabase | None = None,
) -> InsuranceRenewalComparisonResult:
    """Compara la renovación interanual en modo --demo o desde 2 PDFs/JSON."""
    if demo:
        prev_p, curr_p = _build_demo_renewal_pair()
        ref = reference_date or date(2026, 12, 15)
        res = compare_insurance_renewals(
            prev_p,
            curr_p,
            reference_date=ref,
            notice_date=notice_date,
            source="demo:renewal_fixture",
        )
        assert_no_pii(res.model_dump_json(), context="insurance renewal demo")
        return res

    if previous_pdf is None or current_pdf is None:
        raise InsuranceError(
            "Indica --anterior y --renovacion (PDF o JSON) o usa --demo para prueba offline."
        )

    safe_prev = validate_safe_input_path(previous_pdf, allowed_extensions=(".pdf", ".json"))
    safe_curr = validate_safe_input_path(current_pdf, allowed_extensions=(".pdf", ".json"))
    prev_is_json = safe_prev.suffix.lower() == ".json"
    curr_is_json = safe_curr.suffix.lower() == ".json"

    ramo = normalize_line_of_business(line)
    active_llm: StructuredLlmClient | None = None
    if not (prev_is_json and curr_is_json):
        from peseta_cli.ai.providers import resolve_llm_client

        active_llm = llm_client or resolve_llm_client(provider=provider, model=model)

    if prev_is_json:
        prev_policy = _load_policy_from_json(safe_prev)
    else:
        from peseta_cli.ai.extractors import extract_policy_from_pdf

        assert active_llm is not None
        prev_policy, _, _ = extract_policy_from_pdf(
            safe_prev,
            line_of_business=ramo,
            llm_client=active_llm,
            ner_redactor=redactor,
        )

    if curr_is_json:
        curr_policy = _load_policy_from_json(safe_curr)
    else:
        from peseta_cli.ai.extractors import extract_policy_from_pdf

        assert active_llm is not None
        curr_policy, _, _ = extract_policy_from_pdf(
            safe_curr,
            line_of_business=ramo,
            llm_client=active_llm,
            ner_redactor=redactor,
        )

    if prev_is_json and curr_is_json:
        source_label = "json_local"
    elif prev_is_json or curr_is_json:
        assert active_llm is not None
        source_label = f"pdf_ai+json:{active_llm.provider_name}"
    else:
        assert active_llm is not None
        source_label = f"pdf_ai:{active_llm.provider_name}"

    res = compare_insurance_renewals(
        prev_policy,
        curr_policy,
        reference_date=reference_date,
        notice_date=notice_date,
        source=source_label,
    )
    assert_no_pii(res.model_dump_json(), context="insurance renewal comparison")
    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    renewal_savings = max(Decimal("0.00"), -res.premium_delta.delta_eur)
    database.save_recent_analysis(
        "seguros",
        source=res.source,
        degraded_mode=False,
        estimated_annual_savings_eur=renewal_savings,
        summary_label=f"Renovación {_ramo_summary_label(res.line_of_business)} · {res.insurer}",
        payload_json=json.dumps(
            {
                "kind": "renewal_comparison",
                "line_of_business": res.line_of_business,
                "insurer": res.insurer,
                "premium_delta_eur": str(res.premium_delta.delta_eur),
                "action_recommendation": res.action_recommendation,
                "insurer_notice_breach": res.insurer_notice_alert is not None,
            },
            ensure_ascii=False,
        ),
    )
    return res


def run_insurance_cancellation_letter(
    *,
    insurer: str,
    ramo: str = "auto",
    document_type: CancellationDocumentType = "baja",
    expiry_date: date,
    reference_date: date | None = None,
    notice_date: date | None = None,
    reason: str | None = None,
    delivery_channel: DeliveryChannel = "burofax",
    save_to: Path | None = None,
    db: LocalDatabase | None = None,
) -> tuple[CancellationLetterResult, Path | None]:
    """Genera borrador art. 22 LCS / DGSFP y opcionalmente lo guarda en una ruta segura."""
    safe_target: Path | None = None
    if save_to is not None:
        safe_target = validate_safe_output_path(save_to)

    norm_ramo = normalize_line_of_business(ramo)
    params = CancellationLetterInput(
        insurer=insurer.strip(),
        ramo=norm_ramo,
        document_type=document_type,
        expiry_date=expiry_date,
        reference_date=reference_date,
        notice_date=notice_date,
        reason=(reason or "no renovación al vencimiento").strip(),
        delivery_channel=delivery_channel,
    )
    result = generate_cancellation_letter(params)
    assert_no_pii(result.model_dump_json(), context="insurance cancellation letter")

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    existing_seguros = database.get_recent_analyses().get("seguros")
    can_write_legal_draft = existing_seguros is None
    if not can_write_legal_draft and existing_seguros is not None:
        try:
            existing_payload = json.loads(str(existing_seguros.get("payload_json") or "{}"))
            can_write_legal_draft = (
                isinstance(existing_payload, dict) and existing_payload.get("kind") == "legal_draft"
            )
        except json.JSONDecodeError:
            can_write_legal_draft = False
    if can_write_legal_draft:
        doc_labels = {
            "baja": "Borrador de baja art. 22 LCS",
            "oposicion-subida": "Oposición a subida art. 22.3 LCS",
            "reclamacion-dgsfp": "Reclamación DGSFP (Orden ECO/734/2004)",
        }
        database.save_recent_analysis(
            "seguros",
            source="local:art22_lcs",
            degraded_mode=False,
            estimated_annual_savings_eur=Decimal("0.00"),
            summary_label=(
                f"{doc_labels[document_type]} ({_ramo_summary_label(result.ramo)}) · "
                f"{result.insurer}"
            ),
            payload_json=json.dumps(
                {
                    "kind": "legal_draft",
                    "document_type": document_type,
                    "line_of_business": result.ramo,
                    "insurer": result.insurer,
                    "insurer_directory_matched": result.insurer_directory_matched,
                    "window_status": result.window_status,
                    "insurer_notice_breach": result.insurer_notice_breach,
                    "note": "Borrador legal sin cálculo de ahorro económico.",
                },
                ensure_ascii=False,
            ),
        )

    if safe_target is not None:
        safe_target.parent.mkdir(parents=True, exist_ok=True)
        safe_target.write_text(result.letter_markdown, encoding="utf-8")
    return result, safe_target


def run_insurance_deductible_analysis(
    *,
    demo: bool = False,
    comprehensive_premium_eur: Decimal | None = None,
    deductible_premium_eur: Decimal | None = None,
    deductible_amount_eur: Decimal | None = None,
    third_party_premium_eur: Decimal | None = None,
    vehicle_market_value_eur: Decimal | None = None,
) -> InsuranceDeductibleAnalysisResult:
    """Ejecuta el análisis local de franquicia y terceros con verificación cero PII."""

    if demo:
        result = analyze_insurance_deductible(
            comprehensive_premium_eur=comprehensive_premium_eur or Decimal("820.00"),
            deductible_premium_eur=deductible_premium_eur or Decimal("490.00"),
            deductible_amount_eur=deductible_amount_eur or Decimal("300.00"),
            third_party_premium_eur=third_party_premium_eur or Decimal("260.00"),
            vehicle_market_value_eur=vehicle_market_value_eur or Decimal("5500.00"),
            input_mode="demo",
        )
    else:
        if (
            comprehensive_premium_eur is None
            or deductible_premium_eur is None
            or deductible_amount_eur is None
        ):
            raise InsuranceError(
                "Debes indicar prima sin franquicia, prima con franquicia y "
                "el importe de la franquicia (o usa --demo)."
            )
        result = analyze_insurance_deductible(
            comprehensive_premium_eur=comprehensive_premium_eur,
            deductible_premium_eur=deductible_premium_eur,
            deductible_amount_eur=deductible_amount_eur,
            third_party_premium_eur=third_party_premium_eur,
            vehicle_market_value_eur=vehicle_market_value_eur,
            input_mode="manual",
        )
    assert_no_pii(result.model_dump_json(), context="insurance deductible analysis")
    return result
