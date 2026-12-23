"""Directorio verificado de canales SAC y bajas para aseguradoras en España."""

from __future__ import annotations

import json
import unicodedata
from datetime import date
from functools import lru_cache
from importlib.resources import files

from pydantic import BaseModel, Field

UNVERIFIED_CHANNEL_MARKER = "[CANAL_NO_VERIFICADO]"


class DgsfpInfo(BaseModel):
    """Datos oficiales del Servicio de Reclamaciones de la DGSFP."""

    name: str
    postal_address: str
    electronic_office_url: str
    institutional_url: str
    legal_basis: str
    verified_at: date


class InsurerDirectoryEntry(BaseModel):
    """Entrada verificada de una aseguradora en el directorio español."""

    insurer_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    legal_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    sac_email: str = UNVERIFIED_CHANNEL_MARKER
    cancellation_email: str = UNVERIFIED_CHANNEL_MARKER
    web_form_url: str = UNVERIFIED_CHANNEL_MARKER
    postal_address: str = UNVERIFIED_CHANNEL_MARKER
    verified_at: date
    source_url: str = Field(min_length=1)
    notes: str = ""


class InsurersDirectoryData(BaseModel):
    """Catálogo completo del directorio de aseguradoras españolas y DGSFP."""

    version: str = Field(min_length=1)
    updated_at: date
    source: str = Field(min_length=1)
    notes: str = ""
    dgsfp: DgsfpInfo
    insurers: list[InsurerDirectoryEntry] = Field(min_length=1)


def _normalize_lookup_key(raw: str) -> str:
    """Normaliza mayúsculas, acentos y espacios para búsqueda tolerante."""
    decomposed = unicodedata.normalize("NFKD", raw.strip().lower())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.split())


@lru_cache(maxsize=1)
def load_insurers_directory() -> InsurersDirectoryData:
    """Carga (cacheado) el directorio verificado `insurers_spain.json`."""
    raw = files("peseta_core.data").joinpath("insurers_spain.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)
    return InsurersDirectoryData.model_validate(parsed)


def list_insurers() -> list[InsurerDirectoryEntry]:
    """Devuelve una copia superficial de todas las aseguradoras del directorio."""
    return list(load_insurers_directory().insurers)


def lookup_insurer(name: str | None) -> InsurerDirectoryEntry | None:
    """Busca una aseguradora sin distinguir mayúsculas, acentos ni alias comerciales."""
    if not name:
        return None
    query = _normalize_lookup_key(name)
    if not query or query == _normalize_lookup_key("[NOMBRE_ASEGURADORA]"):
        return None

    entries = load_insurers_directory().insurers
    # 1. Coincidencia exacta por id, nombre visible, razón social o alias.
    for entry in entries:
        candidates = {
            _normalize_lookup_key(entry.insurer_id.replace("_", " ")),
            _normalize_lookup_key(entry.display_name),
            _normalize_lookup_key(entry.legal_name),
            *(_normalize_lookup_key(alias) for alias in entry.aliases),
        }
        if query in candidates:
            return entry

    # 2. Coincidencia parcial segura (ej. "Mapfre España S.A." o "Catalana Occidente Hogar").
    for entry in entries:
        tokens = [
            _normalize_lookup_key(entry.display_name),
            *(_normalize_lookup_key(alias) for alias in entry.aliases),
        ]
        if any(len(tok) >= 4 and (tok in query or query in tok) for tok in tokens):
            return entry

    return None
