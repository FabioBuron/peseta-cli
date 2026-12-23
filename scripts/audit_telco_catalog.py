"""Auditoría de higiene e invariantes de los catálogos curados de Telco y Streaming."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from peseta_core.privacy import assert_no_pii
from peseta_core.telco import (
    TelcoOptimizationRequest,
    TelcoTariffOffer,
    optimize_telco_bundle,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_TELCO_PATH = (
    ROOT_DIR / "packages" / "core" / "src" / "peseta_core" / "data" / "telco_catalog_curated.json"
)
DEFAULT_STREAMING_PATH = (
    ROOT_DIR
    / "packages"
    / "core"
    / "src"
    / "peseta_core"
    / "data"
    / "streaming_catalog_curated.json"
)

VALID_PHYSICAL_NETWORKS = frozenset(
    {"movistar", "orange", "vodafone", "masorange", "digi", "adamo", "avatel", "multi"}
)
MAX_AGE_DAYS = 90


def audit_telco_catalogs(
    telco_path: Path = DEFAULT_TELCO_PATH,
    streaming_path: Path = DEFAULT_STREAMING_PATH,
) -> list[str]:
    """Devuelve lista de violaciones encontradas en los catálogos telco/streaming (vacía = OK)."""
    errors: list[str] = []
    telco_raw = telco_path.read_text(encoding="utf-8")
    streaming_raw = streaming_path.read_text(encoding="utf-8")

    try:
        assert_no_pii(telco_raw, context="telco_catalog_curated.json")
        assert_no_pii(streaming_raw, context="streaming_catalog_curated.json")
    except Exception as exc:
        errors.append(f"PII detectada en catálogo: {exc}")

    telco_data = json.loads(telco_raw)
    streaming_data = json.loads(streaming_raw)

    catalog_updated = date.fromisoformat(str(telco_data["updated_at"]))
    offers = telco_data.get("offers", [])
    if len(offers) < 106:
        errors.append(f"Se esperaban >= 106 ofertas telco, encontradas {len(offers)}.")

    operators = {str(o.get("operator", "")).strip() for o in offers if o.get("operator")}
    if len(operators) < 17:
        errors.append(f"Se esperaban >= 17 operadores telco, encontrados {len(operators)}.")

    streaming_ids = {
        str(s["service_id"]) for s in streaming_data.get("services", []) if "service_id" in s
    }
    if not streaming_ids:
        errors.append("Catálogo de streaming vacío o sin 'service_id'.")

    seen_ids: set[str] = set()
    for offer in offers:
        oid = str(offer.get("offer_id") or "")
        if not oid:
            errors.append("Oferta sin offer_id.")
            continue
        if oid in seen_ids:
            errors.append(f"offer_id duplicado: {oid}")
        seen_ids.add(oid)

        monthly = Decimal(str(offer.get("monthly_eur", "0")))
        if monthly <= Decimal("0"):
            errors.append(f"{oid}: monthly_eur inválido ({monthly}).")

        verified_raw = offer.get("verified_at")
        if not verified_raw:
            errors.append(f"{oid}: falta verified_at.")
        else:
            verified_dt = date.fromisoformat(str(verified_raw))
            age = (catalog_updated - verified_dt).days
            if age > MAX_AGE_DAYS:
                errors.append(
                    f"{oid}: verified_at caducado ({verified_dt}, {age} días > {MAX_AGE_DAYS})."
                )

        net = str(offer.get("network") or "").lower()
        if net not in VALID_PHYSICAL_NETWORKS:
            errors.append(f"{oid}: red móvil inválida {net!r}.")
        fnet = offer.get("fiber_network")
        if fnet is not None and str(fnet).lower() not in VALID_PHYSICAL_NETWORKS:
            errors.append(f"{oid}: red fibra inválida {fnet!r}.")

        promo_m = int(offer.get("promo_months") or 0)
        promo_p = offer.get("promo_monthly_eur")
        if promo_m > 0 and (promo_p is None or Decimal(str(promo_p)) >= monthly):
            errors.append(
                f"{oid}: promo inconsistente (promo_months={promo_m}, "
                f"promo_monthly_eur={promo_p}, monthly_eur={monthly})."
            )

        kind = str(offer.get("kind") or "")
        fiber_mbps = int(offer.get("fiber_mbps") or 0)
        has_mobile = offer.get("mobile_gb") is not None or bool(offer.get("is_unlimited_gb"))
        if kind == "convergent" and (fiber_mbps <= 0 or not has_mobile):
            errors.append(f"{oid}: convergent sin fiber_mbps>0 o mobile_gb/is_unlimited_gb.")
        elif kind == "fiber_only" and fiber_mbps <= 0:
            errors.append(f"{oid}: fiber_only sin fiber_mbps>0.")
        elif kind == "mobile_only" and not has_mobile:
            errors.append(f"{oid}: mobile_only sin mobile_gb/is_unlimited_gb.")

        op_low = str(offer.get("operator") or "").lower()
        if "silb" in op_low and not bool(offer.get("is_historical")):
            errors.append(f"{oid}: oferta histórica Silbö sin is_historical=true.")

        for plat in offer.get("included_streaming") or []:
            if str(plat) not in streaming_ids:
                errors.append(f"{oid}: plataforma streaming desconocida {plat!r}.")

    # Verificar que el optimizador excluye Silbö por defecto
    parsed_offers = [TelcoTariffOffer.model_validate(o) for o in offers]
    opt_res = optimize_telco_bundle(
        TelcoOptimizationRequest(
            min_fiber_mbps=300,
            mobile_lines_gb=[40],
            include_landline=False,
            include_historical=False,
        ),
        parsed_offers,
    )
    if any("silb" in op.lower() for op in opt_res.best_overall.operators):
        errors.append("Silbö apareció como mejor oferta por defecto con include_historical=False.")

    return errors


def main() -> int:
    errors = audit_telco_catalogs()
    if errors:
        for err in errors:
            print(f"ERROR: {err}")
        return 1
    telco_data = json.loads(DEFAULT_TELCO_PATH.read_text(encoding="utf-8"))
    offers = telco_data["offers"]
    operators = {o["operator"] for o in offers}
    print(f"OK: {len(offers)} offers, {len(operators)} operators, 0 hygiene errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
