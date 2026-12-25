"""Servicio CLI para optimización combinatoria de fibra, móvil y fijo (`peseta telco`)."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from peseta_cli.storage.db import LocalDatabase
from peseta_core.data import load_curated_streaming_services, load_curated_telco_catalog
from peseta_core.privacy import assert_no_pii
from peseta_core.telco import (
    MobileLineRequirement,
    StreamingServiceId,
    TelcoCatalogSource,
    TelcoError,
    TelcoNetwork,
    TelcoOptimizationOutput,
    TelcoOptimizationRequest,
    TelcoTariffOffer,
    optimize_telco_bundle,
)

if TYPE_CHECKING:
    from peseta_cli.clients.vps import VpsClient


def parse_mobile_lines_spec(raw: str | None) -> list[MobileLineRequirement]:
    """Convierte especificaciones como '50,100' o 'ilimitado,30' en requisitos tipados."""
    if raw is None:
        return [MobileLineRequirement(min_gb=50)]
    cleaned = raw.strip()
    if cleaned in {"", "0", "ninguna", "none"}:
        return []
    tokens = [tok.strip().lower() for tok in cleaned.split(",") if tok.strip()]
    if len(tokens) > 10:
        raise TelcoError("El optimizador exacto admite un máximo de 10 líneas móviles.")
    reqs: list[MobileLineRequirement] = []
    for idx, tok in enumerate(tokens, start=1):
        if tok in {"ilimitado", "ilimitada", "infinito", "unlimited", "unl"}:
            reqs.append(MobileLineRequirement(min_gb=1000, label=f"Línea {idx} (Ilimitada)"))
            continue
        numeric = tok.removesuffix("gb").strip()
        try:
            gb_val = int(numeric)
        except ValueError as exc:
            raise TelcoError(
                f"Especificación móvil inválida '{tok}'. Usa GB enteros separados por comas "
                "(ej. '50,100' o 'ilimitado,30')."
            ) from exc
        if gb_val < 0 or gb_val > 2000:
            raise TelcoError("Los GB por línea deben estar entre 0 y 2000.")
        reqs.append(MobileLineRequirement(min_gb=gb_val, label=f"Línea {idx} ({gb_val} GB)"))
    return reqs


def run_telco_optimization(
    *,
    demo: bool = False,
    min_fiber_mbps: int = 600,
    mobile_lines: list[MobileLineRequirement] | None = None,
    needs_landline: bool = False,
    requires_5g: bool = False,
    no_permanence_only: bool = False,
    include_promos: bool = False,
    include_historical: bool = False,
    networks: list[TelcoNetwork] | None = None,
    excluded_networks: list[TelcoNetwork] | None = None,
    single_operator_only: bool = False,
    streaming_services: list[StreamingServiceId] | None = None,
    current_monthly_eur: Decimal | None = None,
    cancellation_penalty_eur: Decimal | None = None,
    remaining_commitment_months: int | None = None,
    fixed_penalty: bool = False,
    top_n: int = 5,
    offline: bool = False,
    db: LocalDatabase | None = None,
    vps_client: object | None = None,
) -> TelcoOptimizationOutput:
    """Ejecuta optimización telco combinando VPS, caché SQLite local o catálogo curado."""
    if top_n < 1 or top_n > 20:
        raise TelcoError("El parámetro --top debe estar entre 1 y 20.")

    curated = load_curated_telco_catalog()
    streaming_catalog = load_curated_streaming_services()
    curated_dt = datetime(
        curated.updated_at.year,
        curated.updated_at.month,
        curated.updated_at.day,
        tzinfo=UTC,
    )

    if demo:
        demo_req = TelcoOptimizationRequest(
            min_fiber_mbps=600,
            mobile_lines=[
                MobileLineRequirement(min_gb=50, label="Línea 1"),
                MobileLineRequirement(min_gb=100, label="Línea 2"),
            ],
            needs_landline=False,
            requires_5g=requires_5g,
            no_permanence_only=no_permanence_only,
            include_promos=include_promos,
            include_historical=include_historical,
            networks=networks or [],
            excluded_networks=excluded_networks or [],
            single_operator_only=single_operator_only,
            streaming_services=streaming_services or [],
            current_monthly_eur=current_monthly_eur or Decimal("68.00"),
            cancellation_penalty_eur=cancellation_penalty_eur,
            remaining_commitment_months=remaining_commitment_months,
            fixed_penalty=fixed_penalty,
            max_combinations=top_n,
        )
        out = optimize_telco_bundle(
            demo_req,
            curated.offers,
            streaming_catalog=streaming_catalog,
            input_mode="demo",
            catalog_source="demo",
            catalog_updated_at=curated_dt,
            degraded_mode=False,
            source_label=f"demo:{curated.source}",
        )
        assert_no_pii(out.model_dump_json(), context="telco --demo")
        return out

    request = TelcoOptimizationRequest(
        min_fiber_mbps=min_fiber_mbps,
        mobile_lines=mobile_lines
        if mobile_lines is not None
        else [MobileLineRequirement(min_gb=50)],
        needs_landline=needs_landline,
        requires_5g=requires_5g,
        no_permanence_only=no_permanence_only,
        include_promos=include_promos,
        include_historical=include_historical,
        networks=networks or [],
        excluded_networks=excluded_networks or [],
        single_operator_only=single_operator_only,
        streaming_services=streaming_services or [],
        current_monthly_eur=current_monthly_eur,
        cancellation_penalty_eur=cancellation_penalty_eur,
        remaining_commitment_months=remaining_commitment_months,
        fixed_penalty=fixed_penalty,
        max_combinations=top_n,
    )

    database = db or LocalDatabase()
    from peseta_cli.clients.errors import VpsRateLimitedError, VpsUnavailableError

    active_vps: VpsClient | None = None
    if vps_client is not None:
        from peseta_cli.clients.vps import VpsClient

        active_vps = vps_client if isinstance(vps_client, VpsClient) else None
    elif not offline and (
        os.environ.get("PESETA_API_URL", "").strip() or "peseta_cli.clients.vps" in sys.modules
    ):
        from peseta_cli.clients.vps import VpsClient

        active_vps = VpsClient.from_env()

    offers: list[TelcoTariffOffer] = list(curated.offers)
    catalog_source: TelcoCatalogSource = "curated_fallback"
    catalog_updated_at: datetime | None = curated_dt
    degraded_mode = False
    source_label = f"{curated.source}:{curated.version}"
    extra_warnings: list[str] = []

    if active_vps is not None and not offline:
        load_local_catalog = False
        try:
            version, vps_src, vps_offers, vps_dt, vps_warnings = active_vps.get_telco_catalog()
            if vps_offers:
                offers_json = TypeAdapter(list[TelcoTariffOffer]).dump_json(vps_offers).decode()
                database.save_catalog_cache(
                    "telco",
                    snapshot_id=version,
                    catalog_source=vps_src,
                    payload_json=offers_json,
                    fetched_at=vps_dt,
                )
                offers = vps_offers
                catalog_source = vps_src
                catalog_updated_at = vps_dt or catalog_updated_at
                source_label = f"vps:/v1/telco/catalog ({version})"
            extra_warnings.extend(vps_warnings)
        except VpsRateLimitedError as exc:
            degraded_mode = True
            load_local_catalog = True
            retry_txt = (
                f" Reintenta en {exc.retry_after_seconds} s."
                if exc.retry_after_seconds is not None
                else ""
            )
            extra_warnings.append(
                f"Límite de peticiones en VPS para catálogo telco (HTTP 429).{retry_txt} "
                "Usando caché local o catálogo curado."
            )
        except VpsUnavailableError as exc:
            degraded_mode = True
            load_local_catalog = True
            extra_warnings.append(
                f"VPS no disponible para catálogo telco ({exc}); usando caché local o curado."
            )
        if load_local_catalog:
            cached = database.get_stale_catalog_cache("telco")
            if cached is not None:
                snap_id, _, cached_dt, payload_json = cached
                offers = TypeAdapter(list[TelcoTariffOffer]).validate_json(payload_json)
                catalog_source = "vps_lkg"
                catalog_updated_at = cached_dt
                source_label = f"sqlite:telco:{snap_id}"
    elif offline:
        cached = database.get_stale_catalog_cache("telco")
        if cached is not None:
            snap_id, _, cached_dt, payload_json = cached
            offers = TypeAdapter(list[TelcoTariffOffer]).validate_json(payload_json)
            catalog_source = "vps_lkg"
            catalog_updated_at = cached_dt
            source_label = f"sqlite:telco:{snap_id}"

    out = optimize_telco_bundle(
        request,
        offers,
        streaming_catalog=streaming_catalog,
        input_mode="manual",
        catalog_source=catalog_source,
        catalog_updated_at=catalog_updated_at,
        degraded_mode=degraded_mode,
        source_label=source_label,
    )
    if extra_warnings:
        merged_warnings = list(dict.fromkeys([*extra_warnings, *out.warnings]))
        out = out.model_copy(update={"warnings": merged_warnings})

    database.save_telco_optimization(
        request_json=request.model_dump_json(),
        best_annual_eur=out.best_overall.effective_rank_annual_eur,
        savings_annual_eur=out.annual_savings_eur,
        strategy=out.best_overall.strategy,
        catalog_source=out.catalog_source,
    )
    compact_payload = json.dumps(
        {
            "strategy": out.best_overall.strategy,
            "operators": out.best_overall.operators,
            "definitive_monthly_eur": str(out.best_overall.definitive_monthly_eur),
            "definitive_annual_eur": str(out.best_overall.definitive_annual_eur),
            "annual_savings_eur": str(out.annual_savings_eur),
            "streaming_services": list(request.streaming_services),
            "standalone_streaming_eur_month": str(out.best_overall.standalone_streaming_eur_month),
            "included_streaming": list(out.best_overall.included_streaming),
        },
        ensure_ascii=False,
    )
    database.save_recent_analysis(
        "telco",
        source=out.source,
        degraded_mode=out.degraded_mode,
        estimated_annual_savings_eur=out.annual_savings_eur,
        summary_label=(
            f"Telco {out.best_overall.strategy_label} ({', '.join(out.best_overall.operators)})"
        ),
        payload_json=compact_payload,
    )
    assert_no_pii(out.model_dump_json(), context="telco optimization")
    return out
