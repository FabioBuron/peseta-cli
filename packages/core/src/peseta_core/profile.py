"""Modelo tipado de perfil de usuario local-first y helpers de conversión."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from peseta_core.fiscal.rules import Territory
from peseta_core.fuel.brands import (
    FuelBrandFilter,
    parse_brand_discounts,
    parse_brand_inputs,
    validate_brand_filter,
)
from peseta_core.fuel.models import FuelType, normalize_fuel_type

ProfileTerritory = Literal["peninsula", "baleares", "canarias", "ceuta", "melilla"]
BonoSocialLevel = Literal["ninguno", "vulnerable", "vulnerable_severo"]
ProfileFuelType = Literal["G95E5", "G98E5", "GOA", "GOA+", "GLP"]
ProfileFieldSource = Literal["perfil", "fabrica"]
McpProfilePolicy = Literal["ask", "always", "never"]

PROFILE_FIELDS: tuple[str, ...] = (
    "territorio",
    "bono_social",
    "carburante",
    "consumo_l_100km",
    "litros_repostaje",
    "potencia_p1_kw",
    "potencia_p2_kw",
    "bateria_kwh",
    "consumo_ev_kwh_100km",
    "potencia_max_dc_kw",
    "margen_llegada_pct",
    "deposito_litros",
    "margen_reserva_pct",
    "excluir_low_cost",
    "solo_primeras_marcas",
    "marcas_preferidas",
    "marcas_excluidas",
    "descuentos_marca",
    "evitar_peajes",
)

_TERRITORY_ALIASES: dict[str, ProfileTerritory] = {
    "peninsula": "peninsula",
    "peninsular": "peninsula",
    "espeninsula": "peninsula",
    "baleares": "baleares",
    "illesbalears": "baleares",
    "islasbaleares": "baleares",
    "canarias": "canarias",
    "islascanarias": "canarias",
    "ceuta": "ceuta",
    "melilla": "melilla",
}

_BONO_SOCIAL_ALIASES: dict[str, BonoSocialLevel] = {
    "ninguno": "ninguno",
    "no": "ninguno",
    "none": "ninguno",
    "sinbono": "ninguno",
    "vulnerable": "vulnerable",
    "vulnerablesevero": "vulnerable_severo",
    "severo": "vulnerable_severo",
}

_MCP_POLICY_ALIASES: dict[str, McpProfilePolicy] = {
    "ask": "ask",
    "preguntar": "ask",
    "always": "always",
    "siempre": "always",
    "never": "never",
    "nunca": "never",
    "nuevo": "never",
    "ignorar": "never",
}

_TERRITORY_DEFAULT_CP: dict[ProfileTerritory, str] = {
    "peninsula": "28013",
    "baleares": "07001",
    "canarias": "35001",
    "ceuta": "51001",
    "melilla": "52001",
}

_TERRITORY_TO_FISCAL: dict[ProfileTerritory, Territory] = {
    "peninsula": "PENINSULA_BALEARES",
    "baleares": "PENINSULA_BALEARES",
    "canarias": "CANARIAS",
    "ceuta": "CEUTA",
    "melilla": "MELILLA",
}


class ProfileValidationError(ValueError):
    """Error tipado de validación en configuración del perfil de usuario."""


def _ascii_key(raw: str) -> str:
    nfkd = unicodedata.normalize("NFKD", raw.strip().lower())
    without_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return "".join(ch for ch in without_accents if ch.isalnum())


def normalize_profile_territory(raw: str) -> ProfileTerritory:
    """Normaliza el territorio fiscal del perfil (con o sin tildes/mayúsculas)."""
    resolved = _TERRITORY_ALIASES.get(_ascii_key(raw))
    if resolved is None:
        raise ProfileValidationError(
            f"Territorio inválido: {raw!r}. "
            "Valores válidos: peninsula, baleares, canarias, ceuta, melilla."
        )
    return resolved


def normalize_bono_social(raw: str) -> BonoSocialLevel:
    """Normaliza el nivel de bono social eléctrico."""
    resolved = _BONO_SOCIAL_ALIASES.get(_ascii_key(raw))
    if resolved is None:
        raise ProfileValidationError(
            f"Nivel de bono social inválido: {raw!r}. "
            "Valores válidos: ninguno, vulnerable, vulnerable_severo."
        )
    return resolved


def normalize_mcp_profile_policy(raw: str) -> McpProfilePolicy:
    """Normaliza la política de uso de perfil en servidor MCP."""
    resolved = _MCP_POLICY_ALIASES.get(_ascii_key(raw))
    if resolved is None:
        raise ProfileValidationError(
            f"Política MCP inválida: {raw!r}. "
            "Valores válidos: ask (preguntar), always (siempre), never (nunca/nuevo)."
        )
    return resolved


def normalize_profile_fuel(raw: str) -> ProfileFuelType:
    """Normaliza un carburante al formato del perfil (`GOA+` para diésel premium)."""
    try:
        core_fuel = normalize_fuel_type(raw)
    except ValueError as exc:
        raise ProfileValidationError(
            f"Carburante inválido: {raw!r}. Valores válidos: G95E5, G98E5, GOA, GOA+, GLP."
        ) from exc
    if core_fuel == "GOA_PLUS":
        return "GOA+"
    return core_fuel


def profile_fuel_to_core(carburante: ProfileFuelType) -> FuelType:
    """Convierte el carburante del perfil al identificador interno del motor de rutas."""
    if carburante == "GOA+":
        return "GOA_PLUS"
    return carburante


def profile_territory_to_postal_code(territorio: ProfileTerritory) -> str:
    """Devuelve un código postal representativo del territorio para cálculo fiscal."""
    return _TERRITORY_DEFAULT_CP[territorio]


def profile_territory_to_fiscal(territorio: ProfileTerritory) -> Territory:
    """Mapea el territorio del perfil al régimen fiscal de electricidad/gas."""
    return _TERRITORY_TO_FISCAL[territorio]


def profile_bono_social_params(level: BonoSocialLevel) -> tuple[bool, Decimal, bool]:
    """Devuelve `(activo, tasa_descuento, severo)` para simular 2.0TD según bono social."""
    if level == "vulnerable":
        return True, Decimal("0.25"), False
    if level == "vulnerable_severo":
        return True, Decimal("0.40"), True
    return False, Decimal("0.00"), False


class UserProfile(BaseModel):
    """Perfil de usuario local persistido en SQLite para defaults coherentes."""

    territorio: ProfileTerritory = "peninsula"
    bono_social: BonoSocialLevel = "ninguno"
    carburante: ProfileFuelType = "G95E5"
    consumo_l_100km: Decimal = Field(default=Decimal("6.5"), gt=Decimal("0"), le=Decimal("40"))
    litros_repostaje: Decimal = Field(default=Decimal("40"), gt=Decimal("0"), le=Decimal("200"))
    potencia_p1_kw: Decimal = Field(default=Decimal("4.6"), gt=Decimal("0"), le=Decimal("15"))
    potencia_p2_kw: Decimal = Field(default=Decimal("4.6"), gt=Decimal("0"), le=Decimal("15"))
    bateria_kwh: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("250"))
    consumo_ev_kwh_100km: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("60"))
    potencia_max_dc_kw: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("500"))
    margen_llegada_pct: int = Field(default=15, ge=5, le=50)
    deposito_litros: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("250"))
    margen_reserva_pct: int | None = Field(default=None, ge=5, le=40)
    excluir_low_cost: bool = False
    solo_primeras_marcas: bool = False
    marcas_preferidas: list[str] = Field(default_factory=list)
    marcas_excluidas: list[str] = Field(default_factory=list)
    descuentos_marca: dict[str, str] = Field(default_factory=dict)
    evitar_peajes: bool = False

    @model_validator(mode="after")
    def _validate_brands(self) -> UserProfile:
        inc = parse_brand_inputs(self.marcas_preferidas)
        exc = parse_brand_inputs(self.marcas_excluidas)
        validated = validate_brand_filter(
            FuelBrandFilter(
                exclude_low_cost=self.excluir_low_cost,
                major_brands_only=self.solo_primeras_marcas,
                include_brands=inc,
                exclude_brands=exc,
            )
        )
        self.marcas_preferidas = validated.include_brands
        self.marcas_excluidas = validated.exclude_brands
        self.descuentos_marca = parse_brand_discounts(self.descuentos_marca)
        return self


def _default_factory_sources() -> dict[str, ProfileFieldSource]:
    return {field: "fabrica" for field in PROFILE_FIELDS}


class ProfileSnapshot(BaseModel):
    """Estado actual del perfil incluyendo metadatos de origen por campo."""

    schema_version: str = "1.0"
    profile: UserProfile
    persisted: bool = False
    mcp_profile_policy: McpProfilePolicy = "ask"
    updated_at: datetime | None = None
    sources: dict[str, ProfileFieldSource] = Field(default_factory=_default_factory_sources)


def factory_profile_snapshot() -> ProfileSnapshot:
    """Construye la vista de perfil con todos los valores por defecto de fábrica."""
    return ProfileSnapshot(
        profile=UserProfile(),
        persisted=False,
        mcp_profile_policy="ask",
        updated_at=None,
        sources=_default_factory_sources(),
    )
