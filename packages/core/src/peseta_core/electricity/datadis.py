"""Parsers puros para archivos CSV horarios y de maxímetro exportados desde Datadis."""

import csv
import unicodedata
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import (
    MADRID_TZ,
    classify_power_period,
    hours_in_local_day,
    resolve_datadis_hour,
)
from peseta_core.electricity.errors import ElectricityError
from peseta_core.electricity.simulator import HourlyConsumptionPoint, MaximeterPeakPoint
from peseta_core.privacy.validators import is_valid_cups, normalize_identifier

_DATE_FORMATS = ("%Y/%m/%d", "%d/%m/%Y", "%Y-%m-%d")


class DatadisHourlyDataset(BaseModel):
    """Serie horaria de consumo kWh normalizada a UTC desde CSV de Datadis."""

    cups: str | None = None
    start_date: date
    end_date: date
    points: list[HourlyConsumptionPoint]
    total_kwh: Decimal
    warnings: list[str] = Field(default_factory=list)

    @property
    def cups_masked(self) -> str | None:
        """Devuelve el CUPS enmascarado para salidas seguras sin PII completa."""
        if self.cups is None or len(self.cups) <= 8:
            return None if self.cups is None else "***"
        return f"{self.cups[:4]}...{self.cups[-4:]}"


class DatadisMaximeterDataset(BaseModel):
    """Serie cuartohoraria de potencia máxima (kW) normalizada a UTC desde Datadis."""

    cups: str | None = None
    start_date: date
    end_date: date
    peaks: list[MaximeterPeakPoint]
    max_p1_kw: Decimal
    max_p2_kw: Decimal
    warnings: list[str] = Field(default_factory=list)

    @property
    def cups_masked(self) -> str | None:
        """Devuelve el CUPS enmascarado para salidas seguras sin PII completa."""
        if self.cups is None or len(self.cups) <= 8:
            return None if self.cups is None else "***"
        return f"{self.cups[:4]}...{self.cups[-4:]}"


def _decode_csv_input(raw: bytes | str) -> str:
    """Decodifica UTF-8 con BOM o cae limpiamente a Latin-1."""
    if isinstance(raw, str):
        return raw.lstrip("\ufeff")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _normalize_header(name: str) -> str:
    """Normaliza cabeceras CSV eliminando tildes, paréntesis y mayúsculas."""
    nfkd = unicodedata.normalize("NFKD", name.strip().lower())
    ascii_text = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in ascii_text)
    return "_".join(part for part in cleaned.split("_") if part)


def _detect_delimiter(first_line: str) -> str:
    """Prioriza ';' (estándar Datadis) o usa ',' si es el separador de columnas."""
    if ";" in first_line:
        return ";"
    if "," in first_line:
        return ","
    return ";"


def _parse_decimal_comma(raw_val: str, field_name: str) -> Decimal:
    """Convierte cadenas con coma o punto decimal a Decimal estricto."""
    cleaned = raw_val.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        raise ElectricityError(f"Valor numérico vacío en columna '{field_name}'.")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ElectricityError(f"Valor numérico inválido en '{field_name}': {raw_val!r}.") from exc
    if value < Decimal("0"):
        raise ElectricityError(f"Valor negativo no esperado en '{field_name}': {raw_val!r}.")
    return value


def _parse_datadis_date(raw_val: str) -> date:
    """Parsea fechas habituales de exportación de Datadis."""
    cleaned = raw_val.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ElectricityError(f"Formato de fecha Datadis no reconocido: {raw_val!r}.")


def _prepare_csv_rows(
    raw: bytes | str,
) -> tuple[list[str], list[dict[str, str]], dict[str, str]]:
    """Prepara cabeceras normalizadas y filas no vacías desde bytes o texto."""
    text = _decode_csv_input(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ElectricityError("El CSV de Datadis no contiene filas de datos.")

    delimiter = _detect_delimiter(lines[0])
    reader = csv.DictReader(lines, delimiter=delimiter)
    if reader.fieldnames is None:
        raise ElectricityError("El CSV de Datadis carece de cabecera.")

    header_map = {_normalize_header(col): col for col in reader.fieldnames if col is not None}
    rows = list(reader)
    if not rows:
        raise ElectricityError("El CSV de Datadis no contiene registros.")
    return list(header_map.keys()), rows, header_map


def _find_column(
    normalized_headers: list[str],
    header_map: dict[str, str],
    candidates: tuple[str, ...],
    *,
    contains_any: tuple[str, ...] = (),
) -> tuple[str, str] | None:
    """Busca una columna por coincidencia exacta o subcadena en cabecera normalizada."""
    for cand in candidates:
        if cand in header_map:
            return cand, header_map[cand]
    for norm in normalized_headers:
        if any(token in norm for token in contains_any):
            return norm, header_map[norm]
    return None


def _extract_cups(rows: list[dict[str, str]], cups_col: str | None) -> str | None:
    """Extrae y valida el primer CUPS no vacío del CSV si existe columna CUPS."""
    if cups_col is None:
        return None
    for row in rows:
        raw_cups = (row.get(cups_col) or "").strip()
        if raw_cups:
            norm = normalize_identifier(raw_cups)
            if not is_valid_cups(norm):
                raise ElectricityError(f"CUPS inválido en CSV de Datadis: {raw_cups!r}.")
            return norm
    return None


def _parse_hour_index(raw_hour: str) -> int:
    """Convierte campo Hora ('1'..'25' o '01:00') en entero 1-based."""
    cleaned = raw_hour.strip()
    if ":" in cleaned:
        hh_part = cleaned.split(":", maxsplit=1)[0]
        try:
            hh = int(hh_part)
        except ValueError as exc:
            raise ElectricityError(f"Hora Datadis inválida: {raw_hour!r}.") from exc
        return hh if hh > 0 else 24
    try:
        return int(cleaned)
    except ValueError as exc:
        raise ElectricityError(f"Hora Datadis inválida: {raw_hour!r}.") from exc


def parse_datadis_hourly_csv(raw: bytes | str) -> DatadisHourlyDataset:
    """Parsea un CSV horario de Datadis (kWh/Wh) con manejo explícito de días DST."""
    norm_headers, rows, header_map = _prepare_csv_rows(raw)
    date_match = _find_column(norm_headers, header_map, ("fecha", "date"))
    hour_match = _find_column(norm_headers, header_map, ("hora", "hour"), contains_any=("hora",))
    energy_match = _find_column(
        norm_headers,
        header_map,
        ("consumo_kwh", "ae_kwh", "consumo", "energia_kwh", "consumo_wh"),
        contains_any=("consumo", "kwh", "ae_"),
    )
    cups_match = _find_column(norm_headers, header_map, ("cups",))

    if date_match is None or hour_match is None or energy_match is None:
        raise ElectricityError(
            "El CSV horario de Datadis debe incluir columnas de fecha, hora y consumo."
        )

    date_col = date_match[1]
    hour_col = hour_match[1]
    energy_norm, energy_col = energy_match
    is_wh = energy_norm.endswith("_wh") and not energy_norm.endswith("_kwh")
    cups = _extract_cups(rows, cups_match[1] if cups_match else None)

    grouped: dict[date, list[tuple[int, Decimal]]] = defaultdict(list)
    for row in rows:
        day = _parse_datadis_date(row.get(date_col) or "")
        hour_idx = _parse_hour_index(row.get(hour_col) or "")
        kwh = _parse_decimal_comma(row.get(energy_col) or "", energy_col)
        if is_wh:
            kwh = kwh / Decimal("1000")
        grouped[day].append((hour_idx, kwh))

    warnings: list[str] = []
    points: list[HourlyConsumptionPoint] = []
    total_kwh = Decimal("0")

    for day in sorted(grouped):
        day_rows = grouped[day]
        expected_hours = hours_in_local_day(day, MADRID_TZ)
        hour_indices = [h for h, _ in day_rows]

        if (
            len(expected_hours) == 25
            and len(day_rows) == 25
            and hour_indices == [1, 2, 3, 3, *range(4, 25)]
        ):
            warnings.append(
                f"Día DST de otoño ({day.isoformat()}): hora 3 repetida mapeada a fold=0 y fold=1."
            )
            resolved_dts = expected_hours
        elif (
            len(expected_hours) == 23
            and len(day_rows) == 23
            and hour_indices == [1, 2, *range(4, 25)]
        ):
            warnings.append(
                f"Día DST de primavera ({day.isoformat()}): salto de hora 3 normalizado a 23h."
            )
            resolved_dts = expected_hours
        else:
            if len(hour_indices) != len(set(hour_indices)):
                raise ElectricityError(
                    f"Horas duplicadas inesperadas en Datadis para {day.isoformat()}."
                )
            try:
                resolved_dts = [resolve_datadis_hour(day, idx, MADRID_TZ) for idx in hour_indices]
            except ValueError as exc:
                raise ElectricityError(str(exc)) from exc

        for local_dt, (_, kwh) in zip(resolved_dts, day_rows, strict=True):
            points.append(
                HourlyConsumptionPoint(ts_utc=local_dt.astimezone(UTC), kwh=kwh),
            )
            total_kwh += kwh

    points.sort(key=lambda p: p.ts_utc)
    days_sorted = sorted(grouped)
    return DatadisHourlyDataset(
        cups=cups,
        start_date=days_sorted[0],
        end_date=days_sorted[-1],
        points=points,
        total_kwh=total_kwh,
        warnings=warnings,
    )


def _parse_hhmm(raw_time: str) -> tuple[int, int, int]:
    """Parsea HH:MM o HH:MM:SS y detecta la convención '24:00' de fin de día."""
    cleaned = raw_time.strip()
    parts = cleaned.split(":")
    if len(parts) not in (2, 3):
        raise ElectricityError(f"Marca horaria de maxímetro inválida: {raw_time!r}.")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError as exc:
        raise ElectricityError(f"Marca horaria de maxímetro inválida: {raw_time!r}.") from exc

    if hour == 24 and minute == 0 and second == 0:
        return 1, 0, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise ElectricityError(f"Marca horaria de maxímetro fuera de rango: {raw_time!r}.")
    return 0, hour, minute


def parse_datadis_maximeter_csv(raw: bytes | str) -> DatadisMaximeterDataset:
    """Parsea un CSV cuartohorario de maxímetro de Datadis (kW o W)."""
    norm_headers, rows, header_map = _prepare_csv_rows(raw)
    date_match = _find_column(norm_headers, header_map, ("fecha", "date"))
    time_match = _find_column(
        norm_headers,
        header_map,
        ("hora", "hora_cuartohoraria", "time"),
        contains_any=("hora",),
    )
    power_match = _find_column(
        norm_headers,
        header_map,
        ("potencia_maxima_kw", "potencia_kw", "valor_kw", "potencia_w", "valor_w"),
        contains_any=("potencia", "maxima", "valor"),
    )
    cups_match = _find_column(norm_headers, header_map, ("cups",))

    if date_match is None or time_match is None or power_match is None:
        raise ElectricityError(
            "El CSV de maxímetro de Datadis debe incluir fecha, hora y potencia."
        )

    date_col = date_match[1]
    time_col = time_match[1]
    power_norm, power_col = power_match
    is_watts = power_norm.endswith("_w") and not power_norm.endswith("_kw")
    cups = _extract_cups(rows, cups_match[1] if cups_match else None)

    seen_counts: dict[tuple[date, int, int], int] = defaultdict(int)
    peaks: list[MaximeterPeakPoint] = []
    local_dates: list[date] = []
    warnings: list[str] = []

    for row in rows:
        base_day = _parse_datadis_date(row.get(date_col) or "")
        day_offset, hour, minute = _parse_hhmm(row.get(time_col) or "")
        target_day = base_day + timedelta(days=day_offset)
        key = (target_day, hour, minute)
        occurrence = seen_counts[key]
        if occurrence > 1:
            raise ElectricityError(
                f"Marca cuartohoraria duplicada más de dos veces: {target_day.isoformat()} "
                f"{hour:02d}:{minute:02d}."
            )
        seen_counts[key] = occurrence + 1
        fold = occurrence

        local_dt = datetime(
            target_day.year,
            target_day.month,
            target_day.day,
            hour,
            minute,
            tzinfo=MADRID_TZ,
            fold=fold,
        )
        utc_dt = local_dt.astimezone(UTC)
        roundtrip = utc_dt.astimezone(MADRID_TZ)
        if roundtrip.hour != hour or roundtrip.minute != minute or roundtrip.fold != fold:
            raise ElectricityError(
                f"Marca cuartohoraria inexistente o inválida en DST: "
                f"{target_day.isoformat()} {hour:02d}:{minute:02d} (fold={fold})."
            )

        kw = _parse_decimal_comma(row.get(power_col) or "", power_col)
        if is_watts:
            kw = kw / Decimal("1000")

        peaks.append(MaximeterPeakPoint(ts_utc=utc_dt, peak_kw=kw))
        local_dates.append(base_day)

    if is_watts:
        warnings.append("Columna de maxímetro en vatios (W) convertida automáticamente a kW.")

    peaks.sort(key=lambda p: p.ts_utc)
    max_p1 = max(
        (p.peak_kw for p in peaks if classify_power_period(p.ts_utc) == "P1"),
        default=Decimal("0"),
    )
    max_p2 = max(
        (p.peak_kw for p in peaks if classify_power_period(p.ts_utc) == "P2"),
        default=Decimal("0"),
    )

    return DatadisMaximeterDataset(
        cups=cups,
        start_date=min(local_dates),
        end_date=max(local_dates),
        peaks=peaks,
        max_p1_kw=max_p1,
        max_p2_kw=max_p2,
        warnings=warnings,
    )


def read_datadis_hourly_csv(path: Path) -> DatadisHourlyDataset:
    """Lee un fichero CSV horario de Datadis desde disco y lo parsea."""
    return parse_datadis_hourly_csv(path.read_bytes())


def read_datadis_maximeter_csv(path: Path) -> DatadisMaximeterDataset:
    """Lee un fichero CSV de maxímetro de Datadis desde disco y lo parsea."""
    return parse_datadis_maximeter_csv(path.read_bytes())
