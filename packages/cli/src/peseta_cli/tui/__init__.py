"""Interfaz de terminal interactiva (Textual) para peseta."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from peseta_cli.tui.app import PesetaApp

__all__ = ["PesetaApp"]


def __getattr__(name: str) -> Any:
    if name == "PesetaApp":
        return importlib.import_module("peseta_cli.tui.app").PesetaApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted([*globals().keys(), *__all__])
