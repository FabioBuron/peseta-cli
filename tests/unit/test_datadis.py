"""Tests unitarios de parsers puros para CSV horarios y de maxímetro de Datadis."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from peseta_core.electricity import (
    ElectricityError,
    parse_datadis_hourly_csv,
    parse_datadis_maximeter_csv,
    read_datadis_hourly_csv,
    read_datadis_maximeter_csv,
)

pytestmark = pytest.mark.unit

DATADIS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "datadis"


def test_datadis_hourly_bom_semicolon_comma_and_dst() -> None:
    """Parsea UTF-8 BOM, ';', comas decimales y días DST de 23h y 25h (72 horas)."""
    ds = read_datadis_hourly_csv(DATADIS_DIR / "sample_hourly_normal_and_dst.csv")
    assert ds.cups == "ES0021000000000101YY"
    assert ds.cups_masked == "ES00...01YY"
    assert len(ds.points) == 72
    assert ds.total_kwh > Decimal("0")

    # El 2024-10-27 debe contener tanto 00:00Z (fold=0) como 01:00Z (fold=1)
    oct27_utc = [p.ts_utc for p in ds.points if p.ts_utc.date().isoformat() == "2024-10-27"]
    assert datetime(2024, 10, 27, 0, 0, tzinfo=UTC) in oct27_utc
    assert datetime(2024, 10, 27, 1, 0, tzinfo=UTC) in oct27_utc


def test_datadis_hourly_latin1_and_repeated_hour3_convention() -> None:
    """Soporta codificación Latin-1 y la convención alternativa de hora 3 repetida en DST."""
    ds_latin = read_datadis_hourly_csv(DATADIS_DIR / "sample_hourly_latin1.csv")
    assert len(ds_latin.points) == 24
    assert ds_latin.start_date.isoformat() == "2025-02-11"

    # Convención distribuidora: 25 filas con hora 3 repetida dos veces el 2024-10-27
    rows = ["CUPS;Fecha;Hora;Consumo_kWh"]
    hours = [1, 2, 3, 3, *range(4, 25)]
    for h in hours:
        rows.append(f"ES0021000000000101YY;2024/10/27;{h};0,500")
    ds_alt = parse_datadis_hourly_csv("\n".join(rows))
    assert len(ds_alt.points) == 25
    assert ds_alt.total_kwh == Decimal("12.500")
    assert any("fold=0 y fold=1" in w for w in ds_alt.warnings)


def test_datadis_hourly_rejects_out_of_range_hour_on_spring_dst() -> None:
    """Rechaza hora 24 en el día DST de primavera (23h)."""
    rows = ["CUPS;Fecha;Hora;Consumo_kWh"]
    for h in range(1, 25):
        rows.append(f"ES0021000000000101YY;2024/03/31;{h};0,400")
    with pytest.raises(ElectricityError):
        parse_datadis_hourly_csv("\n".join(rows))


def test_datadis_maximeter_csv_p1_p2_and_watts_conversion() -> None:
    """Parsea maxímetro cuartohorario en kW y conversión automática desde W."""
    ds = read_datadis_maximeter_csv(DATADIS_DIR / "sample_maximeter.csv")
    assert len(ds.peaks) == 5
    assert ds.max_p1_kw == Decimal("3.820")
    assert ds.max_p2_kw == Decimal("3.600")  # Pico del sábado cuenta como P2

    watts_csv = (
        "CUPS;Fecha;Hora;Valor (W)\n"
        "ES0021000000000101YY;2025/02/11;12:00;3500\n"
        "ES0021000000000101YY;2025/02/11;04:00;2200\n"
    )
    ds_w = parse_datadis_maximeter_csv(watts_csv)
    assert ds_w.max_p1_kw == Decimal("3.5")
    assert ds_w.max_p2_kw == Decimal("2.2")
    assert any("vatios" in w for w in ds_w.warnings)
