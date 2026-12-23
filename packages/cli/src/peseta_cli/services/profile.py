"""Orquestación de lectura, configuración y reseteo del perfil de usuario local."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from peseta_core.privacy import assert_no_pii
from peseta_core.profile import (
    ProfileSnapshot,
    ProfileValidationError,
    factory_profile_snapshot,
    normalize_bono_social,
    normalize_mcp_profile_policy,
    normalize_profile_fuel,
    normalize_profile_territory,
)

if TYPE_CHECKING:
    from peseta_cli.storage.db import LocalDatabase


def _candidate_db_path(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        return explicit_path
    if env_path := os.environ.get("PESETA_DB_PATH"):
        return Path(env_path)
    xdg_base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    return xdg_base / "peseta" / "peseta.db"


def load_profile_readonly(db_path: Path | None = None) -> ProfileSnapshot:
    """Lee el perfil guardado si la base SQLite existe; si no, devuelve defaults de fábrica."""
    target = _candidate_db_path(db_path)
    if not target.is_file():
        return factory_profile_snapshot()

    from peseta_cli.storage.db import LocalDatabase

    return LocalDatabase(target).get_user_profile()


def show_profile(*, db: LocalDatabase | None = None) -> ProfileSnapshot:
    """Devuelve el estado actual del perfil local (persistido o fábrica)."""
    if db is not None:
        return db.get_user_profile()
    return load_profile_readonly()


def configure_profile(
    *,
    territorio: str | None = None,
    bono_social: str | None = None,
    carburante: str | None = None,
    consumo_l_100km: Decimal | None = None,
    litros_repostaje: Decimal | None = None,
    potencia_p1_kw: Decimal | None = None,
    potencia_p2_kw: Decimal | None = None,
    bateria_kwh: Decimal | None = None,
    consumo_ev_kwh_100km: Decimal | None = None,
    potencia_max_dc_kw: Decimal | None = None,
    margen_llegada_pct: int | None = None,
    deposito_litros: Decimal | None = None,
    margen_reserva_pct: int | None = None,
    excluir_low_cost: bool | None = None,
    solo_primeras_marcas: bool | None = None,
    marcas_preferidas: list[str] | None = None,
    marcas_excluidas: list[str] | None = None,
    limpiar_marcas: bool = False,
    descuentos_marca: dict[str, str] | None = None,
    limpiar_descuentos: bool = False,
    evitar_peajes: bool | None = None,
    mcp_profile_policy: str | None = None,
    db: LocalDatabase | None = None,
) -> ProfileSnapshot:
    """Valida y persiste parcialmente los campos indicados en el perfil singleton SQLite."""
    from peseta_core.fuel.brands import parse_brand_discounts, parse_brand_inputs

    updates: dict[str, Any] = {}
    clear_fields: set[str] = set()
    if limpiar_marcas:
        clear_fields.update(
            {"excluir_low_cost", "solo_primeras_marcas", "marcas_preferidas", "marcas_excluidas"}
        )
    if limpiar_descuentos:
        clear_fields.add("descuentos_marca")
    if territorio is not None:
        updates["territorio"] = normalize_profile_territory(territorio)
    if bono_social is not None:
        updates["bono_social"] = normalize_bono_social(bono_social)
    if carburante is not None:
        updates["carburante"] = normalize_profile_fuel(carburante)
    if consumo_l_100km is not None:
        updates["consumo_l_100km"] = consumo_l_100km
    if litros_repostaje is not None:
        updates["litros_repostaje"] = litros_repostaje
    if potencia_p1_kw is not None:
        updates["potencia_p1_kw"] = potencia_p1_kw
    if potencia_p2_kw is not None:
        updates["potencia_p2_kw"] = potencia_p2_kw
    if bateria_kwh is not None:
        updates["bateria_kwh"] = bateria_kwh
    if consumo_ev_kwh_100km is not None:
        updates["consumo_ev_kwh_100km"] = consumo_ev_kwh_100km
    if potencia_max_dc_kw is not None:
        updates["potencia_max_dc_kw"] = potencia_max_dc_kw
    if margen_llegada_pct is not None:
        updates["margen_llegada_pct"] = margen_llegada_pct
    if deposito_litros is not None:
        updates["deposito_litros"] = deposito_litros
    if margen_reserva_pct is not None:
        updates["margen_reserva_pct"] = margen_reserva_pct
    if excluir_low_cost is not None:
        updates["excluir_low_cost"] = excluir_low_cost
    if solo_primeras_marcas is not None:
        updates["solo_primeras_marcas"] = solo_primeras_marcas
    if marcas_preferidas is not None:
        updates["marcas_preferidas"] = parse_brand_inputs(marcas_preferidas)
    if marcas_excluidas is not None:
        updates["marcas_excluidas"] = parse_brand_inputs(marcas_excluidas)
    if descuentos_marca is not None:
        updates["descuentos_marca"] = parse_brand_discounts(descuentos_marca)
    if evitar_peajes is not None:
        updates["evitar_peajes"] = evitar_peajes

    normalized_policy = (
        normalize_mcp_profile_policy(mcp_profile_policy) if mcp_profile_policy is not None else None
    )

    if not updates and not clear_fields and normalized_policy is None:
        raise ProfileValidationError(
            "Debes indicar al menos un campo a configurar "
            "(--territorio, --bono-social, --carburante, --consumo, --litros, "
            "--deposito-litros, --margen-reserva-pct, --sin-low-cost, "
            "--solo-primeras-marcas, --marca, --excluir-marca, --limpiar-marcas, "
            "--descuento, --limpiar-descuentos, --sin-peajes, --con-peajes, "
            "--potencia-p1, --potencia-p2, --bateria-kwh, --consumo-ev, --potencia-dc, "
            "--margen-llegada o --politica-mcp)."
        )

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    snap = database.upsert_user_profile(
        updates,
        mcp_profile_policy=normalized_policy,
        clear_fields=clear_fields or None,
    )
    assert_no_pii(snap.model_dump_json(), context="profile configure")
    return snap


def set_mcp_profile_policy(
    policy: str,
    *,
    db: LocalDatabase | None = None,
) -> ProfileSnapshot:
    """Actualiza la política MCP (`ask`, `always`, `never`) sin alterar el resto del perfil."""
    normalized = normalize_mcp_profile_policy(policy)
    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    snap = database.set_mcp_profile_policy(normalized)
    assert_no_pii(snap.model_dump_json(), context="profile mcp policy")
    return snap


def reset_profile(*, db: LocalDatabase | None = None) -> ProfileSnapshot:
    """Restaura los valores de fábrica eliminando el perfil personalizado en SQLite."""
    target = _candidate_db_path()
    if db is None and not target.is_file():
        return factory_profile_snapshot()

    from peseta_cli.storage.db import LocalDatabase

    database = db or LocalDatabase()
    return database.reset_user_profile()
