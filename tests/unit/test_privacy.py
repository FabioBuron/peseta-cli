"""Tests unitarios del redactor PII base y sus validadores con checksum."""

import pytest

from peseta_core.privacy import (
    DNI_LETTERS,
    PiiLeakError,
    assert_no_pii,
    contains_pii,
    is_valid_cif,
    is_valid_cups,
    is_valid_dni_nie,
    is_valid_spanish_iban,
    is_valid_spanish_plate,
    redact_pii,
)

pytestmark = pytest.mark.unit


def _make_valid_cups(digits16: str, suffix: str = "") -> str:
    rem = int(digits16) % 529
    ctrl = f"{DNI_LETTERS[rem // 23]}{DNI_LETTERS[rem % 23]}"
    return f"ES{digits16}{ctrl}{suffix}"


def _make_valid_iban(bban20: str) -> str:
    rearranged_prefix = f"{bban20}142800"  # E=14, S=28, check=00
    check = 98 - (int(rearranged_prefix) % 97)
    return f"ES{check:02d}{bban20}"


def test_dni_nie_validators_true_and_false_positives() -> None:
    """Valida DNI/NIE reales y rechaza letras de control incorrectas."""
    valid_dni = f"12345678{DNI_LETTERS[12345678 % 23]}"
    valid_nie = f"X1234567{DNI_LETTERS[1234567 % 23]}"
    invalid_dni = f"12345678{DNI_LETTERS[(12345678 + 1) % 23]}"
    invalid_nie = f"Y1234567{DNI_LETTERS[1234567 % 23]}"  # Y=1 -> 11234567, no 01234567

    assert is_valid_dni_nie(valid_dni)
    assert is_valid_dni_nie(f"12345678-{valid_dni[-1].lower()}")
    assert is_valid_dni_nie(valid_nie)
    assert not is_valid_dni_nie(invalid_dni)
    assert not is_valid_dni_nie(invalid_nie)
    assert not is_valid_dni_nie("1234567Z")


def test_cif_validators_true_and_false_positives() -> None:
    """Valida CIF según dígito, letra o dual y rechaza controles erróneos."""
    # A28015865 -> A exige dígito (5)
    assert is_valid_cif("A28015865")
    assert not is_valid_cif("A2801586E")  # A no admite letra
    assert not is_valid_cif("A28015866")

    # Q2826000H -> Q exige letra
    assert is_valid_cif("Q2826000H")
    assert not is_valid_cif("Q28260008")

    # B85905495 -> B exige dígito
    assert is_valid_cif("B-85905495")
    assert not is_valid_cif("B85905494")


def test_iban_validator_true_and_false_positives() -> None:
    """Valida IBAN español mod-97 y rechaza dígitos de control alterados."""
    valid_iban = _make_valid_iban("21000418450200051332")
    wrong_check = f"ES{(int(valid_iban[2:4]) + 1) % 97:02d}{valid_iban[4:]}"

    assert is_valid_spanish_iban(valid_iban)
    assert is_valid_spanish_iban(
        " ".join(valid_iban[i : i + 4] for i in range(0, len(valid_iban), 4))
    )
    assert not is_valid_spanish_iban(wrong_check)
    assert not is_valid_spanish_iban("FR7630006000011234567890189")


def test_cups_validator_true_and_false_positives() -> None:
    """Valida CUPS español de 20 y 22 caracteres y rechaza checksum inválido."""
    cups_20 = _make_valid_cups("0021000000000001")
    cups_22 = _make_valid_cups("0031405060708090", "0F")
    bad_cups = f"{cups_20[:-2]}AA"

    assert is_valid_cups(cups_20)
    assert is_valid_cups(cups_22)
    assert not is_valid_cups(bad_cups)
    assert not is_valid_cups("ES12345")


def test_spanish_plate_validator() -> None:
    """Valida matrículas modernas/provinciales y rechaza vocales o prefijos inválidos."""
    assert is_valid_spanish_plate("1234 BCD")
    assert is_valid_spanish_plate("M-1234-AB")
    assert not is_valid_spanish_plate("1234 AEI")  # vocales prohibidas
    assert not is_valid_spanish_plate("1234 BBQ")  # Q prohibida
    assert not is_valid_spanish_plate("ZZ-1234-AB")  # provincia inexistente


def test_redact_pii_replaces_all_types_without_overlap_and_rejects_bad_checksums() -> None:
    """Redacta entidades válidas sin solapar IBAN/CUPS con teléfonos ni tocar falsos positivos."""
    valid_dni = f"12345678{DNI_LETTERS[12345678 % 23]}"
    fake_dni = f"12345678{DNI_LETTERS[(12345678 + 3) % 23]}"
    valid_iban = _make_valid_iban("00491500051234567892")
    spaced_iban = " ".join(valid_iban[i : i + 4] for i in range(0, len(valid_iban), 4))
    valid_cups = _make_valid_cups("0021000000123456", "1P")
    fake_cups = "ES0021000000123456AA"

    text = (
        f"Titular DNI {valid_dni} (repetido {valid_dni}) y falso {fake_dni}. "
        f"CIF A28015865, IBAN {spaced_iban}, CUPS {valid_cups} y falso {fake_cups}. "
        "Coche 4567 KLM o M-1234-AB, tel +34 612 345 678 y correo usuario@ejemplo.es. "
        "Importe factura 123,45 EUR."
    )

    result = redact_pii(text)
    assert result.has_pii
    assert "[DNI_NIE_1]" in result.redacted_text
    assert result.redacted_text.count("[DNI_NIE_1]") == 2
    assert "[CIF_1]" in result.redacted_text
    assert "[IBAN_1]" in result.redacted_text
    assert "[CUPS_1]" in result.redacted_text
    assert "[MATRICULA_1]" in result.redacted_text
    assert "[MATRICULA_2]" in result.redacted_text
    assert "[TELEFONO_1]" in result.redacted_text
    assert "[EMAIL_1]" in result.redacted_text

    # Falsos positivos y cuantías económicas intactas
    assert fake_dni in result.redacted_text
    assert fake_cups in result.redacted_text
    assert "123,45 EUR" in result.redacted_text
    # No debe quedar ninguna entidad válida sin redactar
    assert not contains_pii(result.redacted_text)


def test_assert_no_pii_fail_closed_gate() -> None:
    """assert_no_pii bloquea texto con PII y no expone el dato bruto en el mensaje."""
    valid_iban = _make_valid_iban("21000418450200051332")
    with pytest.raises(PiiLeakError) as exc_info:
        assert_no_pii(f"Cuenta: {valid_iban}", context="llm prompt")

    assert "IBAN" in str(exc_info.value)
    assert valid_iban not in str(exc_info.value)
    assert assert_no_pii("Resumen limpio sin datos personales: 45,20 EUR")
