"""Suite determinista de Chaos Testing, Fuzzing y recuperación/concurrencia SQLite."""

from __future__ import annotations

import os
import random
import stat
import subprocess
import sys
import threading
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.maps_resolver import resolve_short_maps_url
from peseta_cli.storage.db import LocalDatabase
from peseta_core.electricity.errors import ElectricityError
from peseta_core.energy.csv_parser import parse_distributor_csv
from peseta_core.fuel import (
    FuelError,
    GeoPoint,
    MapUrlParseError,
    StationCandidate,
    optimize_fuel_multistop,
    optimize_fuel_stops,
    parse_brand_discounts,
    parse_google_maps_url,
)
from peseta_core.insurance import CancellationLetterInput, generate_cancellation_letter
from peseta_core.mortgage import (
    BonusProductInput,
    MortgageError,
    analyze_mortgage_bonuses,
    simulate_mortgage_prepayment,
)
from peseta_core.privacy import assert_no_pii


def _build_csv_fuzz_cases() -> list[tuple[str, bytes]]:
    rng = random.Random(2026071)
    cases: list[tuple[str, bytes]] = [
        ("empty", b""),
        ("bom_utf8", "\ufeffFecha;Hora;Consumo_kWh\n2026-01-10;1;0,50\n".encode("utf-8")),
        ("latin1_accent", "Fecha;Hora;Energía_Activa_kWh\n10/01/2026;1;0,75\n".encode("latin-1")),
        (
            "cp1252_euro",
            (
                "CUPS;Fecha;Hora;Consumo_kWh;Titular\n"
                "ES0021000000000000AA;10/01/2026;1;0,8;Nombre Falso €\n"
            ).encode("cp1252"),
        ),
        ("tab_sep", b"Fecha\tHora\tConsumo_kWh\n2026-01-10\t1\t0.42\n"),
        ("comma_sep", b"Fecha,Hora,Consumo_kWh\n2026-01-10,1,0.42\n"),
        (
            "mixed_blank_rows",
            b"\n\nFecha;Hora;Consumo_kWh\n\n2026-01-10;1;0,3\n;;\n2026-01-10;2;0,4\n\n",
        ),
        (
            "dst_spring_23h",
            (
                "Fecha;Hora;Consumo_kWh\n" + "".join(f"2026-03-29;{h};0,2\n" for h in range(1, 24))
            ).encode(),
        ),
        (
            "dst_spring_24h_bad",
            (
                "Fecha;Hora;Consumo_kWh\n" + "".join(f"2026-03-29;{h};0,2\n" for h in range(1, 25))
            ).encode(),
        ),
        (
            "dst_autumn_25h",
            (
                "Fecha;Hora;Consumo_kWh\n" + "".join(f"2026-10-25;{h};0,3\n" for h in range(1, 26))
            ).encode(),
        ),
        (
            "hours_0_to_23",
            (
                "Fecha;Hora;Consumo_kWh\n" + "".join(f"2026-02-01;{h};0,25\n" for h in range(0, 24))
            ).encode(),
        ),
        (
            "hours_1_to_24",
            (
                "Fecha;Hora;Consumo_kWh\n" + "".join(f"2026-02-01;{h};0,25\n" for h in range(1, 25))
            ).encode(),
        ),
        ("formula_cmd", b"CUPS;Fecha;Hora;Consumo_kWh\n=CMD|' /C calc'!A0;2026-01-10;1;0,5\n"),
        ("formula_plus", b"Fecha;Hora;Consumo_kWh;NIF\n2026-01-10;1;+2+3;12345678Z\n"),
        (
            "formula_at",
            b"Fecha;Hora;Consumo_kWh;IBAN;Email\n2026-01-10;1;@SUM(1,2);ES9121000418450200051332;user@example.com\n",
        ),
        ("dot_thousands_eu", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;1.234,56\n"),
        ("us_thousands", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;1,234.56\n"),
        ("negative_kwh", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;-0,5\n"),
        ("wh_units", b"Fecha;Hora;Consumo_Wh\n2026-01-10;1;500\n"),
        ("range_time", b"Fecha;Hora;Consumo_kWh\n2026-01-10;00:00-01:00;0,5\n"),
        (
            "preamble_junk",
            (
                b"Informe falso\nTitular: Juan\nCUPS: ES0021000000000000AA\n\n"
                b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;0,5\n"
            ),
        ),
        ("invalid_binary", bytes(range(0, 256))),
        ("only_headers", b"Fecha;Hora;Consumo_kWh\n"),
        ("missing_cols", b"Foo;Bar;Baz\n1;2;3\n"),
        ("bad_date", b"Fecha;Hora;Consumo_kWh\n99/99/9999;1;0,5\n"),
        ("bad_hour_26", b"Fecha;Hora;Consumo_kWh\n2026-01-10;26;0,5\n"),
        ("nan_kwh", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;NaN\n"),
        ("inf_kwh", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;Infinity\n"),
        ("huge_kwh", b"Fecha;Hora;Consumo_kWh\n2026-01-10;1;9999999999\n"),
        ("truncated_quotes", b'Fecha;Hora;Consumo_kWh\n"2026-01-10;1;0,5'),
    ]
    # 15+ casos aleatorios deterministas adicionales (total >= 45)
    seps = [";", ",", "\t"]
    for i in range(15):
        sep = rng.choice(seps)
        day = rng.randint(1, 28)
        hour = rng.randint(0, 25)
        val = rng.choice(["0,12", "1.5", "", "abc", "=1+1", "999.9", "0,000"])
        pii_col = rng.choice(["CUPS", "DNI", "IBAN", "Correo_Electronico", "Telefono"])
        raw = (
            f"{pii_col}{sep}Fecha{sep}Hora{sep}Consumo_kWh\n"
            f"ES0021000000000000AA{sep}2026-05-{day:02d}{sep}{hour}{sep}{val}\n"
        ).encode()
        cases.append((f"rand_{i}", raw))
    return cases


def test_chaos_csv_parser_45_cases_no_unhandled_crashes_or_pii() -> None:
    cases = _build_csv_fuzz_cases()
    assert len(cases) >= 45
    for name, payload in cases:
        try:
            ds = parse_distributor_csv(payload)
        except (ElectricityError, ValueError):
            continue
        dump = ds.model_dump_json()
        assert "ES0021000000000000AA" not in dump, f"CUPS leaked in {name}"
        assert "12345678Z" not in dump, f"NIF leaked in {name}"
        assert "ES9121000418450200051332" not in dump, f"IBAN leaked in {name}"
        assert "user@example.com" not in dump, f"email leaked in {name}"
        assert_no_pii(dump, context=f"csv_fuzz:{name}")


def _build_adversarial_maps_urls() -> list[tuple[str, bool]]:
    """Devuelve (url, must_reject) con >= 42 casos adversarios SSRF/parser."""
    bad = [
        "http://www.google.com/maps/dir/Madrid/Valencia",
        "http://127.0.0.1/maps/dir/a/b",
        "https://127.0.0.1/maps/dir/a/b",
        "https://[::1]/maps/dir/a/b",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/maps/dir/a/b",
        "https://192.168.1.1/maps/dir/a/b",
        "https://localhost/maps/dir/a/b",
        "https://maps.app.goo.gl@evil.example/dir/a/b",
        "https://user:pass@www.google.com/maps/dir/a/b",
        "https://evil.example/https://maps.app.goo.gl/abc",
        "https://evil.example/maps.app.goo.gl/abc",
        "https://www.google.com.evil.example/maps/dir/a/b",
        "https://xn--ggle-55da.com/maps/dir/a/b",
        "https://www.google.com:8443/maps/dir/a/b",
        "https://www.google.com:80/maps/dir/a/b",
        "file:///etc/passwd",
        "ftp://www.google.com/maps/dir/a/b",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://evil.example/maps",
        "https://maps.app.goo.gl\\@evil.example/abc",
        "https://www.google.com/maps/dir/",
        "https://consent.google.com/m?continue=https://evil.example/x",
        "https://consent.google.com/m?continue=http://127.0.0.1/",
        "https://consent.google.com/m?continue=file:///etc/passwd",
        "",
        "   ",
        "not-a-url-at-all",
        "https://0.0.0.0/maps/dir/a/b",
        "https://2130706433/maps/dir/a/b",
        "https://0x7f000001/maps/dir/a/b",
        "https://maps.google.com.attacker.test/maps/dir/a/b",
        "https://www.google.es@attacker.test/maps",
        "https://goo.gl/other/notmaps",
    ]
    good_or_handled = [
        ("https://www.google.com/maps/dir/Palencia/M%C3%A1laga?avoid=tolls", False),
        ("https://www.google.com/maps/dir//Aranda+de+Duero", False),
        ("https://www.google.com/maps/dir/Le%C3%B3n/A+Coru%C3%B1a+(Centro)", False),
        ("https://www.google.com/maps/dir/40.4168,-3.7038/39.4699,-0.3763", False),
        ("https://www.google.com/maps/dir/Madrid/Valencia/data=!4m2!4m1!3e0!2m", False),
        ("https://www.google.com/maps/dir/C%C3%B3rdoba+%F0%9F%9A%97/Sevilla", False),
        ("https://www.google.com/maps/dir/a/b/data=!4m99!1m5!8m2!3d999!4d999", False),
    ]
    return [(u, True) for u in bad] + good_or_handled


def test_chaos_maps_urls_ssrf_and_redirect_loops() -> None:
    cases = _build_adversarial_maps_urls()
    assert len(cases) >= 42
    for url, must_reject in cases:
        if must_reject:
            with pytest.raises(MapUrlParseError):
                parse_google_maps_url(url)
        else:
            parsed = parse_google_maps_url(url)
            assert_no_pii(parsed.model_dump_json(), context="maps_fuzz")

    # Bucle infinito de 302 (> 5 saltos) rechazado limpiamente.
    with (
        httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    302, headers={"Location": "https://maps.app.goo.gl/loop"}, request=r
                )
            )
        ) as loop_client,
        pytest.raises(MapUrlParseError, match="redirecciones"),
    ):
        resolve_short_maps_url("https://maps.app.goo.gl/start", http_client=loop_client)

    # Redirección hacia file:// rechazada limpiamente.
    with (
        httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(302, headers={"Location": "file:///etc/passwd"}, request=r)
            )
        ) as file_client,
        pytest.raises(MapUrlParseError),
    ):
        resolve_short_maps_url("https://maps.app.goo.gl/start", http_client=file_client)


def test_chaos_optimizers_boundaries_and_1000_station_dp() -> None:
    origin = GeoPoint(lat=40.4168, lon=-3.7038, label="Madrid")
    dest = GeoPoint(lat=36.7213, lon=-4.4214, label="Málaga")

    # 1. Viaje 1500 km con depósito diminuto e insuficiente -> FuelError limpio.
    tiny_station = StationCandidate(
        station_id="s-0",
        rotulo="SOLO UNA",
        municipality="Centro",
        province="Madrid",
        lat=40.4,
        lon=-3.7,
        price_eur_l=Decimal("1.500"),
        distance_from_origin_km=Decimal("5"),
        route_progress=Decimal("0.01"),
        extra_km=Decimal("1.0"),
        extra_min=Decimal("1.0"),
    )
    with pytest.raises(FuelError):
        optimize_fuel_multistop(
            origin=origin,
            destination=dest,
            fuel_type="G95E5",
            base_distance_km=Decimal("1500"),
            base_duration_min=Decimal("900"),
            tank_capacity_l=Decimal("5"),
            consumption_l_per_100km=Decimal("10"),
            initial_fuel_pct=Decimal("50"),
            candidates=[tiny_station],
        )

    # 2. 0 km sin candidatos -> resultado válido con 0 paradas.
    zero_res = optimize_fuel_stops(
        origin=origin,
        destination=origin,
        fuel_type="G95E5",
        base_distance_km=Decimal("0"),
        base_duration_min=Decimal("0"),
        liters_to_refuel=Decimal("20"),
        consumption_l_per_100km=Decimal("6.5"),
        candidates=[],
    )
    assert zero_res.stops_required == 0

    # 3. 1.000 estaciones en DP: rápido (< 2 s) y con fricción anti-microparadas.
    rng = random.Random(2026071)
    cands: list[StationCandidate] = []
    for i in range(1000):
        dist = Decimal(str(round(i * 1.49, 2)))
        price = Decimal(f"{1.35 + rng.uniform(0.0, 0.35):.3f}")
        cands.append(
            StationCandidate(
                station_id=f"dp-{i}",
                rotulo=f"ESTACION {i}",
                municipality="Ruta",
                province="ES",
                lat=40.0 - i * 0.003,
                lon=-3.7,
                price_eur_l=price,
                distance_from_origin_km=dist,
                route_progress=Decimal(str(round(min(1.0, i / 1000.0), 4))),
                extra_km=Decimal("0.5"),
                extra_min=Decimal("1.0"),
            )
        )
    t0 = time.perf_counter()
    dp_res = optimize_fuel_multistop(
        origin=origin,
        destination=dest,
        fuel_type="G95E5",
        base_distance_km=Decimal("1500"),
        base_duration_min=Decimal("900"),
        tank_capacity_l=Decimal("50"),
        consumption_l_per_100km=Decimal("6.5"),
        initial_fuel_pct=Decimal("40"),
        stop_friction_eur=Decimal("2.00"),
        candidates=cands,
    )
    elapsed = time.perf_counter() - t0
    limit_s = 20.0 if sys.gettrace() is not None else 2.0
    assert elapsed < limit_s, f"DP 1000 stations too slow: {elapsed:.2f}s (limit {limit_s}s)"
    assert 1 <= dp_res.stops_required <= 4

    # 4. Descuentos límite: 99% válido; 0% y 100% rechazados limpiamente (exit 2 en CLI).
    assert parse_brand_discounts(["repsol:99%"]) == {"repsol": "99%"}
    with pytest.raises(ValueError):
        parse_brand_discounts(["repsol:0%"])
    with pytest.raises(ValueError):
        parse_brand_discounts(["repsol:100%"])
    runner = CliRunner()
    res_100 = runner.invoke(app, ["ruta", "--demo", "--descuento", "repsol:100%", "--json"])
    assert res_100.exit_code == 2

    # 5. Hipoteca con TIN 0%, 15% y capital mínimo / amortización extrema.
    mb_0 = analyze_mortgage_bonuses(
        capital_eur=Decimal("10000"),
        plazo_meses=120,
        base_tin_unbonused_pct=Decimal("0"),
        products=[
            BonusProductInput(
                name="nomina",
                bank_annual_cost_eur=Decimal("0"),
                market_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.20"),
            )
        ],
    )
    assert mb_0.tin_optimal_pct == Decimal("0.00")
    mp_15 = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        tin_pct=Decimal("15"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("1000"),
    )
    assert mp_15.reduce_term.net_savings_eur > Decimal("0")
    with pytest.raises(MortgageError):
        simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("10000"),
            tin_pct=Decimal("3"),
            plazo_meses=120,
            importe_amortizar_eur=Decimal("50000"),
        )

    # 6. Seguros genéricos sin PII.
    letter = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="[NOMBRE_ASEGURADORA]",
            ramo="AUTO",
            expiry_date=date(2027, 6, 30),
            reference_date=date(2026, 12, 24),
        )
    )
    assert_no_pii(letter.letter_markdown, context="chaos_letter")


def test_sqlite_corruption_recovery_readonly_and_concurrency(tmp_path: Path) -> None:
    # 1. Bytes aleatorios corruptos -> cuarentena y reconstrucción limpia.
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_bytes(b"NOT_A_VALID_SQLITE_FILE" * 64)
    db_rec = LocalDatabase(bad_db)
    assert db_rec.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert any("corrupt" in w.lower() for w in db_rec.recovery_warnings)
    quarantined = list(tmp_path.glob("corrupt.db.corrupt.*"))
    assert len(quarantined) == 1

    # 2. SQLite truncado -> cuarentena y reconstrucción limpia.
    trunc_db = tmp_path / "trunc.db"
    good_tmp = LocalDatabase(trunc_db)
    good_tmp.save_geocode_cache("madrid", GeoPoint(lat=40.42, lon=-3.70, label="Madrid"))
    raw = trunc_db.read_bytes()
    trunc_db.write_bytes(raw[: max(16, len(raw) // 3)])
    trunc_rec = LocalDatabase(trunc_db)
    assert trunc_rec.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert list(tmp_path.glob("trunc.db.corrupt.*"))

    # 3. Concurrencia entre 2 hilos y 2 subprocesos sobre la misma base.
    conc_db = tmp_path / "conc.db"
    base = LocalDatabase(conc_db)
    errors: list[Exception] = []

    def _worker(tid: int) -> None:
        try:
            d = LocalDatabase(conc_db)
            for i in range(15):
                d.save_geocode_cache(
                    f"city-{tid}-{i}",
                    GeoPoint(lat=40.0 + i * 0.01, lon=-3.7, label=f"City {tid}-{i}"),
                )
                assert d.get_cached_geocode(f"city-{tid}-{i}") is not None
        except Exception as exc:  # pragma: no cover - asserted empty
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(t,)) for t in (1, 2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=20)
    assert not errors
    assert base.get_cached_geocode("city-1-14") is not None

    script = (
        "import sys; from pathlib import Path; "
        "from peseta_cli.storage.db import LocalDatabase; "
        "from peseta_core.fuel import GeoPoint; "
        "db = LocalDatabase(Path(sys.argv[1])); "
        "[db.save_geocode_cache(f'p-{sys.argv[2]}-{i}', "
        "GeoPoint(lat=41.0, lon=-4.0, label='P')) for i in range(5)]"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", script, str(conc_db), str(pid)]) for pid in (1, 2)
    ]
    for p in procs:
        assert p.wait(timeout=20) == 0
    assert base.get_cached_geocode("p-2-4") is not None

    # 4. Permisos solo lectura (omitido si corre como root donde chmod no restringe escritura).
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        ro_db = tmp_path / "ro.db"
        LocalDatabase(ro_db).save_geocode_cache(
            "palencia", GeoPoint(lat=42.01, lon=-4.53, label="Palencia")
        )
        orig_mode = stat.S_IMODE(ro_db.stat().st_mode)
        os.chmod(ro_db, 0o444)
        try:
            ro_inst = LocalDatabase(ro_db)
            assert ro_inst.get_cached_geocode("palencia") is not None
        finally:
            os.chmod(ro_db, orig_mode)
