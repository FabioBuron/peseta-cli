"""Generador de cartas formales de baja, oposición Art. 22.3 LCS y reclamación DGSFP."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.insurance.directory import (
    UNVERIFIED_CHANNEL_MARKER,
    InsurerDirectoryEntry,
    load_insurers_directory,
    lookup_insurer,
)
from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import LegalNoticeDeadlines, PolicyLineOfBusiness
from peseta_core.privacy import assert_no_pii

CancellationWindowLabel = Literal["en_plazo", "urgente", "fuera_de_plazo"]
DeliveryChannel = Literal["burofax", "correo_electronico_certificado", "ambos"]
CancellationDocumentType = Literal["baja", "oposicion-subida", "reclamacion-dgsfp"]

VALID_CANCELLATION_DOCUMENT_TYPES: tuple[CancellationDocumentType, ...] = (
    "baja",
    "oposicion-subida",
    "reclamacion-dgsfp",
)

_RAMO_LABEL: dict[PolicyLineOfBusiness, str] = {
    "AUTO": "automóvil",
    "HOME": "hogar",
    "HEALTH": "salud",
    "LIFE": "vida",
}


class CancellationLetterInput(BaseModel):
    """Parámetros seguros (sin PII real) para generar escritos art. 22 LCS / DGSFP."""

    insurer: str = Field(min_length=1, max_length=160)
    ramo: PolicyLineOfBusiness = "AUTO"
    document_type: CancellationDocumentType = "baja"
    expiry_date: date
    reference_date: date | None = None
    notice_date: date | None = None
    reason: str = Field(default="no renovación al vencimiento", max_length=240)
    delivery_channel: DeliveryChannel = "burofax"
    policy_holder_placeholder: str = "[NOMBRE Y APELLIDOS]"
    id_placeholder: str = "[DNI/NIE]"
    policy_placeholder: str = "[NUMERO_DE_POLIZA]"
    city_placeholder: str = "[LOCALIDAD]"


class CancellationLetterResult(BaseModel):
    """Escrito formal Markdown + metadatos legales + directorio SAC + checklist."""

    schema_version: str = "1.0"
    document_type: CancellationDocumentType = "baja"
    insurer: str
    insurer_directory_matched: bool = False
    insurer_legal_name: str | None = None
    insurer_sac_email: str | None = None
    insurer_cancellation_email: str | None = None
    insurer_web_form_url: str | None = None
    insurer_postal_address: str | None = None
    ramo: PolicyLineOfBusiness
    window_status: CancellationWindowLabel
    legal_deadlines: LegalNoticeDeadlines
    notice_date: date | None = None
    insurer_notice_breach: bool = False
    notice_breach_days: int | None = None
    delivery_channel: DeliveryChannel
    letter_markdown: str
    checklist: list[str]
    warnings: list[str] = Field(default_factory=list)


def _format_directory_block(entry: InsurerDirectoryEntry) -> list[str]:
    """Genera un bloque Markdown limpio con los canales oficiales de la entidad."""
    lines = [
        "**Datos y canales oficiales de la entidad:**",
        f"- **Razón social:** {entry.legal_name}",
        f"- **Correo SAC / Reclamaciones:** {entry.sac_email}",
        f"- **Correo específico de bajas:** {entry.cancellation_email}",
        f"- **Web / Formulario oficial:** {entry.web_form_url}",
        f"- **Dirección postal SAC:** {entry.postal_address}",
    ]
    if (
        entry.sac_email == UNVERIFIED_CHANNEL_MARKER
        or entry.cancellation_email == UNVERIFIED_CHANNEL_MARKER
    ):
        lines.append(
            "- *Nota:* Los campos marcados como `[CANAL_NO_VERIFICADO]` no cuentan con correo "
            "abierto oficial publicado; utiliza el área de clientes, burofax o correo certificado "
            "a la dirección postal indicada."
        )
    lines.append("")
    return lines


def _resolve_effective_reason(params: CancellationLetterInput) -> str:
    if params.reason.strip() != "no renovación al vencimiento":
        return params.reason
    if params.document_type == "oposicion-subida":
        return (
            "oposición a subida de prima o modificación sin preaviso legal de 2 meses "
            "(art. 22.3 LCS)"
        )
    if params.document_type == "reclamacion-dgsfp":
        return (
            "incumplimiento del preaviso legal de 2 meses en renovación o modificación de prima "
            "(art. 22.3 LCS)"
        )
    return params.reason


def generate_cancellation_letter(params: CancellationLetterInput) -> CancellationLetterResult:
    """Genera borrador formal: baja, oposición a subida (art. 22.3 LCS) o reclamación DGSFP."""
    deadlines = calculate_legal_deadlines(
        params.expiry_date,
        reference_date=params.reference_date,
    )
    if deadlines.status == "SAFE":
        window_status: CancellationWindowLabel = "en_plazo"
    elif deadlines.status == "URGENT":
        window_status = "urgente"
    else:
        window_status = "fuera_de_plazo"

    entry = lookup_insurer(params.insurer)
    insurer_display = entry.display_name if entry is not None else params.insurer
    insurer_header = entry.legal_name if entry is not None else params.insurer

    ramo_es = _RAMO_LABEL[params.ramo]
    effective_reason = _resolve_effective_reason(params)
    ref_iso = deadlines.reference_date.isoformat()
    exp_iso = deadlines.expiry_date.isoformat()
    cancel_iso = deadlines.policyholder_cancel_deadline.isoformat()
    insurer_notice_iso = deadlines.insurer_notice_deadline.isoformat()
    insurer_notice_breach = (
        params.notice_date is not None and params.notice_date > deadlines.insurer_notice_deadline
    )
    notice_iso = params.notice_date.isoformat() if params.notice_date is not None else None
    notice_breach_days: int | None = None
    if insurer_notice_breach and params.notice_date is not None:
        notice_breach_days = (params.notice_date - deadlines.insurer_notice_deadline).days

    warnings: list[str] = []
    if (
        insurer_notice_breach
        and params.notice_date is not None
        and notice_iso is not None
        and notice_breach_days is not None
    ):
        ordinary_note = (
            f" (plazo ordinario de 1 mes vencido el {cancel_iso})"
            if window_status == "fuera_de_plazo"
            else ""
        )
        warnings.append(
            f"INCUMPLIMIENTO ART. 22.3 LCS: la aseguradora notificó la modificación el "
            f"{notice_iso} ({notice_breach_days} días después del límite legal de 2 meses: "
            f"{insurer_notice_iso}). Puedes oponerte a la prórroga aunque el plazo ordinario de "
            f"1 mes hubiera vencido{ordinary_note}."
        )
    elif window_status == "fuera_de_plazo" and params.document_type == "baja":
        warnings.append(
            f"ATENCIÓN — FUERA DE PLAZO ORDINARIO: el límite de 1 mes venció el {cancel_iso}. "
            "Si la aseguradora no te notificó una subida o cambio de condiciones antes del "
            f"{insurer_notice_iso} (2 meses de preaviso), puedes oponerte igualmente por "
            "incumplimiento del art. 22.3 LCS."
        )
    elif window_status == "fuera_de_plazo" and params.document_type == "oposicion-subida":
        warnings.append(
            f"ATENCIÓN — PLAZO ORDINARIO VENCIDO ({cancel_iso}): aporta fecha de notificación "
            "(--fecha-aviso) o prueba de que la aseguradora no preavisó antes del "
            f"{insurer_notice_iso} (art. 22.3 LCS)."
        )
    elif window_status == "urgente" and params.document_type == "baja":
        warnings.append(
            f"URGENTE: quedan {deadlines.days_until_cancel_deadline} días hasta el vencimiento "
            f"del plazo ({cancel_iso}). Utiliza burofax o correo electrónico certificado hoy."
        )

    channel_label = {
        "burofax": "burofax con acuse de recibo y certificación de contenido",
        "correo_electronico_certificado": "correo electrónico certificado al SAC / bajas",
        "ambos": "burofax y correo electrónico certificado al SAC",
    }[params.delivery_channel]

    if params.document_type == "reclamacion-dgsfp":
        dgsfp = load_insurers_directory().dgsfp
        if insurer_notice_breach and notice_iso is not None and notice_breach_days is not None:
            breach_paragraph = (
                f"La modificación de prima o condiciones fue notificada el **{notice_iso}**, "
                f"incumpliendo el preaviso mínimo de dos meses exigido por el **artículo 22.3 "
                f"LCS** (límite legal: **{insurer_notice_iso}**, retraso de **{notice_breach_days} "
                "días**)."
            )
        else:
            breach_paragraph = (
                "La entidad pretende aplicar una renovación o modificación de condiciones sin "
                f"acreditar preaviso fehaciente con al menos dos meses de antelación al "
                f"vencimiento **{exp_iso}** (límite legal: **{insurer_notice_iso}**, "
                "art. 22.3 LCS)."
            )
        letter_lines = [
            f"# Reclamación ante la DGSFP — Póliza de {ramo_es.capitalize()}",
            "",
            f"{params.city_placeholder}, {ref_iso}",
            "",
            f"**Dirigido a:** {dgsfp.name}",
            f"**Dirección postal oficial:** {dgsfp.postal_address}",
            f"**Sede Electrónica oficial:** {dgsfp.electronic_office_url}",
            f"**Entidad reclamada:** {insurer_header}",
            f"**Asunto:** Reclamación por incumplimiento del preaviso legal de 2 meses y "
            f"renovación/subida de prima — póliza de {ramo_es} n.º {params.policy_placeholder} "
            "(art. 22.3 LCS; Orden ECO/734/2004)",
            "",
            "## 1. Datos de la persona reclamante (rellenar únicamente en local)",
            f"- Nombre y apellidos: **{params.policy_holder_placeholder}**",
            f"- DNI/NIE: **{params.id_placeholder}**",
            "- Domicilio postal: [DIRECCION_POSTAL]",
            "- Correo electrónico: [EMAIL_CONTACTO]",
            "",
            "## 2. Reclamación previa obligatoria ante el SAC (Orden ECO/734/2004)",
            f"En cumplimiento de la **{dgsfp.legal_basis}**, la persona reclamante hace constar "
            f"que presentó reclamación previa ante el Servicio de Atención al Cliente (SAC) / "
            f"Defensor del Cliente de **{insurer_header}** con fecha **[FECHA_RECLAMACION_SAC]** "
            "(n.º de expediente/referencia: **[NUMERO_EXPEDIENTE_SAC]**), habiendo transcurrido "
            "el plazo legal sin respuesta satisfactoria (1 mes para consumidores conforme a la "
            "normativa vigente; hasta 2 meses para supuestos generales según Orden ECO/734/2004).",
            "",
            "## 3. Hechos y fundamento jurídico",
            f"1. El/la reclamante es tomador/a de la póliza de seguro de {ramo_es} n.º "
            f"**{params.policy_placeholder}** suscrita con **{insurer_header}**, con vencimiento "
            f"el **{exp_iso}**.",
            f"2. {breach_paragraph}",
            f"3. Motivo expuesto: {effective_reason}.",
            "4. El artículo 22.3 de la Ley 50/1980, de 8 de octubre, de Contrato de Seguro "
            "(LCS) establece la obligación de la aseguradora de comunicar cualquier modificación "
            "del contrato con al menos dos meses de antelación a la conclusión del periodo.",
            "",
            "## 4. Solicitud",
            "Solicito a ese Servicio de Reclamaciones que admita a trámite la presente "
            "reclamación, requiera a la entidad aseguradora la acreditación fehaciente del "
            "preaviso legal y emita el correspondiente informe motivado sobre las buenas "
            "prácticas y normativa aplicable.",
            "",
        ]
        if entry is not None:
            letter_lines.extend(_format_directory_block(entry))
        letter_lines.extend(
            [
                "Atentamente,",
                "",
                f"{params.policy_holder_placeholder}",
                f"DNI/NIE: {params.id_placeholder}",
                "",
                "---",
                "*Aviso: Este documento es un borrador orientativo generado localmente por "
                "peseta. No constituye asesoramiento jurídico profesional. Sustituye los "
                "marcadores entre corchetes únicamente en tu copia local privada antes de "
                "presentarlo por Sede Electrónica o registro postal.*",
            ]
        )
        checklist = [
            "Confirma haber presentado reclamación previa ante el SAC de la aseguradora "
            "(Orden ECO/734/2004) y conserva el justificante y la respuesta o plazo vencido.",
            "Rellena localmente [NOMBRE Y APELLIDOS], [DNI/NIE], [NUMERO_DE_POLIZA], "
            "[FECHA_RECLAMACION_SAC] y [NUMERO_EXPEDIENTE_SAC].",
            f"Adjunta copia de la póliza, recibo o carta de subida y prueba de la comunicación "
            f"posterior al {insurer_notice_iso} (si procede).",
            f"Presenta el escrito en {dgsfp.electronic_office_url} o en {dgsfp.postal_address}.",
        ]
    elif params.document_type == "oposicion-subida":
        if insurer_notice_breach and notice_iso is not None and notice_breach_days is not None:
            days_before_expiry = (
                (deadlines.expiry_date - params.notice_date).days
                if params.notice_date is not None
                else None
            )
            detail_line = (
                f"La notificación de subida o modificación de condiciones fue recibida el "
                f"**{notice_iso}**, es decir, **{notice_breach_days} días después** del límite "
                f"legal de dos meses (**{insurer_notice_iso}**)"
                + (
                    f" y con solo **{days_before_expiry} días** de antelación al vencimiento."
                    if days_before_expiry is not None
                    else "."
                )
            )
        else:
            detail_line = (
                f"No consta preaviso fehaciente con al menos dos meses de antelación al "
                f"vencimiento (**{exp_iso}**; límite legal: **{insurer_notice_iso}**)."
            )
        letter_lines = [
            f"# Escrito de Oposición a Subida de Prima — Póliza de {ramo_es.capitalize()}",
            "",
            f"{params.city_placeholder}, {ref_iso}",
            "",
            f"**A la atención de:** Servicio de Atención al Cliente / Defensa del Cliente — "
            f"{insurer_header}",
            f"**Medio recomendado:** {channel_label}",
            f"**Asunto:** Oposición formal a subida de prima y prórroga por incumplimiento del "
            f"art. 22.3 LCS — póliza de {ramo_es} n.º {params.policy_placeholder}",
            "",
        ]
        if entry is not None:
            letter_lines.extend(_format_directory_block(entry))
        letter_lines.extend(
            [
                "Muy Sres. míos:",
                "",
                f"Por medio de la presente, D./D.ª **{params.policy_holder_placeholder}**, con "
                f"documento identificativo **{params.id_placeholder}**, en calidad de tomador/a "
                f"de la póliza de seguro de {ramo_es} n.º **{params.policy_placeholder}** suscrita "
                f"con **{insurer_header}** y con vencimiento el **{exp_iso}**,",
                "",
                "**EXPONE Y MANIFIESTA FORMALMENTE SU OPOSICIÓN** a la subida de prima y/o "
                "modificación de condiciones pretendida para la próxima anualidad, ejercitando los "
                "derechos reconocidos por el **artículo 22.3 de la Ley 50/1980, de 8 de octubre, "
                "de Contrato de Seguro (LCS)**.",
                "",
                f"**Incumplimiento de preaviso legal:** {detail_line}",
                "",
                f"**Motivo indicado:** {effective_reason}.",
                "",
                "En consecuencia, **EXIJO** que:",
                "1. Se mantengan íntegramente las condiciones y la prima vigentes en el periodo "
                "anterior, o subsidiariamente se tenga por formalizada la **no renovación y baja "
                "efectiva** de la póliza a su vencimiento sin penalización alguna.",
                "2. Se abstengan de girar recibo alguno con el incremento no preavisado en plazo.",
                "3. Se emita confirmación por escrito dejando constancia de la recepción de este "
                "escrito a efectos de una eventual reclamación ante el SAC y la DGSFP "
                "(Orden ECO/734/2004).",
                "",
                "Atentamente,",
                "",
                f"{params.policy_holder_placeholder}",
                f"DNI/NIE: {params.id_placeholder}",
                "Domicilio: [DIRECCION_POSTAL]",
                "Correo electrónico: [EMAIL_CONTACTO]",
                "",
                "---",
                "*Aviso: Este documento es un borrador orientativo generado localmente por "
                "peseta. No constituye asesoramiento jurídico profesional. Sustituye los "
                "marcadores entre corchetes únicamente en tu copia local privada antes de "
                "enviarlo.*",
            ]
        )
        checklist = [
            "Rellena localmente [NOMBRE Y APELLIDOS], [DNI/NIE], [NUMERO_DE_POLIZA] y contacto.",
            (
                f"Adjunta prueba fehaciente (email, carta o captura con fecha {notice_iso}) "
                f"del aviso tardío recibido después del {insurer_notice_iso}."
                if insurer_notice_breach and notice_iso is not None
                else "Conserva prueba de ausencia de preaviso fehaciente antes del "
                f"{insurer_notice_iso}."
            ),
            f"Envía el escrito por {channel_label} guardando el acuse de recibo.",
            "Si el SAC desestima o no responde en plazo, usa `--tipo reclamacion-dgsfp`.",
        ]
    else:
        if insurer_notice_breach and notice_iso is not None:
            subject_line = (
                f"**Asunto:** Oposición a la prórroga por falta de preaviso legal de 2 meses — "
                f"póliza de {ramo_es} n.º {params.policy_placeholder} (art. 22.3 Ley 50/1980, LCS)"
            )
            main_clause = (
                "**MANIFIESTA FORMALMENTE** su voluntad de **no prorrogar ni renovar** dicho "
                f"contrato de seguro a su próximo vencimiento ({exp_iso}), ejercitando el derecho "
                "de oposición amparado por el **artículo 22.3 de la Ley 50/1980, de 8 de octubre, "
                "de Contrato de Seguro (LCS)** (y subsidiariamente en el art. 22.2 LCS), dado que "
                f"la modificación o subida comunicada por la aseguradora fue notificada el "
                f"**{notice_iso}**, con posterioridad al límite legal de dos meses de antelación "
                f"(**{insurer_notice_iso}**)."
            )
        else:
            subject_line = (
                f"**Asunto:** Oposición a la prórroga de póliza de {ramo_es} n.º "
                f"{params.policy_placeholder} (art. 22 Ley 50/1980, LCS)"
            )
            main_clause = (
                "**MANIFIESTA FORMALMENTE** su voluntad de **no prorrogar ni renovar** dicho "
                f"contrato de seguro a su próximo vencimiento ({exp_iso}), ejercitando el derecho "
                "de oposición previsto en el **artículo 22.2 de la Ley 50/1980, de 8 de octubre, "
                "de Contrato de Seguro (LCS)**."
            )

        letter_lines = [
            f"# Solicitud de No Renovación — Póliza de {ramo_es.capitalize()}",
            "",
            f"{params.city_placeholder}, {ref_iso}",
            "",
            f"**A la atención de:** Servicio de Atención al Cliente / Departamento de Bajas — "
            f"{insurer_header}",
            f"**Medio recomendado:** {channel_label}",
            subject_line,
            "",
        ]
        if entry is not None:
            letter_lines.extend(_format_directory_block(entry))
        letter_lines.extend(
            [
                "Muy Sres. míos:",
                "",
                f"Por medio de la presente, D./D.ª **{params.policy_holder_placeholder}**, con "
                f"documento identificativo **{params.id_placeholder}**, en calidad de tomador/a "
                f"de la póliza de seguro de {ramo_es} n.º **{params.policy_placeholder}** suscrita "
                f"con **{insurer_header}** y con fecha de vencimiento **{exp_iso}**,",
                "",
                main_clause,
                "",
                f"**Motivo indicado:** {effective_reason}.",
                "",
            ]
        )
        if window_status == "fuera_de_plazo" and not insurer_notice_breach:
            letter_lines.extend(
                [
                    "> **Nota jurídica (envío fuera del plazo ordinario):** El plazo general de 1 "
                    f"mes finalizó el {cancel_iso}. Se solicita igualmente la revisión y no "
                    "prórroga en caso de falta de preaviso fehaciente de 2 meses por parte de la "
                    f"aseguradora (límite {insurer_notice_iso}) ante cualquier variación de prima "
                    "o condiciones (art. 22.3 LCS).",
                    "",
                ]
            )
        elif window_status == "fuera_de_plazo" and insurer_notice_breach and notice_iso is not None:
            letter_lines.extend(
                [
                    "> **Nota jurídica:** Aunque el plazo ordinario de 1 mes finalizó el "
                    f"{cancel_iso}, el art. 22.3 LCS exige a la aseguradora notificar cualquier "
                    f"modificación del contrato con al menos 2 meses de antelación (límite "
                    f"{insurer_notice_iso}). Al haberse recibido la notificación el {notice_iso}, "
                    "se deja constancia expresa de dicho incumplimiento para impedir la prórroga.",
                    "",
                ]
            )
        letter_lines.extend(
            [
                "Ruego confirmen por escrito la recepción de esta comunicación y la efectiva baja "
                "del contrato para la fecha indicada, absteniéndose de girar recibo alguno con "
                "cargo a la cuenta domiciliada a partir del vencimiento.",
                "",
                "Atentamente,",
                "",
                f"{params.policy_holder_placeholder}",
                f"DNI/NIE: {params.id_placeholder}",
                "Domicilio: [DIRECCION_POSTAL]",
                "Correo electrónico: [EMAIL_CONTACTO]",
                "",
                "---",
                "*Aviso: Este documento es un borrador orientativo generado localmente por "
                "peseta. No constituye asesoramiento jurídico profesional. Sustituye los "
                "marcadores entre corchetes únicamente en tu copia local privada antes de "
                "enviarlo.*",
            ]
        )

        checklist = [
            "Rellena localmente [NOMBRE Y APELLIDOS], [DNI/NIE], [NUMERO_DE_POLIZA] "
            "y datos postales.",
        ]
        if insurer_notice_breach and notice_iso is not None:
            checklist.append(
                f"Adjunta prueba fehaciente (email, carta o captura con fecha {notice_iso}) "
                f"de la comunicación tardía recibida después del límite legal {insurer_notice_iso}."
            )
        else:
            checklist.append(
                f"Verifica que la fecha de envío no supere el {cancel_iso} (o adjunta prueba de "
                f"falta de preaviso anterior al {insurer_notice_iso})."
            )
        checklist.extend(
            [
                f"Envía la notificación por {channel_label} guardando el justificante de entrega.",
                "Confirma por escrito la baja antes de la fecha de cargo del siguiente recibo.",
            ]
        )

    letter_md = "\n".join(letter_lines) + "\n"

    result = CancellationLetterResult(
        document_type=params.document_type,
        insurer=insurer_display,
        insurer_directory_matched=entry is not None,
        insurer_legal_name=entry.legal_name if entry is not None else None,
        insurer_sac_email=entry.sac_email if entry is not None else None,
        insurer_cancellation_email=entry.cancellation_email if entry is not None else None,
        insurer_web_form_url=entry.web_form_url if entry is not None else None,
        insurer_postal_address=entry.postal_address if entry is not None else None,
        ramo=params.ramo,
        window_status=window_status,
        legal_deadlines=deadlines,
        notice_date=params.notice_date,
        insurer_notice_breach=insurer_notice_breach,
        notice_breach_days=notice_breach_days,
        delivery_channel=params.delivery_channel,
        letter_markdown=letter_md,
        checklist=checklist,
        warnings=warnings,
    )
    assert_no_pii(result.model_dump_json(), context="cancellation letter output")
    return result
