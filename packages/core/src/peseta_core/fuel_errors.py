"""Excepciones compartidas de dominio para carburantes y URLs de mapas."""

from typing import Any


class FuelError(ValueError):
    """Error base del dominio de carburantes y optimización de rutas."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details


class MapUrlParseError(FuelError):
    """Error tipado y accionable al interpretar una URL de Google Maps o Apple Maps."""
