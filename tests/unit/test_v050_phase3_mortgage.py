"""Tests unitarios de Fase 3: vertical `peseta hipoteca`, BdE Euríbor y migración SQLite v8."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.clients.bde import (
    BDE_EURIBOR_12M_SERIES,
    CURATED_EURIBOR_12M_PCT,
    BdeEuriborClient,
    parse_bde_euribor_csv,
)
from peseta_cli.mcp.server import (
    analyze_mortgage_bonuses as mcp_bonuses,
)
from peseta_cli.mcp.server import (
    compare_mortgage_switch as mcp_switch,
)
from peseta_cli.mcp.server import (
    create_mcp_server,
)
from peseta_cli.mcp.server import (
    simulate_mortgage_prepayment as mcp_prepay,
)
from peseta_cli.services.mortgage import run_mortgage_switch
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui.app import PesetaApp
from peseta_core.mortgage import (
    BonusProductInput,
    EuriborSnapshot,
    MortgageBonusAnalysisResult,
    MortgageError,
    MortgagePrepaymentResult,
    MortgageSwitchResult,
    analyze_mortgage_bonuses,
    compare_mortgage_switch,
    compute_french_payment,
    compute_orientative_tae,
    compute_savings_irpf_tax,
    legal_prepayment_fee_cap_pct,
    legal_switch_fee_cap_pct,
    parse_bonus_product_spec,
    simulate_french_schedule,
    simulate_mortgage_prepayment,
)
from peseta_core.privacy import assert_no_pii

pytestmark = pytest.mark.unit
runner = CliRunner()


def _sample_bde_csv() -> bytes:
    text = (
        '"CÓDIGO DE LA SERIE",D_DNBAA572,D_DNBAF172\n'
        '"DESCRIPCIÓN DE LA SERIE",STR,Euríbor 12 meses\n'
        "28 OCT 2026,2.400,3.250\n"
        "02 NOV 2026,2.410,3.300\n"
        "03 NOV 2026,2.420,_\n"
        "04 NOV 2026,2.420,3.320\n"
        "18 DIC 2026,2.440,3.360\n"
        "21 DIC 2026,2.445,3.368\n"
        "FUENTE,,REFINITIV\n"
    )
    return text.encode("latin-1")


def test_french_payment_schedule_tae_and_spanish_savings_irpf() -> None:
    """Verifica fórmula francesa (TIN > 0 y 0%), TAE orientativa y 5 tramos IRPF del ahorro."""
    # 0% TIN
    assert compute_french_payment(Decimal("120000"), Decimal("0"), 120) == Decimal("1000.00")

    # 150.000 EUR, 3.00% TIN, 240 meses -> 831.90 EUR/mes aprox.
    pmt = compute_french_payment(Decimal("150000"), Decimal("3.00"), 240)
    assert pmt == Decimal("831.90")

    pay, months, total_int, yearly = simulate_french_schedule(
        Decimal("150000"), Decimal("3.00"), 240
    )
    assert pay == Decimal("831.90")
    assert months == 240
    assert len(yearly) == 20
    assert total_int > Decimal("49000")

    # TAE de préstamo sin comisiones ni productos vinculados ~= (1 + 0.03/12)^12 - 1 = 3.04%
    monthly_flows = [pmt] * 240
    tae = compute_orientative_tae(Decimal("150000"), monthly_flows)
    assert Decimal("3.00") <= tae <= Decimal("3.10")
    assert compute_orientative_tae(Decimal("0"), []) == Decimal("0.00")

    # 5 tramos IRPF base imponible del ahorro
    assert compute_savings_irpf_tax(Decimal("0")) == (Decimal("0.00"), Decimal("0.00"))
    tax_1, _ = compute_savings_irpf_tax(Decimal("6000"))
    assert tax_1 == Decimal("1140.00")
    tax_2, _ = compute_savings_irpf_tax(Decimal("50000"))
    assert tax_2 == Decimal("10380.00")  # 1140 + 44000*0.21
    tax_3, _ = compute_savings_irpf_tax(Decimal("200000"))
    assert tax_3 == Decimal("44880.00")  # 10380 + 150000*0.23
    tax_4, _ = compute_savings_irpf_tax(Decimal("300000"))
    assert tax_4 == Decimal("71880.00")  # 44880 + 100000*0.27
    tax_5, eff_5 = compute_savings_irpf_tax(Decimal("400000"))
    assert tax_5 == Decimal("101880.00")  # 71880 + 100000*0.30
    assert eff_5 == Decimal("25.47")

    # Validaciones
    with pytest.raises(MortgageError):
        compute_french_payment(Decimal("0"), Decimal("3"), 120)
    with pytest.raises(MortgageError):
        compute_french_payment(Decimal("100000"), Decimal("3"), 0)
    with pytest.raises(MortgageError):
        simulate_french_schedule(Decimal("100000"), Decimal("5"), 240, fixed_payment=Decimal("100"))


def test_bonus_product_parser_and_exact_subset_optimization() -> None:
    """Evalúa subconjuntos 2^k, detección de año de abandono y parser de --producto."""
    p4 = parse_bonus_product_spec("vida:490:180:0.30")
    assert p4.external_annual_cost_eur == Decimal("180")
    p3 = parse_bonus_product_spec("alarma:540:0.20")
    assert p3.external_annual_cost_eur == Decimal("0.00")

    with pytest.raises(MortgageError):
        parse_bonus_product_spec("mal_formato")
    with pytest.raises(MortgageError):
        parse_bonus_product_spec("vida:abc:100:0.2")

    res = analyze_mortgage_bonuses(
        capital_eur=Decimal("180000"),
        plazo_meses=300,
        base_tin_unbonused_pct=Decimal("3.60"),
        products=[
            BonusProductInput(
                name="Nomina",
                bank_annual_cost_eur=Decimal("0"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.30"),
            ),
            BonusProductInput(
                name="Seguro Vida",
                bank_annual_cost_eur=Decimal("490"),
                external_annual_cost_eur=Decimal("180"),
                tin_discount_pct=Decimal("0.30"),
            ),
            BonusProductInput(
                name="Alarma",
                bank_annual_cost_eur=Decimal("540"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.20"),
            ),
        ],
        current_status="bonificada",
    )
    assert "Nomina" in res.recommended_products
    assert "Alarma" in res.drop_products
    assert res.total_lifetime_savings_eur > Decimal("0")
    assert res.lifetime_total_cost_optimal_eur <= res.lifetime_total_cost_all_bonuses_eur
    assert res.lifetime_total_cost_optimal_eur <= res.lifetime_total_cost_no_bonuses_eur
    # Alarma ahorra menos interés que 540 EUR/año desde el año 1
    alarma_ev = next(p for p in res.products if p.name == "Alarma")
    assert alarma_ev.verdict == "NO_COMPENSA"
    assert alarma_ev.switch_off_after_year == 1
    # Vida compensa al inicio y deja de compensar en algún año intermedio cuando cae el capital
    vida_ev = next(p for p in res.products if p.name == "Seguro Vida")
    assert vida_ev.switch_off_after_year is not None and vida_ev.switch_off_after_year > 1
    assert_no_pii(res.model_dump_json(), context="mortgage bonificaciones")

    with pytest.raises(MortgageError):
        analyze_mortgage_bonuses(
            capital_eur=Decimal("100000"),
            plazo_meses=120,
            base_tin_unbonused_pct=Decimal("3.0"),
            products=[],
        )


def test_prepayment_lcci_caps_term_vs_payment_and_alternative_irpf() -> None:
    """Verifica topes Ley 5/2019 (LCCI Art. 23), plazo > cuota e inversión alternativa neta."""
    assert legal_prepayment_fee_cap_pct("fija", 5) == Decimal("2.00")
    assert legal_prepayment_fee_cap_pct("fija", 15) == Decimal("1.50")
    assert legal_prepayment_fee_cap_pct("variable", 3) == Decimal("0.15")
    assert legal_prepayment_fee_cap_pct("variable", 8) == Decimal("0.00")

    # Amortizar 10.000 EUR sobre 150.000 EUR al 3.4% / 240 meses con alternativa 2.5% -> plazo gana
    res_plazo = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        tin_pct=Decimal("3.40"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="variable",
        anios_transcurridos=3,
        comision_pct=Decimal("0.50"),  # excede tope legal 0.15% -> aviso
        rendimiento_alternativo_pct=Decimal("2.50"),
    )
    assert res_plazo.reduce_term.net_savings_eur > res_plazo.reduce_payment.net_savings_eur
    assert res_plazo.reduce_term.months_saved > 0
    assert res_plazo.recommended_action == "AMORTIZAR_PLAZO"
    assert any("Ley 5/2019" in w for w in res_plazo.warnings)

    # Hipoteca fija barata (1.5%) vs alternativa 6.0% bruto -> invertir gana tras IRPF
    res_inv = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("150000"),
        tin_pct=Decimal("1.50"),
        plazo_meses=240,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="fija",
        anios_transcurridos=6,
        comision_pct=Decimal("0.00"),
        rendimiento_alternativo_pct=Decimal("6.00"),
    )
    assert res_inv.alternative_investment is not None
    assert res_inv.alternative_investment.prefer_investment is True
    assert res_inv.recommended_action == "INVERTIR_ALTERNATIVA"

    # Cancelación total
    res_full = simulate_mortgage_prepayment(
        capital_pendiente_eur=Decimal("10000"),
        tin_pct=Decimal("3.00"),
        plazo_meses=60,
        importe_amortizar_eur=Decimal("10000"),
        tipo_hipoteca="variable",
        anios_transcurridos=8,
    )
    assert res_full.reduce_term.new_remaining_months == 0
    assert res_full.fee_eur == Decimal("0.00")


def test_switch_variable_to_fixed_mixed_and_no_compensa_with_sensitivity() -> None:
    """Evalúa subrogación variable->fija, variable->mixta, fija->fija y topes Art. 23.6."""
    assert legal_switch_fee_cap_pct("variable", "fija", 2) == Decimal("0.05")
    assert legal_switch_fee_cap_pct("variable", "fija", 5) == Decimal("0.00")
    assert legal_switch_fee_cap_pct("fija", "fija", 5) == Decimal("2.00")

    eu = EuriborSnapshot(
        rate_pct=Decimal("3.314"),
        reference_period="2026-11",
        source="bde_curated",
        verified_at=date(2026, 12, 23),
        source_url="https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv",
    )

    res_ok = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("160000"),
        plazo_meses=264,
        current_modality="variable",
        current_spread_pct=Decimal("0.99"),
        new_modality="fija",
        new_tin_pct=Decimal("2.75"),
        euribor=eu,
        anios_transcurridos=3,
        appraisal_cost_eur=Decimal("350.00"),
    )
    assert res_ok.verdict == "COMPENSA_CAMBIAR"
    assert res_ok.break_even_months is not None and res_ok.break_even_months <= 6
    assert len(res_ok.sensitivity) == 3
    assert res_ok.net_lifetime_savings_eur > Decimal("20000")

    res_mix = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("160000"),
        plazo_meses=240,
        current_modality="variable",
        current_spread_pct=Decimal("1.10"),
        new_modality="mixta",
        new_tin_pct=Decimal("2.10"),
        new_fixed_years=5,
        new_post_fixed_spread_pct=Decimal("0.60"),
        euribor=eu,
        anios_transcurridos=4,
    )
    assert res_mix.new_post_fixed_monthly_payment_eur is not None
    assert len(res_mix.sensitivity) == 3

    res_no = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("80000"),
        plazo_meses=60,
        current_modality="fija",
        current_tin_pct=Decimal("2.50"),
        new_modality="fija",
        new_tin_pct=Decimal("2.60"),
        anios_transcurridos=2,
        appraisal_cost_eur=Decimal("400.00"),
    )
    assert res_no.verdict == "NO_COMPENSA"
    assert res_no.net_lifetime_savings_eur < Decimal("0")


def test_bde_euribor_client_parse_cache_stale_and_offline_fallback(tmp_path: Path) -> None:
    """Parsea CSV BdE (mes completo vs parcial), usa caché SQLite 24h y cae a referencia."""
    snap = parse_bde_euribor_csv(_sample_bde_csv())
    # Último mes (DIC 2026) tiene día 21 (<26), así que usa media de NOV 2026: (3.300+3.320)/2
    assert snap.reference_period == "2026-11"
    assert snap.rate_pct == Decimal("3.310")
    assert snap.latest_daily_pct == Decimal("3.368")
    assert snap.latest_daily_date == date(2026, 12, 21)

    db = LocalDatabase(tmp_path / "bde.db")
    t0 = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=_sample_bde_csv()))
    ) as hc:
        s1, _, deg1, _ = BdeEuriborClient(db=db, http_client=hc).fetch_euribor_12m(now_utc=t0)
    assert s1.source == "bde_live" and deg1 is False

    # Hit de caché fresca (< 24h)
    def fail_net(req: httpx.Request) -> httpx.Response:
        raise AssertionError("No debería consultar red con caché fresca")

    with httpx.Client(transport=httpx.MockTransport(fail_net)) as hc:
        s2, _, deg2, _ = BdeEuriborClient(db=db, http_client=hc).fetch_euribor_12m(
            now_utc=t0 + timedelta(hours=2)
        )
    assert s2.source == "bde_live:cache" and deg2 is False

    # Caché caducada + error HTTP -> stale cache
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="down"))
    ) as hc:
        s3, _, deg3, warns3 = BdeEuriborClient(db=db, http_client=hc).fetch_euribor_12m(
            now_utc=t0 + timedelta(hours=48)
        )
    assert s3.source == "bde_live:stale_cache" and deg3 is True and warns3

    # Sin caché + --offline -> curated verified
    empty_db = LocalDatabase(tmp_path / "bde_empty.db")
    s4, _, deg4, _ = BdeEuriborClient(db=empty_db).fetch_euribor_12m(offline=True)
    assert s4.source == "bde_curated"
    assert s4.rate_pct == CURATED_EURIBOR_12M_PCT
    assert deg4 is True


def test_sqlite_v7_to_v8_migration_preserves_recent_analyses_and_accepts_hipoteca(
    tmp_path: Path,
) -> None:
    """Migrar desde v7 conserva recent_analyses y habilita vertical 'hipoteca' + cache_euribor."""
    db_path = tmp_path / "legacy_v7.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE user_profile (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            territorio TEXT,
            bono_social TEXT,
            carburante TEXT,
            consumo_l_100km TEXT,
            litros_repostaje TEXT,
            potencia_p1_kw TEXT,
            potencia_p2_kw TEXT,
            mcp_profile_policy TEXT NOT NULL DEFAULT 'ask',
            bateria_kwh TEXT,
            consumo_ev_kwh_100km TEXT,
            potencia_max_dc_kw TEXT,
            margen_llegada_pct INTEGER,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE recent_analyses (
            vertical TEXT PRIMARY KEY CHECK (
                vertical IN ('luz', 'gas', 'ruta', 'telco', 'seguros')
            ),
            executed_at TEXT NOT NULL,
            source TEXT NOT NULL,
            degraded_mode INTEGER NOT NULL DEFAULT 0,
            estimated_annual_savings_eur TEXT NOT NULL,
            summary_label TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        INSERT INTO recent_analyses VALUES (
            'luz', '2026-12-22T10:00:00+00:00', 'ree_live', 0, '120.50', 'Luz previa', '{}'
        );
        PRAGMA user_version = 7;
        """
    )
    conn.close()

    db = LocalDatabase(db_path)
    assert db.get_schema_version() == LocalDatabase.SCHEMA_VERSION
    assert "cache_euribor" in db.list_tables()
    db.save_recent_analysis(
        "hipoteca",
        source="local:decimal_engine",
        degraded_mode=False,
        estimated_annual_savings_eur=Decimal("510.00"),
        summary_label="Hipoteca prueba",
        payload_json='{"analysis_type":"bonificaciones"}',
    )
    rec = db.get_recent_analyses()
    assert rec["luz"]["summary_label"] == "Luz previa"
    assert rec["hipoteca"]["estimated_annual_savings_eur"] == Decimal("510.00")
    assert db.get_stale_euribor_cache(BDE_EURIBOR_12M_SERIES) is None


def test_cli_mcp_describe_and_tui_hipoteca_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida CLI (3 subcomandos), MCP (15 tools), describe y pestaña TUI Hipoteca."""
    monkeypatch.setenv("PESETA_DB_PATH", str(tmp_path / "hipoteca_e2e.db"))

    # CLI bonificaciones, amortizar, cambiar (human + json)
    r_b_h = runner.invoke(app, ["hipoteca", "bonificaciones", "--demo"])
    assert r_b_h.exit_code == 0, r_b_h.output
    assert "Hipoteca — Análisis de bonificaciones" in r_b_h.output
    r_b_j = runner.invoke(app, ["hipoteca", "bonificaciones", "--demo", "--json"])
    assert r_b_j.exit_code == 0, r_b_j.output
    MortgageBonusAnalysisResult.model_validate_json(r_b_j.stdout)

    r_a_h = runner.invoke(app, ["hipoteca", "amortizar", "--demo"])
    assert r_a_h.exit_code == 0, r_a_h.output
    assert "Ley 5/2019" in r_a_h.output
    r_a_j = runner.invoke(app, ["hipoteca", "amortizar", "--demo", "--json"])
    assert r_a_j.exit_code == 0, r_a_j.output
    MortgagePrepaymentResult.model_validate_json(r_a_j.stdout)

    r_c_h = runner.invoke(app, ["hipoteca", "cambiar", "--demo"])
    assert r_c_h.exit_code == 0, r_c_h.output
    assert "Sensibilidad Euríbor" in r_c_h.output
    r_c_j = runner.invoke(app, ["hipoteca", "cambiar", "--demo", "--json"])
    assert r_c_j.exit_code == 0, r_c_j.output
    MortgageSwitchResult.model_validate_json(r_c_j.stdout)

    # Error limpio en parámetros faltantes
    r_err = runner.invoke(app, ["hipoteca", "bonificaciones", "--json"])
    assert r_err.exit_code == 2
    assert "Traceback" not in r_err.output

    # Servicio persistiendo recent_analyses['hipoteca']
    db = LocalDatabase(tmp_path / "hipoteca_e2e.db")
    sw_res = run_mortgage_switch(
        capital_pendiente_eur=Decimal("150000"),
        plazo_meses=240,
        current_modality="variable",
        current_spread_pct=Decimal("0.99"),
        new_modality="fija",
        new_tin_pct=Decimal("2.70"),
        euribor_override_pct=Decimal("3.20"),
        db=db,
    )
    assert sw_res.verdict == "COMPENSA_CAMBIAR"
    assert "hipoteca" in db.get_recent_analyses()

    # Describe hipoteca --json
    r_desc = runner.invoke(app, ["describe", "hipoteca", "--json"])
    assert r_desc.exit_code == 0, r_desc.output
    assert "MortgageOutputDocument" in r_desc.stdout or "bonificaciones" in r_desc.stdout

    # MCP tools (total 15) + llamadas demo cero-PII
    server = create_mcp_server()
    tools = asyncio.run(server.list_tools())
    assert len(tools) == 16
    for resp in (
        mcp_bonuses(demo=True),
        mcp_prepay(demo=True),
        mcp_switch(demo=True),
    ):
        assert_no_pii(json.dumps(resp), context="mcp hipoteca demo")

    # TUI TabPane Hipoteca (tecla 7)
    async def _pilot_check() -> None:
        tui_app = PesetaApp(demo=True)
        async with tui_app.run_test(size=(120, 36)) as pilot:
            await pilot.press("7")
            await pilot.pause()
            assert tui_app.query_one("#main-tabs").active == "tab-mortgage"  # type: ignore[attr-defined]
            assert tui_app.query_one("#mortgage-table").row_count >= 4  # type: ignore[attr-defined]

    asyncio.run(_pilot_check())


def test_mortgage_calculator_edge_cases_and_validation_branches() -> None:
    """Cubre ramas de validación, TAE extrema, bonificaciones neutras/totales y cambio variable."""
    # Validaciones de cuota / calendario / TAE
    with pytest.raises(MortgageError):
        compute_french_payment(Decimal("100000"), Decimal("30"), 120)
    with pytest.raises(MortgageError):
        simulate_french_schedule(Decimal("100000"), Decimal("3"), 120, fixed_payment=Decimal("0"))
    # TAE con flujo <= capital y TAE > 30%
    assert compute_orientative_tae(Decimal("100000"), [Decimal("100")] * 12) == Decimal("0.00")
    high_tae = compute_orientative_tae(Decimal("1000"), [Decimal("200")] * 12)
    assert high_tae > Decimal("30.00")

    # Parser edge cases
    with pytest.raises(MortgageError):
        parse_bonus_product_spec(":100:0.1")
    with pytest.raises(MortgageError):
        parse_bonus_product_spec("vida:100:50:0.00")

    # Demasiados productos (> 10)
    with pytest.raises(MortgageError):
        analyze_mortgage_bonuses(
            capital_eur=Decimal("100000"),
            plazo_meses=120,
            base_tin_unbonused_pct=Decimal("3.0"),
            products=[
                BonusProductInput(
                    name=f"P{i}",
                    bank_annual_cost_eur=Decimal("10"),
                    tin_discount_pct=Decimal("0.05"),
                )
                for i in range(11)
            ],
        )

    # Bonificación NEUTRO, sin_bonificar, todas compensan y suma > TIN base
    res_all = analyze_mortgage_bonuses(
        capital_eur=Decimal("200000"),
        plazo_meses=240,
        base_tin_unbonused_pct=Decimal("2.00"),
        products=[
            BonusProductInput(
                name="Nomina",
                bank_annual_cost_eur=Decimal("0"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("1.50"),
            ),
            BonusProductInput(
                name="Tarjeta",
                bank_annual_cost_eur=Decimal("0"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("1.00"),
            ),
        ],
        current_status="sin_bonificar",
    )
    assert res_all.tin_optimal_pct == Decimal("0.00")
    assert any("acotó a 0,00" in w for w in res_all.warnings)

    res_none = analyze_mortgage_bonuses(
        capital_eur=Decimal("50000"),
        plazo_meses=120,
        base_tin_unbonused_pct=Decimal("3.00"),
        products=[
            BonusProductInput(
                name="Cara",
                bank_annual_cost_eur=Decimal("800"),
                external_annual_cost_eur=Decimal("0"),
                tin_discount_pct=Decimal("0.05"),
            )
        ],
        current_status="bonificada",
    )
    assert res_none.recommended_products == []
    assert "Ninguna bonificación compensa" in res_none.recommendation

    # Validaciones de amortizar y rama cuota > plazo / errores
    with pytest.raises(MortgageError):
        simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("50000"),
            tin_pct=Decimal("3.0"),
            plazo_meses=120,
            importe_amortizar_eur=Decimal("60000"),
        )
    with pytest.raises(MortgageError):
        simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("50000"),
            tin_pct=Decimal("3.0"),
            plazo_meses=120,
            importe_amortizar_eur=Decimal("5000"),
            anios_transcurridos=-1,
        )
    with pytest.raises(MortgageError):
        simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("50000"),
            tin_pct=Decimal("3.0"),
            plazo_meses=120,
            importe_amortizar_eur=Decimal("5000"),
            comision_pct=Decimal("12"),
        )
    with pytest.raises(MortgageError):
        simulate_mortgage_prepayment(
            capital_pendiente_eur=Decimal("50000"),
            tin_pct=Decimal("3.0"),
            plazo_meses=120,
            importe_amortizar_eur=Decimal("5000"),
            rendimiento_alternativo_pct=Decimal("35"),
        )

    # Validaciones de cambiar (mixta, variable, fija, comisión excesiva y neutro)
    eu = EuriborSnapshot(
        rate_pct=Decimal("3.00"),
        reference_period="2026-11",
        source="user_override",
        verified_at=date(2026, 12, 23),
        source_url="https://www.bde.es",
    )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("0"),
            plazo_meses=120,
            current_modality="fija",
            current_tin_pct=Decimal("3.0"),
            new_modality="fija",
            new_tin_pct=Decimal("2.5"),
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=0,
            current_modality="fija",
            current_tin_pct=Decimal("3.0"),
            new_modality="fija",
            new_tin_pct=Decimal("2.5"),
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=120,
            current_modality="variable",
            current_spread_pct=Decimal("1.0"),
            new_modality="mixta",
            new_tin_pct=Decimal("2.0"),
            new_fixed_years=15,
            new_post_fixed_spread_pct=Decimal("0.6"),
            euribor=eu,
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=120,
            current_modality="variable",
            current_spread_pct=Decimal("1.0"),
            new_modality="mixta",
            new_tin_pct=Decimal("2.0"),
            new_fixed_years=5,
            euribor=eu,
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=120,
            current_modality="fija",
            current_tin_pct=Decimal("3.0"),
            new_modality="variable",
            new_tin_pct=Decimal("3.0"),
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=120,
            current_modality="variable",
            new_modality="fija",
            new_tin_pct=Decimal("2.5"),
        )
    with pytest.raises(MortgageError):
        compare_mortgage_switch(
            capital_pendiente_eur=Decimal("100000"),
            plazo_meses=120,
            current_modality="fija",
            new_modality="fija",
            new_tin_pct=Decimal("2.5"),
        )

    # Cambio variable -> variable con TIN explícito y comisión > tope legal
    res_var = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("100000"),
        plazo_meses=120,
        current_modality="variable",
        current_tin_pct=Decimal("4.00"),
        new_modality="variable",
        new_tin_pct=Decimal("3.50"),
        new_post_fixed_spread_pct=Decimal("0.50"),
        euribor=eu,
        anios_transcurridos=6,
        switch_fee_pct=Decimal("0.50"),
        appraisal_cost_eur=Decimal("350.00"),
    )
    assert any("supera el tope legal" in w for w in res_var.warnings)
    assert len(res_var.sensitivity) == 3

    # Caso NEUTRO (diferencia entre -100 y +100 EUR)
    res_neutro = compare_mortgage_switch(
        capital_pendiente_eur=Decimal("100000"),
        plazo_meses=120,
        current_modality="fija",
        current_tin_pct=Decimal("3.00"),
        new_modality="fija",
        new_tin_pct=Decimal("3.00"),
        anios_transcurridos=12,
        switch_fee_pct=Decimal("0.00"),
        appraisal_cost_eur=Decimal("0.00"),
    )
    assert res_neutro.verdict == "NEUTRO"
