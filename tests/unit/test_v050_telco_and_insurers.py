"""Tests unitarios de Frente B: OMVs telco, streaming DP, directorio 14 aseguradoras y DGSFP."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from peseta_cli.cli import app
from peseta_cli.mcp.server import (
    generate_cancellation_letter as mcp_generate_cancellation_letter,
)
from peseta_cli.mcp.server import (
    optimize_telco_bundle as mcp_optimize_telco_bundle,
)
from peseta_cli.services.insurance import (
    run_insurance_cancellation_letter,
    run_insurance_renewal_comparison,
)
from peseta_cli.services.telco import parse_mobile_lines_spec, run_telco_optimization
from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import (
    load_curated_streaming_catalog,
    load_curated_streaming_services,
    load_curated_telco_catalog,
    load_curated_telco_offers,
)
from peseta_core.insurance import (
    UNVERIFIED_CHANNEL_MARKER,
    CancellationLetterInput,
    CancellationLetterResult,
    InsuranceError,
    generate_cancellation_letter,
    list_insurers,
    load_insurers_directory,
    lookup_insurer,
    normalize_line_of_business,
)
from peseta_core.privacy import PiiLeakError, assert_no_pii, contains_pii, redact_pii
from peseta_core.telco import (
    MobileLineRequirement,
    TelcoError,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    TelcoTariffOffer,
    normalize_streaming_services,
    optimize_telco_bundle,
)

pytestmark = pytest.mark.unit


def test_telco_catalog_verified_at_and_six_new_omvs() -> None:
    """Todas las ofertas tienen verified_at y existen los 6 nuevos operadores/OMVs."""
    catalog = load_curated_telco_catalog()
    assert len(catalog.offers) >= 70
    assert all(offer.verified_at is not None for offer in catalog.offers)

    operators = {o.operator for o in catalog.offers}
    new_omvs = {"Adamo", "Avatel", "Silbö", "Suop", "Hits", "Lemmon"}
    assert new_omvs.issubset(operators)

    by_op = {op: [o for o in catalog.offers if o.operator == op] for op in new_omvs}
    # Dual physical network model verified for Adamo & Avatel
    adamo_conv = next(o for o in by_op["Adamo"] if o.kind == "convergent")
    assert adamo_conv.fiber_network == "adamo"
    assert adamo_conv.mobile_network == "masorange"

    avatel_conv = next(o for o in by_op["Avatel"] if o.kind == "convergent")
    assert avatel_conv.fiber_network == "avatel"
    assert avatel_conv.mobile_network == "masorange"
    assert "prime" in avatel_conv.included_streaming

    # Silbö includes explicit CNMC warning
    assert all("CNMC" in o.notes for o in by_op["Silbö"])

    # Streaming catalog covers all 6 required services
    st_cat = load_curated_streaming_catalog()
    st_ids = {s.service_id for s in st_cat.services}
    assert st_ids == {"netflix", "dazn", "prime", "max", "disney", "movistar_plus"}
    assert all(
        s.monthly_eur > Decimal("0") and s.source_url.startswith("https://")
        for s in st_cat.services
    )


def test_streaming_dp_compares_convergent_vs_unbundled_standalone() -> None:
    """Compara correctamente paquete convergente con TV frente a fibra+móvil+streaming suelto."""
    assert normalize_streaming_services("netflix,dazn,HBO,disney+,amazon,m+") == [
        "netflix",
        "dazn",
        "max",
        "disney",
        "prime",
        "movistar_plus",
    ]
    with pytest.raises(TelcoError):
        normalize_streaming_services("servicio_inexistente")

    # Escenario sintético donde el convergente con Netflix+DAZN gana claramente al suelto
    synth_offers = [
        TelcoTariffOffer(
            offer_id="cheap-unbundled-f",
            operator="CheapNet",
            tariff_name="Fibra 600",
            kind="fiber_only",
            fiber_mbps=600,
            monthly_eur=Decimal("20.00"),
            network="orange",
        ),
        TelcoTariffOffer(
            offer_id="cheap-unbundled-m",
            operator="CheapNet",
            tariff_name="Móvil 50 GB",
            kind="mobile_only",
            mobile_gb=50,
            monthly_eur=Decimal("5.00"),
            network="orange",
        ),
        TelcoTariffOffer(
            offer_id="tv-bundle-win",
            operator="BundleTV",
            tariff_name="Fibra 600 + 50 GB + Netflix + DAZN",
            kind="convergent",
            fiber_mbps=600,
            included_mobile_lines=1,
            mobile_gb=50,
            monthly_eur=Decimal("55.00"),
            included_streaming=["netflix", "dazn"],
            network="movistar",
        ),
    ]
    res_synth = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            streaming_services=["netflix", "dazn"],
        ),
        synth_offers,
        streaming_catalog=load_curated_streaming_services(),
    )
    # Netflix (8.99) + DAZN (29.99) = 38.98 -> CheapNet 63.98 vs BundleTV 55.00 €/mes
    assert res_synth.best_overall.fiber_offer is not None
    assert res_synth.best_overall.fiber_offer.offer_id == "tv-bundle-win"
    assert res_synth.best_overall.included_streaming == ["netflix", "dazn"]
    assert res_synth.best_overall.standalone_streaming_eur_month == Decimal("0.00")
    assert res_synth.best_overall.definitive_monthly_eur == Decimal("55.00")

    # Catálogo real: --streaming netflix,dazn suma exactamente los servicios no incluidos
    real_offers = load_curated_telco_offers()
    res_real = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            streaming_services=["netflix", "dazn"],
            max_combinations=20,
        ),
        real_offers,
        streaming_catalog=load_curated_streaming_services(),
    )
    assert res_real.best_overall.standalone_streaming_eur_month > Decimal("0.00")
    assert any("netflix" in s for s in res_real.assumptions)

    # Descuento de streaming aplicado correctamente
    disc_offer = synth_offers[0].model_copy(
        update={
            "offer_id": "disc-f",
            "streaming_discount_eur_month": Decimal("5.00"),
        }
    )
    res_disc = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[MobileLineRequirement(min_gb=50)],
            streaming_services=["netflix"],
        ),
        [disc_offer, synth_offers[1]],
        streaming_catalog=load_curated_streaming_services(),
    )
    assert res_disc.best_overall.streaming_discount_applied_eur_month == Decimal("5.00")
    assert res_disc.best_overall.standalone_streaming_eur_month == Decimal("3.99")


def test_cli_and_mcp_telco_streaming_and_recent_analyses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI human/--json y MCP soportan --streaming y persisten recent_analyses['telco']."""
    db_path = tmp_path / "telco_v050.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})

    res_h = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50",
            "--streaming",
            "netflix,dazn",
            "--offline",
        ],
    )
    assert res_h.exit_code == 0, res_h.output
    assert "Streaming en #1" in res_h.stdout

    res_j = runner.invoke(
        app,
        [
            "telco",
            "--fibra",
            "600",
            "--moviles",
            "50",
            "--streaming",
            "netflix,dazn",
            "--actual",
            "85",
            "--offline",
            "--json",
        ],
    )
    assert res_j.exit_code == 0, res_j.stderr
    assert_no_pii(res_j.stdout, context="telco streaming json")
    parsed = TelcoOptimizationOutput.model_validate_json(res_j.stdout)
    assert parsed.request.streaming_services == ["netflix", "dazn"]
    assert parsed.best_overall.standalone_streaming_eur_month == Decimal("38.98")

    # recent_analyses persistido en non-demo
    db = LocalDatabase(db_path)
    recents = db.get_recent_analyses()
    assert "telco" in recents
    assert recents["telco"]["estimated_annual_savings_eur"] == parsed.annual_savings_eur
    assert json.loads(recents["telco"]["payload_json"])["streaming_services"] == ["netflix", "dazn"]

    # MCP optimize_telco_bundle con streaming
    mcp_res = mcp_optimize_telco_bundle(
        min_fiber_mbps=600,
        mobile_lines="50",
        streaming="netflix,dazn",
        offline=True,
    )
    assert mcp_res["data"]["request"]["streaming_services"] == ["netflix", "dazn"]

    # Demo NO sobrescribe ni crea recent_analyses si la BD está vacía
    demo_db = LocalDatabase(tmp_path / "demo_only.db")
    run_telco_optimization(
        demo=True,
        mobile_lines=parse_mobile_lines_spec("50"),
        streaming_services=["netflix"],
        db=demo_db,
    )
    assert "telco" not in demo_db.get_recent_analyses()


def test_insurers_directory_14_entries_lookup_and_privacy_allowlist() -> None:
    """Verifica 14 aseguradoras, lookup tolerante y allowlist exacta de emails SAC."""
    directory = load_insurers_directory()
    insurers = list_insurers()
    expected_ids = {
        "mapfre",
        "mutua_madrilena",
        "linea_directa",
        "axa",
        "allianz",
        "verti",
        "pelayo",
        "reale",
        "adeslas",
        "sanitas",
        "caser",
        "zurich",
        "generali",
        "occident",
    }
    assert {i.insurer_id for i in insurers} == expected_ids
    assert directory.dgsfp.electronic_office_url == "https://www.sededgsfp.gob.es"

    # Fuzzy / alias / accent-insensitive lookup
    assert lookup_insurer("linea directa") is not None
    assert lookup_insurer("linea directa").insurer_id == "linea_directa"  # type: ignore[union-attr]
    assert lookup_insurer("MUTUA") is not None
    assert lookup_insurer("MUTUA").insurer_id == "mutua_madrilena"  # type: ignore[union-attr]
    assert lookup_insurer("catalana occidente") is not None
    assert lookup_insurer("catalana occidente").insurer_id == "occident"  # type: ignore[union-attr]
    assert lookup_insurer("Línea Directa Aseguradora") is not None
    assert lookup_insurer("[NOMBRE_ASEGURADORA]") is None

    # Default placeholder preserved when insurer omitted
    generic = generate_cancellation_letter(
        CancellationLetterInput(
            insurer="[NOMBRE_ASEGURADORA]",
            ramo="HOME",
            expiry_date=date(2027, 6, 30),
            reference_date=date(2027, 4, 15),
        )
    )
    assert generic.insurer == "[NOMBRE_ASEGURADORA]"
    assert generic.insurer_directory_matched is False
    assert "[NOMBRE_ASEGURADORA]" in generic.letter_markdown

    # ALL 14 insurers' rendered cancellation letters PASS assert_no_pii
    for entry in insurers:
        letter = generate_cancellation_letter(
            CancellationLetterInput(
                insurer=entry.display_name,
                ramo="HOME",
                expiry_date=date(2027, 6, 30),
                reference_date=date(2027, 4, 15),
            )
        )
        assert letter.insurer_directory_matched is True
        assert letter.insurer_legal_name == entry.legal_name
        assert_no_pii(letter.model_dump_json(), context=f"insurer:{entry.insurer_id}")
        if entry.sac_email == UNVERIFIED_CHANNEL_MARKER:
            assert UNVERIFIED_CHANNEL_MARKER in letter.letter_markdown

    # Personal emails MUST still trigger PiiLeakError and redaction!
    for personal_email in (
        "usuario@gmail.com",
        "juan.perez@mapfre.es",
        "juan.perez@mapfre.com",
        "cliente@mutua.es",
    ):
        assert contains_pii(f"Contacto: {personal_email}") is True
        with pytest.raises(PiiLeakError):
            assert_no_pii(f"Contacto: {personal_email}", context="personal email leak")
        redacted = redact_pii(f"Contacto: {personal_email}")
        assert "[EMAIL_1]" in redacted.redacted_text

    # Corporate exact SAC email is allowlisted ONLY when exact (no whitespace trick)
    assert contains_pii("SAC oficial: reclamaciones@mapfre.com") is False
    assert contains_pii("Ofuscado: reclamaciones @ mapfre.com") is True


def test_insurance_vida_art223_opposition_dgsfp_and_recent_analyses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifica --ramo vida, oposicion-subida (20 días), reclamacion-dgsfp, CLI y MCP."""
    db_path = tmp_path / "seguros_v050.db"
    monkeypatch.setenv("PESETA_DB_PATH", str(db_path))
    runner = CliRunner(env={"NO_COLOR": "1", "COLUMNS": "140"})

    assert normalize_line_of_business("vida") == "LIFE"
    assert normalize_line_of_business("life") == "LIFE"

    # 1. Baja Mapfre hogar via CLI --json
    res_mapfre = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--aseguradora",
            "Mapfre",
            "--ramo",
            "hogar",
            "--vencimiento",
            "2027-06-30",
            "--fecha-referencia",
            "2027-04-15",
            "--json",
        ],
    )
    assert res_mapfre.exit_code == 0, res_mapfre.stderr
    assert_no_pii(res_mapfre.stdout, context="mapfre hogar baja")
    parsed_mapfre = CancellationLetterResult.model_validate_json(res_mapfre.stdout)
    assert parsed_mapfre.insurer_directory_matched is True
    assert parsed_mapfre.insurer_sac_email == "reclamaciones@mapfre.com"
    assert parsed_mapfre.insurer_cancellation_email == UNVERIFIED_CHANNEL_MARKER

    # recent_analyses["seguros"] created as draft (0.00 savings)
    db = LocalDatabase(db_path)
    recents = db.get_recent_analyses()
    assert "seguros" in recents
    assert recents["seguros"]["estimated_annual_savings_eur"] == Decimal("0.00")
    assert json.loads(recents["seguros"]["payload_json"])["kind"] == "legal_draft"

    # 2. --ramo vida + --tipo oposicion-subida con aviso 20 días antes del vencimiento
    # Vencimiento: 2027-06-30 -> límite 2m: 2027-04-30; aviso: 2027-06-10 (20d antes, 41d tarde)
    res_opp = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--aseguradora",
            "Catalana Occidente",
            "--ramo",
            "vida",
            "--tipo",
            "oposicion-subida",
            "--vencimiento",
            "2027-06-30",
            "--fecha-referencia",
            "2027-06-12",
            "--fecha-aviso",
            "2027-06-10",
            "--json",
        ],
    )
    assert res_opp.exit_code == 0, res_opp.stderr
    opp = CancellationLetterResult.model_validate_json(res_opp.stdout)
    assert opp.ramo == "LIFE"
    assert opp.document_type == "oposicion-subida"
    assert opp.insurer == "Occident"
    assert opp.insurer_notice_breach is True
    assert opp.notice_breach_days == 41
    assert "20 días" in opp.letter_markdown
    assert "art. 22.3" in opp.letter_markdown.lower()

    # 3. --tipo reclamacion-dgsfp (CLI human + MCP)
    res_dgsfp_h = runner.invoke(
        app,
        [
            "seguros",
            "baja",
            "--aseguradora",
            "Allianz",
            "--ramo",
            "vida",
            "--tipo",
            "reclamacion-dgsfp",
            "--vencimiento",
            "2027-06-30",
            "--fecha-referencia",
            "2027-06-15",
            "--fecha-aviso",
            "2027-06-10",
        ],
    )
    assert res_dgsfp_h.exit_code == 0, res_dgsfp_h.output
    assert "DGSFP" in res_dgsfp_h.stdout
    assert "Orden ECO/734/2004" in res_dgsfp_h.stdout
    assert "sededgsfp.gob.es" in res_dgsfp_h.stdout
    assert "[NUMERO_DE_POLIZA]" in res_dgsfp_h.stdout

    mcp_dgsfp = mcp_generate_cancellation_letter(
        expiry_date="2027-06-30",
        insurer="Verti",
        line_of_business="vida",
        document_type="reclamacion-dgsfp",
        reference_date="2027-06-15",
        notice_date="2027-06-10",
    )
    assert mcp_dgsfp["data"]["document_type"] == "reclamacion-dgsfp"
    assert mcp_dgsfp["data"]["ramo"] == "LIFE"
    assert mcp_dgsfp["data"]["insurer_sac_email"] == UNVERIFIED_CHANNEL_MARKER

    # Invalid document_type fails cleanly
    with pytest.raises(InsuranceError):
        mcp_generate_cancellation_letter(expiry_date="2027-06-30", document_type="invalido")
    assert (
        runner.invoke(
            app,
            [
                "seguros",
                "baja",
                "--vencimiento",
                "2027-06-30",
                "--tipo",
                "invalido",
                "--json",
            ],
        ).exit_code
        == 2
    )

    # 4. Prior renewal savings are NOT overwritten by a subsequent legal draft
    from peseta_cli.services.insurance import _build_demo_renewal_pair

    prev_p, curr_p = _build_demo_renewal_pair()
    prev_json = tmp_path / "prev.json"
    curr_json = tmp_path / "curr.json"
    curr_prem_field = curr_p.particular_conditions.annual_premium_eur.model_copy(
        update={"value": Decimal("400.00")}
    )
    cheaper_curr = curr_p.model_copy(
        update={
            "particular_conditions": curr_p.particular_conditions.model_copy(
                update={"annual_premium_eur": curr_prem_field}
            )
        }
    )
    prev_json.write_text(prev_p.model_dump_json(), encoding="utf-8")
    curr_json.write_text(cheaper_curr.model_dump_json(), encoding="utf-8")
    run_insurance_renewal_comparison(
        previous_pdf=prev_json,
        current_pdf=curr_json,
        reference_date=date(2026, 12, 15),
        db=db,
    )
    assert db.get_recent_analyses()["seguros"]["estimated_annual_savings_eur"] == Decimal("92.00")

    # Follow-up legal draft MUST preserve prior 92.00 EUR savings
    run_insurance_cancellation_letter(
        insurer="Mapfre",
        ramo="vida",
        document_type="baja",
        expiry_date=date(2027, 6, 30),
        reference_date=date(2027, 4, 15),
        db=db,
    )
    assert db.get_recent_analyses()["seguros"]["estimated_annual_savings_eur"] == Decimal("92.00")
