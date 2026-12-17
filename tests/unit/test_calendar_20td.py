"""Tests unitarios del calendario tarifario 2.0TD, festivos y cambios de hora DST."""

from datetime import UTC, date, datetime

import pytest

from peseta_core.electricity.calendar import (
    MADRID_TZ,
    classify_energy_period,
    classify_power_period,
    good_friday,
    hours_in_local_day,
    is_all_day_p3,
    is_national_holiday_20td,
    local_hour_to_utc,
    national_holidays_spain,
    resolve_datadis_hour,
)

pytestmark = pytest.mark.unit


def test_weekday_energy_and_power_periods() -> None:
    """Verifica todas las franjas horarias de un día laborable no festivo."""
    # Martes 2025-02-11 (laborable)
    expected_energy = {
        0: "P3",
        7: "P3",
        8: "P2",
        9: "P2",
        10: "P1",
        13: "P1",
        14: "P2",
        17: "P2",
        18: "P1",
        21: "P1",
        22: "P2",
        23: "P2",
    }
    for hour, period in expected_energy.items():
        dt = datetime(2025, 2, 11, hour, 0, tzinfo=MADRID_TZ)
        assert classify_energy_period(dt) == period
        expected_power = "P2" if hour < 8 else "P1"
        assert classify_power_period(dt) == expected_power


def test_weekends_and_fixed_national_holidays_are_p3_24h() -> None:
    """Fines de semana y festivos nacionales fijos son P3 energía y P2 potencia las 24h."""
    # Sábado, domingo y festivos fijos en días laborables
    for day in (
        date(2025, 2, 15),  # Sábado
        date(2025, 2, 16),  # Domingo
        date(2025, 1, 1),  # Año Nuevo
        date(2025, 1, 6),  # Reyes
        date(2025, 5, 1),  # Día del Trabajo
        date(2025, 8, 15),  # Asunción
        date(2025, 10, 12),  # Fiesta Nacional
        date(2025, 11, 1),  # Todos los Santos
        date(2025, 12, 6),  # Constitución
        date(2025, 12, 8),  # Inmaculada
        date(2025, 12, 25),  # Navidad
    ):
        assert is_all_day_p3(day)
        for hour in (0, 11, 19, 23):
            dt = datetime(day.year, day.month, day.day, hour, 0, tzinfo=MADRID_TZ)
            assert classify_energy_period(dt) == "P3"
            assert classify_power_period(dt) == "P2"


def test_good_friday_dynamic_calculation() -> None:
    """Calcula Viernes Santo: por defecto laborable (Circular 3/2020), P3 solo con flag."""
    expected = {
        2024: date(2024, 3, 29),
        2025: date(2025, 4, 18),
        2026: date(2026, 4, 3),
        2027: date(2027, 3, 26),
    }
    for year, gf_date in expected.items():
        assert good_friday(year) == gf_date
        assert len(national_holidays_spain(year)) == 9
        assert not is_national_holiday_20td(gf_date)
        dt = datetime(year, gf_date.month, gf_date.day, 12, 0, tzinfo=MADRID_TZ)
        assert classify_energy_period(dt) == "P1"
        assert classify_power_period(dt) == "P1"

        # Con include_good_friday=True pasa a tratarse como festivo P3 24h
        assert len(national_holidays_spain(year, include_good_friday=True)) == 10
        assert is_national_holiday_20td(gf_date, include_good_friday=True)
        assert classify_energy_period(dt, include_good_friday=True) == "P3"
        assert classify_power_period(dt, include_good_friday=True) == "P2"


def test_naive_datetime_rejected() -> None:
    """Rechaza datetimes naive sin zona horaria."""
    naive = datetime(2025, 2, 11, 12, 0)
    with pytest.raises(ValueError):
        classify_energy_period(naive)
    with pytest.raises(ValueError):
        classify_power_period(naive)


def test_dst_spring_forward_23_hours() -> None:
    """El último domingo de marzo tiene exactamente 23 horas y rechaza las 02:00."""
    spring_day = date(2024, 3, 31)
    hours = hours_in_local_day(spring_day)
    assert len(hours) == 23
    assert [h.hour for h in hours[:4]] == [0, 1, 3, 4]

    # Índice 23 es válido (23:00+02:00); índice 24 debe fallar
    assert resolve_datadis_hour(spring_day, 23).hour == 23
    with pytest.raises(ValueError):
        resolve_datadis_hour(spring_day, 24)

    # 02:00 no existe en Europa/Madrid ese día
    with pytest.raises(ValueError):
        local_hour_to_utc(spring_day, 2)


def test_dst_fall_back_25_hours_with_folds() -> None:
    """El último domingo de octubre tiene 25 horas distinguiendo fold=0 y fold=1."""
    autumn_day = date(2024, 10, 27)
    hours = hours_in_local_day(autumn_day)
    assert len(hours) == 25

    h3 = resolve_datadis_hour(autumn_day, 3)  # 02:00+02:00 (fold=0)
    h4 = resolve_datadis_hour(autumn_day, 4)  # 02:00+01:00 (fold=1)
    assert h3.hour == 2 and h3.fold == 0
    assert h4.hour == 2 and h4.fold == 1
    assert h3.astimezone(UTC) == datetime(2024, 10, 27, 0, 0, tzinfo=UTC)
    assert h4.astimezone(UTC) == datetime(2024, 10, 27, 1, 0, tzinfo=UTC)

    assert local_hour_to_utc(autumn_day, 2, fold=0) == datetime(2024, 10, 27, 0, 0, tzinfo=UTC)
    assert local_hour_to_utc(autumn_day, 2, fold=1) == datetime(2024, 10, 27, 1, 0, tzinfo=UTC)
    # Domingo completo en P3 incluso en las horas repetidas
    assert classify_energy_period(h3) == "P3"
    assert classify_energy_period(h4) == "P3"
