"""Excepciones tipadas para el dominio eléctrico 2.0TD."""


class ElectricityError(ValueError):
    """Error base en el procesamiento de datos o simulaciones eléctricas."""


class QrParseError(ElectricityError):
    """Error al parsear o validar un código QR oficial de factura CNMC."""


class UnsupportedTariffError(QrParseError):
    """Error lanzado cuando la factura no corresponde a tarifa 2.0TD soportada."""
