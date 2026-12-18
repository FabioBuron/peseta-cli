"""Punto de entrada CLI de peseta."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

import typer

from peseta_cli import __version__

if TYPE_CHECKING:
    from datetime import date

    from peseta_cli.services.electricity import ElectricitySimulationBundle
    from peseta_cli.services.fuel import FuelOptimizationBundle
    from peseta_cli.services.gas import GasSimulationBundle
    from peseta_cli.services.insurance import InsuranceAuditBundle
    from peseta_core.profile import ProfileSnapshot

McpTargetArg = Literal["claude", "cursor", "vscode", "opencode"]

app = typer.Typer(
    name="peseta",
    help="Auditor y optimizador local-first de gastos fijos, suministros y rutas en España.",
    no_args_is_help=False,
)
electricity_app = typer.Typer(
    name="electricity",
    help="Simulación y optimización de tarifas eléctricas 2.0TD.",
    no_args_is_help=True,
)
fuel_app = typer.Typer(
    name="fuel",
    help="Optimización determinista de carburantes en ruta en España.",
    no_args_is_help=True,
)
insurance_app = typer.Typer(
    name="insurance",
    help="Auditoría de pólizas PDF, alertas de cobertura y preaviso legal (art. 22 LCS).",
    no_args_is_help=True,
)
gas_app = typer.Typer(
    name="gas",
    help="Simulación de Gas Natural (peajes RL.1/RL.2/RL.3, TUR BOE e IEH).",
    no_args_is_help=True,
)
mcp_app = typer.Typer(
    name="mcp",
    help="Servidor MCP stdio e instalador seguro de configuración.",
    no_args_is_help=True,
)
perfil_app = typer.Typer(
    name="perfil",
    help="Gestiona tus preferencias locales (territorio, bono social, vehículo y potencia).",
    no_args_is_help=False,
)
app.add_typer(electricity_app, name="electricity")
app.add_typer(gas_app, name="gas")
app.add_typer(fuel_app, name="fuel")
app.add_typer(insurance_app, name="insurance")
app.add_typer(perfil_app, name="perfil")
app.add_typer(mcp_app, name="mcp")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option("--version", help="Muestra la versión instalada y sale.", is_eager=True),
    ] = False,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Abre la TUI interactiva en modo --demo 100% offline."),
    ] = False,
) -> None:
    """Callback principal de la CLI de peseta."""
    if version:
        typer.echo(f"peseta {__version__}")
        raise typer.Exit()
    if demo and ctx.invoked_subcommand is None:
        from peseta_cli.tui.app import PesetaApp

        PesetaApp(demo=True).run()
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


def _print_rich_summary(bundle: ElectricitySimulationBundle) -> None:
    """Renderiza el resumen legible de electricidad en terminal sin --json."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    out = bundle.output
    report = out.report

    proj = " (proyección anual)" if out.is_annual_projection else ""
    console.print(f"[bold cyan]{bundle.profile_label}[/bold cyan]")
    console.print(
        f"Periodo: {out.start_date} .. {out.end_date} ({out.billing_days} días · {out.territory})"
    )
    console.print(
        f"Gasto base: [bold]{report.baseline_total_eur:.2f} EUR[/bold] · "
        f"Anualizado{proj}: [bold]{report.baseline_annualized_eur:.2f} EUR/año[/bold]"
    )

    table = Table(title="Comparativa 2.0TD (catálogo + PVPC)")
    table.add_column("#", justify="right")
    table.add_column("Comercializadora")
    table.add_column("Tarifa")
    table.add_column("Modalidad")
    table.add_column("Periodo (EUR)", justify="right")
    table.add_column("Anual (EUR)", justify="right")
    table.add_column("Ahorro/año", justify="right")

    for item in report.comparisons:
        table.add_row(
            str(item.rank),
            item.marketer,
            item.tariff_name,
            item.mode,
            f"{item.simulated_total_eur:.2f}",
            f"{item.annualized_eur:.2f}",
            f"{item.savings_annual_eur:+.2f}",
        )
    console.print(table)

    power = report.power_recommendation
    console.print(
        f"Potencia: {power.current_p1_kw}/{power.current_p2_kw} kW → "
        f"[bold]{power.recommended_p1_kw}/{power.recommended_p2_kw} kW[/bold] "
        f"(confianza: [bold]{power.confidence}[/bold], "
        f"ahorro estimado: {power.estimated_annual_savings_eur:.2f} EUR/año)"
    )

    if out.projection_note:
        console.print(f"[yellow]Nota: {out.projection_note}[/yellow]")
    for warning in out.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


def _print_fuel_summary(bundle: FuelOptimizationBundle) -> None:
    """Renderiza el resumen legible de carburantes en terminal junto con el QR."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    res = bundle.result

    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Combustible: {res.fuel_type} · Litros: {res.liters_to_refuel} L · "
        f"Ruta base: {res.base_distance_km} km ({res.base_duration_min} min) · "
        f"Media corredor: {res.corridor_avg_price_eur_l:.3f} EUR/L"
    )

    table = Table(title="Paradas recomendadas por coste neto real")
    table.add_column("#", justify="right")
    table.add_column("Estación")
    table.add_column("Municipio")
    table.add_column("Precio €/L", justify="right")
    table.add_column("Desvío", justify="right")
    table.add_column("Coste neto", justify="right")
    table.add_column("Ahorro", justify="right")

    for stop in res.stops:
        table.add_row(
            str(stop.rank),
            stop.rotulo,
            stop.municipality,
            f"{stop.price_eur_l:.3f}",
            f"+{stop.extra_km:.1f} km / +{stop.extra_min:.1f} min",
            f"{stop.net_cost_eur:.2f} EUR",
            f"{stop.estimated_savings_eur:+.2f} EUR",
        )
    console.print(table)

    if res.best_stop is not None:
        best = res.best_stop
        console.print(
            f"[bold green]Parada óptima:[/bold green] {best.rotulo} ({best.municipality}) · "
            f"Coste neto {best.net_cost_eur:.2f} EUR · "
            f"Ahorro {best.estimated_savings_eur:+.2f} EUR"
        )
        console.print(f"Google Maps: {best.google_maps_url}")
        console.print(f"Apple Maps:  {best.apple_maps_url}")

    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")

    if bundle.qr_unicode:
        typer.echo("\nEscanea en tu móvil (Google Maps con parada inyectada):")
        typer.echo(bundle.qr_unicode)


def _write_markdown_report(path: Path, markdown: str) -> None:
    """Guarda un informe Markdown UTF-8 creando el directorio padre si hace falta."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")


@electricity_app.command("simulate")
def simulate_electricity_command(
    qr: Annotated[
        str | None,
        typer.Option("--qr", help="URL del QR oficial CNMC o ruta a archivo .txt."),
    ] = None,
    pdf: Annotated[
        Path | None,
        typer.Option(
            "--pdf",
            exists=True,
            dir_okay=False,
            help=r"Factura eléctrica PDF sin QR (requiere peseta\[ai]).",
        ),
    ] = None,
    datadis_hourly: Annotated[
        Path | None,
        typer.Option(
            "--datadis-hourly",
            exists=True,
            dir_okay=False,
            help="Ruta al CSV horario de consumo (kWh) exportado de Datadis.",
        ),
    ] = None,
    datadis_maximeter: Annotated[
        Path | None,
        typer.Option(
            "--datadis-maximeter",
            exists=True,
            dir_okay=False,
            help="Ruta al CSV cuartohorario de maxímetro (kW) de Datadis.",
        ),
    ] = None,
    power_p1: Annotated[
        Decimal | None,
        typer.Option("--power-p1", help="Potencia contratada P1 (kW)."),
    ] = None,
    power_p2: Annotated[
        Decimal | None,
        typer.Option("--power-p2", help="Potencia contratada P2 (kW)."),
    ] = None,
    postal_code: Annotated[
        str | None,
        typer.Option("--postal-code", help="Código postal del suministro si no hay QR."),
    ] = None,
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Proveedor LLM para --pdf (openai, anthropic, gemini, ollama).",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Modelo LLM concreto para --pdf."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el perfil ficticio incluido 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red (usa solo caché local)."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Simula ofertas 2.0TD y potencia óptima a partir de QR CNMC, PDF, Datadis o --demo."""
    if not demo and qr is None and pdf is None and datadis_hourly is None:
        typer.echo(
            "Error: debes indicar --demo, --qr, --pdf o --datadis-hourly.",
            err=True,
        )
        raise typer.Exit(code=2)
    if (power_p1 is not None and power_p1 <= Decimal("0")) or (
        power_p2 is not None and power_p2 <= Decimal("0")
    ):
        typer.echo(
            "Error: --power-p1 y --power-p2 deben ser mayores que 0 kW.",
            err=True,
        )
        raise typer.Exit(code=2)

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_core.electricity import ElectricityError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_electricity_simulation(
            demo=demo,
            qr_input=qr,
            pdf_invoice_path=pdf,
            datadis_hourly_path=datadis_hourly,
            datadis_maximeter_path=datadis_maximeter,
            power_p1_kw=power_p1,
            power_p2_kw=power_p2,
            postal_code=postal_code,
            offline=offline,
            ai_provider=provider,
            ai_model=model,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(
                report_md,
                render_markdown_report(electricity=bundle.output),
            )
    except (ElectricityError, AiPipelineError, PiiLeakError, ValueError, OSError) as exc:
        typer.echo(f"Error en simulación eléctrica: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        sys.stdout.write(bundle.output.model_dump_json(indent=2) + "\n")
        return

    _print_rich_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


@fuel_app.command("optimize")
def optimize_fuel_command(
    from_location: Annotated[
        str | None,
        typer.Option("--from", help="Origen de la ruta (dirección, ciudad o lat,lon)."),
    ] = None,
    to_location: Annotated[
        str | None,
        typer.Option("--to", help="Destino de la ruta (dirección, ciudad o lat,lon)."),
    ] = None,
    via: Annotated[
        list[str] | None,
        typer.Option("--via", help="Parada intermedia opcional (repetible)."),
    ] = None,
    maps_url: Annotated[
        str | None,
        typer.Option("--url", help="URL de ruta de Google Maps o Apple Maps."),
    ] = None,
    fuel: Annotated[
        str | None,
        typer.Option("--fuel", help="Combustible: G95E5, G98E5, GOA, GOA+ o GLP."),
    ] = None,
    liters: Annotated[
        Decimal | None,
        typer.Option("--liters", help="Litros a repostar."),
    ] = None,
    consumption: Annotated[
        Decimal | None,
        typer.Option("--consumption", help="Consumo medio del vehículo (L/100km)."),
    ] = None,
    range_km: Annotated[
        Decimal | None,
        typer.Option("--range-km", help="Autonomía restante opcional (km)."),
    ] = None,
    time_value: Annotated[
        Decimal,
        typer.Option("--time-value", help="Valoración opcional del tiempo en EUR/hora."),
    ] = Decimal("0.00"),
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Ejecuta el escenario demo Madrid->Valencia offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    no_qr: Annotated[
        bool,
        typer.Option("--no-qr", help="No renderiza el código QR en la terminal."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="No realiza llamadas de red externas."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Encuentra la gasolinera más rentable en ruta considerando desvíos reales."""
    if not demo and not maps_url and not (from_location and to_location):
        typer.echo(
            "Error: debes indicar --demo, --url o la pareja --from y --to.",
            err=True,
        )
        raise typer.Exit(code=2)
    if (liters is not None and liters <= Decimal("0")) or (
        consumption is not None and consumption <= Decimal("0")
    ):
        typer.echo(
            "Error: --liters y --consumption deben ser mayores que 0.",
            err=True,
        )
        raise typer.Exit(code=2)
    if range_km is not None and range_km <= Decimal("0"):
        typer.echo(
            "Error: --range-km debe ser mayor que 0.",
            err=True,
        )
        raise typer.Exit(code=2)
    if time_value < Decimal("0"):
        typer.echo(
            "Error: --time-value no puede ser negativo.",
            err=True,
        )
        raise typer.Exit(code=2)

    from peseta_cli.services.fuel import run_fuel_optimization
    from peseta_core.fuel import FuelError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_fuel_optimization(
            demo=demo,
            origin=from_location,
            destination=to_location,
            waypoints=via,
            maps_url=maps_url,
            fuel_type=fuel,
            liters_to_refuel=liters,
            consumption_l_per_100km=consumption,
            remaining_range_km=range_km,
            time_value_eur_h=time_value,
            include_qr=not no_qr and not json_output,
            offline=offline,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(
                report_md,
                render_markdown_report(fuel=bundle.result),
            )
    except (FuelError, PiiLeakError, ValueError, OSError) as exc:
        typer.echo(f"Error optimizando carburante en ruta: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        sys.stdout.write(bundle.result.model_dump_json(indent=2) + "\n")
        return

    _print_fuel_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


def _print_insurance_summary(bundle: InsuranceAuditBundle) -> None:
    """Renderiza el resumen legible de auditoría de pólizas y preaviso legal."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    res = bundle.result
    curr = res.current_policy.particular_conditions
    deadlines = res.legal_deadlines

    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Póliza actual: [bold]{curr.insurer} ({curr.product_name})[/bold] · "
        f"Prima anual: [bold]{curr.annual_premium_eur.value:.2f} EUR[/bold] "
        f"(pág. {curr.annual_premium_eur.page_number}) · Ramo: {res.line_of_business}"
    )
    console.print(
        f"Vencimiento: {deadlines.expiry_date.isoformat()} · "
        f"Preaviso baja tomador (1m): "
        f"[bold]{deadlines.policyholder_cancel_deadline.isoformat()}[/bold] "
        f"[{deadlines.status}, {deadlines.days_until_cancel_deadline} d] · "
        f"Preaviso aseguradora (2m): {deadlines.insurer_notice_deadline.isoformat()}"
    )

    table = Table(title="Comparativa de presupuestos frente a póliza actual")
    table.add_column("#", justify="right")
    table.add_column("Aseguradora")
    table.add_column("Producto")
    table.add_column("Prima/año", justify="right")
    table.add_column("Ahorro/año", justify="right")
    table.add_column("Franquicia", justify="right")
    table.add_column("Cobertura / Riesgo")

    for item in res.comparisons:
        ded_text = (
            f"{item.general_deductible_eur:.2f} EUR"
            if item.general_deductible_eur is not None
            else "—"
        )
        risk_label = "TRAMPA COBERTURA" if item.has_coverage_trap else "EQUIVALENTE / MEJORA"
        table.add_row(
            str(item.rank),
            item.insurer,
            item.product_name,
            f"{item.annual_premium_eur:.2f} EUR",
            f"{item.annual_savings_eur:+.2f} EUR",
            ded_text,
            risk_label,
        )
    console.print(table)

    for item in res.comparisons:
        if item.coverage_alerts:
            console.print(f"[bold yellow]Alertas en {item.insurer}:[/bold yellow]")
            for alert in item.coverage_alerts:
                console.print(f"  • {alert}")
        for exc in item.high_severity_exclusions:
            console.print(
                f'  • [red]Exclusión alta (pág. {exc.page_number}):[/red] "{exc.source_quote}"'
            )

    for warning in res.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


def _parse_optional_iso_date(raw: str | None) -> date | None:
    if raw is None:
        return None
    from datetime import date

    from peseta_core.gas import GasError

    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise GasError(f"Fecha inválida {raw!r}; usa formato ISO YYYY-MM-DD.") from exc


def _print_gas_summary(bundle: GasSimulationBundle) -> None:
    """Renderiza el resumen legible de Gas Natural en terminal sin --json."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    out = bundle.output

    proj = " (proyección anual)" if out.is_annual_projection else ""
    console.print(f"[bold cyan]{bundle.scenario_label}[/bold cyan]")
    console.print(
        f"Periodo: {out.start_date} .. {out.end_date} ({out.billing_days} días · {out.territory})"
        f" · Consumo: {out.total_kwh:.2f} kWh (~{out.annualized_kwh:.0f} kWh/año)"
    )
    console.print(
        f"Peaje evaluado: [bold]{out.current_toll}[/bold] "
        f"(inferido: {out.inferred_toll}) · "
        f"Gasto base: [bold]{out.baseline_total_eur:.2f} EUR[/bold] · "
        f"Anualizado{proj}: [bold]{out.baseline_annualized_eur:.2f} EUR/año[/bold]"
    )

    table = Table(title=f"Comparativa Gas Natural {out.current_toll} (TUR BOE vs Mercado Libre)")
    table.add_column("#", justify="right")
    table.add_column("Comercializadora")
    table.add_column("Tarifa")
    table.add_column("Tipo")
    table.add_column("Periodo (EUR)", justify="right")
    table.add_column("Anual (EUR)", justify="right")
    table.add_column("Ahorro/año", justify="right")

    for item in out.comparisons:
        tipo = "TUR BOE" if item.tariff_type == "TUR" else "Libre"
        table.add_row(
            str(item.rank),
            item.marketer,
            item.tariff_name,
            tipo,
            f"{item.simulated_total_eur:.2f}",
            f"{item.annualized_eur:.2f}",
            f"{item.savings_annual_eur:+.2f}",
        )
    console.print(table)

    if out.best_simulation is not None:
        sim = out.best_simulation
        console.print(
            f"Desglose mejor tarifa ({sim.marketer} - {sim.tariff_name}): "
            f"Fijo={sim.fixed_eur:.2f} EUR, Energía={sim.variable_eur:.2f} EUR, "
            f"IEH={sim.ieh_eur:.2f} EUR, Contador={sim.meter_rental_eur:.2f} EUR, "
            f"IVA/Imp={sim.vat_eur:.2f} EUR → [bold]{sim.total_eur:.2f} EUR[/bold]"
        )

    if out.projection_note:
        console.print(f"[yellow]Nota: {out.projection_note}[/yellow]")
    for warning in out.warnings:
        console.print(f"[yellow]Aviso: {warning}[/yellow]")


@gas_app.command("simulate")
def simulate_gas_command(
    kwh: Annotated[
        Decimal | None,
        typer.Option("--kwh", help="Consumo de gas en kWh durante el periodo."),
    ] = None,
    m3: Annotated[
        Decimal | None,
        typer.Option("--m3", help="Consumo de gas en metros cúbicos (m3)."),
    ] = None,
    pcs: Annotated[
        Decimal,
        typer.Option("--pcs", help="Factor de conversión PCS en kWh/m3 (defecto 11,70)."),
    ] = Decimal("11.70"),
    days: Annotated[
        int,
        typer.Option("--days", help="Duración del periodo en días si no indicas fechas."),
    ] = 60,
    start_date: Annotated[
        str | None,
        typer.Option("--start-date", help="Fecha de inicio (YYYY-MM-DD)."),
    ] = None,
    end_date: Annotated[
        str | None,
        typer.Option("--end-date", help="Fecha de fin (YYYY-MM-DD)."),
    ] = None,
    toll: Annotated[
        str | None,
        typer.Option("--toll", help="Peaje contratado: RL1, RL2 o RL3."),
    ] = None,
    current_eur: Annotated[
        Decimal | None,
        typer.Option("--current-eur", help="Importe actual de la factura del periodo (EUR)."),
    ] = None,
    cp: Annotated[
        str | None,
        typer.Option("--cp", "--postal-code", help="Código postal (territorio fiscal)."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Simula el escenario demo RL.2 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Simula Gas Natural (RL.1/RL.2/RL.3, TUR BOE, IEH y ofertas de mercado libre)."""
    if not demo and kwh is None and m3 is None:
        typer.echo(
            "Error: debes indicar --demo, --kwh o --m3.",
            err=True,
        )
        raise typer.Exit(code=2)
    if (kwh is not None and kwh < Decimal("0")) or (m3 is not None and m3 < Decimal("0")):
        typer.echo(
            "Error: --kwh y --m3 no pueden ser negativos.",
            err=True,
        )
        raise typer.Exit(code=2)
    if pcs <= Decimal("0") or days <= 0:
        typer.echo(
            "Error: --pcs debe ser mayor que 0 y --days mayor o igual que 1.",
            err=True,
        )
        raise typer.Exit(code=2)
    if current_eur is not None and current_eur < Decimal("0"):
        typer.echo(
            "Error: --current-eur no puede ser negativo.",
            err=True,
        )
        raise typer.Exit(code=2)

    from peseta_cli.services.gas import run_gas_simulation
    from peseta_core.gas import GasError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_gas_simulation(
            demo=demo,
            kwh=kwh,
            m3=m3,
            pcs=pcs,
            days=days,
            start_date=_parse_optional_iso_date(start_date),
            end_date=_parse_optional_iso_date(end_date),
            toll=toll,
            current_eur=current_eur,
            postal_code=cp,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(
                report_md,
                render_markdown_report(gas=bundle.output),
            )
    except (GasError, PiiLeakError, ValueError, OSError) as exc:
        typer.echo(f"Error en simulación de gas: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        sys.stdout.write(bundle.output.model_dump_json(indent=2) + "\n")
        return

    _print_gas_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


@insurance_app.command("audit")
def audit_insurance_command(
    current: Annotated[
        Path | None,
        typer.Option(
            "--current",
            exists=True,
            dir_okay=False,
            help="PDF de la póliza actual.",
        ),
    ] = None,
    quote: Annotated[
        list[Path] | None,
        typer.Option(
            "--quote",
            exists=True,
            dir_okay=False,
            help="PDF de presupuesto alternativo (repetible de 1 a 3 veces).",
        ),
    ] = None,
    line: Annotated[
        str,
        typer.Option("--line", help="Ramo de seguro: auto, home/hogar o health/salud."),
    ] = "auto",
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Proveedor LLM: openai, anthropic, gemini u ollama.",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Nombre de modelo LLM opcional."),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Audita el escenario demo de seguros 100% offline."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve salida JSON validada contra el esquema Pydantic."),
    ] = False,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", dir_okay=False, help="Exporta informe Markdown a esta ruta."),
    ] = None,
) -> None:
    """Audita pólizas de seguro PDF con grounding obligatorio y plazos art. 22 LCS."""
    if not demo and (current is None or not quote):
        typer.echo(
            "Error: debes indicar --demo o --current <pdf> junto con 1-3 --quote <pdf>.",
            err=True,
        )
        raise typer.Exit(code=2)

    from peseta_cli.ai.errors import AiPipelineError
    from peseta_cli.services.insurance import run_insurance_audit
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError

    try:
        bundle = run_insurance_audit(
            demo=demo,
            current_pdf=current,
            quote_pdfs=quote,
            line_of_business=line,
            provider=provider,
            model=model,
        )
        if report_md is not None:
            from peseta_core.reporting import render_markdown_report

            _write_markdown_report(
                report_md,
                render_markdown_report(insurance=bundle.result),
            )
    except (InsuranceError, AiPipelineError, PiiLeakError, ValueError, OSError) as exc:
        typer.echo(f"Error en auditoría de seguros: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        sys.stdout.write(bundle.result.model_dump_json(indent=2) + "\n")
        return

    _print_insurance_summary(bundle)
    if report_md is not None:
        typer.echo(f"Informe Markdown exportado en: {report_md}")


@app.command("report")
def report_command(
    demo: Annotated[
        bool,
        typer.Option("--demo", help="Consolida las 4 verticales del perfil demo en Markdown."),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            dir_okay=False,
            help="Ruta del archivo Markdown de salida (si se omite, imprime en stdout).",
        ),
    ] = None,
) -> None:
    """Genera un informe ejecutivo en Markdown consolidando Electricidad, Gas, Fuel y Seguros."""
    if not demo:
        typer.echo(
            "Error: indica --demo para generar el informe consolidado (o usa --report-md "
            "en cada subcomando).",
            err=True,
        )
        raise typer.Exit(code=2)

    from peseta_cli.services.electricity import run_electricity_simulation
    from peseta_cli.services.fuel import run_fuel_optimization
    from peseta_cli.services.gas import run_gas_simulation
    from peseta_cli.services.insurance import run_insurance_audit
    from peseta_core.electricity import ElectricityError
    from peseta_core.fuel import FuelError
    from peseta_core.gas import GasError
    from peseta_core.insurance import InsuranceError
    from peseta_core.privacy import PiiLeakError
    from peseta_core.reporting import render_markdown_report

    try:
        elec_bundle = run_electricity_simulation(demo=True)
        gas_bundle = run_gas_simulation(demo=True)
        fuel_bundle = run_fuel_optimization(demo=True, include_qr=False)
        ins_bundle = run_insurance_audit(demo=True)
        markdown = render_markdown_report(
            electricity=elec_bundle.output,
            gas=gas_bundle.output,
            fuel=fuel_bundle.result,
            insurance=ins_bundle.result,
        )
        if output is not None:
            _write_markdown_report(output, markdown)
            typer.echo(f"Informe Markdown guardado en: {output}")
        else:
            sys.stdout.write(markdown)
    except (
        ElectricityError,
        GasError,
        FuelError,
        InsuranceError,
        PiiLeakError,
        ValueError,
        OSError,
    ) as exc:
        typer.echo(f"Error generando informe Markdown: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@mcp_app.command("serve")
def serve_mcp_command() -> None:
    """Arranca el servidor MCP de peseta sobre transporte stdio."""
    from peseta_cli.mcp.server import run_mcp_stdio_server

    run_mcp_stdio_server()


@mcp_app.command("config")
def config_mcp_command(
    target: Annotated[
        McpTargetArg,
        typer.Option("--target", help="Cliente destino: claude, cursor, vscode u opencode."),
    ] = "cursor",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Muestra el merge/diff sin modificar archivos en disco."),
    ] = False,
    config_path: Annotated[
        Path | None,
        typer.Option("--config-path", help="Ruta JSON personalizada (útil para pruebas)."),
    ] = None,
) -> None:
    """Instala el servidor MCP de peseta haciendo merge JSON seguro y copia .bak."""
    from peseta_cli.mcp.configurator import configure_mcp_client

    try:
        res = configure_mcp_client(target, dry_run=dry_run, config_path=config_path)
    except (ValueError, OSError) as exc:
        typer.echo(f"Error configurando cliente MCP: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if dry_run:
        typer.echo(f"[dry-run] Config destino ({res.target}): {res.config_path}")
        typer.echo(res.diff or res.merged_json)
        return

    typer.echo(f"Configuración MCP actualizada para {res.target}: {res.config_path}")
    if res.backup_path is not None:
        typer.echo(f"Copia de seguridad creada en: {res.backup_path}")


def _print_profile_summary(snapshot: ProfileSnapshot) -> None:
    """Renderiza el perfil local en una tabla Rich limpia."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    prof = snapshot.profile
    state_label = "Guardado en SQLite local" if snapshot.persisted else "Valores de fábrica"
    table = Table(title=f"Perfil local peseta ({state_label})")
    table.add_column("Campo")
    table.add_column("Valor efectivo")
    table.add_column("Origen")

    rows = (
        ("territorio", prof.territorio),
        ("bono_social", prof.bono_social),
        ("carburante", prof.carburante),
        ("consumo_l_100km", f"{prof.consumo_l_100km} L/100km"),
        ("litros_repostaje", f"{prof.litros_repostaje} L"),
        ("potencia_p1_kw", f"{prof.potencia_p1_kw} kW"),
        ("potencia_p2_kw", f"{prof.potencia_p2_kw} kW"),
    )
    for field_name, formatted in rows:
        src = snapshot.sources.get(field_name, "fabrica")
        src_badge = "[bold green]perfil[/bold green]" if src == "perfil" else "[dim]fabrica[/dim]"
        table.add_row(field_name, formatted, src_badge)
    console.print(table)


@perfil_app.callback(invoke_without_command=True)
def perfil_root_callback(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actual en JSON estricto."),
    ] = False,
) -> None:
    """Muestra o gestiona la configuración local de preferencias de peseta."""
    if ctx.invoked_subcommand is not None:
        return
    from peseta_cli.services.profile import show_profile

    snap = show_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("mostrar")
def mostrar_perfil_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actual en JSON estricto."),
    ] = False,
) -> None:
    """Muestra los valores activos del perfil local y si proceden de SQLite o fábrica."""
    from peseta_cli.services.profile import show_profile

    snap = show_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("configurar")
def configurar_perfil_command(
    territorio: Annotated[
        str | None,
        typer.Option(
            "--territorio",
            help="Régimen fiscal: peninsula, baleares, canarias, ceuta o melilla.",
        ),
    ] = None,
    bono_social: Annotated[
        str | None,
        typer.Option(
            "--bono-social",
            help="Nivel bono social: ninguno, vulnerable o vulnerable_severo.",
        ),
    ] = None,
    carburante: Annotated[
        str | None,
        typer.Option(
            "--carburante",
            help="Combustible habitual: G95E5, G98E5, GOA, GOA+ o GLP.",
        ),
    ] = None,
    consumo: Annotated[
        Decimal | None,
        typer.Option("--consumo", help="Consumo medio del vehículo (L/100km, > 0 y <= 40)."),
    ] = None,
    litros: Annotated[
        Decimal | None,
        typer.Option("--litros", help="Litros habituales por repostaje (> 0 y <= 200)."),
    ] = None,
    potencia_p1: Annotated[
        Decimal | None,
        typer.Option("--potencia-p1", help="Potencia contratada P1 (kW, > 0 y <= 15)."),
    ] = None,
    potencia_p2: Annotated[
        Decimal | None,
        typer.Option("--potencia-p2", help="Potencia contratada P2 (kW, > 0 y <= 15)."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve el perfil actualizado en JSON estricto."),
    ] = False,
) -> None:
    """Guarda preferencias personales en SQLite local (actualización parcial segura)."""
    from peseta_cli.services.profile import configure_profile
    from peseta_core.privacy import PiiLeakError
    from peseta_core.profile import ProfileValidationError

    try:
        snap = configure_profile(
            territorio=territorio,
            bono_social=bono_social,
            carburante=carburante,
            consumo_l_100km=consumo,
            litros_repostaje=litros,
            potencia_p1_kw=potencia_p1,
            potencia_p2_kw=potencia_p2,
        )
    except ProfileValidationError as exc:
        typer.echo(f"Error de validación en perfil: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except (PiiLeakError, ValueError, OSError) as exc:
        typer.echo(f"Error guardando perfil: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    _print_profile_summary(snap)


@perfil_app.command("reset")
def reset_perfil_command(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Devuelve los valores de fábrica restaurados en JSON."),
    ] = False,
) -> None:
    """Elimina el perfil personalizado de SQLite y restaura los valores de fábrica."""
    from peseta_cli.services.profile import reset_profile

    snap = reset_profile()
    if json_output:
        sys.stdout.write(snap.model_dump_json(indent=2) + "\n")
        return
    typer.echo("Perfil restablecido a valores de fábrica.")
    _print_profile_summary(snap)
