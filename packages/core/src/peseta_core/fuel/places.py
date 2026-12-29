"""Resolución offline de ciudades, capitales, nudos de autovía y CP de España."""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from importlib.resources import files

from peseta_core.fuel.models import GeoPoint

_POSTAL_CODE_RE = re.compile(r"^\d{5}$")
_NON_WORD_RE = re.compile(r"[\s\-_/]+")
_TRAILING_COUNTRY_RE = re.compile(
    r"(?:,|\s+)\s*(?:espana|spain|es)\s*$|\(\s*(?:espana|spain|es)\s*\)\s*$"
)
_LEADING_ADMIN_RE = re.compile(
    r"^(?:provincia de|provincia|ciudad de|municipio de|ayuntamiento de|comunidad de)\s+"
)
_KNOWN_REGION_SUFFIXES: tuple[str, ...] = (
    ", comunidad de madrid",
    ", cataluna",
    ", catalunya",
    ", andalucia",
    ", comunitat valenciana",
    ", comunidad valenciana",
    ", pais vasco",
    ", euskadi",
    ", galicia",
    ", castilla y leon",
    ", castilla la mancha",
    ", aragon",
    ", extremadura",
    ", asturias",
    ", principado de asturias",
    ", cantabria",
    ", la rioja",
    ", navarra",
    ", comunidad foral de navarra",
    ", region de murcia",
    ", illes balears",
    ", islas baleares",
    ", canarias",
    ", islas canarias",
)


def _norm_place_text(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw.strip().lower())
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_folded = ascii_folded.replace("'", " ").replace("\u2019", " ").replace("`", " ")
    collapsed = _NON_WORD_RE.sub(" ", ascii_folded).strip(" ,.;:")
    return collapsed


@lru_cache(maxsize=1)
def _load_spain_places_index() -> tuple[dict[str, GeoPoint], dict[str, str]]:
    raw_text = files("peseta_core.data").joinpath("spain_places.json").read_text(encoding="utf-8")
    payload = json.loads(raw_text)
    index: dict[str, GeoPoint] = {}
    for entry in payload.get("places", ()):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        lat = float(entry["lat"])
        lon = float(entry["lon"])
        pt = GeoPoint(lat=lat, lon=lon, label=name)
        name_key = _norm_place_text(name)
        if name_key:
            index.setdefault(name_key, pt)
        for alias in entry.get("aliases", ()):
            alias_key = _norm_place_text(str(alias))
            if alias_key:
                index.setdefault(alias_key, pt)
    prefixes_raw = payload.get("postal_prefixes", {})
    prefixes = {
        str(k).strip(): _norm_place_text(str(v))
        for k, v in prefixes_raw.items()
        if str(k).strip() and str(v).strip()
    }
    return index, prefixes


def resolve_spain_place_offline(query: str) -> GeoPoint | None:
    """Resuelve una ciudad/municipio principal o código postal español sin red.

    Devuelve `GeoPoint` aproximado al centro urbano o `None` si no figura en el
    nomenclátor curado local (`spain_places.json`).
    """
    cleaned = query.strip()
    if not cleaned:
        return None

    index, prefixes = _load_spain_places_index()

    if _POSTAL_CODE_RE.fullmatch(cleaned):
        prefix = cleaned[:2]
        if prefix in prefixes and prefixes[prefix] in index:
            cap = index[prefixes[prefix]]
            return GeoPoint(lat=cap.lat, lon=cap.lon, label=cap.label)
        return None

    norm = _norm_place_text(cleaned)
    if not norm:
        return None
    if norm in index:
        return index[norm]

    # Retira sufijos de país o región frecuentes ("Madrid, España", "Cuenca, Castilla-La Mancha").
    stripped = _TRAILING_COUNTRY_RE.sub("", norm).strip(" ,.;:")
    if stripped in index:
        return index[stripped]

    # Prueba eliminando coma/país o prefijos administrativos en el texto original.
    lowered_folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", cleaned.lower()) if not unicodedata.combining(ch)
    ).strip()
    for suffix in _KNOWN_REGION_SUFFIXES:
        if lowered_folded.endswith(suffix):
            cand = _norm_place_text(lowered_folded[: -len(suffix)])
            if cand in index:
                return index[cand]

    no_admin = _LEADING_ADMIN_RE.sub("", stripped).strip()
    if no_admin in index:
        return index[no_admin]

    if "," in cleaned:
        head = _norm_place_text(cleaned.split(",", maxsplit=1)[0])
        if head in index:
            return index[head]
        head_no_admin = _LEADING_ADMIN_RE.sub("", head).strip()
        if head_no_admin in index:
            return index[head_no_admin]

    if "/" in cleaned:
        for part in cleaned.split("/"):
            part_norm = _norm_place_text(part)
            if part_norm in index:
                return index[part_norm]

    return None


__all__ = ["resolve_spain_place_offline"]
