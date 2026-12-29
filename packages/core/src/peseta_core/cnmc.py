"""Parser puro (sin HTTP) de ofertas públicas 2.0TD y gas de la API abierta de la CNMC."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import urlparse

from peseta_core.data import load_curated_gas_tariffs
from peseta_core.electricity.calendar import MADRID_TZ
from peseta_core.electricity.simulator import ElectricityTariff
from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.gas.models import GasTariff

CNMC_PUBLIC_OFFERS_URL = "https://comparador.cnmc.gob.es/api/APIPublica/ofertas"
CNMC_PUBLIC_PARAMS_URL = "https://comparador.cnmc.gob.es/api/APIPublica/parametros"
CNMC_ATTRIBUTION = (
    "Comparador de Ofertas de Energía (CNMC) — https://comparador.cnmc.gob.es (CC BY-SA 4.0)"
)

DAYS_365 = Decimal("365")
DAY_QUANT = Decimal("0.000001")
MONEY_QUANT = Decimal("0.000001")
MAX_NON_INDEXED_FIXED_FEE_EUR_MONTH = Decimal("1.00")
_AVG_DAYS_PER_MONTH = Decimal("30.4375")

MARKETER_BY_DOMAIN: dict[str, str] = {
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
_ALL_PROVINCES: tuple[str, ...] = tuple(f"{i:02d}" for i in range(1, 53))
_PENINSULA_PROVINCES: frozenset[str] = frozenset(
    p for p in _ALL_PROVINCES if p not in {"07", "35", "38", "51", "52"}
)
_BALEARES_PROVINCES: frozenset[str] = frozenset({"07"})
_CANARIAS_PROVINCES: frozenset[str] = frozenset({"35", "38"})
_CEUTA_PROVINCES: frozenset[str] = frozenset({"51"})
_MELILLA_PROVINCES: frozenset[str] = frozenset({"52"})

_TEXT_TERRITORY_RESTRICTIONS: tuple[tuple[re.Pattern[str], str, list[str], list[str]], ...] = (
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:la\s+)?pen[ií]nsula\b",
            re.IGNORECASE,
        ),
        "peninsula",
        ["peninsula"],
        [],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:las\s+|islas\s+)?baleares\b",
            re.IGNORECASE,
        ),
        "baleares",
        ["baleares"],
        ["07"],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:las\s+|islas\s+)?canarias\b",
            re.IGNORECASE,
        ),
        "canarias",
        ["canarias"],
        ["35", "38"],
    ),
    (
        re.compile(r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?ceuta\b", re.IGNORECASE),
        "ceuta",
        ["ceuta"],
        ["51"],
    ),
    (
        re.compile(r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?melilla\b", re.IGNORECASE),
        "melilla",
        ["melilla"],
        ["52"],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:catalu[ñn]a|catalunya)\b",
            re.IGNORECASE,
        ),
        "regional",
        ["peninsula"],
        ["08", "17", "25", "43"],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:pa[ií]s\s+vasco|euskadi)\b",
            re.IGNORECASE,
        ),
        "regional",
        ["peninsula"],
        ["01", "20", "48"],
    ),
    (
        re.compile(r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?galicia\b", re.IGNORECASE),
        "regional",
        ["peninsula"],
        ["15", "27", "32", "36"],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?andaluc[ií]a\b",
            re.IGNORECASE,
        ),
        "regional",
        ["peninsula"],
        ["04", "11", "14", "18", "21", "23", "29", "41"],
    ),
    (
        re.compile(
            r"\b(?:s[oó]lo|exclusiv[oa](?:\s+para)?)\s+(?:en\s+)?(?:la\s+)?comunidad\s+valenciana\b",
            re.IGNORECASE,
        ),
        "regional",
        ["peninsula"],
        ["03", "12", "46"],
    ),
)

_SURPLUS_NO_COMPAT_RE = re.compile(
    r"no\s+(?:es\s+)?compatible\s+con\s+[^\n.]{0,50}autoconsumo|"
    r"sin\s+compensaci[oó]n\s+de\s+excedentes",
    re.IGNORECASE,
)
_SURPLUS_MWH_RE = re.compile(
    r"(?:excedent\w*|compensad\w*)[^\n.;]{0,70}?(\d+(?:[.,]\d+)?)\s*(?:€|EUR)\s*/\s*mwh\b",
    re.IGNORECASE,
)
_SURPLUS_KWH_RE = re.compile(
    r"(?:excedent\w*|compensaci[oó]n\s+de\s+excedentes)[^\n.;]{0,60}?"
    r"(\d+(?:[.,]\d+)?)\s*(?:€|EUR)\s*/\s*kwh\b",
    re.IGNORECASE,
)


def _expand_cnmc_mask_provinces(token: str) -> set[str]:
    """Expande una máscara CP CNMC de 5 caracteres (ej. '0****', '07***', '46610') a prefijos."""
    cleaned = token.strip()
    if not cleaned:
        return set()
    if len(cleaned) >= 2 and cleaned[0].isdigit() and cleaned[1].isdigit():
        p = cleaned[:2]
        return {p} if p in _ALL_PROVINCES else set()
    if len(cleaned) >= 1 and cleaned[0].isdigit() and (len(cleaned) == 1 or cleaned[1] == "*"):
        first = cleaned[0]
        return {p for p in _ALL_PROVINCES if p.startswith(first)}
    return set()


def parse_cnmc_territorial_scope(
    raw_territorio: str,
    text_blob: str = "",
) -> tuple[bool, str, list[str], list[str]]:
    """Extrae (is_local_only, territorial_scope, allowed_territories, allowed_provinces)."""
    terr = raw_territorio.strip()
    if terr and terr != "*****":
        provs: set[str] = set()
        for token in terr.split(","):
            provs.update(_expand_cnmc_mask_provinces(token))
        if provs:
            has_pen_all = _PENINSULA_PROVINCES.issubset(provs)
            has_pen_any = bool(provs & _PENINSULA_PROVINCES)
            has_bal = bool(provs & _BALEARES_PROVINCES)
            has_can = bool(provs & _CANARIAS_PROVINCES)
            has_ceu = bool(provs & _CEUTA_PROVINCES)
            has_mel = bool(provs & _MELILLA_PROVINCES)

            if has_pen_all and has_bal and has_can and has_ceu and has_mel:
                return False, "nacional", [], []

            allowed_terrs: list[str] = []
            if has_pen_any:
                allowed_terrs.append("peninsula")
            if has_bal:
                allowed_terrs.append("baleares")
            if has_can:
                allowed_terrs.append("canarias")
            if has_ceu:
                allowed_terrs.append("ceuta")
            if has_mel:
                allowed_terrs.append("melilla")

            if provs == _BALEARES_PROVINCES:
                return True, "baleares", ["baleares"], ["07"]
            if provs.issubset(_CANARIAS_PROVINCES):
                return True, "canarias", ["canarias"], sorted(provs)
            if provs == _CEUTA_PROVINCES:
                return True, "ceuta", ["ceuta"], ["51"]
            if provs == _MELILLA_PROVINCES:
                return True, "melilla", ["melilla"], ["52"]
            if has_pen_all and not has_bal and not has_can and not has_ceu and not has_mel:
                return True, "peninsula", ["peninsula"], sorted(provs)
            if has_pen_all and has_bal and not has_can and not has_ceu and not has_mel:
                return True, "peninsula_baleares", ["peninsula", "baleares"], sorted(provs)
            return True, "regional", allowed_terrs, sorted(provs)

    if text_blob:
        for pattern, scope, allowed_terrs, allowed_provs in _TEXT_TERRITORY_RESTRICTIONS:
            if pattern.search(text_blob):
                return True, scope, list(allowed_terrs), list(allowed_provs)

    return False, "nacional", [], []


def resolve_territory_label(*, postal_code: str | None, territory: str | None = None) -> str:
    """Resuelve etiqueta canónica (peninsula/baleares/canarias/ceuta/melilla) desde CP o texto."""
    if postal_code:
        prefix = postal_code.strip()[:2]
        if prefix == "07":
            return "baleares"
        if prefix in {"35", "38"}:
            return "canarias"
        if prefix == "51":
            return "ceuta"
        if prefix == "52":
            return "melilla"
        if prefix.isdigit() and 1 <= int(prefix) <= 52:
            return "peninsula"
    if territory:
        low = territory.strip().lower()
        if "canarias" in low:
            return "canarias"
        if "ceuta" in low:
            return "ceuta"
        if "melilla" in low:
            return "melilla"
        if "peninsula" in low or "península" in low:
            return "peninsula"
        if "baleares" in low or "balears" in low:
            return "baleares"
    return "peninsula"


def is_offer_allowed_for_location(
    *,
    is_local_only: bool,
    territorial_scope: str,
    allowed_territories: list[str],
    allowed_provinces: list[str],
    postal_code: str | None = None,
    territory_label: str | None = None,
) -> bool:
    """Indica si una tarifa CNMC está disponible para el CP/territorio del usuario."""
    if not is_local_only and territorial_scope == "nacional":
        return True
    user_label = resolve_territory_label(postal_code=postal_code, territory=territory_label)
    cp_prefix = postal_code.strip()[:2] if postal_code and len(postal_code.strip()) >= 2 else ""
    if allowed_provinces:
        if cp_prefix and cp_prefix.isdigit():
            return cp_prefix in allowed_provinces
        if allowed_territories:
            return user_label in allowed_territories
        return False
    if allowed_territories:
        return user_label in allowed_territories
    return True


def extract_surplus_compensation_eur_kwh(text: str) -> Decimal | None:
    """Extrae precio de compensación de excedentes solares (EUR/kWh) desde texto CNMC."""
    if not text:
        return None
    if _SURPLUS_NO_COMPAT_RE.search(text):
        return Decimal("0")
    if match_kwh := _SURPLUS_KWH_RE.search(text):
        val = parse_dec_safe(match_kwh.group(1))
        if val is not None and Decimal("0") <= val <= Decimal("0.50"):
            return val.quantize(MONEY_QUANT)
    if match_mwh := _SURPLUS_MWH_RE.search(text):
        val_mwh = parse_dec_safe(match_mwh.group(1))
        if val_mwh is not None and Decimal("0") <= val_mwh <= Decimal("500"):
            return (val_mwh / Decimal("1000")).quantize(MONEY_QUANT)
    return None


def parse_dec_safe(raw: Any) -> Decimal | None:
    """Convierte cadenas numéricas españolas o valores primitivos a Decimal sin lanzar."""
    if raw is None or isinstance(raw, bool):
        return None
    cleaned = str(raw).strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def slugify_offer(value: str) -> str:
    """Genera un identificador corto ASCII seguro para IDs de oferta CNMC."""
    chars = [ch.lower() if ch.isalnum() else "-" for ch in value]
    collapsed = re.sub(r"-+", "-", "".join(chars)).strip("-")
    return collapsed[:24] or "oferta"


def resolve_marketer_name(raw_offer: dict[str, Any]) -> str:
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
        for domain, label in MARKETER_BY_DOMAIN.items():
            if host == domain or host.endswith(f".{domain}"):
                return label
        parts = [
            p for p in host.split(".") if p not in {"es", "com", "cat", "gal", "org", "tarifas"}
        ]
        if parts:
            return parts[0].capitalize()
    return "Comercializadora CNMC"


def extract_permanence_months(raw_offer: dict[str, Any], *, is_gas: bool) -> int:
    """Extrae los meses de permanencia desde flag y texto descriptivo CNMC."""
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


def parse_iso_date_prefix(raw: Any) -> date | None:
    """Parsea el prefijo YYYY-MM-DD de una fecha ISO devuelta por CNMC."""
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def build_offer_notes(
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


def select_active_electricity_period(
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
        end_date = parse_iso_date_prefix(period.get("fechaHasta"))
        if end_date is not None and end_date < ref_date:
            continue
        return (period, by_ref)
    return fallback


def map_gas_toll(consumo_min: Decimal | None, consumo_max: Decimal | None) -> GasToll | None:
    """Mapea los umbrales anuales de consumo CNMC al peaje doméstico RL1/RL2/RL3."""
    if consumo_max is None:
        return None
    if consumo_max <= Decimal("5000"):
        return "RL1"
    if consumo_max <= Decimal("15000"):
        return "RL2"
    if consumo_max <= Decimal("50000") and (consumo_min is None or consumo_min < Decimal("50000")):
        return "RL3"
    return None


def extract_gas_management_fee(desc: str) -> tuple[Decimal, str, str] | None:
    """Detecta recargos de gestión de compra (€/día o €/mes) embebidos en descripciones CNMC."""
    match = _GAS_MGMT_FEE_RE.search(desc)
    if match is None:
        return None
    val = parse_dec_safe(match.group(2))
    unit = match.group(3).lower()
    if val is None or val <= Decimal("0") or val > Decimal("20"):
        return None
    unit_label = "€/día" if unit.startswith("d") else "€/mes"
    note = f"Incluye gestión de compra ({str(val).replace('.', ',')} {unit_label})."
    return val, unit, note


def extract_gas_prices_from_desc(
    desc: str,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Extrae (fixed_eur_month, fixed_eur_day, variable_eur_kwh) de descripcion CNMC de gas."""
    fixed_month: Decimal | None = None
    fixed_day: Decimal | None = None

    fm = _GAS_FIXED_RE.search(desc)
    if fm is not None:
        num_raw = fm.group(1) or fm.group(3)
        unit_raw = (fm.group(2) or fm.group(4) or "mes").lower()
        val = parse_dec_safe(num_raw)
        if val is not None and Decimal("0") <= val <= Decimal("80"):
            if unit_raw.startswith("d"):
                fixed_day = val.quantize(MONEY_QUANT)
            else:
                fixed_month = val.quantize(MONEY_QUANT)

    mgmt = extract_gas_management_fee(desc)
    if mgmt is not None:
        fee_val, fee_unit, _ = mgmt
        if fee_unit.startswith("d"):
            if fixed_month is not None:
                fixed_month = (fixed_month + fee_val * _AVG_DAYS_PER_MONTH).quantize(MONEY_QUANT)
            elif fixed_day is not None:
                fixed_day = (fixed_day + fee_val).quantize(MONEY_QUANT)
        else:
            if fixed_month is not None:
                fixed_month = (fixed_month + fee_val).quantize(MONEY_QUANT)
            elif fixed_day is not None:
                fixed_day = (fixed_day + fee_val / _AVG_DAYS_PER_MONTH).quantize(MONEY_QUANT)

    var_kwh: Decimal | None = None
    dm = _GAS_VAR_DISCOUNT_RE.search(desc)
    if dm is not None:
        var_kwh = parse_dec_safe(dm.group(1))
    if var_kwh is None:
        for vm in _GAS_VAR_RE.finditer(desc):
            raw_num = vm.group(1) or vm.group(2) or vm.group(3)
            candidate = parse_dec_safe(raw_num)
            if candidate is not None and Decimal("0.01") <= candidate < Decimal("1.00"):
                var_kwh = candidate.quantize(MONEY_QUANT)
                break

    if var_kwh is not None:
        var_kwh = var_kwh.quantize(MONEY_QUANT)
    return fixed_month, fixed_day, var_kwh


def _deduplicate_electricity_items(
    items: list[tuple[ElectricityTariff, date | None, str, bool]],
) -> list[ElectricityTariff]:
    def _score(
        entry: tuple[ElectricityTariff, date | None, str, bool],
    ) -> tuple[date, int, int, int, str]:
        tariff, valid_from, territorio, has_green = entry
        is_national = 1 if territorio in ("", "*****") else 0
        has_notes = 1 if tariff.notes.strip() else 0
        return (
            valid_from or date.min,
            is_national,
            has_notes,
            1 if has_green else 0,
            tariff.offer_id,
        )

    best_by_pair: dict[tuple[str, str], tuple[ElectricityTariff, date | None, str, bool]] = {}
    for entry in items:
        tariff = entry[0]
        key = (tariff.marketer.strip().lower(), tariff.tariff_name.strip().lower())
        prev = best_by_pair.get(key)
        if prev is None or _score(entry) > _score(prev):
            best_by_pair[key] = entry
    return [entry[0] for entry in best_by_pair.values()]


def parse_cnmc_electricity_tariffs(
    raw_offers: Any,
    *,
    reference_date: date | None = None,
) -> list[ElectricityTariff]:
    """Normaliza ofertas eléctricas domésticas 2.0TD a ElectricityTariff sin depender del VPS."""
    if not isinstance(raw_offers, list):
        return []

    ref_day = reference_date or datetime.now(MADRID_TZ).date()
    entries: list[tuple[ElectricityTariff, date | None, str, bool]] = []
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
        max_pow = parse_dec_safe(elec_meta.get("potenciaContratadaMaxima"))
        if max_pow is not None and max_pow > Decimal("15"):
            continue

        selected = select_active_electricity_period(item.get("periodos"), ref_day)
        if selected is None:
            continue
        p0, by_ref = selected

        p1_year = parse_dec_safe((by_ref.get("1HORAPUNTA") or {}).get("potencia"))
        p2_year = parse_dec_safe((by_ref.get("2HORAVALLE") or {}).get("potencia"))
        e1 = parse_dec_safe((by_ref.get("3HORAPUNTA") or {}).get("energia"))
        e2 = parse_dec_safe((by_ref.get("4HORALLANO") or {}).get("energia"))
        e3 = parse_dec_safe((by_ref.get("5HORAVALLE") or {}).get("energia"))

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

        p1_day = (p1_year / DAYS_365).quantize(DAY_QUANT)
        p2_day = (p2_year / DAYS_365).quantize(DAY_QUANT)
        if p1_day >= Decimal("1.0") or p2_day >= Decimal("1.0"):
            continue
        if e1 >= Decimal("2.0") or e2 >= Decimal("2.0") or e3 >= Decimal("2.0"):
            continue

        marketer = resolve_marketer_name(item)
        tariff_name = str(item.get("nombreOferta") or "Oferta CNMC 2.0TD").strip()[:120]
        raw_fixed_fee = parse_dec_safe(p0.get("preciofijo")) or Decimal("0")
        indexed_fee = (
            raw_fixed_fee.quantize(Decimal("0.01"))
            if MAX_NON_INDEXED_FIXED_FEE_EUR_MONTH < raw_fixed_fee < Decimal("50")
            else Decimal("0")
        )
        mode: Literal["fixed_24h", "three_periods", "indexed"] = (
            "fixed_24h" if (e1 == e2 == e3) else "three_periods"
        )
        perm_months = extract_permanence_months(item, is_gas=False)
        valid_from = parse_iso_date_prefix(item.get("fechaDesde"))

        digest_src = f"{marketer}|{tariff_name}|{e1}|{e2}|{e3}|{p1_year}|{p2_year}"
        short_hash = hashlib.sha1(digest_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        offer_id = f"cnmc-e-{slugify_offer(marketer)}-{short_hash}"
        if offer_id in seen_ids:
            continue
        seen_ids.add(offer_id)

        _, territorio, notes = build_offer_notes(item)
        text_blob = f"{item.get('descripcion') or ''}\n{item.get('infoRequisitos') or ''}"
        is_local_only, terr_scope, allowed_terrs, allowed_provs = parse_cnmc_territorial_scope(
            territorio, text_blob
        )
        surplus_rate = extract_surplus_compensation_eur_kwh(text_blob)
        tariff = ElectricityTariff(
            offer_id=offer_id,
            marketer=marketer,
            tariff_name=tariff_name,
            mode=mode,
            power_p1_eur_kw_year=p1_year.quantize(Decimal("0.01")),
            power_p2_eur_kw_year=p2_year.quantize(Decimal("0.01")),
            energy_p1_eur_kwh=e1.quantize(MONEY_QUANT),
            energy_p2_eur_kwh=e2.quantize(MONEY_QUANT),
            energy_p3_eur_kwh=e3.quantize(MONEY_QUANT),
            indexed_fee_eur_month=indexed_fee,
            permanence_months=perm_months,
            notes=notes,
            is_local_only=is_local_only,
            territorial_scope=terr_scope,
            allowed_territories=allowed_terrs,
            allowed_provinces=allowed_provs,
            surplus_compensation_eur_kwh=surplus_rate,
        )
        entries.append((tariff, valid_from, territorio, bool(elec_meta.get("energiaVerde"))))
    return _deduplicate_electricity_items(entries)


def _build_tur_gas_tariffs(raw_params: Any) -> list[GasTariff]:
    param_map: dict[str, Decimal] = {}
    if isinstance(raw_params, list):
        for p in raw_params:
            if not isinstance(p, dict):
                continue
            name = str(p.get("nombre") or "").strip()
            val = parse_dec_safe(p.get("valor"))
            if name and val is not None:
                param_map[name] = val

    curated_tur = {t.toll: t for t in load_curated_gas_tariffs() if t.tariff_type == "TUR"}
    tariffs: list[GasTariff] = []
    specs: tuple[tuple[GasToll, str, str, str], ...] = (
        ("RL1", "TUR1f", "TUR1g", "TUR.1 Gas Natural (BOE)"),
        ("RL2", "TUR2f", "TUR2g", "TUR.2 Gas Natural (BOE)"),
        ("RL3", "TUR3f", "TUR3g", "TUR.3 Gas Natural (BOE)"),
    )
    for toll, f_key, g_key, title in specs:
        fixed_m = param_map.get(f_key)
        var_kwh = param_map.get(g_key)
        if fixed_m is not None and var_kwh is not None and fixed_m > 0 and var_kwh > 0:
            tariffs.append(
                GasTariff(
                    offer_id=f"tur-{toll.lower()}",
                    marketer="COR Referencia (TUR)",
                    tariff_name=title,
                    tariff_type="TUR",
                    pricing_mode="tur",
                    toll=toll,
                    fixed_eur_month=fixed_m.quantize(MONEY_QUANT),
                    fixed_eur_day=None,
                    variable_eur_kwh=var_kwh.quantize(MONEY_QUANT),
                    permanence_months=0,
                    notes="Tarifa regulada TUR vigente según parámetros CNMC/BOE.",
                )
            )
        elif toll in curated_tur:
            tariffs.append(curated_tur[toll])
    return tariffs


def parse_cnmc_gas_tariffs(
    raw_offers: Any,
    raw_params: Any = None,
    *,
    reference_date: date | None = None,
) -> list[GasTariff]:
    """Normaliza tarifas de gas (TUR BOE + mercado libre RL1/RL2/RL3) sin depender del VPS."""
    del reference_date  # reservado para paridad con firma de peseta_server
    tariffs = _build_tur_gas_tariffs(raw_params)
    if not isinstance(raw_offers, list):
        return tariffs

    seen_ids = {t.offer_id for t in tariffs}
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

        toll = map_gas_toll(
            parse_dec_safe(gas_meta.get("consumoGasMinimo")),
            parse_dec_safe(gas_meta.get("consumoGasMaximo")),
        )
        if toll is None:
            continue

        raw_name = str(item.get("nombreOferta") or "").strip()
        if raw_name.lower().startswith("clon "):
            continue
        raw_desc = str(item.get("descripcion") or "")
        fixed_m, fixed_d, var_kwh = extract_gas_prices_from_desc(raw_desc)
        if (fixed_m is None and fixed_d is None) or var_kwh is None:
            continue

        marketer = resolve_marketer_name(item)
        tariff_name = str(item.get("nombreOferta") or f"Tarifa Gas {toll}").strip()[:120]
        plan_type = str(gas_meta.get("tipoPlanGas") or "").lower()
        pricing_mode: Literal["tur", "fija", "indexada"] = (
            "indexada" if "index" in plan_type else "fija"
        )
        perm_months = extract_permanence_months(item, is_gas=True)
        mgmt_info = extract_gas_management_fee(raw_desc)
        extra_notes = [mgmt_info[2]] if mgmt_info is not None else []
        _, territorio_gas, notes = build_offer_notes(item, extra_notes=extra_notes)
        text_blob_gas = f"{raw_desc}\n{item.get('infoRequisitos') or ''}"
        is_local_gas, terr_scope_gas, allowed_terrs_gas, allowed_provs_gas = (
            parse_cnmc_territorial_scope(territorio_gas, text_blob_gas)
        )

        digest_src = f"{marketer}|{tariff_name}|{toll}|{fixed_m}|{fixed_d}|{var_kwh}"
        short_hash = hashlib.sha1(digest_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        offer_id = f"cnmc-g-{toll.lower()}-{slugify_offer(marketer)}-{short_hash}"
        if offer_id in seen_ids:
            continue
        seen_ids.add(offer_id)

        tariffs.append(
            GasTariff(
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
                notes=notes,
                is_local_only=is_local_gas,
                territorial_scope=terr_scope_gas,
                allowed_territories=allowed_terrs_gas,
                allowed_provinces=allowed_provs_gas,
            )
        )
    return tariffs
