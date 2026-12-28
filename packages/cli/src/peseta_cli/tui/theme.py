"""Sistema de diseño y paletas de marca peseta (oscuro/claro) para Textual."""

from __future__ import annotations

from dataclasses import dataclass

from textual.theme import Theme

DARK_THEME_NAME = "peseta-dark"
LIGHT_THEME_NAME = "peseta-light"


@dataclass(frozen=True)
class BrandPalette:
    """Colores semánticos resueltos para renderizar Rich markup, KPIs y gráficas."""

    name: str
    dark: bool
    background: str
    surface: str
    elevated: str
    border_subtle: str
    border_focus: str
    border_brand: str
    text: str
    text_muted: str
    brand_gold: str
    savings: str
    info: str
    warning: str
    error: str
    bar_track: str
    pill_demo_bg: str
    pill_live_bg: str
    pill_cache_bg: str
    pill_degraded_bg: str


DARK_PALETTE = BrandPalette(
    name=DARK_THEME_NAME,
    dark=True,
    background="#0f141e",
    surface="#171f2e",
    elevated="#1e293b",
    border_subtle="#2a364d",
    border_focus="#38bdf8",
    border_brand="#e5a93c",
    text="#f1f5f9",
    text_muted="#94a3b8",
    brand_gold="#e5a93c",
    savings="#34d399",
    info="#38bdf8",
    warning="#fbbf24",
    error="#f87171",
    bar_track="#253147",
    pill_demo_bg="#2b2618",
    pill_live_bg="#123029",
    pill_cache_bg="#172c40",
    pill_degraded_bg="#362814",
)

LIGHT_PALETTE = BrandPalette(
    name=LIGHT_THEME_NAME,
    dark=False,
    background="#f8fafc",
    surface="#ffffff",
    elevated="#f1f5f9",
    border_subtle="#cbd5e1",
    border_focus="#0284c7",
    border_brand="#b45309",
    text="#0f172a",
    text_muted="#475569",
    brand_gold="#b45309",
    savings="#059669",
    info="#0284c7",
    warning="#d97706",
    error="#dc2626",
    bar_track="#e2e8f0",
    pill_demo_bg="#fef3c7",
    pill_live_bg="#d1fae5",
    pill_cache_bg="#e0f2fe",
    pill_degraded_bg="#ffedd5",
)

PESETA_DARK_THEME = Theme(
    name=DARK_THEME_NAME,
    primary="#e5a93c",
    secondary="#38bdf8",
    warning="#fbbf24",
    error="#f87171",
    success="#34d399",
    accent="#38bdf8",
    foreground="#f1f5f9",
    background="#0f141e",
    surface="#171f2e",
    panel="#1e293b",
    dark=True,
    variables={
        "border-subtle": "#2a364d",
        "border-focus": "#38bdf8",
        "border-brand": "#e5a93c",
        "text-muted-custom": "#94a3b8",
        "brand-gold": "#e5a93c",
        "surface-card": "#171f2e",
        "surface-elevated": "#1e293b",
        "block-cursor-background": "#1e293b",
        "block-cursor-foreground": "#f1f5f9",
        "footer-background": "#171f2e",
        "footer-key-foreground": "#e5a93c",
        "footer-description-foreground": "#94a3b8",
    },
)

PESETA_LIGHT_THEME = Theme(
    name=LIGHT_THEME_NAME,
    primary="#b45309",
    secondary="#0284c7",
    warning="#d97706",
    error="#dc2626",
    success="#059669",
    accent="#0284c7",
    foreground="#0f172a",
    background="#f8fafc",
    surface="#ffffff",
    panel="#f1f5f9",
    dark=False,
    variables={
        "border-subtle": "#cbd5e1",
        "border-focus": "#0284c7",
        "border-brand": "#b45309",
        "text-muted-custom": "#475569",
        "brand-gold": "#b45309",
        "surface-card": "#ffffff",
        "surface-elevated": "#f1f5f9",
        "block-cursor-background": "#e2e8f0",
        "block-cursor-foreground": "#0f172a",
        "footer-background": "#f1f5f9",
        "footer-key-foreground": "#b45309",
        "footer-description-foreground": "#475569",
    },
)


def is_dark_theme(theme_name: str) -> bool:
    """Devuelve True si el nombre de tema corresponde al modo oscuro de marca."""
    return theme_name != LIGHT_THEME_NAME


def palette_for_theme(theme_name: str) -> BrandPalette:
    """Resuelve la paleta de colores semánticos para el tema activo."""
    return DARK_PALETTE if is_dark_theme(theme_name) else LIGHT_PALETTE
