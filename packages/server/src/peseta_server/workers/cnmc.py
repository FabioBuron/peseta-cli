"""Worker de ingesta CNMC (APIPublica en vivo + validación Pydantic + LKG + circuit breaker)."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError

from peseta_core.data import load_curated_gas_tariffs, load_curated_tariffs
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.fiscal.gas_rules import GasToll
from peseta_server.db.repository import CnmcOfferRecord, GasOfferRecord, ServerRepository
from peseta_server.http_retry import DEFAULT_HTTP_TIMEOUT, request_with_retry

logger = logging.getLogger("peseta_server.workers.cnmc")

CNMC_PUBLIC_OFFERS_URL = "https://comparador.cnmc.gob.es/api/APIPublica/ofertas"
CNMC_PUBLIC_PARAMS_URL = "https://comparador.cnmc.gob.es/api/APIPublica/parametros"
CNMC_ATTRIBUTION = (
    "Comparador de Ofertas de Energía (CNMC) — https://comparador.cnmc.gob.es (CC BY-SA 4.0)"
)

_DAYS_365 = Decimal("365")
_DAY_QUANT = Decimal("0.000001")
_MONEY_QUANT = Decimal("0.000001")
_MAX_NON_INDEXED_FIXED_FEE_EUR_MONTH = Decimal("1.00")

_MARKETER_BY_DOMAIN: dict[str, str] = {
    "acisenergia.com": "Acis Energía",
    "acsolenergia.es": "Acsol Energía",
    "adelfasenergia.es": "Adelfas Energía",
    "adienergia.com": "Adi Energía",
    "adxenergia.es": "ADX Energía",
    "agrienergia.com": "Agri-Energia",
    "airelimpioenergia.com": "Aire Limpio Energía",
    "alcanzia.es": "Alcanzia",
    "axeoenergia.es": "Axeo Energía",
    "barcelonaenergia.cat": "Barcelona Energia",
    "catgas.cat": "Catgas",
    "chcenergia.es": "CHC Energía",
    "cimaenergia.es": "Cima Energía",
    "contigoenergia.com": "Contigo Energía",
    "disagrupo.es": "DISA Energía",
    "edpenergia.es": "EDP Energía",
    "eleiaenergia.com": "Eleia Energía",
    "electricadealginet.com": "Eléctrica de Alginet",
    "electricaguadassuar.es": "Eléctrica de Guadassuar",
    "elekluz.com": "Elekluz",
    "endesa.com": "Endesa",
    "enerco2.com": "Enerco2",
    "energiaelcorteingles.es": "Sweno (El Corte Inglés)",
    "energianufri.com": "Nufri",
    "energyavm.es": "Energya VM",
    "eniplenitude.es": "Plenitude",
    "estabanell.com": "Estabanell",
    "euskaltelluzygas.com": "Euskaltel Luz y Gas",
    "fenieenergia.es": "Fenie Energía",
    "foxenergia.com": "Fox Energía",
    "galp.com": "Galp",
    "ganaenergia.com": "Gana Energía",
    "hscomercializadora.com": "HS Comercializadora",
    "iberdrola.es": "Iberdrola",
    "imaginaenergia.com": "Imagina Energía",
    "inerenergia.es": "Iner Energía",
    "integraenergia.es": "Integra Energía",
    "irisenergia.es": "Iris Energía",
    "logosenergia.es": "Logos Energía",
    "loveenergy.es": "Love Energy",
    "lucera.es": "Lucera",
    "lumisa.es": "Lumisa",
    "luzegasr.gal": "R Luz y Gas",
    "maisenerxia.com": "Mais Enerxía",
    "masmovilluzygas.es": "MásMóvil Energía",
    "masnorte.es": "Más Norte",
    "masqluz.com": "MásQLuz",
    "met.com": "MET Energía",
    "mipodo.com": "Podo",
    "nabaliaenergia.com": "Nabalia Energía",
    "naturgy.es": "Naturgy",
    "neonenergy.es": "Neon Energy",
    "nexusenergia.com": "Nexus Energía",
    "niba.es": "Niba",
    "nobe.es": "Nobe",
    "nordy.es": "Nordy",
    "numinarion.com": "Numinarion",
    "octopusenergy.es": "Octopus Energy",
    "orangeenergia.es": "Orange Energía",
    "papernest.es": "Papernest Energía",
    "pasionenergia.com": "Pasión Energía",
    "peusa.org": "PEUSA",
    "qener.es": "Qener",
    "quantiumlux.com": "Quantium Lux",
    "repsol.es": "Repsol",
    "totalenergies.es": "TotalEnergies",
    "unielectrica.com": "UniEléctrica",
    "visalia.es": "Visalia",
    "vivoenergia.es": "Vivo Energía",
    "wekiwi.es": "Wekiwi",
    "xerramcomtu.es": "Xerram Com Tu",
    "yoigoluzygas.com": "Yoigo Luz y Gas",
}

_GAS_FIXED_RE = re.compile(
    r"(?:"
    r"t[eé]rmino\s+fijo[^:=\n]{0,40}[:=]\s*(\d+(?:[.,]\d+)?)\s*(?:€|EUR)?\s*/?\s*(mes|d[ií]a)?"
    r"|(\d+(?:[.,]\d+)?)\s*(?:€|EUR)\s*/\s*(mes|d[ií]a)"
    r")",
    re.IGNORECASE,
)
_GAS_MGMT_FEE_RE = re.compile(
    r"(gesti[oó]n\s+de\s+compra[^\n:=]{0,40}[:=]\s*(\d+(?:[.,]\d+)?)\s*(?:€|EUR)\s*/\s*(mes|d[ií]a))",
    re.IGNORECASE,
)
_AVG_DAYS_PER_MONTH = Decimal("30.4375")
_GAS_VAR_DISCOUNT_RE = re.compile(
    r"precio\s+con\s+descuento\s+aplicado\s*:\s*(\d+(?:[.,]\d+)?)\s*(?:€|EUR)?\s*/?\s*k\s*w/?h",
    re.IGNORECASE,
)
_GAS_VAR_RE = re.compile(
    r"(?:"
    r"t[eé]rmino\s+(?:variable|energ[ií]a)[^:=\n]{0,65}[:=]\s*(\d+(?:[.,]\d+)?)\s*(?:€|EUR)?\s*/?\s*k\s*w/?h"
    r"|t[eé]rmino\s+(?:variable|energ[ií]a)[^\n:=]{0,40}k\s*w/?h[^\n:=]{0,30}[:=]\s*(\d+(?:[.,]\d+)?)"
    r"|(\d+(?:[.,]\d+)?)\s*(?:€|EUR)?\s*/\s*k\s*w/?h\b"
    r")",
    re.IGNORECASE,
)
_PERM_MONTHS_RE = re.compile(r"permanencia(?:\s+de)?\s+(\d{1,2})\s+mes(?:es)?", re.IGNORECASE)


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
    permanence_months: int = Field(default=0, ge=0, le=36)
    conditions_json: dict[str, Any] = Field(default_factory=dict)
    valid_from: date | None = None


class CnmcIngestResult(BaseModel):
    """Resultado auditable de un intento de ingesta CNMC."""

    status: Literal["valid", "rejected"]
    snapshot_id: int
    offer_count: int
    lkg_preserved: bool
    warnings: list[str] = Field(default_factory=list)


class CnmcLiveIngestSummary(BaseModel):
    """Resumen consolidado de ingesta CNMC en vivo para electricidad + gas."""

    status: Literal["live_ok", "partial_fallback", "circuit_open", "rejected"]
    electricity: CnmcIngestResult | None = None
    gas: CnmcIngestResult | None = None
    warnings: list[str] = Field(default_factory=list)


class CnmcCircuitBreaker:
    """Circuit breaker simple para proteger workers frente a caídas/WAF sostenidos."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 3600.0,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(0.0, cooldown_seconds)
        self.consecutive_failures = 0
        self.opened_at: float | None = None

    def is_open(self, now_monotonic: float | None = None) -> bool:
        """Devuelve True si el circuito está abierto dentro de la ventana de enfriamiento."""
        if self.opened_at is None:
            return False
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return (now - self.opened_at) < self.cooldown_seconds

    def can_attempt(self, now_monotonic: float | None = None) -> bool:
        """Indica si procede intentar petición remota (o half-open tras cooldown)."""
        return not self.is_open(now_monotonic=now_monotonic)

    def record_success(self) -> None:
        """Cierra el circuito tras una respuesta CNMC válida."""
        self.consecutive_failures = 0
        self.opened_at = None

    def record_failure(self, now_monotonic: float | None = None) -> None:
        """Incrementa fallos consecutivos y abre el circuito al alcanzar el umbral."""
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.opened_at = time.monotonic() if now_monotonic is None else now_monotonic


def _parse_dec_safe(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    cleaned = str(raw).strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _slug(value: str) -> str:
    chars = [ch.lower() if ch.isalnum() else "-" for ch in value]
    collapsed = re.sub(r"-+", "-", "".join(chars)).strip("-")
    return collapsed[:24] or "oferta"


def _resolve_marketer_name(raw_offer: dict[str, Any]) -> str:
    """Resuelve el nombre legible de comercializadora desde marca, empresa o dominio."""
    for key in ("nombreMarca", "nombreEmpresa"):
        val = raw_offer.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    for url_key in ("webOferta", "webContrato", "webParticular"):
        raw_url = raw_offer.get(url_key)
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        host = (urlparse(raw_url.strip()).hostname or "").lower().removeprefix("www.")
        if not host:
            continue
        for domain, label in _MARKETER_BY_DOMAIN.items():
            if host == domain or host.endswith(f".{domain}"):
                return label
        parts = [
            p for p in host.split(".") if p not in {"es", "com", "cat", "gal", "org", "tarifas"}
        ]
        if parts:
            return parts[0].capitalize()
    return "Comercializadora CNMC"


def _extract_permanence_months(raw_offer: dict[str, Any], *, is_gas: bool) -> int:
    sub_key = "gas" if is_gas else "electricidad"
    flag_key = "permanenciaGas" if is_gas else "permanenciaElec"
    sub = raw_offer.get(sub_key) or {}
    has_perm = bool(sub.get(flag_key))
    text = f"{raw_offer.get('descripcion') or ''}\n{raw_offer.get('infoRequisitos') or ''}"
    if match := _PERM_MONTHS_RE.search(text):
        months = int(match.group(1))
        if 0 <= months <= 36:
            return months
    return 12 if has_perm else 0


def _parse_iso_date_prefix(raw: Any) -> date | None:
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _build_offer_notes(
    item: dict[str, Any],
    *,
    extra_notes: list[str] | None = None,
) -> tuple[bool, str, str]:
    """Extrae flags de servicios obligatorios, ámbito territorial y notas legibles."""
    servicios_obligatorios = bool(item.get("serviciosObligatorios"))
    territorio = str(item.get("territorio") or "").strip()
    notes: list[str] = list(extra_notes or [])
    if servicios_obligatorios:
        notes.append("Requiere servicios obligatorios adicionales.")
    if territorio and territorio != "*****":
        notes.append("Ámbito territorial limitado.")
    return servicios_obligatorios, territorio, " ".join(notes)


def _select_active_electricity_period(
    periodos: Any,
    ref_date: date,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]] | None:
    """Selecciona el primer periodo vigente (no caducado) con franjas 2.0TD válidas."""
    if not isinstance(periodos, list) or not periodos:
        return None
    fallback: tuple[dict[str, Any], dict[str, dict[str, Any]]] | None = None
    for period in periodos:
        if not isinstance(period, dict):
            continue
        franjas = period.get("franjasElectricidad")
        if not isinstance(franjas, list):
            continue
        by_ref: dict[str, dict[str, Any]] = {}
        for fr in franjas:
            if isinstance(fr, dict) and isinstance(fr.get("refParams"), str):
                precio = fr.get("precio")
                if isinstance(precio, dict):
                    by_ref[fr["refParams"]] = precio
        if not by_ref:
            continue
        fallback = (period, by_ref)
        end_date = _parse_iso_date_prefix(period.get("fechaHasta"))
        if end_date is not None and end_date < ref_date:
            continue
        return (period, by_ref)
    return fallback


def _deduplicate_electricity_offers(
    records: list[CnmcOfferRecord],
) -> list[CnmcOfferRecord]:
    """Deduplica pares (marketer, tariff_name) conservando el más reciente y completo."""

    def _score(rec: CnmcOfferRecord) -> tuple[date, int, int, int, str]:
        cond = rec.conditions_json or {}
        is_national = 1 if cond.get("territorio") in (None, "", "*****") else 0
        has_notes = 1 if str(cond.get("notes") or "").strip() else 0
        has_green = 1 if cond.get("energia_verde") is not None else 0
        return (
            rec.valid_from or date.min,
            is_national,
            has_notes,
            has_green,
            rec.offer_id,
        )

    best_by_pair: dict[tuple[str, str], CnmcOfferRecord] = {}
    for rec in records:
        key = (rec.marketer.strip().lower(), rec.tariff_name.strip().lower())
        prev = best_by_pair.get(key)
        if prev is None or _score(rec) > _score(prev):
            best_by_pair[key] = rec
    return list(best_by_pair.values())


def parse_cnmc_public_electricity_offers(
    raw_offers: Any,
    *,
    reference_date: date | None = None,
) -> list[CnmcOfferRecord]:
    """Normaliza ofertas eléctricas domésticas 2.0TD desde /api/APIPublica/ofertas."""
    if not isinstance(raw_offers, list):
        return []

    ref_day = reference_date or datetime.now(MADRID_TZ).date()
    records: list[CnmcOfferRecord] = []
    seen_ids: set[str] = set()

    for item in raw_offers:
        if not isinstance(item, dict):
            continue
        if item.get("tipoOferta") != "Electricidad":
            continue
        if str(item.get("estado") or "").lower() != "activa":
            continue
        raw_name = str(item.get("nombreOferta") or "").strip()
        if raw_name.lower().startswith("clon "):
            continue
        elec_meta = item.get("electricidad")
        if not isinstance(elec_meta, dict):
            continue
        if str(elec_meta.get("tipoPlanElectricidad") or "").upper() == "COR":
            continue
        max_pow = _parse_dec_safe(elec_meta.get("potenciaContratadaMaxima"))
        if max_pow is not None and max_pow > Decimal("15"):
            continue

        selected = _select_active_electricity_period(item.get("periodos"), ref_day)
        if selected is None:
            continue
        p0, by_ref = selected

        p1_year = _parse_dec_safe((by_ref.get("1HORAPUNTA") or {}).get("potencia"))
        p2_year = _parse_dec_safe((by_ref.get("2HORAVALLE") or {}).get("potencia"))
        e1 = _parse_dec_safe((by_ref.get("3HORAPUNTA") or {}).get("energia"))
        e2 = _parse_dec_safe((by_ref.get("4HORALLANO") or {}).get("energia"))
        e3 = _parse_dec_safe((by_ref.get("5HORAVALLE") or {}).get("energia"))

        if None in (p1_year, p2_year, e1, e2, e3):
            continue
        assert (
            p1_year is not None
            and p2_year is not None
            and e1 is not None
            and e2 is not None
            and e3 is not None
        )
        if e1 <= 0 or e2 <= 0 or e3 <= 0 or p1_year < 0 or p2_year < 0:
            continue

        p1_day = (p1_year / _DAYS_365).quantize(_DAY_QUANT)
        p2_day = (p2_year / _DAYS_365).quantize(_DAY_QUANT)
        if p1_day >= Decimal("1.0") or p2_day >= Decimal("1.0"):
            continue
        if e1 >= Decimal("2.0") or e2 >= Decimal("2.0") or e3 >= Decimal("2.0"):
            continue

        marketer = _resolve_marketer_name(item)
        tariff_name = str(item.get("nombreOferta") or "Oferta CNMC 2.0TD").strip()[:120]
        raw_fixed_fee = _parse_dec_safe(p0.get("preciofijo")) or Decimal("0")
        indexed_fee = (
            raw_fixed_fee.quantize(Decimal("0.01"))
            if _MAX_NON_INDEXED_FIXED_FEE_EUR_MONTH < raw_fixed_fee < Decimal("50")
            else Decimal("0")
        )
        mode: Literal["fixed_24h", "three_periods", "indexed"] = (
            "fixed_24h" if (e1 == e2 == e3) else "three_periods"
        )
        perm_months = _extract_permanence_months(item, is_gas=False)
        valid_from = _parse_iso_date_prefix(item.get("fechaDesde"))

        digest_src = f"{marketer}|{tariff_name}|{e1}|{e2}|{e3}|{p1_year}|{p2_year}"
        short_hash = hashlib.sha1(digest_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        offer_id = f"cnmc-e-{_slug(marketer)}-{short_hash}"
        if offer_id in seen_ids:
            continue
        seen_ids.add(offer_id)

        serv_oblig, territorio, notes = _build_offer_notes(item)
        conditions: dict[str, Any] = {
            "source": "cnmc_public_api",
            "energia_verde": bool(elec_meta.get("energiaVerde")),
            "servicios_obligatorios": serv_oblig,
        }
        if territorio:
            conditions["territorio"] = territorio
        if notes:
            conditions["notes"] = notes

        records.append(
            CnmcOfferRecord(
                offer_id=offer_id,
                marketer=marketer,
                tariff_name=tariff_name,
                mode=mode,
                energy_p1=e1.quantize(_MONEY_QUANT),
                energy_p2=e2.quantize(_MONEY_QUANT),
                energy_p3=e3.quantize(_MONEY_QUANT),
                power_p1_day=p1_day,
                power_p2_day=p2_day,
                indexed_fee_eur_month=indexed_fee,
                permanence_months=perm_months,
                conditions_json=conditions,
                valid_from=valid_from,
            )
        )
    return _deduplicate_electricity_offers(records)


def _map_gas_toll(consumo_min: Decimal | None, consumo_max: Decimal | None) -> GasToll | None:
    if consumo_max is None:
        return None
    if consumo_max <= Decimal("5000"):
        return "RL1"
    if consumo_max <= Decimal("15000"):
        return "RL2"
    if consumo_max <= Decimal("50000") and (consumo_min is None or consumo_min < Decimal("50000")):
        return "RL3"
    return None


def _extract_gas_management_fee(desc: str) -> tuple[Decimal, str, str] | None:
    """Detecta recargos de gestión de compra (€/día o €/mes) embebidos en descripciones CNMC."""
    match = _GAS_MGMT_FEE_RE.search(desc)
    if match is None:
        return None
    val = _parse_dec_safe(match.group(2))
    unit = match.group(3).lower()
    if val is None or val <= Decimal("0") or val > Decimal("20"):
        return None
    unit_label = "€/día" if unit.startswith("d") else "€/mes"
    note = f"Incluye gestión de compra ({str(val).replace('.', ',')} {unit_label})."
    return val, unit, note


def _extract_gas_prices_from_desc(
    desc: str,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Extrae (fixed_eur_month, fixed_eur_day, variable_eur_kwh) de descripcion CNMC de gas."""
    fixed_month: Decimal | None = None
    fixed_day: Decimal | None = None

    fm = _GAS_FIXED_RE.search(desc)
    if fm is not None:
        num_raw = fm.group(1) or fm.group(3)
        unit_raw = (fm.group(2) or fm.group(4) or "mes").lower()
        val = _parse_dec_safe(num_raw)
        if val is not None and Decimal("0") <= val <= Decimal("80"):
            if unit_raw.startswith("d"):
                fixed_day = val.quantize(_MONEY_QUANT)
            else:
                fixed_month = val.quantize(_MONEY_QUANT)

    mgmt = _extract_gas_management_fee(desc)
    if mgmt is not None:
        fee_val, fee_unit, _ = mgmt
        if fee_unit.startswith("d"):
            if fixed_month is not None:
                fixed_month = (fixed_month + fee_val * _AVG_DAYS_PER_MONTH).quantize(_MONEY_QUANT)
            elif fixed_day is not None:
                fixed_day = (fixed_day + fee_val).quantize(_MONEY_QUANT)
        else:
            if fixed_month is not None:
                fixed_month = (fixed_month + fee_val).quantize(_MONEY_QUANT)
            elif fixed_day is not None:
                fixed_day = (fixed_day + fee_val / _AVG_DAYS_PER_MONTH).quantize(_MONEY_QUANT)

    var_kwh: Decimal | None = None
    dm = _GAS_VAR_DISCOUNT_RE.search(desc)
    if dm is not None:
        var_kwh = _parse_dec_safe(dm.group(1))
    if var_kwh is None:
        for vm in _GAS_VAR_RE.finditer(desc):
            raw_num = vm.group(1) or vm.group(2) or vm.group(3)
            # Evitar confundir umbrales anuales como "5.000 kWh/año" o "50000 kWh"
            candidate = _parse_dec_safe(raw_num)
            if candidate is not None and Decimal("0.01") <= candidate < Decimal("1.00"):
                var_kwh = candidate.quantize(_MONEY_QUANT)
                break

    if var_kwh is not None:
        var_kwh = var_kwh.quantize(_MONEY_QUANT)
    return fixed_month, fixed_day, var_kwh


def _build_tur_gas_offers(raw_params: Any, valid_from: date | None) -> list[GasOfferRecord]:
    """Construye TUR.1/TUR.2/TUR.3 oficiales desde /api/APIPublica/parametros (o curado)."""
    param_map: dict[str, Decimal] = {}
    if isinstance(raw_params, list):
        for p in raw_params:
            if not isinstance(p, dict):
                continue
            name = str(p.get("nombre") or "").strip()
            val = _parse_dec_safe(p.get("valor"))
            if name and val is not None:
                param_map[name] = val

    curated_tur = {t.toll: t for t in load_curated_gas_tariffs() if t.tariff_type == "TUR"}
    tur_records: list[GasOfferRecord] = []
    specs: tuple[tuple[GasToll, str, str, str], ...] = (
        ("RL1", "TUR1f", "TUR1g", "TUR.1 Gas Natural (BOE)"),
        ("RL2", "TUR2f", "TUR2g", "TUR.2 Gas Natural (BOE)"),
        ("RL3", "TUR3f", "TUR3g", "TUR.3 Gas Natural (BOE)"),
    )
    for toll, f_key, g_key, title in specs:
        fixed_m = param_map.get(f_key)
        var_kwh = param_map.get(g_key)
        if fixed_m is not None and var_kwh is not None and fixed_m > 0 and var_kwh > 0:
            tur_records.append(
                GasOfferRecord(
                    offer_id=f"tur-{toll.lower()}",
                    marketer="COR Referencia (TUR)",
                    tariff_name=title,
                    tariff_type="TUR",
                    pricing_mode="tur",
                    toll=toll,
                    fixed_eur_month=fixed_m.quantize(_MONEY_QUANT),
                    fixed_eur_day=None,
                    variable_eur_kwh=var_kwh.quantize(_MONEY_QUANT),
                    permanence_months=0,
                    conditions_json={"source": "cnmc_parametros_tur_boe"},
                    valid_from=valid_from,
                )
            )
        elif toll in curated_tur:
            fallback = curated_tur[toll]
            tur_records.append(
                GasOfferRecord(
                    offer_id=fallback.offer_id,
                    marketer=fallback.marketer,
                    tariff_name=fallback.tariff_name,
                    tariff_type="TUR",
                    pricing_mode="tur",
                    toll=toll,
                    fixed_eur_month=fallback.fixed_eur_month,
                    fixed_eur_day=fallback.fixed_eur_day,
                    variable_eur_kwh=fallback.variable_eur_kwh,
                    permanence_months=0,
                    conditions_json={"source": "curated_tur_fallback"},
                    valid_from=valid_from,
                )
            )
    return tur_records


def parse_cnmc_public_gas_offers(
    raw_offers: Any,
    raw_params: Any = None,
    *,
    reference_date: date | None = None,
) -> list[GasOfferRecord]:
    """Normaliza ofertas de Gas Natural (TUR BOE + mercado libre RL1/RL2/RL3) desde CNMC."""
    records = _build_tur_gas_offers(raw_params, reference_date)
    if not isinstance(raw_offers, list):
        return records

    seen_ids = {r.offer_id for r in records}
    for item in raw_offers:
        if not isinstance(item, dict):
            continue
        if item.get("tipoOferta") != "Gas":
            continue
        if str(item.get("estado") or "").lower() != "activa":
            continue
        gas_meta = item.get("gas")
        if not isinstance(gas_meta, dict):
            continue
        if str(gas_meta.get("tipoPlanGas") or "").upper() == "TUR":
            continue

        toll = _map_gas_toll(
            _parse_dec_safe(gas_meta.get("consumoGasMinimo")),
            _parse_dec_safe(gas_meta.get("consumoGasMaximo")),
        )
        if toll is None:
            continue

        raw_name = str(item.get("nombreOferta") or "").strip()
        if raw_name.lower().startswith("clon "):
            continue
        raw_desc = str(item.get("descripcion") or "")
        fixed_m, fixed_d, var_kwh = _extract_gas_prices_from_desc(raw_desc)
        if (fixed_m is None and fixed_d is None) or var_kwh is None:
            continue

        marketer = _resolve_marketer_name(item)
        tariff_name = str(item.get("nombreOferta") or f"Tarifa Gas {toll}").strip()[:120]
        plan_type = str(gas_meta.get("tipoPlanGas") or "").lower()
        pricing_mode: Literal["tur", "fija", "indexada"] = (
            "indexada" if "index" in plan_type else "fija"
        )
        perm_months = _extract_permanence_months(item, is_gas=True)
        valid_from = _parse_iso_date_prefix(item.get("fechaDesde"))

        mgmt_info = _extract_gas_management_fee(raw_desc)
        extra_notes = [mgmt_info[2]] if mgmt_info is not None else []
        serv_oblig, territorio, notes = _build_offer_notes(item, extra_notes=extra_notes)
        gas_conditions: dict[str, Any] = {
            "source": "cnmc_public_api",
            "servicios_obligatorios": serv_oblig,
        }
        if territorio:
            gas_conditions["territorio"] = territorio
        if notes:
            gas_conditions["notes"] = notes

        digest_src = f"{marketer}|{tariff_name}|{toll}|{fixed_m}|{fixed_d}|{var_kwh}"
        short_hash = hashlib.sha1(digest_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        offer_id = f"cnmc-g-{toll.lower()}-{_slug(marketer)}-{short_hash}"
        if offer_id in seen_ids:
            continue
        seen_ids.add(offer_id)

        records.append(
            GasOfferRecord(
                offer_id=offer_id,
                marketer=marketer,
                tariff_name=tariff_name,
                tariff_type="FREE_MARKET",
                pricing_mode=pricing_mode,
                toll=toll,
                fixed_eur_month=fixed_m,
                fixed_eur_day=fixed_d,
                variable_eur_kwh=var_kwh,
                permanence_months=perm_months,
                conditions_json=gas_conditions,
                valid_from=valid_from,
            )
        )
    return records


async def ingest_cnmc_payload(
    repo: ServerRepository,
    payload: Any,
    *,
    min_valid_offers: int = 5,
    fetched_at: datetime | None = None,
    source: str = "cnmc_live",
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
                permanence_months=parsed.permanence_months,
                conditions_json=parsed.conditions_json,
                valid_from=parsed.valid_from,
            )
        )

    valid_offers = _deduplicate_electricity_offers(valid_offers)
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

    snap_id = await repo.record_cnmc_valid_snapshot(valid_offers, fetched_at=ts, source=source)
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


async def ingest_gas_tariffs_payload(
    repo: ServerRepository,
    offers: list[GasOfferRecord],
    *,
    min_valid_offers: int = 3,
    fetched_at: datetime | None = None,
    source: str = "cnmc_live",
) -> CnmcIngestResult:
    """Valida e ingesta snapshot LKG de tarifas de Gas Natural (TUR + mercado libre)."""
    ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    if len(offers) < min_valid_offers:
        reason = (
            f"Sanity check gas CNMC fallido: {len(offers)} ofertas "
            f"(mínimo requerido: {min_valid_offers})."
        )
        snap_id = await repo.record_gas_rejected_snapshot(
            reason, offer_count=len(offers), fetched_at=ts
        )
        return CnmcIngestResult(
            status="rejected",
            snapshot_id=snap_id,
            offer_count=len(offers),
            lkg_preserved=True,
            warnings=[
                f"Ingesta CNMC gas rechazada ({reason}); se conserva el snapshot LKG anterior."
            ],
        )

    snap_id = await repo.record_gas_valid_snapshot(offers, fetched_at=ts, source=source)
    return CnmcIngestResult(
        status="valid",
        snapshot_id=snap_id,
        offer_count=len(offers),
        lkg_preserved=False,
    )


def curated_electricity_offer_records() -> list[CnmcOfferRecord]:
    """Convierte el catálogo curado local eléctrico al formato CnmcOfferRecord."""
    return [
        CnmcOfferRecord(
            offer_id=t.offer_id,
            marketer=t.marketer,
            tariff_name=t.tariff_name,
            mode="three_periods" if t.mode == "pvpc" else t.mode,
            energy_p1=t.energy_p1_eur_kwh,
            energy_p2=t.energy_p2_eur_kwh,
            energy_p3=t.energy_p3_eur_kwh,
            power_p1_day=(t.power_p1_eur_kw_year / _DAYS_365).quantize(_DAY_QUANT),
            power_p2_day=(t.power_p2_eur_kw_year / _DAYS_365).quantize(_DAY_QUANT),
            indexed_fee_eur_month=t.indexed_fee_eur_month,
            permanence_months=t.permanence_months,
            conditions_json={"source": "curated_fallback", "notes": t.notes},
        )
        for t in load_curated_tariffs()
    ]


def curated_gas_offer_records() -> list[GasOfferRecord]:
    """Convierte el catálogo curado local de gas al formato GasOfferRecord."""
    return [
        GasOfferRecord(
            offer_id=t.offer_id,
            marketer=t.marketer,
            tariff_name=t.tariff_name,
            tariff_type=t.tariff_type,
            pricing_mode=t.pricing_mode,
            toll=t.toll,
            fixed_eur_month=t.fixed_eur_month,
            fixed_eur_day=t.fixed_eur_day,
            variable_eur_kwh=t.variable_eur_kwh,
            permanence_months=t.permanence_months,
            conditions_json={"source": "curated_fallback", "notes": t.notes},
        )
        for t in load_curated_gas_tariffs()
    ]


async def fetch_and_ingest_cnmc_live(
    repo: ServerRepository,
    *,
    http_client: httpx.AsyncClient | None = None,
    breaker: CnmcCircuitBreaker | None = None,
    target_date: date | None = None,
    fetched_at: datetime | None = None,
    offers_url: str = CNMC_PUBLIC_OFFERS_URL,
    params_url: str = CNMC_PUBLIC_PARAMS_URL,
) -> CnmcLiveIngestSummary:
    """Consulta la API pública CNMC (ofertas + parámetros), ingesta LKG y protege ante WAF."""
    ts = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    if breaker is not None and not breaker.can_attempt():
        return CnmcLiveIngestSummary(
            status="circuit_open",
            warnings=["Circuit breaker CNMC abierto; se conserva el snapshot LKG vigente."],
        )

    madrid_day = target_date or ts.astimezone(MADRID_TZ).date()
    fecha_str = madrid_day.strftime("%d/%m/%Y")
    headers = {
        "Accept": "application/json",
        "User-Agent": "peseta-server/0.3 (+https://github.com/FabioBuron/peseta-cli)",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
    try:
        offers_resp = await request_with_retry(
            client, "GET", offers_url, params={"fecha": fecha_str}, headers=headers
        )
        if offers_resp.status_code != 200:
            raise RuntimeError(f"CNMC ofertas HTTP {offers_resp.status_code}")
        raw_offers = offers_resp.json()

        raw_params: Any = []
        try:
            params_resp = await request_with_retry(
                client, "GET", params_url, params={"fecha": fecha_str}, headers=headers
            )
            if params_resp.status_code == 200:
                raw_params = params_resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("No se pudo leer /APIPublica/parametros CNMC: %s", exc)
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        if breaker is not None:
            breaker.record_failure()
        reason = f"Fallo al consultar CNMC APIPublica ({type(exc).__name__}: {exc})"
        elec_snap = await repo.record_cnmc_rejected_snapshot(reason, offer_count=0, fetched_at=ts)
        gas_snap = await repo.record_gas_rejected_snapshot(reason, offer_count=0, fetched_at=ts)
        return CnmcLiveIngestSummary(
            status="rejected",
            electricity=CnmcIngestResult(
                status="rejected",
                snapshot_id=elec_snap,
                offer_count=0,
                lkg_preserved=True,
                warnings=[reason],
            ),
            gas=CnmcIngestResult(
                status="rejected",
                snapshot_id=gas_snap,
                offer_count=0,
                lkg_preserved=True,
                warnings=[reason],
            ),
            warnings=[reason],
        )
    finally:
        if owns_client:
            await client.aclose()

    elec_records = parse_cnmc_public_electricity_offers(raw_offers, reference_date=madrid_day)
    gas_records = parse_cnmc_public_gas_offers(raw_offers, raw_params, reference_date=madrid_day)

    elec_res = (
        await repo.record_cnmc_valid_snapshot(elec_records, fetched_at=ts, source="cnmc_live")
        if len(elec_records) >= 5
        else await repo.record_cnmc_rejected_snapshot(
            f"CNMC live electricidad insuficiente ({len(elec_records)} ofertas).",
            offer_count=len(elec_records),
            fetched_at=ts,
        )
    )
    elec_ingest = CnmcIngestResult(
        status="valid" if len(elec_records) >= 5 else "rejected",
        snapshot_id=elec_res,
        offer_count=len(elec_records),
        lkg_preserved=len(elec_records) < 5,
    )

    gas_ingest = await ingest_gas_tariffs_payload(
        repo, gas_records, min_valid_offers=5, fetched_at=ts, source="cnmc_live"
    )

    if elec_ingest.status == "valid" and gas_ingest.status == "valid":
        if breaker is not None:
            breaker.record_success()
        status: Literal["live_ok", "partial_fallback", "circuit_open", "rejected"] = "live_ok"
    elif elec_ingest.status == "valid" or gas_ingest.status == "valid":
        if breaker is not None:
            breaker.record_success()
        status = "partial_fallback"
    else:
        if breaker is not None:
            breaker.record_failure()
        status = "rejected"

    return CnmcLiveIngestSummary(
        status=status,
        electricity=elec_ingest,
        gas=gas_ingest,
        warnings=[*elec_ingest.warnings, *gas_ingest.warnings],
    )
