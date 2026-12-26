"""Interfaz TUI interactiva en Textual para Electricidad, Carburantes, Seguros y Gas."""

import importlib.util
import os
from decimal import Decimal, InvalidOperation
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from peseta_cli.services.electricity import ElectricitySimulationBundle, run_electricity_simulation
from peseta_cli.services.fuel import (
    FuelOptimizationBundle,
    render_qr_unicode,
    run_fuel_optimization,
)
from peseta_cli.services.gas import GasSimulationBundle, run_gas_simulation
from peseta_cli.services.insurance import InsuranceAuditBundle, run_insurance_audit
from peseta_cli.services.mortgage import run_mortgage_bonuses
from peseta_cli.services.profile import configure_profile, load_profile_readonly, reset_profile
from peseta_cli.services.telco import run_telco_optimization
from peseta_core.fuel import RankedFuelStop, StationCandidate
from peseta_core.insurance import (
    CancellationLetterResult,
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
from peseta_core.telco import TelcoCombination, TelcoOptimizationOutput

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
    "tab-electricity",
    "tab-fuel",
    "tab-insurance",
    "tab-gas",
    "tab-telco",
    "tab-mortgage",
    "tab-profile",
)


def _format_territory_label(code: str) -> str:
    return _TERRITORY_LABELS.get(code.upper(), code)


def _truncate(text: str, max_len: int) -> str:
    return text if len(text) <= max_len else f"{text[: max_len - 1]}…"


def _escape_markup(text: str) -> str:
    """Escapa corchetes (incluidos marcadores en MAYÚSCULAS como [DNI/NIE]) en Textual."""
    return text.replace("[", r"\[")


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

    DEFAULT_CSS: ClassVar[str] = """
    HelpModalScreen {
        align: center middle;
        background: rgba(15, 23, 42, 0.80);
    }

    #help-dialog {
        width: 80;
        max-width: 94%;
        height: auto;
        max-height: 88%;
        border: round #38bdf8;
        background: #1e293b;
        color: #e2e8f0;
        padding: 1 2;
        overflow-y: auto;
    }
    """

    def __init__(self, *, mode_label: str, vps_status: str | None = None, ai_status: str) -> None:
        super().__init__()
        self._mode_label = mode_label
        self._vps_status = vps_status
        self._ai_status = ai_status

    def compose(self) -> ComposeResult:
        """Compone el cuadro de ayuda modal sin alterar el estado de la app."""
        content = (
            "[bold #38bdf8]Ayuda y Estado — peseta[/bold #38bdf8]\n\n"
            "[bold]Atajos de teclado:[/bold]\n"
            "  • [bold]1 / 2 / 3 / 4 / 5 / 6 / 7[/bold]  "
            "Cambiar entre Luz, Ruta, Seguros, Gas, Telco, Perfil e Hipoteca\n"
            "  • [bold][ / ][/bold]                  "
            "Ir a la pestaña anterior o siguiente\n"
            "  • [bold]Tab / Shift+Tab[/bold]        "
            "Mover el foco entre pestañas, tablas y campos de formulario\n"
            "  • [bold]↑ / ↓[/bold]                  "
            "Navegar por filas de tarifas, paradas o pólizas\n"
            "  • [bold]r[/bold]                      Alternar detalle de subperiodos fiscales\n"
            "  • [bold]m[/bold]                      "
            "Ver QR de Google Maps completo (pestaña Ruta)\n"
            "  • [bold]?[/bold]                      Abrir o cerrar esta pantalla de ayuda\n"
            "  • [bold]q[/bold]                      Salir de peseta\n\n"
            "[bold]Verticales disponibles:[/bold]\n"
            "  1. [cyan]Luz (2.0TD)[/cyan]: comparativa al céntimo + potencia óptima (ICP)\n"
            "  2. [cyan]Ruta (Gasolina / EV)[/cyan]: repostaje o recarga rápida y QR Maps\n"
            "  3. [cyan]Seguros[/cyan]: auditoría, citas PDF, art. 22 LCS y borrador DGSFP\n"
            "  4. [cyan]Gas Natural[/cyan]: peajes RL.1/RL.2/RL.3, TUR BOE, IEH e IVA\n"
            "  5. [cyan]Telco[/cyan]: fibra, fijo, móvil y streaming (17 operadores)\n"
            "  6. [cyan]Perfil[/cyan]: preferencias locales (territorio, bono, coche/EV y MCP)\n"
            "  7. [cyan]Hipoteca[/cyan]: "
            "bonificaciones, amortización parcial y subrogación (BdE)\n\n"
            "[bold]Flujos CLI v0.7.x:[/bold]\n"
            "  • [cyan]peseta gas calefaccion[/cyan]  "
            "Comparativa gas, aerotermia, eléctrico y gasóleo C\n"
            "  • [cyan]peseta seguros franquicia[/cyan]  "
            "Calculadora de franquicia y punto de equilibrio\n"
            "  • [cyan]peseta ruta --pasando-por[/cyan]  "
            "Ruta optimizada con paradas intermedias\n"
            "  • [cyan]peseta luz --csv --placas-kwp / --km-mensuales-ev[/cyan]  "
            "Simulación solar y EV\n\n"
            "[bold]Estado actual del entorno:[/bold]\n"
            f"  • Modo:        {self._mode_label}\n"
            + (f"  • Servidor:    {self._vps_status}\n" if self._vps_status is not None else "")
            + f"  • peseta\\[ai]:  {self._ai_status}\n\n"
            "[dim]Pulsa Esc, ? o Enter para cerrar esta ventana.[/dim]"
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

    DEFAULT_CSS: ClassVar[str] = """
    QrModalScreen {
        align: center middle;
        background: rgba(15, 23, 42, 0.85);
    }

    #qr-dialog {
        width: auto;
        max-width: 96%;
        height: auto;
        max-height: 94%;
        border: round #38bdf8;
        background: #1e293b;
        color: #e2e8f0;
        padding: 0 2;
        overflow-y: auto;
    }

    #qr-modal-body {
        width: auto;
        height: auto;
    }
    """

    def __init__(self, *, title: str, qr_text: str) -> None:
        super().__init__()
        self._title = title
        self._qr_text = qr_text

    def compose(self) -> ComposeResult:
        """Compone el cuadro modal con el código QR completo."""
        qr_lines = self._qr_text.splitlines()
        max_qr_cols = max((len(line) for line in qr_lines), default=40)
        target_w = min(114, max(len(self._title), max_qr_cols, 34) + 6)
        content = (
            f"[bold #38bdf8]{_escape_markup(self._title)}[/bold #38bdf8]\n"
            f"{self._qr_text}\n"
            "[dim]Pulsa Esc, m o Enter para cerrar.[/dim]"
        )
        dialog = Vertical(id="qr-dialog")
        dialog.styles.width = target_w
        with dialog:
            yield Static(content, id="qr-modal-body")

    def action_dismiss_modal(self) -> None:
        """Cierra la modal del QR sin salir de la aplicación."""
        self.dismiss(None)


class PesetaApp(App[None]):
    """Aplicación TUI principal de peseta (Electricidad 2.0TD, Carburantes, Seguros y Gas)."""

    TITLE = "peseta — Auditor y Optimizador Local-First"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Salir"),
        Binding("r", "toggle_breakdown_mode", "Detalle fiscal"),
        Binding("m", "show_qr_modal", "QR Ruta"),
        Binding("question_mark", "show_help", "Ayuda", key_display="?"),
        Binding("left_square_bracket", "prev_tab", "Pestaña ant.", key_display="["),
        Binding("right_square_bracket", "next_tab", "Pestaña sig.", key_display="]"),
        Binding("1", "show_tab('tab-electricity')", "Luz"),
        Binding("2", "show_tab('tab-fuel')", "Ruta"),
        Binding("3", "show_tab('tab-insurance')", "Seguros"),
        Binding("4", "show_tab('tab-gas')", "Gas"),
        Binding("5", "show_tab('tab-telco')", "Telco"),
        Binding("6", "show_tab('tab-profile')", "Perfil"),
        Binding("7", "show_tab('tab-mortgage')", "Hipoteca"),
    ]

    DEFAULT_CSS: ClassVar[str] = """
    Screen {
        background: #0f172a;
        color: #e2e8f0;
    }

    #global-summary-bar {
        height: 1;
        background: #1e293b;
        color: #e2e8f0;
        padding: 0 1;
        margin: 0 1;
    }

    #kpi-row, #fuel-kpi-row, #insurance-kpi-row, #gas-kpi-row, #telco-kpi-row, #mortgage-kpi-row {
        height: 5;
        margin: 0 1;
    }

    .kpi-card {
        width: 1fr;
        height: 100%;
        border: round #38bdf8;
        background: #1e293b;
        padding: 0 1;
        margin-right: 1;
    }

    .kpi-card:last-child {
        margin-right: 0;
    }

    #main-tabs {
        height: 1fr;
        margin: 0 1;
    }

    #tariffs-table, #fuel-table, #insurance-table, #gas-table, #telco-table, #mortgage-table {
        height: 9;
        min-height: 6;
        border: round #475569;
        background: #0f172a;
    }

    #fuel-table {
        height: 7;
        min-height: 5;
    }

    #details-row, #fuel-details-row, #insurance-details-row,
    #gas-details-row, #telco-details-row, #mortgage-details-row {
        height: 1fr;
        min-height: 6;
        margin-top: 1;
    }

    #fuel-details-row {
        margin-top: 0;
    }

    .detail-box {
        width: 1fr;
        height: 100%;
        border: round #475569;
        background: #1e293b;
        padding: 0 1;
        margin-right: 1;
        overflow-y: auto;
    }

    .detail-box:last-child {
        margin-right: 0;
    }

    #profile-status-banner {
        height: 1;
        background: #1e293b;
        color: #e2e8f0;
        padding: 0 1;
        margin: 0 1;
    }

    #profile-scroll {
        height: 1fr;
        min-height: 12;
        margin: 0 1;
        overflow-y: auto;
    }

    #profile-form-row {
        height: auto;
        margin-top: 1;
    }

    #profile-ev-row {
        height: auto;
        margin-top: 1;
    }

    #profile-fuel-row {
        height: auto;
        margin-top: 1;
    }

    .profile-col {
        width: 1fr;
        height: auto;
        border: round #38bdf8;
        background: #1e293b;
        padding: 0 1;
        margin-right: 1;
    }

    .profile-col:last-child {
        margin-right: 0;
    }

    .profile-col-title {
        height: 1;
        text-style: bold;
        color: #38bdf8;
    }

    .profile-field-row {
        height: 3;
        align: left middle;
    }

    .profile-label {
        width: 15;
        height: 3;
        content-align: left middle;
        color: #cbd5e1;
    }

    .profile-control {
        width: 1fr;
    }

    #profile-actions {
        height: 3;
        margin: 1 1 0 1;
    }

    #profile-actions Button {
        margin-right: 2;
    }

    #profile-feedback {
        height: 1;
        padding: 0 1;
        margin: 0 1;
    }

    DataTable:focus {
        border: heavy #38bdf8;
    }

    Input:focus, Select:focus, Button:focus, Tab:focus {
        border: tall #facc15;
    }
    """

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
        initial_tab: str = "tab-electricity",
    ) -> None:
        super().__init__()
        self._demo = demo
        self._bundle = bundle
        self._fuel_bundle = fuel_bundle
        self._insurance_bundle = insurance_bundle
        self._renewal_result = renewal_result
        self._cancellation_result = cancellation_result
        self._gas_bundle = gas_bundle
        self._telco_output = telco_output
        self._mortgage_result = mortgage_result
        self._initial_tab = initial_tab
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

    def compose(self) -> ComposeResult:
        """Compone la barra de resumen global y las 4 pestañas verticales."""
        yield Header(show_clock=False)
        yield Static("", id="global-summary-bar")

        with TabbedContent(id="main-tabs", initial=self._initial_tab):
            with TabPane("Luz", id="tab-electricity"):
                with Horizontal(id="kpi-row"):
                    yield Static("", id="kpi-annual-spend", classes="kpi-card")
                    yield Static("", id="kpi-best-offer", classes="kpi-card")
                    yield Static("", id="kpi-savings", classes="kpi-card")
                    yield Static("", id="kpi-power", classes="kpi-card")
                yield DataTable(id="tariffs-table", cursor_type="row")
                with Horizontal(id="details-row"):
                    yield Static("", id="fiscal-breakdown", classes="detail-box")
                    yield Static("", id="warnings-panel", classes="detail-box")

            with TabPane("Ruta", id="tab-fuel"):
                with Horizontal(id="fuel-kpi-row"):
                    yield Static("", id="fuel-kpi-route", classes="kpi-card")
                    yield Static("", id="fuel-kpi-cost", classes="kpi-card")
                    yield Static("", id="fuel-kpi-savings", classes="kpi-card")
                    yield Static("", id="fuel-kpi-detour", classes="kpi-card")
                yield DataTable(id="fuel-table", cursor_type="row")
                with Horizontal(id="fuel-details-row"):
                    yield Static("", id="fuel-stop-detail", classes="detail-box")
                    yield Static("", id="fuel-qr-panel", classes="detail-box")

            with TabPane("Seguros", id="tab-insurance"):
                with Horizontal(id="insurance-kpi-row"):
                    yield Static("", id="ins-kpi-current", classes="kpi-card")
                    yield Static("", id="ins-kpi-best", classes="kpi-card")
                    yield Static("", id="ins-kpi-savings", classes="kpi-card")
                    yield Static("", id="ins-kpi-deadline", classes="kpi-card")
                yield DataTable(id="insurance-table", cursor_type="row")
                with Horizontal(id="insurance-details-row"):
                    yield Static("", id="ins-detail-panel", classes="detail-box")
                    yield Static("", id="ins-exclusions-panel", classes="detail-box")

            with TabPane("Gas", id="tab-gas"):
                with Horizontal(id="gas-kpi-row"):
                    yield Static("", id="gas-kpi-spend", classes="kpi-card")
                    yield Static("", id="gas-kpi-best", classes="kpi-card")
                    yield Static("", id="gas-kpi-savings", classes="kpi-card")
                    yield Static("", id="gas-kpi-toll", classes="kpi-card")
                yield DataTable(id="gas-table", cursor_type="row")
                with Horizontal(id="gas-details-row"):
                    yield Static("", id="gas-fiscal-breakdown", classes="detail-box")
                    yield Static("", id="gas-warnings-panel", classes="detail-box")

            with TabPane("Telco", id="tab-telco"):
                with Horizontal(id="telco-kpi-row"):
                    yield Static("", id="telco-kpi-best", classes="kpi-card")
                    yield Static("", id="telco-kpi-monthly", classes="kpi-card")
                    yield Static("", id="telco-kpi-savings", classes="kpi-card")
                    yield Static("", id="telco-kpi-split", classes="kpi-card")
                yield DataTable(id="telco-table", cursor_type="row")
                with Horizontal(id="telco-details-row"):
                    yield Static("", id="telco-detail-panel", classes="detail-box")
                    yield Static("", id="telco-warnings-panel", classes="detail-box")

            with TabPane("Hipoteca", id="tab-mortgage"):
                with Horizontal(id="mortgage-kpi-row"):
                    yield Static("", id="mortgage-kpi-type", classes="kpi-card")
                    yield Static("", id="mortgage-kpi-rate", classes="kpi-card")
                    yield Static("", id="mortgage-kpi-savings", classes="kpi-card")
                    yield Static("", id="mortgage-kpi-payment", classes="kpi-card")
                yield DataTable(id="mortgage-table", cursor_type="row")
                with Horizontal(id="mortgage-details-row"):
                    yield Static("", id="mortgage-detail-panel", classes="detail-box")
                    yield Static("", id="mortgage-warnings-panel", classes="detail-box")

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

    def on_mount(self) -> None:
        """Carga las vistas iniciales al montar la aplicación."""
        if self._bundle is None and self._demo:
            self._bundle = run_electricity_simulation(demo=True)
        if self._fuel_bundle is None and self._demo:
            self._fuel_bundle = run_fuel_optimization(demo=True)
        if self._insurance_bundle is None and self._demo:
            self._insurance_bundle = run_insurance_audit(demo=True)
        if self._gas_bundle is None and self._demo:
            self._gas_bundle = run_gas_simulation(demo=True)
        if self._telco_output is None and self._demo:
            self._telco_output = run_telco_optimization(demo=True)
        if self._mortgage_result is None and self._demo:
            self._mortgage_result = run_mortgage_bonuses(demo=True)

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
        else:
            profile = "Sesión vacía"
        if self._demo:
            self.sub_title = f"MODO DEMO OFFLINE · {profile}"
        else:
            self.sub_title = profile

        self._render_global_summary()
        self._render_kpis()
        self._populate_table()
        self._render_warnings()

        if self._row_offer_ids:
            self._selected_offer_id = self._row_offer_ids[0]
            self._render_fiscal_breakdown(self._selected_offer_id)

        self._render_fuel_view()
        self._render_insurance_view()
        self._render_gas_view()
        self._render_telco_view()
        self._render_mortgage_view()
        self._load_profile_into_form()

        focus_map = {
            "tab-electricity": "#tariffs-table",
            "tab-fuel": "#fuel-table",
            "tab-insurance": "#insurance-table",
            "tab-gas": "#gas-table",
            "tab-telco": "#telco-table",
            "tab-mortgage": "#mortgage-table",
            "tab-profile": "#profile-territorio",
        }
        target_selector = focus_map.get(self._initial_tab, "#tariffs-table")
        if target_selector == "#profile-territorio":
            self.query_one(target_selector, Select).focus()
        else:
            self.query_one(target_selector, DataTable).focus()

    def _render_global_summary(self) -> None:
        elec_sav = Decimal("0.00")
        if self._bundle is not None:
            rep = self._bundle.output.report
            t_sav = rep.best_offer.savings_annual_eur if rep.best_offer else Decimal("0.00")
            p_sav = rep.power_recommendation.estimated_annual_savings_eur
            elec_sav = max(Decimal("0.00"), t_sav) + max(Decimal("0.00"), p_sav)

        gas_sav = Decimal("0.00")
        if self._gas_bundle is not None and self._gas_bundle.output.best_offer is not None:
            gas_sav = max(Decimal("0.00"), self._gas_bundle.output.best_offer.savings_annual_eur)

        ins_sav = Decimal("0.00")
        if self._insurance_bundle is not None:
            ins_sav = max(Decimal("0.00"), self._insurance_bundle.result.best_annual_savings_eur)

        fuel_sav = Decimal("0.00")
        if self._fuel_bundle is not None and self._fuel_bundle.result.best_stop is not None:
            fuel_sav = max(
                Decimal("0.00"),
                self._fuel_bundle.result.best_stop.estimated_savings_eur,
            )

        telco_sav = Decimal("0.00")
        if self._telco_output is not None:
            telco_sav = max(Decimal("0.00"), self._telco_output.annual_savings_eur)

        mortgage_sav = Decimal("0.00")
        if self._mortgage_result is not None:
            mortgage_sav = max(Decimal("0.00"), self._mortgage_result.estimated_annual_savings_eur)

        combined = elec_sav + gas_sav + ins_sav + telco_sav + mortgage_sav
        badge = "DEMO OFFLINE" if self._demo else "LIVE"
        self.query_one("#global-summary-bar", Static).update(
            f"[bold #4ade80]Ahorro anual: {combined:.2f}€[/bold #4ade80] "
            f"[dim](Luz {elec_sav:.0f}·Gas {gas_sav:.0f}·Seg {ins_sav:.0f}·"
            f"Tel {telco_sav:.0f}·Hip {mortgage_sav:.0f}|Ruta +{fuel_sav:.2f}€)[/dim] · "
            f"[bold #38bdf8]\\[{badge}][/bold #38bdf8] · [dim]? Ayuda[/dim]"
        )

    def _render_kpis(self) -> None:
        if self._bundle is None:
            self.query_one("#kpi-annual-spend", Static).update(
                "[bold #38bdf8]Gasto anual actual[/bold #38bdf8]\nEjecuta 'peseta luz' o '--demo'"
            )
            self.query_one("#kpi-best-offer", Static).update(
                "[bold #38bdf8]Mejor oferta[/bold #38bdf8]\n—"
            )
            self.query_one("#kpi-savings", Static).update(
                "[bold #4ade80]Ahorro potencial anual[/bold #4ade80]\n—"
            )
            self.query_one("#kpi-power", Static).update(
                "[bold #38bdf8]Potencia contratada[/bold #38bdf8]\n—"
            )
            return

        out = self._bundle.output
        report = out.report
        proj_tag = " (proy.)" if out.is_annual_projection else ""

        self.query_one("#kpi-annual-spend", Static).update(
            f"[bold #38bdf8]Gasto anual actual{proj_tag}[/bold #38bdf8]\n"
            f"[bold]{report.baseline_annualized_eur:.2f} EUR/año[/bold]\n"
            f"[dim]Periodo ({out.billing_days}d): {report.baseline_total_eur:.2f} EUR[/dim]"
        )

        if report.best_offer is not None:
            best = report.best_offer
            best_text = (
                f"[bold #38bdf8]Mejor oferta[/bold #38bdf8]\n"
                f"[bold]{best.marketer}[/bold] ({best.annualized_eur:.2f} EUR/año)\n"
                f"[dim]{best.tariff_name} · {_MODE_LABELS[best.mode]}[/dim]"
            )
            tariff_savings = best.savings_annual_eur
        else:
            best_text = "[bold #38bdf8]Mejor oferta[/bold #38bdf8]\nSin ofertas"
            tariff_savings = report.power_recommendation.estimated_annual_savings_eur

        self.query_one("#kpi-best-offer", Static).update(best_text)

        power = report.power_recommendation
        total_potential = tariff_savings + max(power.estimated_annual_savings_eur, Decimal("0"))
        self.query_one("#kpi-savings", Static).update(
            f"[bold #4ade80]Ahorro potencial anual{proj_tag}[/bold #4ade80]\n"
            f"[bold #4ade80]{total_potential:.2f} EUR/año[/bold #4ade80]\n"
            f"[dim]Tarifa: {tariff_savings:.2f} + "
            f"Potencia: {power.estimated_annual_savings_eur:.2f}[/dim]"
        )

        conf_label = (
            "[green]EXACTA (Maxímetro)[/green]"
            if power.confidence == "exact"
            else "[yellow]ORIENTATIVA (sin max.)[/yellow]"
        )
        self.query_one("#kpi-power", Static).update(
            f"[bold #38bdf8]Potencia contratada[/bold #38bdf8]\n"
            f"{power.current_p1_kw}/{power.current_p2_kw} → "
            f"[bold]{power.recommended_p1_kw}/{power.recommended_p2_kw} kW[/bold]\n"
            f"{conf_label}"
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

        lines = [
            f"[bold #38bdf8]Desglose fiscal — {sim.marketer} ({sim.tariff_name})[/bold #38bdf8]",
            f"Periodo: {sim.start_date.isoformat()} .. {sim.end_date.isoformat()} "
            f"({sim.billing_days} días · {_format_territory_label(sim.territory)})",
            f"Potencia: {sim.power_eur:.2f} EUR  |  Energía ({sim.total_kwh:.2f} kWh): "
            f"{sim.energy_eur:.2f} EUR",
            f"Financ. Bono Social: {sim.bono_social_financing_eur:.2f} EUR  |  "
            f"Dto. Bono Social: -{sim.bono_social_discount_eur:.2f} EUR",
            f"IEE: {sim.iee_eur:.2f} EUR  |  Alquiler contador: {sim.meter_rental_eur:.2f} EUR  |  "
            f"IVA/IGIC/IPSI: {sim.vat_eur:.2f} EUR",
            f"[bold]Total periodo: {sim.total_eur:.2f} EUR[/bold]  "
            f"([dim]Anualizado: {sim.annualized_eur:.2f} EUR[/dim])",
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
            lines.append("\n[dim]Pulsa 'r' para ver el detalle por subperiodo fiscal.[/dim]")

        widget.update("\n".join(lines))

    def _render_warnings(self) -> None:
        if self._bundle is None:
            self.query_one("#fiscal-breakdown", Static).update(
                "Sin simulación eléctrica cargada en esta sesión."
            )
            self.query_one("#warnings-panel", Static).update(
                "Usa 'peseta --demo' o 'peseta luz <QR/PDF/CSV>'."
            )
            return

        out = self._bundle.output
        lines = ["[bold #fbbf24]Avisos y supuestos[/bold #fbbf24]"]
        if out.projection_note:
            lines.append(f"• [yellow]{out.projection_note}[/yellow]")
        for warning in out.warnings:
            lines.append(f"• [yellow]{warning}[/yellow]")
        for assumption in out.assumptions:
            lines.append(f"• [dim]{assumption}[/dim]")
        lines.append(f"\n[dim]Fuente: {out.source}[/dim]")
        self.query_one("#warnings-panel", Static).update("\n".join(lines))

    def _render_fuel_view(self) -> None:
        table: DataTable[str] = self.query_one("#fuel-table", DataTable)
        table.clear(columns=True)
        table.add_columns(
            "Est.",
            "Estación",
            "Municipio",
            "€/L",
            "Km",
            "Desvío",
            "Neto",
        )
        self._fuel_rows_by_id = {}

        if self._fuel_bundle is None:
            self.query_one("#fuel-kpi-route", Static).update(
                "[bold #38bdf8]Ruta[/bold #38bdf8]\nEjecuta 'peseta ruta' o '--demo'"
            )
            self.query_one("#fuel-kpi-cost", Static).update(
                "[bold #38bdf8]Coste neto[/bold #38bdf8]\n—"
            )
            self.query_one("#fuel-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro[/bold #4ade80]\n—"
            )
            self.query_one("#fuel-kpi-detour", Static).update(
                "[bold #38bdf8]Desvío[/bold #38bdf8]\n—"
            )
            self.query_one("#fuel-stop-detail", Static).update(
                "Sin ruta de carburantes cargada en esta sesión."
            )
            self.query_one("#fuel-qr-panel", Static).update(
                "Usa 'peseta --demo' para ver la ruta demo."
            )
            return

        res = self._fuel_bundle.result
        brand_tag = f" · {res.brand_filter_applied}" if res.brand_filter_applied else ""
        toll_tag = (
            " · Sin peajes" if res.avoid_tolls else (" · Peaje" if res.has_toll is True else "")
        )
        if res.tank_capacity_l is not None:
            meta_line = (
                f"{res.base_distance_km} km · Dep. {res.tank_capacity_l:.0f} L "
                f"({res.stops_required} par.){brand_tag}{toll_tag}"
            )
        else:
            meta_line = f"{res.base_distance_km} km · {res.liters_to_refuel} L{brand_tag}{toll_tag}"
        self.query_one("#fuel-kpi-route", Static).update(
            f"[bold #38bdf8]Ruta ({res.fuel_type})[/bold #38bdf8]\n"
            f"[bold]{self._fuel_bundle.scenario_label}[/bold]\n"
            f"[dim]{meta_line}[/dim]"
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
            self.query_one("#fuel-kpi-cost", Static).update(
                f"[bold #38bdf8]Itinerario ({res.stops_required} paradas)[/bold #38bdf8]\n"
                f"[bold]{net_txt}[/bold]\n"
                f"[dim]{res.total_liters_filled:.1f} L · lleg. ~{res.final_fuel_pct:.0f}%[/dim]"
            )
            self.query_one("#fuel-kpi-savings", Static).update(
                f"[bold #4ade80]Ahorro vs media ruta[/bold #4ade80]\n"
                f"[bold #4ade80]{sav_txt}[/bold #4ade80]\n"
                f"[dim]Media corredor: {avg_txt}[/dim]"
            )
            total_ext_km = sum((s.extra_km for s in res.stops), Decimal("0"))
            total_ext_min = sum((s.extra_min for s in res.stops), Decimal("0"))
            self.query_one("#fuel-kpi-detour", Static).update(
                f"[bold #38bdf8]Desvío total[/bold #38bdf8]\n"
                f"[bold]+{total_ext_km:.1f} km / +{total_ext_min:.1f} min[/bold]\n"
                f"[dim]Comb. desvío incl. en L[/dim]"
            )
        elif res.stops_required == 0 and res.tank_capacity_l is not None:
            self.query_one("#fuel-kpi-cost", Static).update(
                "[bold #4ade80]0 paradas necesarias[/bold #4ade80]\n"
                f"Llegada ~{res.final_fuel_pct:.1f}%\n"
                "[dim]Opciones abajo si quieres echar[/dim]"
            )
            self.query_one("#fuel-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro[/bold #4ade80]\n0.00 EUR"
            )
            self.query_one("#fuel-kpi-detour", Static).update(
                "[bold #38bdf8]Desvío[/bold #38bdf8]\n0.0 km"
            )
        elif res.best_stop is not None:
            best = res.best_stop
            self.query_one("#fuel-kpi-cost", Static).update(
                f"[bold #38bdf8]Coste neto óptimo[/bold #38bdf8]\n"
                f"[bold]{best.net_cost_eur:.2f} EUR[/bold]\n"
                f"[dim]{best.rotulo} ({best.price_eur_l:.3f} €/L)[/dim]"
            )
            avg_txt = (
                f"{res.corridor_avg_price_eur_l:.3f} €/L"
                if res.corridor_avg_price_eur_l is not None
                else "—"
            )
            self.query_one("#fuel-kpi-savings", Static).update(
                f"[bold #4ade80]Ahorro vs media ruta[/bold #4ade80]\n"
                f"[bold #4ade80]{best.estimated_savings_eur:+.2f} EUR[/bold #4ade80]\n"
                f"[dim]Media corredor: {avg_txt}[/dim]"
            )
            self.query_one("#fuel-kpi-detour", Static).update(
                f"[bold #38bdf8]Desvío real[/bold #38bdf8]\n"
                f"[bold]+{best.extra_km:.1f} km / +{best.extra_min:.1f} min[/bold]\n"
                f"[dim]Combustible desvío: {best.detour_fuel_l:.3f} L[/dim]"
            )
        else:
            self.query_one("#fuel-kpi-cost", Static).update(
                "[bold #38bdf8]Coste neto[/bold #38bdf8]\nSin parada"
            )
            self.query_one("#fuel-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro[/bold #4ade80]\n0.00 EUR"
            )
            self.query_one("#fuel-kpi-detour", Static).update(
                "[bold #38bdf8]Desvío[/bold #38bdf8]\n—"
            )

        ranked_ids = {stop.station_id for stop in res.stops}
        for stop in res.stops:
            if res.is_multistop:
                status = f"P{stop.rank} ({stop.liters_filled:.0f}L)"
            elif stop.rank == 1:
                status = "#1 ÓPT."
            elif stop.extra_km >= Decimal("5.0"):
                status = f"#{stop.rank} PENAL."
            else:
                status = f"#{stop.rank} OK"
            self._fuel_rows_by_id[stop.station_id] = (status, stop, None)
            table.add_row(
                status,
                _truncate(stop.rotulo, 18),
                _truncate(stop.municipality, 14),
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
                _truncate(cand.rotulo, 18),
                _truncate(cand.municipality, 14),
                f"{cand.price_eur_l:.3f}",
                f"{cand.distance_from_origin_km:.1f}",
                f"+{cand.extra_km:.1f}km",
                "Rango",
                key=cand.station_id,
            )

        first_key = next(iter(self._fuel_rows_by_id), None)
        if first_key is not None:
            self._render_fuel_stop_detail(first_key)

    def _render_fuel_stop_detail(self, station_id: str) -> None:
        if self._fuel_bundle is None or station_id not in self._fuel_rows_by_id:
            return
        res = self._fuel_bundle.result
        status, stop, cand = self._fuel_rows_by_id[station_id]
        detail_widget = self.query_one("#fuel-stop-detail", Static)
        qr_widget = self.query_one("#fuel-qr-panel", Static)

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
                f"[bold #38bdf8]{stop.rotulo}[/bold #38bdf8] ({status})",
                f"{stop.address} · {stop.municipality} ({stop.province}) · {stop.schedule}",
                cost_line,
                f"Ahorro estimado frente a media: "
                f"[bold]{stop.estimated_savings_eur:+.2f} EUR[/bold]",
                f"Google Maps: {qr_url}",
                f"Apple Maps:  {apple_url}",
            ]
            for warn in res.warnings:
                detail_lines.append(f"[yellow]• {warn}[/yellow]")
            detail_widget.update("\n".join(detail_lines))

            qr_text = render_qr_unicode(qr_url)
            self._active_qr_title = (
                f"QR Maps — Itinerario ({res.stops_required} paradas)"
                if res.is_multistop
                else f"QR Maps — {stop.rotulo}"
            )
            self._active_qr_text = qr_text
            qr_widget.update(
                f"[bold #38bdf8]QR Maps[/bold #38bdf8] [dim](tecla 'm' = QR completo)[/dim]\n"
                f"{qr_text}"
            )
            return

        if cand is not None:
            safe_km = (
                (res.remaining_range_km * Decimal("0.90")).quantize(Decimal("0.1"))
                if res.remaining_range_km is not None
                else None
            )
            detail_widget.update(
                f"[bold #f87171]{cand.rotulo}[/bold #f87171] ({status} — DESCARTADA)\n"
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
                    f"[bold #38bdf8]QR Parada óptima ({res.best_stop.rotulo})[/bold #38bdf8] "
                    f"[dim](tecla 'm' = QR completo)[/dim]\n"
                    f"{qr_text}"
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
            self.query_one("#ins-kpi-current", Static).update(
                "[bold #38bdf8]Póliza actual[/bold #38bdf8]\nEjecuta 'peseta seguros' o '--demo'"
            )
            self.query_one("#ins-kpi-best", Static).update(
                "[bold #38bdf8]Mejor presupuesto[/bold #38bdf8]\n—"
            )
            self.query_one("#ins-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro potencial[/bold #4ade80]\n—"
            )
            self.query_one("#ins-kpi-deadline", Static).update(
                "[bold #fbbf24]Preaviso art. 22 LCS[/bold #fbbf24]\n—"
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

        self.query_one("#ins-kpi-current", Static).update(
            f"[bold #38bdf8]Prima actual ({res.line_of_business})[/bold #38bdf8]\n"
            f"[bold]{curr.annual_premium_eur.value:.2f} EUR/año[/bold]\n"
            f"[dim]{curr.insurer} (pág. {curr.annual_premium_eur.page_number})[/dim]"
        )

        if res.best_quote is not None:
            best = res.best_quote
            trap_note = " · ALERTA COBERTURA" if best.has_coverage_trap else " · Equivalente"
            self.query_one("#ins-kpi-best", Static).update(
                f"[bold #38bdf8]Mejor presupuesto[/bold #38bdf8]\n"
                f"[bold]{best.insurer}[/bold] ({best.annual_premium_eur:.2f} EUR)\n"
                f"[dim]{best.product_name}{trap_note}[/dim]"
            )
            self.query_one("#ins-kpi-savings", Static).update(
                f"[bold #4ade80]Ahorro bruto máx.[/bold #4ade80]\n"
                f"[bold #4ade80]{res.best_annual_savings_eur:+.2f} EUR/año[/bold #4ade80]\n"
                f"[dim]Oferta #{best.rank} vs actual[/dim]"
            )
        else:
            self.query_one("#ins-kpi-best", Static).update(
                "[bold #38bdf8]Mejor presupuesto[/bold #38bdf8]\n—"
            )
            self.query_one("#ins-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro bruto máx.[/bold #4ade80]\n0.00 EUR/año"
            )

        status_color = "#f87171" if deadlines.status != "SAFE" else "#4ade80"
        status_es = _DEADLINE_STATUS_ES.get(deadlines.status, deadlines.status)
        self.query_one("#ins-kpi-deadline", Static).update(
            f"[bold {status_color}]Preaviso ({status_es})[/bold {status_color}]\n"
            f"[bold]{deadlines.policyholder_cancel_deadline.isoformat()}[/bold] "
            f"({deadlines.days_until_cancel_deadline} d)\n"
            f"[dim]Vence {deadlines.expiry_date.isoformat()} · Art.22[/dim]"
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

    def _render_renewal_view(self) -> None:
        assert self._renewal_result is not None
        res = self._renewal_result
        pd = res.premium_delta
        dl = res.legal_deadlines
        table: DataTable[str] = self.query_one("#insurance-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Tipo", "Elemento", "Detalle")
        pct_txt = f"{pd.delta_pct:+.2f}%" if pd.delta_pct is not None else "—"
        status_color = "#f87171" if dl.status != "SAFE" else "#4ade80"
        status_es = _DEADLINE_STATUS_ES.get(dl.status, dl.status)
        self.query_one("#ins-kpi-current", Static).update(
            f"[bold #38bdf8]Prima anterior ({res.line_of_business})[/bold #38bdf8]\n"
            f"[bold]{pd.previous_eur:.2f} EUR/año[/bold]\n"
            f"[dim]{_truncate(res.insurer, 22)}[/dim]"
        )
        self.query_one("#ins-kpi-best", Static).update(
            f"[bold #38bdf8]Prima renovación[/bold #38bdf8]\n"
            f"[bold]{pd.current_eur:.2f} EUR/año[/bold]\n"
            f"[dim]Rec.: {res.action_recommendation}[/dim]"
        )
        self.query_one("#ins-kpi-savings", Static).update(
            f"[bold #fbbf24]Variación prima[/bold #fbbf24]\n"
            f"[bold]{pd.delta_eur:+.2f} EUR[/bold]\n"
            f"[dim]{pct_txt}[/dim]"
        )
        self.query_one("#ins-kpi-deadline", Static).update(
            f"[bold {status_color}]Preaviso ({status_es})[/bold {status_color}]\n"
            f"[bold]{dl.policyholder_cancel_deadline.isoformat()}[/bold]\n"
            f"[dim]Vence {dl.expiry_date.isoformat()} · Art.22[/dim]"
        )
        for idx, ch in enumerate(res.coverage_changes):
            table.add_row(ch.change_kind, ch.name, ch.details, key=f"cov-{idx}")
        for idx, ex in enumerate(res.exclusion_changes):
            table.add_row(f"exclusion_{ex.change_kind}", ex.category, ex.summary, key=f"exc-{idx}")
        if not res.coverage_changes and not res.exclusion_changes:
            table.add_row("sin_cambios", "Coberturas", "Sin cambios detectados", key="none")

        detail_lines = [
            f"[bold #38bdf8]Renovación — {res.insurer} ({res.line_of_business})[/bold #38bdf8]",
            f"Prima: {pd.previous_eur:.2f} → {pd.current_eur:.2f} EUR ({pd.delta_eur:+.2f} EUR)",
            f"Límite baja tomador (1m): {dl.policyholder_cancel_deadline.isoformat()}",
            f"Límite preaviso aseguradora (2m): {dl.insurer_notice_deadline.isoformat()}",
            f"Recomendación: [bold]{res.action_recommendation}[/bold] "
            f"— {_escape_markup(res.recommendation_reason)}",
        ]
        self.query_one("#ins-detail-panel", Static).update("\n".join(detail_lines))

        warn_lines = ["[bold #fbbf24]Alertas legales y avisos[/bold #fbbf24]"]
        if res.insurer_notice_alert:
            warn_lines.append(
                f"• [bold #f87171]{_escape_markup(res.insurer_notice_alert)}[/bold #f87171]"
            )
        for w in res.warnings:
            if res.insurer_notice_alert and w == res.insurer_notice_alert:
                continue
            warn_lines.append(f"• [yellow]{_escape_markup(w)}[/yellow]")
        for a in res.assumptions:
            warn_lines.append(f"• [dim]{_escape_markup(a)}[/dim]")
        self.query_one("#ins-exclusions-panel", Static).update("\n".join(warn_lines))

    def _render_cancellation_view(self) -> None:
        assert self._cancellation_result is not None
        res = self._cancellation_result
        dl = res.legal_deadlines
        table: DataTable[str] = self.query_one("#insurance-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Hito legal", "Fecha", "Detalle")
        status_color = "#f87171" if res.window_status != "en_plazo" else "#4ade80"
        status_es = _DEADLINE_STATUS_ES.get(dl.status, res.window_status.upper())
        self.query_one("#ins-kpi-current", Static).update(
            f"[bold #38bdf8]Aseguradora ({res.ramo})[/bold #38bdf8]\n"
            f"[bold]{_truncate(res.insurer, 22)}[/bold]\n"
            "[dim]Art. 22 LCS[/dim]"
        )
        self.query_one("#ins-kpi-best", Static).update(
            f"[bold #38bdf8]Vencimiento[/bold #38bdf8]\n"
            f"[bold]{dl.expiry_date.isoformat()}[/bold]\n"
            f"[dim]Ref.: {dl.reference_date.isoformat()}[/dim]"
        )
        self.query_one("#ins-kpi-savings", Static).update(
            f"[bold {status_color}]Estado plazo[/bold {status_color}]\n"
            f"[bold]{status_es}[/bold]\n"
            f"[dim]Incumpl. 22.3: {'sí' if res.insurer_notice_breach else 'no'}[/dim]"
        )
        self.query_one("#ins-kpi-deadline", Static).update(
            f"[bold #38bdf8]Canal envío[/bold #38bdf8]\n"
            f"[bold]{_truncate(res.delivery_channel, 20)}[/bold]\n"
            f"[dim]Baja 1m: {dl.policyholder_cancel_deadline.isoformat()}[/dim]"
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

        self.query_one("#ins-detail-panel", Static).update(Text(res.letter_markdown))
        side_lines = ["[bold #fbbf24]Checklist y avisos art. 22 LCS[/bold #fbbf24]"]
        for w in res.warnings:
            side_lines.append(f"• [bold #f87171]{_escape_markup(w)}[/bold #f87171]")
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

        if item is None:
            policy = res.current_policy
            pc = policy.particular_conditions
            detail_lines = [
                f"[bold #38bdf8]Póliza vigente — {pc.insurer} ({pc.product_name})[/bold #38bdf8]",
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
                f"[bold #38bdf8]#{item.rank} {item.insurer} — {item.product_name}[/bold #38bdf8]",
                f"Prima anual: {item.annual_premium_eur:.2f} EUR "
                f"(Ahorro: [bold]{item.annual_savings_eur:+.2f} EUR/año[/bold])",
                f"Preaviso legal tomador: {deadlines.policyholder_cancel_deadline.isoformat()} "
                f"[{_DEADLINE_STATUS_ES.get(deadlines.status, deadlines.status)}]",
            ]
            if item.coverage_alerts:
                detail_lines.append(
                    "\n[bold #f87171]Alertas de cobertura y trampas:[/bold #f87171]"
                )
                for alert in item.coverage_alerts:
                    detail_lines.append(f"• [yellow]{alert}[/yellow]")
            else:
                detail_lines.append(
                    "\n[green]Sin recortes de cobertura ni subidas de franquicia.[/green]"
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

        excl_lines = [f"[bold #fbbf24]Exclusiones y letra pequeña — {pc.insurer}[/bold #fbbf24]"]
        if policy.general_conditions.exclusions:
            for exc in policy.general_conditions.exclusions:
                sev_color = "#f87171" if exc.severity == "high" else "#fbbf24"
                sev_label = _SEVERITY_ES.get(exc.severity, exc.severity.upper())
                excl_lines.append(
                    f"• [{sev_color}]{sev_label}[/{sev_color}] "
                    f"{exc.category} (pág. {exc.page_number}): {exc.summary}"
                )
                excl_lines.append(f'  [dim]Cita literal: "{exc.source_quote}"[/dim]')
        else:
            excl_lines.append("• Sin exclusiones críticas registradas.")

        if policy.general_conditions.special_limits:
            excl_lines.append("\n[bold]Sublímites especiales:[/bold]")
            for lim in policy.general_conditions.special_limits:
                excl_lines.append(f'• {lim.value} (pág. {lim.page_number}): "{lim.source_quote}"')

        for warning in res.warnings:
            excl_lines.append(f"• [yellow]{warning}[/yellow]")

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
            self.query_one("#gas-kpi-spend", Static).update(
                "[bold #38bdf8]Gasto anual gas[/bold #38bdf8]\nEjecuta 'peseta gas' o '--demo'"
            )
            self.query_one("#gas-kpi-best", Static).update(
                "[bold #38bdf8]Mejor tarifa / TUR[/bold #38bdf8]\n—"
            )
            self.query_one("#gas-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro anual gas[/bold #4ade80]\n—"
            )
            self.query_one("#gas-kpi-toll", Static).update(
                "[bold #38bdf8]Peaje RL[/bold #38bdf8]\n—"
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
        self.query_one("#gas-kpi-spend", Static).update(
            f"[bold #38bdf8]Gasto anual gas{proj_tag}[/bold #38bdf8]\n"
            f"[bold]{out.baseline_annualized_eur:.2f} EUR/año[/bold]\n"
            f"[dim]Periodo ({out.billing_days}d): {out.baseline_total_eur:.2f} EUR[/dim]"
        )
        if out.best_offer is not None:
            best = out.best_offer
            tag = "TUR BOE" if best.tariff_type == "TUR" else "Mercado libre"
            self.query_one("#gas-kpi-best", Static).update(
                f"[bold #38bdf8]Mejor tarifa gas[/bold #38bdf8]\n"
                f"[bold]{best.marketer}[/bold] ({best.annualized_eur:.2f} EUR/año)\n"
                f"[dim]{best.tariff_name} · {tag}[/dim]"
            )
            self.query_one("#gas-kpi-savings", Static).update(
                f"[bold #4ade80]Ahorro potencial anual{proj_tag}[/bold #4ade80]\n"
                f"[bold #4ade80]{best.savings_annual_eur:+.2f} EUR/año[/bold #4ade80]\n"
                f"[dim]Periodo: {best.savings_period_eur:+.2f} EUR ({out.total_kwh:.0f} kWh)[/dim]"
            )
        else:
            self.query_one("#gas-kpi-best", Static).update(
                "[bold #38bdf8]Mejor tarifa gas[/bold #38bdf8]\n—"
            )
            self.query_one("#gas-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro potencial anual[/bold #4ade80]\n0.00 EUR/año"
            )

        toll_status = (
            f"[yellow]Revisar → {out.inferred_toll}[/yellow]"
            if out.toll_mismatch
            else "[green]Peaje óptimo[/green]"
        )
        self.query_one("#gas-kpi-toll", Static).update(
            f"[bold #38bdf8]Peaje gas ({out.current_toll})[/bold #38bdf8]\n"
            f"[bold]~{out.annualized_kwh:.0f} kWh/año[/bold]\n"
            f"{toll_status}"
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

        warn_lines = ["[bold #fbbf24]Avisos y supuestos Gas Natural[/bold #fbbf24]"]
        if out.projection_note:
            warn_lines.append(f"• [yellow]{out.projection_note}[/yellow]")
        for warning in out.warnings:
            warn_lines.append(f"• [yellow]{warning}[/yellow]")
        for assumption in out.assumptions:
            warn_lines.append(f"• [dim]{assumption}[/dim]")
        warn_lines.append(f"\n[dim]Fuente: {out.source}[/dim]")
        self.query_one("#gas-warnings-panel", Static).update("\n".join(warn_lines))

        if self._gas_offer_ids:
            self._selected_gas_offer_id = self._gas_offer_ids[0]
            self._render_gas_fiscal_breakdown(self._selected_gas_offer_id)

    def _render_gas_fiscal_breakdown(self, offer_id: str) -> None:
        if self._gas_bundle is None:
            return
        sim = self._gas_bundle.simulations_by_offer.get(offer_id)
        widget = self.query_one("#gas-fiscal-breakdown", Static)
        if sim is None:
            widget.update("Sin desglose fiscal disponible para la oferta de gas seleccionada.")
            return

        lines = [
            (
                f"[bold #38bdf8]Desglose fiscal Gas — {sim.marketer} "
                f"({sim.tariff_name})[/bold #38bdf8]"
            ),
            f"Periodo: {sim.start_date.isoformat()} .. {sim.end_date.isoformat()} "
            f"({sim.billing_days} días · {_format_territory_label(sim.territory)} "
            f"· Peaje {sim.toll})",
            f"Término fijo: {sim.fixed_eur:.2f} EUR  |  Energía ({sim.total_kwh:.2f} kWh): "
            f"{sim.variable_eur:.2f} EUR",
            f"IEH (Hidrocarburos): {sim.ieh_eur:.2f} EUR  |  "
            f"Alquiler contador: {sim.meter_rental_eur:.2f} EUR  |  "
            f"IVA/IGIC/IPSI: {sim.vat_eur:.2f} EUR",
            f"[bold]Total periodo: {sim.total_eur:.2f} EUR[/bold]  "
            f"([dim]Anualizado: {sim.annualized_eur:.2f} EUR[/dim])",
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
            lines.append("\n[dim]Pulsa 'r' para ver subperiodos fiscales de gas.[/dim]")
        widget.update("\n".join(lines))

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

        if self._telco_output is None:
            self.query_one("#telco-kpi-best", Static).update(
                "[bold #38bdf8]Mejor combinación[/bold #38bdf8]\nEjecuta 'peseta telco' o '--demo'"
            )
            self.query_one("#telco-kpi-monthly", Static).update(
                "[bold #38bdf8]Coste definitivo[/bold #38bdf8]\n—"
            )
            self.query_one("#telco-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro anual telco[/bold #4ade80]\n—"
            )
            self.query_one("#telco-kpi-split", Static).update(
                "[bold #38bdf8]Multiop. vs 1 op.[/bold #38bdf8]\n—"
            )
            self.query_one("#telco-detail-panel", Static).update(
                "Sin optimización telco cargada en esta sesión."
            )
            self.query_one("#telco-warnings-panel", Static).update(
                "Usa 'peseta --demo' para comparar 11 operadores españoles."
            )
            return

        out = self._telco_output
        best = out.best_overall
        self.query_one("#telco-kpi-best", Static).update(
            f"[bold #38bdf8]Mejor combinación[/bold #38bdf8]\n"
            f"[bold]{', '.join(best.operators)}[/bold]\n"
            f"[dim]{best.strategy_label}[/dim]"
        )
        self.query_one("#telco-kpi-monthly", Static).update(
            f"[bold #38bdf8]Coste definitivo[/bold #38bdf8]\n"
            f"[bold]{best.definitive_monthly_eur:.2f} EUR/mes[/bold]\n"
            f"[dim]{best.definitive_annual_eur:.2f} EUR/año ({best.max_permanence_months}m)[/dim]"
        )
        self.query_one("#telco-kpi-savings", Static).update(
            f"[bold #4ade80]Ahorro anual telco[/bold #4ade80]\n"
            f"[bold #4ade80]{out.annual_savings_eur:.2f} EUR/año[/bold #4ade80]\n"
            f"[dim]1er año: {best.first_year_total_eur:.2f} EUR[/dim]"
        )
        delta_txt = (
            f"{out.split_vs_single_annual_delta_eur:+.2f} EUR/año"
            if out.split_vs_single_annual_delta_eur is not None
            else "—"
        )
        self.query_one("#telco-kpi-split", Static).update(
            f"[bold #38bdf8]Multiop. vs 1 op.[/bold #38bdf8]\n"
            f"[bold]{delta_txt}[/bold]\n"
            f"[dim]Fuente: {out.catalog_source}[/dim]"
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

        warn_lines = ["[bold #fbbf24]Avisos y supuestos Telco[/bold #fbbf24]"]
        for warning in out.warnings:
            warn_lines.append(f"• [yellow]{warning}[/yellow]")
        for assumption in out.assumptions:
            warn_lines.append(f"• [dim]{assumption}[/dim]")
        warn_lines.append(f"\n[dim]Fuente: {out.source}[/dim]")
        self.query_one("#telco-warnings-panel", Static).update("\n".join(warn_lines))

        if out.top_combinations:
            self._render_telco_combo_detail(out.top_combinations[0].combo_id)

    def _render_telco_combo_detail(self, combo_id: str) -> None:
        combo = self._telco_combos_by_id.get(combo_id)
        widget = self.query_one("#telco-detail-panel", Static)
        if combo is None:
            return
        lines = [
            f"[bold #38bdf8]{combo.strategy_label} — {', '.join(combo.operators)}[/bold #38bdf8]",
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

    def _update_profile_banner(self, snap: ProfileSnapshot) -> None:
        state_lbl = (
            "[bold #4ade80]Guardado en SQLite local[/bold #4ade80]"
            if snap.persisted
            else "[dim]Valores de fábrica (sin guardar)[/dim]"
        )
        updated_txt = (
            snap.updated_at.strftime("%Y-%m-%d %H:%M UTC") if snap.updated_at is not None else "—"
        )
        self.query_one("#profile-status-banner", Static).update(
            f"Estado: {state_lbl} · Actualizado: {updated_txt} · "
            f"Política MCP: [bold #38bdf8]{snap.mcp_profile_policy}[/bold #38bdf8]"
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

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Gestiona acciones de guardar, recargar y restablecer en la pestaña Perfil."""
        feedback = self.query_one("#profile-feedback", Static)
        btn_id = event.button.id
        if btn_id == "btn-profile-reload":
            snap = load_profile_readonly()
            self._load_profile_into_form(snap)
            feedback.update("[#38bdf8]Perfil recargado desde disco.[/]")
            return
        if btn_id == "btn-profile-reset":
            try:
                snap = reset_profile()
                self._load_profile_into_form(snap)
                feedback.update("[#4ade80]Perfil restablecido a valores de fábrica.[/]")
            except OSError as exc:
                feedback.update(
                    f"[#f87171]Error restableciendo perfil: {_escape_markup(str(exc))}[/]"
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
                excl_low = brand_mode_val == "no_low_cost"
                major_only = brand_mode_val == "major_only"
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
                    excluir_low_cost=excl_low,
                    solo_primeras_marcas=major_only,
                    marcas_preferidas=[raw_pref] if raw_pref else [],
                    marcas_excluidas=[raw_excl] if raw_excl else [],
                    descuentos_marca=parsed_disc,
                    evitar_peajes=evitar_peajes,
                    mcp_profile_policy=str(self.query_one("#profile-mcp-policy", Select).value),
                )
            except (InvalidOperation, ValueError, ProfileValidationError, OSError) as exc:
                feedback.update(
                    f"[#f87171]Error validando/guardando perfil: {_escape_markup(str(exc))}[/]"
                )
                return
            self._load_profile_into_form(snap)
            feedback.update("[#4ade80]Perfil guardado localmente en SQLite (sin PII).[/]")

    def _render_mortgage_view(self) -> None:
        table = self.query_one("#mortgage-table", DataTable)
        table.clear(columns=True)
        res = self._mortgage_result
        if res is None:
            self.query_one("#mortgage-kpi-type", Static).update(
                "[bold #38bdf8]Hipoteca[/bold #38bdf8]\nEjecuta 'peseta hipoteca' o '--demo'"
            )
            self.query_one("#mortgage-kpi-rate", Static).update(
                "[bold #38bdf8]Tipo / Referencia[/bold #38bdf8]\n—"
            )
            self.query_one("#mortgage-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro anual[/bold #4ade80]\n—"
            )
            self.query_one("#mortgage-kpi-payment", Static).update(
                "[bold #38bdf8]Cuota mensual[/bold #38bdf8]\n—"
            )
            self.query_one("#mortgage-detail-panel", Static).update("Sin análisis hipotecario.")
            self.query_one("#mortgage-warnings-panel", Static).update("Sin avisos.")
            return

        if isinstance(res, MortgageBonusAnalysisResult):
            self.query_one("#mortgage-kpi-type", Static).update(
                "[bold #38bdf8]Hipoteca · Bonificaciones[/bold #38bdf8]\n"
                f"{res.capital_eur:.0f}€ · {res.plazo_meses} m"
            )
            self.query_one("#mortgage-kpi-rate", Static).update(
                "[bold #38bdf8]TIN / TAE óptima[/bold #38bdf8]\n"
                f"{res.tin_optimal_pct:.2f}% / {res.tae_optimal_pct:.2f}%"
            )
            self.query_one("#mortgage-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro estimado[/bold #4ade80]\n"
                f"{res.estimated_annual_savings_eur:.2f}€/año"
            )
            self.query_one("#mortgage-kpi-payment", Static).update(
                "[bold #38bdf8]Cuota óptima[/bold #38bdf8]\n"
                f"{res.monthly_payment_optimal_eur:.2f}€/mes"
            )
            table.add_columns(
                "Producto", "Banco/año", "Sobrecoste", "Dto. TIN", "Neto vida", "Acción"
            )
            for p in res.products:
                table.add_row(
                    p.name,
                    f"{p.bank_annual_cost_eur:.2f}€",
                    f"{p.annual_overcost_eur:+.2f}€",
                    f"-{p.tin_discount_pct:.2f}%",
                    f"{p.lifetime_net_benefit_eur:+.2f}€",
                    "MANTENER" if p.recommended_keep else "QUITAR",
                )
        elif isinstance(res, MortgagePrepaymentResult):
            self.query_one("#mortgage-kpi-type", Static).update(
                "[bold #38bdf8]Hipoteca · Amortizar[/bold #38bdf8]\n"
                f"{res.importe_amortizar_eur:.0f}€ ({res.tipo_hipoteca})"
            )
            self.query_one("#mortgage-kpi-rate", Static).update(
                "[bold #38bdf8]TIN / Comisión[/bold #38bdf8]\n"
                f"{res.tin_pct:.2f}% / {res.applied_fee_pct:.2f}%"
            )
            self.query_one("#mortgage-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro neto (plazo)[/bold #4ade80]\n"
                f"{res.reduce_term.net_savings_eur:.2f}€"
            )
            self.query_one("#mortgage-kpi-payment", Static).update(
                f"[bold #38bdf8]Meses ahorrados[/bold #38bdf8]\n{res.reduce_term.months_saved} m"
            )
            table.add_columns("Estrategia", "Cuota", "Alivio/mes", "Meses -", "Neto")
            for s in (res.reduce_payment, res.reduce_term):
                table.add_row(
                    "Reducir cuota" if s.strategy == "cuota" else "Reducir plazo",
                    f"{s.new_monthly_payment_eur:.2f}€",
                    f"{s.monthly_relief_eur:.2f}€",
                    str(s.months_saved),
                    f"{s.net_savings_eur:.2f}€",
                )
        elif isinstance(res, MortgageSwitchResult):
            self.query_one("#mortgage-kpi-type", Static).update(
                "[bold #38bdf8]Hipoteca · Cambio[/bold #38bdf8]\n"
                f"{res.current_modality} -> {res.new_modality}"
            )
            eu_txt = f"Eur {res.euribor.rate_pct:.3f}%" if res.euribor else "Sin Euríbor"
            self.query_one("#mortgage-kpi-rate", Static).update(
                f"[bold #38bdf8]TIN {res.new_initial_tin_pct:.2f}%[/bold #38bdf8]\n{eu_txt}"
            )
            self.query_one("#mortgage-kpi-savings", Static).update(
                "[bold #4ade80]Ahorro neto vida[/bold #4ade80]\n"
                f"{res.net_lifetime_savings_eur:+.2f}€"
            )
            be = f"{res.break_even_months} m" if res.break_even_months is not None else "n/d"
            self.query_one("#mortgage-kpi-payment", Static).update(
                f"[bold #38bdf8]Break-even[/bold #38bdf8]\n{be}"
            )
            table.add_columns("Euríbor", "Cuota actual", "Cuota nueva", "Ahorro neto")
            for row in res.sensitivity:
                table.add_row(
                    f"{row.euribor_pct:.2f}%",
                    f"{row.current_monthly_payment_eur:.2f}€",
                    f"{row.new_monthly_payment_eur:.2f}€",
                    f"{row.net_lifetime_savings_eur:+.2f}€",
                )

        self.query_one("#mortgage-detail-panel", Static).update(
            f"[bold #38bdf8]Recomendación[/bold #38bdf8]\n{_escape_markup(res.recommendation)}\n"
            f"[dim]Fuente: {_escape_markup(res.source)}[/dim]"
        )
        warn_text = (
            "\n".join(f"• {_escape_markup(w)}" for w in res.warnings)
            if res.warnings
            else "Sin avisos."
        )
        self.query_one("#mortgage-warnings-panel", Static).update(
            f"[bold #fbbf24]Avisos y normativa[/bold #fbbf24]\n{warn_text}"
        )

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
        """Cambia la pestaña activa mediante atajos numéricos 1/2/3/4."""
        tabs = self.query_one("#main-tabs", TabbedContent)
        tabs.active = tab_id
        if tab_id == "tab-electricity":
            self.query_one("#tariffs-table", DataTable).focus()
        elif tab_id == "tab-fuel":
            self.query_one("#fuel-table", DataTable).focus()
        elif tab_id == "tab-insurance":
            self.query_one("#insurance-table", DataTable).focus()
        elif tab_id == "tab-gas":
            self.query_one("#gas-table", DataTable).focus()
        elif tab_id == "tab-telco":
            self.query_one("#telco-table", DataTable).focus()
        elif tab_id == "tab-mortgage":
            self.query_one("#mortgage-table", DataTable).focus()
        elif tab_id == "tab-profile":
            self.query_one("#profile-territorio", Select).focus()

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
