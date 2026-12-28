"""Paleta de comandos filtrable (Ctrl+K) para la TUI de peseta."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from peseta_cli.tui.theme import palette_for_theme


@dataclass(frozen=True)
class PaletteCommand:
    """Acción navegable desde la paleta Ctrl+K."""

    command_id: str
    label: str
    keywords: str


PALETTE_COMMANDS: tuple[PaletteCommand, ...] = (
    PaletteCommand("tab:tab-report", "1 · Ir a Informe (resumen global)", "dashboard portada"),
    PaletteCommand("tab:tab-fuel", "2 · Ir a Ruta (combustión / EV / cerca)", "gasolina ruta maps"),
    PaletteCommand(
        "mode:fuel:combustion", "Ruta → Combustión (paradas y peajes)", "gasolina diesel"
    ),
    PaletteCommand("mode:fuel:ev", "Ruta → Vehículo eléctrico (EV)", "ev cargador dc soc"),
    PaletteCommand("mode:fuel:nearby", "Ruta → Gasolineras cercanas", "cerca radio tendencia"),
    PaletteCommand("tab:tab-electricity", "3 · Ir a Luz (2.0TD y potencia)", "electricidad pvpc"),
    PaletteCommand("mode:elec:tariffs", "Luz → Tarifas 2.0TD y potencia", "tarifa factura"),
    PaletteCommand("mode:elec:evsolar", "Luz → Carga EV P3 y Solar CTE", "placas solar bateria"),
    PaletteCommand("tab:tab-gas", "4 · Ir a Gas Natural (TUR / libre)", "tur rl2 gas"),
    PaletteCommand("mode:gas:tariff", "Gas → Tarifa Gas (TUR / libre)", "tur boe ieh"),
    PaletteCommand(
        "mode:gas:heating", "Gas → Comparador de Calefacción", "aerotermia gasoleo calefaccion"
    ),
    PaletteCommand("tab:tab-telco", "5 · Ir a Telco (fibra, móvil y permanencia)", "fibra movil"),
    PaletteCommand("tab:tab-insurance", "6 · Ir a Seguros (auditoría / escrit.)", "poliza lcs"),
    PaletteCommand("mode:ins:audit", "Seguros → Auditoría y escritos art. 22", "pdf baja dgsfp"),
    PaletteCommand(
        "mode:ins:deductible", "Seguros → Franquicia vs Todo Riesgo", "venal terceros franquicia"
    ),
    PaletteCommand("tab:tab-mortgage", "7 · Ir a Hipoteca (BdE)", "euribor tin tae"),
    PaletteCommand("mode:mortgage:bonuses", "Hipoteca → Bonificaciones", "vinculacion seguro"),
    PaletteCommand("mode:mortgage:prepayment", "Hipoteca → Amortización parcial", "cuota plazo"),
    PaletteCommand("mode:mortgage:switch", "Hipoteca → Cambio / subrogación", "fija variable"),
    PaletteCommand(
        "tab:tab-profile", "8 · Ir a Perfil (preferencias locales)", "sqlite territorio"
    ),
    PaletteCommand("action:demo", "Cargar datos demo offline en todas las pestañas (d)", "demo"),
    PaletteCommand("action:reload_db", "Recargar últimos análisis desde SQLite", "sqlite recargar"),
    PaletteCommand(
        "action:theme", "Alternar tema oscuro / claro de marca (t)", "tema oscuro claro"
    ),
    PaletteCommand("action:qr", "Ver QR de Google Maps completo (m)", "qr maps"),
    PaletteCommand("action:help", "Abrir ayuda y atajos (?)", "ayuda atajos"),
    PaletteCommand("action:quit", "Salir de peseta (q)", "cerrar salir"),
)


class CommandPaletteScreen(ModalScreen[str | None]):
    """Modal ligera con búsqueda en vivo y selección por teclado o clic."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss_palette", "Cerrar"),
    ]

    def __init__(self, commands: tuple[PaletteCommand, ...] = PALETTE_COMMANDS) -> None:
        super().__init__()
        self._commands = commands
        self._visible_ids: list[str] = [cmd.command_id for cmd in commands]

    def compose(self) -> ComposeResult:
        """Compone la caja de búsqueda filtrable y la lista de comandos."""
        pal = palette_for_theme(self.app.theme)
        with Vertical(id="palette-dialog"):
            yield Static(
                f"[bold {pal.brand_gold}]Paleta de comandos — peseta[/bold {pal.brand_gold}]",
                id="palette-title",
            )
            yield Input(
                placeholder="Escribe para filtrar pestaña, sub-modo o acción...",
                id="palette-search",
            )
            yield OptionList(
                *[Option(cmd.label, id=cmd.command_id) for cmd in self._commands],
                id="palette-list",
            )
            yield Static(
                "↑/↓ navegar · Enter ejecutar · Esc cerrar",
                id="palette-hint",
            )

    def on_mount(self) -> None:
        """Coloca el foco directamente en el campo de búsqueda."""
        self.query_one("#palette-search", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        """Filtra la lista en vivo al escribir en #palette-search."""
        if event.input.id != "palette-search":
            return
        query = event.value.strip().lower()
        opt_list = self.query_one("#palette-list", OptionList)
        opt_list.clear_options()
        matched = [
            cmd
            for cmd in self._commands
            if not query or query in cmd.label.lower() or query in cmd.keywords.lower()
        ]
        self._visible_ids = [cmd.command_id for cmd in matched]
        for cmd in matched:
            opt_list.add_option(Option(cmd.label, id=cmd.command_id))
        if matched:
            opt_list.highlighted = 0

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Ejecuta el comando resaltado al pulsar Enter dentro del buscador."""
        if event.input.id != "palette-search":
            return
        opt_list = self.query_one("#palette-list", OptionList)
        idx = opt_list.highlighted
        if idx is not None and 0 <= idx < len(self._visible_ids):
            self.dismiss(self._visible_ids[idx])
        elif self._visible_ids:
            self.dismiss(self._visible_ids[0])
        else:
            self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Ejecuta la opción seleccionada con Enter o clic en la lista."""
        opt_id = event.option.id
        self.dismiss(str(opt_id) if opt_id is not None else None)

    def action_dismiss_palette(self) -> None:
        """Cierra la paleta sin ejecutar acciones."""
        self.dismiss(None)
