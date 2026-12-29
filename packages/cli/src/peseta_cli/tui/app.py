"""Interfaz TUI interactiva en Textual con identidad de marca peseta y 7+1 pestañas."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, ClassVar

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    Label,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
)

from peseta_cli import __version__
from peseta_cli.services.electricity import ElectricitySimulationBundle, run_electricity_simulation
from peseta_cli.services.ev_route import EvRouteOptimizationBundle, run_ev_route_optimization
from peseta_cli.services.fuel import (
    FuelOptimizationBundle,
    NearbyFuelBundle,
    render_qr_unicode,
    run_fuel_optimization,
    run_nearby_fuel,
)
from peseta_cli.services.gas import (
    GasSimulationBundle,
    run_gas_simulation,
    run_heating_comparison,
)
from peseta_cli.services.insurance import (
    InsuranceAuditBundle,
    run_insurance_audit,
    run_insurance_deductible_analysis,
)
from peseta_cli.services.mortgage import (
    run_mortgage_bonuses,
    run_mortgage_prepayment,
    run_mortgage_switch,
)
from peseta_cli.services.profile import configure_profile, load_profile_readonly, reset_profile
from peseta_cli.services.telco import run_telco_optimization
from peseta_cli.storage.db import LocalDatabase
from peseta_cli.tui.palette import CommandPaletteScreen
from peseta_cli.tui.theme import (
    DARK_THEME_NAME,
    LIGHT_THEME_NAME,
    PESETA_DARK_THEME,
    PESETA_LIGHT_THEME,
    palette_for_theme,
)
from peseta_cli.tui.widgets import (
    BarComparisonChart,
    BarDatum,
    BrandHeader,
    KpiCard,
    RoleName,
    SourceBadge,
    SparklineTrend,
    StatusBanner,
)
from peseta_core.fuel import RankedFuelStop, StationCandidate
from peseta_core.gas.heating import HeatingComparisonOutput
from peseta_core.insurance import (
    CancellationLetterResult,
    InsuranceDeductibleAnalysisResult,
    InsuranceRenewalComparisonResult,
    PolicyComparisonItem,
)
from peseta_core.mortgage import (
    MortgageBonusAnalysisResult,
    MortgageOutputPayload,
    MortgagePrepaymentResult,
    MortgageSwitchResult,
)
from peseta_core.profile import ProfileSnapshot, ProfileValidationError
from peseta_core.telco import MobileLineRequirement, TelcoCombination, TelcoOptimizationOutput

_MODE_LABELS = {
    "fixed_24h": "Fija 24h",
    "three_periods": "3 tramos",
    "indexed": "Indexada",
    "pvpc": "Regulada PVPC",
}

_DEADLINE_STATUS_ES = {
    "SAFE": "EN PLAZO",
    "URGENT": "URGENTE",
    "WINDOW_CLOSED": "FUERA DE PLAZO",
}

_SEVERITY_ES = {
    "high": "ALTA",
    "medium": "MEDIA",
    "low": "BAJA",
}

_TERRITORY_LABELS = {
    "PENINSULA_BALEARES": "Península/Baleares",
    "PENINSULA": "Península",
    "BALEARES": "Baleares",
    "CANARIAS": "Canarias",
    "CEUTA": "Ceuta",
    "MELILLA": "Melilla",
}

_TAB_ORDER: tuple[str, ...] = (
    "tab-report",
    "tab-fuel",
    "tab-electricity",
    "tab-gas",
    "tab-telco",
    "tab-insurance",
    "tab-mortgage",
    "tab-profile",
)

_VERTICAL_LABELS: dict[str, str] = {
    "luz": "Luz 2.0TD",
    "gas": "Gas Natural",
    "ruta": "Ruta",
    "telco": "Telco",
    "seguros": "Seguros",
    "hipoteca": "Hipoteca",
}

_SYSTEM_SHORT_LABELS: dict[str, str] = {
    "aerotermia": "Aerotermia",
    "gas": "Gas TUR",
    "gasoleo": "Gasóleo C",
    "electrico": "Eléctrico",
}

_DEMO_FUEL_TREND_30D: tuple[Decimal, ...] = (
    Decimal("1.469"),
    Decimal("1.462"),
    Decimal("1.455"),
    Decimal("1.449"),
    Decimal("1.452"),
    Decimal("1.441"),
    Decimal("1.438"),
    Decimal("1.429"),
    Decimal("1.435"),
    Decimal("1.421"),
    Decimal("1.415"),
    Decimal("1.409"),
    Decimal("1.412"),
    Decimal("1.399"),
    Decimal("1.389"),
)


def _format_territory_label(code: str) -> str:
    return _TERRITORY_LABELS.get(code.upper(), code)


def _fit_text(text: str, max_len: int) -> str:
    """Recorta texto limpio sin insertar '…'."""
    if len(text) <= max_len:
        return text
    return text[:max_len].rstrip()


def _escape_markup(text: str) -> str:
    """Escapa corchetes (incluidos marcadores en MAYÚSCULAS como [DNI/NIE]) en Textual."""
    return text.replace("[", r"\[")


def _parse_optional_decimal(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace(",", ".")
    if not cleaned:
        return None
    return Decimal(cleaned)


def _runtime_environment_status(*, demo: bool, degraded: bool) -> tuple[str, str | None, str]:
    """Inspecciona el estado operativo (modo, servidor opcional y [ai]) sin imports pesados."""
    mode_label = "--demo (100% offline)" if demo else "Local-First (CNMC · REE · MITECO · Valhalla)"
    api_url = os.environ.get("PESETA_API_URL", "").strip()
    if demo or not api_url:
        vps_status: str | None = None
    elif degraded:
        vps_status = f"Degradado (modo local activo sobre {api_url})"
    else:
        vps_status = f"Configurado ({api_url})"

    has_pdf = importlib.util.find_spec("pypdfium2") is not None
    has_spacy = importlib.util.find_spec("spacy") is not None
    has_presidio = importlib.util.find_spec("presidio_analyzer") is not None
    if has_pdf and has_spacy and has_presidio:
        ai_status = "Disponible (pypdfium2 + Presidio/spaCy)"
    else:
        ai_status = "No instalado (base ligera; instala peseta\\[ai] bajo demanda)"
    return mode_label, vps_status, ai_status


class HelpModalScreen(ModalScreen[None]):
    """Pantalla modal de ayuda con atajos, guía de pestañas y estado del entorno."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss_modal", "Cerrar"),
        Binding("question_mark", "dismiss_modal", "Cerrar"),
        Binding("enter", "dismiss_modal", "Cerrar"),
    ]

    def __init__(self, *, mode_label: str, vps_status: str | None = None, ai_status: str) -> None:
        super().__init__()
        self._mode_label = mode_label
        self._vps_status = vps_status
        self._ai_status = ai_status

    def compose(self) -> ComposeResult:
        """Compone el cuadro de ayuda modal sin alterar el estado de la app."""
        pal = palette_for_theme(self.app.theme)
        content = (
            f"[bold {pal.brand_gold}]Ayuda y Estado — peseta[/bold {pal.brand_gold}]\n\n"
            "[bold]Atajos de teclado:[/bold]\n"
            "  • [bold]1 / 2 / 3 / 4 / 5 / 6 / 7 / 8[/bold]  "
            "Informe, Ruta, Luz, Gas, Telco, Seguros, Hipoteca, Perfil\n"
            "  • [bold][ / ][/bold]                          "
            "Pestaña anterior o siguiente\n"
            "  • [bold]Ctrl+K[/bold]                         "
            "Abrir paleta de comandos filtrable\n"
            "  • [bold]d[/bold]                              "
            "Cargar datos demo offline en todas las pestañas\n"
            "  • [bold]t[/bold]                              "
            "Alternar tema oscuro / claro de marca\n"
            "  • [bold]r[/bold]                              "
            "Alternar detalle de subperiodos fiscales (Luz/Gas)\n"
            "  • [bold]m[/bold]                              "
            "Ver QR de Google Maps completo (pestaña Ruta)\n"
            "  • [bold]?[/bold]                              "
            "Abrir o cerrar esta ayuda\n"
            "  • [bold]q[/bold]                              "
            "Salir de peseta\n\n"
            "[bold]Verticales disponibles:[/bold]\n"
            f"  1. [{pal.info}]Informe[/{pal.info}]: resumen global y ahorro anual por vertical\n"
            f"  2. [{pal.info}]Ruta (Gasolina / EV / Cerca)[/{pal.info}]: "
            "paradas, peajes, tendencia 30d y QR Maps\n"
            f"  3. [{pal.info}]Luz (2.0TD / EV & Solar)[/{pal.info}]: "
            "tarifas, potencia P1/P2, EV P3 y solar CTE\n"
            f"  4. [{pal.info}]Gas Natural / Calefacción[/{pal.info}]: "
            "TUR BOE, IEH y comparativa 4 sistemas\n"
            f"  5. [{pal.info}]Telco[/{pal.info}]: "
            "fibra, móvil, streaming y veredicto de permanencia\n"
            f"  6. [{pal.info}]Seguros / Franquicia[/{pal.info}]: "
            "auditoría PDF, art. 22 LCS y franquicia vs TR\n"
            f"  7. [{pal.info}]Hipoteca[/{pal.info}]: "
            "bonificaciones, amortización parcial y subrogación (BdE)\n"
            f"  8. [{pal.info}]Perfil[/{pal.info}]: "
            "preferencias locales SQLite (territorio, vehículo y MCP)\n\n"
            "[bold]Flujos CLI v0.7.x:[/bold]\n"
            f"  • [{pal.info}]peseta gas calefaccion[/{pal.info}]  "
            "Comparativa gas, aerotermia, eléctrico y gasóleo C\n"
            f"  • [{pal.info}]peseta seguros franquicia[/{pal.info}]  "
            "Calculadora de franquicia y punto de equilibrio\n"
            f"  • [{pal.info}]peseta ruta --pasando-por[/{pal.info}]  "
            "Ruta optimizada con paradas intermedias\n"
            f"  • [{pal.info}]peseta luz --csv --placas-kwp / --km-mensuales-ev[/{pal.info}]  "
            "Simulación solar y EV\n\n"
            "[bold]Estado actual del entorno:[/bold]\n"
            f"  • Modo:        {self._mode_label}\n"
            + (f"  • Servidor:    {self._vps_status}\n" if self._vps_status is not None else "")
            + f"  • peseta\\[ai]:  {self._ai_status}\n\n"
            f"[{pal.text_muted}]Pulsa Esc, ? o Enter para cerrar esta ventana.[/{pal.text_muted}]"
        )
        with Vertical(id="help-dialog"):
            yield Static(content, id="help-modal-body")

    def action_dismiss_modal(self) -> None:
        """Cierra la modal sin salir de la aplicación principal."""
        self.dismiss(None)


class QrModalScreen(ModalScreen[None]):
    """Pantalla modal que muestra el QR de Google Maps completo sin recorte."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss_modal", "Cerrar"),
        Binding("m", "dismiss_modal", "Cerrar"),
        Binding("enter", "dismiss_modal", "Cerrar"),
    ]

    def __init__(self, *, title: str, qr_text: str) -> None:
        super().__init__()
        self._title = title
        self._qr_text = qr_text

    def compose(self) -> ComposeResult:
        """Compone el cuadro modal con el código QR completo."""
        qr_lines = self._qr_text.splitlines()
        max_qr_cols = max((len(line) for line in qr_lines), default=40)
        target_w = min(114, max(len(self._title), max_qr_cols, 34) + 6)
        pal = palette_for_theme(self.app.theme)
        content = (
            f"[bold {pal.brand_gold}]{_escape_markup(self._title)}[/bold {pal.brand_gold}]\n"
            f"{self._qr_text}\n"
            f"[{pal.text_muted}]Pulsa Esc, m o Enter para cerrar.[/{pal.text_muted}]"
        )
        dialog = Vertical(id="qr-dialog")
        dialog.styles.width = target_w
        with dialog:
            yield Static(content, id="qr-modal-body")

    def action_dismiss_modal(self) -> None:
        """Cierra la modal del QR sin salir de la aplicación."""
        self.dismiss(None)


class PesetaApp(App[None]):
    """Aplicación TUI principal de peseta con diseño de marca y 7+1 pestañas."""

    TITLE = "peseta — Auditor y Optimizador Local-First"
    CSS_PATH = "peseta.tcss"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+k", "open_palette", "Comandos", key_display="Ctrl+K"),
        Binding("d", "load_demo_all", "Demo"),
        Binding("t", "toggle_theme", "Tema"),
        Binding("question_mark", "show_help", "Ayuda", key_display="?"),
        Binding("q", "quit", "Salir"),
        Binding("r", "toggle_breakdown_mode", "Detalle fiscal", show=False),
        Binding("m", "show_qr_modal", "QR Ruta", show=False),
        Binding("left_square_bracket", "prev_tab", "Pestaña ant.", key_display="[", show=False),
        Binding("right_square_bracket", "next_tab", "Pestaña sig.", key_display="]", show=False),
        Binding("1", "show_tab('tab-report')", "Informe", show=False),
        Binding("2", "show_tab('tab-fuel')", "Ruta", show=False),
        Binding("3", "show_tab('tab-electricity')", "Luz", show=False),
        Binding("4", "show_tab('tab-gas')", "Gas", show=False),
        Binding("5", "show_tab('tab-telco')", "Telco", show=False),
        Binding("6", "show_tab('tab-insurance')", "Seguros", show=False),
        Binding("7", "show_tab('tab-mortgage')", "Hipoteca", show=False),
        Binding("8", "show_tab('tab-profile')", "Perfil", show=False),
    ]

    def __init__(
        self,
        *,
        demo: bool = False,
        bundle: ElectricitySimulationBundle | None = None,
        fuel_bundle: FuelOptimizationBundle | None = None,
        insurance_bundle: InsuranceAuditBundle | None = None,
        renewal_result: InsuranceRenewalComparisonResult | None = None,
        cancellation_result: CancellationLetterResult | None = None,
        gas_bundle: GasSimulationBundle | None = None,
        telco_output: TelcoOptimizationOutput | None = None,
        mortgage_result: MortgageOutputPayload | None = None,
        heating_output: HeatingComparisonOutput | None = None,
        deductible_result: InsuranceDeductibleAnalysisResult | None = None,
        ev_route_bundle: EvRouteOptimizationBundle | None = None,
        nearby_bundle: NearbyFuelBundle | None = None,
        initial_tab: str = "tab-report",
        initial_theme: str = DARK_THEME_NAME,
        initial_gas_mode: str = "tariff",
        initial_ins_mode: str = "audit",
        initial_fuel_mode: str = "combustion",
        initial_elec_mode: str = "tariffs",
    ) -> None:
        super().__init__()
        self.register_theme(PESETA_DARK_THEME)
        self.register_theme(PESETA_LIGHT_THEME)
        self.theme = (
            initial_theme
            if initial_theme in {DARK_THEME_NAME, LIGHT_THEME_NAME}
            else DARK_THEME_NAME
        )
        self._demo = demo
        self._bundle = bundle
        self._fuel_bundle = fuel_bundle
        self._ev_route_bundle = ev_route_bundle
        self._nearby_bundle = nearby_bundle
        self._insurance_bundle = insurance_bundle
        self._renewal_result = renewal_result
        self._cancellation_result = cancellation_result
        self._deductible_result = deductible_result
        self._gas_bundle = gas_bundle
        self._heating_output = heating_output
        self._telco_output = telco_output
        self._mortgage_result = mortgage_result
        self._initial_tab = initial_tab if initial_tab in _TAB_ORDER else "tab-report"
        self._fuel_mode = (
            initial_fuel_mode
            if initial_fuel_mode in {"combustion", "ev", "nearby"}
            else "combustion"
        )
        self._elec_mode = (
            initial_elec_mode if initial_elec_mode in {"tariffs", "evsolar"} else "tariffs"
        )
        self._gas_mode = initial_gas_mode if initial_gas_mode in {"tariff", "heating"} else "tariff"
        self._ins_mode = (
            initial_ins_mode if initial_ins_mode in {"audit", "deductible"} else "audit"
        )
        self._mortgage_mode = "bonuses"
        if isinstance(mortgage_result, MortgagePrepaymentResult):
            self._mortgage_mode = "prepayment"
        elif isinstance(mortgage_result, MortgageSwitchResult):
            self._mortgage_mode = "switch"
        self._recent_analyses: dict[str, dict[str, Any]] = {}
        self._detailed_breakdown = False
        self._row_offer_ids: list[str] = []
        self._selected_offer_id: str | None = None
        self._gas_offer_ids: list[str] = []
        self._selected_gas_offer_id: str | None = None
        self._telco_combos_by_id: dict[str, TelcoCombination] = {}
        self._fuel_rows_by_id: dict[
            str, tuple[str, RankedFuelStop | None, StationCandidate | None]
        ] = {}
        self._insurance_rows_by_id: dict[str, PolicyComparisonItem | None] = {}
        self._active_qr_title: str | None = None
        self._active_qr_text: str | None = None

    def _source_badge(self, *, degraded: bool = False, cached: bool = False) -> SourceBadge:
        if self._demo:
            return "DEMO"
        if degraded:
            return "DEGRADADO"
        if cached:
            return "CACHE"
        return "LIVE"

    def compose(self) -> ComposeResult:
        """Compone cabecera de marca, barra global y las 7+1 pestañas."""
        yield BrandHeader(version=__version__, theme_name=self.theme)
        yield Static("", id="global-summary-bar")

        with TabbedContent(id="main-tabs", initial=self._initial_tab):
            # 1. INFORME (Dashboard portada)
            with TabPane("Informe", id="tab-report"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(id="report-kpi-row", classes="kpi-row"):
                    yield KpiCard(id="report-kpi-annual", theme_name=self.theme)
                    yield KpiCard(id="report-kpi-route", theme_name=self.theme)
                    yield KpiCard(id="report-kpi-verticals", theme_name=self.theme)
                    yield KpiCard(id="report-kpi-privacy", theme_name=self.theme)
                yield BarComparisonChart(id="report-savings-chart", theme_name=self.theme)
                yield DataTable(id="report-priorities-table", cursor_type="row")
                with Horizontal(id="report-actions-row"):
                    yield Button("Cargar demo (d)", id="btn-report-demo", variant="primary")
                    yield Button("Recargar SQLite", id="btn-report-reload")
                    yield Button("Tema (t)", id="btn-report-theme")
                    yield Button("Comandos (Ctrl+K)", id="btn-report-palette")
                yield StatusBanner(id="report-status-banner", theme_name=self.theme)

            # 2. RUTA (Combustión | EV | Cerca)
            with TabPane("Ruta", id="tab-fuel"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(classes="mode-bar"):
                    yield Button("Combustión", id="btn-fuel-mode-combustion", classes="mode-btn")
                    yield Button("EV", id="btn-fuel-mode-ev", classes="mode-btn")
                    yield Button("Cerca", id="btn-fuel-mode-nearby", classes="mode-btn")
                with Horizontal(id="fuel-kpi-row", classes="kpi-row"):
                    yield KpiCard(id="fuel-kpi-route", theme_name=self.theme)
                    yield KpiCard(id="fuel-kpi-cost", theme_name=self.theme)
                    yield KpiCard(id="fuel-kpi-savings", theme_name=self.theme)
                    yield KpiCard(id="fuel-kpi-detour", theme_name=self.theme)
                yield DataTable(id="fuel-table", cursor_type="row")
                with Horizontal(id="fuel-details-row"):
                    yield Static("", id="fuel-stop-detail", classes="detail-box")
                    yield Static("", id="fuel-qr-panel", classes="detail-box")
                yield SparklineTrend(id="fuel-trend-sparkline", theme_name=self.theme)
                yield StatusBanner(id="fuel-status-banner", theme_name=self.theme)
                with Vertical(classes="compact-form"):
                    with Horizontal(classes="form-row"):
                        yield Label("Origen/URL", classes="form-label")
                        yield Input(
                            placeholder="Ciudad o URL Google Maps",
                            id="fuel-in-origin",
                            classes="form-input",
                        )
                        yield Label("Destino", classes="form-label")
                        yield Input(
                            placeholder="Ciudad destino",
                            id="fuel-in-dest",
                            classes="form-input",
                        )
                    with Horizontal(classes="form-row"):
                        yield Label("Pasando por", classes="form-label")
                        yield Input(
                            placeholder="Paradas separadas por coma",
                            id="fuel-in-via",
                            classes="form-input",
                        )
                        yield Label("Descuentos", classes="form-label")
                        yield Input(
                            placeholder="waylet:0.10",
                            id="fuel-in-discounts",
                            classes="form-input",
                        )
                    with Horizontal(classes="action-row"):
                        yield Label("Sin peajes", classes="form-switch-label")
                        yield Switch(value=False, id="fuel-sw-tolls")
                        yield Label("Sin low-cost", classes="form-switch-label")
                        yield Switch(value=False, id="fuel-sw-nolow")
                        yield Button("Calcular ruta", id="btn-fuel-calc", variant="primary")

            # 3. LUZ (Tarifas 2.0TD | EV Nocturno & Solar CTE)
            with TabPane("Luz", id="tab-electricity"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(classes="mode-bar"):
                    yield Button("Tarifas 2.0TD", id="btn-elec-mode-tariffs", classes="mode-btn")
                    yield Button("EV y Solar CTE", id="btn-elec-mode-evsolar", classes="mode-btn")
                with Vertical(id="elec-tariffs-view"):
                    with Horizontal(id="kpi-row", classes="kpi-row"):
                        yield KpiCard(id="kpi-annual-spend", theme_name=self.theme)
                        yield KpiCard(id="kpi-best-offer", theme_name=self.theme)
                        yield KpiCard(id="kpi-savings", theme_name=self.theme)
                        yield KpiCard(id="kpi-power", theme_name=self.theme)
                    yield DataTable(id="tariffs-table", cursor_type="row")
                    with Horizontal(id="details-row", classes="details-row"):
                        yield Static("", id="fiscal-breakdown", classes="detail-box")
                        yield Static("", id="warnings-panel", classes="detail-box")
                with Vertical(id="elec-evsolar-view", classes="hidden"):
                    yield StatusBanner(
                        "Privacidad CSV",
                        "El CUPS y cualquier dato personal del CSV se descartan en local.",
                        role="savings",
                        theme_name=self.theme,
                        id="elec-ev-banner",
                    )
                    with Vertical(classes="compact-form"):
                        with Horizontal(classes="form-row"):
                            yield Label("CSV curva", classes="form-label")
                            yield Input(
                                placeholder="Ruta a CSV horario/15m (opcional en demo)",
                                id="elec-in-csv",
                                classes="form-input",
                            )
                        with Horizontal(classes="form-row"):
                            yield Label("EV km/mes", classes="form-label")
                            yield Input(value="1000", id="elec-in-ev-km", classes="form-input")
                            yield Label("Cargador kW", classes="form-label")
                            yield Input(value="3.7", id="elec-in-charger", classes="form-input")
                            yield Label("Solar kWp", classes="form-label")
                            yield Input(value="3.0", id="elec-in-kwp", classes="form-input")
                        with Horizontal(classes="form-row"):
                            yield Label("Zona solar", classes="form-label")
                            yield Select(
                                [
                                    ("I", "I"),
                                    ("II", "II"),
                                    ("III", "III"),
                                    ("IV", "IV"),
                                    ("V", "V"),
                                ],
                                value="III",
                                allow_blank=False,
                                id="elec-in-zone",
                                classes="form-select",
                            )
                            yield Label("Coste solar €", classes="form-label")
                            yield Input(value="4800", id="elec-in-solar-cost", classes="form-input")
                            yield Label("Batería kWh", classes="form-label")
                            yield Input(value="0", id="elec-in-battery", classes="form-input")
                        with Horizontal(classes="action-row"):
                            yield Button("Simular EV/Solar", id="btn-elec-sim", variant="primary")
                            yield Button("Cargar demo EV/Solar", id="btn-elec-ev-demo")
                    yield BarComparisonChart(id="elec-ev-solar-chart", theme_name=self.theme)
                    yield Static("", id="elec-ev-solar-detail", classes="detail-box")

            # 4. GAS (Tarifa Gas | Calefacción)
            with TabPane("Gas", id="tab-gas"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(classes="mode-bar"):
                    yield Button("Tarifa Gas", id="btn-gas-mode-tariff", classes="mode-btn")
                    yield Button("Calefacción", id="btn-gas-mode-heating", classes="mode-btn")
                with Vertical(id="gas-tariff-view"):
                    with Horizontal(id="gas-kpi-row", classes="kpi-row"):
                        yield KpiCard(id="gas-kpi-spend", theme_name=self.theme)
                        yield KpiCard(id="gas-kpi-best", theme_name=self.theme)
                        yield KpiCard(id="gas-kpi-savings", theme_name=self.theme)
                        yield KpiCard(id="gas-kpi-toll", theme_name=self.theme)
                    yield DataTable(id="gas-table", cursor_type="row")
                    with Horizontal(id="gas-details-row", classes="details-row"):
                        yield Static("", id="gas-fiscal-breakdown", classes="detail-box")
                        yield Static("", id="gas-warnings-panel", classes="detail-box")
                with Vertical(id="gas-heating-view", classes="hidden"):
                    with Horizontal(id="heat-kpi-row", classes="kpi-row"):
                        yield KpiCard(id="heat-kpi-best", theme_name=self.theme)
                        yield KpiCard(id="heat-kpi-cost", theme_name=self.theme)
                        yield KpiCard(id="heat-kpi-savings", theme_name=self.theme)
                        yield KpiCard(id="heat-kpi-payback", theme_name=self.theme)
                    yield BarComparisonChart(id="heat-chart", theme_name=self.theme)
                    yield DataTable(id="heat-table", cursor_type="row")
                    yield StatusBanner(id="heat-verdict-banner", theme_name=self.theme)
                    with Vertical(classes="compact-form"):
                        with Horizontal(classes="form-row"):
                            yield Label("Superficie m2", classes="form-label")
                            yield Input(value="90", id="heat-in-m2", classes="form-input")
                            yield Label("Zona CTE", classes="form-label")
                            yield Select(
                                [("A", "A"), ("B", "B"), ("C", "C"), ("D", "D"), ("E", "E")],
                                value="D",
                                allow_blank=False,
                                id="heat-in-zone",
                                classes="form-select",
                            )
                            yield Label("Aislamiento", classes="form-label")
                            yield Select(
                                [("Malo", "malo"), ("Medio", "medio"), ("Bueno", "bueno")],
                                value="medio",
                                allow_blank=False,
                                id="heat-in-insulation",
                                classes="form-select",
                            )
                        with Horizontal(classes="form-row"):
                            yield Label("Actual", classes="form-label")
                            yield Select(
                                [
                                    ("Gasóleo C", "gasoleo"),
                                    ("Gas natural", "gas"),
                                    ("Eléctrico", "electrico"),
                                    ("Aerotermia", "aerotermia"),
                                ],
                                value="gasoleo",
                                allow_blank=False,
                                id="heat-in-current",
                                classes="form-select",
                            )
                            yield Label("Coste cambio €", classes="form-label")
                            yield Input(value="8500", id="heat-in-cost", classes="form-input")
                            yield Button("Comparar", id="btn-heat-calc", variant="primary")

            # 5. TELCO (Fibra/Móvil + Permanencia)
            with TabPane("Telco", id="tab-telco"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(id="telco-kpi-row", classes="kpi-row"):
                    yield KpiCard(id="telco-kpi-best", theme_name=self.theme)
                    yield KpiCard(id="telco-kpi-monthly", theme_name=self.theme)
                    yield KpiCard(id="telco-kpi-savings", theme_name=self.theme)
                    yield KpiCard(id="telco-kpi-split", theme_name=self.theme)
                yield StatusBanner(id="telco-permanence-banner", theme_name=self.theme)
                yield DataTable(id="telco-table", cursor_type="row")
                with Horizontal(id="telco-details-row", classes="details-row"):
                    yield Static("", id="telco-detail-panel", classes="detail-box")
                    yield Static("", id="telco-warnings-panel", classes="detail-box")
                with Vertical(classes="compact-form"):
                    with Horizontal(classes="form-row"):
                        yield Label("Fibra Mbps", classes="form-label")
                        yield Input(value="600", id="telco-in-fiber", classes="form-input")
                        yield Label("Móviles GB", classes="form-label")
                        yield Input(value="50,25", id="telco-in-mobiles", classes="form-input")
                        yield Label("Cuota actual", classes="form-label")
                        yield Input(value="55", id="telco-in-current", classes="form-input")
                    with Horizontal(classes="form-row"):
                        yield Label("Penalización €", classes="form-label")
                        yield Input(value="90", id="telco-in-penalty", classes="form-input")
                        yield Label("Meses perm.", classes="form-label")
                        yield Input(value="6", id="telco-in-months", classes="form-input")
                        yield Button("Optimizar", id="btn-telco-calc", variant="primary")

            # 6. SEGUROS (Auditoría / Escritos | Franquicia vs Todo Riesgo)
            with TabPane("Seguros", id="tab-insurance"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(classes="mode-bar"):
                    yield Button(
                        "Auditoría / Escritos", id="btn-ins-mode-audit", classes="mode-btn"
                    )
                    yield Button(
                        "Franquicia vs TR",
                        id="btn-ins-mode-deductible",
                        classes="mode-btn",
                    )
                with Vertical(id="ins-audit-view"):
                    with Horizontal(id="insurance-kpi-row", classes="kpi-row"):
                        yield KpiCard(id="ins-kpi-current", theme_name=self.theme)
                        yield KpiCard(id="ins-kpi-best", theme_name=self.theme)
                        yield KpiCard(id="ins-kpi-savings", theme_name=self.theme)
                        yield KpiCard(id="ins-kpi-deadline", theme_name=self.theme)
                    yield DataTable(id="insurance-table", cursor_type="row")
                    with Horizontal(id="insurance-details-row", classes="details-row"):
                        yield Static("", id="ins-detail-panel", classes="detail-box")
                        yield Static("", id="ins-exclusions-panel", classes="detail-box")
                with Vertical(id="ins-deductible-view", classes="hidden"):
                    with Horizontal(id="ded-kpi-row", classes="kpi-row"):
                        yield KpiCard(id="ded-kpi-savings", theme_name=self.theme)
                        yield KpiCard(id="ded-kpi-breakeven", theme_name=self.theme)
                        yield KpiCard(id="ded-kpi-maxclaims", theme_name=self.theme)
                        yield KpiCard(id="ded-kpi-value-pct", theme_name=self.theme)
                    yield StatusBanner(id="ded-value-banner", theme_name=self.theme)
                    yield DataTable(id="ded-table", cursor_type="row")
                    yield Static("", id="ded-verdict-panel", classes="detail-box")
                    with Vertical(classes="compact-form"):
                        with Horizontal(classes="form-row"):
                            yield Label("Prima TR €", classes="form-label")
                            yield Input(value="820", id="ded-in-comp", classes="form-input")
                            yield Label("Con franq. €", classes="form-label")
                            yield Input(value="490", id="ded-in-ded-prem", classes="form-input")
                            yield Label("Franquicia €", classes="form-label")
                            yield Input(value="300", id="ded-in-ded-amt", classes="form-input")
                        with Horizontal(classes="form-row"):
                            yield Label("Terceros €", classes="form-label")
                            yield Input(value="310", id="ded-in-tp", classes="form-input")
                            yield Label("Valor venal €", classes="form-label")
                            yield Input(value="6000", id="ded-in-val", classes="form-input")
                            yield Button("Calcular", id="btn-ded-calc", variant="primary")

            # 7. HIPOTECA (Bonificaciones | Amortizar | Cambiar)
            with TabPane("Hipoteca", id="tab-mortgage"), VerticalScroll(classes="tab-scroll"):
                with Horizontal(classes="mode-bar"):
                    yield Button("Bonificaciones", id="btn-mort-mode-bonuses", classes="mode-btn")
                    yield Button("Amortizar", id="btn-mort-mode-prepayment", classes="mode-btn")
                    yield Button("Cambiar", id="btn-mort-mode-switch", classes="mode-btn")
                with Horizontal(id="mortgage-kpi-row", classes="kpi-row"):
                    yield KpiCard(id="mortgage-kpi-type", theme_name=self.theme)
                    yield KpiCard(id="mortgage-kpi-rate", theme_name=self.theme)
                    yield KpiCard(id="mortgage-kpi-savings", theme_name=self.theme)
                    yield KpiCard(id="mortgage-kpi-payment", theme_name=self.theme)
                yield BarComparisonChart(id="mortgage-chart", theme_name=self.theme)
                yield DataTable(id="mortgage-table", cursor_type="row")
                with Horizontal(id="mortgage-details-row", classes="details-row"):
                    yield Static("", id="mortgage-detail-panel", classes="detail-box")
                    yield Static("", id="mortgage-warnings-panel", classes="detail-box")

            # 8. PERFIL (preferencias locales SQLite)
            with TabPane("Perfil", id="tab-profile"):
                yield Static("", id="profile-status-banner")
                with Vertical(id="profile-scroll"):
                    with Horizontal(id="profile-form-row"):
                        with Vertical(classes="profile-col"):
                            yield Static("Hogar y Fiscalidad", classes="profile-col-title")
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Territorio", classes="profile-label")
                                yield Select(
                                    [
                                        ("Península", "peninsula"),
                                        ("Baleares", "baleares"),
                                        ("Canarias", "canarias"),
                                        ("Ceuta", "ceuta"),
                                        ("Melilla", "melilla"),
                                    ],
                                    value="peninsula",
                                    allow_blank=False,
                                    id="profile-territorio",
                                    classes="profile-control",
                                    tooltip="Territorio fiscal (IVA / IGIC / IPSI)",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Bono social", classes="profile-label")
                                yield Select(
                                    [
                                        ("Ninguno", "ninguno"),
                                        ("Vulnerable", "vulnerable"),
                                        ("Vulnerable severo", "vulnerable_severo"),
                                    ],
                                    value="ninguno",
                                    allow_blank=False,
                                    id="profile-bono-social",
                                    classes="profile-control",
                                    tooltip="Nivel de bono social eléctrico aplicable",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Pot. P1 (kW)", classes="profile-label")
                                yield Input(
                                    value="4.6",
                                    placeholder="ej. 3.45",
                                    id="profile-p1",
                                    classes="profile-control",
                                    tooltip="Potencia contratada en periodo punta P1 (kW)",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Pot. P2 (kW)", classes="profile-label")
                                yield Input(
                                    value="4.6",
                                    placeholder="ej. 3.45",
                                    id="profile-p2",
                                    classes="profile-control",
                                    tooltip="Potencia contratada en periodo valle P2 (kW)",
                                )
                        with Vertical(classes="profile-col"):
                            yield Static("Vehículo y Política MCP", classes="profile-col-title")
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Carburante", classes="profile-label")
                                yield Select(
                                    [
                                        ("Gasolina 95 (G95E5)", "G95E5"),
                                        ("Gasolina 98 (G98E5)", "G98E5"),
                                        ("Gasóleo A (GOA)", "GOA"),
                                        ("Gasóleo+ (GOA+)", "GOA+"),
                                        ("GLP", "GLP"),
                                    ],
                                    value="G95E5",
                                    allow_blank=False,
                                    id="profile-carburante",
                                    classes="profile-control",
                                    tooltip="Carburante habitual del vehículo",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Consumo L/100", classes="profile-label")
                                yield Input(
                                    value="6.5",
                                    placeholder="ej. 5.8",
                                    id="profile-consumo",
                                    classes="profile-control",
                                    tooltip="Consumo medio del vehículo en L/100 km",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Litros/repost.", classes="profile-label")
                                yield Input(
                                    value="40",
                                    placeholder="ej. 45",
                                    id="profile-litros",
                                    classes="profile-control",
                                    tooltip="Litros habituales por repostaje",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Política MCP", classes="profile-label")
                                yield Select(
                                    [
                                        ("Preguntar (ask)", "ask"),
                                        ("Usar siempre (always)", "always"),
                                        ("Ignorar/nuevo (never)", "never"),
                                    ],
                                    value="ask",
                                    allow_blank=False,
                                    id="profile-mcp-policy",
                                    classes="profile-control",
                                    tooltip="Política MCP al detectar perfil guardado",
                                )
                    with Horizontal(id="profile-ev-row"):
                        with Vertical(classes="profile-col"):
                            yield Static("Vehículo Eléctrico (EV)", classes="profile-col-title")
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Batería (kWh)", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. 60",
                                    id="profile-ev-bateria",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Consumo kWh/100", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. 17",
                                    id="profile-ev-consumo",
                                    classes="profile-control",
                                )
                        with Vertical(classes="profile-col"):
                            yield Static("Carga rápida y margen", classes="profile-col-title")
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Pot. máx DC kW", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. 150",
                                    id="profile-ev-dc",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Margen lleg. %", classes="profile-label")
                                yield Input(
                                    value="15",
                                    placeholder="ej. 15",
                                    id="profile-ev-margen",
                                    classes="profile-control",
                                )
                    with Horizontal(id="profile-fuel-row"):
                        with Vertical(classes="profile-col"):
                            yield Static(
                                "Depósito y reserva (multi-parada)", classes="profile-col-title"
                            )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Depósito (L)", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. 45",
                                    id="profile-deposito",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Reserva (%)", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. 15",
                                    id="profile-reserva",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Evitar peajes", classes="profile-label")
                                yield Select(
                                    [
                                        ("No (permitir)", "no"),
                                        ("Sí (evitar)", "yes"),
                                    ],
                                    value="no",
                                    allow_blank=False,
                                    id="profile-evitar-peajes",
                                    classes="profile-control",
                                )
                        with Vertical(classes="profile-col"):
                            yield Static("Filtros de marca (ruta)", classes="profile-col-title")
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Modo marcas", classes="profile-label")
                                yield Select(
                                    [
                                        ("Todas las marcas", "all"),
                                        ("Sin low-cost", "no_low_cost"),
                                        ("Solo primeras marcas", "major_only"),
                                    ],
                                    value="all",
                                    allow_blank=False,
                                    id="profile-brand-mode",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Preferidas", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. repsol,moeve",
                                    id="profile-marcas-pref",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Excluidas", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="ej. petroprix",
                                    id="profile-marcas-excl",
                                    classes="profile-control",
                                )
                            with Horizontal(classes="profile-field-row"):
                                yield Label("Descuentos", classes="profile-label")
                                yield Input(
                                    value="",
                                    placeholder="waylet:0.10,carrefour:8%",
                                    id="profile-descuentos",
                                    classes="profile-control",
                                )
                with Horizontal(id="profile-actions"):
                    yield Button(
                        "Guardar perfil",
                        id="btn-profile-save",
                        variant="success",
                        tooltip="Guarda tus preferencias en SQLite local sin PII",
                    )
                    yield Button(
                        "Recargar",
                        id="btn-profile-reload",
                        tooltip="Descarta cambios sin guardar y recarga SQLite",
                    )
                    yield Button(
                        "Restablecer fábrica",
                        id="btn-profile-reset",
                        variant="error",
                        tooltip="Restaura todos los valores por defecto de fábrica",
                    )
                yield Static(
                    "[dim]Los cambios se guardan localmente en SQLite sin PII.[/dim]",
                    id="profile-feedback",
                )

        yield Footer()

    def _populate_demo_bundles_sync(self) -> None:
        if self._bundle is None:
            self._bundle = run_electricity_simulation(demo=True)
        if self._fuel_bundle is None:
            self._fuel_bundle = run_fuel_optimization(demo=True)
        if self._insurance_bundle is None:
            self._insurance_bundle = run_insurance_audit(demo=True)
        if self._gas_bundle is None:
            self._gas_bundle = run_gas_simulation(demo=True)
        if self._heating_output is None:
            self._heating_output = run_heating_comparison(demo=True)
        if self._deductible_result is None:
            self._deductible_result = run_insurance_deductible_analysis(demo=True)
        if self._telco_output is None:
            self._telco_output = run_telco_optimization(demo=True)
        if self._mortgage_result is None:
            self._mortgage_result = run_mortgage_bonuses(demo=True)

    def _load_recent_analyses_safe(self) -> dict[str, dict[str, Any]]:
        try:
            return LocalDatabase().get_recent_analyses()
        except (OSError, sqlite3.Error):
            return {}

    def on_mount(self) -> None:
        """Carga las vistas iniciales y aplica sub-modos y foco."""
        if self._demo:
            self._populate_demo_bundles_sync()
        else:
            self._recent_analyses = self._load_recent_analyses_safe()

        self._update_subtitle()
        self._apply_mode_visibility()
        self._refresh_all_views()
        self._focus_active_tab(self._initial_tab)

    def _update_subtitle(self) -> None:
        if self._bundle is not None:
            profile = self._bundle.profile_label
        elif self._gas_bundle is not None:
            profile = self._gas_bundle.scenario_label
        elif self._fuel_bundle is not None:
            profile = f"Ruta: {self._fuel_bundle.scenario_label}"
        elif self._telco_output is not None:
            profile = f"Telco: {', '.join(self._telco_output.best_overall.operators)}"
        elif self._insurance_bundle is not None:
            ins_name = self._insurance_bundle.result.current_policy.particular_conditions.insurer
            profile = f"Seguros: {ins_name}"
        elif self._renewal_result is not None:
            profile = f"Renovación: {self._renewal_result.insurer}"
        elif self._cancellation_result is not None:
            profile = f"Baja art. 22 LCS: {self._cancellation_result.insurer}"
        elif self._initial_tab == "tab-profile":
            profile = "Perfil de preferencias local"
        elif self._mortgage_result is not None:
            profile = f"Hipoteca: {self._mortgage_result.analysis_type}"
        elif self._recent_analyses:
            profile = f"{len(self._recent_analyses)} análisis locales en SQLite"
        else:
            profile = "Sesión vacía"
        self.sub_title = f"MODO DEMO OFFLINE · {profile}" if self._demo else profile
        self.query_one(BrandHeader).set_state(subtitle=self.sub_title, theme_name=self.theme)

    def _refresh_all_views(self) -> None:
        self._render_global_summary()
        self._render_report_view()
        self._render_kpis()
        self._populate_table()
        self._render_warnings()
        if self._row_offer_ids:
            self._selected_offer_id = self._row_offer_ids[0]
            self._render_fiscal_breakdown(self._selected_offer_id)
        self._render_ev_solar_panel()
        self._render_fuel_view()
        self._render_insurance_view()
        self._render_deductible_view()
        self._render_gas_view()
        self._render_heating_view()
        self._render_telco_view()
        self._render_mortgage_view()
        self._load_profile_into_form()

    def _apply_mode_visibility(self) -> None:
        # Fuel modes
        for btn_id, active in (
            ("#btn-fuel-mode-combustion", self._fuel_mode == "combustion"),
            ("#btn-fuel-mode-ev", self._fuel_mode == "ev"),
            ("#btn-fuel-mode-nearby", self._fuel_mode == "nearby"),
        ):
            btn = self.query_one(btn_id, Button)
            btn.set_class(active, "-active")
        # Electricity modes
        is_tariffs = self._elec_mode == "tariffs"
        self.query_one("#elec-tariffs-view").set_class(not is_tariffs, "hidden")
        self.query_one("#elec-evsolar-view").set_class(is_tariffs, "hidden")
        self.query_one("#btn-elec-mode-tariffs", Button).set_class(is_tariffs, "-active")
        self.query_one("#btn-elec-mode-evsolar", Button).set_class(not is_tariffs, "-active")
        # Gas modes
        is_gas_tariff = self._gas_mode == "tariff"
        self.query_one("#gas-tariff-view").set_class(not is_gas_tariff, "hidden")
        self.query_one("#gas-heating-view").set_class(is_gas_tariff, "hidden")
        self.query_one("#btn-gas-mode-tariff", Button).set_class(is_gas_tariff, "-active")
        self.query_one("#btn-gas-mode-heating", Button).set_class(not is_gas_tariff, "-active")
        # Insurance modes
        is_ins_audit = self._ins_mode == "audit"
        self.query_one("#ins-audit-view").set_class(not is_ins_audit, "hidden")
        self.query_one("#ins-deductible-view").set_class(is_ins_audit, "hidden")
        self.query_one("#btn-ins-mode-audit", Button).set_class(is_ins_audit, "-active")
        self.query_one("#btn-ins-mode-deductible", Button).set_class(not is_ins_audit, "-active")
        # Mortgage modes
        for btn_id, active in (
            ("#btn-mort-mode-bonuses", self._mortgage_mode == "bonuses"),
            ("#btn-mort-mode-prepayment", self._mortgage_mode == "prepayment"),
            ("#btn-mort-mode-switch", self._mortgage_mode == "switch"),
        ):
            self.query_one(btn_id, Button).set_class(active, "-active")

    def _compute_vertical_savings(self) -> tuple[dict[str, Decimal], Decimal, Decimal]:
        elec_sav = Decimal("0.00")
        if self._bundle is not None:
            rep = self._bundle.output.report
            t_sav = rep.best_offer.savings_annual_eur if rep.best_offer else Decimal("0.00")
            p_sav = rep.power_recommendation.estimated_annual_savings_eur
            elec_sav = max(Decimal("0.00"), t_sav) + max(Decimal("0.00"), p_sav)
        elif "luz" in self._recent_analyses:
            elec_sav = max(
                Decimal("0.00"),
                Decimal(str(self._recent_analyses["luz"].get("estimated_annual_savings_eur", "0"))),
            )

        gas_sav = Decimal("0.00")
        if self._gas_bundle is not None and self._gas_bundle.output.best_offer is not None:
            gas_sav = max(Decimal("0.00"), self._gas_bundle.output.best_offer.savings_annual_eur)
        elif "gas" in self._recent_analyses:
            gas_sav = max(
                Decimal("0.00"),
                Decimal(str(self._recent_analyses["gas"].get("estimated_annual_savings_eur", "0"))),
            )

        ins_sav = Decimal("0.00")
        if self._insurance_bundle is not None:
            ins_sav = max(Decimal("0.00"), self._insurance_bundle.result.best_annual_savings_eur)
        elif "seguros" in self._recent_analyses:
            ins_sav = max(
                Decimal("0.00"),
                Decimal(
                    str(self._recent_analyses["seguros"].get("estimated_annual_savings_eur", "0"))
                ),
            )

        fuel_sav = Decimal("0.00")
        if self._fuel_bundle is not None and self._fuel_bundle.result.best_stop is not None:
            fuel_sav = max(
                Decimal("0.00"),
                self._fuel_bundle.result.best_stop.estimated_savings_eur,
            )
        elif "ruta" in self._recent_analyses:
            fuel_sav = max(
                Decimal("0.00"),
                Decimal(
                    str(self._recent_analyses["ruta"].get("estimated_annual_savings_eur", "0"))
                ),
            )

        telco_sav = Decimal("0.00")
        if self._telco_output is not None:
            telco_sav = max(Decimal("0.00"), self._telco_output.annual_savings_eur)
        elif "telco" in self._recent_analyses:
            telco_sav = max(
                Decimal("0.00"),
                Decimal(
                    str(self._recent_analyses["telco"].get("estimated_annual_savings_eur", "0"))
                ),
            )

        mortgage_sav = Decimal("0.00")
        if self._mortgage_result is not None:
            mortgage_sav = max(Decimal("0.00"), self._mortgage_result.estimated_annual_savings_eur)
        elif "hipoteca" in self._recent_analyses:
            mortgage_sav = max(
                Decimal("0.00"),
                Decimal(
                    str(self._recent_analyses["hipoteca"].get("estimated_annual_savings_eur", "0"))
                ),
            )

        annual_by_vertical = {
            "luz": elec_sav,
            "gas": gas_sav,
            "seguros": ins_sav,
            "telco": telco_sav,
            "hipoteca": mortgage_sav,
        }
        return annual_by_vertical, sum(annual_by_vertical.values(), Decimal("0.00")), fuel_sav

    def _render_global_summary(self) -> None:
        by_v, combined, fuel_sav = self._compute_vertical_savings()
        badge = "DEMO OFFLINE" if self._demo else "LIVE"
        pal = palette_for_theme(self.theme)
        self.query_one("#global-summary-bar", Static).update(
            f"[bold {pal.savings}]Ahorro anual: {combined:.2f}€[/bold {pal.savings}] "
            f"[{pal.text_muted}](Luz {by_v['luz']:.0f}·Gas {by_v['gas']:.0f}·"
            f"Seg {by_v['seguros']:.0f}·Tel {by_v['telco']:.0f}·Hip {by_v['hipoteca']:.0f}"
            f"|Ruta +{fuel_sav:.2f}€)[/{pal.text_muted}] · "
            f"[bold {pal.brand_gold}]\\[{badge}][/bold {pal.brand_gold}] · "
            f"[{pal.text_muted}]? Ayuda[/{pal.text_muted}]"
        )

    def _render_report_view(self) -> None:
        by_v, combined, fuel_sav = self._compute_vertical_savings()
        active_flags = {
            "luz": self._bundle is not None or "luz" in self._recent_analyses,
            "gas": self._gas_bundle is not None or "gas" in self._recent_analyses,
            "ruta": self._fuel_bundle is not None or "ruta" in self._recent_analyses,
            "telco": self._telco_output is not None or "telco" in self._recent_analyses,
            "seguros": self._insurance_bundle is not None or "seguros" in self._recent_analyses,
            "hipoteca": self._mortgage_result is not None or "hipoteca" in self._recent_analyses,
        }
        active_count = sum(1 for v in active_flags.values() if v)
        badge = self._source_badge() if active_count > 0 else "LOCAL"

        self.query_one("#report-kpi-annual", KpiCard).set_kpi(
            "Ahorro anual",
            f"{combined:.2f} EUR/año",
            "Suma fija sin mezclar ruta",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#report-kpi-route", KpiCard).set_kpi(
            "Ahorro por ruta",
            f"+{fuel_sav:.2f} EUR/viaje",
            "Estimado vs media corredor",
            role="savings",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#report-kpi-verticals", KpiCard).set_kpi(
            "Verticales",
            f"{active_count} / 6",
            "Luz·Gas·Ruta·Tel·Seg·Hip",
            role="info",
            source="LOCAL" if (not self._demo and self._recent_analyses) else badge,
            theme_name=self.theme,
        )
        self.query_one("#report-kpi-privacy", KpiCard).set_kpi(
            "Privacidad",
            "0 PII persistida",
            "SQLite local · sin nube",
            role="savings",
            source="LOCAL",
            theme_name=self.theme,
        )

        # Chart sorted descending
        ranked = sorted(by_v.items(), key=lambda kv: kv[1], reverse=True)
        chart_items: list[BarDatum] = []
        for idx, (vert_key, val) in enumerate(ranked):
            role: RoleName = (
                "winner"
                if (idx == 0 and val > 0)
                else ("brand" if (idx == 1 and val > 0) else "info")
            )
            chart_items.append(
                BarDatum(
                    label=_VERTICAL_LABELS[vert_key],
                    value=val,
                    value_label=f"{val:.2f} €/año",
                    role=role,
                )
            )
        self.query_one("#report-savings-chart", BarComparisonChart).set_data(
            "Ahorro anual estimado por vertical (excluye ahorro puntual de ruta)",
            chart_items,
            theme_name=self.theme,
        )

        table = self.query_one("#report-priorities-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Prioridad", "Vertical", "Ahorro est.", "Acción recomendada", "Fuente")
        actions_map = {
            "luz": "Revisar tarifa 2.0TD y potencia P1/P2 (tecla 3)",
            "gas": "Comparar TUR BOE y calefacción (tecla 4)",
            "seguros": "Revisar prima, preaviso art. 22 y franquicia (tecla 6)",
            "telco": "Evaluar cambio y penalización de permanencia (tecla 5)",
            "hipoteca": "Optimizar bonificaciones y amortización BdE (tecla 7)",
        }
        src_lbl = "DEMO" if self._demo else ("SQLite" if self._recent_analyses else "Sin datos")
        for idx, (vert_key, val) in enumerate(ranked, start=1):
            table.add_row(
                f"#{idx}",
                _VERTICAL_LABELS[vert_key],
                f"{val:.2f} €/año",
                actions_map[vert_key],
                src_lbl if active_flags[vert_key] else "Pendiente",
            )
        if active_flags["ruta"]:
            table.add_row(
                "Viaje",
                "Ruta",
                f"+{fuel_sav:.2f} €/viaje",
                "Revisar paradas óptimas, peajes y QR Maps (tecla 2)",
                src_lbl,
            )

        banner = self.query_one("#report-status-banner", StatusBanner)
        if self._demo:
            banner.set_status(
                "MODO DEMO OFFLINE",
                "Datos sintéticos 100% locales. Pulsa Ctrl+K para navegar o 't' para tema claro.",
                role="brand",
                theme_name=self.theme,
            )
        elif active_count == 0:
            banner.set_status(
                "Sin análisis locales todavía",
                "Pulsa 'd' para cargar el modo demo o ejecuta un análisis CLI en este equipo.",
                role="warning",
                theme_name=self.theme,
            )
        else:
            banner.set_status(
                "Resumen local actualizado",
                f"{active_count} de 6 verticales disponibles desde sesión o SQLite (0 PII).",
                role="savings",
                theme_name=self.theme,
            )

    def _render_kpis(self) -> None:
        if self._bundle is None:
            self.query_one("#kpi-annual-spend", KpiCard).set_kpi(
                "Gasto anual actual",
                "—",
                "Ejecuta 'peseta luz' o 'd' demo",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#kpi-best-offer", KpiCard).set_kpi(
                "Mejor oferta",
                "—",
                "",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#kpi-savings", KpiCard).set_kpi(
                "Ahorro potencial anual",
                "—",
                "",
                role="savings",
                theme_name=self.theme,
            )
            self.query_one("#kpi-power", KpiCard).set_kpi(
                "Potencia contratada",
                "—",
                "",
                role="info",
                theme_name=self.theme,
            )
            return

        out = self._bundle.output
        report = out.report
        proj_tag = " (proy.)" if out.is_annual_projection else ""
        badge = self._source_badge(degraded=out.degraded_mode)

        self.query_one("#kpi-annual-spend", KpiCard).set_kpi(
            f"Gasto anual actual{proj_tag}",
            f"{report.baseline_annualized_eur:.2f} EUR/año",
            f"Periodo ({out.billing_days}d): {report.baseline_total_eur:.2f} EUR",
            role="info",
            source=badge,
            theme_name=self.theme,
        )

        if report.best_offer is not None:
            best = report.best_offer
            self.query_one("#kpi-best-offer", KpiCard).set_kpi(
                "Mejor oferta",
                f"{best.marketer} ({best.annualized_eur:.0f}€)",
                f"{best.tariff_name} · {_MODE_LABELS[best.mode]}",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            tariff_savings = best.savings_annual_eur
        else:
            self.query_one("#kpi-best-offer", KpiCard).set_kpi(
                "Mejor oferta",
                "Sin ofertas",
                "",
                role="warning",
                source=badge,
                theme_name=self.theme,
            )
            tariff_savings = report.power_recommendation.estimated_annual_savings_eur

        power = report.power_recommendation
        total_potential = tariff_savings + max(power.estimated_annual_savings_eur, Decimal("0"))
        self.query_one("#kpi-savings", KpiCard).set_kpi(
            f"Ahorro potencial{proj_tag}",
            f"{total_potential:.2f} EUR/año",
            f"Tarifa {tariff_savings:.2f} + Pot {power.estimated_annual_savings_eur:.2f}",
            role="savings",
            source=badge,
            theme_name=self.theme,
        )

        conf_label = (
            "EXACTA (Maxímetro)" if power.confidence == "exact" else "ORIENTATIVA (sin max.)"
        )
        self.query_one("#kpi-power", KpiCard).set_kpi(
            "Potencia contratada",
            f"{power.current_p1_kw}/{power.current_p2_kw} -> "
            f"{power.recommended_p1_kw}/{power.recommended_p2_kw} kW",
            conf_label,
            role="savings" if power.confidence == "exact" else "warning",
            source=badge,
            theme_name=self.theme,
        )

    def _populate_table(self) -> None:
        table: DataTable[str] = self.query_one("#tariffs-table", DataTable)
        table.clear(columns=True)
        table.add_columns(
            "#",
            "Comercializadora",
            "Tarifa",
            "Modalidad",
            "Periodo (EUR)",
            "Anual (EUR)",
            "Ahorro/año (EUR)",
        )
        self._row_offer_ids = []
        if self._bundle is None:
            return
        for item in self._bundle.output.report.comparisons:
            self._row_offer_ids.append(item.offer_id)
            table.add_row(
                str(item.rank),
                item.marketer,
                item.tariff_name,
                _MODE_LABELS[item.mode],
                f"{item.simulated_total_eur:.2f}",
                f"{item.annualized_eur:.2f}",
                f"{item.savings_annual_eur:+.2f}",
                key=item.offer_id,
            )

    def _render_fiscal_breakdown(self, offer_id: str) -> None:
        assert self._bundle is not None
        sim = self._bundle.simulations_by_offer.get(offer_id)
        widget = self.query_one("#fiscal-breakdown", Static)
        if sim is None:
            widget.update("Sin desglose disponible para la oferta seleccionada.")
            return
        pal = palette_for_theme(self.theme)
        lines = [
            f"[bold {pal.brand_gold}]Desglose fiscal — {sim.marketer} ({sim.tariff_name})[/]",
            f"Periodo: {sim.start_date.isoformat()} .. {sim.end_date.isoformat()} "
            f"({sim.billing_days} días · {_format_territory_label(sim.territory)})",
            f"Potencia: {sim.power_eur:.2f} EUR  |  Energía ({sim.total_kwh:.2f} kWh): "
            f"{sim.energy_eur:.2f} EUR",
            f"Financ. Bono Social: {sim.bono_social_financing_eur:.2f} EUR  |  "
            f"Dto. Bono Social: -{sim.bono_social_discount_eur:.2f} EUR",
            f"IEE: {sim.iee_eur:.2f} EUR  |  Alquiler contador: {sim.meter_rental_eur:.2f} EUR  |  "
            f"IVA/IGIC/IPSI: {sim.vat_eur:.2f} EUR",
            f"[bold]Total periodo: {sim.total_eur:.2f} EUR[/bold]  "
            f"([{pal.text_muted}]Anualizado: {sim.annualized_eur:.2f} EUR[/{pal.text_muted}])",
        ]
        if self._detailed_breakdown:
            lines.append("\n[bold]Subperiodos fiscales:[/bold]")
            for sub in sim.subperiods:
                lines.append(
                    f"• {sub.start_date}..{sub.end_date} ({sub.days}/{sub.days_in_year}d): "
                    f"IEE={sub.iee_rate:.4%}, Imp={sub.vat_rate:.0%}, "
                    f"Subtotal={sub.subtotal_eur:.2f} EUR"
                )
        else:
            lines.append(
                f"\n[{pal.text_muted}]Pulsa 'r' para ver el detalle por "
                f"subperiodo fiscal.[/{pal.text_muted}]"
            )
        widget.update("\n".join(lines))

    def _render_warnings(self) -> None:
        pal = palette_for_theme(self.theme)
        if self._bundle is None:
            self.query_one("#fiscal-breakdown", Static).update(
                "Sin simulación eléctrica cargada en esta sesión."
            )
            self.query_one("#warnings-panel", Static).update(
                "Usa 'peseta --demo' o 'peseta luz <QR/PDF/CSV>'."
            )
            return
        out = self._bundle.output
        lines = [f"[bold {pal.warning}]Avisos y supuestos[/bold {pal.warning}]"]
        if out.projection_note:
            lines.append(f"• [{pal.warning}]{out.projection_note}[/{pal.warning}]")
        for warning in out.warnings:
            lines.append(f"• [{pal.warning}]{warning}[/{pal.warning}]")
        for assumption in out.assumptions:
            lines.append(f"• [{pal.text_muted}]{assumption}[/{pal.text_muted}]")
        lines.append(f"\n[{pal.text_muted}]Fuente: {out.source}[/{pal.text_muted}]")
        self.query_one("#warnings-panel", Static).update("\n".join(lines))

    def _render_ev_solar_panel(self) -> None:
        chart = self.query_one("#elec-ev-solar-chart", BarComparisonChart)
        detail = self.query_one("#elec-ev-solar-detail", Static)
        pal = palette_for_theme(self.theme)
        ev_sim = self._bundle.output.ev_charging_simulation if self._bundle else None
        solar_sim = self._bundle.output.solar_simulation if self._bundle else None

        items: list[BarDatum] = []
        lines: list[str] = [
            f"[bold {pal.brand_gold}]Carga EV nocturna P3 y Autoconsumo Solar CTE[/]"
        ]

        if ev_sim is not None:
            items.extend(
                [
                    BarDatum(
                        "Casa P3 (EV)",
                        ev_sim.home_p3_eur_per_100km,
                        f"{ev_sim.home_p3_eur_per_100km:.2f} €/100",
                        "winner",
                    ),
                    BarDatum(
                        "Carga rápida DC",
                        ev_sim.public_fast_eur_per_100km,
                        f"{ev_sim.public_fast_eur_per_100km:.2f} €/100",
                        "warning",
                    ),
                    BarDatum(
                        "Gasolina eq.",
                        ev_sim.gasoline_eur_per_100km,
                        f"{ev_sim.gasoline_eur_per_100km:.2f} €/100",
                        "error",
                    ),
                ]
            )
            p2_txt = (
                "Cabe en P2 actual"
                if ev_sim.fits_current_p2
                else (
                    f"Subir P2 a {ev_sim.recommended_p2_kw} kW "
                    f"(+{ev_sim.p2_upgrade_annual_cost_eur:.2f} €/año)"
                )
            )
            lines.append(
                f"• [bold]EV P3:[/bold] {ev_sim.monthly_ev_kwh:.0f} kWh/mes · "
                f"P2 proyectado {ev_sim.projected_max_p2_kw:.2f} kW ({p2_txt}) · "
                f"P1 intacto (+{ev_sim.p1_impact_kw:.2f} kW)"
            )
            lines.append(
                f"• Ahorro EV anual: {ev_sim.annual_savings_vs_public_eur:.2f} € vs pública · "
                f"{ev_sim.annual_savings_vs_gasoline_eur:.2f} € vs gasolina"
            )
        else:
            lines.append(
                f"[{pal.text_muted}]• Sin simulación EV activa. Indica km/mes y "
                f"pulsa Simular EV/Solar.[/{pal.text_muted}]"
            )

        if solar_sim is not None:
            pb_txt = (
                f"{solar_sim.payback_years:.1f} años"
                if solar_sim.payback_years is not None
                else "n/d"
            )
            items.append(
                BarDatum(
                    "Ahorro Solar",
                    solar_sim.annual_savings_eur,
                    f"{solar_sim.annual_savings_eur:.0f} €/año",
                    "brand",
                )
            )
            lines.append(
                f"• [bold]Solar CTE ({solar_sim.installed_kwp} kWp, "
                f"zona {solar_sim.solar_zone}):[/bold] "
                f"autoconsumo {solar_sim.self_consumption_pct:.1f}% · "
                f"cobertura {solar_sim.solar_coverage_pct:.1f}% · "
                f"ahorro {solar_sim.annual_savings_eur:.2f} €/año · payback {pb_txt}"
            )
        else:
            lines.append(
                f"[{pal.text_muted}]• Sin simulación Solar CTE activa. Carga un CSV "
                f"horario y pulsa Simular EV/Solar.[/{pal.text_muted}]"
            )

        chart.set_data("Comparativa EV (€/100 km) y Solar CTE", items, theme_name=self.theme)
        detail.update("\n".join(lines))

    def _render_fuel_view(self) -> None:
        if self._fuel_mode == "ev":
            self._render_ev_route_view()
            return
        if self._fuel_mode == "nearby":
            self._render_nearby_fuel_view()
            return

        table: DataTable[str] = self.query_one("#fuel-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Est.", "Estación", "Municipio", "€/L", "Km", "Desvío", "Neto")
        self._fuel_rows_by_id = {}
        banner = self.query_one("#fuel-status-banner", StatusBanner)
        spark = self.query_one("#fuel-trend-sparkline", SparklineTrend)

        if self._fuel_bundle is None:
            self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
                "Ruta", "—", "Pulsa 'd' demo o calcula ruta", role="info", theme_name=self.theme
            )
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                "Coste neto", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Desvío", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#fuel-stop-detail", Static).update(
                "Sin ruta de carburantes cargada en esta sesión."
            )
            self.query_one("#fuel-qr-panel", Static).update(
                "Usa 'peseta --demo' para ver la ruta demo."
            )
            spark.set_series("Tendencia 30d gasolineras", [], theme_name=self.theme)
            banner.set_status(
                "Ruta lista",
                "Acepta ciudades, enlaces Google Maps y paradas --pasando-por.",
                role="info",
                theme_name=self.theme,
            )
            return

        res = self._fuel_bundle.result
        badge = self._source_badge(degraded=res.degraded_mode)
        brand_tag = f" · {res.brand_filter_applied}" if res.brand_filter_applied else ""
        toll_tag = (
            " · Sin peajes" if res.avoid_tolls else (" · Con peaje" if res.has_toll is True else "")
        )
        if res.tank_capacity_l is not None:
            meta_line = (
                f"{res.base_distance_km} km · Dep. {res.tank_capacity_l:.0f} L "
                f"({res.stops_required} par.){brand_tag}{toll_tag}"
            )
        else:
            meta_line = f"{res.base_distance_km} km · {res.liters_to_refuel} L{brand_tag}{toll_tag}"
        self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
            f"Ruta ({res.fuel_type})",
            self._fuel_bundle.scenario_label,
            meta_line,
            role="brand",
            source=badge,
            theme_name=self.theme,
        )

        if res.is_multistop:
            net_txt = (
                f"{res.total_trip_net_cost_eur:.2f} EUR"
                if res.total_trip_net_cost_eur is not None
                else "—"
            )
            sav_txt = (
                f"{res.total_estimated_savings_eur:+.2f} EUR"
                if res.total_estimated_savings_eur is not None
                else "—"
            )
            avg_txt = (
                f"{res.corridor_avg_price_eur_l:.3f} €/L"
                if res.corridor_avg_price_eur_l is not None
                else "—"
            )
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                f"Itinerario ({res.stops_required} par.)",
                net_txt,
                f"{res.total_liters_filled:.1f} L · lleg. ~{res.final_fuel_pct:.0f}%",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro vs media",
                sav_txt,
                f"Media corredor: {avg_txt}",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            total_ext_km = sum((s.extra_km for s in res.stops), Decimal("0"))
            total_ext_min = sum((s.extra_min for s in res.stops), Decimal("0"))
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Desvío total",
                f"+{total_ext_km:.1f} km / +{total_ext_min:.1f} min",
                "Combustible desvío incluido",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
        elif res.stops_required == 0 and res.tank_capacity_l is not None:
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                "0 paradas necesarias",
                f"Llegada ~{res.final_fuel_pct:.1f}%",
                "Opciones abajo si quieres echar",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro", "0.00 EUR", "", role="savings", source=badge, theme_name=self.theme
            )
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Desvío", "0.0 km", "", role="info", source=badge, theme_name=self.theme
            )
        elif res.best_stop is not None:
            best = res.best_stop
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                "Coste neto óptimo",
                f"{best.net_cost_eur:.2f} EUR",
                f"{best.rotulo} ({best.price_eur_l:.3f} €/L)",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            avg_txt = (
                f"{res.corridor_avg_price_eur_l:.3f} €/L"
                if res.corridor_avg_price_eur_l is not None
                else "—"
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro vs media",
                f"{best.estimated_savings_eur:+.2f} EUR",
                f"Media corredor: {avg_txt}",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Desvío real",
                f"+{best.extra_km:.1f} km / +{best.extra_min:.1f} min",
                f"Comb. desvío: {best.detour_fuel_l:.3f} L",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
        else:
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                "Coste neto", "Sin parada", "", role="warning", source=badge, theme_name=self.theme
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro", "0.00 EUR", "", role="info", source=badge, theme_name=self.theme
            )
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Desvío", "—", "", role="info", source=badge, theme_name=self.theme
            )

        ranked_ids = {stop.station_id for stop in res.stops}
        for stop in res.stops:
            if res.is_multistop:
                status = f"P{stop.rank} ({stop.liters_filled:.0f}L)"
            elif stop.rank == 1:
                status = "#1 OPT."
            elif stop.extra_km >= Decimal("5.0"):
                status = f"#{stop.rank} PENAL."
            else:
                status = f"#{stop.rank} OK"
            self._fuel_rows_by_id[stop.station_id] = (status, stop, None)
            table.add_row(
                status,
                _fit_text(stop.rotulo, 18),
                _fit_text(stop.municipality, 14),
                f"{stop.price_eur_l:.3f}",
                f"{stop.distance_from_origin_km:.1f}",
                f"+{stop.extra_km:.1f}/{stop.extra_min:.1f}m",
                f"{stop.net_cost_eur:.2f}€",
                key=stop.station_id,
            )

        for cand in self._fuel_bundle.all_candidates:
            if cand.station_id in ranked_ids:
                continue
            status = "FUERA"
            self._fuel_rows_by_id[cand.station_id] = (status, None, cand)
            table.add_row(
                status,
                _fit_text(cand.rotulo, 18),
                _fit_text(cand.municipality, 14),
                f"{cand.price_eur_l:.3f}",
                f"{cand.distance_from_origin_km:.1f}",
                f"+{cand.extra_km:.1f}km",
                "Rango",
                key=cand.station_id,
            )

        # Tendencia 30d desde SQLite o serie sintética demo etiquetada
        if self._demo:
            spark.set_series(
                "Tendencia 30d combustible (DEMO)",
                _DEMO_FUEL_TREND_30D,
                summary="Bajando -0.080 €/L en 30d (serie sintética demo)",
                role="savings",
                theme_name=self.theme,
            )
        elif res.best_stop is not None:
            hist_vals: list[Decimal] = []
            try:
                hist_map = LocalDatabase().get_fuel_price_history(
                    [res.best_stop.station_id], res.fuel_type
                )
                hist_vals = [price for _d, price in hist_map.get(res.best_stop.station_id, [])]
            except (OSError, sqlite3.Error):
                hist_vals = []
            if len(hist_vals) >= 2:
                delta = hist_vals[-1] - hist_vals[0]
                spark.set_series(
                    f"Tendencia {len(hist_vals)}d ({res.best_stop.rotulo})",
                    hist_vals,
                    summary=f"Variación acumulada: {delta:+.3f} €/L (SQLite local)",
                    role="savings" if delta <= 0 else "warning",
                    theme_name=self.theme,
                )
            else:
                spark.set_series(
                    "Tendencia 30d (SQLite)",
                    [],
                    summary="Se completará automáticamente con cada consulta diaria.",
                    theme_name=self.theme,
                )
        else:
            spark.set_series("Tendencia 30d", [], theme_name=self.theme)

        if res.degraded_mode:
            banner.set_status(
                "MODO DEGRADADO",
                "Se usó caché o estimación local por indisponibilidad temporal de red.",
                role="warning",
                theme_name=self.theme,
            )
        elif res.avoid_tolls:
            banner.set_status(
                "Peajes evitados",
                "Itinerario y enlaces Maps generados con avoid=tolls.",
                role="savings",
                theme_name=self.theme,
            )
        else:
            banner.set_status(
                "Ruta optimizada",
                "Usa --pasando-por para paradas intermedias y 'm' para QR Maps completo.",
                role="info",
                theme_name=self.theme,
            )

        first_key = next(iter(self._fuel_rows_by_id), None)
        if first_key is not None:
            self._render_fuel_stop_detail(first_key)

    def _render_ev_route_view(self) -> None:
        table: DataTable[str] = self.query_one("#fuel-table", DataTable)
        table.clear(columns=True)
        table.add_columns("#", "Cargador", "Operador", "€/kWh", "kW", "Min.", "Coste")
        self._fuel_rows_by_id = {}
        if self._ev_route_bundle is None and self._demo:
            self._ev_route_bundle = run_ev_route_optimization(demo=True)
        if self._ev_route_bundle is None:
            self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
                "Ruta EV", "—", "Pulsa Calcular o modo demo", role="info", theme_name=self.theme
            )
            self.query_one("#fuel-stop-detail", Static).update("Sin ruta EV cargada.")
            return
        res = self._ev_route_bundle.result
        badge = self._source_badge(degraded=res.degraded_mode)
        self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
            "Ruta EV",
            self._ev_route_bundle.scenario_label,
            f"{res.base_distance_km} km · {res.bateria_kwh:.0f} kWh · {res.stops_required} par.",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
            "Coste total EV",
            f"{res.total_net_cost_eur:.2f} EUR",
            f"{res.total_energy_added_kwh:.1f} kWh cargados",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
            "Tiempo recarga",
            f"{res.total_charging_min:.0f} min",
            f"Llegada SoC ~{res.final_destination_soc_pct:.0f}%",
            role="savings",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
            "Desvío EV",
            f"+{res.total_detour_km:.1f} km / +{res.total_detour_min:.0f} min",
            "Sin peajes" if res.avoid_tolls else "Peajes permitidos",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        for st in res.stops:
            table.add_row(
                f"#{st.rank}",
                _fit_text(st.name, 18),
                _fit_text(st.operator, 12),
                f"{st.price_eur_kwh:.3f}",
                f"{st.effective_power_kw:.0f}",
                f"{st.charging_min:.0f}",
                f"{st.net_cost_eur:.2f}€",
                key=st.charger_id,
            )
        self.query_one("#fuel-stop-detail", Static).update(
            f"Google Maps: {res.google_maps_itinerary_url}\n"
            f"Apple Maps:  {res.apple_maps_itinerary_url}"
        )
        self._active_qr_title = "QR Ruta EV"
        self._active_qr_text = self._ev_route_bundle.qr_unicode
        self.query_one("#fuel-qr-panel", Static).update(
            self._ev_route_bundle.qr_unicode or "QR no disponible."
        )
        self.query_one("#fuel-trend-sparkline", SparklineTrend).set_series(
            "Energía por parada EV",
            [s.energy_added_kwh for s in res.stops],
            summary=f"{res.total_energy_added_kwh:.1f} kWh totales en ruta",
            role="info",
            theme_name=self.theme,
        )
        self.query_one("#fuel-status-banner", StatusBanner).set_status(
            "Ruta EV lista",
            "Incluye curva de carga DC y margen de llegada configurado.",
            role="savings",
            theme_name=self.theme,
        )

    def _render_nearby_fuel_view(self) -> None:
        table: DataTable[str] = self.query_one("#fuel-table", DataTable)
        table.clear(columns=True)
        table.add_columns("#", "Estación", "Municipio", "€/L", "Dist.", "Tend.", "Neto")
        self._fuel_rows_by_id = {}
        if self._nearby_bundle is None and self._demo:
            self._nearby_bundle = run_nearby_fuel(demo=True)
        if self._nearby_bundle is None:
            self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
                "Cerca",
                "—",
                "Indica ciudad en Origen y pulsa Calcular",
                role="info",
                theme_name=self.theme,
            )
            return
        res = self._nearby_bundle.result
        badge = self._source_badge(degraded=res.degraded_mode)
        self.query_one("#fuel-kpi-route", KpiCard).set_kpi(
            f"Cerca ({res.fuel_type})",
            res.location.label or "Ubicación",
            f"Radio {res.radius_km:.0f} km · {res.candidate_count} est.",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        if res.best_stop is not None:
            best = res.best_stop
            self.query_one("#fuel-kpi-cost", KpiCard).set_kpi(
                "Mejor gasolinera",
                f"{best.price_eur_l:.3f} €/L",
                best.rotulo,
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#fuel-kpi-savings", KpiCard).set_kpi(
                "Ahorro vs media",
                f"{best.estimated_savings_eur:+.2f} EUR",
                f"Media zona: {res.area_avg_price_eur_l:.3f} €/L"
                if res.area_avg_price_eur_l
                else "",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#fuel-kpi-detour", KpiCard).set_kpi(
                "Distancia",
                f"{best.distance_straight_km:.1f} km",
                f"Desvío +{best.extra_km:.1f} km",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
        for st in res.stops:
            trend_lbl = st.price_trend.label if st.price_trend is not None else "—"
            table.add_row(
                f"#{st.rank}",
                _fit_text(st.rotulo, 18),
                _fit_text(st.municipality, 14),
                f"{st.price_eur_l:.3f}",
                f"{st.distance_straight_km:.1f}km",
                _fit_text(trend_lbl, 8),
                f"{st.net_cost_eur:.2f}€",
                key=st.station_id,
            )
        self._active_qr_title = f"QR Cerca — {res.location.label or 'Ubicación'}"
        self._active_qr_text = self._nearby_bundle.qr_unicode
        self.query_one("#fuel-qr-panel", Static).update(
            self._nearby_bundle.qr_unicode or "QR no disponible."
        )
        self.query_one("#fuel-trend-sparkline", SparklineTrend).set_series(
            "Tendencia 30d zona (DEMO)" if self._demo else "Tendencia 30d zona",
            _DEMO_FUEL_TREND_30D if self._demo else [],
            summary="Serie sintética demo" if self._demo else "Histórico local de 30 días.",
            role="savings" if self._demo else "info",
            theme_name=self.theme,
        )

    def _render_fuel_stop_detail(self, station_id: str) -> None:
        if self._fuel_bundle is None or station_id not in self._fuel_rows_by_id:
            return
        res = self._fuel_bundle.result
        status, stop, cand = self._fuel_rows_by_id[station_id]
        detail_widget = self.query_one("#fuel-stop-detail", Static)
        qr_widget = self.query_one("#fuel-qr-panel", Static)
        pal = palette_for_theme(self.theme)

        if stop is not None:
            fill_line = (
                f"Repostaje: {stop.liters_filled:.1f} L "
                f"({stop.arrival_fuel_pct:.0f}%->{stop.departure_fuel_pct:.0f}%) · "
                if stop.liters_filled is not None and stop.arrival_fuel_pct is not None
                else ""
            )
            qr_url = (
                res.google_maps_itinerary_url
                if res.is_multistop and res.google_maps_itinerary_url
                else stop.google_maps_url
            )
            apple_url = (
                res.apple_maps_itinerary_url
                if res.is_multistop and res.apple_maps_itinerary_url
                else stop.apple_maps_url
            )
            if res.is_multistop:
                cost_line = (
                    f"{fill_line}Combustible (incl. desvío {stop.detour_fuel_l:.3f} L): "
                    f"{stop.refuel_cost_eur:.2f} EUR"
                    + (
                        f" + Tiempo: {stop.time_penalty_eur:.2f} EUR"
                        if stop.time_penalty_eur > Decimal("0")
                        else ""
                    )
                    + f" = [bold]{stop.net_cost_eur:.2f} EUR[/bold]"
                )
            else:
                cost_line = (
                    f"{fill_line}Combustible: {stop.refuel_cost_eur:.2f} EUR + Desvío "
                    f"({stop.detour_fuel_l:.3f} L): {stop.detour_fuel_cost_eur:.2f} EUR = "
                    f"[bold]{stop.net_cost_eur:.2f} EUR[/bold]"
                )
            detail_lines = [
                f"[bold {pal.brand_gold}]{stop.rotulo}[/bold {pal.brand_gold}] ({status})",
                f"{stop.address} · {stop.municipality} ({stop.province}) · {stop.schedule}",
                cost_line,
                f"Ahorro estimado frente a media: "
                f"[bold {pal.savings}]{stop.estimated_savings_eur:+.2f} EUR[/bold {pal.savings}]",
                f"Google Maps: {qr_url}",
                f"Apple Maps:  {apple_url}",
            ]
            for warn in res.warnings:
                detail_lines.append(f"[{pal.warning}]• {warn}[/{pal.warning}]")
            detail_widget.update("\n".join(detail_lines))

            qr_text = render_qr_unicode(qr_url)
            self._active_qr_title = (
                f"QR Maps — Itinerario ({res.stops_required} paradas)"
                if res.is_multistop
                else f"QR Maps — {stop.rotulo}"
            )
            self._active_qr_text = qr_text
            qr_widget.update(
                f"[bold {pal.info}]QR Maps[/bold {pal.info}] "
                f"[{pal.text_muted}](tecla 'm' = QR completo)[/{pal.text_muted}]\n{qr_text}"
            )
            return

        if cand is not None:
            safe_km = (
                (res.remaining_range_km * Decimal("0.90")).quantize(Decimal("0.1"))
                if res.remaining_range_km is not None
                else None
            )
            detail_widget.update(
                f"[bold {pal.error}]{cand.rotulo}[/bold {pal.error}] ({status} — DESCARTADA)\n"
                f"{cand.address} · {cand.municipality} ({cand.province})\n"
                f"Distancia desde origen: {cand.distance_from_origin_km:.1f} km "
                f"(límite seguro 90% autonomía: {safe_km} km).\n"
                "Descartada automáticamente para evitar quedarte sin combustible."
            )
            best_url = res.best_stop.google_maps_url if res.best_stop else ""
            if best_url and res.best_stop is not None:
                qr_text = render_qr_unicode(best_url)
                self._active_qr_title = f"QR Parada óptima ({res.best_stop.rotulo})"
                self._active_qr_text = qr_text
                qr_widget.update(
                    f"[bold {pal.info}]QR Parada óptima ({res.best_stop.rotulo})[/bold {pal.info}] "
                    f"[{pal.text_muted}](tecla 'm' = QR completo)[/{pal.text_muted}]\n{qr_text}"
                )
            else:
                self._active_qr_title = None
                self._active_qr_text = None
                qr_widget.update("Sin parada válida para generar QR.")

    def _render_insurance_view(self) -> None:
        table: DataTable[str] = self.query_one("#insurance-table", DataTable)
        table.clear(columns=True)
        table.add_columns(
            "Pos.",
            "Aseguradora",
            "Producto",
            "Prima/año",
            "Ahorro/año",
            "Franquicia",
            "Estado cobertura",
        )
        self._insurance_rows_by_id = {}

        if self._insurance_bundle is None:
            if self._renewal_result is not None:
                self._render_renewal_view()
                return
            if self._cancellation_result is not None:
                self._render_cancellation_view()
                return
            self.query_one("#ins-kpi-current", KpiCard).set_kpi(
                "Póliza actual",
                "—",
                "Ejecuta 'peseta seguros' o 'd'",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#ins-kpi-best", KpiCard).set_kpi(
                "Mejor presupuesto", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#ins-kpi-savings", KpiCard).set_kpi(
                "Ahorro potencial", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#ins-kpi-deadline", KpiCard).set_kpi(
                "Preaviso art. 22 LCS", "—", "", role="warning", theme_name=self.theme
            )
            self.query_one("#ins-detail-panel", Static).update(
                "Sin auditoría de seguros cargada en esta sesión."
            )
            self.query_one("#ins-exclusions-panel", Static).update(
                "Usa 'peseta --demo' para explorar la auditoría de pólizas offline."
            )
            return

        res = self._insurance_bundle.result
        curr = res.current_policy.particular_conditions
        deadlines = res.legal_deadlines
        badge = self._source_badge()

        self.query_one("#ins-kpi-current", KpiCard).set_kpi(
            f"Prima actual ({res.line_of_business})",
            f"{curr.annual_premium_eur.value:.2f} EUR/año",
            f"{curr.insurer} (pág. {curr.annual_premium_eur.page_number})",
            role="info",
            source=badge,
            theme_name=self.theme,
        )

        if res.best_quote is not None:
            best = res.best_quote
            trap_note = " · ALERTA COBERTURA" if best.has_coverage_trap else " · Equivalente"
            self.query_one("#ins-kpi-best", KpiCard).set_kpi(
                "Mejor presupuesto",
                f"{best.insurer} ({best.annual_premium_eur:.0f}€)",
                f"{best.product_name}{trap_note}",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#ins-kpi-savings", KpiCard).set_kpi(
                "Ahorro bruto máx.",
                f"{res.best_annual_savings_eur:+.2f} EUR/año",
                f"Oferta #{best.rank} vs actual",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
        else:
            self.query_one("#ins-kpi-best", KpiCard).set_kpi(
                "Mejor presupuesto", "—", "", role="info", source=badge, theme_name=self.theme
            )
            self.query_one("#ins-kpi-savings", KpiCard).set_kpi(
                "Ahorro bruto máx.",
                "0.00 EUR/año",
                "",
                role="info",
                source=badge,
                theme_name=self.theme,
            )

        status_es = _DEADLINE_STATUS_ES.get(deadlines.status, deadlines.status)
        self.query_one("#ins-kpi-deadline", KpiCard).set_kpi(
            f"Preaviso ({status_es})",
            f"{deadlines.policyholder_cancel_deadline.isoformat()}",
            f"{deadlines.days_until_cancel_deadline}d · Art. 22 LCS",
            role="error" if deadlines.status != "SAFE" else "savings",
            source=badge,
            theme_name=self.theme,
        )

        curr_ded = (
            f"{curr.general_deductible_eur.value:.2f} EUR"
            if curr.general_deductible_eur is not None
            else "—"
        )
        self._insurance_rows_by_id["current"] = None
        table.add_row(
            "ACTUAL",
            curr.insurer,
            curr.product_name,
            f"{curr.annual_premium_eur.value:.2f} EUR",
            "0.00 EUR",
            curr_ded,
            "Póliza vigente",
            key="current",
        )

        for item in res.comparisons:
            ded_str = (
                f"{item.general_deductible_eur:.2f} EUR"
                if item.general_deductible_eur is not None
                else "—"
            )
            state = "TRAMPA COBERTURA" if item.has_coverage_trap else "EQUIVALENTE"
            self._insurance_rows_by_id[item.quote_id] = item
            table.add_row(
                f"#{item.rank}",
                item.insurer,
                item.product_name,
                f"{item.annual_premium_eur:.2f} EUR",
                f"{item.annual_savings_eur:+.2f} EUR",
                ded_str,
                state,
                key=item.quote_id,
            )

        initial_key = res.comparisons[0].quote_id if res.comparisons else "current"
        self._render_insurance_row_detail(initial_key)

    def _render_deductible_view(self) -> None:
        table = self.query_one("#ded-table", DataTable)
        table.clear(columns=True)
        banner = self.query_one("#ded-value-banner", StatusBanner)
        verdict = self.query_one("#ded-verdict-panel", Static)
        res = self._deductible_result
        if res is None:
            self.query_one("#ded-kpi-savings", KpiCard).set_kpi(
                "Ahorro anual", "—", "Pulsa Calcular", role="info", theme_name=self.theme
            )
            self.query_one("#ded-kpi-breakeven", KpiCard).set_kpi(
                "Punto equilibrio", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#ded-kpi-maxclaims", KpiCard).set_kpi(
                "Partes máx. 5a", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#ded-kpi-value-pct", KpiCard).set_kpi(
                "Prima / Valor", "—", "", role="info", theme_name=self.theme
            )
            banner.set_status(
                "Franquicia vs Todo Riesgo",
                "Introduce tus primas y pulsa Calcular.",
                role="info",
                theme_name=self.theme,
            )
            verdict.update("Sin análisis de franquicia cargado.")
            return

        badge = self._source_badge()
        self.query_one("#ded-kpi-savings", KpiCard).set_kpi(
            "Ahorro franq.",
            f"{res.annual_savings_deductible_vs_comprehensive_eur:.2f} EUR/año",
            f"TR {res.comprehensive_premium_eur:.0f}€ vs {res.deductible_premium_eur:.0f}€",
            role="savings" if res.annual_savings_deductible_vs_comprehensive_eur > 0 else "warning",
            source=badge,
            theme_name=self.theme,
        )
        be_txt = (
            f"{res.break_even_months_no_claim} meses"
            if res.break_even_months_no_claim is not None
            else "n/d"
        )
        self.query_one("#ded-kpi-breakeven", KpiCard).set_kpi(
            "Equilibrio",
            be_txt,
            f"Franquicia {res.deductible_amount_eur:.0f}€",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        mc_txt = (
            f"{res.max_claims_5y_before_loss:.2f}"
            if res.max_claims_5y_before_loss is not None
            else "n/d"
        )
        self.query_one("#ded-kpi-maxclaims", KpiCard).set_kpi(
            "Partes 5 años",
            mc_txt,
            "Máx. antes de perder",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        vp_txt = (
            f"{res.comprehensive_pct_of_value:.1f}%"
            if res.comprehensive_pct_of_value is not None
            else "n/d"
        )
        self.query_one("#ded-kpi-value-pct", KpiCard).set_kpi(
            "TR / Venal",
            vp_txt,
            "Umbral alerta: 12.0%",
            role="error" if res.high_premium_to_value_alert else "savings",
            source=badge,
            theme_name=self.theme,
        )

        if res.high_premium_to_value_alert:
            banner.set_status(
                "ALERTA VALOR VENAL (>12%)",
                f"La prima TR ({res.comprehensive_pct_of_value:.1f}%) supera el 12% "
                "del valor venal; evalúa franquicia o terceros.",
                role="warning",
                theme_name=self.theme,
            )
        else:
            banner.set_status(
                "Ratio prima/valor en rango",
                "Compara los escenarios 1 / 3 / 5 años con 0 / 1 / 2 partes culpables.",
                role="savings",
                theme_name=self.theme,
            )

        table.add_columns(
            "Horizonte",
            "Partes",
            "Todo Riesgo",
            "Con Franquicia",
            "Terceros",
            "Ahorro vs TR",
            "Ganador",
        )
        for row in res.scenarios:
            tp_txt = (
                f"{row.third_party_premium_only_eur:.2f} €"
                if row.third_party_premium_only_eur is not None
                else "—"
            )
            win = (
                "Franquicia"
                if row.cheaper_comprehensive_option == "franquicia"
                else (
                    "Todo Riesgo" if row.cheaper_comprehensive_option == "todo_riesgo" else "Empate"
                )
            )
            table.add_row(
                f"{row.horizon_years} año(s)",
                str(row.at_fault_claims),
                f"{row.comprehensive_total_eur:.2f} €",
                f"{row.deductible_total_eur:.2f} €",
                tp_txt,
                f"{row.deductible_savings_vs_comprehensive_eur:+.2f} €",
                win,
            )
        pal = palette_for_theme(self.theme)
        verdict.update(
            f"[bold {pal.brand_gold}]Recomendación[/bold {pal.brand_gold}]\n"
            f"{_escape_markup(res.recommendation)}"
        )

    def _render_renewal_view(self) -> None:
        assert self._renewal_result is not None
        res = self._renewal_result
        pd = res.premium_delta
        dl = res.legal_deadlines
        table: DataTable[str] = self.query_one("#insurance-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Tipo", "Elemento", "Detalle")
        pct_txt = f"{pd.delta_pct:+.2f}%" if pd.delta_pct is not None else "—"
        status_es = _DEADLINE_STATUS_ES.get(dl.status, dl.status)
        self.query_one("#ins-kpi-current", KpiCard).set_kpi(
            f"Prima anterior ({res.line_of_business})",
            f"{pd.previous_eur:.2f} EUR/año",
            _fit_text(res.insurer, 22),
            role="info",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-best", KpiCard).set_kpi(
            "Prima renovación",
            f"{pd.current_eur:.2f} EUR/año",
            f"Rec.: {res.action_recommendation}",
            role="brand",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-savings", KpiCard).set_kpi(
            "Variación prima",
            f"{pd.delta_eur:+.2f} EUR",
            pct_txt,
            role="warning",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-deadline", KpiCard).set_kpi(
            f"Preaviso ({status_es})",
            dl.policyholder_cancel_deadline.isoformat(),
            f"Vence {dl.expiry_date.isoformat()} · Art.22",
            role="error" if dl.status != "SAFE" else "savings",
            theme_name=self.theme,
        )
        for idx, ch in enumerate(res.coverage_changes):
            table.add_row(ch.change_kind, ch.name, ch.details, key=f"cov-{idx}")
        for idx, ex in enumerate(res.exclusion_changes):
            table.add_row(f"exclusion_{ex.change_kind}", ex.category, ex.summary, key=f"exc-{idx}")
        if not res.coverage_changes and not res.exclusion_changes:
            table.add_row("sin_cambios", "Coberturas", "Sin cambios detectados", key="none")

        pal = palette_for_theme(self.theme)
        detail_lines = [
            f"[bold {pal.brand_gold}]Renovación — {res.insurer} ({res.line_of_business})[/]",
            f"Prima: {pd.previous_eur:.2f} -> {pd.current_eur:.2f} EUR ({pd.delta_eur:+.2f} EUR)",
            f"Límite baja tomador (1m): {dl.policyholder_cancel_deadline.isoformat()}",
            f"Límite preaviso aseguradora (2m): {dl.insurer_notice_deadline.isoformat()}",
            f"Recomendación: [bold]{res.action_recommendation}[/bold] "
            f"— {_escape_markup(res.recommendation_reason)}",
        ]
        self.query_one("#ins-detail-panel", Static).update("\n".join(detail_lines))

        warn_lines = [f"[bold {pal.warning}]Alertas legales y avisos[/bold {pal.warning}]"]
        if res.insurer_notice_alert:
            warn_lines.append(
                f"• [bold {pal.error}]{_escape_markup(res.insurer_notice_alert)}[/bold {pal.error}]"
            )
        for w in res.warnings:
            if res.insurer_notice_alert and w == res.insurer_notice_alert:
                continue
            warn_lines.append(f"• [{pal.warning}]{_escape_markup(w)}[/{pal.warning}]")
        for a in res.assumptions:
            warn_lines.append(f"• [{pal.text_muted}]{_escape_markup(a)}[/{pal.text_muted}]")
        self.query_one("#ins-exclusions-panel", Static).update("\n".join(warn_lines))

    def _render_cancellation_view(self) -> None:
        assert self._cancellation_result is not None
        res = self._cancellation_result
        dl = res.legal_deadlines
        table: DataTable[str] = self.query_one("#insurance-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Hito legal", "Fecha", "Detalle")
        status_es = _DEADLINE_STATUS_ES.get(dl.status, res.window_status.upper())
        self.query_one("#ins-kpi-current", KpiCard).set_kpi(
            f"Aseguradora ({res.ramo})",
            _fit_text(res.insurer, 22),
            "Art. 22 LCS",
            role="info",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-best", KpiCard).set_kpi(
            "Vencimiento",
            dl.expiry_date.isoformat(),
            f"Ref.: {dl.reference_date.isoformat()}",
            role="brand",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-savings", KpiCard).set_kpi(
            "Estado plazo",
            status_es,
            f"Incumpl. 22.3: {'sí' if res.insurer_notice_breach else 'no'}",
            role="error" if res.window_status != "en_plazo" else "savings",
            theme_name=self.theme,
        )
        self.query_one("#ins-kpi-deadline", KpiCard).set_kpi(
            "Canal envío",
            _fit_text(res.delivery_channel, 20),
            f"Baja 1m: {dl.policyholder_cancel_deadline.isoformat()}",
            role="info",
            theme_name=self.theme,
        )
        table.add_row(
            "Preaviso tomador (1m)",
            dl.policyholder_cancel_deadline.isoformat(),
            "Límite ordinario art. 22.2 LCS",
            key="dl-1m",
        )
        table.add_row(
            "Preaviso aseguradora (2m)",
            dl.insurer_notice_deadline.isoformat(),
            "Límite notificación cambios art. 22.3 LCS",
            key="dl-2m",
        )
        if res.notice_date is not None:
            table.add_row(
                "Aviso recibido",
                res.notice_date.isoformat(),
                "Incumple art. 22.3 LCS" if res.insurer_notice_breach else "En plazo",
                key="dl-notice",
            )
        pal = palette_for_theme(self.theme)
        self.query_one("#ins-detail-panel", Static).update(Text(res.letter_markdown))
        side_lines = [f"[bold {pal.warning}]Checklist y avisos art. 22 LCS[/bold {pal.warning}]"]
        for w in res.warnings:
            side_lines.append(f"• [bold {pal.error}]{_escape_markup(w)}[/bold {pal.error}]")
        side_lines.append("\n[bold]Pasos recomendados:[/bold]")
        for step in res.checklist:
            side_lines.append(f"• {_escape_markup(step)}")
        self.query_one("#ins-exclusions-panel", Static).update("\n".join(side_lines))

    def _render_insurance_row_detail(self, row_key: str) -> None:
        if self._insurance_bundle is None or row_key not in self._insurance_rows_by_id:
            return
        res = self._insurance_bundle.result
        deadlines = res.legal_deadlines
        item = self._insurance_rows_by_id[row_key]
        detail_widget = self.query_one("#ins-detail-panel", Static)
        excl_widget = self.query_one("#ins-exclusions-panel", Static)
        pal = palette_for_theme(self.theme)

        if item is None:
            policy = res.current_policy
            pc = policy.particular_conditions
            detail_lines = [
                f"[bold {pal.brand_gold}]Póliza vigente — {pc.insurer} ({pc.product_name})[/]",
                f"Prima anual: {pc.annual_premium_eur.value:.2f} EUR "
                f"(pág. {pc.annual_premium_eur.page_number})",
                f"Vencimiento: {deadlines.expiry_date.isoformat()} "
                f"(pág. {pc.expiry_date.page_number})",
                "Límite baja tomador (1 mes): "
                f"{deadlines.policyholder_cancel_deadline.isoformat()}",
                "Límite subida aseguradora (2 meses): "
                f"{deadlines.insurer_notice_deadline.isoformat()}",
                "\n[bold]Coberturas incluidas:[/bold]",
            ]
            for cov in pc.coverages:
                detail_lines.append(f'• {cov.name} (pág. {cov.page_number}): "{cov.source_quote}"')
        else:
            policy = item.policy
            pc = policy.particular_conditions
            detail_lines = [
                f"[bold {pal.brand_gold}]#{item.rank} {item.insurer} — {item.product_name}[/]",
                f"Prima anual: {item.annual_premium_eur:.2f} EUR "
                f"(Ahorro: [bold]{item.annual_savings_eur:+.2f} EUR/año[/bold])",
                f"Preaviso legal tomador: {deadlines.policyholder_cancel_deadline.isoformat()} "
                f"[{_DEADLINE_STATUS_ES.get(deadlines.status, deadlines.status)}]",
            ]
            if item.coverage_alerts:
                detail_lines.append(
                    f"\n[bold {pal.error}]Alertas de cobertura y trampas:[/bold {pal.error}]"
                )
                for alert in item.coverage_alerts:
                    detail_lines.append(f"• [{pal.warning}]{alert}[/{pal.warning}]")
            else:
                detail_lines.append(
                    f"\n[{pal.savings}]Sin recortes de cobertura ni "
                    f"subidas de franquicia.[/{pal.savings}]"
                )
            if item.added_coverages:
                detail_lines.append(
                    "\n[bold]Coberturas añadidas:[/bold] " + ", ".join(item.added_coverages)
                )
            detail_lines.append("\n[bold]Citas verificadas en carátula:[/bold]")
            detail_lines.append(
                f"• Prima (pág. {pc.annual_premium_eur.page_number}): "
                f'"{pc.annual_premium_eur.source_quote}"'
            )
            if pc.general_deductible_eur is not None:
                detail_lines.append(
                    f"• Franquicia (pág. {pc.general_deductible_eur.page_number}): "
                    f'"{pc.general_deductible_eur.source_quote}"'
                )

        detail_widget.update("\n".join(detail_lines))

        excl_lines = [f"[bold {pal.warning}]Exclusiones y letra pequeña — {pc.insurer}[/]"]
        if policy.general_conditions.exclusions:
            for exc in policy.general_conditions.exclusions:
                sev_color = pal.error if exc.severity == "high" else pal.warning
                sev_label = _SEVERITY_ES.get(exc.severity, exc.severity.upper())
                excl_lines.append(
                    f"• [{sev_color}]{sev_label}[/{sev_color}] "
                    f"{exc.category} (pág. {exc.page_number}): {exc.summary}"
                )
                excl_lines.append(
                    f'  [{pal.text_muted}]Cita literal: "{exc.source_quote}"[/{pal.text_muted}]'
                )
        else:
            excl_lines.append("• Sin exclusiones críticas registradas.")
        if policy.general_conditions.special_limits:
            excl_lines.append("\n[bold]Sublímites especiales:[/bold]")
            for lim in policy.general_conditions.special_limits:
                excl_lines.append(f'• {lim.value} (pág. {lim.page_number}): "{lim.source_quote}"')
        for warning in res.warnings:
            excl_lines.append(f"• [{pal.warning}]{warning}[/{pal.warning}]")
        excl_widget.update("\n".join(excl_lines))

    def _render_gas_view(self) -> None:
        table: DataTable[str] = self.query_one("#gas-table", DataTable)
        table.clear(columns=True)
        table.add_columns(
            "#",
            "Comercializadora",
            "Tarifa",
            "Tipo",
            "Periodo (EUR)",
            "Anual (EUR)",
            "Ahorro/año (EUR)",
        )
        self._gas_offer_ids = []

        if self._gas_bundle is None:
            self.query_one("#gas-kpi-spend", KpiCard).set_kpi(
                "Gasto anual gas",
                "—",
                "Ejecuta 'peseta gas' o 'd'",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#gas-kpi-best", KpiCard).set_kpi(
                "Mejor tarifa / TUR", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#gas-kpi-savings", KpiCard).set_kpi(
                "Ahorro anual gas", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#gas-kpi-toll", KpiCard).set_kpi(
                "Peaje RL", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#gas-fiscal-breakdown", Static).update(
                "Sin simulación de gas cargada en esta sesión."
            )
            self.query_one("#gas-warnings-panel", Static).update(
                "Usa 'peseta --demo' para explorar Gas Natural (RL.2 vs TUR.2)."
            )
            return

        out = self._gas_bundle.output
        proj_tag = " (proy.)" if out.is_annual_projection else ""
        badge = self._source_badge(degraded=out.degraded_mode)
        self.query_one("#gas-kpi-spend", KpiCard).set_kpi(
            f"Gasto anual gas{proj_tag}",
            f"{out.baseline_annualized_eur:.2f} EUR/año",
            f"Periodo ({out.billing_days}d): {out.baseline_total_eur:.2f} EUR",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        if out.best_offer is not None:
            best = out.best_offer
            tag = "TUR BOE" if best.tariff_type == "TUR" else "Mercado libre"
            self.query_one("#gas-kpi-best", KpiCard).set_kpi(
                "Mejor tarifa gas",
                f"{best.marketer} ({best.annualized_eur:.0f}€)",
                f"{best.tariff_name} · {tag}",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#gas-kpi-savings", KpiCard).set_kpi(
                f"Ahorro anual{proj_tag}",
                f"{best.savings_annual_eur:+.2f} EUR/año",
                f"Periodo: {best.savings_period_eur:+.2f} EUR ({out.total_kwh:.0f} kWh)",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
        else:
            self.query_one("#gas-kpi-best", KpiCard).set_kpi(
                "Mejor tarifa gas", "—", "", role="info", source=badge, theme_name=self.theme
            )
            self.query_one("#gas-kpi-savings", KpiCard).set_kpi(
                "Ahorro potencial anual",
                "0.00 EUR/año",
                "",
                role="info",
                source=badge,
                theme_name=self.theme,
            )

        toll_status = f"Revisar -> {out.inferred_toll}" if out.toll_mismatch else "Peaje óptimo"
        self.query_one("#gas-kpi-toll", KpiCard).set_kpi(
            f"Peaje gas ({out.current_toll})",
            f"~{out.annualized_kwh:.0f} kWh/año",
            toll_status,
            role="warning" if out.toll_mismatch else "savings",
            source=badge,
            theme_name=self.theme,
        )

        for item in out.comparisons:
            self._gas_offer_ids.append(item.offer_id)
            tipo = "TUR BOE" if item.tariff_type == "TUR" else "Libre"
            table.add_row(
                str(item.rank),
                item.marketer,
                item.tariff_name,
                tipo,
                f"{item.simulated_total_eur:.2f}",
                f"{item.annualized_eur:.2f}",
                f"{item.savings_annual_eur:+.2f}",
                key=item.offer_id,
            )

        pal = palette_for_theme(self.theme)
        warn_lines = [f"[bold {pal.warning}]Avisos y supuestos Gas Natural[/bold {pal.warning}]"]
        if out.projection_note:
            warn_lines.append(f"• [{pal.warning}]{out.projection_note}[/{pal.warning}]")
        for warning in out.warnings:
            warn_lines.append(f"• [{pal.warning}]{warning}[/{pal.warning}]")
        for assumption in out.assumptions:
            warn_lines.append(f"• [{pal.text_muted}]{assumption}[/{pal.text_muted}]")
        warn_lines.append(f"\n[{pal.text_muted}]Fuente: {out.source}[/{pal.text_muted}]")
        self.query_one("#gas-warnings-panel", Static).update("\n".join(warn_lines))

        if self._gas_offer_ids:
            self._selected_gas_offer_id = self._gas_offer_ids[0]
            self._render_gas_fiscal_breakdown(self._selected_gas_offer_id)

    def _render_heating_view(self) -> None:
        chart = self.query_one("#heat-chart", BarComparisonChart)
        table = self.query_one("#heat-table", DataTable)
        banner = self.query_one("#heat-verdict-banner", StatusBanner)
        table.clear(columns=True)
        res = self._heating_output
        if res is None:
            self.query_one("#heat-kpi-best", KpiCard).set_kpi(
                "Más barato", "—", "Pulsa Comparar", role="info", theme_name=self.theme
            )
            self.query_one("#heat-kpi-cost", KpiCard).set_kpi(
                "Coste anual", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#heat-kpi-savings", KpiCard).set_kpi(
                "Ahorro anual", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#heat-kpi-payback", KpiCard).set_kpi(
                "Payback", "—", "", role="brand", theme_name=self.theme
            )
            chart.set_data("Comparador de calefacción (4 sistemas)", [], theme_name=self.theme)
            banner.set_status(
                "Calefacción CTE",
                "Configura m2, zona y sistema actual y pulsa Comparar.",
                role="info",
                theme_name=self.theme,
            )
            return

        badge = self._source_badge(degraded=res.degraded_mode)
        best = res.systems[0]
        self.query_one("#heat-kpi-best", KpiCard).set_kpi(
            "Sistema ganador",
            _SYSTEM_SHORT_LABELS.get(best.system_id, best.system_name),
            f"Zona {res.climate_zone} · {res.surface_m2 or 0:.0f} m2 · {res.insulation}",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#heat-kpi-cost", KpiCard).set_kpi(
            "Coste anual óptimo",
            f"{best.total_annual_eur:.2f} EUR/año",
            f"{res.thermal_demand_kwh:.0f} kWh térmicos",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        sav_val = res.payback.annual_savings_eur if res.payback else Decimal("0.00")
        pb_val = (
            f"{res.payback.payback_years:.1f} años"
            if (res.payback and res.payback.payback_years is not None)
            else "n/d"
        )
        self.query_one("#heat-kpi-savings", KpiCard).set_kpi(
            "Ahorro vs actual",
            f"{sav_val:.2f} EUR/año",
            f"Actual: {res.payback.current_system}" if res.payback else "Sin referencia",
            role="savings" if sav_val > 0 else "info",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#heat-kpi-payback", KpiCard).set_kpi(
            "Amortización",
            pb_val,
            f"Inversión {res.payback.switch_cost_eur:.0f} €"
            if res.payback and res.payback.switch_cost_eur
            else "Coste cambio n/d",
            role="brand",
            source=badge,
            theme_name=self.theme,
        )

        bars: list[BarDatum] = []
        for idx, sys_row in enumerate(res.systems):
            role: RoleName = (
                "winner"
                if idx == 0
                else ("brand" if idx == 1 else ("warning" if idx == 2 else "error"))
            )
            bars.append(
                BarDatum(
                    label=_SYSTEM_SHORT_LABELS.get(sys_row.system_id, sys_row.system_name),
                    value=sys_row.total_annual_eur,
                    value_label=f"{sys_row.total_annual_eur:.2f} €/año",
                    role=role,
                )
            )
        chart.set_data(
            f"Coste anual calefacción — Zona CTE {res.climate_zone} ({res.insulation})",
            bars,
            theme_name=self.theme,
        )

        table.add_columns(
            "Pos.", "Sistema", "COP/Rend.", "kWh fin.", "Coste/año", "Ahorro/año", "Payback"
        )
        for sys_row in res.systems:
            pb_cell = f"{sys_row.payback_years:.1f} a" if sys_row.payback_years is not None else "—"
            table.add_row(
                f"#{sys_row.rank}",
                _SYSTEM_SHORT_LABELS.get(sys_row.system_id, sys_row.system_name),
                f"{sys_row.efficiency_or_cop:.2f}",
                f"{sys_row.final_energy_kwh:.0f}",
                f"{sys_row.total_annual_eur:.2f} €",
                f"{sys_row.annual_savings_vs_current_eur:+.2f} €",
                pb_cell,
                key=sys_row.system_id,
            )

        verdict_msg = (
            res.payback.verdict if res.payback else f"{best.system_name} es la opción más barata."
        )
        banner.set_status(
            "Veredicto calefacción", verdict_msg, role="savings", theme_name=self.theme
        )

    def _render_gas_fiscal_breakdown(self, offer_id: str) -> None:
        if self._gas_bundle is None:
            return
        sim = self._gas_bundle.simulations_by_offer.get(offer_id)
        widget = self.query_one("#gas-fiscal-breakdown", Static)
        if sim is None:
            widget.update("Sin desglose fiscal disponible para la oferta de gas seleccionada.")
            return
        pal = palette_for_theme(self.theme)
        lines = [
            f"[bold {pal.brand_gold}]Desglose fiscal Gas — {sim.marketer} ({sim.tariff_name})[/]",
            f"Periodo: {sim.start_date.isoformat()} .. {sim.end_date.isoformat()} "
            f"({sim.billing_days} días · {_format_territory_label(sim.territory)} "
            f"· Peaje {sim.toll})",
            f"Término fijo: {sim.fixed_eur:.2f} EUR  |  Energía ({sim.total_kwh:.2f} kWh): "
            f"{sim.variable_eur:.2f} EUR",
            f"IEH (Hidrocarburos): {sim.ieh_eur:.2f} EUR  |  "
            f"Alquiler contador: {sim.meter_rental_eur:.2f} EUR  |  "
            f"IVA/IGIC/IPSI: {sim.vat_eur:.2f} EUR",
            f"[bold]Total periodo: {sim.total_eur:.2f} EUR[/bold]  "
            f"([{pal.text_muted}]Anualizado: {sim.annualized_eur:.2f} EUR[/{pal.text_muted}])",
        ]
        if self._detailed_breakdown:
            lines.append("\n[bold]Subperiodos fiscales de gas:[/bold]")
            for sub in sim.subperiods:
                lines.append(
                    f"• {sub.start_date}..{sub.end_date} ({sub.days}/{sub.days_in_year}d): "
                    f"IEH={sub.ieh_eur:.2f} EUR, Imp={sub.vat_rate:.0%}, "
                    f"Subtotal={sub.subtotal_eur:.2f} EUR"
                )
        else:
            lines.append(
                f"\n[{pal.text_muted}]Pulsa 'r' para ver subperiodos fiscales "
                f"de gas.[/{pal.text_muted}]"
            )
        widget.update("\n".join(lines))

    def _render_telco_view(self) -> None:
        table: DataTable[str] = self.query_one("#telco-table", DataTable)
        table.clear(columns=True)
        table.add_columns(
            "#",
            "Estrategia",
            "Operadores",
            "1er año (EUR)",
            "Def. EUR/mes",
            "Def. EUR/año",
            "Perm.",
        )
        self._telco_combos_by_id = {}
        perm_banner = self.query_one("#telco-permanence-banner", StatusBanner)

        if self._telco_output is None:
            self.query_one("#telco-kpi-best", KpiCard).set_kpi(
                "Mejor combinación",
                "—",
                "Ejecuta 'peseta telco' o 'd'",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#telco-kpi-monthly", KpiCard).set_kpi(
                "Coste definitivo", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#telco-kpi-savings", KpiCard).set_kpi(
                "Ahorro anual telco", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#telco-kpi-split", KpiCard).set_kpi(
                "Multiop. vs 1 op.", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#telco-detail-panel", Static).update(
                "Sin optimización telco cargada en esta sesión."
            )
            self.query_one("#telco-warnings-panel", Static).update(
                "Usa 'peseta --demo' para comparar 11 operadores españoles."
            )
            perm_banner.set_status(
                "Permanencia",
                "Indica cuota actual, penalización y meses restantes para calcular break-even.",
                role="info",
                theme_name=self.theme,
            )
            return

        out = self._telco_output
        best = out.best_overall
        badge = self._source_badge(degraded=out.degraded_mode)
        self.query_one("#telco-kpi-best", KpiCard).set_kpi(
            "Mejor combinación",
            ", ".join(best.operators),
            best.strategy_label,
            role="brand",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#telco-kpi-monthly", KpiCard).set_kpi(
            "Coste definitivo",
            f"{best.definitive_monthly_eur:.2f} EUR/mes",
            f"{best.definitive_annual_eur:.2f} EUR/año ({best.max_permanence_months}m)",
            role="info",
            source=badge,
            theme_name=self.theme,
        )
        self.query_one("#telco-kpi-savings", KpiCard).set_kpi(
            "Ahorro anual telco",
            f"{out.annual_savings_eur:.2f} EUR/año",
            f"1er año: {best.first_year_total_eur:.2f} EUR",
            role="savings",
            source=badge,
            theme_name=self.theme,
        )
        delta_txt = (
            f"{out.split_vs_single_annual_delta_eur:+.2f} EUR/año"
            if out.split_vs_single_annual_delta_eur is not None
            else "—"
        )
        self.query_one("#telco-kpi-split", KpiCard).set_kpi(
            "Multiop. vs 1 op.",
            delta_txt,
            f"Fuente: {out.catalog_source}",
            role="info",
            source=badge,
            theme_name=self.theme,
        )

        ca = out.commitment_analysis
        if ca is not None:
            verdict = "CAMBIAR YA" if ca.recommendation == "switch_now" else "ESPERAR"
            be_txt = (
                f"{ca.break_even_months:.1f} meses" if ca.break_even_months is not None else "n/d"
            )
            perm_banner.set_status(
                verdict,
                f"Break-even: {be_txt} · Ventaja neta: "
                f"{ca.net_advantage_switch_now_vs_wait_eur:+.2f} EUR · {ca.summary}",
                role="savings" if ca.recommendation == "switch_now" else "warning",
                theme_name=self.theme,
            )
        else:
            perm_banner.set_status(
                "Sin permanencia evaluada",
                "Rellena cuota actual, penalización y meses abajo para ver CAMBIAR YA / ESPERAR.",
                role="info",
                theme_name=self.theme,
            )

        for idx, combo in enumerate(out.top_combinations, start=1):
            self._telco_combos_by_id[combo.combo_id] = combo
            table.add_row(
                str(idx),
                combo.strategy_label,
                ", ".join(combo.operators),
                f"{combo.first_year_total_eur:.2f}",
                f"{combo.definitive_monthly_eur:.2f}",
                f"{combo.definitive_annual_eur:.2f}",
                f"{combo.max_permanence_months}m",
                key=combo.combo_id,
            )

        pal = palette_for_theme(self.theme)
        warn_lines = [f"[bold {pal.warning}]Avisos y supuestos Telco[/bold {pal.warning}]"]
        for warning in out.warnings:
            warn_lines.append(f"• [{pal.warning}]{warning}[/{pal.warning}]")
        for assumption in out.assumptions:
            warn_lines.append(f"• [{pal.text_muted}]{assumption}[/{pal.text_muted}]")
        warn_lines.append(f"\n[{pal.text_muted}]Fuente: {out.source}[/{pal.text_muted}]")
        self.query_one("#telco-warnings-panel", Static).update("\n".join(warn_lines))

        if out.top_combinations:
            self._render_telco_combo_detail(out.top_combinations[0].combo_id)

    def _render_telco_combo_detail(self, combo_id: str) -> None:
        combo = self._telco_combos_by_id.get(combo_id)
        widget = self.query_one("#telco-detail-panel", Static)
        if combo is None:
            return
        pal = palette_for_theme(self.theme)
        lines = [
            f"[bold {pal.brand_gold}]{combo.strategy_label} — {', '.join(combo.operators)}[/]",
        ]
        if combo.fiber_offer is not None:
            lines.append(
                f"• Fibra/base: {combo.fiber_offer.operator} — {combo.fiber_offer.tariff_name} "
                f"({combo.fiber_offer.fiber_mbps} Mbps, "
                f"{combo.fiber_offer.monthly_eur:.2f} EUR/mes)"
            )
        if combo.landline_addon_eur_month > 0:
            lines.append(f"• Suplemento fijo: +{combo.landline_addon_eur_month:.2f} EUR/mes")
        for ln in combo.line_assignments:
            lines.append(
                f"• Línea {ln.line_index + 1} ({ln.required_gb} GB): "
                f"{ln.operator} {ln.tariff_name} — {ln.monthly_eur:.2f} EUR/mes"
            )
        lines.append(
            f"[bold]1er año: {combo.first_year_total_eur:.2f} EUR · "
            f"Definitivo: {combo.definitive_annual_eur:.2f} EUR/año[/bold]"
        )
        widget.update("\n".join(lines))

    def _render_mortgage_view(self) -> None:
        table = self.query_one("#mortgage-table", DataTable)
        chart = self.query_one("#mortgage-chart", BarComparisonChart)
        table.clear(columns=True)
        res = self._mortgage_result
        if res is None:
            self.query_one("#mortgage-kpi-type", KpiCard).set_kpi(
                "Hipoteca",
                "—",
                "Ejecuta 'peseta hipoteca' o 'd'",
                role="info",
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-rate", KpiCard).set_kpi(
                "Tipo / Referencia", "—", "", role="info", theme_name=self.theme
            )
            self.query_one("#mortgage-kpi-savings", KpiCard).set_kpi(
                "Ahorro anual", "—", "", role="savings", theme_name=self.theme
            )
            self.query_one("#mortgage-kpi-payment", KpiCard).set_kpi(
                "Cuota mensual", "—", "", role="info", theme_name=self.theme
            )
            chart.set_data("Comparativa hipotecaria", [], theme_name=self.theme)
            self.query_one("#mortgage-detail-panel", Static).update("Sin análisis hipotecario.")
            self.query_one("#mortgage-warnings-panel", Static).update("Sin avisos.")
            return

        badge = self._source_badge(degraded=res.degraded_mode)
        if isinstance(res, MortgageBonusAnalysisResult):
            self.query_one("#mortgage-kpi-type", KpiCard).set_kpi(
                "Bonificaciones",
                f"{res.capital_eur:.0f}€ · {res.plazo_meses} m",
                "Vinculaciones",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-rate", KpiCard).set_kpi(
                "TIN / TAE óptima",
                f"{res.tin_optimal_pct:.2f}% / {res.tae_optimal_pct:.2f}%",
                "Escenario óptimo",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-savings", KpiCard).set_kpi(
                "Ahorro estimado",
                f"{res.estimated_annual_savings_eur:.2f} EUR/año",
                "Neto anualizado",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-payment", KpiCard).set_kpi(
                "Cuota óptima",
                f"{res.monthly_payment_optimal_eur:.2f} EUR/mes",
                "Cuota hipotecaria",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            table.add_columns(
                "Producto", "Banco/año", "Sobrecoste", "Dto. TIN", "Neto vida", "Acción"
            )
            bars: list[BarDatum] = []
            for p in res.products:
                table.add_row(
                    p.name,
                    f"{p.bank_annual_cost_eur:.2f}€",
                    f"{p.annual_overcost_eur:+.2f}€",
                    f"-{p.tin_discount_pct:.2f}%",
                    f"{p.lifetime_net_benefit_eur:+.2f}€",
                    "MANTENER" if p.recommended_keep else "QUITAR",
                )
                bars.append(
                    BarDatum(
                        label=_fit_text(p.name, 16),
                        value=abs(p.lifetime_net_benefit_eur),
                        value_label=f"{p.lifetime_net_benefit_eur:+.0f} €",
                        role="winner" if p.recommended_keep else "error",
                    )
                )
            chart.set_data(
                "Impacto neto en vida de cada producto vinculado", bars, theme_name=self.theme
            )
        elif isinstance(res, MortgagePrepaymentResult):
            self.query_one("#mortgage-kpi-type", KpiCard).set_kpi(
                "Amortizar",
                f"{res.importe_amortizar_eur:.0f}€ ({res.tipo_hipoteca})",
                "Cuota vs plazo",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-rate", KpiCard).set_kpi(
                "TIN / Comisión",
                f"{res.tin_pct:.2f}% / {res.applied_fee_pct:.2f}%",
                "Ley 5/2019",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-savings", KpiCard).set_kpi(
                "Ahorro neto (plazo)",
                f"{res.reduce_term.net_savings_eur:.2f} EUR",
                "Intereses ahorrados",
                role="savings",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-payment", KpiCard).set_kpi(
                "Meses ahorrados",
                f"{res.reduce_term.months_saved} m",
                "Reducción de plazo",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            table.add_columns("Estrategia", "Cuota", "Alivio/mes", "Meses -", "Neto")
            bars_prep: list[BarDatum] = []
            for s in (res.reduce_payment, res.reduce_term):
                lbl = "Reducir cuota" if s.strategy == "cuota" else "Reducir plazo"
                table.add_row(
                    lbl,
                    f"{s.new_monthly_payment_eur:.2f}€",
                    f"{s.monthly_relief_eur:.2f}€",
                    str(s.months_saved),
                    f"{s.net_savings_eur:.2f}€",
                )
                bars_prep.append(
                    BarDatum(
                        label=lbl,
                        value=max(Decimal("0"), s.net_savings_eur),
                        value_label=f"{s.net_savings_eur:.0f} €",
                        role="winner" if s.strategy == "plazo" else "info",
                    )
                )
            chart.set_data(
                "Ahorro neto acumulado: cuota vs plazo", bars_prep, theme_name=self.theme
            )
        elif isinstance(res, MortgageSwitchResult):
            self.query_one("#mortgage-kpi-type", KpiCard).set_kpi(
                "Cambio",
                f"{res.current_modality} -> {res.new_modality}",
                "Subrogación",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            eu_txt = f"Eur {res.euribor.rate_pct:.3f}%" if res.euribor else "Sin Euríbor"
            self.query_one("#mortgage-kpi-rate", KpiCard).set_kpi(
                f"TIN {res.new_initial_tin_pct:.2f}%",
                eu_txt,
                "Referencia BdE",
                role="info",
                source=badge,
                theme_name=self.theme,
            )
            self.query_one("#mortgage-kpi-savings", KpiCard).set_kpi(
                "Ahorro neto vida",
                f"{res.net_lifetime_savings_eur:+.2f} EUR",
                "Descontando gastos cambio",
                role="savings" if res.net_lifetime_savings_eur >= 0 else "error",
                source=badge,
                theme_name=self.theme,
            )
            be = f"{res.break_even_months} m" if res.break_even_months is not None else "n/d"
            self.query_one("#mortgage-kpi-payment", KpiCard).set_kpi(
                "Break-even",
                be,
                "Retorno gastos",
                role="brand",
                source=badge,
                theme_name=self.theme,
            )
            table.add_columns("Euríbor", "Cuota actual", "Cuota nueva", "Ahorro neto")
            bars_sw: list[BarDatum] = []
            for row in res.sensitivity:
                table.add_row(
                    f"{row.euribor_pct:.2f}%",
                    f"{row.current_monthly_payment_eur:.2f}€",
                    f"{row.new_monthly_payment_eur:.2f}€",
                    f"{row.net_lifetime_savings_eur:+.2f}€",
                )
                bars_sw.append(
                    BarDatum(
                        label=f"Eur {row.euribor_pct:.2f}%",
                        value=abs(row.net_lifetime_savings_eur),
                        value_label=f"{row.net_lifetime_savings_eur:+.0f} €",
                        role="winner" if row.net_lifetime_savings_eur >= 0 else "error",
                    )
                )
            chart.set_data("Sensibilidad de ahorro según Euríbor", bars_sw, theme_name=self.theme)

        pal = palette_for_theme(self.theme)
        self.query_one("#mortgage-detail-panel", Static).update(
            f"[bold {pal.brand_gold}]Recomendación[/bold {pal.brand_gold}]\n"
            f"{_escape_markup(res.recommendation)}\n"
            f"[{pal.text_muted}]Fuente: {_escape_markup(res.source)}[/{pal.text_muted}]"
        )
        warn_text = (
            "\n".join(f"• {_escape_markup(w)}" for w in res.warnings)
            if res.warnings
            else "Sin avisos."
        )
        self.query_one("#mortgage-warnings-panel", Static).update(
            f"[bold {pal.warning}]Avisos y normativa[/bold {pal.warning}]\n{warn_text}"
        )

    def _update_profile_banner(self, snap: ProfileSnapshot) -> None:
        pal = palette_for_theme(self.theme)
        state_lbl = (
            f"[bold {pal.savings}]Guardado en SQLite local[/bold {pal.savings}]"
            if snap.persisted
            else f"[{pal.text_muted}]Valores de fábrica (sin guardar)[/{pal.text_muted}]"
        )
        updated_txt = (
            snap.updated_at.strftime("%Y-%m-%d %H:%M UTC") if snap.updated_at is not None else "—"
        )
        self.query_one("#profile-status-banner", Static).update(
            f"Estado: {state_lbl} · Actualizado: {updated_txt} · "
            f"Política MCP: [bold {pal.brand_gold}]"
            f"{snap.mcp_profile_policy}[/bold {pal.brand_gold}]"
        )

    def _load_profile_into_form(self, snap: ProfileSnapshot | None = None) -> None:
        active = snap if snap is not None else load_profile_readonly()
        prof = active.profile
        self.query_one("#profile-territorio", Select).value = prof.territorio
        self.query_one("#profile-bono-social", Select).value = prof.bono_social
        self.query_one("#profile-carburante", Select).value = prof.carburante
        self.query_one("#profile-mcp-policy", Select).value = active.mcp_profile_policy
        self.query_one("#profile-p1", Input).value = str(prof.potencia_p1_kw)
        self.query_one("#profile-p2", Input).value = str(prof.potencia_p2_kw)
        self.query_one("#profile-consumo", Input).value = str(prof.consumo_l_100km)
        self.query_one("#profile-litros", Input).value = str(prof.litros_repostaje)
        self.query_one("#profile-ev-bateria", Input).value = (
            "" if prof.bateria_kwh is None else str(prof.bateria_kwh)
        )
        self.query_one("#profile-ev-consumo", Input).value = (
            "" if prof.consumo_ev_kwh_100km is None else str(prof.consumo_ev_kwh_100km)
        )
        self.query_one("#profile-ev-dc", Input).value = (
            "" if prof.potencia_max_dc_kw is None else str(prof.potencia_max_dc_kw)
        )
        self.query_one("#profile-ev-margen", Input).value = str(prof.margen_llegada_pct)
        self.query_one("#profile-deposito", Input).value = (
            "" if prof.deposito_litros is None else str(prof.deposito_litros)
        )
        self.query_one("#profile-reserva", Input).value = (
            "" if prof.margen_reserva_pct is None else str(prof.margen_reserva_pct)
        )
        brand_mode = (
            "major_only"
            if prof.solo_primeras_marcas
            else ("no_low_cost" if prof.excluir_low_cost else "all")
        )
        self.query_one("#profile-brand-mode", Select).value = brand_mode
        self.query_one("#profile-marcas-pref", Input).value = ",".join(prof.marcas_preferidas)
        self.query_one("#profile-marcas-excl", Input).value = ",".join(prof.marcas_excluidas)
        self.query_one("#profile-descuentos", Input).value = ",".join(
            f"{k}:{v}" for k, v in sorted(prof.descuentos_marca.items())
        )
        self.query_one("#profile-evitar-peajes", Select).value = (
            "yes" if prof.evitar_peajes else "no"
        )
        self._update_profile_banner(active)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Actualiza el panel de detalle según la tabla activa."""
        row_key = event.row_key.value
        if not isinstance(row_key, str):
            return
        table_id = event.data_table.id
        if table_id == "tariffs-table" and row_key in self._row_offer_ids:
            self._selected_offer_id = row_key
            self._render_fiscal_breakdown(row_key)
        elif table_id == "fuel-table" and row_key in self._fuel_rows_by_id:
            self._render_fuel_stop_detail(row_key)
        elif table_id == "insurance-table" and row_key in self._insurance_rows_by_id:
            self._render_insurance_row_detail(row_key)
        elif table_id == "gas-table" and row_key in self._gas_offer_ids:
            self._selected_gas_offer_id = row_key
            self._render_gas_fiscal_breakdown(row_key)
        elif table_id == "telco-table" and row_key in self._telco_combos_by_id:
            self._render_telco_combo_detail(row_key)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Gestiona acciones de portada, sub-modos, cálculos y pestaña Perfil."""
        btn_id = event.button.id or ""
        # Portada
        if btn_id == "btn-report-demo":
            self.action_load_demo_all()
            return
        if btn_id == "btn-report-reload":
            self._reload_sqlite_worker()
            return
        if btn_id == "btn-report-theme":
            self.action_toggle_theme()
            return
        if btn_id == "btn-report-palette":
            self.action_open_palette()
            return
        # Sub-modos
        if btn_id.startswith("btn-fuel-mode-"):
            self._fuel_mode = btn_id.removeprefix("btn-fuel-mode-")
            self._apply_mode_visibility()
            self._render_fuel_view()
            return
        if btn_id.startswith("btn-elec-mode-"):
            self._elec_mode = btn_id.removeprefix("btn-elec-mode-")
            self._apply_mode_visibility()
            self._render_ev_solar_panel()
            return
        if btn_id.startswith("btn-gas-mode-"):
            self._gas_mode = btn_id.removeprefix("btn-gas-mode-")
            self._apply_mode_visibility()
            if self._gas_mode == "heating":
                self._render_heating_view()
            else:
                self._render_gas_view()
            return
        if btn_id.startswith("btn-ins-mode-"):
            self._ins_mode = btn_id.removeprefix("btn-ins-mode-")
            self._apply_mode_visibility()
            if self._ins_mode == "deductible":
                self._render_deductible_view()
            else:
                self._render_insurance_view()
            return
        if btn_id.startswith("btn-mort-mode-"):
            mode = btn_id.removeprefix("btn-mort-mode-")
            self._switch_mortgage_mode_worker(mode)
            return
        # Cálculos interactivos (@work thread)
        if btn_id == "btn-fuel-calc":
            self._run_fuel_calc_worker()
            return
        if btn_id == "btn-elec-sim":
            self._run_elec_ev_solar_worker(demo=False)
            return
        if btn_id == "btn-elec-ev-demo":
            self._run_elec_ev_solar_worker(demo=True)
            return
        if btn_id == "btn-heat-calc":
            self._run_heating_calc_worker()
            return
        if btn_id == "btn-telco-calc":
            self._run_telco_calc_worker()
            return
        if btn_id == "btn-ded-calc":
            self._run_deductible_calc_worker()
            return
        # Perfil
        self._handle_profile_button(btn_id)

    def _handle_profile_button(self, btn_id: str) -> None:
        feedback = self.query_one("#profile-feedback", Static)
        pal = palette_for_theme(self.theme)
        if btn_id == "btn-profile-reload":
            snap = load_profile_readonly()
            self._load_profile_into_form(snap)
            feedback.update(f"[{pal.info}]Perfil recargado desde disco.[/{pal.info}]")
            return
        if btn_id == "btn-profile-reset":
            try:
                snap = reset_profile()
                self._load_profile_into_form(snap)
                feedback.update(
                    f"[{pal.savings}]Perfil restablecido a valores de fábrica.[/{pal.savings}]"
                )
            except OSError as exc:
                feedback.update(
                    f"[{pal.error}]Error restableciendo perfil: "
                    f"{_escape_markup(str(exc))}[/{pal.error}]"
                )
            return
        if btn_id == "btn-profile-save":
            try:
                p1 = Decimal(self.query_one("#profile-p1", Input).value.strip().replace(",", "."))
                p2 = Decimal(self.query_one("#profile-p2", Input).value.strip().replace(",", "."))
                cons = Decimal(
                    self.query_one("#profile-consumo", Input).value.strip().replace(",", ".")
                )
                lit = Decimal(
                    self.query_one("#profile-litros", Input).value.strip().replace(",", ".")
                )
                raw_bat = self.query_one("#profile-ev-bateria", Input).value.strip()
                raw_ev_cons = self.query_one("#profile-ev-consumo", Input).value.strip()
                raw_ev_dc = self.query_one("#profile-ev-dc", Input).value.strip()
                raw_ev_margin = self.query_one("#profile-ev-margen", Input).value.strip()
                raw_dep = self.query_one("#profile-deposito", Input).value.strip()
                raw_res = self.query_one("#profile-reserva", Input).value.strip()
                brand_mode_val = str(self.query_one("#profile-brand-mode", Select).value)
                raw_pref = self.query_one("#profile-marcas-pref", Input).value.strip()
                raw_excl = self.query_one("#profile-marcas-excl", Input).value.strip()
                raw_disc = self.query_one("#profile-descuentos", Input).value.strip()
                evitar_peajes = str(self.query_one("#profile-evitar-peajes", Select).value) == "yes"
                from peseta_core.fuel.brands import parse_brand_discounts

                parsed_disc = parse_brand_discounts([raw_disc]) if raw_disc else {}
                bat = Decimal(raw_bat.replace(",", ".")) if raw_bat else None
                ev_cons = Decimal(raw_ev_cons.replace(",", ".")) if raw_ev_cons else None
                ev_dc = Decimal(raw_ev_dc.replace(",", ".")) if raw_ev_dc else None
                ev_margin = int(raw_ev_margin) if raw_ev_margin else None
                dep_l = Decimal(raw_dep.replace(",", ".")) if raw_dep else None
                res_pct = int(raw_res) if raw_res else None
                snap = configure_profile(
                    territorio=str(self.query_one("#profile-territorio", Select).value),
                    bono_social=str(self.query_one("#profile-bono-social", Select).value),
                    carburante=str(self.query_one("#profile-carburante", Select).value),
                    consumo_l_100km=cons,
                    litros_repostaje=lit,
                    potencia_p1_kw=p1,
                    potencia_p2_kw=p2,
                    bateria_kwh=bat,
                    consumo_ev_kwh_100km=ev_cons,
                    potencia_max_dc_kw=ev_dc,
                    margen_llegada_pct=ev_margin,
                    deposito_litros=dep_l,
                    margen_reserva_pct=res_pct,
                    excluir_low_cost=brand_mode_val == "no_low_cost",
                    solo_primeras_marcas=brand_mode_val == "major_only",
                    marcas_preferidas=[raw_pref] if raw_pref else [],
                    marcas_excluidas=[raw_excl] if raw_excl else [],
                    descuentos_marca=parsed_disc,
                    evitar_peajes=evitar_peajes,
                    mcp_profile_policy=str(self.query_one("#profile-mcp-policy", Select).value),
                )
            except (InvalidOperation, ValueError, ProfileValidationError, OSError) as exc:
                feedback.update(
                    f"[{pal.error}]Error validando/guardando perfil: "
                    f"{_escape_markup(str(exc))}[/{pal.error}]"
                )
                return
            self._load_profile_into_form(snap)
            feedback.update(
                f"[{pal.savings}]Perfil guardado localmente en SQLite (sin PII).[/{pal.savings}]"
            )

    @work(thread=True, exclusive=True, group="demo-load")
    def _load_demo_worker(self) -> None:
        elec = run_electricity_simulation(demo=True)
        fuel = run_fuel_optimization(demo=True)
        ins = run_insurance_audit(demo=True)
        gas = run_gas_simulation(demo=True)
        heat = run_heating_comparison(demo=True)
        ded = run_insurance_deductible_analysis(demo=True)
        telco = run_telco_optimization(demo=True)
        mort = run_mortgage_bonuses(demo=True)

        def _apply() -> None:
            self._demo = True
            self._bundle = elec
            self._fuel_bundle = fuel
            self._insurance_bundle = ins
            self._gas_bundle = gas
            self._heating_output = heat
            self._deductible_result = ded
            self._telco_output = telco
            self._mortgage_result = mort
            self._mortgage_mode = "bonuses"
            self._update_subtitle()
            self._apply_mode_visibility()
            self._refresh_all_views()

        self.call_from_thread(_apply)

    @work(thread=True, exclusive=True, group="sqlite-reload")
    def _reload_sqlite_worker(self) -> None:
        analyses = self._load_recent_analyses_safe()

        def _apply() -> None:
            self._recent_analyses = analyses
            self._demo = False if analyses else self._demo
            self._update_subtitle()
            self._render_global_summary()
            self._render_report_view()

        self.call_from_thread(_apply)

    @work(thread=True, exclusive=True, group="fuel-calc")
    def _run_fuel_calc_worker(self) -> None:
        origin = self.query_one("#fuel-in-origin", Input).value.strip()
        dest = self.query_one("#fuel-in-dest", Input).value.strip()
        via_raw = self.query_one("#fuel-in-via", Input).value.strip()
        disc_raw = self.query_one("#fuel-in-discounts", Input).value.strip()
        avoid_tolls = self.query_one("#fuel-sw-tolls", Switch).value
        no_low = self.query_one("#fuel-sw-nolow", Switch).value
        waypoints = [p.strip() for p in via_raw.split(",") if p.strip()] or None
        discounts = [p.strip() for p in disc_raw.split(",") if p.strip()] or None

        try:
            if self._fuel_mode == "ev":
                if not origin and not dest:
                    ev_res = run_ev_route_optimization(demo=True)
                else:
                    is_url = origin.startswith(("http://", "https://"))
                    ev_res = run_ev_route_optimization(
                        maps_url=origin if is_url else None,
                        origin=None if is_url else (origin or None),
                        destination=dest or None,
                        waypoints=waypoints,
                        avoid_tolls=avoid_tolls,
                    )
                self.call_from_thread(self._apply_ev_bundle, ev_res)
            elif self._fuel_mode == "nearby":
                if not origin:
                    nb_res = run_nearby_fuel(demo=True)
                else:
                    nb_res = run_nearby_fuel(
                        location_query=origin,
                        exclude_low_cost=no_low,
                        brand_discounts=discounts,
                    )
                self.call_from_thread(self._apply_nearby_bundle, nb_res)
            else:
                if not origin and not dest:
                    fuel_res = run_fuel_optimization(demo=True, avoid_tolls=avoid_tolls)
                else:
                    is_url = origin.startswith(("http://", "https://"))
                    fuel_res = run_fuel_optimization(
                        maps_url=origin if is_url else None,
                        origin=None if is_url else (origin or None),
                        destination=dest or None,
                        waypoints=waypoints,
                        avoid_tolls=avoid_tolls,
                        exclude_low_cost=no_low,
                        brand_discounts=discounts,
                    )
                self.call_from_thread(self._apply_fuel_bundle, fuel_res)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#fuel-status-banner", StatusBanner).set_status,
                "Error calculando ruta",
                _escape_markup(str(exc))[:140],
                role="error",
                theme_name=self.theme,
            )

    def _apply_fuel_bundle(self, bundle: FuelOptimizationBundle) -> None:
        self._fuel_bundle = bundle
        self._render_fuel_view()
        self._render_report_view()
        self._render_global_summary()

    def _apply_ev_bundle(self, bundle: EvRouteOptimizationBundle) -> None:
        self._ev_route_bundle = bundle
        self._render_ev_route_view()

    def _apply_nearby_bundle(self, bundle: NearbyFuelBundle) -> None:
        self._nearby_bundle = bundle
        self._render_nearby_fuel_view()

    @work(thread=True, exclusive=True, group="elec-calc")
    def _run_elec_ev_solar_worker(self, *, demo: bool) -> None:
        try:
            if demo:
                res = run_electricity_simulation(
                    demo=True,
                    km_mensuales_ev=Decimal("1000"),
                    potencia_cargador_kw=Decimal("3.7"),
                    placas_kwp=Decimal("3.0"),
                    coste_instalacion_solar_eur=Decimal("4800"),
                )
            else:
                csv_raw = self.query_one("#elec-in-csv", Input).value.strip()
                csv_path = Path(csv_raw) if csv_raw else None
                km_ev = _parse_optional_decimal(
                    self.query_one("#elec-in-ev-km", Input).value
                ) or Decimal("0")
                charger_kw = _parse_optional_decimal(
                    self.query_one("#elec-in-charger", Input).value
                ) or Decimal("3.7")
                kwp = _parse_optional_decimal(
                    self.query_one("#elec-in-kwp", Input).value
                ) or Decimal("0")
                solar_cost = _parse_optional_decimal(
                    self.query_one("#elec-in-solar-cost", Input).value
                )
                bat_kwh = _parse_optional_decimal(
                    self.query_one("#elec-in-battery", Input).value
                ) or Decimal("0")
                zone = str(self.query_one("#elec-in-zone", Select).value)
                res = run_electricity_simulation(
                    demo=csv_path is None,
                    datadis_hourly_path=csv_path,
                    km_mensuales_ev=km_ev,
                    potencia_cargador_kw=charger_kw,
                    placas_kwp=kwp,
                    zona_solar=zone,
                    coste_instalacion_solar_eur=solar_cost,
                    bateria_solar_kwh=bat_kwh,
                )

            def _apply() -> None:
                self._bundle = res
                self._render_kpis()
                self._populate_table()
                self._render_ev_solar_panel()
                self._render_report_view()
                self._render_global_summary()

            self.call_from_thread(_apply)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#elec-ev-banner", StatusBanner).set_status,
                "Error simulando EV/Solar",
                _escape_markup(str(exc))[:140],
                role="error",
                theme_name=self.theme,
            )

    @work(thread=True, exclusive=True, group="heat-calc")
    def _run_heating_calc_worker(self) -> None:
        try:
            m2 = _parse_optional_decimal(self.query_one("#heat-in-m2", Input).value)
            zone = str(self.query_one("#heat-in-zone", Select).value)
            insul = str(self.query_one("#heat-in-insulation", Select).value)
            current = str(self.query_one("#heat-in-current", Select).value)
            sw_cost = _parse_optional_decimal(self.query_one("#heat-in-cost", Input).value)
            res = run_heating_comparison(
                surface_m2=m2,
                climate_zone=zone,
                insulation=insul,
                current_system=current,
                switch_cost_eur=sw_cost,
                offline=self._demo,
            )

            def _apply() -> None:
                self._heating_output = res
                self._render_heating_view()

            self.call_from_thread(_apply)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#heat-verdict-banner", StatusBanner).set_status,
                "Error comparando calefacción",
                _escape_markup(str(exc))[:140],
                role="error",
                theme_name=self.theme,
            )

    @work(thread=True, exclusive=True, group="telco-calc")
    def _run_telco_calc_worker(self) -> None:
        try:
            fiber_raw = self.query_one("#telco-in-fiber", Input).value.strip()
            mobiles_raw = self.query_one("#telco-in-mobiles", Input).value.strip()
            curr_val = _parse_optional_decimal(self.query_one("#telco-in-current", Input).value)
            pen_val = _parse_optional_decimal(self.query_one("#telco-in-penalty", Input).value)
            months_raw = self.query_one("#telco-in-months", Input).value.strip()
            mobile_reqs = [
                MobileLineRequirement(min_gb=int(p.strip()))
                for p in mobiles_raw.split(",")
                if p.strip()
            ]
            res = run_telco_optimization(
                min_fiber_mbps=int(fiber_raw) if fiber_raw else 600,
                mobile_lines=mobile_reqs or None,
                current_monthly_eur=curr_val,
                cancellation_penalty_eur=pen_val,
                remaining_commitment_months=int(months_raw) if months_raw else None,
                offline=self._demo,
            )

            def _apply() -> None:
                self._telco_output = res
                self._render_telco_view()
                self._render_report_view()
                self._render_global_summary()

            self.call_from_thread(_apply)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#telco-permanence-banner", StatusBanner).set_status,
                "Error optimizando telco",
                _escape_markup(str(exc))[:140],
                role="error",
                theme_name=self.theme,
            )

    @work(thread=True, exclusive=True, group="ded-calc")
    def _run_deductible_calc_worker(self) -> None:
        try:
            comp = _parse_optional_decimal(self.query_one("#ded-in-comp", Input).value)
            ded_p = _parse_optional_decimal(self.query_one("#ded-in-ded-prem", Input).value)
            ded_a = _parse_optional_decimal(self.query_one("#ded-in-ded-amt", Input).value)
            tp = _parse_optional_decimal(self.query_one("#ded-in-tp", Input).value)
            val = _parse_optional_decimal(self.query_one("#ded-in-val", Input).value)
            res = run_insurance_deductible_analysis(
                comprehensive_premium_eur=comp,
                deductible_premium_eur=ded_p,
                deductible_amount_eur=ded_a,
                third_party_premium_eur=tp,
                vehicle_market_value_eur=val,
            )

            def _apply() -> None:
                self._deductible_result = res
                self._render_deductible_view()

            self.call_from_thread(_apply)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#ded-value-banner", StatusBanner).set_status,
                "Error calculando franquicia",
                _escape_markup(str(exc))[:140],
                role="error",
                theme_name=self.theme,
            )

    @work(thread=True, exclusive=True, group="mort-mode")
    def _switch_mortgage_mode_worker(self, mode: str) -> None:
        try:
            res: MortgageOutputPayload
            if mode == "prepayment":
                res = run_mortgage_prepayment(demo=True)
            elif mode == "switch":
                res = run_mortgage_switch(demo=True)
            else:
                res = run_mortgage_bonuses(demo=True)

            def _apply() -> None:
                self._mortgage_mode = mode
                self._mortgage_result = res
                self._apply_mode_visibility()
                self._render_mortgage_view()
                self._render_report_view()
                self._render_global_summary()

            self.call_from_thread(_apply)
        except Exception as exc:
            self.call_from_thread(
                self.query_one("#mortgage-warnings-panel", Static).update,
                f"Error cargando modo hipoteca: {_escape_markup(str(exc))}",
            )

    def _focus_active_tab(self, tab_id: str) -> None:
        if tab_id == "tab-report":
            self.query_one("#btn-report-demo", Button).focus()
        elif tab_id == "tab-fuel":
            self.query_one("#fuel-table", DataTable).focus()
        elif tab_id == "tab-electricity":
            self.query_one("#tariffs-table", DataTable).focus()
        elif tab_id == "tab-gas":
            tbl = "#heat-table" if self._gas_mode == "heating" else "#gas-table"
            self.query_one(tbl, DataTable).focus()
        elif tab_id == "tab-telco":
            self.query_one("#telco-table", DataTable).focus()
        elif tab_id == "tab-insurance":
            tbl = "#ded-table" if self._ins_mode == "deductible" else "#insurance-table"
            self.query_one(tbl, DataTable).focus()
        elif tab_id == "tab-mortgage":
            self.query_one("#mortgage-table", DataTable).focus()
        elif tab_id == "tab-profile":
            self.query_one("#profile-territorio", Select).focus()

    def action_load_demo_all(self) -> None:
        """Carga datos demo offline en todas las pestañas (tecla d)."""
        self._load_demo_worker()

    def action_open_palette(self) -> None:
        """Abre la paleta filtrable de comandos (Ctrl+K)."""

        def _on_select(cmd_id: str | None) -> None:
            if not cmd_id:
                return
            if cmd_id.startswith("tab:"):
                self.action_show_tab(cmd_id.removeprefix("tab:"))
            elif cmd_id == "mode:fuel:combustion":
                self._fuel_mode = "combustion"
                self._apply_mode_visibility()
                self._render_fuel_view()
                self.action_show_tab("tab-fuel")
            elif cmd_id == "mode:fuel:ev":
                self._fuel_mode = "ev"
                self._apply_mode_visibility()
                self._render_fuel_view()
                self.action_show_tab("tab-fuel")
            elif cmd_id == "mode:fuel:nearby":
                self._fuel_mode = "nearby"
                self._apply_mode_visibility()
                self._render_fuel_view()
                self.action_show_tab("tab-fuel")
            elif cmd_id == "mode:elec:tariffs":
                self._elec_mode = "tariffs"
                self._apply_mode_visibility()
                self.action_show_tab("tab-electricity")
            elif cmd_id == "mode:elec:evsolar":
                self._elec_mode = "evsolar"
                self._apply_mode_visibility()
                self._render_ev_solar_panel()
                self.action_show_tab("tab-electricity")
            elif cmd_id == "mode:gas:tariff":
                self._gas_mode = "tariff"
                self._apply_mode_visibility()
                self._render_gas_view()
                self.action_show_tab("tab-gas")
            elif cmd_id == "mode:gas:heating":
                self._gas_mode = "heating"
                self._apply_mode_visibility()
                self._render_heating_view()
                self.action_show_tab("tab-gas")
            elif cmd_id == "mode:ins:audit":
                self._ins_mode = "audit"
                self._apply_mode_visibility()
                self._render_insurance_view()
                self.action_show_tab("tab-insurance")
            elif cmd_id == "mode:ins:deductible":
                self._ins_mode = "deductible"
                self._apply_mode_visibility()
                self._render_deductible_view()
                self.action_show_tab("tab-insurance")
            elif cmd_id.startswith("mode:mortgage:"):
                self.action_show_tab("tab-mortgage")
                self._switch_mortgage_mode_worker(cmd_id.removeprefix("mode:mortgage:"))
            elif cmd_id == "action:demo":
                self.action_load_demo_all()
            elif cmd_id == "action:reload_db":
                self._reload_sqlite_worker()
            elif cmd_id == "action:theme":
                self.action_toggle_theme()
            elif cmd_id == "action:qr":
                self.action_show_qr_modal()
            elif cmd_id == "action:help":
                self.action_show_help()
            elif cmd_id == "action:quit":
                self.exit()

        self.push_screen(CommandPaletteScreen(), _on_select)

    def action_toggle_theme(self) -> None:
        """Alterna entre el tema oscuro y claro de marca peseta (tecla t)."""
        self.theme = LIGHT_THEME_NAME if self.theme == DARK_THEME_NAME else DARK_THEME_NAME
        self.query_one(BrandHeader).refresh_theme(self.theme)
        for widget in self.query(KpiCard):
            widget.refresh_theme(self.theme)
        for chart in self.query(BarComparisonChart):
            chart.refresh_theme(self.theme)
        for spark in self.query(SparklineTrend):
            spark.refresh_theme(self.theme)
        for banner in self.query(StatusBanner):
            banner.refresh_theme(self.theme)
        self._refresh_all_views()

    def action_toggle_breakdown_mode(self) -> None:
        """Alterna entre vista compacta y detallada de subperiodos fiscales (tecla r)."""
        self._detailed_breakdown = not self._detailed_breakdown
        if self._selected_offer_id is not None:
            self._render_fiscal_breakdown(self._selected_offer_id)
        if self._selected_gas_offer_id is not None:
            self._render_gas_fiscal_breakdown(self._selected_gas_offer_id)

    def action_prev_tab(self) -> None:
        """Cambia a la pestaña anterior (tecla [)."""
        tabs = self.query_one("#main-tabs", TabbedContent)
        cur = tabs.active
        idx = _TAB_ORDER.index(cur) if cur in _TAB_ORDER else 0
        self.action_show_tab(_TAB_ORDER[(idx - 1) % len(_TAB_ORDER)])

    def action_next_tab(self) -> None:
        """Cambia a la pestaña siguiente (tecla ])."""
        tabs = self.query_one("#main-tabs", TabbedContent)
        cur = tabs.active
        idx = _TAB_ORDER.index(cur) if cur in _TAB_ORDER else 0
        self.action_show_tab(_TAB_ORDER[(idx + 1) % len(_TAB_ORDER)])

    def action_show_tab(self, tab_id: str) -> None:
        """Cambia la pestaña activa mediante atajos numéricos 1..8 o paleta."""
        if tab_id not in _TAB_ORDER:
            return
        tabs = self.query_one("#main-tabs", TabbedContent)
        tabs.active = tab_id
        self._focus_active_tab(tab_id)

    def action_show_qr_modal(self) -> None:
        """Abre la pantalla modal con el QR de Google Maps completo (tecla m)."""
        if self._active_qr_text is None:
            return
        self.push_screen(
            QrModalScreen(
                title=self._active_qr_title or "QR Google Maps",
                qr_text=self._active_qr_text,
            )
        )

    def action_show_help(self) -> None:
        """Abre la pantalla modal de ayuda y estado del entorno (tecla ?)."""
        degraded = bool(
            (self._bundle is not None and self._bundle.output.degraded_mode)
            or (self._fuel_bundle is not None and self._fuel_bundle.result.degraded_mode)
            or (self._gas_bundle is not None and self._gas_bundle.output.degraded_mode)
            or (self._telco_output is not None and self._telco_output.degraded_mode)
            or (self._mortgage_result is not None and self._mortgage_result.degraded_mode)
        )
        mode_label, vps_status, ai_status = _runtime_environment_status(
            demo=self._demo,
            degraded=degraded,
        )
        self.push_screen(
            HelpModalScreen(
                mode_label=mode_label,
                vps_status=vps_status,
                ai_status=ai_status,
            )
        )
