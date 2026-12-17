"""Calendario tarifario 2.0TD de España, festivos nacionales y manejo de DST."""

from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

MADRID_TZ = ZoneInfo("Europe/Madrid")

EnergyPeriod = Literal["P1", "P2", "P3"]
PowerPeriod = Literal["P1", "P2"]


def easter_sunday(year: int) -> date:
    """Calcula el Domingo de Pascua gregoriano mediante el algoritmo de Butcher."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def good_friday(year: int) -> date:
    """Devuelve el Viernes Santo (festivo nacional no sustituible) para cualquier año."""
    return easter_sunday(year) - timedelta(days=2)


@lru_cache(maxsize=64)
def national_holidays_spain(
    year: int,
    *,
    include_good_friday: bool = False,
) -> frozenset[date]:
    """Devuelve los festivos nacionales de fecha fija no sustituibles (Circular 3/2020 CNMC)."""
    holidays = {
        date(year, 1, 1),  # Año Nuevo
        date(year, 1, 6),  # Epifanía del Señor
        date(year, 5, 1),  # Fiesta del Trabajo
        date(year, 8, 15),  # Asunción de la Virgen
        date(year, 10, 12),  # Fiesta Nacional de España
        date(year, 11, 1),  # Todos los Santos
        date(year, 12, 6),  # Día de la Constitución Española
        date(year, 12, 8),  # Inmaculada Concepción
        date(year, 12, 25),  # Natividad del Señor
    }
    if include_good_friday:
        holidays.add(good_friday(year))
    return frozenset(holidays)


def is_national_holiday_20td(day: date, *, include_good_friday: bool = False) -> bool:
    """Indica si la fecha es festivo nacional no sustituible bajo Circular 3/2020."""
    return day in national_holidays_spain(day.year, include_good_friday=include_good_friday)


@lru_cache(maxsize=512)
def is_all_day_p3(day: date, *, include_good_friday: bool = False) -> bool:
    """Indica si todo el día es periodo valle P3 (sábado, domingo o festivo nacional)."""
    return day.weekday() >= 5 or is_national_holiday_20td(
        day, include_good_friday=include_good_friday
    )


def _to_madrid_local(dt: datetime) -> datetime:
    """Valida que un datetime sea timezone-aware y lo convierte a Europe/Madrid."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Se requiere un datetime con zona horaria (timezone-aware).")
    return dt.astimezone(MADRID_TZ)


def classify_energy_period(
    dt: datetime,
    *,
    include_good_friday: bool = False,
) -> EnergyPeriod:
    """Clasifica un instante timezone-aware en periodo de energía 2.0TD (P1/P2/P3)."""
    local_dt = _to_madrid_local(dt)
    if is_all_day_p3(local_dt.date(), include_good_friday=include_good_friday):
        return "P3"

    hour = local_dt.hour
    if hour < 8:
        return "P3"
    if (10 <= hour < 14) or (18 <= hour < 22):
        return "P1"
    return "P2"


def classify_power_period(
    dt: datetime,
    *,
    include_good_friday: bool = False,
) -> PowerPeriod:
    """Clasifica un instante timezone-aware en periodo de potencia 2.0TD (P1 punta / P2 valle)."""
    local_dt = _to_madrid_local(dt)
    if is_all_day_p3(local_dt.date(), include_good_friday=include_good_friday) or local_dt.hour < 8:
        return "P2"
    return "P1"


@lru_cache(maxsize=512)
def _hours_in_local_day_cached(day: date, tz: ZoneInfo) -> tuple[datetime, ...]:
    midnight_local = datetime(day.year, day.month, day.day, 0, 0, tzinfo=tz)
    cursor_utc = midnight_local.astimezone(UTC)
    hours: list[datetime] = []
    while True:
        current_local = cursor_utc.astimezone(tz)
        if current_local.date() != day:
            break
        hours.append(current_local)
        cursor_utc += timedelta(hours=1)
    return tuple(hours)


def hours_in_local_day(day: date, tz: ZoneInfo = MADRID_TZ) -> list[datetime]:
    """Devuelve todas las horas locales reales del día (23, 24 o 25 en días DST)."""
    return list(_hours_in_local_day_cached(day, tz))


def resolve_datadis_hour(day: date, hour_index: int, tz: ZoneInfo = MADRID_TZ) -> datetime:
    """Mapea el índice horario 1-based de Datadis (1..23/24/25) al datetime local exacto."""
    hours = hours_in_local_day(day, tz=tz)
    if hour_index < 1 or hour_index > len(hours):
        raise ValueError(
            f"Índice horario Datadis fuera de rango para {day.isoformat()}: "
            f"{hour_index} (horas reales: {len(hours)})."
        )
    return hours[hour_index - 1]


def local_hour_to_utc(
    day: date,
    hour: int,
    *,
    fold: int = 0,
    tz: ZoneInfo = MADRID_TZ,
) -> datetime:
    """Convierte fecha + hora local con fold explícito a UTC, rechazando horas inexistentes."""
    if not 0 <= hour <= 23:
        raise ValueError(f"Hora inválida: {hour}. Debe estar entre 0 y 23.")
    if fold not in (0, 1):
        raise ValueError(f"Valor de fold inválido: {fold}. Debe ser 0 o 1.")

    candidate = datetime(day.year, day.month, day.day, hour, 0, tzinfo=tz, fold=fold)
    roundtrip = candidate.astimezone(UTC).astimezone(tz)
    if roundtrip.date() != day or roundtrip.hour != hour or roundtrip.fold != fold:
        raise ValueError(
            f"La hora local {day.isoformat()} {hour:02d}:00 (fold={fold}) "
            f"no existe o no coincide en {tz.key}."
        )
    return candidate.astimezone(UTC)
