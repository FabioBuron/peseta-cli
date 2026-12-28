"""Generador determinista de dataset sintético español (0 PII real) para SLM/VLM.

Produce splits estrictamente disjuntos por plantilla de layout:
- train.jsonl (80%): plantillas *_t0..*_t3
- val.jsonl (10%): plantilla *_t4
- test_unseen_layouts.jsonl (10%): plantillas *_t5, *_t6

Incluye dos tareas multitarea en formato ChatML JSONL (Unsloth/TRL):
- extract_invoice (~65%, con ~20% de casos negativos / missing_fields)
- mask_pii (~35%, sustituyendo PII sintética por placeholders canónicos)
"""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path
from typing import Any, Literal

from peseta_core.privacy import assert_no_pii, assert_shield_clean
from peseta_core.privacy.validators import DNI_LETTERS

Vertical = Literal["luz", "gas", "telco", "seguros"]
SplitName = Literal["train", "val", "test_unseen_layouts"]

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
)
_LUZ_COMPANIES = (
    "ElectroEjemplo Ibérica S.A.",
    "Energía del Norte Demo S.L.",
    "Soluciones Voltio Ficticias",
    "Luz Clara Sintética S.A.",
)
_GAS_COMPANIES = (
    "Gas Ejemplo Peninsular S.A.",
    "Térmica del Valle Demo S.L.",
    "Energía Calórica Sintética",
)
_TELCO_COMPANIES = (
    "FibraNorte Demo",
    "TeleCom Ejemplo",
    "RedSur Sintética",
    "ConectaPlus Test",
)
_INS_COMPANIES = (
    "Seguros Horizonte Demo",
    "Aseguradora Roble Test",
    "Mutua Ejemplo Ibérica",
    "Protección Sur Sintética",
)
_CIF_CONTROL = "JABCDEFGHI"

_TRAIN_TEMPLATES = (0, 1, 2, 3)
_VAL_TEMPLATES = (4,)
_TEST_TEMPLATES = (5, 6)

_EXTRACT_SYSTEM_PROMPT = (
    "Eres un extractor estructurado de facturas españolas sin PII. "
    "Devuelve únicamente JSON válido con los campos solicitados y 'missing_fields'. "
    "Si un campo falta o está corrupto, pon null y añádelo a 'missing_fields'. "
    "Nunca inventes cifras ni incluyas datos personales."
)
_MASK_SYSTEM_PROMPT = (
    "Eres un escudo de privacidad para facturas españolas. "
    "Sustituye todos los datos personales por placeholders exactos "
    "([CUPS], [DNI], [CIF], [IBAN], [TARJETA], [TITULAR], [DIRECCION], "
    "[TELEFONO], [EMAIL], [CONTRATO]) manteniendo intactos el resto del texto "
    "y las cifras de facturación."
)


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


def _gen_cups(rng: random.Random) -> str:
    dist = rng.choice(("0021", "0022", "0031"))
    body12 = f"{rng.randint(1, 999999999999):012d}"
    digits16 = f"{dist}{body12}"
    rem = int(digits16) % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    suffix = rng.choice(("", "0F", "1P"))
    return f"ES{digits16}{ctrl}{suffix}"


def _gen_iban(rng: random.Random) -> str:
    bank = f"{rng.choice((2100, 182, 49, 1465, 2080)):04d}"
    rest = f"{rng.randint(0, 9999999999999999):016d}"
    bban = f"{bank}{rest}"
    numeric = int(f"{bban}142800")
    check = 98 - (numeric % 97)
    raw = f"ES{check:02d}{bban}"
    return " ".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _gen_luhn_card(rng: random.Random) -> str:
    prefix = rng.choice(("411111", "550000", "400000"))
    body = prefix + "".join(str(rng.randint(0, 9)) for _ in range(9))
    digits = [int(ch) for ch in body]
    # Calcula el dígito de control Luhn para completar 16 dígitos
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
    return f"{full[0:4]} {full[4:8]} {full[8:12]} {full[12:16]}"


def _gen_pii_bundle(rng: random.Random, idx: int) -> dict[str, str]:
    first = rng.choice(_FIRST_NAMES)
    last1 = rng.choice(_SURNAMES)
    last2 = rng.choice(_SURNAMES)
    street_kind, street_name = rng.choice(_STREETS)
    street_num = rng.randint(1, 120)
    floor = rng.randint(1, 7)
    door = rng.choice(("A", "B", "Izq", "Dcha"))
    cp, city = rng.choice(_CITIES)
    phone_prefix = rng.choice(("600", "611", "910", "930"))
    phone = f"{phone_prefix} {rng.randint(100, 999)} {rng.randint(100, 999)}"
    doc_id = _gen_dni(rng) if rng.random() < 0.7 else _gen_nie(rng)
    return {
        "titular": f"{first} {last1} {last2}",
        "doc_id": doc_id,
        "cif": _gen_cif(rng),
        "cups": _gen_cups(rng),
        "iban": _gen_iban(rng),
        "tarjeta": _gen_luhn_card(rng),
        "direccion": f"{street_kind} {street_name} {street_num}, Piso {floor}º {door}, {cp} {city}",
        "cp": cp,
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
        if rng.random() < 0.2:
            noisy = noisy.replace("kWh", "k W h")
        if rng.random() < 0.2:
            noisy = re.sub(r"\bP1\b", "P 1", noisy)
            noisy = re.sub(r"\bP2\b", "P 2", noisy)
            noisy = re.sub(r"\bP3\b", "P 3", noisy)
        if rng.random() < 0.15:
            noisy = noisy.replace(": ", ":  ")
        if strong and rng.random() < 0.15:
            noisy = noisy.replace("Potencia", "P0tencia").replace("Consumo", "C0nsumo")
        out_lines.append(noisy)
    return "\n".join(out_lines)


def _replace_all_pii_for_target(raw_text: str, pii: dict[str, str]) -> str:
    """Construye el texto objetivo de `mask_pii` reemplazando exactamente PII sintética."""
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
    for secret, token in replacements:
        if secret:
            masked = masked.replace(secret, token)
    return masked


def _build_luz_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_LUZ_COMPANIES)
    mode = rng.choice(("PVPC", "LIBRE_FIJA", "LIBRE_3T"))
    days = rng.choice((28, 30, 31, 60))
    p1_kw = rng.choice((3.3, 3.45, 4.4, 4.6, 5.75))
    p2_kw = rng.choice((3.3, 4.6, 5.75, 6.9))
    kwh_p1 = round(rng.uniform(25.0, 220.0), 1)
    kwh_p2 = round(rng.uniform(30.0, 240.0), 1)
    kwh_p3 = round(rng.uniform(50.0, 380.0), 1)
    bono = rng.random() < 0.2
    exced = round(rng.uniform(10.0, 180.0), 1) if rng.random() < 0.25 else 0.0
    total = round(
        days * (p1_kw * 0.08 + p2_kw * 0.02)
        + kwh_p1 * 0.20
        + kwh_p2 * 0.14
        + kwh_p3 * 0.09
        - (12.0 if bono else 0.0)
        - exced * 0.06,
        2,
    )
    total = max(14.50, total)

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
        drop_candidates = rng.sample(("kwh_p2", "kwh_p3", "potencia_p2_kw", "dias_facturados"), k=1)
        if rng.random() < 0.4:
            drop_candidates.append("importe_total_eur")
        for f in drop_candidates:
            target[f] = None
            missing.append(f)
        target["missing_fields"] = sorted(missing)

    bono_line = (
        "Descuento de bono social consumidor vulnerable aplicado: -12,00 €"
        if bono
        else "Financiación del bono social: 0,48 € (sin descuento titular)"
    )
    exced_line = f"Excedentes solares vertidos: {_fmt_eu(exced, 1)} kWh" if exced > 0 else ""

    lines = [
        f"=== {company} ({mode}) · Layout L{template_idx} ===",
        f"Titular: {pii['titular']} | DNI: {pii['doc_id']}",
        f"Domicilio de suministro: {pii['direccion']}",
        f"CUPS: {pii['cups']} | Nº de contrato: {pii['contrato']}",
        f"IBAN: {pii['iban']} | Mandato SEPA: {pii['mandato']}",
        f"Teléfono: {pii['telefono']} | Email: {pii['email']}",
    ]
    if template_idx % 3 == 0:
        lines.append(f"Tarifa acceso: 2.0TD | Modalidad: {mode}")
        if "dias_facturados" not in missing:
            lines.append(f"Días facturados: {days} días")
        if "potencia_p2_kw" not in missing:
            lines.append(f"Potencia contratada P1: {_fmt_eu(p1_kw)} kW | P2: {_fmt_eu(p2_kw)} kW")
        else:
            lines.append(f"Potencia contratada P1: {_fmt_eu(p1_kw)} kW | P2: [ILEGIBLE]")
        lines.append(f"Consumo P1: {_fmt_eu(kwh_p1, 1)} kWh")
        if "kwh_p2" not in missing:
            lines.append(f"Consumo P2: {_fmt_eu(kwh_p2, 1)} kWh")
        if "kwh_p3" not in missing:
            lines.append(f"Consumo P3: {_fmt_eu(kwh_p3, 1)} kWh")
    elif template_idx % 3 == 1:
        lines.append(f"RESUMEN SUMINISTRO ELÉCTRICO 2.0TD ({mode})")
        if "dias_facturados" not in missing:
            lines.append(f"Periodo de facturación: {days} días")
        lines.append(f"P1 (punta): {_fmt_eu(p1_kw)} kW / Energía P1: {_fmt_eu(kwh_p1, 1)} kWh")
        if "potencia_p2_kw" not in missing and "kwh_p2" not in missing:
            lines.append(
                f"P2 (valle/llano): {_fmt_eu(p2_kw)} kW / Energía P2: {_fmt_eu(kwh_p2, 1)} kWh"
            )
        if "kwh_p3" not in missing:
            lines.append(f"Energía activa P3: {_fmt_eu(kwh_p3, 1)} kWh")
    else:
        lines.append(f"Factura Electricidad · Peaje 2.0TD · Tarjeta: {pii['tarjeta']}")
        if "dias_facturados" not in missing:
            lines.append(f"Duración del periodo: {days} días")
        p2_txt = f"{_fmt_eu(p2_kw)} kW" if "potencia_p2_kw" not in missing else "ilegible"
        lines.append(f"Potencia P1={_fmt_eu(p1_kw)} kW; Potencia P2={p2_txt}")
        kwh_parts = [f"P1={_fmt_eu(kwh_p1, 1)} kWh"]
        if "kwh_p2" not in missing:
            kwh_parts.append(f"P2={_fmt_eu(kwh_p2, 1)} kWh")
        if "kwh_p3" not in missing:
            kwh_parts.append(f"P3={_fmt_eu(kwh_p3, 1)} kWh")
        lines.append("Energía activa: " + " · ".join(kwh_parts))

    lines.append(bono_line)
    if exced_line:
        lines.append(exced_line)
    if "importe_total_eur" not in missing:
        lines.append(f"Importe total a pagar: {_fmt_eu(total)} €")
    else:
        lines.append("Importe total a pagar: [BORROSO]")

    return _apply_ocr_noise("\n".join(lines), rng, strong=template_idx >= 5), target


def _build_gas_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_GAS_COMPANIES)
    peaje = rng.choice(("RL.1", "RL.2", "RL.3"))
    es_tur = rng.random() < 0.65
    days = rng.choice((30, 58, 60, 62))
    m3 = round(rng.uniform(12.0, 260.0), 1)
    pcs = round(rng.uniform(10.85, 11.95), 2)
    kwh = round(m3 * pcs, 1)
    total = round(days * 0.22 + kwh * (0.062 if es_tur else 0.089), 2)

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
        drop = rng.choice(("consumo_kwh", "importe_total_eur", "dias_facturados"))
        target[drop] = None
        missing.append(drop)
        target["missing_fields"] = missing

    tarifa_txt = f"Tarifa TUR {peaje}" if es_tur else f"Tarifa libre gas natural {peaje}"
    lines = [
        f"*** {company} · Plantilla G{template_idx} ***",
        f"Cliente: {pii['titular']} | NIE/DNI: {pii['doc_id']}",
        f"Punto de suministro: {pii['direccion']}",
        f"CUPS: {pii['cups']} | Póliza/Contrato: {pii['contrato']}",
        f"Domiciliación IBAN: {pii['iban']} | Tel: {pii['telefono']}",
        f"Email: {pii['email']}",
        f"Gas natural · {tarifa_txt}",
    ]
    if "dias_facturados" not in missing:
        lines.append(f"Periodo: {days} días")
    lines.append(f"Lectura contador: {_fmt_eu(m3, 1)} m3")
    lines.append(f"Factor de conversión PCS: {_fmt_eu(pcs, 2)}")
    if "consumo_kwh" not in missing:
        lines.append(f"Consumo facturado: {_fmt_eu(kwh, 1)} kWh")
    if "importe_total_eur" not in missing:
        lines.append(f"Total factura: {_fmt_eu(total)} €")
    else:
        lines.append("Total factura: --- €")
    return _apply_ocr_noise("\n".join(lines), rng, strong=template_idx >= 5), target


def _build_telco_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_TELCO_COMPANIES)
    fibra = rng.choice((300, 600, 1000))
    lineas = rng.choice((1, 2, 3))
    gb = rng.choice((30, 50, 100, 150))
    tv = rng.random() < 0.4
    perm = rng.choice((0, 3, 12))
    pen = round(perm * 15.0, 2) if perm > 0 else 0.0
    promo_meses = rng.choice((0, 3, 6))
    cuota = round(24.0 + (fibra / 1000.0) * 10.0 + lineas * 7.5 + (8.0 if tv else 0.0), 2)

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
        drop = rng.choice(("cuota_mensual_eur", "fibra_mbps", "lineas_moviles"))
        target[drop] = None
        missing.append(drop)
        target["missing_fields"] = missing

    lines = [
        f"FACTURA {company} · Layout T{template_idx}",
        f"Titular del servicio: {pii['titular']} | CIF/DNI: {pii['doc_id']}",
        f"Dirección postal: {pii['direccion']}",
        f"Nº cliente: {pii['contrato']} | Teléfono contacto: {pii['telefono']}",
        f"Email: {pii['email']} | IBAN: {pii['iban']}",
    ]
    if "fibra_mbps" not in missing:
        lines.append(f"Paquete Fibra óptica {fibra} Mbps simétricos")
    if "lineas_moviles" not in missing:
        lines.append(f"{lineas} líneas móviles con {gb} GB")
    if tv:
        lines.append("Incluye TV / streaming básico")
    lines.append(f"Permanencia: {perm} meses | Penalización: {_fmt_eu(pen)} €")
    if promo_meses > 0:
        lines.append(f"Descuento promocional temporal durante {promo_meses} meses")
    if "cuota_mensual_eur" not in missing:
        lines.append(f"Cuota mensual total: {_fmt_eu(cuota)} €")
    else:
        lines.append("Cuota mensual total: [PENDIENTE]")
    return _apply_ocr_noise("\n".join(lines), rng, strong=template_idx >= 5), target


def _build_seguros_sample(
    rng: random.Random,
    template_idx: int,
    pii: dict[str, str],
    negative: bool,
) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_INS_COMPANIES)
    ramo = rng.choice(("auto", "hogar"))
    if ramo == "auto":
        modalidad = rng.choice(
            ("terceros", "terceros_ampliado", "todo_riesgo", "todo_riesgo_franquicia")
        )
        franq = (
            rng.choice((150.0, 200.0, 300.0, 450.0))
            if modalidad == "todo_riesgo_franquicia"
            else 0.0
        )
        prima = round(rng.uniform(240.0, 980.0), 2)
    else:
        modalidad = "hogar"
        franq = 0.0
        prima = round(rng.uniform(140.0, 520.0), 2)
    month = rng.randint(1, 12)
    day = rng.randint(1, 28)
    renov = f"2027-{month:02d}-{day:02d}"

    target: dict[str, Any] = {
        "ramo": ramo,
        "aseguradora": company,
        "modalidad": modalidad,
        "prima_anual_eur": prima,
        "franquicia_eur": franq if franq > 0 else 0.0,
        "fecha_renovacion": renov,
        "missing_fields": [],
    }
    missing: list[str] = []
    if negative:
        drop = rng.choice(("prima_anual_eur", "fecha_renovacion"))
        if modalidad == "todo_riesgo_franquicia":
            drop = "franquicia_eur"
        target[drop] = None
        missing.append(drop)
        target["missing_fields"] = missing

    mod_label = {
        "terceros": "Terceros básico",
        "terceros_ampliado": "Terceros ampliado",
        "todo_riesgo": "Todo riesgo sin franquicia",
        "todo_riesgo_franquicia": "Todo riesgo con franquicia",
        "hogar": "Seguro de Hogar multirriesgo",
    }[modalidad]

    lines = [
        f"RECIBO PÓLIZA · {company} · Plantilla S{template_idx}",
        f"Tomador del seguro: {pii['titular']} | NIF: {pii['doc_id']}",
        f"Inmueble asegurado: {pii['direccion']}",
        f"Nº de póliza: {pii['contrato']} | Mandato SEPA: {pii['mandato']}",
        f"IBAN: {pii['iban']} | Teléfono: {pii['telefono']} | Email: {pii['email']}",
        f"Ramo: {ramo} | Modalidad: {mod_label}",
    ]
    if franq > 0 and "franquicia_eur" not in missing:
        lines.append(f"Franquicia: {_fmt_eu(franq)} €")
    if "fecha_renovacion" not in missing:
        lines.append(f"Fecha de renovación: {renov}")
    if "prima_anual_eur" not in missing:
        lines.append(f"Prima anual total: {_fmt_eu(prima)} €")
    else:
        lines.append("Prima anual total: [NO VISIBLE]")
    return _apply_ocr_noise("\n".join(lines), rng, strong=template_idx >= 5), target


def _generate_one_record(
    rng: random.Random,
    *,
    sample_id: int,
    vertical: Vertical,
    split: SplitName,
    template_idx: int,
    task: Literal["extract_invoice", "mask_pii"],
) -> dict[str, Any]:
    pii = _gen_pii_bundle(rng, sample_id)
    negative = task == "extract_invoice" and (rng.random() < 0.22)

    if vertical == "luz":
        raw_text, target_obj = _build_luz_sample(rng, template_idx, pii, negative)
    elif vertical == "gas":
        raw_text, target_obj = _build_gas_sample(rng, template_idx, pii, negative)
    elif vertical == "telco":
        raw_text, target_obj = _build_telco_sample(rng, template_idx, pii, negative)
    else:
        raw_text, target_obj = _build_seguros_sample(rng, template_idx, pii, negative)

    layout_id = f"{vertical}_t{template_idx}"

    if task == "extract_invoice":
        assistant_content = json.dumps(target_obj, ensure_ascii=False, sort_keys=True)
        # Validación estricta: JSON válido + 0 PII en salida objetivo
        json.loads(assistant_content)
        assert_no_pii(assistant_content, context=f"dataset target {sample_id}")
        assert_shield_clean(assistant_content, context=f"dataset target shield {sample_id}")
        system_prompt = _EXTRACT_SYSTEM_PROMPT
        user_prompt = (
            f"Vertical: {vertical}\n"
            "Extrae el JSON estructurado (sin PII) de esta factura:\n\n"
            f"{raw_text}"
        )
    else:
        assistant_content = _replace_all_pii_for_target(raw_text, pii)
        assert_no_pii(assistant_content, context=f"dataset mask target {sample_id}")
        assert_shield_clean(assistant_content, context=f"dataset mask shield {sample_id}")
        system_prompt = _MASK_SYSTEM_PROMPT
        user_prompt = f"Enmascara toda la PII del siguiente fragmento:\n\n{raw_text}"

    return {
        "id": f"{split}_{sample_id:06d}",
        "split": split,
        "vertical": vertical,
        "task": task,
        "layout_id": layout_id,
        "is_negative": negative,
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
        # Ruido ligero de cámara sobre muestra dispersa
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
    samples: int = 3000,
    seed: int = 42,
    out_dir: Path,
    with_images: bool = False,
    image_samples: int = 100,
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
        ("train", n_train, _TRAIN_TEMPLATES),
        ("val", n_val, _VAL_TEMPLATES),
        ("test_unseen_layouts", n_test, _TEST_TEMPLATES),
    ]

    all_records: list[dict[str, Any]] = []
    layouts_by_split: dict[str, set[str]] = {}
    counts_by_vertical: dict[str, int] = dict.fromkeys(verticals, 0)
    counts_by_task: dict[str, int] = {"extract_invoice": 0, "mask_pii": 0}
    sample_id = 0

    for split_name, count, templates in splits_plan:
        split_records: list[dict[str, Any]] = []
        split_layouts: set[str] = set()
        for i in range(count):
            sample_id += 1
            vertical = verticals[i % len(verticals)]
            template_idx = templates[(i // len(verticals)) % len(templates)]
            task: Literal["extract_invoice", "mask_pii"] = (
                "extract_invoice" if rng.random() < 0.65 else "mask_pii"
            )
            rec = _generate_one_record(
                rng,
                sample_id=sample_id,
                vertical=vertical,
                split=split_name,
                template_idx=template_idx,
                task=task,
            )
            split_records.append(rec)
            all_records.append(rec)
            split_layouts.add(rec["layout_id"])
            counts_by_vertical[vertical] += 1
            counts_by_task[task] += 1

        layouts_by_split[split_name] = split_layouts
        target_path = out_dir / f"{split_name}.jsonl"
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in split_records) + "\n"
        target_path.write_text(payload, encoding="utf-8")

    # Comprueba estrictamente cero solapamiento de plantillas entre splits
    if not layouts_by_split["train"].isdisjoint(layouts_by_split["test_unseen_layouts"]):
        raise RuntimeError("Fuga de plantillas entre train y test_unseen_layouts.")
    if not layouts_by_split["train"].isdisjoint(layouts_by_split["val"]):
        raise RuntimeError("Fuga de plantillas entre train y val.")
    if not layouts_by_split["val"].isdisjoint(layouts_by_split["test_unseen_layouts"]):
        raise RuntimeError("Fuga de plantillas entre val y test_unseen_layouts.")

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
        "splits": {
            "train": n_train,
            "val": n_val,
            "test_unseen_layouts": n_test,
        },
        "counts_by_vertical": counts_by_vertical,
        "counts_by_task": counts_by_task,
        "layouts_disjoint": True,
        "pii_leaks": 0,
        "images_manifest": images_manifest,
        "out_dir": str(out_dir),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Genera dataset sintético español (0 PII real) en formato ChatML JSONL."
    )
    parser.add_argument("--samples", type=int, default=3000, help="Total de muestras (def. 3000).")
    parser.add_argument("--seed", type=int, default=42, help="Semilla determinista.")
    parser.add_argument("--out", type=Path, default=Path("ml/data"), help="Directorio de salida.")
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
    summary = generate_dataset(
        samples=args.samples,
        seed=args.seed,
        out_dir=args.out,
        with_images=args.with_images,
        image_samples=args.image_samples,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
