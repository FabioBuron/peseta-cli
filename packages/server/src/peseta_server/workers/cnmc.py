"""Worker de ingesta CNMC con validación estricta Pydantic y patrón LKG."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from peseta_server.db.repository import CnmcOfferRecord, ServerRepository


class CnmcRawOffer(BaseModel):
    """Esquema estricto y rangos plausibles para ofertas del comparador CNMC."""

    offer_id: str = Field(min_length=1)
    marketer: str = Field(min_length=1)
    tariff_name: str = Field(min_length=1)
    mode: Literal["fixed_24h", "three_periods", "indexed"] = "three_periods"
    energy_p1: Decimal = Field(gt=Decimal("0"), lt=Decimal("2.0"))
    energy_p2: Decimal = Field(gt=Decimal("0"), lt=Decimal("2.0"))
    energy_p3: Decimal = Field(gt=Decimal("0"), lt=Decimal("2.0"))
    power_p1_day: Decimal = Field(ge=Decimal("0"), lt=Decimal("1.0"))
    power_p2_day: Decimal = Field(ge=Decimal("0"), lt=Decimal("1.0"))
    indexed_fee_eur_month: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), lt=Decimal("50"))
    conditions_json: dict[str, Any] = Field(default_factory=dict)
    valid_from: date | None = None


class CnmcIngestResult(BaseModel):
    """Resultado auditable de un intento de ingesta CNMC."""

    status: Literal["valid", "rejected"]
    snapshot_id: int
    offer_count: int
    lkg_preserved: bool
    warnings: list[str] = Field(default_factory=list)


async def ingest_cnmc_payload(
    repo: ServerRepository,
    payload: Any,
    *,
    min_valid_offers: int = 5,
    fetched_at: datetime | None = None,
) -> CnmcIngestResult:
    """Valida ofertas CNMC y actualiza LKG o registra snapshot 'rejected' preservando el previo."""
    ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)

    raw_offers: Any = None
    if isinstance(payload, list):
        raw_offers = payload
    elif isinstance(payload, dict):
        for key in ("offers", "ofertas", "data"):
            if key in payload:
                raw_offers = payload[key]
                break

    if not isinstance(raw_offers, list) or len(raw_offers) == 0:
        reason = "Payload CNMC vacío o sin lista de ofertas reconocible."
        snap_id = await repo.record_cnmc_rejected_snapshot(reason, offer_count=0, fetched_at=ts)
        return CnmcIngestResult(
            status="rejected",
            snapshot_id=snap_id,
            offer_count=0,
            lkg_preserved=True,
            warnings=[f"Ingesta CNMC rechazada ({reason}); se conserva el snapshot LKG anterior."],
        )

    valid_offers: list[CnmcOfferRecord] = []
    invalid_count = 0
    for item in raw_offers:
        try:
            parsed = CnmcRawOffer.model_validate(item)
        except ValidationError:
            invalid_count += 1
            continue
        valid_offers.append(
            CnmcOfferRecord(
                offer_id=parsed.offer_id,
                marketer=parsed.marketer,
                tariff_name=parsed.tariff_name,
                mode=parsed.mode,
                energy_p1=parsed.energy_p1,
                energy_p2=parsed.energy_p2,
                energy_p3=parsed.energy_p3,
                power_p1_day=parsed.power_p1_day,
                power_p2_day=parsed.power_p2_day,
                indexed_fee_eur_month=parsed.indexed_fee_eur_month,
                conditions_json=parsed.conditions_json,
                valid_from=parsed.valid_from,
            )
        )

    if len(valid_offers) < min_valid_offers:
        reason = (
            f"Sanity check CNMC fallido: {len(valid_offers)} ofertas válidas "
            f"(mínimo requerido: {min_valid_offers}, inválidas: {invalid_count})."
        )
        snap_id = await repo.record_cnmc_rejected_snapshot(
            reason,
            offer_count=len(valid_offers),
            fetched_at=ts,
        )
        return CnmcIngestResult(
            status="rejected",
            snapshot_id=snap_id,
            offer_count=len(valid_offers),
            lkg_preserved=True,
            warnings=[f"Ingesta CNMC rechazada ({reason}); se conserva el snapshot LKG anterior."],
        )

    snap_id = await repo.record_cnmc_valid_snapshot(valid_offers, fetched_at=ts)
    warnings: list[str] = []
    if invalid_count > 0:
        warnings.append(f"CNMC: {invalid_count} ofertas descartadas por validación Pydantic.")

    return CnmcIngestResult(
        status="valid",
        snapshot_id=snap_id,
        offer_count=len(valid_offers),
        lkg_preserved=False,
        warnings=warnings,
    )
