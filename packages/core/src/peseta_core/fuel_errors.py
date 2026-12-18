"""Excepciones compartidas de dominio para carburantes y URLs de mapas."""


class FuelError(ValueError):
    """Error base del dominio de carburantes y optimización de rutas."""


class MapUrlParseError(FuelError):
    """Error tipado y accionable al interpretar una URL de Google Maps o Apple Maps."""
