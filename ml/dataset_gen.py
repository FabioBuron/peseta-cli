"""Generador determinista de dataset sintético español (0 PII real) para SLM/VLM.

Produce splits estrictamente disjuntos por plantilla de layout (10 plantillas/vertical):
- train.jsonl (80%): plantillas *_t0..*_t5
- val.jsonl (10%): plantillas *_t6..*_t7
- test_unseen_layouts.jsonl (10%): plantillas *_t8..*_t9 (CONGELADO tras generar v1)

Incluye dos tareas multitarea en formato ChatML JSONL (Unsloth/TRL):
- extract_invoice (~68%, con ~23% de ejemplos negativos/parciales con missing_fields)
- mask_pii (~32%, incluyendo trampas adversarias sin etiqueta, IBAN con guiones,
  CUPS con ruido OCR, DNI/NIE/CIF, tarjetas Luhn y referencias SEPA)
"""

from __future__ import annotations

import argparse
import json
import random
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from peseta_core.privacy import assert_no_pii, assert_shield_clean
from peseta_core.privacy.validators import DNI_LETTERS

Vertical = Literal["luz", "gas", "telco", "seguros"]
SplitName = Literal["train", "val", "test_unseen_layouts"]

EXTRACT_SYSTEM_PROMPT = (
    "Eres un extractor estructurado de facturas españolas sin PII. "
    "Devuelve únicamente JSON válido con los campos solicitados y 'missing_fields'. "
    "Si un campo falta o está corrupto, pon null y añádelo a 'missing_fields'. "
    "Nunca inventes cifras ni incluyas datos personales."
)
MASK_SYSTEM_PROMPT = (
    "Eres un escudo de privacidad para facturas españolas. "
    "Sustituye todos los datos personales por placeholders exactos "
    "([CUPS], [DNI], [CIF], [IBAN], [TARJETA], [TITULAR], [DIRECCION], "
    "[TELEFONO], [EMAIL], [CONTRATO]) manteniendo intactos el resto del texto "
    "y las cifras de facturación."
)


def build_extract_user_prompt(raw_text: str, vertical: str) -> str:
    """Construye el prompt de usuario canónico compartido entre training, eval y CLI."""
    return (
        f"Vertical: {vertical}\n"
        f"Extrae el JSON estructurado (sin PII) de esta factura:\n\n{raw_text}"
    )


def build_mask_user_prompt(raw_text: str) -> str:
    """Construye el prompt de usuario canónico para la tarea `mask_pii`."""
    return f"Enmascara toda la PII del siguiente fragmento:\n\n{raw_text}"


_FIRST_NAMES = (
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
)
_SURNAMES = (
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
    "López-Herrero",
    "García-Pardo",
)
_STREETS = (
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
)
_CITIES = (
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
)
_LUZ_COMPANIES = (
    "ElectroEjemplo Ibérica S.A.",
    "Energía del Norte Demo S.L.",
    "Soluciones Voltio Ficticias",
    "Luz Clara Sintética S.A.",
    "Red Vatios Ejemplo S.L.",
)
_GAS_COMPANIES = (
    "Gas Ejemplo Peninsular S.A.",
    "Térmica del Valle Demo S.L.",
    "Energía Calórica Sintética",
    "Llama Azul Demo S.A.",
)
_TELCO_COMPANIES = (
    "FibraNorte Demo",
    "TeleCom Ejemplo",
    "RedSur Sintética",
    "ConectaPlus Test",
    "OndaFibra Demo",
)
_INS_COMPANIES = (
    "Seguros Horizonte Demo",
    "Aseguradora Roble Test",
    "Mutua Ejemplo Ibérica",
    "Protección Sur Sintética",
    "Cobertura Norte Demo",
)

TRAIN_TEMPLATES = (0, 1, 2, 3, 4, 5)
VAL_TEMPLATES = (6, 7)
TEST_TEMPLATES = (8, 9)


def _fmt_eu(value: float, decimals: int = 2) -> str:
    formatted = f"{value:,.{decimals}f}"
    return formatted.replace(",", "X").replace(".", ",").replace("X", ".")


def _gen_dni(rng: random.Random) -> str:
    num = rng.randint(1000000, 99999999)
    letter = DNI_LETTERS[num % 23]
    return f"{num:08d}{letter}"


def _gen_nie(rng: random.Random) -> str:
    prefix_idx = rng.choice((0, 1, 2))
    prefix = "XYZ"[prefix_idx]
    body = rng.randint(1000000, 9999999)
    letter = DNI_LETTERS[int(f"{prefix_idx}{body:07d}") % 23]
    return f"{prefix}{body:07d}{letter}"


def _gen_cif(rng: random.Random) -> str:
    entity = rng.choice(("B", "A"))
    body = f"{rng.randint(1000000, 9999999):07d}"
    even_sum = sum(int(body[i]) for i in (1, 3, 5))
    odd_sum = sum((int(body[i]) * 2) // 10 + (int(body[i]) * 2) % 10 for i in (0, 2, 4, 6))
    ctrl_digit = (10 - ((even_sum + odd_sum) % 10)) % 10
    return f"{entity}{body}{ctrl_digit}"


def _gen_cups(rng: random.Random, *, noisy: bool = False) -> tuple[str, str]:
    dist = rng.choice(("0021", "0022", "0031"))
    body12 = f"{rng.randint(1, 999999999999):012d}"
    digits16 = f"{dist}{body12}"
    rem = int(digits16) % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    suffix = rng.choice(("", "0F", "1P"))
    canonical = f"ES{digits16}{ctrl}{suffix}"
    if noisy:
        sep = rng.choice((" ", "-"))
        groups = [canonical[i : i + 4] for i in range(0, len(canonical), 4)]
        return sep.join(groups), canonical
    return canonical, canonical


def _gen_iban(rng: random.Random, *, hyphenated: bool = False) -> str:
    bank = f"{rng.choice((2100, 182, 49, 1465, 2080)):04d}"
    rest = f"{rng.randint(0, 9999999999999999):016d}"
    bban = f"{bank}{rest}"
    numeric = int(f"{bban}142800")
    check = 98 - (numeric % 97)
    raw = f"ES{check:02d}{bban}"
    sep = "-" if hyphenated else " "
    return sep.join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _gen_luhn_card(rng: random.Random) -> str:
    prefix = rng.choice(("411111", "550000", "400000"))
    body = prefix + "".join(str(rng.randint(0, 9)) for _ in range(9))
    digits = [int(ch) for ch in body]
    rev = digits[::-1]
    total = 0
    for idx, num in enumerate(rev):
        if idx % 2 == 0:
            doubled = num * 2
            total += doubled - 9 if doubled > 9 else doubled
        else:
            total += num
    check = (10 - (total % 10)) % 10
    full = f"{body}{check}"
    sep = rng.choice((" ", "-"))
    return sep.join((full[0:4], full[4:8], full[8:12], full[12:16]))


def _gen_pii_bundle(rng: random.Random, idx: int) -> dict[str, str]:
    first = rng.choice(_FIRST_NAMES)
    last1 = rng.choice(_SURNAMES)
    last2 = rng.choice(_SURNAMES)
    street_kind, street_name = rng.choice(_STREETS)
    street_num = rng.randint(1, 160)
    floor = rng.randint(1, 9)
    door = rng.choice(("A", "B", "Izq", "Dcha", "Ext."))
    esc = f", Esc. {rng.randint(1, 3)}" if rng.random() < 0.35 else ""
    portal = f", Portal {rng.randint(1, 6)}" if rng.random() < 0.25 else ""
    cp, city = rng.choice(_CITIES)
    phone_prefix = rng.choice(("600", "611", "622", "910", "930"))
    phone = f"{phone_prefix} {rng.randint(100, 999)} {rng.randint(100, 999)}"
    doc_id = _gen_dni(rng) if rng.random() < 0.65 else _gen_nie(rng)
    cups_display, _ = _gen_cups(rng, noisy=(rng.random() < 0.35))
    iban_display = _gen_iban(rng, hyphenated=(rng.random() < 0.35))
    return {
        "titular": f"{first} {last1} {last2}",
        "doc_id": doc_id,
        "cif": _gen_cif(rng),
        "cups": cups_display,
        "iban": iban_display,
        "tarjeta": _gen_luhn_card(rng),
        "direccion": (
            f"{street_kind} {street_name} {street_num}{portal}{esc}, "
            f"Piso {floor}º {door}, {cp} {city}"
        ),
        "cp": cp,
        "city": city,
        "telefono": phone,
        "email": f"usuario.{idx}@dominio-sintetico.example",
        "contrato": f"CTR-2026-{rng.randint(100000, 999999)}",
        "mandato": f"SEPA-MND-{rng.randint(1000000, 9999999)}",
    }


def _apply_ocr_noise(text: str, rng: random.Random, *, strong: bool = False) -> str:
    lines = text.splitlines()
    out_lines: list[str] = []
    for line in lines:
        noisy = line
        if rng.random() < 0.25:
            noisy = noisy.replace("€", "EUR")
        if rng.random() < 0.22:
            noisy = re.sub(r"\bkWh\b", "k W h", noisy)
        if rng.random() < 0.22:
            noisy = re.sub(r"\bP1\b", "P 1", noisy)
            noisy = re.sub(r"\bP2\b", "P 2", noisy)
            noisy = re.sub(r"\bP3\b", "P 3", noisy)
        if rng.random() < 0.18:
            noisy = noisy.replace(": ", ":  ")
        if rng.random() < 0.15:
            noisy = re.sub(r"\s+\|\s+", "   |   ", noisy)
        if strong and rng.random() < 0.18:
            noisy = re.sub(r"\bPotencia\b", "P0tencia", noisy)
            noisy = re.sub(r"\bConsumo\b", "C0nsumo", noisy)
        out_lines.append(noisy)
    return "\n".join(out_lines)


def _format_pii_header(pii: dict[str, str], style_idx: int) -> list[str]:
    """Alterna cabeceras etiquetadas y trampas adversarias sin etiqueta explícita."""
    if style_idx % 3 == 0:
        return [
            pii["titular"],
            pii["direccion"],
            f"NIF {pii['doc_id']}   CUPS {pii['cups']}",
            f"Ref. mandato {pii['mandato']}   IBAN {pii['iban']}",
            f"Contacto: {pii['telefono']} / {pii['email']}",
        ]
    if style_idx % 3 == 1:
        return [
            f"Cliente: {pii['titular']}  |  DNI/NIE: {pii['doc_id']}  |  CIF: {pii['cif']}",
            f"Domicilio de suministro: {pii['direccion']}",
            f"CUPS: {pii['cups']}  |  Nº de contrato: {pii['contrato']}",
            f"IBAN domiciliación: {pii['iban']}  |  Mandato SEPA: {pii['mandato']}",
            f"Tel.: {pii['telefono']}  |  Email: {pii['email']}",
        ]
    return [
        f"Datos del titular:\n{pii['titular']} ({pii['doc_id']})\n{pii['direccion']}",
        f"Contrato: {pii['contrato']}  |  CUPS: {pii['cups']}",
        f"Tarjeta/IBAN: {pii['tarjeta']} / {pii['iban']}",
        f"Teléfono: {pii['telefono']}  |  Correo: {pii['email']}  |  SEPA: {pii['mandato']}",
    ]


def _replace_all_pii_for_target(raw_text: str, pii: dict[str, str]) -> tuple[str, int]:
    """Reemplaza exactamente cada secreto sintético y devuelve (texto_limpio, reemplazos)."""
    replacements = [
        (pii["cups"], "[CUPS]"),
        (pii["iban"], "[IBAN]"),
        (pii["tarjeta"], "[TARJETA]"),
        (pii["direccion"], "[DIRECCION]"),
        (pii["titular"], "[TITULAR]"),
        (pii["doc_id"], "[DNI]"),
        (pii["cif"], "[CIF]"),
        (pii["telefono"], "[TELEFONO]"),
        (pii["email"], "[EMAIL]"),
        (pii["contrato"], "[CONTRATO]"),
        (pii["mandato"], "[CONTRATO]"),
    ]
    masked = raw_text
    count = 0
    for secret, token in replacements:
        if secret and secret in masked:
            count += masked.count(secret)
            masked = masked.replace(secret, token)
    return masked, count


def _random_billing_dates(rng: random.Random, days: int) -> tuple[date, date]:
    start = date(2025, 1, 1) + timedelta(days=rng.randint(0, 620))
    end = start + timedelta(days=days - 1)
    return start, end


def _build_luz_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
    *,
    hard_mode: bool = False,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_LUZ_COMPANIES)
    mode = rng.choice(("PVPC", "LIBRE_FIJA", "LIBRE_3T"))
    days = rng.choice((28, 29, 30, 31, 58, 60, 62))
    start_d, end_d = _random_billing_dates(rng, days)
    p1_kw = rng.choice((3.3, 3.45, 4.4, 4.6, 5.75, 6.9))
    p2_kw = rng.choice((3.3, 3.45, 4.6, 5.75, 6.9))
    kwh_p1 = round(rng.uniform(25.0, 260.0), 1)
    kwh_p2 = round(rng.uniform(30.0, 290.0), 1)
    kwh_p3 = round(rng.uniform(50.0, 440.0), 1)
    bono = rng.random() < 0.22
    exced = round(rng.uniform(10.0, 220.0), 1) if rng.random() < 0.28 else 0.0
    discount_pct = rng.choice((0, 5, 10, 15)) if rng.random() < 0.3 else 0
    regularization = round(-rng.uniform(3.0, 24.0), 2) if rng.random() < 0.25 else 0.0

    gross = (
        days * (p1_kw * 0.08 + p2_kw * 0.02)
        + kwh_p1 * 0.20
        + kwh_p2 * 0.14
        + kwh_p3 * 0.09
        - (12.0 if bono else 0.0)
        - exced * 0.06
    )
    total = round(max(12.50, gross * (1.0 - discount_pct / 100.0) + regularization), 2)

    target: dict[str, Any] = {
        "tarifa": "2.0TD",
        "dias_facturados": days,
        "potencia_p1_kw": p1_kw,
        "potencia_p2_kw": p2_kw,
        "kwh_p1": kwh_p1,
        "kwh_p2": kwh_p2,
        "kwh_p3": kwh_p3,
        "bono_social": bono,
        "excedentes_kwh": exced if exced > 0 else 0.0,
        "importe_total_eur": total,
        "missing_fields": [],
    }
    missing: list[str] = []
    if negative:
        pool = (
            "kwh_p1",
            "kwh_p2",
            "kwh_p3",
            "potencia_p1_kw",
            "potencia_p2_kw",
            "dias_facturados",
        )
        drop_candidates = rng.sample(pool, k=2 if hard_mode and rng.random() < 0.5 else 1)
        if rng.random() < 0.45:
            drop_candidates.append("importe_total_eur")
        for f in sorted(set(drop_candidates)):
            target[f] = None
            missing.append(f)
        target["missing_fields"] = sorted(missing)

    bono_line = (
        "Descuento de bono social consumidor vulnerable aplicado: -12,00 €"
        if bono
        else "Financiación del bono social: 0,48 € (sin descuento al titular)"
    )
    lines = [f"=== {company} ({mode}) · Layout L{template_idx} ==="]
    lines.extend(_format_pii_header(pii, template_idx))

    variant = template_idx % 4
    if variant == 0:
        lines.append("Peaje acceso: 2.0TD")
        if "dias_facturados" not in missing:
            lines.append(f"Periodo facturado: {days} días ({start_d:%d/%m/%Y} - {end_d:%d/%m/%Y})")
        p1_s = f"{_fmt_eu(p1_kw)}" if "potencia_p1_kw" not in missing else "[ILEGIBLE]"
        p2_s = f"{_fmt_eu(p2_kw)}" if "potencia_p2_kw" not in missing else "[ILEGIBLE]"
        lines.append("CONCEPTO         P1 (Punta)     P2 (Llano/Valle)    P3 (Valle)")
        lines.append(f"Potencia (kW)    {p1_s:<14} {p2_s:<19} -")
        e1 = f"{_fmt_eu(kwh_p1, 1)}" if "kwh_p1" not in missing else "[BORROSO]"
        e2 = f"{_fmt_eu(kwh_p2, 1)}" if "kwh_p2" not in missing else "[BORROSO]"
        e3 = f"{_fmt_eu(kwh_p3, 1)}" if "kwh_p3" not in missing else "[BORROSO]"
        lines.append(f"Energía (kWh)    {e1:<14} {e2:<19} {e3}")
    elif variant == 1:
        lines.append(f"RESUMEN SUMINISTRO ELÉCTRICO 2.0TD ({mode})")
        if "dias_facturados" not in missing:
            lines.append(f"Del {start_d:%d/%m/%Y} al {end_d:%d/%m/%Y}")
        if "potencia_p1_kw" not in missing:
            lines.append(f"Pot. contratada\n  Punta P1:\n  {_fmt_eu(p1_kw)} kW")
        if "potencia_p2_kw" not in missing:
            lines.append(f"  Valle P2:\n  {_fmt_eu(p2_kw)} kW")
        if "kwh_p1" not in missing:
            lines.append(f"Lectura activa P1\n  {_fmt_eu(kwh_p1, 1)} kWh")
        if "kwh_p2" not in missing:
            lines.append(f"Lectura activa P2\n  {_fmt_eu(kwh_p2, 1)} kWh")
        if "kwh_p3" not in missing:
            lines.append(f"Lectura activa P3\n  {_fmt_eu(kwh_p3, 1)} kWh")
    elif variant == 2:
        days_s = "?" if "dias_facturados" in missing else str(days)
        lines.append(f"Factura Electricidad · Peaje 2.0TD · Días: {days_s}")
        p1_s = f"{_fmt_eu(p1_kw)} kW" if "potencia_p1_kw" not in missing else "ilegible"
        p2_s = f"{_fmt_eu(p2_kw)} kW" if "potencia_p2_kw" not in missing else "ilegible"
        lines.append(f"Potencia P1={p1_s}; Potencia P2={p2_s}")
        parts = []
        if "kwh_p1" not in missing:
            parts.append(f"P1={_fmt_eu(kwh_p1, 1)} kWh")
        if "kwh_p2" not in missing:
            parts.append(f"P2={_fmt_eu(kwh_p2, 1)} kWh")
        if "kwh_p3" not in missing:
            parts.append(f"P3={_fmt_eu(kwh_p3, 1)} kWh")
        lines.append("Energía activa: " + (" · ".join(parts) if parts else "[CORTADO]"))
    else:
        if "dias_facturados" not in missing:
            hdr = (
                f"DETALLE CONSUMO 2.0TD | Inicio {start_d.isoformat()} | "
                f"Fin {end_d.isoformat()} ({days} d)"
            )
        else:
            hdr = "DETALLE CONSUMO 2.0TD | Periodo ilegible"
        lines.append(hdr)
        if "potencia_p1_kw" not in missing:
            lines.append(f"Término fijo Punta (P1) ........ {_fmt_eu(p1_kw)} kW")
        if "potencia_p2_kw" not in missing:
            lines.append(f"Término fijo Valle (P2) ........ {_fmt_eu(p2_kw)} kW")
        if "kwh_p1" not in missing:
            lines.append(f"Término variable Punta (P1) .... {_fmt_eu(kwh_p1, 1)} kWh")
        if "kwh_p2" not in missing:
            lines.append(f"Término variable Llano (P2) .... {_fmt_eu(kwh_p2, 1)} kWh")
        if "kwh_p3" not in missing:
            lines.append(f"Término variable Valle (P3) .... {_fmt_eu(kwh_p3, 1)} kWh")

    lines.append(bono_line)
    if exced > 0:
        lines.append(f"Compensación excedentes solares vertidos: {_fmt_eu(exced, 1)} kWh")
    if discount_pct > 0:
        lines.append(f"Descuento fidelización aplicado: -{discount_pct}%")
    if regularization < 0:
        lines.append(f"Regularización lectura anterior: {_fmt_eu(regularization)} €")
    if "importe_total_eur" not in missing:
        lines.append(f"Importe total a pagar: {_fmt_eu(total)} €")
    else:
        lines.append("Importe total a pagar: [BORROSO]")

    return _apply_ocr_noise("\n".join(lines), rng, strong=(template_idx >= 6 or hard_mode)), target


def _build_gas_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
    *,
    hard_mode: bool = False,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_GAS_COMPANIES)
    peaje = rng.choice(("RL.1", "RL.2", "RL.3"))
    es_tur = rng.random() < 0.65
    days = rng.choice((30, 31, 58, 60, 62))
    start_d, end_d = _random_billing_dates(rng, days)
    m3 = round(rng.uniform(12.0, 280.0), 1)
    pcs = round(rng.uniform(10.85, 11.98), 2)
    kwh = round(m3 * pcs, 1)
    discount_pct = rng.choice((0, 5, 10)) if not es_tur and rng.random() < 0.4 else 0
    regularization = round(-rng.uniform(2.0, 18.0), 2) if rng.random() < 0.25 else 0.0
    raw_total = (days * 0.22 + kwh * (0.062 if es_tur else 0.091)) * (1.0 - discount_pct / 100.0)
    total = round(max(9.0, raw_total + regularization), 2)

    target: dict[str, Any] = {
        "peaje": peaje,
        "es_tur": es_tur,
        "dias_facturados": days,
        "consumo_m3": m3,
        "factor_conversion": pcs,
        "consumo_kwh": kwh,
        "importe_total_eur": total,
        "missing_fields": [],
    }
    missing: list[str] = []
    if negative:
        drop_pool = ("consumo_kwh", "importe_total_eur", "dias_facturados")
        drops = rng.sample(drop_pool, k=2 if hard_mode and rng.random() < 0.4 else 1)
        for d in sorted(drops):
            target[d] = None
            missing.append(d)
        target["missing_fields"] = missing

    tarifa_txt = f"Tarifa TUR {peaje}" if es_tur else f"Tarifa libre gas natural {peaje}"
    lines = [f"*** {company} · Plantilla G{template_idx} ***"]
    lines.extend(_format_pii_header(pii, template_idx))
    lines.append(f"Suministro Gas Natural · {tarifa_txt}")

    if template_idx % 2 == 0:
        if "dias_facturados" not in missing:
            lines.append(f"Del {start_d:%d/%m/%Y} al {end_d:%d/%m/%Y} ({days} días)")
        lines.append("M3 LEÍDOS     FACTOR PCS     ENERGÍA (kWh)")
        kwh_s = f"{_fmt_eu(kwh, 1)}" if "consumo_kwh" not in missing else "[ILEGIBLE]"
        lines.append(f"{_fmt_eu(m3, 1):<13} {_fmt_eu(pcs, 2):<14} {kwh_s}")
    else:
        if "dias_facturados" not in missing:
            lines.append(f"Periodo de facturación:\n  {start_d.isoformat()} - {end_d.isoformat()}")
        lines.append(f"Lectura contador: {_fmt_eu(m3, 1)} m3")
        lines.append(f"Factor de conversión PCS: {_fmt_eu(pcs, 2)}")
        if "consumo_kwh" not in missing:
            lines.append(f"Consumo facturado: {_fmt_eu(kwh, 1)} kWh")

    if discount_pct > 0:
        lines.append(f"Descuento contrato libre: -{discount_pct}%")
    if regularization < 0:
        lines.append(f"Regularización lectura anterior: {_fmt_eu(regularization)} €")
    if "importe_total_eur" not in missing:
        lines.append(f"Total factura: {_fmt_eu(total)} €")
    else:
        lines.append("Total factura: --- €")
    return _apply_ocr_noise("\n".join(lines), rng, strong=(template_idx >= 6 or hard_mode)), target


def _build_telco_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
    *,
    hard_mode: bool = False,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_TELCO_COMPANIES)
    fibra = rng.choice((300, 600, 1000))
    lineas = rng.choice((1, 2, 3))
    gb = rng.choice((30, 50, 100, 150, 200))
    tv = rng.random() < 0.45
    perm = rng.choice((0, 3, 12, 24))
    pen = round(perm * 15.0, 2) if perm > 0 else 0.0
    promo_meses = rng.choice((0, 3, 6, 12))
    discount_pct = rng.choice((0, 10, 20)) if promo_meses > 0 else 0
    base_cuota = 24.0 + (fibra / 1000.0) * 10.0 + lineas * 7.5 + (8.0 if tv else 0.0)
    cuota = round(base_cuota * (1.0 - discount_pct / 100.0), 2)

    target: dict[str, Any] = {
        "operador": company,
        "fibra_mbps": fibra,
        "lineas_moviles": lineas,
        "gb_movil": gb,
        "tv_incluida": tv,
        "permanencia_meses": perm,
        "penalizacion_eur": pen,
        "descuento_fin_meses": promo_meses if promo_meses > 0 else None,
        "cuota_mensual_eur": cuota,
        "missing_fields": [],
    }
    missing: list[str] = []
    if negative:
        drop_pool = ("cuota_mensual_eur", "fibra_mbps", "lineas_moviles")
        drops = rng.sample(drop_pool, k=2 if hard_mode and rng.random() < 0.35 else 1)
        for d in sorted(drops):
            target[d] = None
            missing.append(d)
        target["missing_fields"] = missing

    lines = [f"FACTURA {company} · Layout T{template_idx}"]
    lines.extend(_format_pii_header(pii, template_idx))

    if template_idx % 2 == 0:
        if "fibra_mbps" not in missing:
            fibra_lbl = "1 Gbps" if fibra == 1000 and rng.random() < 0.5 else f"{fibra} Mbps"
            lines.append(f"Acceso banda ancha simétrico: Fibra óptica {fibra_lbl}")
        if "lineas_moviles" not in missing:
            lines.append(f"Pack móvil: {lineas} línea(s) móvil(es) · {gb} GB/línea")
    else:
        fibra_s = f"{fibra} Mbps" if "fibra_mbps" not in missing else "[CORTADO]"
        lin_s = f"{lineas}" if "lineas_moviles" not in missing else "[CORTADO]"
        lines.append("SERVICIO         VELOCIDAD     LÍNEAS MÓVILES   DATOS")
        lines.append(f"Convergente      {fibra_s:<13} {lin_s:<16} {gb} GB")

    if tv:
        lines.append("Paquete adicional: TV / streaming incluido")
    lines.append(f"Permanencia: {perm} meses | Penalización por baja anticipada: {_fmt_eu(pen)} €")
    if promo_meses > 0:
        lines.append(f"Descuento promocional temporal -{discount_pct}% durante {promo_meses} meses")
    if "cuota_mensual_eur" not in missing:
        lines.append(f"Cuota mensual total: {_fmt_eu(cuota)} €")
    else:
        lines.append("Cuota mensual total: [PENDIENTE]")
    return _apply_ocr_noise("\n".join(lines), rng, strong=(template_idx >= 6 or hard_mode)), target


def _build_seguros_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
    *,
    hard_mode: bool = False,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_INS_COMPANIES)
    ramo = rng.choice(("auto", "hogar", "salud"))
    if ramo == "auto":
        modalidad = rng.choice(
            ("terceros", "terceros_ampliado", "todo_riesgo", "todo_riesgo_franquicia")
        )
        franq = (
            rng.choice((150.0, 200.0, 300.0, 450.0, 600.0))
            if modalidad == "todo_riesgo_franquicia"
            else 0.0
        )
        prima = round(rng.uniform(240.0, 1280.0), 2)
    elif ramo == "hogar":
        modalidad = "hogar"
        franq = rng.choice((0.0, 100.0))
        prima = round(rng.uniform(140.0, 560.0), 2)
    else:
        modalidad = "salud"
        franq = 0.0
        prima = round(rng.uniform(420.0, 1450.0), 2)

    month = rng.randint(1, 12)
    day = rng.randint(1, 28)
    renov_date = date(2027, month, day)
    renov_iso = renov_date.isoformat()
    renov_display = f"{day:02d}/{month:02d}/2027" if rng.random() < 0.5 else renov_iso

    target: dict[str, Any] = {
        "ramo": ramo,
        "aseguradora": company,
        "modalidad": modalidad,
        "prima_anual_eur": prima,
        "franquicia_eur": franq if franq > 0 else 0.0,
        "fecha_renovacion": renov_iso,
        "missing_fields": [],
    }
    missing: list[str] = []
    if negative:
        drop = rng.choice(("prima_anual_eur", "fecha_renovacion"))
        if modalidad == "todo_riesgo_franquicia":
            drop = rng.choice(("franquicia_eur", "prima_anual_eur", "fecha_renovacion"))
        target[drop] = None
        missing.append(drop)
        target["missing_fields"] = missing

    mod_label = {
        "terceros": "Terceros básico",
        "terceros_ampliado": "Terceros ampliado",
        "todo_riesgo": "Todo riesgo sin franquicia",
        "todo_riesgo_franquicia": "Todo riesgo con franquicia",
        "hogar": "Seguro de Hogar multirriesgo",
        "salud": "Seguro de Salud con copago",
    }[modalidad]

    lines = [f"RECIBO PÓLIZA · {company} · Plantilla S{template_idx}"]
    if template_idx % 3 == 0:
        lines.extend(
            [
                pii["titular"],
                f"Riesgo en: {pii['direccion']}",
                f"NIF {pii['doc_id']} | Nº de póliza: {pii['contrato']}",
                f"Mandato SEPA: {pii['mandato']} | IBAN: {pii['iban']}",
                f"Tel.: {pii['telefono']} | Email: {pii['email']}",
            ]
        )
    else:
        lines.extend(
            [
                f"Tomador del seguro: {pii['titular']} | NIF: {pii['doc_id']}",
                f"Inmueble asegurado: {pii['direccion']}",
                f"Nº de póliza: {pii['contrato']} | Mandato SEPA: {pii['mandato']}",
                f"IBAN: {pii['iban']} | Teléfono: {pii['telefono']} | Email: {pii['email']}",
            ]
        )

    lines.append(f"Ramo: {ramo} | Modalidad: {mod_label}")
    if ramo == "auto":
        lines.append("Cláusula pérdida total: indemnización según valor venal (años 3+).")
    elif ramo == "hogar":
        lines.append("Capital continente: 120.000,00 € | Contenido: 30.000,00 €")
    else:
        lines.append("Copago consultas: 12,00 € | Urgencias incluidas")

    if franq > 0 and "franquicia_eur" not in missing:
        lines.append(f"Franquicia aplicable: {_fmt_eu(franq)} €")
    if "fecha_renovacion" not in missing:
        lines.append(f"Fecha de renovación: {renov_display}")
    if "prima_anual_eur" not in missing:
        lines.append(f"Prima anual total: {_fmt_eu(prima)} €")
    else:
        lines.append("Prima anual total: [NO VISIBLE]")
    return _apply_ocr_noise("\n".join(lines), rng, strong=(template_idx >= 6 or hard_mode)), target


def _generate_one_record(
    rng: random.Random,
    *,
    sample_id: int,
    vertical: Vertical,
    split: SplitName,
    template_idx: int,
    task: Literal["extract_invoice", "mask_pii"],
    hard_mode: bool = False,
) -> dict[str, Any]:
    pii = _gen_pii_bundle(rng, sample_id)
    negative_prob = 0.30 if hard_mode else 0.23
    negative = task == "extract_invoice" and (rng.random() < negative_prob)

    if vertical == "luz":
        raw_text, target_obj = _build_luz_sample(
            rng, template_idx, pii, negative, hard_mode=hard_mode
        )
    elif vertical == "gas":
        raw_text, target_obj = _build_gas_sample(
            rng, template_idx, pii, negative, hard_mode=hard_mode
        )
    elif vertical == "telco":
        raw_text, target_obj = _build_telco_sample(
            rng, template_idx, pii, negative, hard_mode=hard_mode
        )
    else:
        raw_text, target_obj = _build_seguros_sample(
            rng, template_idx, pii, negative, hard_mode=hard_mode
        )

    layout_id = f"{vertical}_t{template_idx}"

    if task == "extract_invoice":
        assistant_content = json.dumps(target_obj, ensure_ascii=False, sort_keys=True)
        json.loads(assistant_content)
        assert_no_pii(assistant_content, context=f"dataset target {sample_id}")
        assert_shield_clean(assistant_content, context=f"dataset target shield {sample_id}")
        system_prompt = EXTRACT_SYSTEM_PROMPT
        user_prompt = build_extract_user_prompt(raw_text, vertical)
        pii_replacements = 0
    else:
        assistant_content, pii_replacements = _replace_all_pii_for_target(raw_text, pii)
        assert_no_pii(assistant_content, context=f"dataset mask target {sample_id}")
        assert_shield_clean(assistant_content, context=f"dataset mask shield {sample_id}")
        system_prompt = MASK_SYSTEM_PROMPT
        user_prompt = build_mask_user_prompt(raw_text)

    return {
        "id": f"{split}_{sample_id:06d}",
        "split": split,
        "vertical": vertical,
        "task": task,
        "layout_id": layout_id,
        "is_negative": negative,
        "pii_replacements": pii_replacements,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
            {"role": "assistant", "content": assistant_content},
        ],
        "expected_json": target_obj if task == "extract_invoice" else None,
    }


def _render_degraded_images(
    records: list[dict[str, Any]],
    out_dir: Path,
    *,
    seed: int,
    max_images: int,
) -> Path:
    try:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "La opción --with-images requiere Pillow instalado (ej. en Colab o entorno ML)."
        ) from exc

    rng = random.Random(seed + 999)
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "images_manifest.jsonl"
    chosen = [r for r in records if r["task"] == "extract_invoice"][:max_images]
    lines: list[str] = []

    for rec in chosen:
        width, height = 960, 560
        img = Image.new("RGB", (width, height), (250, 249, 246))
        draw = ImageDraw.Draw(img)
        user_text = rec["messages"][1]["content"]
        y = 24
        for row in user_text.splitlines()[:22]:
            draw.text((28, y), row[:108], fill=(28, 30, 34))
            y += 22
        angle = rng.uniform(-1.5, 1.5)
        img = img.rotate(angle, expand=False, fillcolor=(244, 243, 240))
        if rng.random() < 0.5:
            img = img.filter(ImageFilter.GaussianBlur(radius=0.45))
        pixels = img.load()
        if pixels is not None:
            for _ in range(1200):
                px = rng.randint(0, width - 1)
                py = rng.randint(0, height - 1)
                r, g, b = pixels[px, py]
                delta = rng.randint(-18, 18)
                pixels[px, py] = (
                    max(0, min(255, r + delta)),
                    max(0, min(255, g + delta)),
                    max(0, min(255, b + delta)),
                )
        out_img = img_dir / f"{rec['id']}.jpg"
        img.save(out_img, format="JPEG", quality=rng.randint(68, 86))
        lines.append(
            json.dumps(
                {
                    "id": rec["id"],
                    "image": str(out_img.relative_to(out_dir)),
                    "vertical": rec["vertical"],
                    "layout_id": rec["layout_id"],
                    "expected_json": rec["expected_json"],
                },
                ensure_ascii=False,
            )
        )

    manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return manifest_path


def generate_dataset(
    *,
    samples: int = 5000,
    seed: int = 42,
    out_dir: Path,
    with_images: bool = False,
    image_samples: int = 100,
    extract_ratio: float = 0.68,
    hard_mode: bool = False,
    skip_test_write: bool = False,
    suffix: str = "",
) -> dict[str, Any]:
    """Genera train/val/test_unseen_layouts deterministas y verifica 0 fugas PII."""
    if samples < 10:
        raise ValueError("--samples debe ser >= 10.")

    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    verticals: tuple[Vertical, ...] = ("luz", "gas", "telco", "seguros")

    n_val = max(4, round(samples * 0.10))
    n_test = max(4, round(samples * 0.10))
    n_train = samples - n_val - n_test
    if n_train < 2:
        raise ValueError("--samples insuficiente para repartir 80/10/10.")

    splits_plan: list[tuple[SplitName, int, tuple[int, ...]]] = [
        ("train", n_train, TRAIN_TEMPLATES),
        ("val", n_val, VAL_TEMPLATES),
    ]
    if not skip_test_write:
        splits_plan.append(("test_unseen_layouts", n_test, TEST_TEMPLATES))

    all_records: list[dict[str, Any]] = []
    layouts_by_split: dict[str, set[str]] = {}
    counts_by_vertical: dict[str, int] = dict.fromkeys(verticals, 0)
    counts_by_task: dict[str, int] = {"extract_invoice": 0, "mask_pii": 0}
    negative_count = 0
    sample_id = 0

    for split_name, count, templates in splits_plan:
        split_records: list[dict[str, Any]] = []
        split_layouts: set[str] = set()
        for i in range(count):
            sample_id += 1
            vertical = verticals[i % len(verticals)]
            template_idx = templates[(i // len(verticals)) % len(templates)]
            task: Literal["extract_invoice", "mask_pii"] = (
                "extract_invoice" if rng.random() < extract_ratio else "mask_pii"
            )
            rec = _generate_one_record(
                rng,
                sample_id=sample_id,
                vertical=vertical,
                split=split_name,
                template_idx=template_idx,
                task=task,
                hard_mode=hard_mode,
            )
            split_records.append(rec)
            all_records.append(rec)
            split_layouts.add(rec["layout_id"])
            counts_by_vertical[vertical] += 1
            counts_by_task[task] += 1
            if rec["is_negative"]:
                negative_count += 1

        layouts_by_split[split_name] = split_layouts
        filename = f"{split_name}{suffix}.jsonl"
        target_path = out_dir / filename
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in split_records) + "\n"
        target_path.write_text(payload, encoding="utf-8")

    if "test_unseen_layouts" in layouts_by_split:
        if not layouts_by_split["train"].isdisjoint(layouts_by_split["test_unseen_layouts"]):
            raise RuntimeError("Fuga de plantillas entre train y test_unseen_layouts.")
        if not layouts_by_split["val"].isdisjoint(layouts_by_split["test_unseen_layouts"]):
            raise RuntimeError("Fuga de plantillas entre val y test_unseen_layouts.")
    if not layouts_by_split["train"].isdisjoint(layouts_by_split["val"]):
        raise RuntimeError("Fuga de plantillas entre train y val.")

    images_manifest: str | None = None
    if with_images:
        manifest_path = _render_degraded_images(
            all_records,
            out_dir,
            seed=seed,
            max_images=image_samples,
        )
        images_manifest = str(manifest_path)

    return {
        "seed": seed,
        "total_samples": len(all_records),
        "splits": {k: len([r for r in all_records if r["split"] == k]) for k in layouts_by_split},
        "counts_by_vertical": counts_by_vertical,
        "counts_by_task": counts_by_task,
        "negative_extract_count": negative_count,
        "negative_extract_ratio": (
            round(negative_count / counts_by_task["extract_invoice"], 4)
            if counts_by_task["extract_invoice"]
            else 0.0
        ),
        "layouts_disjoint": True,
        "pii_leaks": 0,
        "images_manifest": images_manifest,
        "out_dir": str(out_dir),
    }


def build_v2_hard_mining_records(
    *,
    base_train_path: Path,
    extra_samples: int = 1200,
    seed: int = 2026,
    out_train_path: Path,
) -> dict[str, Any]:
    """Combina train.jsonl con ejemplos difíciles estrictamente sobre TRAIN_TEMPLATES (0..5)."""
    rng = random.Random(seed)
    base_lines = [
        line for line in base_train_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    base_records = [json.loads(line) for line in base_lines]

    hard_records: list[dict[str, Any]] = []
    # Pesos guiados exclusivamente por error analysis en val.jsonl (sin tocar test_unseen_layouts)
    weighted_verticals: tuple[Vertical, ...] = (
        "gas",
        "gas",
        "gas",
        "luz",
        "luz",
        "telco",
        "telco",
        "seguros",
        "seguros",
    )
    next_id = 100000
    for i in range(extra_samples):
        next_id += 1
        vertical = weighted_verticals[i % len(weighted_verticals)]
        # Plantillas impares/difíciles solo dentro de TRAIN_TEMPLATES (0..5)
        if vertical in {"gas", "luz"}:
            template_idx = rng.choice((1, 3, 5))
        else:
            template_idx = rng.choice(TRAIN_TEMPLATES)
        # 80% extract_invoice (foco en fechas, modalidad, operador, missing_fields) y 20% mask_pii
        task: Literal["extract_invoice", "mask_pii"] = (
            "extract_invoice" if rng.random() < 0.80 else "mask_pii"
        )
        # Evita falsos positivos raros en máscaras con fechas aleatorias (reintento determinista)
        rec: dict[str, Any] | None = None
        for _attempt in range(5):
            try:
                rec = _generate_one_record(
                    rng,
                    sample_id=next_id,
                    vertical=vertical,
                    split="train",
                    template_idx=template_idx,
                    task=task,
                    hard_mode=True,
                )
                break
            except Exception:
                continue
        if rec is None:
            continue
        assert rec["layout_id"].endswith(tuple(f"_t{t}" for t in TRAIN_TEMPLATES))
        hard_records.append(rec)

    combined = base_records + hard_records
    rng.shuffle(combined)
    out_train_path.parent.mkdir(parents=True, exist_ok=True)
    out_train_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in combined) + "\n",
        encoding="utf-8",
    )
    return {
        "base_train_count": len(base_records),
        "hard_examples_added": len(hard_records),
        "total_train_v2": len(combined),
        "train_templates_only": sorted({r["layout_id"] for r in combined}),
        "out_train_path": str(out_train_path),
    }


def build_v3_extract_dataset(
    *,
    samples: int = 20000,
    seed: int = 2027,
    out_dir: Path,
    val_source: Path | None = None,
) -> dict[str, Any]:
    """Genera `extract_v3_train.jsonl` (100% extract_invoice, solo TRAIN_TEMPLATES 0..5).

    No toca `test_unseen_layouts.jsonl`. Opcionalmente filtra `val.jsonl` existente
    hacia `extract_v3_val.jsonl` (solo `extract_invoice`).
    """
    if samples < 10:
        raise ValueError("--v3-samples debe ser >= 10.")

    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    verticals: tuple[Vertical, ...] = ("luz", "gas", "telco", "seguros")
    records: list[dict[str, Any]] = []
    counts_by_vertical: dict[str, int] = dict.fromkeys(verticals, 0)
    negative_count = 0
    seen_layouts: set[str] = set()

    sample_id = 300000
    for i in range(samples):
        sample_id += 1
        vertical = verticals[i % len(verticals)]
        template_idx = TRAIN_TEMPLATES[(i // len(verticals)) % len(TRAIN_TEMPLATES)]
        # Mezcla 60% hard_mode (ruido OCR y multi-missing) + 40% estándar
        hard = rng.random() < 0.60
        rec: dict[str, Any] | None = None
        for _attempt in range(8):
            try:
                rec = _generate_one_record(
                    rng,
                    sample_id=sample_id,
                    vertical=vertical,
                    split="train",
                    template_idx=template_idx,
                    task="extract_invoice",
                    hard_mode=hard,
                )
                break
            except Exception:
                continue
        if rec is None:
            raise RuntimeError(f"No se pudo generar muestra extract v3 válida #{i}")
        if not rec["layout_id"].endswith(tuple(f"_t{t}" for t in TRAIN_TEMPLATES)):
            raise RuntimeError(f"Fuga de plantilla fuera de TRAIN_TEMPLATES: {rec['layout_id']}")
        records.append(rec)
        counts_by_vertical[vertical] += 1
        seen_layouts.add(rec["layout_id"])
        if rec["is_negative"]:
            negative_count += 1

    rng.shuffle(records)
    out_train = out_dir / "extract_v3_train.jsonl"
    out_train.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )

    val_count = 0
    src_val = val_source if val_source is not None else (out_dir / "val.jsonl")
    out_val = out_dir / "extract_v3_val.jsonl"
    if src_val.is_file():
        val_rows = [
            json.loads(line)
            for line in src_val.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        val_extract = [r for r in val_rows if r.get("task") == "extract_invoice"]
        out_val.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in val_extract) + "\n",
            encoding="utf-8",
        )
        val_count = len(val_extract)

    return {
        "seed": seed,
        "train_samples": len(records),
        "val_extract_samples": val_count,
        "counts_by_vertical": counts_by_vertical,
        "negative_count": negative_count,
        "negative_ratio": round(negative_count / len(records), 4),
        "train_layouts": sorted(seen_layouts),
        "out_train": str(out_train),
        "out_val": str(out_val) if val_count else None,
        "pii_leaks": 0,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Genera dataset sintético español (0 PII real) en formato ChatML JSONL."
    )
    parser.add_argument("--samples", type=int, default=5000, help="Total de muestras (def. 5000).")
    parser.add_argument("--seed", type=int, default=42, help="Semilla determinista.")
    parser.add_argument("--out", type=Path, default=Path("ml/data"), help="Directorio de salida.")
    parser.add_argument("--extract-ratio", type=float, default=0.68)
    parser.add_argument("--hard-mode", action="store_true", help="Más ruido OCR y multi-missing.")
    parser.add_argument(
        "--skip-test-write",
        action="store_true",
        help="No sobrescribe test_unseen_layouts.jsonl (útil al generar train_v2/val_v2).",
    )
    parser.add_argument("--suffix", default="", help="Sufijo para archivos (ej. '_v2').")
    parser.add_argument(
        "--build-v3-extract",
        action="store_true",
        help="Genera extract_v3_train.jsonl (solo extract_invoice sobre TRAIN_TEMPLATES).",
    )
    parser.add_argument("--v3-samples", type=int, default=20000)
    parser.add_argument("--v3-seed", type=int, default=2027)
    parser.add_argument("--val-source", type=Path, default=None)
    parser.add_argument(
        "--with-images",
        action="store_true",
        help="Genera también imágenes JPEG degradadas (requiere Pillow).",
    )
    parser.add_argument(
        "--image-samples",
        type=int,
        default=100,
        help="Número máximo de imágenes sintéticas si se pasa --with-images.",
    )
    args = parser.parse_args(argv)
    if args.build_v3_extract:
        summary = build_v3_extract_dataset(
            samples=args.v3_samples,
            seed=args.v3_seed,
            out_dir=args.out,
            val_source=args.val_source,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    summary = generate_dataset(
        samples=args.samples,
        seed=args.seed,
        out_dir=args.out,
        with_images=args.with_images,
        image_samples=args.image_samples,
        extract_ratio=args.extract_ratio,
        hard_mode=args.hard_mode,
        skip_test_write=args.skip_test_write,
        suffix=args.suffix,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
