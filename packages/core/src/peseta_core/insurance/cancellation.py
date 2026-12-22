"""Generador de cartas formales de no renovación de seguro conforme al art. 22 LCS."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from peseta_core.insurance.legal import calculate_legal_deadlines
from peseta_core.insurance.models import LegalNoticeDeadlines, PolicyLineOfBusiness
from peseta_core.privacy import assert_no_pii

CancellationWindowLabel = Literal["en_plazo", "urgente", "fuera_de_plazo"]
DeliveryChannel = Literal["burofax", "correo_electronico_certificado", "ambos"]

_RAMO_LABEL: dict[PolicyLineOfBusiness, str] = {
    "AUTO": "automóvil",
    "HOME": "hogar",
    "HEALTH": "salud",
}


class CancellationLetterInput(BaseModel):
    """Parámetros seguros (sin PII real) para generar una carta de baja art. 22 LCS."""

    insurer: str = Field(min_length=1, max_length=120)
    ramo: PolicyLineOfBusiness = "AUTO"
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
    """Carta formal Markdown + metadatos legales de preaviso + checklist de envío."""

    schema_version: str = "1.0"
    insurer: str
    ramo: PolicyLineOfBusiness
    window_status: CancellationWindowLabel
    legal_deadlines: LegalNoticeDeadlines
    notice_date: date | None = None
    insurer_notice_breach: bool = False
    delivery_channel: DeliveryChannel
    letter_markdown: str
    checklist: list[str]
    warnings: list[str] = Field(default_factory=list)


def generate_cancellation_letter(params: CancellationLetterInput) -> CancellationLetterResult:
    """Genera borrador formal de oposición a la prórroga (art. 22 Ley 50/1980 LCS)."""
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

    ramo_es = _RAMO_LABEL[params.ramo]
    ref_iso = deadlines.reference_date.isoformat()
    exp_iso = deadlines.expiry_date.isoformat()
    cancel_iso = deadlines.policyholder_cancel_deadline.isoformat()
    insurer_notice_iso = deadlines.insurer_notice_deadline.isoformat()
    insurer_notice_breach = (
        params.notice_date is not None and params.notice_date > deadlines.insurer_notice_deadline
    )
    notice_iso = params.notice_date.isoformat() if params.notice_date is not None else None

    warnings: list[str] = []
    if insurer_notice_breach and params.notice_date is not None and notice_iso is not None:
        late_days = (params.notice_date - deadlines.insurer_notice_deadline).days
        ordinary_note = (
            f" (plazo ordinario de 1 mes vencido el {cancel_iso})"
            if window_status == "fuera_de_plazo"
            else ""
        )
        warnings.append(
            f"INCUMPLIMIENTO ART. 22.3 LCS: la aseguradora notificó la modificación el "
            f"{notice_iso} ({late_days} días después del límite legal de 2 meses: "
            f"{insurer_notice_iso}). Puedes oponerte a la prórroga aunque el plazo ordinario de "
            f"1 mes hubiera vencido{ordinary_note}."
        )
    elif window_status == "fuera_de_plazo":
        warnings.append(
            f"ATENCIÓN — FUERA DE PLAZO ORDINARIO: el límite de 1 mes venció el {cancel_iso}. "
            "Si la aseguradora no te notificó una subida o cambio de condiciones antes del "
            f"{insurer_notice_iso} (2 meses de preaviso), puedes oponerte igualmente por "
            "incumplimiento del art. 22.3 LCS."
        )
    elif window_status == "urgente":
        warnings.append(
            f"URGENTE: quedan {deadlines.days_until_cancel_deadline} días hasta el vencimiento "
            f"del plazo ({cancel_iso}). Utiliza burofax o correo electrónico certificado hoy."
        )

    channel_label = {
        "burofax": "burofax con acuse de recibo y certificación de contenido",
        "correo_electronico_certificado": "correo electrónico certificado al SAC / bajas",
        "ambos": "burofax y correo electrónico certificado al SAC",
    }[params.delivery_channel]

    if insurer_notice_breach and notice_iso is not None:
        subject_line = (
            f"**Asunto:** Oposición a la prórroga por falta de preaviso legal de 2 meses — "
            f"póliza de {ramo_es} n.º {params.policy_placeholder} (art. 22.3 Ley 50/1980, LCS)"
        )
        main_clause = (
            "**MANIFIESTA FORMALMENTE** su voluntad de **no prorrogar ni renovar** dicho contrato "
            f"de seguro a su próximo vencimiento ({exp_iso}), ejercitando el derecho de oposición "
            "amparado por el **artículo 22.3 de la Ley 50/1980, de 8 de octubre, de Contrato de "
            f"Seguro (LCS)** (y subsidiariamente en el art. 22.2 LCS), dado que la modificación "
            f"o subida comunicada por la aseguradora fue notificada el **{notice_iso}**, con "
            f"posterioridad al límite legal de dos meses de antelación (**{insurer_notice_iso}**)."
        )
    else:
        subject_line = (
            f"**Asunto:** Oposición a la prórroga de póliza de {ramo_es} n.º "
            f"{params.policy_placeholder} (art. 22 Ley 50/1980, LCS)"
        )
        main_clause = (
            "**MANIFIESTA FORMALMENTE** su voluntad de **no prorrogar ni renovar** dicho contrato "
            f"de seguro a su próximo vencimiento ({exp_iso}), ejercitando el derecho de oposición "
            "previsto en el **artículo 22.2 de la Ley 50/1980, de 8 de octubre, de Contrato de "
            "Seguro (LCS)**."
        )

    letter_lines = [
        f"# Solicitud de No Renovación — Póliza de {ramo_es.capitalize()}",
        "",
        f"{params.city_placeholder}, {ref_iso}",
        "",
        f"**A la atención de:** Servicio de Atención al Cliente / Departamento de Bajas — "
        f"{params.insurer}",
        f"**Medio recomendado:** {channel_label}",
        subject_line,
        "",
        "Muy Sres. míos:",
        "",
        f"Por medio de la presente, D./D.ª **{params.policy_holder_placeholder}**, con "
        f"documento identificativo **{params.id_placeholder}**, en calidad de tomador/a de la "
        f"póliza de seguro de {ramo_es} n.º **{params.policy_placeholder}** suscrita con "
        f"**{params.insurer}** y con fecha de vencimiento **{exp_iso}**,",
        "",
        main_clause,
        "",
        f"**Motivo indicado:** {params.reason}.",
        "",
    ]
    if window_status == "fuera_de_plazo" and not insurer_notice_breach:
        letter_lines.extend(
            [
                "> **Nota jurídica (envío fuera del plazo ordinario):** El plazo general de 1 mes "
                f"finalizó el {cancel_iso}. Se solicita igualmente la revisión y no prórroga en "
                "caso de falta de preaviso fehaciente de 2 meses por parte de la aseguradora "
                f"(límite {insurer_notice_iso}) ante cualquier variación de prima o condiciones "
                "(art. 22.3 LCS).",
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
            "del contrato para la fecha indicada, absteniéndose de girar recibo alguno con cargo "
            "a la cuenta domiciliada a partir del vencimiento.",
            "",
            "Atentamente,",
            "",
            f"{params.policy_holder_placeholder}",
            f"DNI/NIE: {params.id_placeholder}",
            "Domicilio: [DIRECCION_POSTAL]",
            "Correo electrónico: [EMAIL_CONTACTO]",
            "",
            "---",
            "*Aviso: Este documento es un borrador orientativo generado localmente por peseta. "
            "No constituye asesoramiento jurídico profesional. Sustituye los marcadores entre "
            "corchetes únicamente en tu copia local privada antes de enviarlo.*",
        ]
    )
    letter_md = "\n".join(letter_lines) + "\n"

    checklist = [
        "Rellena localmente [NOMBRE Y APELLIDOS], [DNI/NIE], [NUMERO_DE_POLIZA] y datos postales.",
    ]
    if insurer_notice_breach and notice_iso is not None:
        checklist.append(
            f"Adjunta prueba fehaciente (email, carta o captura con fecha {notice_iso}) "
            f"de la comunicación tardía recibida después del límite legal {insurer_notice_iso}."
        )
    else:
        checklist.append(
            f"Verifica que la fecha de envío no supere el {cancel_iso} (o adjunta prueba de falta "
            f"de preaviso anterior al {insurer_notice_iso})."
        )
    checklist.extend(
        [
            f"Envía la notificación por {channel_label} guardando el justificante de entrega.",
            "Confirma por escrito la baja antes de la fecha de cargo del siguiente recibo.",
        ]
    )

    result = CancellationLetterResult(
        insurer=params.insurer,
        ramo=params.ramo,
        window_status=window_status,
        legal_deadlines=deadlines,
        notice_date=params.notice_date,
        insurer_notice_breach=insurer_notice_breach,
        delivery_channel=params.delivery_channel,
        letter_markdown=letter_md,
        checklist=checklist,
        warnings=warnings,
    )
    assert_no_pii(result.model_dump_json(), context="cancellation letter output")
    return result
