"""Parser determinista para URLs de códigos QR oficiales de facturas CNMC."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, Field

from peseta_core.electricity.errors import QrParseError, UnsupportedTariffError
from peseta_core.fiscal.rules import Territory, territory_from_postal_code
from peseta_core.privacy.validators import is_valid_cups, normalize_identifier

_CNMC_DOMAIN = "cnmc.gob.es"
_MAX_QR_URL_LEN = 4096
_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d/%m/%Y")


class CnmcQrInvoice(BaseModel):
    """Representación estructurada de los datos extraídos del QR CNMC 2.0TD."""

    cups: str
    postal_code: str
    territory: Territory
    tariff_code: Literal["2.0TD"] = "2.0TD"
    start_date: date
    end_date: date
    contracted_power_p1_kw: Decimal
    contracted_power_p2_kw: Decimal
    consumption_p1_kwh: Decimal
    consumption_p2_kwh: Decimal
    consumption_p3_kwh: Decimal
    billed_total_eur: Decimal
    bono_social_active: bool = False
    bono_social_discount_rate: Decimal = Decimal("0.00")
    bono_social_severe: bool = False
    meter_rental_eur: Decimal | None = None
    has_self_consumption: bool = False
    warnings: list[str] = Field(default_factory=list)

    @property
    def billing_days(self) -> int:
        """Número de días naturales inclusivos del periodo facturado."""
        return (self.end_date - self.start_date).days + 1

    @property
    def total_consumption_kwh(self) -> Decimal:
        """Suma total de energía facturada en los tres periodos."""
        return self.consumption_p1_kwh + self.consumption_p2_kwh + self.consumption_p3_kwh

    @property
    def cups_masked(self) -> str:
        """Devuelve el CUPS enmascarado para salidas seguras sin PII completa."""
        if len(self.cups) <= 8:
            return "***"
        return f"{self.cups[:4]}...{self.cups[-4:]}"


def _parse_decimal(
    params: dict[str, list[str]],
    key: str,
    *,
    required: bool,
    default: Decimal | None = None,
    warnings: list[str] | None = None,
) -> Decimal | None:
    """Normaliza comas decimales a Decimal estricto sin usar float."""
    raw_list = params.get(key)
    raw = raw_list[0].strip() if raw_list else ""
    if not raw:
        if required:
            raise QrParseError(f"Falta el parámetro obligatorio '{key}' en el QR CNMC.")
        if warnings is not None and key in params:
            warnings.append(
                f"Campo opcional '{key}' vacío en QR CNMC; se aplica valor por defecto."
            )
        return default

    normalized = raw.replace(" ", "").replace(",", ".")
    try:
        value = Decimal(normalized)
    except InvalidOperation as exc:
        raise QrParseError(f"Valor numérico inválido en '{key}': {raw!r}.") from exc
    if value < Decimal("0"):
        raise QrParseError(f"El parámetro '{key}' no puede ser negativo: {raw!r}.")
    return value


def _parse_date(params: dict[str, list[str]], key: str) -> date:
    """Parsea fechas en formatos habituales del QR CNMC."""
    raw_list = params.get(key)
    raw = raw_list[0].strip() if raw_list else ""
    if not raw:
        raise QrParseError(f"Falta la fecha obligatoria '{key}' en el QR CNMC.")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise QrParseError(f"Formato de fecha no reconocido en '{key}': {raw!r}.")


def _parse_bool(params: dict[str, list[str]], key: str, warnings: list[str]) -> bool:
    """Interpreta banderas booleanas heterogéneas en la URL QR CNMC."""
    raw_list = params.get(key)
    raw = raw_list[0].strip().lower() if raw_list else ""
    if not raw:
        if key in params:
            warnings.append(f"Campo opcional '{key}' vacío en QR CNMC; se asume desactivado.")
        return False
    if raw in {"1", "s", "si", "sí", "true", "y", "yes"}:
        return True
    if raw in {"0", "n", "no", "false"}:
        return False
    raise QrParseError(f"Valor booleano inválido en '{key}': {raw!r}.")


def _validate_tariff_20td(params: dict[str, list[str]]) -> None:
    """Comprueba que la tarifa pertenezca a 2.0TD y rechaza otros peajes."""
    tariff_raw = ""
    for key in ("tarifa", "peaje", "t"):
        vals = params.get(key)
        if vals and vals[0].strip():
            tariff_raw = vals[0].strip().upper().replace(" ", "")
            break

    if tariff_raw and tariff_raw not in {"2.0TD", "20TD"}:
        raise UnsupportedTariffError(
            f"Tarifa '{tariff_raw}' no soportada en v1; solo se admite 2.0TD."
        )

    for extra_key in ("pP3", "pP4", "pP5", "pP6", "cfP4", "cfP5", "cfP6"):
        vals = params.get(extra_key)
        if not vals or not vals[0].strip():
            continue
        extra_val = _parse_decimal(params, extra_key, required=False, default=Decimal("0"))
        if extra_val is not None and extra_val > Decimal("0"):
            raise UnsupportedTariffError(
                f"El parámetro '{extra_key}={extra_val}' indica una tarifa superior a 2.0TD."
            )


def parse_cnmc_qr(url: str) -> CnmcQrInvoice:
    """Parsea y valida una URL de código QR oficial de factura eléctrica CNMC."""
    cleaned = url.strip()
    if not cleaned:
        raise QrParseError("La URL del código QR CNMC está vacía.")
    if len(cleaned) > _MAX_QR_URL_LEN:
        raise QrParseError(
            f"La URL del QR CNMC supera el tamaño máximo seguro ({_MAX_QR_URL_LEN} caracteres)."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise QrParseError("La URL del QR CNMC contiene caracteres de control no permitidos.")

    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise QrParseError(f"La URL del QR CNMC no es válida: {exc}.") from exc

    host = (parsed.hostname or "").lower().rstrip(".")
    valid_host = host == _CNMC_DOMAIN or host.endswith(f".{_CNMC_DOMAIN}")
    if parsed.scheme not in {"http", "https"} or not valid_host:
        raise QrParseError(
            f"La URL no corresponde a un dominio oficial del comparador CNMC (host={host!r})."
        )

    params = parse_qs(parsed.query, keep_blank_values=True)
    if not params:
        raise QrParseError("La URL del QR CNMC no contiene parámetros de factura.")

    _validate_tariff_20td(params)

    cups_raw = (params.get("cups") or [""])[0]
    cups = normalize_identifier(cups_raw)
    if not is_valid_cups(cups):
        raise QrParseError(f"CUPS inválido en QR CNMC: {cups_raw!r}.")

    cp_raw = (params.get("cp") or [""])[0].strip()
    try:
        territory = territory_from_postal_code(cp_raw)
    except ValueError as exc:
        raise QrParseError(f"Código postal inválido en QR CNMC: {cp_raw!r}.") from exc

    start_date = _parse_date(params, "iniF")
    end_date = _parse_date(params, "finF")
    if start_date > end_date:
        raise QrParseError(
            f"Periodo facturado invertido: {start_date.isoformat()} > {end_date.isoformat()}."
        )

    warnings: list[str] = []
    if territory != "PENINSULA_BALEARES":
        warnings.append(
            f"Suministro en territorio {territory} (cp={cp_raw}): "
            "aplica régimen fiscal especial IGIC/IPSI en lugar de IVA."
        )

    p1_kw = _parse_decimal(params, "pP1", required=True)
    p2_kw = _parse_decimal(params, "pP2", required=True)
    cf_p1 = _parse_decimal(params, "cfP1", required=True)
    cf_p2 = _parse_decimal(params, "cfP2", required=True)
    cf_p3 = _parse_decimal(params, "cfP3", required=True)
    imp = _parse_decimal(params, "imp", required=True)
    assert p1_kw is not None
    assert p2_kw is not None
    assert cf_p1 is not None
    assert cf_p2 is not None
    assert cf_p3 is not None
    assert imp is not None

    bono_social = _parse_bool(params, "bs", warnings)
    bono_severe = _parse_bool(params, "bsSev", warnings) if "bsSev" in params else False
    bs_discount_raw = _parse_decimal(
        params,
        "bsDto",
        required=False,
        default=Decimal("0.25") if bono_social else Decimal("0.00"),
    )
    assert bs_discount_raw is not None
    bs_discount_rate = (
        bs_discount_raw / Decimal("100") if bs_discount_raw > Decimal("1") else bs_discount_raw
    )
    if not bono_social:
        bs_discount_rate = Decimal("0.00")

    meter_rental = _parse_decimal(params, "al", required=False, default=None, warnings=warnings)

    autoconsumo_flag = False
    if "autoconsumo" in params:
        autoconsumo_flag = _parse_bool(params, "autoconsumo", warnings)
    elif "fA" in params:
        fa_val = _parse_decimal(params, "fA", required=False, default=None, warnings=warnings)
        autoconsumo_flag = fa_val is not None and fa_val > Decimal("0")

    return CnmcQrInvoice(
        cups=cups,
        postal_code=cp_raw,
        territory=territory,
        start_date=start_date,
        end_date=end_date,
        contracted_power_p1_kw=p1_kw,
        contracted_power_p2_kw=p2_kw,
        consumption_p1_kwh=cf_p1,
        consumption_p2_kwh=cf_p2,
        consumption_p3_kwh=cf_p3,
        billed_total_eur=imp,
        bono_social_active=bono_social,
        bono_social_discount_rate=bs_discount_rate,
        bono_social_severe=bono_severe,
        meter_rental_eur=meter_rental,
        has_self_consumption=autoconsumo_flag,
        warnings=warnings,
    )
