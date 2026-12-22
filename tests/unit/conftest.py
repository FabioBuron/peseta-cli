"""Fixtures compartidas para mantener la suite unitaria 100% determinista sin red CNMC."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_live_cnmc_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Desactiva descargas en vivo de CNMC salvo en tests que inyecten cliente o lo activen."""
    monkeypatch.setenv("PESETA_CNMC_LIVE", "off")
