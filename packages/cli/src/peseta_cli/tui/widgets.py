"""Widgets reutilizables de marca peseta (cabecera, KPIs, gráficas y avisos)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from textual.events import Resize
from textual.widgets import Static

from peseta_cli.tui.theme import DARK_PALETTE, BrandPalette, palette_for_theme

RoleName = Literal["winner", "brand", "savings", "info", "warning", "error", "default"]
SourceBadge = Literal["LIVE", "DEMO", "CACHE", "DEGRADADO", "LOCAL", ""]

_FRACTION_BLOCKS = ("", "▏", "▎", "▍", "▌", "▋", "▊", "▉")
_SPARK_BLOCKS = ("▁", "▂", "▃", "▄", "▅", "▆", "▇", "█")


def _escape(text: str) -> str:
    return text.replace("[", r"\[")


def _fit_no_ellipsis(text: str, max_len: int) -> str:
    """Recorta sin añadir '…' ni romper etiquetas en terminales estrechos."""
    if max_len <= 0:
        return ""
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[:max_len].rstrip()


def _role_color(role: RoleName, palette: BrandPalette) -> str:
    if role == "brand":
        return palette.brand_gold
    if role in ("winner", "savings"):
        return palette.savings
    if role == "warning":
        return palette.warning
    if role == "error":
        return palette.error
    return palette.info


def _badge_markup(source: SourceBadge, palette: BrandPalette) -> str:
    if not source:
        return ""
    if source == "DEMO":
        return f"[bold {palette.brand_gold} on {palette.pill_demo_bg}] DEMO [/]"
    if source == "LIVE":
        return f"[bold {palette.savings} on {palette.pill_live_bg}] LIVE [/]"
    if source == "DEGRADADO":
        return f"[bold {palette.warning} on {palette.pill_degraded_bg}] DEGRADADO [/]"
    if source == "CACHE":
        return f"[bold {palette.info} on {palette.pill_cache_bg}] CACHE [/]"
    return f"[bold {palette.savings} on {palette.pill_live_bg}] LOCAL [/]"


class BrandHeader(Static):
    """Cabecera compacta de marca: ₧ peseta + versión + privacidad local + tema."""

    def __init__(
        self,
        *,
        version: str,
        subtitle: str = "Local-First",
        theme_name: str = DARK_PALETTE.name,
        widget_id: str | None = "brand-header",
    ) -> None:
        super().__init__("", id=widget_id)
        self._version = version
        self._subtitle = subtitle
        self._theme_name = theme_name
        self._render_header()

    def set_state(
        self,
        *,
        subtitle: str | None = None,
        theme_name: str | None = None,
    ) -> None:
        """Actualiza subtítulo o tema y vuelve a dibujar la cabecera."""
        if subtitle is not None:
            self._subtitle = subtitle
        if theme_name is not None:
            self._theme_name = theme_name
        self._render_header()

    def refresh_theme(self, theme_name: str) -> None:
        """Reaplica colores semánticos al alternar entre oscuro y claro."""
        self._theme_name = theme_name
        self._render_header()

    def on_resize(self, _event: Resize) -> None:
        """Reajusta el texto disponible cuando cambia el ancho de terminal."""
        self._render_header()

    def _render_header(self) -> None:
        pal = palette_for_theme(self._theme_name)
        width = max(72, (self.size.width or 120) - 2)
        mode_lbl = "OSCURO" if pal.dark else "CLARO"
        left_raw = f"₧ peseta v{self._version}"
        right_raw = f"LOCAL · 0 PII | {mode_lbl}"
        sep_len = 3
        avail_sub = width - len(left_raw) - len(right_raw) - sep_len - 2
        if avail_sub >= 8 and self._subtitle:
            sub_fit = _fit_no_ellipsis(self._subtitle, avail_sub)
            sub_markup = f"  [{pal.text_muted}]{_escape(sub_fit)}[/{pal.text_muted}]"
            used = len(left_raw) + 2 + len(sub_fit) + len(right_raw)
        else:
            sub_markup = ""
            used = len(left_raw) + len(right_raw)
        gap = max(1, width - used)
        self.update(
            f"[bold {pal.brand_gold}]₧ peseta[/bold {pal.brand_gold}] "
            f"[{pal.text_muted}]v{self._version}[/{pal.text_muted}]"
            f"{sub_markup}"
            f"{' ' * gap}"
            f"[bold {pal.savings}]LOCAL · 0 PII[/bold {pal.savings}]"
            f" [{pal.text_muted}]| {mode_lbl}[/{pal.text_muted}]"
        )


class KpiCard(Static):
    """Tarjeta KPI con borde redondeado, etiqueta sutil, cifra semántica y badge."""

    def __init__(
        self,
        label: str = "",
        value: str = "—",
        subtitle: str = "",
        *,
        role: RoleName = "info",
        source: SourceBadge = "",
        theme_name: str = DARK_PALETTE.name,
        id: str | None = None,
        classes: str | None = "kpi-card",
    ) -> None:
        super().__init__("", id=id, classes=classes)
        self._label = label
        self._value = value
        self._subtitle = subtitle
        self._role: RoleName = role
        self._source: SourceBadge = source
        self._theme_name = theme_name
        self._render_card()

    def set_kpi(
        self,
        label: str,
        value: str,
        subtitle: str = "",
        *,
        role: RoleName = "info",
        source: SourceBadge = "",
        theme_name: str | None = None,
    ) -> None:
        """Actualiza los datos y el tono semántico de la tarjeta KPI."""
        self._label = label
        self._value = value
        self._subtitle = subtitle
        self._role = role
        self._source = source
        if theme_name is not None:
            self._theme_name = theme_name
        self._sync_role_classes()
        self._render_card()

    def refresh_theme(self, theme_name: str) -> None:
        """Refresca el markup cuando cambia el tema activo."""
        self._theme_name = theme_name
        self._render_card()

    def on_resize(self, _event: Resize) -> None:
        """Recalcula el ancho interior en 80, 100 y 120 columnas."""
        self._render_card()

    def _sync_role_classes(self) -> None:
        for cls in ("-brand", "-savings", "-warning", "-error"):
            self.remove_class(cls)
        if self._role == "brand":
            self.add_class("-brand")
        elif self._role == "savings":
            self.add_class("-savings")
        elif self._role == "warning":
            self.add_class("-warning")
        elif self._role == "error":
            self.add_class("-error")

    def _render_card(self) -> None:
        if not self._label:
            return
        pal = palette_for_theme(self._theme_name)
        inner_w = max(12, (self.size.width or 28) - 4)
        color = _role_color(self._role, pal)
        show_source: SourceBadge = self._source if (self._source and inner_w >= 22) else ""
        badge_raw = f" {show_source} " if show_source else ""
        label_max = max(6, inner_w - len(badge_raw) - (1 if badge_raw else 0))
        lbl_fit = _fit_no_ellipsis(self._label, label_max)
        if badge_raw:
            gap = max(1, inner_w - len(lbl_fit) - len(badge_raw))
            top = (
                f"[{pal.text_muted}]{_escape(lbl_fit)}[/{pal.text_muted}]"
                f"{' ' * gap}{_badge_markup(show_source, pal)}"
            )
        else:
            top = f"[{pal.text_muted}]{_escape(lbl_fit)}[/{pal.text_muted}]"
        val_fit = _fit_no_ellipsis(self._value, inner_w)
        sub_fit = _fit_no_ellipsis(self._subtitle, inner_w)
        lines = [
            top,
            f"[bold {color}]{_escape(val_fit)}[/bold {color}]",
        ]
        if sub_fit:
            lines.append(f"[{pal.text_muted}]{_escape(sub_fit)}[/{pal.text_muted}]")
        self.update("\n".join(lines))


@dataclass(frozen=True)
class BarDatum:
    """Fila de una gráfica horizontal de comparación."""

    label: str
    value: Decimal
    value_label: str
    role: RoleName = "default"


class BarComparisonChart(Static):
    """Gráfica horizontal Unicode suave y responsiva sin desbordes ni '…'."""

    def __init__(
        self,
        title: str = "",
        items: Sequence[BarDatum] = (),
        *,
        theme_name: str = DARK_PALETTE.name,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", id=id, classes=classes)
        self._title = title
        self._items: list[BarDatum] = list(items)
        self._theme_name = theme_name
        self._render_chart()

    def set_data(
        self,
        title: str,
        items: Sequence[BarDatum],
        *,
        theme_name: str | None = None,
    ) -> None:
        """Actualiza título y barras de la gráfica."""
        self._title = title
        self._items = list(items)
        if theme_name is not None:
            self._theme_name = theme_name
        self._render_chart()

    def refresh_theme(self, theme_name: str) -> None:
        """Refresca colores al alternar tema oscuro/claro."""
        self._theme_name = theme_name
        self._render_chart()

    def on_resize(self, _event: Resize) -> None:
        """Recalcula el ancho de barras para 80, 100 y 120 columnas."""
        self._render_chart()

    def _build_bar(self, ratio: float, bar_width: int, color: str, track: str) -> str:
        clamped = max(0.0, min(1.0, ratio))
        scaled = clamped * bar_width
        full = int(scaled)
        rem = scaled - full
        frac_idx = round(rem * 8)
        if frac_idx == 8:
            full += 1
            frac_char = ""
        else:
            frac_char = _FRACTION_BLOCKS[frac_idx]
        if full >= bar_width:
            filled = "█" * bar_width
            empty = ""
        else:
            filled = ("█" * full) + frac_char
            empty = "·" * max(0, bar_width - full - len(frac_char))
        return f"[{color}]{filled}[/{color}][{track}]{empty}[/{track}]"

    def _render_chart(self) -> None:
        pal = palette_for_theme(self._theme_name)
        inner_w = max(32, (self.size.width or 72) - 4)
        lines: list[str] = []
        if self._title:
            title_fit = _fit_no_ellipsis(self._title, inner_w)
            lines.append(f"[bold {pal.brand_gold}]{_escape(title_fit)}[/bold {pal.brand_gold}]")
        if not self._items:
            lines.append(f"[{pal.text_muted}]Sin datos para graficar.[/{pal.text_muted}]")
            self.update("\n".join(lines))
            return

        max_val = max((max(Decimal("0"), item.value) for item in self._items), default=Decimal("0"))
        label_w = min(20, max(10, max(len(item.label) for item in self._items)))
        val_w = min(14, max(6, max(len(item.value_label) for item in self._items)))
        bar_w = max(8, inner_w - label_w - val_w - 4)

        for item in self._items:
            lbl = _fit_no_ellipsis(item.label, label_w).ljust(label_w)
            val_txt = _fit_no_ellipsis(item.value_label, val_w).rjust(val_w)
            ratio = float(max(Decimal("0"), item.value) / max_val) if max_val > 0 else 0.0
            color = _role_color(item.role, pal)
            bar = self._build_bar(ratio, bar_w, color, pal.bar_track)
            if item.role in ("winner", "savings", "brand"):
                val_markup = f"[bold {color}]{_escape(val_txt)}[/bold {color}]"
            else:
                val_markup = f"[{pal.text}]{_escape(val_txt)}[/{pal.text}]"
            lines.append(f"[{pal.text}]{_escape(lbl)}[/{pal.text}]  {bar}  {val_markup}")
        self.update("\n".join(lines))


class SparklineTrend(Static):
    """Micro-gráfica de tendencia (▁▂▃▄▅▆▇█) con etiqueta de variación."""

    def __init__(
        self,
        title: str = "",
        values: Sequence[Decimal | float] = (),
        *,
        summary: str = "",
        role: RoleName = "info",
        theme_name: str = DARK_PALETTE.name,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", id=id, classes=classes)
        self._title = title
        self._values: list[float] = [float(v) for v in values]
        self._summary = summary
        self._role: RoleName = role
        self._theme_name = theme_name
        self._render_spark()

    def set_series(
        self,
        title: str,
        values: Sequence[Decimal | float],
        *,
        summary: str = "",
        role: RoleName = "info",
        theme_name: str | None = None,
    ) -> None:
        """Actualiza la serie numérica y el resumen de tendencia."""
        self._title = title
        self._values = [float(v) for v in values]
        self._summary = summary
        self._role = role
        if theme_name is not None:
            self._theme_name = theme_name
        self._render_spark()

    def refresh_theme(self, theme_name: str) -> None:
        """Refresca colores al alternar tema oscuro/claro."""
        self._theme_name = theme_name
        self._render_spark()

    def on_resize(self, _event: Resize) -> None:
        """Reajusta el ancho de la serie al redimensionar."""
        self._render_spark()

    def _render_spark(self) -> None:
        pal = palette_for_theme(self._theme_name)
        inner_w = max(24, (self.size.width or 48) - 4)
        title_fit = _fit_no_ellipsis(self._title or "Tendencia", inner_w)
        color = _role_color(self._role, pal)
        lines = [f"[bold {pal.info}]{_escape(title_fit)}[/bold {pal.info}]"]
        if not self._values:
            msg = self._summary or "Sin histórico local todavía (se acumula con el uso)."
            lines.append(f"[{pal.text_muted}]{_escape(_fit_no_ellipsis(msg, inner_w))}[/]")
            self.update("\n".join(lines))
            return

        lo = min(self._values)
        hi = max(self._values)
        span = hi - lo
        sample = self._values[-min(len(self._values), max(8, inner_w - 2)) :]
        chars: list[str] = []
        for v in sample:
            idx = 4 if span <= 1e-9 else round(((v - lo) / span) * (len(_SPARK_BLOCKS) - 1))
            idx = max(0, min(len(_SPARK_BLOCKS) - 1, idx))
            chars.append(_SPARK_BLOCKS[idx])
        spark = "".join(chars)
        lines.append(f"[{color}]{spark}[/{color}]")
        if self._summary:
            sum_fit = _fit_no_ellipsis(self._summary, inner_w)
            lines.append(f"[{pal.text_muted}]{_escape(sum_fit)}[/{pal.text_muted}]")
        self.update("\n".join(lines))


class StatusBanner(Static):
    """Banner estilizado con borde lateral semántico para avisos y veredictos."""

    def __init__(
        self,
        title: str = "",
        message: str = "",
        *,
        role: RoleName = "info",
        theme_name: str = DARK_PALETTE.name,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", id=id, classes=classes)
        self._title = title
        self._message = message
        self._role: RoleName = role
        self._theme_name = theme_name
        self._sync_classes()
        self._render_banner()

    def set_status(
        self,
        title: str,
        message: str,
        *,
        role: RoleName = "info",
        theme_name: str | None = None,
    ) -> None:
        """Actualiza título, mensaje y acento lateral del banner."""
        self._title = title
        self._message = message
        self._role = role
        if theme_name is not None:
            self._theme_name = theme_name
        self._sync_classes()
        self._render_banner()

    def refresh_theme(self, theme_name: str) -> None:
        """Refresca colores al cambiar de tema."""
        self._theme_name = theme_name
        self._render_banner()

    def _sync_classes(self) -> None:
        for cls in ("-warning", "-error", "-success", "-brand"):
            self.remove_class(cls)
        if self._role == "warning":
            self.add_class("-warning")
        elif self._role == "error":
            self.add_class("-error")
        elif self._role == "savings":
            self.add_class("-success")
        elif self._role == "brand":
            self.add_class("-brand")

    def _render_banner(self) -> None:
        if not self._title and not self._message:
            self.update("")
            return
        pal = palette_for_theme(self._theme_name)
        color = _role_color(self._role, pal)
        parts: list[str] = []
        if self._title:
            parts.append(f"[bold {color}]{_escape(self._title)}[/bold {color}]")
        if self._message:
            parts.append(f"[{pal.text}]{_escape(self._message)}[/{pal.text}]")
        if len(parts) == 2 and len(self._message) <= 68:
            self.update(" · ".join(parts))
        else:
            self.update("\n".join(parts))
