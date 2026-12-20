"""Parser determinista para URLs de códigos QR oficiales de facturas de gas CNMC."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, unquote, urlparse

from pydantic import BaseModel, Field

from peseta_core.fiscal.gas_rules import GasToll
from peseta_core.fiscal.rules import Territory, territory_from_postal_code
from peseta_core.gas.models import (
    DEFAULT_PCS_KWH_PER_M3,
    GasError,
    infer_gas_toll,
    normalize_gas_toll,
)
from peseta_core.privacy.validators import is_valid_cups, normalize_identifier

_CNMC_DOMAIN = "cnmc.gob.es"
_MAX_QR_URL_LEN = 4096
_DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d/%m/%Y")
_DAYS_365 = Decimal("365")
_CENT = Decimal("0.01")


class GasQrParseError(GasError):
    """Error tipado al validar o parsear una URL QR CNMC de Gas Natural."""


def _mask_sensitive_code(raw: str) -> str:
    """Enmascara un identificador (CUPS/CIF) evitando filtrar la cadena completa en errores."""
    norm = normalize_identifier(raw)
    if len(norm) <= 6:
        return "***"
    return f"{norm[:4]}...{norm[-2:]}"


def _mask_cups_value(cups: str) -> str:
    """Enmascara un CUPS conservando prefijo y los últimos 4 caracteres."""
    if len(cups) <= 8:
        return "***"
    return f"{cups[:4]}...{cups[-4:]}"


class CnmcGasQrInvoice(BaseModel):
    """Representación estructurada de los datos extraídos del QR CNMC de Gas Natural."""

    cups: str = Field(repr=False)
    postal_code: str
    territory: Territory
    declared_toll: GasToll | None = None
    inferred_toll: GasToll
    start_date: date
    end_date: date
    consumption_kwh: Decimal
    annual_consumption_kwh: Decimal | None = None
    billed_total_eur: Decimal | None = None
    meter_rental_eur: Decimal | None = None
    marketer_code_masked: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @property
    def billing_days(self) -> int:
        """Número de días naturales inclusivos del periodo facturado."""
        return (self.end_date - self.start_date).days + 1

    @property
    def projected_annual_kwh(self) -> Decimal:
        """Consumo anual en kWh (explícito en QR o proyectado linealmente desde el periodo)."""
        if self.annual_consumption_kwh is not None and self.annual_consumption_kwh > Decimal("0"):
            return self.annual_consumption_kwh.quantize(_CENT)
        return (self.consumption_kwh * _DAYS_365 / Decimal(self.billing_days)).quantize(_CENT)

    @property
    def cups_masked(self) -> str:
        """Devuelve el CUPS enmascarado para salidas seguras sin PII completa."""
        return _mask_cups_value(self.cups)


def _first_param(params: dict[str, list[str]], keys: tuple[str, ...]) -> tuple[str | None, str]:
    """Devuelve (clave_encontrada, valor_limpio) buscando entre alias equivalentes."""
    for key in keys:
        vals = params.get(key)
        if vals and vals[0].strip():
            raw = vals[0].strip()
            if "%" in raw:
                raw = unquote(raw).strip()
            return key, raw
    return None, ""


def _parse_decimal_aliases(
    params: dict[str, list[str]],
    keys: tuple[str, ...],
    *,
    required: bool,
    warnings: list[str] | None = None,
) -> Decimal | None:
    """Normaliza comas decimales a Decimal estricto sin usar float."""
    matched_key, raw = _first_param(params, keys)
    if matched_key is None:
        if required:
            raise GasQrParseError(
                f"Falta el parámetro obligatorio '{keys[0]}' en el QR CNMC de gas."
            )
        if warnings is not None and any(k in params for k in keys):
            present = next(k for k in keys if k in params)
            warnings.append(f"Campo opcional '{present}' vacío en QR CNMC de gas.")
        return None

    normalized = raw.replace(" ", "").replace(",", ".")
    try:
        value = Decimal(normalized)
    except InvalidOperation as exc:
        raise GasQrParseError(
            f"Valor numérico inválido en '{matched_key}' del QR CNMC de gas: {raw!r}."
        ) from exc
    if value < Decimal("0"):
        raise GasQrParseError(
            f"El parámetro '{matched_key}' no puede ser negativo en el QR de gas: {raw!r}."
        )
    return value


def _parse_date_aliases(params: dict[str, list[str]], keys: tuple[str, ...]) -> date:
    """Parsea fechas del QR CNMC de gas en formato ISO, compacto o español DD/MM/YYYY."""
    matched_key, raw = _first_param(params, keys)
    if matched_key is None:
        raise GasQrParseError(f"Falta la fecha obligatoria '{keys[0]}' en el QR CNMC de gas.")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise GasQrParseError(f"Formato de fecha no reconocido en '{matched_key}': {raw!r}.")


def _reject_electricity_qr(params: dict[str, list[str]]) -> None:
    """Rechaza claramente un QR eléctrico 2.0TD si el usuario lo pasa a `peseta gas`."""
    if any(key in params for key in ("pP1", "pP2", "cfP1", "cfP2", "cfP3")):
        raise GasQrParseError(
            "El QR aportado corresponde a electricidad (2.0TD). Analízalo con 'peseta luz'."
        )
    _, raw_t = _first_param(params, ("tarifa", "peaje", "t"))
    if raw_t and raw_t.upper().replace(" ", "") in {"2.0TD", "20TD", "3.0TD", "30TD"}:
        raise GasQrParseError(
            f"El QR aportado indica tarifa eléctrica ({raw_t}). Analízalo con 'peseta luz'."
        )


def _extract_toll_and_marketer(
    params: dict[str, list[str]],
    warnings: list[str],
) -> tuple[GasToll | None, str | None]:
    """Extrae peaje doméstico (RL1/RL2/RL3) y código de comercializadora enmascarado si existe."""
    declared_toll: GasToll | None = None
    for key in ("p", "peaje", "tarifa", "tG", "t"):
        vals = params.get(key)
        if not vals or not vals[0].strip():
            continue
        raw = vals[0].strip()
        if key == "t" and len(normalize_identifier(raw)) >= 8 and raw[0].isalpha():
            # En algunos QR `t` transporta el CIF de comercializadora en lugar del peaje.
            break
        upper = raw.upper().replace(".", "").replace("-", "").replace(" ", "")
        if upper.startswith(("RL4", "RL5", "RL6", "RL7", "RL8", "RL9", "RL10", "RL11", "4", "5")):
            raise GasQrParseError(
                f"Peaje de gas '{raw}' superior al tramo doméstico (RL1/RL2/RL3 <= 50.000 kWh/año)."
            )
        declared_toll = normalize_gas_toll(raw)
        break

    marketer_masked: str | None = None
    for key in ("cif", "cCom", "t"):
        vals = params.get(key)
        if not vals or not vals[0].strip():
            continue
        raw = vals[0].strip()
        if key == "t":
            upper = raw.upper().replace(".", "").replace("-", "").replace(" ", "")
            if upper in {"RL1", "RL2", "RL3", "1", "2", "3"}:
                continue
        marketer_masked = _mask_sensitive_code(raw)
        break

    if declared_toll is None and "peaje" in params:
        warnings.append("Campo 'peaje' vacío en QR CNMC de gas; se inferirá según el consumo.")

    return declared_toll, marketer_masked


def parse_cnmc_gas_qr(url: str) -> CnmcGasQrInvoice:
    """Parsea y valida una URL de código QR oficial de factura de gas natural CNMC."""
    cleaned = url.strip()
    if not cleaned:
        raise GasQrParseError("La URL del código QR CNMC de gas está vacía.")
    if len(cleaned) > _MAX_QR_URL_LEN:
        raise GasQrParseError(
            "La URL del QR CNMC de gas supera el tamaño máximo seguro "
            f"({_MAX_QR_URL_LEN} caracteres)."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise GasQrParseError(
            "La URL del QR CNMC de gas contiene caracteres de control no permitidos."
        )

    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise GasQrParseError(f"La URL del QR CNMC de gas no es válida: {exc}.") from exc

    if parsed.scheme.lower() != "https":
        raise GasQrParseError(
            f"El QR CNMC de gas exige esquema HTTPS obligatorio (recibido={parsed.scheme!r})."
        )
    if parsed.username is not None or parsed.password is not None or "@" in (parsed.netloc or ""):
        raise GasQrParseError(
            "La URL del QR CNMC de gas contiene credenciales o '@' no permitidos."
        )

    host = (parsed.hostname or "").lower().rstrip(".")
    valid_host = host == _CNMC_DOMAIN or host.endswith(f".{_CNMC_DOMAIN}")
    if not valid_host:
        raise GasQrParseError(
            f"La URL no corresponde a un dominio oficial de la CNMC (host={host!r})."
        )

    params = parse_qs(parsed.query, keep_blank_values=True)
    if not params:
        raise GasQrParseError("La URL del QR CNMC de gas no contiene parámetros de factura.")

    _reject_electricity_qr(params)

    _, cups_raw = _first_param(params, ("cups", "CUPS"))
    if not cups_raw:
        raise GasQrParseError("Falta el parámetro obligatorio 'cups' en el QR CNMC de gas.")
    cups = normalize_identifier(cups_raw)
    if not is_valid_cups(cups):
        masked = _mask_sensitive_code(cups_raw)
        raise GasQrParseError(f"CUPS inválido en QR CNMC de gas ({masked}).")

    _, cp_raw = _first_param(params, ("cp", "CP"))
    if not cp_raw:
        raise GasQrParseError("Falta el código postal obligatorio 'cp' en el QR CNMC de gas.")
    try:
        territory = territory_from_postal_code(cp_raw)
    except ValueError as exc:
        raise GasQrParseError(f"Código postal inválido en QR CNMC de gas: {cp_raw!r}.") from exc

    start_date = _parse_date_aliases(params, ("iniF", "fIni", "fechaIni"))
    end_date = _parse_date_aliases(params, ("finF", "fFin", "fechaFin"))
    if start_date > end_date:
        raise GasQrParseError(
            f"Periodo facturado invertido en QR CNMC de gas: "
            f"{start_date.isoformat()} > {end_date.isoformat()}."
        )

    warnings: list[str] = []
    if territory != "PENINSULA_BALEARES":
        warnings.append(
            f"Suministro de gas en territorio {territory} (cp={cp_raw}): "
            "aplica régimen fiscal especial IGIC/IPSI sin IEH general."
        )

    declared_toll, marketer_masked = _extract_toll_and_marketer(params, warnings)

    cf_kwh = _parse_decimal_aliases(
        params, ("cf", "cfG", "consumo", "c"), required=False, warnings=warnings
    )
    if cf_kwh is None:
        m3_val = _parse_decimal_aliases(
            params, ("m3", "consumoM3"), required=False, warnings=warnings
        )
        if m3_val is None:
            raise GasQrParseError("Falta el consumo facturado ('cf' o 'm3') en el QR CNMC de gas.")
        raw_pcs = _parse_decimal_aliases(params, ("pcs", "PCS"), required=False, warnings=warnings)
        pcs_val = DEFAULT_PCS_KWH_PER_M3 if raw_pcs is None else raw_pcs
        if pcs_val <= Decimal("0"):
            raise GasQrParseError("El parámetro 'pcs' del QR de gas debe ser mayor que 0.")
        cf_kwh = (m3_val * pcs_val).quantize(_CENT)
        warnings.append(
            f"Consumo en kWh convertido desde volumen del QR ({m3_val} m3 x {pcs_val} kWh/m3)."
        )

    annual_kwh = _parse_decimal_aliases(
        params, ("ca", "cAnual", "consumoAnual"), required=False, warnings=warnings
    )
    billed_total = _parse_decimal_aliases(
        params, ("imp", "importe", "impT"), required=False, warnings=warnings
    )
    meter_rental = _parse_decimal_aliases(
        params, ("al", "alq", "alquiler"), required=False, warnings=warnings
    )

    billing_days = (end_date - start_date).days + 1
    projected_kwh = (
        annual_kwh.quantize(_CENT)
        if annual_kwh is not None and annual_kwh > Decimal("0")
        else (cf_kwh * _DAYS_365 / Decimal(billing_days)).quantize(_CENT)
    )
    inferred_toll, high_vol_warn = infer_gas_toll(projected_kwh)
    if high_vol_warn:
        warnings.append(high_vol_warn)
    if declared_toll is not None and declared_toll != inferred_toll:
        warnings.append(
            f"Posible peaje de gas desajustado en QR: declarado {declared_toll}, "
            f"consumo anual proyectado ~{projected_kwh:.0f} kWh/año sugiere {inferred_toll}."
        )

    return CnmcGasQrInvoice(
        cups=cups,
        postal_code=cp_raw,
        territory=territory,
        declared_toll=declared_toll,
        inferred_toll=inferred_toll,
        start_date=start_date,
        end_date=end_date,
        consumption_kwh=cf_kwh.quantize(_CENT),
        annual_consumption_kwh=annual_kwh.quantize(_CENT) if annual_kwh is not None else None,
        billed_total_eur=billed_total.quantize(_CENT) if billed_total is not None else None,
        meter_rental_eur=meter_rental.quantize(_CENT) if meter_rental is not None else None,
        marketer_code_masked=marketer_masked,
        warnings=warnings,
    )
