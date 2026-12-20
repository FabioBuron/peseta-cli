"""Cálculo determinista de plazos legales de preaviso según art. 22 Ley 50/1980."""

import calendar
from datetime import date, datetime
from zoneinfo import ZoneInfo

from peseta_core.insurance.models import (
    InsuranceError,
    LegalNoticeDeadlines,
    NoticeWindowStatus,
)

_MADRID_TZ = ZoneInfo("Europe/Madrid")


def subtract_calendar_months(target: date, months: int) -> date:
    """Resta meses naturales exactos ajustando fin de mes y años bisiestos."""
    if months < 0:
        raise InsuranceError("El número de meses a restar no puede ser negativo.")
    if months == 0:
        return target

    total_months = target.year * 12 + (target.month - 1) - months
    if total_months < 12:
        raise InsuranceError("La fecha resultante queda fuera del rango de calendario válido.")
    new_year, zero_month = divmod(total_months, 12)
    new_month = zero_month + 1
    max_day = calendar.monthrange(new_year, new_month)[1]
    return date(new_year, new_month, min(target.day, max_day))


def calculate_legal_deadlines(
    expiry_date: date,
    *,
    reference_date: date | None = None,
    urgent_threshold_days: int = 15,
) -> LegalNoticeDeadlines:
    """Calcula las fechas límite de preaviso del tomador (1 mes) y aseguradora (2 meses)."""
    if urgent_threshold_days < 0:
        raise InsuranceError("El umbral de urgencia en días no puede ser negativo.")

    ref_date = reference_date if reference_date is not None else datetime.now(_MADRID_TZ).date()
    policyholder_deadline = subtract_calendar_months(expiry_date, 1)
    insurer_deadline = subtract_calendar_months(expiry_date, 2)

    days_to_cancel = (policyholder_deadline - ref_date).days
    days_to_insurer = (insurer_deadline - ref_date).days

    status: NoticeWindowStatus
    if days_to_cancel < 0:
        status = "WINDOW_CLOSED"
    elif days_to_cancel <= urgent_threshold_days:
        status = "URGENT"
    else:
        status = "SAFE"

    return LegalNoticeDeadlines(
        expiry_date=expiry_date,
        reference_date=ref_date,
        policyholder_cancel_deadline=policyholder_deadline,
        insurer_notice_deadline=insurer_deadline,
        days_until_cancel_deadline=days_to_cancel,
        days_until_insurer_notice_deadline=days_to_insurer,
        status=status,
    )
