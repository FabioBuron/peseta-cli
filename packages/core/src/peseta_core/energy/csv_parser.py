"""Parser local sin PII para CSVs horarios y cuartohorarios de distribuidoras españolas."""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel, Field

from peseta_core.electricity.calendar import (
    MADRID_TZ,
    classify_energy_period,
    classify_power_period,
    hours_in_local_day,
    resolve_datadis_hour,
)
from peseta_core.electricity.errors import ElectricityError
from peseta_core.electricity.simulator import HourlyConsumptionPoint, MaximeterPeakPoint
from peseta_core.energy.power_optimizer import CsvGranularity, DistributorFormat

MAX_DISTRIBUTOR_CSV_BYTES = 25 * 1024 * 1024  # 25 MB
_MAX_PREAMBLE_SCAN_LINES = 25

_PII_HEADER_TOKENS: tuple[str, ...] = (
    "cups",
    "nif",
    "dni",
    "nie",
    "cif",
    "titular",
    "nombre",
    "apellidos",
    "direccion",
    "domicilio",
    "contrato",
    "cliente",
    "iban",
    "cuenta",
    "email",
    "correo",
    "telefono",
    "movil",
)

_DATE_FORMATS: tuple[str, ...] = ("%Y/%m/%d", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y")
_DATETIME_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
)

_DATE_EXACT_CANDIDATES: tuple[str, ...] = (
    "fecha",
    "dia",
    "date",
    "fecha_y_hora",
    "fecha_hora",
    "timestamp",
    "fec",
)
_HOUR_EXACT_CANDIDATES: tuple[str, ...] = (
    "hora",
    "hour",
    "periodo_horario",
    "tramo",
    "hora_cuartohoraria",
    "hora_intervalo",
)
_ENERGY_EXACT_CANDIDATES: tuple[str, ...] = (
    "consumo_kwh",
    "consumo",
    "ae_kwh",
    "energia_activa_kwh",
    "energia_activa",
    "energia_kwh",
    "activa_kwh",
    "consumo_wh",
    "energia_activa_wh",
    "energia_wh",
    "valor_kwh",
    "valor_wh",
    "ae_wh",
    "activa_wh",
    "consumo_energia_kwh",
)
_RANGE_TIME_RE = re.compile(
    r"^(\d{1,2}:\d{2}(?::\d{2})?)\s*[-\u2013]\s*(\d{1,2}:\d{2}(?::\d{2})?)$"
)


class DistributorCsvDataset(BaseModel):
    """Serie eléctrica normalizada desde CSV de distribuidora (sin campos PII ni CUPS)."""

    distributor: DistributorFormat
    granularity: CsvGranularity
    start_date: date
    end_date: date
    billing_days: int
    records_count: int
    points: list[HourlyConsumptionPoint]
    quarter_hourly_peaks: list[MaximeterPeakPoint] = Field(default_factory=list)
    kwh_p1: Decimal
    kwh_p2: Decimal
    kwh_p3: Decimal
    total_kwh: Decimal
    observed_max_p1_kw: Decimal
    observed_max_p2_kw: Decimal
    dst_days_handled: list[str] = Field(default_factory=list)
    pii_columns_discarded: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def validate_safe_csv_path(path: Path, *, max_bytes: int = MAX_DISTRIBUTOR_CSV_BYTES) -> Path:
    """Valida existencia, ausencia de traversal '..' y tamaño acotado antes de leer un CSV."""
    if ".." in path.parts:
        raise ElectricityError("Ruta CSV no permitida: contiene navegación relativa ('..').")
    if not path.exists():
        raise ElectricityError(f"No se encontró el archivo CSV: '{path.name}'.")
    if not path.is_file():
        raise ElectricityError(f"La ruta CSV no es un archivo regular: '{path.name}'.")
    size = path.stat().st_size
    if size <= 0:
        raise ElectricityError("El archivo CSV está vacío.")
    if size > max_bytes:
        max_mb = max_bytes // (1024 * 1024)
        raise ElectricityError(f"El archivo CSV supera el tamaño máximo permitido ({max_mb} MB).")
    return path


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


def _is_pii_header(norm_header: str) -> bool:
    """Detecta columnas personales o de identificación de punto de suministro."""
    return any(tok in norm_header for tok in _PII_HEADER_TOKENS)


def _detect_delimiter(line: str) -> str:
    """Prioriza ';' si tiene al menos tantas ocurrencias como ',' en la cabecera."""
    semi = line.count(";")
    comma = line.count(",")
    if semi > 0 and semi >= comma:
        return ";"
    if comma > 0:
        return ","
    return ";"


def _parse_decimal_flexible(raw_val: str, field_name: str) -> Decimal:
    """Convierte valores numéricos con coma o punto decimal (y miles) a Decimal >= 0."""
    cleaned = raw_val.strip().replace(" ", "").replace("\u00a0", "")
    if not cleaned:
        raise ElectricityError(f"Valor numérico vacío en columna '{field_name}'.")
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ElectricityError(f"Valor numérico inválido en '{field_name}': {raw_val!r}.") from exc
    if not value.is_finite():
        raise ElectricityError(f"Valor numérico no finito en '{field_name}': {raw_val!r}.")
    if value < Decimal("0"):
        raise ElectricityError(f"Valor negativo no esperado en '{field_name}': {raw_val!r}.")
    return value


def _parse_date(raw_val: str) -> date:
    cleaned = raw_val.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ElectricityError(f"Formato de fecha CSV no reconocido: {raw_val!r}.")


def _parse_datetime(raw_val: str) -> datetime | None:
    cleaned = raw_val.strip()
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def _match_header_index(
    norm_headers: list[str],
    candidates: tuple[str, ...],
    *,
    contains_any: tuple[str, ...] = (),
    exclude_indices: set[int] | None = None,
) -> int | None:
    excluded = exclude_indices or set()
    for cand in candidates:
        for idx, norm in enumerate(norm_headers):
            if idx in excluded or _is_pii_header(norm):
                continue
            if norm == cand:
                return idx
    for idx, norm in enumerate(norm_headers):
        if idx in excluded or _is_pii_header(norm):
            continue
        if any(token in norm for token in contains_any):
            return idx
    return None


def _find_header_line_and_delimiter(lines: list[str]) -> tuple[int, str, list[str]]:
    """Localiza la fila real de cabeceras omitiendo preámbulos de i-DE/e-distribución."""
    scan_limit = min(len(lines), _MAX_PREAMBLE_SCAN_LINES)
    for idx in range(scan_limit):
        line = lines[idx]
        delim = _detect_delimiter(line)
        cols = next(csv.reader([line], delimiter=delim), [])
        norm_cols = [_normalize_header(c) for c in cols]
        date_idx = _match_header_index(
            norm_cols,
            _DATE_EXACT_CANDIDATES,
            contains_any=("fecha", "timestamp"),
        )
        energy_idx = _match_header_index(
            norm_cols,
            _ENERGY_EXACT_CANDIDATES,
            contains_any=("consumo", "kwh", "energia_activa", "ae_", "activa"),
            exclude_indices={date_idx} if date_idx is not None else set(),
        )
        if date_idx is not None and energy_idx is not None:
            return idx, delim, cols
    raise ElectricityError(
        "El CSV eléctrico debe incluir columnas reconocibles de fecha y consumo/energía (kWh/Wh)."
    )


def _detect_distributor(norm_headers: list[str]) -> DistributorFormat:
    """Identifica heurísticamente la distribuidora española a partir de las cabeceras."""
    header_set = set(norm_headers)
    if "metodo_obtencion" in header_set:
        return "datadis"
    if "ae_kwh" in header_set or "ae_wh" in header_set:
        return "ufd"
    if any(h.startswith("energia_activa") for h in header_set) or (
        "tipo_consumo" in header_set and "consumo_kwh" in header_set
    ):
        if "periodo_horario" in header_set or "fecha_y_hora" in header_set:
            return "i_de"
        return "edistribucion"
    if any(h in header_set for h in ("consumo_wh", "energia_wh", "fecha_y_hora")):
        return "i_de"
    if any("eredes" in h or "e_redes" in h for h in header_set):
        return "eredes"
    if "consumo_kwh" in header_set or "consumo" in header_set:
        return "datadis"
    return "generic"


def _parse_hhmm(raw_time: str) -> tuple[int, int, int] | None:
    """Parsea HH:MM[:SS] o rango 'HH:MM-HH:MM' -> (day_offset, hour, minute)."""
    cleaned = raw_time.strip()
    range_match = _RANGE_TIME_RE.fullmatch(cleaned)
    if range_match is not None:
        cleaned = range_match.group(1)
    if ":" not in cleaned:
        return None
    parts = cleaned.split(":")
    if len(parts) not in (2, 3):
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError:
        return None
    if hour == 24 and minute == 0 and second == 0:
        return 1, 0, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return 0, hour, minute


def _has_quarter_hour_marker(raw_time: str) -> bool:
    range_match = _RANGE_TIME_RE.fullmatch(raw_time.strip())
    if range_match is not None:
        for grp in (range_match.group(1), range_match.group(2)):
            parsed = _parse_hhmm(grp)
            if parsed is not None and parsed[2] in (15, 30, 45):
                return True
        return False
    parsed = _parse_hhmm(raw_time)
    return parsed is not None and parsed[2] in (15, 30, 45)


def _to_utc_checked(target_day: date, hour: int, minute: int, fold: int) -> datetime:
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
            f"Marca horaria inexistente o inválida en cambio DST: "
            f"{target_day.isoformat()} {hour:02d}:{minute:02d} (fold={fold})."
        )
    return utc_dt


def _is_wh_column(energy_norm: str) -> bool:
    return (
        energy_norm.endswith("_wh") or energy_norm == "wh" or "_wh_" in energy_norm
    ) and "kwh" not in energy_norm


def parse_distributor_csv(raw: bytes | str) -> DistributorCsvDataset:
    """Parsea CSVs de distribuidoras españolas descartando de inmediato columnas PII/CUPS."""
    text = _decode_csv_input(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ElectricityError("El CSV eléctrico no contiene filas de datos.")

    header_line_idx, delimiter, raw_headers = _find_header_line_and_delimiter(lines)
    norm_headers = [_normalize_header(h) for h in raw_headers]

    # Descarte inmediato de PII: registramos solo nombres de columna normalizados.
    pii_indices: set[int] = set()
    pii_discarded: list[str] = []
    for idx, norm in enumerate(norm_headers):
        if _is_pii_header(norm):
            pii_indices.add(idx)
            if norm and norm not in pii_discarded:
                pii_discarded.append(norm)

    date_idx = _match_header_index(
        norm_headers,
        _DATE_EXACT_CANDIDATES,
        contains_any=("fecha", "timestamp"),
        exclude_indices=pii_indices,
    )
    hour_idx = _match_header_index(
        norm_headers,
        _HOUR_EXACT_CANDIDATES,
        contains_any=("hora", "tramo", "periodo_hor"),
        exclude_indices=pii_indices | ({date_idx} if date_idx is not None else set()),
    )
    energy_idx = _match_header_index(
        norm_headers,
        _ENERGY_EXACT_CANDIDATES,
        contains_any=("consumo", "kwh", "energia_activa", "ae_", "activa"),
        exclude_indices=pii_indices
        | ({date_idx} if date_idx is not None else set())
        | ({hour_idx} if hour_idx is not None else set()),
    )
    if date_idx is None or energy_idx is None:
        raise ElectricityError(
            "El CSV eléctrico debe incluir columnas válidas de fecha y consumo (kWh o Wh)."
        )

    distributor = _detect_distributor(norm_headers)
    energy_norm = norm_headers[energy_idx]
    energy_col_label = raw_headers[energy_idx].strip() or energy_norm
    is_wh = _is_wh_column(energy_norm)

    # Leemos filas por índice descartando en el acto cualquier celda de columnas PII.
    raw_records: list[tuple[str, str, Decimal]] = []
    for row in csv.reader(lines[header_line_idx + 1 :], delimiter=delimiter):
        if not row or not any(cell.strip() for cell in row):
            continue
        if max(date_idx, energy_idx, hour_idx if hour_idx is not None else 0) >= len(row):
            continue
        raw_date = row[date_idx].strip()
        raw_energy = row[energy_idx].strip()
        if not raw_date or not raw_energy:
            continue
        raw_hour = row[hour_idx].strip() if hour_idx is not None else ""
        val = _parse_decimal_flexible(raw_energy, energy_col_label)
        if is_wh:
            val = val / Decimal("1000")
        raw_records.append((raw_date, raw_hour, val))

    if not raw_records:
        raise ElectricityError("El CSV eléctrico no contiene registros de consumo válidos.")

    warnings: list[str] = []
    if is_wh:
        warnings.append("Columna de energía en vatios-hora (Wh) convertida automáticamente a kWh.")

    # Detectamos si las marcas usan HH:MM, rango o enteros (0..23 vs 1..25) y granularidad.
    has_hhmm = any(
        (":" in rh) or (":" in rd and (" " in rd or "T" in rd)) for rd, rh, _ in raw_records
    )
    has_qh_minute = any(
        _has_quarter_hour_marker(rh) if rh else _has_quarter_hour_marker(rd.split()[-1])
        for rd, rh, _ in raw_records
        if (":" in rh or ":" in rd)
    )

    records_per_day: dict[date, int] = defaultdict(int)
    parsed_int_hours: list[int] = []
    prelim_entries: list[tuple[date, str, int | None, Decimal]] = []

    for rd, rh, kwh in raw_records:
        if rh == "" and (" " in rd or "T" in rd):
            dt_naive = _parse_datetime(rd)
            if dt_naive is None:
                raise ElectricityError(f"Marca fecha/hora CSV no reconocida: {rd!r}.")
            day = dt_naive.date()
            records_per_day[day] += 1
            prelim_entries.append((day, f"{dt_naive.hour:02d}:{dt_naive.minute:02d}", None, kwh))
            if dt_naive.minute in (15, 30, 45):
                has_qh_minute = True
            has_hhmm = True
        else:
            day = _parse_date(rd)
            records_per_day[day] += 1
            int_h: int | None = None
            if rh and ":" not in rh:
                try:
                    int_h = int(rh)
                except ValueError as exc:
                    raise ElectricityError(f"Hora CSV inválida: {rh!r}.") from exc
                parsed_int_hours.append(int_h)
            elif not rh:
                raise ElectricityError("El CSV eléctrico carece de columna o valor de hora.")
            prelim_entries.append((day, rh, int_h, kwh))

    is_quarter_hourly = has_qh_minute or any(cnt > 25 for cnt in records_per_day.values())
    granularity: CsvGranularity = "quarter_hourly" if is_quarter_hourly else "hourly"

    is_zero_based = (
        not has_hhmm
        and bool(parsed_int_hours)
        and (0 in parsed_int_hours)
        and (24 not in parsed_int_hours)
        and (25 not in parsed_int_hours)
    )

    dst_days: list[str] = []
    quarter_peaks: list[MaximeterPeakPoint] = []
    hourly_buckets: dict[datetime, Decimal] = defaultdict(lambda: Decimal("0"))
    local_days_set: set[date] = set()

    if has_hhmm or is_zero_based or is_quarter_hourly:
        seen_counts: dict[tuple[date, int, int], int] = defaultdict(int)
        for day, rh, int_h, kwh in prelim_entries:
            local_days_set.add(day)
            if rh and ":" in rh:
                parsed_t = _parse_hhmm(rh)
                if parsed_t is None:
                    raise ElectricityError(f"Marca horaria CSV inválida: {rh!r}.")
                day_offset, hour, minute = parsed_t
                target_day = day + timedelta(days=day_offset)
            elif int_h is not None:
                if not 0 <= int_h <= 23:
                    raise ElectricityError(f"Hora 0-based fuera de rango en CSV: {int_h}.")
                target_day = day
                hour, minute = int_h, 0
            else:
                raise ElectricityError(f"Marca horaria CSV inválida: {rh!r}.")

            key = (target_day, hour, minute)
            occurrence = seen_counts[key]
            if occurrence > 1:
                raise ElectricityError(
                    f"Marca horaria duplicada inesperada en CSV: {target_day.isoformat()} "
                    f"{hour:02d}:{minute:02d}."
                )
            seen_counts[key] = occurrence + 1
            utc_dt = _to_utc_checked(target_day, hour, minute, fold=occurrence)

            if granularity == "quarter_hourly":
                peak_kw = (kwh * Decimal("4")).quantize(Decimal("0.001"))
                quarter_peaks.append(MaximeterPeakPoint(ts_utc=utc_dt, peak_kw=peak_kw))
                hour_utc = utc_dt.replace(minute=0, second=0, microsecond=0)
                hourly_buckets[hour_utc] += kwh
            else:
                hourly_buckets[utc_dt] += kwh
    else:
        grouped_1based: dict[date, list[tuple[int, Decimal]]] = defaultdict(list)
        for day, _, int_h, kwh in prelim_entries:
            if int_h is None:
                raise ElectricityError("Valor de hora ausente en CSV horario.")
            grouped_1based[day].append((int_h, kwh))
            local_days_set.add(day)

        for day in sorted(grouped_1based):
            day_rows = grouped_1based[day]
            expected_hours = hours_in_local_day(day, MADRID_TZ)
            hour_indices = [h for h, _ in day_rows]
            if len(expected_hours) != 24:
                dst_days.append(day.isoformat())
            if (
                len(expected_hours) == 25
                and len(day_rows) == 25
                and hour_indices == [1, 2, 3, 3, *range(4, 25)]
            ):
                warnings.append(
                    f"Día DST de otoño ({day.isoformat()}): hora 3 repetida mapeada "
                    "a fold=0 y fold=1."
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
                        f"Horas duplicadas inesperadas en CSV para {day.isoformat()}."
                    )
                try:
                    resolved_dts = [resolve_datadis_hour(day, h, MADRID_TZ) for h in hour_indices]
                except ValueError as exc:
                    raise ElectricityError(str(exc)) from exc

            for local_dt, (_, kwh) in zip(resolved_dts, day_rows, strict=True):
                hourly_buckets[local_dt.astimezone(UTC)] += kwh

    for day in sorted(local_days_set):
        day_iso = day.isoformat()
        if len(hours_in_local_day(day, MADRID_TZ)) != 24 and day_iso not in dst_days:
            dst_days.append(day_iso)

    points = [
        HourlyConsumptionPoint(ts_utc=ts, kwh=hourly_buckets[ts]) for ts in sorted(hourly_buckets)
    ]
    quarter_peaks.sort(key=lambda p: p.ts_utc)

    kwh_p1 = Decimal("0")
    kwh_p2 = Decimal("0")
    kwh_p3 = Decimal("0")
    for pt in points:
        period = classify_energy_period(pt.ts_utc)
        if period == "P1":
            kwh_p1 += pt.kwh
        elif period == "P2":
            kwh_p2 += pt.kwh
        else:
            kwh_p3 += pt.kwh
    total_kwh = kwh_p1 + kwh_p2 + kwh_p3

    if granularity == "quarter_hourly" and quarter_peaks:
        obs_p1 = max(
            (p.peak_kw for p in quarter_peaks if classify_power_period(p.ts_utc) == "P1"),
            default=Decimal("0"),
        )
        obs_p2 = max(
            (p.peak_kw for p in quarter_peaks if classify_power_period(p.ts_utc) == "P2"),
            default=Decimal("0"),
        )
    else:
        obs_p1 = max(
            (p.kwh for p in points if classify_power_period(p.ts_utc) == "P1"),
            default=Decimal("0"),
        )
        obs_p2 = max(
            (p.kwh for p in points if classify_power_period(p.ts_utc) == "P2"),
            default=Decimal("0"),
        )

    start_d = min(local_days_set)
    end_d = max(local_days_set)
    billing_days = (end_d - start_d).days + 1

    return DistributorCsvDataset(
        distributor=distributor,
        granularity=granularity,
        start_date=start_d,
        end_date=end_d,
        billing_days=billing_days,
        records_count=len(raw_records),
        points=points,
        quarter_hourly_peaks=quarter_peaks,
        kwh_p1=kwh_p1,
        kwh_p2=kwh_p2,
        kwh_p3=kwh_p3,
        total_kwh=total_kwh,
        observed_max_p1_kw=obs_p1,
        observed_max_p2_kw=obs_p2,
        dst_days_handled=sorted(dst_days),
        pii_columns_discarded=pii_discarded,
        warnings=list(dict.fromkeys(warnings)),
    )


def read_distributor_csv(
    path: Path,
    *,
    max_bytes: int = MAX_DISTRIBUTOR_CSV_BYTES,
) -> DistributorCsvDataset:
    """Valida seguridad de la ruta y parsea un CSV eléctrico desde disco sin PII."""
    safe_path = validate_safe_csv_path(path, max_bytes=max_bytes)
    return parse_distributor_csv(safe_path.read_bytes())
