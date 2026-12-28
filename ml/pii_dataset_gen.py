"""Generador determinista de dataset NER español adversario (30.000 muestras, 0 PII real).

Produce splits estrictamente disjuntos (plantillas, nombres, apellidos, calles y empresas):
- pii_ner_train.jsonl (80%, 24.000): plantillas p0..p11
- pii_ner_val.jsonl (10%, 3.000): plantillas p12..p14
- test_pii_adversarial_unseen.jsonl (10%, 3.000): plantillas p15..p17 + ruido OCR no visto

Etiquetas exactas a nivel de caracteres (10 clases, 21 etiquetas BIO con 'O'):
TITULAR, DIRECCION, CUPS, DNI_NIE_CIF, IBAN, TARJETA, TELEFONO, EMAIL, CONTRATO_SEPA, MATRICULA.

Incluye ~15% de documentos negativos duros (0 entidades PII) y tracking de `hard_negatives`
para medir con exactitud la tasa de falsos positivos en conceptos de factura, tarifas,
normativa y sedes sociales de comercializadoras/aseguradoras.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path
from typing import Any, Literal

from peseta_core.privacy.validators import DNI_LETTERS

EntityLabel = Literal[
    "TITULAR",
    "DIRECCION",
    "CUPS",
    "DNI_NIE_CIF",
    "IBAN",
    "TARJETA",
    "TELEFONO",
    "EMAIL",
    "CONTRATO_SEPA",
    "MATRICULA",
]
SplitName = Literal["train", "val", "test_pii_adversarial_unseen"]

ENTITY_LABELS: tuple[EntityLabel, ...] = (
    "TITULAR",
    "DIRECCION",
    "CUPS",
    "DNI_NIE_CIF",
    "IBAN",
    "TARJETA",
    "TELEFONO",
    "EMAIL",
    "CONTRATO_SEPA",
    "MATRICULA",
)
BIO_LABELS: tuple[str, ...] = (
    "O",
    *(f"{prefix}-{lbl}" for lbl in ENTITY_LABELS for prefix in ("B", "I")),
)
LABEL2ID: dict[str, int] = {lbl: idx for idx, lbl in enumerate(BIO_LABELS)}
ID2LABEL: dict[int, str] = dict(enumerate(BIO_LABELS))

# Pools estrictamente disjuntos por split (castellano, catalán, gallego, euskera, extranjeros)
_FIRST_NAMES: dict[SplitName, tuple[str, ...]] = {
    "train": (
        "Lucía",
        "Mateo",
        "Sofía",
        "Diego",
        "Valeria",
        "Álvaro",
        "Elena",
        "Hugo",
        "Carmen",
        "Pablo",
        "Nuria",
        "Sergio",
        "Marta",
        "Adrián",
        "Irene",
        "Javier",
        "María del Carmen",
        "José Luis",
        "Ana Isabel",
        "Francisco Javier",
        "Mª del Pilar",
        "Juan Carlos",
        "Beatriz",
        "Raúl",
        "Marc",
        "Laia",
        "Oriol",
        "Montserrat",
        "Pol",
        "Arnau",
        "Gemma",
        "Brais",
        "Iria",
        "Xabier",
        "Uxía",
        "Antón",
        "Anxo",
        "Ane",
        "Iker",
        "Nerea",
        "Gorka",
        "Maite",
        "Unai",
        "Mikel",
        "Jon",
        "Lukas",
        "Amira",
        "Youssef",
        "Sofia-Maria",
        "Mihai",
        "Olena",
        "Hannah",
        "Jean-Luc",
        "Chiara",
        "Karim",
        "Nadia",
        "Tomasz",
        "Salma",
        "David",
        "Laura",
    ),
    "val": (
        "Cristina",
        "Manuel",
        "Teresa",
        "Fernando",
        "Mª Teresa",
        "Pedro Antonio",
        "Rosa María",
        "Gonzalo",
        "Núria",
        "Ferran",
        "Aina",
        "Biel",
        "Noa",
        "Lois",
        "Leire",
        "Eneko",
        "Oihane",
        "Piotr",
        "Fatima",
        "Matteo",
        "Inês",
        "Anastasia",
        "Bilal",
        "Claire",
    ),
    "test_pii_adversarial_unseen": (
        "Mª José",
        "Jordi",
        "Aitor",
        "Katarzyna",
        "Sabela",
        "Iñigo",
        "Txomin",
        "Mireia",
        "Quim",
        "Arantxa",
        "Begoña",
        "Guillermo",
        "Inmaculada",
        "Fco. Ramón",
        "Estíbaliz",
        "Xosé Manuel",
        "Alba María",
        "Dídac",
        "Lluïsa",
        "Aritz",
        "Yevhen",
        "Amina",
        "Bogdan",
        "Céline",
        "Hassan",
        "Raffaella",
        "Søren",
        "Zuzanna",
    ),
}

_SURNAMES: dict[SplitName, tuple[str, ...]] = {
    "train": (
        "Navarro",
        "Serrano",
        "Castillo",
        "Molina",
        "Ortega",
        "Rubio",
        "Delgado",
        "Morales",
        "Romero",
        "Vega",
        "Iglesias",
        "Ramos",
        "Campos",
        "Herrero",
        "Cortés",
        "Núñez",
        "Vila",
        "Ferrer",
        "Serra",
        "Riera",
        "Soler",
        "Martí",
        "Gomila",
        "Pujol",
        "Pardo",
        "Carballo",
        "Ledo",
        "Souto",
        "Vázquez",
        "Riveiro",
        "Barreiro",
        "Aguirre",
        "Mendizabal",
        "Arrieta",
        "Bengoetxea",
        "Zabaleta",
        "Ibarra",
        "Urrutia",
        "Kowalski",
        "Benali",
        "Popescu",
        "Shevchenko",
        "Bianchi",
        "Dupont",
        "Nowak",
        "Haddad",
        "O'Connor",
        "Müller",
        "Silva-Ramos",
        "Pérez de la Cruz",
        "de la Fuente",
        "Fernández-Vega",
        "García-Molina",
        "López-Herrero",
    ),
    "val": (
        "Cabrera",
        "Domínguez",
        "Suárez",
        "Gil",
        "Sanz",
        "Cano",
        "Méndez",
        "Prieto",
        "Camps",
        "Rovira",
        "Mas",
        "Borràs",
        "Casado",
        "Gago",
        "Otero",
        "Paz",
        "Lasa",
        "Otxoa",
        "Elorza",
        "Zubizarreta",
        "Ionescu",
        "El-Amrani",
        "Conti",
        "Weber",
    ),
    "test_pii_adversarial_unseen": (
        "García-López de la Torre",
        "Puig i Soler",
        "Etxebarria",
        "Alonso de la Vega",
        "Calvo-Sotelo",
        "Pena",
        "Ferreiro",
        "Meizoso",
        "Nogueira",
        "Oregi",
        "Goikoetxea",
        "Larrañaga",
        "Sánchez-Bustos",
        "Casals i Prat",
        "Ribera",
        "Miret",
        "Zielinski",
        "Kaczmarek",
        "Mansouri",
        "Mendes",
        "Gruber",
        "Rousseau",
        "Fabbri",
        "Bondarenko",
        "Lindqvist",
        "Benítez del Pozo",
        "Téllez",
        "Quiroga",
    ),
}

_STREET_NAMES: dict[SplitName, tuple[tuple[str, str], ...]] = {
    "train": (
        ("C/", "Roble"),
        ("Calle", "de las Acacias"),
        ("Avda.", "del Prado"),
        ("Avenida", "de la Sierra"),
        ("Pza.", "de la Fuente"),
        ("Plaza", "del Olmo"),
        ("Paseo", "del Río"),
        ("Ronda", "de los Pinos"),
        ("Travesía", "del Mirador"),
        ("Camino", "de la Vega"),
        ("Carrer", "de Balmes"),
        ("Gran Vía", "de las Cortes"),
        ("Rúa", "do Franco"),
        ("Kale", "Nagusia"),
        ("Urb.", "Las Encinas"),
        ("Urbanización", "El Mirador"),
        ("Bulevar", "del Norte"),
        ("Glorieta", "de los Álamos"),
        ("Ctra.", "del Molino"),
        ("Calle", "Alameda Vieja"),
    ),
    "val": (
        ("C/", "Lirio"),
        ("Av.", "de los Naranjos"),
        ("Calle", "del Castaño"),
        ("Plaza", "de Santa Clara"),
        ("Paseo", "Marítimo Sur"),
        ("Carrer", "de Provença"),
        ("Urb.", "Monte Claro"),
        ("Ronda", "del Este"),
        ("Rúa", "Real"),
        ("C/", "del Jazmín"),
    ),
    "test_pii_adversarial_unseen": (
        ("Av.", "de la Constitución"),
        ("Urb.", "Los Pinos"),
        ("C/", "Mayor"),
        ("Calle", "de la Esperanza"),
        ("Carrer", "de Muntaner"),
        ("Avda.", "de Galicia"),
        ("Plaza", "de España Vecinal"),
        ("Paseo", "de la Estación"),
        ("Urb.", "Valdelasfuentes"),
        ("C/", "del Laurel"),
        ("Rúa", "Nova de Abaixo"),
        ("Alameda", "de Recalde"),
    ),
}

_CITIES: dict[SplitName, tuple[tuple[str, str], ...]] = {
    "train": (
        ("28013", "Madrid"),
        ("08008", "Barcelona"),
        ("46002", "Valencia"),
        ("41004", "Sevilla"),
        ("50001", "Zaragoza"),
        ("48009", "Bilbao"),
        ("29005", "Málaga"),
        ("07001", "Palma"),
        ("35002", "Las Palmas"),
        ("15001", "A Coruña"),
        ("18001", "Granada"),
        ("03001", "Alicante"),
        ("30001", "Murcia"),
        ("47001", "Valladolid"),
    ),
    "val": (
        ("20001", "San Sebastián"),
        ("33001", "Oviedo"),
        ("39001", "Santander"),
        ("31001", "Pamplona"),
        ("14001", "Córdoba"),
        ("36201", "Vigo"),
    ),
    "test_pii_adversarial_unseen": (
        ("01001", "Vitoria-Gasteiz"),
        ("17001", "Girona"),
        ("43001", "Tarragona"),
        ("26001", "Logroño"),
        ("38001", "Santa Cruz de Tenerife"),
        ("09001", "Burgos"),
        ("27001", "Lugo"),
        ("11001", "Cádiz"),
    ),
}

# Entidades corporativas y sedes sociales (negativos duros — NO deben marcarse como PII)
_COMPANIES: dict[SplitName, tuple[tuple[str, str], ...]] = {
    "train": (
        ("Iberdrola Clientes S.A.U.", "Plaza Euskadi 5, 48009 Bilbao"),
        ("Endesa Energía S.A.U.", "C/ Ribera del Loira 60, 28042 Madrid"),
        ("Naturgy Iberia S.A.", "Av. América 38, 28028 Madrid"),
        ("Repsol Comercializadora S.A.", "C/ Méndez Álvaro 44, 28045 Madrid"),
        ("Telefónica de España S.A.U.", "Ronda de la Comunicación s/n, 28050 Madrid"),
        ("Orange Espagne S.A.U.", "Paseo Club Deportivo 1, 28223 Pozuelo"),
        ("Mapfre España S.A.", "Carretera de Pozuelo 52, 28222 Majadahonda"),
        ("Mutua Madrileña Automovilista", "Paseo de la Castellana 33, 28046 Madrid"),
    ),
    "val": (
        ("TotalEnergies Clientes S.A.U.", "Plaza de la Gesta 2, 33007 Oviedo"),
        ("Vodafone España S.A.U.", "Av. América 115, 28042 Madrid"),
        ("Allianz Compañía de Seguros S.A.", "C/ Ramírez de Arellano 35, 28043 Madrid"),
        ("Sanitas S.A. de Seguros", "C/ Ribera del Loira 52, 28042 Madrid"),
    ),
    "test_pii_adversarial_unseen": (
        ("AXA Seguros Generales S.A.", "C/ Emilio Vargas 6, 28043 Madrid"),
        ("Digi Spain Telecom S.L.U.", "Av. Isla Graciosa 1, 28703 San Sebastián de los Reyes"),
        ("Línea Directa Aseguradora S.A.", "C/ Isaac Newton 7, 28760 Tres Cantos"),
        ("Holaluz-Clidom S.A.", "Passeig de Joan de Borbó 99, 08039 Barcelona"),
    ),
}

_SAC_EMAILS: dict[SplitName, tuple[str, ...]] = {
    "train": ("atencion@energia-demo.example", "soporte@teleco-demo.example"),
    "val": ("info@seguros-val.example", "clientes@gas-val.example"),
    "test_pii_adversarial_unseen": (
        "reclamaciones@aseguradora-test.example",
        "ayuda@luz-test.example",
    ),
}

_HARD_NEG_PHRASES = (
    "Inmueble asegurado",
    "Peaje 2.0TD",
    "Tarifa RL.2",
    "Tarifa RL.1",
    "Bono Social",
    "Código CNMC",
    "Asistencia en carretera",
    "RD 244/2019",
    "Real Decreto 1106/2020",
    "Ley 24/2013 del Sector Eléctrico",
    "Régimen especial fotovoltaico",
    "Término de potencia P1/P2",
    "Impuesto sobre la Electricidad 5,11269632%",
    "IVA reducido 10%",
    "IVA general 21%",
    "Alquiler de equipo de medida",
    "Descuento por factura digital",
    "Sin permanencia",
    "Franquicia deducible por siniestro",
    "Copago estándar ambulatorio",
    "Capital asegurado continente",
    "Contenido garantizado",
    "Defensa jurídica incluida",
)

TRAIN_TEMPLATES = tuple(range(12))  # p0..p11
VAL_TEMPLATES = (12, 13, 14)  # p12..p14
TEST_TEMPLATES = (15, 16, 17)  # p15..p17

_CONSONANTS_PLATE = "BCDFGHJKLMNPRSTVWXYZ"
_EMAIL_DOMAINS = (
    "correo-prueba.example",
    "dominio-sintetico.example",
    "buzon-demo.invalid",
    "familia-test.example",
)


class SpanBuilder:
    """Construye texto y offsets exactos (start, end, label) sin solapamientos."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._cursor: int = 0
        self.entities: list[dict[str, Any]] = []
        self.hard_negatives: list[dict[str, Any]] = []

    def add(self, text: str) -> None:
        if not text:
            return
        self._parts.append(text)
        self._cursor += len(text)

    def add_entity(self, text: str, label: EntityLabel) -> None:
        if not text:
            return
        stripped_left = len(text) - len(text.lstrip(" \t\r\n"))
        stripped_right = len(text) - len(text.rstrip(" \t\r\n"))
        start = self._cursor + stripped_left
        end = self._cursor + len(text) - stripped_right
        self.add(text)
        if end > start:
            self.entities.append({"start": start, "end": end, "label": label})

    def add_hard_neg(self, text: str, kind: str) -> None:
        if not text:
            return
        start = self._cursor
        self.add(text)
        end = self._cursor
        if end > start:
            self.hard_negatives.append({"start": start, "end": end, "kind": kind})

    def build(self) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        text = "".join(self._parts)
        return text, self.entities, self.hard_negatives


def _gen_dni(rng: random.Random) -> str:
    num = rng.randint(1000000, 99999999)
    return f"{num:08d}{DNI_LETTERS[num % 23]}"


def _gen_nie(rng: random.Random) -> str:
    idx = rng.choice((0, 1, 2))
    body = rng.randint(1000000, 9999999)
    return f"{'XYZ'[idx]}{body:07d}{DNI_LETTERS[int(f'{idx}{body:07d}') % 23]}"


def _gen_cif(rng: random.Random) -> str:
    entity = rng.choice(("B", "A", "G", "J"))
    body = f"{rng.randint(1000000, 9999999):07d}"
    even_sum = sum(int(body[i]) for i in (1, 3, 5))
    odd_sum = sum((int(body[i]) * 2) // 10 + (int(body[i]) * 2) % 10 for i in (0, 2, 4, 6))
    ctrl = (10 - ((even_sum + odd_sum) % 10)) % 10
    return f"{entity}{body}{ctrl}"


def _gen_cups(rng: random.Random) -> str:
    dist = rng.choice(("0021", "0022", "0031", "0032"))
    body12 = f"{rng.randint(1, 999999999999):012d}"
    digits16 = f"{dist}{body12}"
    rem = int(digits16) % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    suffix = rng.choice(("", "0F", "1P", "0P"))
    return f"ES{digits16}{ctrl}{suffix}"


def _gen_iban(rng: random.Random) -> str:
    bank = f"{rng.choice((2100, 182, 49, 1465, 2080, 3058)):04d}"
    rest = f"{rng.randint(0, 9999999999999999):016d}"
    bban = f"{bank}{rest}"
    check = 98 - (int(f"{bban}142800") % 97)
    return f"ES{check:02d}{bban}"


def _gen_luhn_card(rng: random.Random) -> str:
    prefix = rng.choice(("411111", "550000", "400000", "510510"))
    body = prefix + "".join(str(rng.randint(0, 9)) for _ in range(9))
    total = 0
    for idx, ch in enumerate(reversed(body)):
        num = int(ch)
        if idx % 2 == 0:
            d = num * 2
            total += d - 9 if d > 9 else d
        else:
            total += num
    check = (10 - (total % 10)) % 10
    return f"{body}{check}"


def _gen_plate(rng: random.Random) -> str:
    digits = f"{rng.randint(0, 9999):04d}"
    letters = "".join(rng.choice(_CONSONANTS_PLATE) for _ in range(3))
    sep = rng.choice((" ", "-", ""))
    return f"{digits}{sep}{letters}"


def _gen_phone(rng: random.Random, *, unseen_ocr: bool) -> str:
    prefix = rng.choice(("600", "611", "622", "633", "655", "711", "910", "930", "960", "944"))
    p2 = f"{rng.randint(100, 999)}"
    p3 = f"{rng.randint(100, 999)}"
    if unseen_ocr and rng.random() < 0.45:
        style = rng.choice(("dot", "slash", "intl_dash"))
        if style == "dot":
            return f"{prefix}.{p2}.{p3}"
        if style == "slash":
            return f"{prefix}/{p2}{p3}"
        return f"+34-{prefix}-{p2}-{p3}"
    sep = rng.choice((" ", "-", "", "  "))
    cc = "+34 " if rng.random() < 0.25 else ""
    return f"{cc}{prefix}{sep}{p2}{sep}{p3}"


def _apply_ocr_noise_to_token(
    rng: random.Random,
    value: str,
    *,
    kind: Literal["cups", "iban", "dni", "card", "contrato"],
    unseen_ocr: bool,
) -> str:
    """Inyecta ruido OCR realista sin cambiar el tipo de entidad."""
    mode = rng.random()
    out = value

    if kind == "iban":
        if unseen_ocr and mode < 0.40:
            # Salto de línea en mitad del IBAN + guiones / confusión O/0
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            split_at = rng.randint(2, 4)
            sep = rng.choice(("-", " ", ""))
            part1 = sep.join(groups[:split_at])
            part2 = sep.join(groups[split_at:])
            out = f"{part1}\n{part2}"
        elif mode < 0.35:
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            out = "-".join(groups)
        elif mode < 0.65:
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            out = " ".join(groups)
        elif mode < 0.80:
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            out = f"{' '.join(groups[:3])}\n{' '.join(groups[3:])}"
    elif kind == "cups":
        if mode < 0.35:
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            out = rng.choice((" ", "-", "  ")).join(groups)
        elif unseen_ocr and mode < 0.65:
            groups = [out[i : i + 4] for i in range(0, len(out), 4)]
            out = f"{'-'.join(groups[:3])}\n{'-'.join(groups[3:])}"
    elif kind == "dni":
        if mode < 0.35:
            out = f"{out[:2]}.{out[2:5]}.{out[5:8]}-{out[8:]}"
        elif mode < 0.60:
            out = f"{out[:8]}-{out[8:]}"
        elif mode < 0.72:
            out = f"{out[:4]} {out[4:8]} {out[8:]}"
    elif kind == "card":
        sep = rng.choice((" ", "-", "  "))
        out = sep.join((out[0:4], out[4:8], out[8:12], out[12:16]))

    # Confusiones OCR O/0, I/1/l (solo parcialmente, más frecuentes en modo severo/unseen)
    ocr_prob = 0.28 if unseen_ocr else 0.14
    if kind in {"cups", "iban", "dni", "contrato"} and rng.random() < ocr_prob:
        chars = list(out)
        digit_idxs = [i for i, ch in enumerate(chars) if ch in {"0", "1"}]
        if digit_idxs:
            pos = rng.choice(digit_idxs)
            if chars[pos] == "0":
                chars[pos] = "O"
            elif chars[pos] == "1":
                chars[pos] = rng.choice(("I", "l", "|")) if unseen_ocr else rng.choice(("I", "l"))
            out = "".join(chars)
    return out


def _make_person_name(rng: random.Random, split: SplitName) -> str:
    first = rng.choice(_FIRST_NAMES[split])
    s1 = rng.choice(_SURNAMES[split])
    s2 = rng.choice(_SURNAMES[split]) if rng.random() < 0.68 else ""
    if s2 and s2 != s1:
        if rng.random() < 0.18 and " i " not in s1 and " i " not in s2:
            return f"{first} {s1} i {s2}"
        if rng.random() < 0.18 and "-" not in s1 and "-" not in s2:
            return f"{first} {s1}-{s2}"
        return f"{first} {s1} {s2}"
    return f"{first} {s1}"


def _make_address_private(
    rng: random.Random,
    split: SplitName,
    *,
    multiline: bool,
    unseen_ocr: bool,
) -> tuple[str, str, str]:
    """Devuelve (direccion_privada, cp, ciudad) manteniendo CP/ciudad fuera del span."""
    st_kind, st_name = rng.choice(_STREET_NAMES[split])
    cp, city = rng.choice(_CITIES[split])
    is_sn = rng.random() < 0.14
    num_str = "s/n" if is_sn else str(rng.randint(1, 185))
    is_urb = st_kind in {"Urb.", "Urbanización"}
    if is_urb:
        detail = f"Parcela {rng.randint(1, 48)}"
        door_line = f"Chalet {rng.randint(1, 12)}" if rng.random() < 0.45 else ""
    else:
        esc = f"Esc. {rng.choice(('A', 'B', 'C', '1', '2'))}" if rng.random() < 0.45 else ""
        portal = f"Portal {rng.randint(1, 8)}" if rng.random() < 0.30 else ""
        floor = f"{rng.randint(1, 9)}º {rng.choice(('A', 'B', 'Izda.', 'Dcha.', 'Ext.', 'Int.'))}"
        parts = [p for p in (portal, esc, floor) if p]
        detail = ", ".join(parts)
        door_line = ""

    sep_line = "\n" if multiline else ", "
    if multiline and unseen_ocr and rng.random() < 0.50:
        # 3 líneas en test no visto
        chunks = [f"{st_kind} {st_name}, {num_str}"]
        if detail:
            if ", " in detail:
                first_d, rest_d = detail.split(", ", 1)
                chunks.extend([first_d, rest_d])
            else:
                chunks.append(detail)
        if door_line:
            chunks.append(door_line)
        addr = "\n".join(chunks)
    else:
        head = f"{st_kind} {st_name}, {num_str}"
        tail_parts = [p for p in (detail, door_line) if p]
        addr = f"{head}{sep_line}{', '.join(tail_parts)}" if tail_parts else head

    if rng.random() < 0.15:
        addr = addr.replace(", ", "  ")
    return addr, cp, city


def _make_contract_id(rng: random.Random, *, unseen_ocr: bool) -> str:
    prefix = rng.choice(("CTR", "POL", "REF", "SEPA", "MND", "CL"))
    year = rng.choice(("2024", "2025", "2026"))
    num = rng.randint(100000, 9999999)
    raw = f"{prefix}-{year}-{num}"
    if unseen_ocr and rng.random() < 0.40:
        raw = f"{prefix}/{year}.{num}"
    return _apply_ocr_noise_to_token(rng, raw, kind="contrato", unseen_ocr=unseen_ocr)


def _make_email(rng: random.Random, idx: int, name: str) -> str:
    first_tok = name.split()[0].lower()
    clean_tok = "".join(ch for ch in first_tok if "a" <= ch <= "z") or "usuario"
    domain = rng.choice(_EMAIL_DOMAINS)
    sep = rng.choice((".", "_", "-"))
    return f"{clean_tok}{sep}{idx % 997}@{domain}"


def _make_amount(rng: random.Random, low: float = 12.0, high: float = 320.0) -> str:
    val = rng.uniform(low, high)
    return f"{val:.2f}".replace(".", ",") + " €"


def _add_corporate_footer(sb: SpanBuilder, rng: random.Random, split: SplitName) -> None:
    comp_name, comp_addr = rng.choice(_COMPANIES[split])
    sac_email = rng.choice(_SAC_EMAILS[split])
    sb.add("\nEmisor: ")
    sb.add_hard_neg(comp_name, "corporate_name")
    sb.add(" · Sede social: ")
    sb.add_hard_neg(comp_addr, "corporate_address")
    sb.add(f" · SAC: {sac_email}\n")


def _add_domain_block(sb: SpanBuilder, rng: random.Random) -> None:
    picks = rng.sample(_HARD_NEG_PHRASES, k=rng.randint(3, 5))
    amount = _make_amount(rng)
    date_a = f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}/2026"
    date_b = f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}/2026"
    sb.add("Resumen técnico: ")
    for i, phrase in enumerate(picks):
        if i > 0:
            sb.add(" | ")
        sb.add_hard_neg(phrase, "domain_term")
    sb.add(f"\nPeriodo: {date_a} - {date_b} | ")
    sb.add_hard_neg(f"Total a pagar: {amount}", "amount")
    sb.add("\n")


def _build_pure_negative_doc(
    rng: random.Random,
    *,
    sample_id: int,
    split: SplitName,
    template_idx: int,
) -> dict[str, Any]:
    sb = SpanBuilder()
    comp_name, comp_addr = rng.choice(_COMPANIES[split])
    sac_email = rng.choice(_SAC_EMAILS[split])
    sb.add("RESUMEN INFORMATIVO ")
    sb.add_hard_neg(comp_name, "corporate_name")
    sb.add("\nDomicilio social: ")
    sb.add_hard_neg(comp_addr, "corporate_address")
    sb.add(f"\nAtención comercial: {sac_email}\n")
    _add_domain_block(sb, rng)
    extra = rng.sample(_HARD_NEG_PHRASES, k=rng.randint(3, 5))
    sb.add("Conceptos regulados: ")
    for i, p in enumerate(extra):
        if i:
            sb.add(" · ")
        sb.add_hard_neg(p, "domain_term")
    sb.add("\n")
    sb.add_hard_neg(f"Base imponible: {_make_amount(rng, 25.0, 210.0)}", "amount")
    sb.add(" | ")
    sb.add_hard_neg("RD 244/2019", "legal_ref")
    sb.add(" | ")
    sb.add_hard_neg("Código CNMC 01234", "domain_term")
    sb.add("\n")
    text, entities, hard_negs = sb.build()
    return {
        "id": f"{split}_{sample_id:06d}",
        "split": split,
        "layout_id": f"pii_p{template_idx}",
        "is_pure_negative": True,
        "text": text,
        "entities": entities,
        "hard_negatives": hard_negs,
    }


def _build_pii_doc(
    rng: random.Random,
    *,
    sample_id: int,
    split: SplitName,
    template_idx: int,
) -> dict[str, Any]:
    unseen_ocr = split == "test_pii_adversarial_unseen"
    sb = SpanBuilder()

    titular = _make_person_name(rng, split)
    addr, cp, city = _make_address_private(
        rng,
        split,
        multiline=(rng.random() < 0.55 or template_idx in {1, 4, 7, 10, 13, 15, 17}),
        unseen_ocr=unseen_ocr,
    )
    dni_raw = rng.choice((_gen_dni, _gen_nie, _gen_cif))(rng)
    dni = _apply_ocr_noise_to_token(rng, dni_raw, kind="dni", unseen_ocr=unseen_ocr)
    cups = _apply_ocr_noise_to_token(rng, _gen_cups(rng), kind="cups", unseen_ocr=unseen_ocr)
    iban = _apply_ocr_noise_to_token(rng, _gen_iban(rng), kind="iban", unseen_ocr=unseen_ocr)
    card = _apply_ocr_noise_to_token(rng, _gen_luhn_card(rng), kind="card", unseen_ocr=unseen_ocr)
    phone = _gen_phone(rng, unseen_ocr=unseen_ocr)
    email = _make_email(rng, sample_id, titular)
    contrato = _make_contract_id(rng, unseen_ocr=unseen_ocr)
    plate = _gen_plate(rng)

    style = template_idx % 6

    if style == 0:
        # Bloque destinatario sin etiqueta arriba a la derecha + factura energía
        sb.add("FACTURA DE SUMINISTRO ELÉCTRICO\n")
        sb.add_entity(titular, "TITULAR")
        sb.add("\n")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f"\n{cp} {city}\n")
        sb.add("NIF/CIF: ")
        sb.add_entity(dni, "DNI_NIE_CIF")
        sb.add(" | CUPS: ")
        sb.add_entity(cups, "CUPS")
        sb.add("\n")
        if rng.random() < 0.70:
            sb.add("Domiciliación bancaria: ")
            sb.add_entity(iban, "IBAN")
            sb.add("\n")
        if rng.random() < 0.65:
            sb.add("Mandato SEPA: ")
            sb.add_entity(contrato, "CONTRATO_SEPA")
            sb.add("\n")
        _add_domain_block(sb, rng)
        _add_corporate_footer(sb, rng, split)

    elif style == 1:
        # Saludo personalizado sin etiqueta + dirección partida + tarjeta/teléfono
        salutation = rng.choice(("Estimado/a ", "A la atención de ", "Sr./Sra. ", "Hola "))
        sb.add(f"COMUNICACIÓN DE PÓLIZA\n{salutation}")
        sb.add_entity(titular, "TITULAR")
        sb.add(",\nAdjuntamos recibo de ")
        sb.add_hard_neg("Inmueble asegurado", "domain_term")
        sb.add(" situado en:\n")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f"\n{cp} {city}\n")
        if rng.random() < 0.60:
            sb.add("Vehículo matrícula ")
            sb.add_entity(plate, "MATRICULA")
            sb.add(" · ")
        sb.add("Póliza: ")
        sb.add_entity(contrato, "CONTRATO_SEPA")
        sb.add("\n")
        if rng.random() < 0.55:
            sb.add("Cargo tarjeta: ")
            sb.add_entity(card, "TARJETA")
            sb.add("\n")
        sb.add("Contacto cliente: ")
        sb.add_entity(phone, "TELEFONO")
        sb.add(" / ")
        sb.add_entity(email, "EMAIL")
        sb.add("\n")
        _add_domain_block(sb, rng)
        _add_corporate_footer(sb, rng, split)

    elif style == 2:
        # Etiquetas mixtas + CUPS/IBAN en bloques con guiones y saltos
        sb.add("LIQUIDACIÓN GAS NATURAL\n")
        _add_corporate_footer(sb, rng, split)
        sb.add("Titular del contrato: ")
        sb.add_entity(titular, "TITULAR")
        sb.add("  Doc: ")
        sb.add_entity(dni, "DNI_NIE_CIF")
        sb.add("\nSuministro: ")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f" (CP {cp}, {city})\n")
        sb.add("Punto ")
        sb.add_entity(cups, "CUPS")
        sb.add(" | Ref. ")
        sb.add_entity(contrato, "CONTRATO_SEPA")
        sb.add("\nIBAN ")
        sb.add_entity(iban, "IBAN")
        sb.add("\nTel: ")
        sb.add_entity(phone, "TELEFONO")
        sb.add("\n")
        _add_domain_block(sb, rng)

    elif style == 3:
        # Sin etiquetas en nombre/dirección/email/teléfono en pie de página
        _add_domain_block(sb, rng)
        sb.add("Datos enviados a ")
        sb.add_entity(email, "EMAIL")
        sb.add(" y móvil ")
        sb.add_entity(phone, "TELEFONO")
        sb.add(".\nCuenta de cargo:\n")
        sb.add_entity(iban, "IBAN")
        sb.add("\n")
        if rng.random() < 0.50:
            sb.add("Tarjeta asociada ")
            sb.add_entity(card, "TARJETA")
            sb.add("\n")
        if rng.random() < 0.45:
            sb.add("Matrícula cubierta ")
            sb.add_entity(plate, "MATRICULA")
            sb.add("\n")
        sb.add("---\n")
        sb.add_entity(titular, "TITULAR")
        sb.add(" · ")
        sb.add_entity(dni, "DNI_NIE_CIF")
        sb.add("\n")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f", {cp} {city}\n")
        _add_corporate_footer(sb, rng, split)

    elif style == 4:
        # Formato OCR de dos columnas aplanado (telco + multi-línea)
        sb.add("FACTURA FIBRA + MÓVIL\n")
        sb.add("Contrato: ")
        sb.add_entity(contrato, "CONTRATO_SEPA")
        sb.add("   ")
        sb.add_hard_neg("Tarifa RL.2", "domain_term")
        sb.add(" / ")
        sb.add_hard_neg("Bono Social", "domain_term")
        sb.add("\n")
        sb.add_entity(titular, "TITULAR")
        sb.add("\n")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f"\nCP {cp} {city}\n")
        sb.add("Línea principal ")
        sb.add_entity(phone, "TELEFONO")
        sb.add(" | Notificaciones ")
        sb.add_entity(email, "EMAIL")
        sb.add("\nIdentificación ")
        sb.add_entity(dni, "DNI_NIE_CIF")
        sb.add("\nPago IBAN ")
        sb.add_entity(iban, "IBAN")
        sb.add("\n")
        if rng.random() < 0.40:
            sb.add("Respaldo tarjeta ")
            sb.add_entity(card, "TARJETA")
            sb.add("\n")
        _add_domain_block(sb, rng)
        _add_corporate_footer(sb, rng, split)

    else:
        # Formato minimalista adversario: casi todo sin etiqueta
        comp_name, comp_addr = rng.choice(_COMPANIES[split])
        sb.add_hard_neg(comp_name, "corporate_name")
        sb.add(" — ")
        sb.add_hard_neg(comp_addr, "corporate_address")
        sb.add("\n")
        sb.add_entity(titular, "TITULAR")
        sb.add("\n")
        sb.add_entity(dni, "DNI_NIE_CIF")
        sb.add("  ")
        sb.add_entity(phone, "TELEFONO")
        sb.add("\n")
        sb.add_entity(addr, "DIRECCION")
        sb.add(f" {cp} {city}\n")
        if rng.random() < 0.70:
            sb.add_entity(cups, "CUPS")
            sb.add("\n")
        if rng.random() < 0.65:
            sb.add_entity(iban, "IBAN")
            sb.add("\n")
        if rng.random() < 0.55:
            sb.add_entity(contrato, "CONTRATO_SEPA")
            sb.add("\n")
        if rng.random() < 0.45:
            sb.add_entity(email, "EMAIL")
            sb.add("\n")
        if rng.random() < 0.40:
            sb.add_entity(card, "TARJETA")
            sb.add("\n")
        if rng.random() < 0.45:
            sb.add_entity(plate, "MATRICULA")
            sb.add("\n")
        _add_domain_block(sb, rng)

    text, entities, hard_negs = sb.build()
    # Ordena y valida cero solapamientos
    entities_sorted = sorted(entities, key=lambda e: (e["start"], e["end"]))
    prev_end = -1
    for ent in entities_sorted:
        st, en = ent["start"], ent["end"]
        if not (0 <= st < en <= len(text)):
            raise RuntimeError(f"Span fuera de rango en {sample_id}: {ent} (len={len(text)})")
        if st < prev_end:
            raise RuntimeError(f"Solapamiento de spans en {sample_id}: {ent} prev_end={prev_end}")
        if not text[st:en].strip():
            raise RuntimeError(f"Span vacío en {sample_id}: {ent}")
        prev_end = en

    return {
        "id": f"{split}_{sample_id:06d}",
        "split": split,
        "layout_id": f"pii_p{template_idx}",
        "is_pure_negative": False,
        "text": text,
        "entities": entities_sorted,
        "hard_negatives": hard_negs,
    }


def _verify_disjoint_pools() -> None:
    splits: tuple[SplitName, ...] = ("train", "val", "test_pii_adversarial_unseen")
    pools = (
        ("first_names", _FIRST_NAMES),
        ("surnames", _SURNAMES),
        ("streets", _STREET_NAMES),
        ("cities", _CITIES),
        ("companies", _COMPANIES),
        ("sac_emails", _SAC_EMAILS),
    )
    for pool_name, mapping in pools:
        for i, s1 in enumerate(splits):
            for s2 in splits[i + 1 :]:
                overlap = set(mapping[s1]) & set(mapping[s2])
                if overlap:
                    raise RuntimeError(f"Fuga en pool {pool_name} entre {s1} y {s2}: {overlap}")


def generate_pii_dataset(
    *,
    samples: int = 30000,
    seed: int = 42,
    out_dir: Path,
    pure_negative_ratio: float = 0.15,
) -> dict[str, Any]:
    """Genera train/val/test_pii_adversarial_unseen deterministas con spans exactos."""
    if samples < 30:
        raise ValueError("--samples debe ser >= 30.")
    _verify_disjoint_pools()

    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)

    n_val = max(3, round(samples * 0.10))
    n_test = max(3, round(samples * 0.10))
    n_train = samples - n_val - n_test

    plan: tuple[tuple[SplitName, int, tuple[int, ...], str], ...] = (
        ("train", n_train, TRAIN_TEMPLATES, "pii_ner_train.jsonl"),
        ("val", n_val, VAL_TEMPLATES, "pii_ner_val.jsonl"),
        (
            "test_pii_adversarial_unseen",
            n_test,
            TEST_TEMPLATES,
            "test_pii_adversarial_unseen.jsonl",
        ),
    )

    sample_id = 0
    entity_counts: dict[str, int] = dict.fromkeys(ENTITY_LABELS, 0)
    split_counts: dict[str, int] = {}
    pure_neg_counts: dict[str, int] = {}
    layouts_by_split: dict[str, set[str]] = {}
    test_sha256 = ""

    for split_name, count, templates, filename in plan:
        records: list[dict[str, Any]] = []
        split_layouts: set[str] = set()
        pure_negs = 0
        for i in range(count):
            sample_id += 1
            tpl_idx = templates[i % len(templates)]
            if rng.random() < pure_negative_ratio:
                rec = _build_pure_negative_doc(
                    rng, sample_id=sample_id, split=split_name, template_idx=tpl_idx
                )
                pure_negs += 1
            else:
                rec = _build_pii_doc(
                    rng, sample_id=sample_id, split=split_name, template_idx=tpl_idx
                )
            for ent in rec["entities"]:
                entity_counts[ent["label"]] += 1
            split_layouts.add(rec["layout_id"])
            records.append(rec)

        layouts_by_split[split_name] = split_layouts
        split_counts[split_name] = len(records)
        pure_neg_counts[split_name] = pure_negs

        target = out_dir / filename
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
        target.write_text(payload, encoding="utf-8")
        if split_name == "test_pii_adversarial_unseen":
            test_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()

    # Comprueba disyunción de layouts entre splits
    if not layouts_by_split["train"].isdisjoint(layouts_by_split["val"]):
        raise RuntimeError("Fuga de plantillas entre train y val.")
    if not layouts_by_split["train"].isdisjoint(layouts_by_split["test_pii_adversarial_unseen"]):
        raise RuntimeError("Fuga de plantillas entre train y test_pii_adversarial_unseen.")
    if not layouts_by_split["val"].isdisjoint(layouts_by_split["test_pii_adversarial_unseen"]):
        raise RuntimeError("Fuga de plantillas entre val y test_pii_adversarial_unseen.")

    return {
        "seed": seed,
        "total_samples": sample_id,
        "splits": split_counts,
        "pure_negatives": pure_neg_counts,
        "entity_counts": entity_counts,
        "bio_label_count": len(BIO_LABELS),
        "layouts_disjoint": True,
        "pools_disjoint": True,
        "test_pii_adversarial_unseen_sha256": test_sha256,
        "out_dir": str(out_dir),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Genera 30k muestras NER adversarias en español (0 PII real)."
    )
    parser.add_argument("--samples", type=int, default=30000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path("ml/data"))
    parser.add_argument("--pure-negative-ratio", type=float, default=0.15)
    args = parser.parse_args(argv)
    summary = generate_pii_dataset(
        samples=args.samples,
        seed=args.seed,
        out_dir=args.out,
        pure_negative_ratio=args.pure_negative_ratio,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
