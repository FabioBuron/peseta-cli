"""Catálogo puro stdlib de ayuda progresiva, metadatos y ejemplos para humanos y agentes."""

from __future__ import annotations

from dataclasses import dataclass

from peseta_cli._root_help import ROOT_HELP_EPILOG as ROOT_HELP_EPILOG

GLOBAL_EXIT_CODES: tuple[tuple[int, str], ...] = (
    (0, "Éxito: resultado válido emitido en stdout."),
    (1, "Error operativo, de red/APIs externas o verificación de privacidad PII."),
    (2, "Error de validación, argumentos inválidos, comando desconocido o modo no-TTY."),
)

VALID_COMMAND_NAMES: tuple[str, ...] = (
    "luz",
    "gas",
    "ruta",
    "telco",
    "seguros",
    "hipoteca",
    "perfil",
    "informe",
    "mcp",
    "describe",
    "ayuda",
)

LEGACY_COMMAND_ALIASES: dict[str, str] = {
    "electricity": "luz",
    "electricity simulate": "luz",
    "gas simulate": "gas",
    "fuel": "ruta",
    "fuel optimize": "ruta",
    "insurance": "seguros",
    "insurance audit": "seguros",
    "mortgage": "hipoteca",
    "report": "informe",
}


@dataclass(frozen=True)
class ParamHelpSpec:
    """Metadatos estáticos de un parámetro o flag para `describe`."""

    name: str
    kind: str  # "argument" | "option"
    flags: tuple[str, ...]
    type: str
    required: bool
    allowed_values: tuple[str, ...] | None
    factory_default: object
    profile_field: str | None
    description: str


@dataclass(frozen=True)
class CommandHelpSpec:
    """Especificación extendida de un comando CLI para `--help`, `ayuda` y `describe`."""

    name: str
    panel: str
    summary: str
    description: str
    legacy_aliases: tuple[str, ...]
    autodetected_formats: tuple[str, ...]
    profile_integration: str
    privacy_and_fallback: tuple[str, ...]
    examples: tuple[tuple[str, str], ...]
    exit_codes: tuple[tuple[int, str], ...]
    params: tuple[ParamHelpSpec, ...]


COMMAND_SPECS: dict[str, CommandHelpSpec] = {
    "luz": CommandHelpSpec(
        name="luz",
        panel="Comandos principales",
        summary="Simula tarifas eléctricas 2.0TD y potencia óptima (QR CNMC, PDF, CSV o manual).",
        description=(
            "Calcula el coste real al céntimo en 2.0TD desglosando potencia, energía P1/P2/P3, "
            "financiación y descuento de bono social, IEE histórico, alquiler e IVA/IGIC/IPSI. "
            "Compara PVPC horario oficial (REE) frente al catálogo CNMC y recomienda potencia "
            "óptima P1/P2 (exacta con maxímetro Datadis u orientativa)."
        ),
        legacy_aliases=("electricity simulate",),
        autodetected_formats=(
            "URL QR CNMC (https://comparador.cnmc.gob.es/...) pasada como argumento ENTRADA.",
            "Archivo .txt con la URL del QR oficial CNMC.",
            "Factura .pdf sin QR (extraída con peseta[ai] + redacción 2 capas + grounding).",
            "CSV .csv de Datadis: detecta automáticamente si es curva horaria kWh o maxímetro kW.",
            "Simulación manual directa mediante --kwh-p1, --kwh-p2, --kwh-p3 y --dias.",
        ),
        profile_integration=(
            "Si no hay QR/PDF ni flag explícito, aplica territorio (--territorio/--cp), "
            "bono_social (--bono-social) y potencia_p1_kw / potencia_p2_kw de `peseta perfil` "
            "(precedencia: flag CLI > perfil SQLite > valor de fábrica)."
        ),
        privacy_and_fallback=(
            "CUPS se almacena únicamente como hash SHA-256 + máscara (ES00...XXXX) en SQLite.",
            "En PDF sin QR redacta PII en 2 capas (regex mod-23/529 + NER local) antes del LLM.",
            "Por defecto consulta en local apidatos.ree.es y la API pública CNMC (caché SQLite "
            "compacta 24 h); cae a catálogo curado o caché con --offline.",
        ),
        examples=(
            ("Ejecutar demo offline en JSON estricto", "peseta luz --demo --json"),
            (
                "Simular factura desde archivo QR + maxímetro Datadis sin red",
                "peseta luz factura.qr.txt --maximetro max.csv --offline --json",
            ),
            (
                "Simular consumo manual de 30 días usando preferencias del perfil",
                "peseta luz --kwh-p1 110 --kwh-p2 120 --kwh-p3 190 --dias 30 --json",
            ),
        ),
        exit_codes=(
            (0, "Simulación completada; JSON válido emitido si --json está activo."),
            (1, "Error parseando QR/CSV, fallo de red sin caché, fallo AI o alerta de PII."),
            (2, "Faltan entradas requeridas, valores negativos/inválidos o --tui fuera de TTY."),
        ),
        params=(
            ParamHelpSpec(
                name="entrada",
                kind="argument",
                flags=("ENTRADA",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="URL QR CNMC, PDF sin QR, CSV Datadis (.csv) o archivo .txt del QR.",
            ),
            ParamHelpSpec(
                name="qr",
                kind="option",
                flags=("--qr",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="URL del QR oficial CNMC o ruta a archivo .txt.",
            ),
            ParamHelpSpec(
                name="pdf",
                kind="option",
                flags=("--pdf",),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Factura eléctrica PDF sin QR (requiere extra peseta[ai]).",
            ),
            ParamHelpSpec(
                name="csv",
                kind="option",
                flags=("--csv", "--datadis-hourly"),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description=(
                    "CSV horario/cuartohorario (Datadis, i-DE, e-distribución, UFD, E-REDES; "
                    "descarta CUPS/PII en lectura)."
                ),
            ),
            ParamHelpSpec(
                name="margen_potencia_pct",
                kind="option",
                flags=("--margen-potencia-pct",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Margen de seguridad P1/P2 en % (defecto: 15% horario, 5% 15m).",
            ),
            ParamHelpSpec(
                name="maximetro",
                kind="option",
                flags=("--maximetro", "--datadis-maximeter"),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="CSV cuartohorario de maxímetro (kW) de Datadis.",
            ),
            ParamHelpSpec(
                name="kwh_p1",
                kind="option",
                flags=("--kwh-p1",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Consumo manual en periodo punta P1 (kWh).",
            ),
            ParamHelpSpec(
                name="kwh_p2",
                kind="option",
                flags=("--kwh-p2",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Consumo manual en periodo llano P2 (kWh).",
            ),
            ParamHelpSpec(
                name="kwh_p3",
                kind="option",
                flags=("--kwh-p3",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Consumo manual en periodo valle P3 (kWh).",
            ),
            ParamHelpSpec(
                name="dias",
                kind="option",
                flags=("--dias", "--days"),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=30,
                profile_field=None,
                description="Duración en días para simulación manual.",
            ),
            ParamHelpSpec(
                name="importe_actual",
                kind="option",
                flags=("--importe-actual",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Importe actual de factura para comparar ahorro (EUR).",
            ),
            ParamHelpSpec(
                name="potencia_p1",
                kind="option",
                flags=("--potencia-p1", "--power-p1"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="4.6",
                profile_field="potencia_p1_kw",
                description="Potencia contratada P1 (kW).",
            ),
            ParamHelpSpec(
                name="potencia_p2",
                kind="option",
                flags=("--potencia-p2", "--power-p2"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="4.6",
                profile_field="potencia_p2_kw",
                description="Potencia contratada P2 (kW).",
            ),
            ParamHelpSpec(
                name="cp",
                kind="option",
                flags=("--cp", "--postal-code"),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default="28013",
                profile_field=None,
                description="Código postal explícito para determinar territorio fiscal.",
            ),
            ParamHelpSpec(
                name="territorio",
                kind="option",
                flags=("--territorio",),
                type="string | null",
                required=False,
                allowed_values=("peninsula", "baleares", "canarias", "ceuta", "melilla"),
                factory_default="peninsula",
                profile_field="territorio",
                description="Régimen fiscal aplicado cuando no hay QR ni --cp.",
            ),
            ParamHelpSpec(
                name="bono_social",
                kind="option",
                flags=("--bono-social",),
                type="string | null",
                required=False,
                allowed_values=("ninguno", "vulnerable", "vulnerable_severo"),
                factory_default="ninguno",
                profile_field="bono_social",
                description="Descuento de bono social aplicado cuando el QR no lo especifica.",
            ),
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Simula el escenario demo 2.0TD 100% offline.",
            ),
            ParamHelpSpec(
                name="top",
                kind="option",
                flags=("--top",),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=10,
                profile_field=None,
                description="Número máximo de ofertas en el ranking.",
            ),
            ParamHelpSpec(
                name="sin_permanencia",
                kind="option",
                flags=("--sin-permanencia",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Filtra únicamente tarifas sin compromiso de permanencia.",
            ),
            ParamHelpSpec(
                name="solo_regulada",
                kind="option",
                flags=("--solo-regulada",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Muestra únicamente la tarifa regulada PVPC.",
            ),
            ParamHelpSpec(
                name="incluir_locales",
                kind="option",
                flags=("--incluir-locales",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Incluye ofertas CNMC restringidas a otras provincias/territorios.",
            ),
            ParamHelpSpec(
                name="excedentes_kwh",
                kind="option",
                flags=("--excedentes-kwh",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="0",
                profile_field=None,
                description="Excedentes solares vertidos en el periodo (kWh, RD 244/2019).",
            ),
            ParamHelpSpec(
                name="bateria_virtual",
                kind="option",
                flags=("--bateria-virtual",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Modela batería virtual comercial para excedentes (mercado libre).",
            ),
            ParamHelpSpec(
                name="cuota_bateria_virtual",
                kind="option",
                flags=("--cuota-bateria-virtual",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="0.00",
                profile_field=None,
                description="Cuota mensual sin IVA de la batería virtual (EUR/mes).",
            ),
            ParamHelpSpec(
                name="km_mensuales_ev",
                kind="option",
                flags=("--km-mensuales-ev",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="0",
                profile_field=None,
                description="Km/mes estimados de recarga doméstica EV en horario valle P3.",
            ),
            ParamHelpSpec(
                name="consumo_ev",
                kind="option",
                flags=("--consumo-ev",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="17.0",
                profile_field="consumo_ev_kwh_100km",
                description="Consumo EV (kWh/100km) para recarga doméstica nocturna.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite JSON estricto en stdout y errores JSON en stderr.",
            ),
            ParamHelpSpec(
                name="offline",
                kind="option",
                flags=("--offline",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Prohíbe peticiones de red; usa caché local y catálogo curado.",
            ),
            ParamHelpSpec(
                name="informe_md",
                kind="option",
                flags=("--informe-md", "--report-md"),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Exporta un informe Markdown a esta ruta.",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre el resultado en la pestaña Luz de Textual (requiere TTY).",
            ),
            ParamHelpSpec(
                name="no_input",
                kind="option",
                flags=("--no-input",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Fuerza modo no interactivo bloqueando TUI/prompts.",
            ),
        ),
    ),
    "gas": CommandHelpSpec(
        name="gas",
        panel="Comandos principales",
        summary="Simula Gas Natural (peajes RL.1/RL.2/RL.3, TUR BOE, IEH e impuestos).",
        description=(
            "Simula el coste regulado y de mercado libre de Gas Natural aplicando el orden legal: "
            "término fijo, término variable, IEH (0,00234 EUR/kWh Península/Baleares), alquiler "
            "de contador e IVA/IGIC/IPSI. Detecta si tu peaje RL está mal asignado según consumo "
            "anualizado."
        ),
        legacy_aliases=("gas simulate",),
        autodetected_formats=(
            "URL QR oficial CNMC de gas (https://comparador.cnmc.gob.es/...) pasada en ENTRADA.",
            "Archivo .txt con la URL del QR CNMC de gas natural.",
            "Factura .pdf sin QR (extraída con peseta[ai] + redacción 2 capas + grounding).",
            "Entrada en energía directa (--kwh) o volumen (--m3 * --pcs, por defecto 11,70).",
            "Inferencia automática de peaje doméstico RL1 (<=5.000 kWh), RL2 (<=15.000) o RL3.",
        ),
        profile_integration=(
            "Usa `territorio` de `peseta perfil` para calcular IVA (21%), IGIC (0% energia / 7% "
            "contador en Canarias) o IPSI (Ceuta/Melilla) si no se pasa --cp ni --territorio."
        ),
        privacy_and_fallback=(
            "CUPS validado y enmascarado (ES00...XXXX); jamás se imprimen datos personales.",
            "En PDF sin QR exige peseta[ai] con redacción PII en 2 capas y grounding literal.",
            "Por defecto descarga TUR BOE y mercado libre desde la API pública CNMC en local "
            "(caché SQLite compacta 24 h) sin requerir configuración externa.",
            "El alias oculto `peseta gas simulate` sigue operativo para automatizaciones v0.2.0.",
        ),
        examples=(
            ("Simular escenario demo de gas RL.2 en JSON", "peseta gas --demo --json"),
            (
                "Parsear factura desde URL QR oficial CNMC de gas natural",
                'peseta gas "https://comparador.cnmc.gob.es/comparador/QRG?..." --json',
            ),
            (
                "Simular consumo de 450 kWh en 60 días y comprobar peaje RL",
                "peseta gas --kwh 450 --dias 60 --json",
            ),
        ),
        exit_codes=(
            (0, "Simulación completada; JSON válido en stdout si --json está activo."),
            (1, "Error parseando QR/PDF, fallo de dominio en peaje o rango fiscal."),
            (2, "Faltan ENTRADA/--kwh/--m3/--demo, entrada no reconocida o --tui sin TTY."),
        ),
        params=(
            ParamHelpSpec(
                name="entrada",
                kind="argument",
                flags=("ENTRADA",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="URL QR CNMC de gas, archivo .txt o factura .pdf sin QR.",
            ),
            ParamHelpSpec(
                name="kwh",
                kind="option",
                flags=("--kwh",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Consumo del periodo en kWh.",
            ),
            ParamHelpSpec(
                name="m3",
                kind="option",
                flags=("--m3",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Consumo del periodo en metros cúbicos (m3).",
            ),
            ParamHelpSpec(
                name="pcs",
                kind="option",
                flags=("--pcs",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="11.70",
                profile_field=None,
                description="Poder calorífico superior en kWh/m3.",
            ),
            ParamHelpSpec(
                name="dias",
                kind="option",
                flags=("--dias", "--days"),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=60,
                profile_field=None,
                description="Duración en días cuando no se indican --inicio y --fin.",
            ),
            ParamHelpSpec(
                name="peaje",
                kind="option",
                flags=("--peaje", "--toll"),
                type="string | null",
                required=False,
                allowed_values=("RL1", "RL2", "RL3"),
                factory_default=None,
                profile_field=None,
                description="Peaje actual contratado (si se omite, se infiere del consumo).",
            ),
            ParamHelpSpec(
                name="importe_actual",
                kind="option",
                flags=("--importe-actual", "--current-eur"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Importe real facturado del periodo para calcular ahorro exacto.",
            ),
            ParamHelpSpec(
                name="cp",
                kind="option",
                flags=("--cp", "--postal-code"),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default="28013",
                profile_field=None,
                description="Código postal para determinar el régimen fiscal.",
            ),
            ParamHelpSpec(
                name="territorio",
                kind="option",
                flags=("--territorio",),
                type="string | null",
                required=False,
                allowed_values=("peninsula", "baleares", "canarias", "ceuta", "melilla"),
                factory_default="peninsula",
                profile_field="territorio",
                description="Régimen fiscal aplicado si no se indica --cp.",
            ),
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Simula el escenario demo RL.2 100% offline.",
            ),
            ParamHelpSpec(
                name="top",
                kind="option",
                flags=("--top",),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=10,
                profile_field=None,
                description="Número máximo de tarifas mostradas.",
            ),
            ParamHelpSpec(
                name="sin_permanencia",
                kind="option",
                flags=("--sin-permanencia",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Filtra únicamente ofertas sin permanencia.",
            ),
            ParamHelpSpec(
                name="solo_regulada",
                kind="option",
                flags=("--solo-regulada",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Muestra únicamente la tarifa regulada TUR (BOE).",
            ),
            ParamHelpSpec(
                name="incluir_locales",
                kind="option",
                flags=("--incluir-locales",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Incluye ofertas CNMC restringidas a otras provincias/territorios.",
            ),
            ParamHelpSpec(
                name="offline",
                kind="option",
                flags=("--offline",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="No realiza llamadas de red; usa caché SQLite local o catálogo curado.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite JSON estricto validado por Pydantic.",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre el resultado en la pestaña Gas de Textual (requiere TTY).",
            ),
            ParamHelpSpec(
                name="no_input",
                kind="option",
                flags=("--no-input",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Desactiva prompts o apertura de TUI.",
            ),
        ),
    ),
    "ruta": CommandHelpSpec(
        name="ruta",
        panel="Comandos principales",
        summary=(
            "Optimiza paradas de repostaje o recarga EV en ruta "
            "(ORIGEN DESTINO o URL de Google/Apple Maps)."
        ),
        description=(
            "Calcula el coste neto real de cada estación o cargador DC (--ev) del corredor "
            "sumando energía/repostaje + desvío + valoración opcional del tiempo. "
            "Acepta enlaces cortos o largos de Google Maps (maps.app.goo.gl, google.com/maps/...) "
            "como único argumento ('peseta ruta \"<url>\"') o como destino "
            '(\'peseta ruta "Origen" "<url>"\' si solo trae destino), sanitizando direcciones '
            "privadas en local. Si Valhalla responde pero MITECO falla sin caché, devuelve "
            "exit 0 en modo degradado (degraded_mode: true, distancia, peajes, litros estimados "
            "y URLs base de Maps sin inventar precios). En modo --ev consulta MITECO REVE (OCPI) "
            "con fallback Overpass + catálogo CPO España, curva DC en 4 tramos y comparativa "
            "frente a combustión."
        ),
        legacy_aliases=("fuel optimize",),
        autodetected_formats=(
            "Pareja posicional ORIGEN DESTINO (ej. 'Palencia' 'Madrid' o '41.99,-4.54').",
            'Enlace corto o largo de Google Maps como 1 argumento: peseta ruta "<url>" '
            "(maps.app.goo.gl, goo.gl/maps, /maps/dir/... o ?api=1&origin=...&destination=...).",
            "Enlace de Google Maps como destino cuando el enlace móvil solo tiene destino o usa "
            '\'Mi ubicación\': peseta ruta "Origen" "<url>".',
            "URL única de Apple Maps (https://maps.apple.com/?saddr=...&daddr=...).",
            'Pins de lugar con subcomando cercano: peseta ruta cerca "<url>".',
        ),
        profile_integration=(
            "Lee `carburante`, `litros_repostaje` y `consumo_l_100km` (y en --ev: `bateria_kwh`, "
            "`consumo_ev_kwh_100km`, `potencia_max_dc_kw`, `margen_llegada_pct`) "
            "desde `peseta perfil`."
        ),
        privacy_and_fallback=(
            "Rechaza HTTP plano, file://, IPs privadas/loopback, localhost y host spoofing antes "
            "de abrir cualquier conexión HTTP en redirecciones (<=5 saltos).",
            "Sanitiza direcciones postales privadas en local y nunca persiste enlaces crudos "
            "de Google Maps ni PII en caché SQLite, reportes o salidas JSON.",
            "Modo por defecto local: Valhalla público FOSSGIS + Photon + MITECO provincial "
            "(prioridad IPv4, 1 reintento transitorio y fallback a caché SQLite caducada). "
            "Si MITECO cae sin caché pero Valhalla responde, devuelve ruta base degradada "
            "(exit 0, degraded_mode=true, best_stop=null, sin precios inventados).",
        ),
        examples=(
            ("Ejecutar escenario demo offline sin QR en JSON", "peseta ruta --demo --json"),
            ("Ejecutar escenario EV demo offline en JSON", "peseta ruta --ev --demo --json"),
            (
                "Optimizar corredor directo usando carburante y litros del perfil",
                'peseta ruta "Palencia" "Madrid" --json',
            ),
            (
                "Optimizar ruta EV con batería de 60 kWh y comparativa combustión",
                'peseta ruta --ev "Madrid" "Valencia" --bateria-kwh 60 '
                "--comparar-combustion --json",
            ),
            (
                "Buscar gasolineras cercanas con descuento de fidelización (ida/vuelta 2x)",
                'peseta ruta cerca "Palencia" --carburante G95E5 --litros 45 '
                "--descuento waylet:0.10 --json",
            ),
            (
                "Optimizar viaje ida y vuelta con control de depósito y descuentos",
                'peseta ruta "Palencia" "Madrid" --ida-y-vuelta --deposito-litros 45 '
                "--consumo 6.8 --combustible-inicial-pct 60 --json",
            ),
            (
                "Autodetectar enlace corto o largo de Google/Apple Maps con combustible explícito",
                'peseta ruta "https://maps.app.goo.gl/ejemploRuta" '
                "--carburante GOA+ --litros 50 --json",
            ),
            (
                "Buscar gasolineras cercanas a partir de un pin de Google Maps",
                'peseta ruta cerca "https://maps.app.goo.gl/ejemploPin" --json',
            ),
        ),
        exit_codes=(
            (0, "Ruta optimizada correctamente; JSON válido en stdout si --json está activo."),
            (1, "Ruta con ferry/imposible o fallo de MITECO/Valhalla."),
            (
                2,
                "URL de Maps inválida/bloqueada (anti-SSRF) o sin origen, falta DESTINO, "
                "parámetros <=0 o --tui sin TTY.",
            ),
        ),
        params=(
            ParamHelpSpec(
                name="origen",
                kind="argument",
                flags=("ORIGEN",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description=(
                    "Ciudad, 'lat,lon' o enlace corto/largo de Google/Apple Maps "
                    "(maps.app.goo.gl, google.com/maps/...). Las direcciones privadas se "
                    "sanitizan en local."
                ),
            ),
            ParamHelpSpec(
                name="destino",
                kind="argument",
                flags=("DESTINO",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description=(
                    "Ciudad, 'lat,lon' o enlace de destino/pin de Maps "
                    "(omitir si ORIGEN ya es una ruta completa)."
                ),
            ),
            ParamHelpSpec(
                name="carburante",
                kind="option",
                flags=("--carburante", "--fuel"),
                type="string | null",
                required=False,
                allowed_values=("G95E5", "G98E5", "GOA", "GOA+", "GLP"),
                factory_default="G95E5",
                profile_field="carburante",
                description="Tipo de combustible del vehículo.",
            ),
            ParamHelpSpec(
                name="litros",
                kind="option",
                flags=("--litros", "--liters"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="40",
                profile_field="litros_repostaje",
                description="Litros a repostar en la parada.",
            ),
            ParamHelpSpec(
                name="consumo",
                kind="option",
                flags=("--consumo", "--consumption"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="6.5",
                profile_field="consumo_l_100km",
                description="Consumo medio del vehículo en L/100km.",
            ),
            ParamHelpSpec(
                name="autonomia",
                kind="option",
                flags=("--autonomia", "--range-km"),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Autonomía restante (km); filtra al 90% por margen de seguridad.",
            ),
            ParamHelpSpec(
                name="deposito_litros",
                kind="option",
                flags=("--deposito-litros",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="deposito_litros",
                description="Capacidad del depósito (L) para planificación multi-parada DP.",
            ),
            ParamHelpSpec(
                name="combustible_inicial_pct",
                kind="option",
                flags=("--combustible-inicial-pct",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="50",
                profile_field=None,
                description="Nivel inicial del depósito (%, >0-100) en modo multi-parada.",
            ),
            ParamHelpSpec(
                name="margen_reserva_pct",
                kind="option",
                flags=("--margen-reserva-pct",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=15,
                profile_field="margen_reserva_pct",
                description="Margen de reserva en paradas intermedias (5-40%).",
            ),
            ParamHelpSpec(
                name="nivel_llegada_pct",
                kind="option",
                flags=("--nivel-llegada-pct",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=15,
                profile_field=None,
                description="Nivel mínimo de combustible en destino (5-50%).",
            ),
            ParamHelpSpec(
                name="max_paradas",
                kind="option",
                flags=("--max-paradas",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Máximo de paradas permitidas en modo depósito (1-20; sin tope).",
            ),
            ParamHelpSpec(
                name="penalizacion_parada",
                kind="option",
                flags=("--penalizacion-parada",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="2.00",
                profile_field=None,
                description=(
                    "Fricción anti-microparadas en EUR/parada para el DP "
                    "(0 = óptimo teórico puro; no se suma al coste real de bomba)."
                ),
            ),
            ParamHelpSpec(
                name="sin_low_cost",
                kind="option",
                flags=("--sin-low-cost", "--incluir-low-cost"),
                type="boolean | null",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="excluir_low_cost",
                description="Excluye gasolineras low-cost/hipermercados (o anula perfil).",
            ),
            ParamHelpSpec(
                name="solo_primeras_marcas",
                kind="option",
                flags=("--solo-primeras-marcas", "--todas-las-marcas"),
                type="boolean | null",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="solo_primeras_marcas",
                description="Permite solo primeras marcas (o anula perfil).",
            ),
            ParamHelpSpec(
                name="marca",
                kind="option",
                flags=("--marca",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="marcas_preferidas",
                description="Filtrar por marca (repetible o comas, soporta cepsa/moeve).",
            ),
            ParamHelpSpec(
                name="excluir_marca",
                kind="option",
                flags=("--excluir-marca",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="marcas_excluidas",
                description="Excluir marca (repetible o comas).",
            ),
            ParamHelpSpec(
                name="descuento",
                kind="option",
                flags=("--descuento",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="descuentos_marca",
                description="Descuentos fidelización clave:valor (€/L o %, ej. waylet:0.10).",
            ),
            ParamHelpSpec(
                name="sin_descuentos",
                kind="option",
                flags=("--sin-descuentos",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Ignora los descuentos de fidelización guardados en perfil.",
            ),
            ParamHelpSpec(
                name="ida_y_vuelta",
                kind="option",
                flags=("--ida-y-vuelta",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Planifica trayecto completo A->B->A (combustión y --ev).",
            ),
            ParamHelpSpec(
                name="sin_peajes",
                kind="option",
                flags=("--sin-peajes",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="evitar_peajes",
                description=(
                    "Evita autopistas de peaje (Valhalla use_tolls=0) en combustión y --ev."
                ),
            ),
            ParamHelpSpec(
                name="con_peajes",
                kind="option",
                flags=("--con-peajes",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="evitar_peajes",
                description=(
                    "Permite peajes anulando puntualmente un perfil con evitar_peajes=True."
                ),
            ),
            ParamHelpSpec(
                name="valor_tiempo",
                kind="option",
                flags=("--valor-tiempo", "--time-value"),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="0.00",
                profile_field=None,
                description="Coste atribuido a tu tiempo en EUR/hora para penalizar desvíos/carga.",
            ),
            ParamHelpSpec(
                name="ev",
                kind="option",
                flags=("--ev",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Activa el optimizador EV (0, 1 o múltiples paradas DC + REVE/CPO).",
            ),
            ParamHelpSpec(
                name="bateria_kwh",
                kind="option",
                flags=("--bateria-kwh",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="bateria_kwh",
                description="Capacidad útil de batería EV en kWh (solo --ev).",
            ),
            ParamHelpSpec(
                name="consumo_ev",
                kind="option",
                flags=("--consumo-ev",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="17.0",
                profile_field="consumo_ev_kwh_100km",
                description="Consumo medio EV en kWh/100km (solo --ev).",
            ),
            ParamHelpSpec(
                name="potencia_dc",
                kind="option",
                flags=("--potencia-dc",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="150",
                profile_field="potencia_max_dc_kw",
                description="Potencia máxima de carga rápida DC del vehículo en kW (solo --ev).",
            ),
            ParamHelpSpec(
                name="soc_inicial",
                kind="option",
                flags=("--soc-inicial",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="80",
                profile_field=None,
                description="Porcentaje inicial de batería al salir (1-100%, solo --ev).",
            ),
            ParamHelpSpec(
                name="margen_llegada",
                kind="option",
                flags=("--margen-llegada",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=15,
                profile_field="margen_llegada_pct",
                description="Porcentaje mínimo de batería en destino (5-50%, solo --ev).",
            ),
            ParamHelpSpec(
                name="comparar_combustion",
                kind="option",
                flags=("--comparar-combustion",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Destaca la comparativa económica EV vs combustión en el resumen.",
            ),
            ParamHelpSpec(
                name="parada",
                kind="option",
                flags=("--parada", "--via"),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Parada intermedia opcional en la ruta (repetible).",
            ),
            ParamHelpSpec(
                name="url",
                kind="option",
                flags=("--url", "--maps-url"),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="URL oficial de Google Maps o Apple Maps.",
            ),
            ParamHelpSpec(
                name="sin_qr",
                kind="option",
                flags=("--sin-qr", "--no-qr"),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Oculta el código QR en terminal.",
            ),
            ParamHelpSpec(
                name="verificar_desvio",
                kind="option",
                flags=("--verificar-desvio", "--verify-detour"),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description=(
                    "Verifica desvío real y sentido de calzada en Valhalla "
                    "(Branch-and-Bound, máx. 5, caché SQLite)."
                ),
            ),
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Ejecuta la ruta demo offline Madrid->Valencia.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite JSON estricto en stdout.",
            ),
            ParamHelpSpec(
                name="offline",
                kind="option",
                flags=("--offline",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Bloquea llamadas de red (usa --demo para probar offline).",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre el resultado en la pestaña Ruta de Textual (requiere TTY).",
            ),
            ParamHelpSpec(
                name="no_input",
                kind="option",
                flags=("--no-input",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Fuerza modo no interactivo.",
            ),
        ),
    ),
    "telco": CommandHelpSpec(
        name="telco",
        panel="Comandos principales",
        summary="Optimiza combinaciones de fibra, fijo, móvil y streaming (17 operadores/OMVs).",
        description=(
            "Evalúa de forma exacta y determinista (0 a 10 líneas móviles) paquetes "
            "convergentes de un solo operador frente a combinaciones divididas multioperador, "
            "comparando suscripciones de streaming/TV incluidas vs contratadas aparte, "
            "separando precio del primer año (promos) y cuota definitiva."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Parámetros directos (--fibra, --moviles '50,100' o --movil repetible, --fijo).",
            "Filtro de red física (--red y --excluir-red: "
            "movistar|orange|vodafone|masorange|digi|adamo|avatel) y --solo-un-operador.",
            "Comparación con streaming/TV "
            "(--streaming netflix,dazn,prime,max,disney,movistar_plus).",
            "Modo offline reproducible mediante --demo.",
        ),
        profile_integration=(
            "No depende de CUPS ni datos fiscales locales; persiste historial agregado sin PII "
            "en SQLite local (telco_optimizations)."
        ),
        privacy_and_fallback=(
            "Funciona 100% en local con el catálogo curado incluido y caché SQLite local.",
            "Verifica assert_no_pii antes de emitir JSON o guardar el historial.",
        ),
        examples=(
            ("Ejecutar escenario de demostración en tabla Rich", "peseta telco --demo"),
            (
                "Comparar 600 Mbps y 2 líneas sin permanencia",
                "peseta telco --fibra 600 --moviles 50,100 --sin-permanencia --actual 68",
            ),
            ("Emitir ranking estructurado en JSON para agentes", "peseta telco --demo --json"),
        ),
        exit_codes=(
            (0, "Optimización completada correctamente."),
            (1, "Error operativo o bloqueo de privacidad PII."),
            (2, "Parámetros inválidos (velocidad, líneas > 10, --actual o --top)."),
        ),
        params=(
            ParamHelpSpec(
                name="fibra",
                kind="option",
                flags=("--fibra",),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=600,
                profile_field=None,
                description="Mbps mínimos de fibra (0 = solo móvil).",
            ),
            ParamHelpSpec(
                name="moviles",
                kind="option",
                flags=("--moviles",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default="50",
                profile_field=None,
                description="GB mínimos por línea separados por comas (ej. '50,100').",
            ),
            ParamHelpSpec(
                name="movil",
                kind="option",
                flags=("--movil",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="GB mínimos por línea (repetible, ej. --movil 50 --movil 25).",
            ),
            ParamHelpSpec(
                name="fijo",
                kind="option",
                flags=("--fijo", "--sin-fijo"),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Exigir teléfono fijo incluido o complemento.",
            ),
            ParamHelpSpec(
                name="red",
                kind="option",
                flags=("--red",),
                type="list[string] | null",
                required=False,
                allowed_values=(
                    "movistar",
                    "orange",
                    "vodafone",
                    "masorange",
                    "digi",
                    "adamo",
                    "avatel",
                ),
                factory_default=None,
                profile_field=None,
                description="Filtrar por red física preferida (repetible o por comas).",
            ),
            ParamHelpSpec(
                name="excluir_red",
                kind="option",
                flags=("--excluir-red",),
                type="list[string] | null",
                required=False,
                allowed_values=(
                    "movistar",
                    "orange",
                    "vodafone",
                    "masorange",
                    "digi",
                    "adamo",
                    "avatel",
                ),
                factory_default=None,
                profile_field=None,
                description="Excluir redes físicas de fibra o móvil (repetible o por comas).",
            ),
            ParamHelpSpec(
                name="solo_un_operador",
                kind="option",
                flags=("--solo-un-operador",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Desactiva combinaciones multioperador.",
            ),
            ParamHelpSpec(
                name="streaming",
                kind="option",
                flags=("--streaming",),
                type="string | null",
                required=False,
                allowed_values=("netflix", "dazn", "prime", "max", "disney", "movistar_plus"),
                factory_default=None,
                profile_field=None,
                description=(
                    "Servicios de streaming/TV separados por comas a incluir en el cálculo."
                ),
            ),
            ParamHelpSpec(
                name="actual",
                kind="option",
                flags=("--actual", "--gasto-actual", "--importe-actual"),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Cuota mensual actual en EUR (IVA incl.) para calcular ahorro.",
            ),
            ParamHelpSpec(
                name="penalizacion_baja",
                kind="option",
                flags=("--penalizacion-baja",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Penalización por baja anticipada en EUR (requiere --importe-actual).",
            ),
            ParamHelpSpec(
                name="meses_permanencia",
                kind="option",
                flags=("--meses-permanencia",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Meses restantes de permanencia (0..60, art. 67 LGTel).",
            ),
            ParamHelpSpec(
                name="penalizacion_fija",
                kind="option",
                flags=("--penalizacion-fija",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Trata la penalización como importe fijo no prorrateable.",
            ),
            ParamHelpSpec(
                name="sin_permanencia",
                kind="option",
                flags=("--sin-permanencia",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Excluir ofertas con permanencia (>0 meses).",
            ),
            ParamHelpSpec(
                name="incluir_promos",
                kind="option",
                flags=("--incluir-promos",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Ordenar por coste del 1er año incluyendo promociones.",
            ),
            ParamHelpSpec(
                name="incluir_historicas",
                kind="option",
                flags=("--incluir-historicas",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description=(
                    "Incluye ofertas históricas o descatalogadas (ej. Silbö) excluidas "
                    "del ranking vigente por defecto."
                ),
            ),
            ParamHelpSpec(
                name="top",
                kind="option",
                flags=("--top",),
                type="integer",
                required=False,
                allowed_values=None,
                factory_default=5,
                profile_field=None,
                description="Número máximo de combinaciones (1..20).",
            ),
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Escenario reproducible offline (600 Mbps + 2 líneas).",
            ),
            ParamHelpSpec(
                name="offline",
                kind="option",
                flags=("--offline",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Usa únicamente caché SQLite local o catálogo curado sin red.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite TelcoOptimizationOutput en JSON estricto.",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre la comparativa Telco en la TUI interactiva (requiere TTY).",
            ),
        ),
    ),
    "seguros": CommandHelpSpec(
        name="seguros",
        panel="Comandos principales",
        summary="Audita pólizas PDF, compara renovaciones y genera bajas/reclamaciones LCS/DGSFP.",
        description=(
            "Compara prima, franquicia, capitales y exclusiones entre la póliza actual y "
            "1-3 presupuestos alternativos. Además incluye 'peseta seguros comparar' "
            "(renovación interanual PDF/JSON en auto, hogar, salud y vida con trampas por ramo), "
            "'peseta seguros directorio' (14 aseguradoras + DGSFP) y 'peseta seguros baja' "
            "(baja|oposicion-subida|reclamacion-dgsfp, art. 22.2/22.3 LCS, Orden ECO/734/2004)."
        ),
        legacy_aliases=("insurance audit",),
        autodetected_formats=(
            "Posicional PDF_ACTUAL + 1 a 3 opciones --presupuesto <archivo.pdf>.",
            "Equivalente explícito --poliza-actual / --current.",
        ),
        profile_integration=(
            "Independiente del perfil; todas las pólizas y presupuestos se leen localmente."
        ),
        privacy_and_fallback=(
            "Antes de llamar al LLM, redacta PII en 2 capas (regex español + Presidio/spaCy) "
            "y falla en cerrado si se detecta cualquier fuga antes o después del grounding.",
            "El historial en SQLite (`policy_audits`) solo persiste JSON sin PII verificado.",
        ),
        examples=(
            ("Ejecutar auditoría demo de seguros en JSON", "peseta seguros --demo --json"),
            (
                "Listar directorio verificado de 14 aseguradoras y DGSFP",
                "peseta seguros directorio --json",
            ),
            (
                "Auditar póliza actual contra dos presupuestos PDF (auto)",
                "peseta seguros actual.pdf --presupuesto oferta1.pdf "
                "--presupuesto oferta2.pdf --ramo auto --json",
            ),
            (
                "Auditar con proveedor LLM explícito y exportar informe Markdown",
                "peseta seguros hogar.pdf --presupuesto alt.pdf --ramo hogar "
                "--proveedor openai --informe-md auditoria.md",
            ),
        ),
        exit_codes=(
            (0, "Auditoría completada con grounding literal y cero PII."),
            (1, "Fallo de grounding literal, PDF corrupto, falta peseta[ai]/clave o PII."),
            (2, "Faltan PDFs o --demo, >3 presupuestos o --tui sin TTY."),
        ),
        params=(
            ParamHelpSpec(
                name="pdf_actual",
                kind="argument",
                flags=("PDF_ACTUAL",),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="PDF de tu póliza actual (requiere extra peseta[ai]).",
            ),
            ParamHelpSpec(
                name="presupuesto",
                kind="option",
                flags=("--presupuesto", "--quote"),
                type="list[path] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="PDF de presupuesto alternativo (repetible 1 a 3 veces).",
            ),
            ParamHelpSpec(
                name="ramo",
                kind="option",
                flags=("--ramo", "--line"),
                type="string",
                required=False,
                allowed_values=("auto", "hogar", "salud", "vida"),
                factory_default="auto",
                profile_field=None,
                description="Ramo de seguro a auditar.",
            ),
            ParamHelpSpec(
                name="proveedor",
                kind="option",
                flags=("--proveedor", "--provider"),
                type="string | null",
                required=False,
                allowed_values=("openai", "anthropic", "gemini", "ollama"),
                factory_default=None,
                profile_field=None,
                description="Proveedor LLM estructurado (auto-detectado desde variables env).",
            ),
            ParamHelpSpec(
                name="modelo",
                kind="option",
                flags=("--modelo", "--model"),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Identificador de modelo LLM.",
            ),
            ParamHelpSpec(
                name="fecha_referencia",
                kind="option",
                flags=("--fecha-referencia",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Fecha de referencia ISO YYYY-MM-DD para ventana art. 22 LCS.",
            ),
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Audita el escenario demo offline.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite InsuranceAuditResult en JSON estricto.",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre la auditoría en la pestaña Seguros de Textual (requiere TTY).",
            ),
            ParamHelpSpec(
                name="no_input",
                kind="option",
                flags=("--no-input",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Fuerza modo no interactivo.",
            ),
        ),
    ),
    "perfil": CommandHelpSpec(
        name="perfil",
        panel="Perfil e Informes",
        summary="Configura territorio, bono social, vehículo y potencia persistidos en SQLite.",
        description=(
            "Gestiona las preferencias locales no sensibles almacenadas en la tabla singleton "
            "`user_profile` (SQLite user_version=9). Permite consulta (`mostrar`), actualización "
            "parcial (`configurar`, incluida `--politica-mcp`), restauración (`reset`) y "
            "edición interactiva en la pestaña Perfil de la TUI (`--tui`)."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Subcomandos: `mostrar`, `configurar`, `reset` (o `peseta perfil [--tui]`).",
        ),
        profile_integration=(
            "Este comando gestiona el perfil de origen usado en cascada por `luz`, `gas` y `ruta`."
        ),
        privacy_and_fallback=(
            "No almacena nombre, DNI, IBAN, matrícula ni CUPS en claro; solo parámetros técnicos.",
            "Si aún no existe peseta.db en disco, leer el perfil devuelve fábrica sin crearlo.",
        ),
        examples=(
            (
                "Mostrar perfil activo y origen de cada campo en JSON",
                "peseta perfil mostrar --json",
            ),
            (
                "Configurar territorio Canarias y diésel premium con consumo",
                "peseta perfil configurar --territorio canarias --carburante GOA+ "
                "--consumo 5.4 --json",
            ),
            ("Restablecer todos los campos a valores de fábrica", "peseta perfil reset --json"),
        ),
        exit_codes=(
            (0, "Lectura, actualización o reseteo aplicado correctamente."),
            (1, "Error de I/O persistiendo SQLite local."),
            (2, "Subcomando configurar sin flags, enum inválido o valor numérico fuera de rango."),
        ),
        params=(
            ParamHelpSpec(
                name="territorio",
                kind="option",
                flags=("--territorio",),
                type="string | null",
                required=False,
                allowed_values=("peninsula", "baleares", "canarias", "ceuta", "melilla"),
                factory_default="peninsula",
                profile_field="territorio",
                description="Territorio fiscal predeterminado.",
            ),
            ParamHelpSpec(
                name="bono_social",
                kind="option",
                flags=("--bono-social",),
                type="string | null",
                required=False,
                allowed_values=("ninguno", "vulnerable", "vulnerable_severo"),
                factory_default="ninguno",
                profile_field="bono_social",
                description="Nivel de bono social eléctrico.",
            ),
            ParamHelpSpec(
                name="carburante",
                kind="option",
                flags=("--carburante",),
                type="string | null",
                required=False,
                allowed_values=("G95E5", "G98E5", "GOA", "GOA+", "GLP"),
                factory_default="G95E5",
                profile_field="carburante",
                description="Carburante habitual del vehículo.",
            ),
            ParamHelpSpec(
                name="consumo",
                kind="option",
                flags=("--consumo",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="6.5",
                profile_field="consumo_l_100km",
                description="Consumo medio (L/100km, > 0 y <= 40).",
            ),
            ParamHelpSpec(
                name="litros",
                kind="option",
                flags=("--litros",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="40",
                profile_field="litros_repostaje",
                description="Litros habituales por repostaje (> 0 y <= 200).",
            ),
            ParamHelpSpec(
                name="potencia_p1",
                kind="option",
                flags=("--potencia-p1",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="4.6",
                profile_field="potencia_p1_kw",
                description="Potencia contratada P1 por defecto (kW, > 0 y <= 15).",
            ),
            ParamHelpSpec(
                name="potencia_p2",
                kind="option",
                flags=("--potencia-p2",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default="4.6",
                profile_field="potencia_p2_kw",
                description="Potencia contratada P2 por defecto (kW, > 0 y <= 15).",
            ),
            ParamHelpSpec(
                name="bateria_kwh",
                kind="option",
                flags=("--bateria-kwh",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="bateria_kwh",
                description="Capacidad útil de batería EV por defecto (kWh, > 0 y <= 250).",
            ),
            ParamHelpSpec(
                name="consumo_ev",
                kind="option",
                flags=("--consumo-ev",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="consumo_ev_kwh_100km",
                description="Consumo medio EV por defecto (kWh/100km, > 0 y <= 60).",
            ),
            ParamHelpSpec(
                name="potencia_dc",
                kind="option",
                flags=("--potencia-dc",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="potencia_max_dc_kw",
                description="Potencia máxima DC EV por defecto (kW, > 0 y <= 500).",
            ),
            ParamHelpSpec(
                name="margen_llegada",
                kind="option",
                flags=("--margen-llegada",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=15,
                profile_field="margen_llegada_pct",
                description="Margen mínimo de llegada EV por defecto (5-50 %).",
            ),
            ParamHelpSpec(
                name="deposito_litros",
                kind="option",
                flags=("--deposito-litros",),
                type="decimal | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="deposito_litros",
                description="Capacidad del depósito de combustión (L, > 0 y <= 250).",
            ),
            ParamHelpSpec(
                name="margen_reserva_pct",
                kind="option",
                flags=("--margen-reserva-pct",),
                type="integer | null",
                required=False,
                allowed_values=None,
                factory_default=15,
                profile_field="margen_reserva_pct",
                description="Margen de reserva en ruta por defecto (5-40 %).",
            ),
            ParamHelpSpec(
                name="sin_low_cost",
                kind="option",
                flags=("--sin-low-cost", "--incluir-low-cost"),
                type="boolean | null",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="excluir_low_cost",
                description="Excluir low-cost/hipermercados por defecto en peseta ruta.",
            ),
            ParamHelpSpec(
                name="solo_primeras_marcas",
                kind="option",
                flags=("--solo-primeras-marcas", "--todas-las-marcas"),
                type="boolean | null",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="solo_primeras_marcas",
                description="Permitir solo primeras marcas por defecto en peseta ruta.",
            ),
            ParamHelpSpec(
                name="marca",
                kind="option",
                flags=("--marca",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="marcas_preferidas",
                description="Marcas preferidas (repetible o comas).",
            ),
            ParamHelpSpec(
                name="excluir_marca",
                kind="option",
                flags=("--excluir-marca",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="marcas_excluidas",
                description="Marcas excluidas (repetible o comas).",
            ),
            ParamHelpSpec(
                name="descuento",
                kind="option",
                flags=("--descuento",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="descuentos_marca",
                description="Descuentos fidelización clave:valor (€/L o %, ej. waylet:0.10).",
            ),
            ParamHelpSpec(
                name="limpiar_descuentos",
                kind="option",
                flags=("--limpiar-descuentos",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Borra los descuentos de fidelización guardados en el perfil.",
            ),
            ParamHelpSpec(
                name="sin_peajes",
                kind="option",
                flags=("--sin-peajes",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="evitar_peajes",
                description="Evita autopistas de peaje por defecto en peseta ruta.",
            ),
            ParamHelpSpec(
                name="con_peajes",
                kind="option",
                flags=("--con-peajes",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field="evitar_peajes",
                description="Permite autopistas de peaje por defecto en peseta ruta.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite ProfileSnapshot validado en JSON estricto.",
            ),
        ),
    ),
    "informe": CommandHelpSpec(
        name="informe",
        panel="Perfil e Informes",
        summary=(
            "Genera el informe ejecutivo consolidado (Luz, Gas, Ruta, Telco, Seguros e Hipoteca)."
        ),
        description=(
            "Consolida en un informe Markdown determinista el ahorro anual desglosado "
            "(tarifa eléctrica, ajuste de potencia, gas, telco y seguros) junto con ahorro "
            "puntual en ruta y metadatos de fuentes y supuestos."
        ),
        legacy_aliases=("report",),
        autodetected_formats=(
            "Salida Markdown directa en stdout, archivo --salida o JSON --json.",
        ),
        profile_integration=(
            "Sin --demo consolida las últimas ejecuciones no-demo guardadas en SQLite "
            "`recent_analyses` (luz, gas, ruta, telco, seguros, hipoteca)."
        ),
        privacy_and_fallback=(
            "Verifica assert_no_pii antes de devolver o escribir en disco cualquier informe.",
        ),
        examples=(
            ("Generar informe consolidado real desde SQLite", "peseta informe"),
            ("Imprimir informe Markdown consolidado demo en stdout", "peseta informe --demo"),
            (
                "Guardar informe consolidado en disco o JSON",
                "peseta informe --json --salida ./ahorro.md",
            ),
        ),
        exit_codes=(
            (0, "Informe generado y verificado sin PII."),
            (1, "Error escribiendo el archivo o verificando privacidad."),
            (2, "No hay análisis recientes en SQLite y no se indicó --demo."),
        ),
        params=(
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Consolida las 6 verticales del perfil demo.",
            ),
            ParamHelpSpec(
                name="salida",
                kind="option",
                flags=("--salida", "--output", "-o"),
                type="path | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description="Ruta donde guardar el Markdown generado.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Devuelve ReportJsonOutput en JSON estricto.",
            ),
        ),
    ),
    "mcp": CommandHelpSpec(
        name="mcp",
        panel="Integraciones y Agentes",
        summary="Servidor MCP stdio y configurador seguro de clientes (Claude, Cursor, etc.).",
        description=(
            "Expone las 10 tools MCP de peseta por transporte stdio limpio (sin logs ni prints "
            "contaminando stdout) e instala la configuración JSON mediante merge seguro con .bak."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Subcomandos: `serve` (JSON-RPC stdio) y `config --target <cliente>`.",
        ),
        profile_integration=(
            "Incluye get_user_profile, save_user_profile y reset_user_profile; con política "
            "'ask', luz/gas/ruta preguntan si usar el perfil guardado, siempre o datos nuevos."
        ),
        privacy_and_fallback=(
            "Cada respuesta MCP envuelve McpToolResponse validado con assert_no_pii.",
        ),
        examples=(
            ("Arrancar servidor MCP sobre stdin/stdout", "peseta mcp serve"),
            (
                "Previsualizar configuración MCP para Claude Desktop",
                "peseta mcp config --target claude --dry-run",
            ),
            (
                "Previsualizar configuración MCP para OpenCode",
                "peseta mcp config --target opencode --dry-run",
            ),
        ),
        exit_codes=(
            (0, "Servidor detenido limpiamente o configuración aplicada."),
            (1, "Error leyendo/escribiendo archivo JSON de destino."),
            (2, "Target MCP no soportado."),
        ),
        params=(
            ParamHelpSpec(
                name="target",
                kind="option",
                flags=("--target",),
                type="string",
                required=False,
                allowed_values=("claude", "cursor", "vscode", "opencode"),
                factory_default="cursor",
                profile_field=None,
                description="Cliente MCP destino para el subcomando `config`.",
            ),
            ParamHelpSpec(
                name="dry_run",
                kind="option",
                flags=("--dry-run",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Muestra el diff sin modificar disco en `config`.",
            ),
        ),
    ),
    "describe": CommandHelpSpec(
        name="describe",
        panel="Integraciones y Agentes",
        summary="Introspección estructurada de comandos, defaults y JSON Schemas embebidos.",
        description=(
            "Expone en baja densidad de tokens el índice global (`peseta describe --json`) "
            "o la especificación exhaustiva de un comando concreto (`peseta describe COMANDO "
            "--json`), incluyendo el JSON Schema completo de salida y errores."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Sin argumento: índice ligero. Con COMANDO (o alias legacy): detalle + JSON Schema.",
        ),
        profile_integration=(
            "Informa en tiempo real qué defaults proceden de `perfil` frente a `fabrica`."
        ),
        privacy_and_fallback=(
            "100% offline y solo lectura (nunca crea peseta.db en disco si no existe).",
        ),
        examples=(
            ("Obtener índice compacto para agentes de IA", "peseta describe --json"),
            (
                "Inspeccionar parámetros, defaults de perfil y esquema de ruta",
                "peseta describe ruta --json",
            ),
            ("Inspeccionar esquema completo de luz en modo legible", "peseta describe luz"),
        ),
        exit_codes=(
            (0, "Índice o especificación emitida correctamente."),
            (2, "Comando desconocido solicitado."),
        ),
        params=(
            ParamHelpSpec(
                name="comando",
                kind="argument",
                flags=("COMANDO",),
                type="string | null",
                required=False,
                allowed_values=VALID_COMMAND_NAMES,
                factory_default=None,
                profile_field=None,
                description="Nombre del comando a inspeccionar (omitir para índice compacto).",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite JSON estructurado para máquinas.",
            ),
        ),
    ),
    "ayuda": CommandHelpSpec(
        name="ayuda",
        panel="Integraciones y Agentes",
        summary="Muestra la ayuda general o la guía detallada de un comando concreto.",
        description=(
            "Punto de entrada de documentación progresiva: sin argumentos muestra la ayuda "
            "raíz; con COMANDO muestra flags, formatos autodetectados, integración con perfil "
            "y 3 ejemplos copiables."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Acepta nombres españoles (`luz`, `gas`, `ruta`, `seguros`, ...) o alias legacy.",
        ),
        profile_integration="Documenta cómo aplica `peseta perfil` sobre cada comando.",
        privacy_and_fallback=("Salida de ayuda determinista y 100% offline.",),
        examples=(
            ("Mostrar guía rápida de raíz", "peseta ayuda"),
            ("Ver ejemplos y autodetección de rutas en español", "peseta ayuda ruta"),
            ("Ver formatos aceptados por el auditor de luz", "peseta ayuda luz"),
        ),
        exit_codes=(
            (0, "Ayuda mostrada correctamente."),
            (2, "Comando inexistente (lista los comandos válidos en stderr)."),
        ),
        params=(
            ParamHelpSpec(
                name="comando",
                kind="argument",
                flags=("COMANDO",),
                type="string | null",
                required=False,
                allowed_values=VALID_COMMAND_NAMES,
                factory_default=None,
                profile_field=None,
                description="Comando sobre el que consultar ayuda extendida.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Si falla por comando desconocido, emite error JSON en stderr.",
            ),
        ),
    ),
    "ruta cerca": CommandHelpSpec(
        name="ruta cerca",
        panel="Comandos principales",
        summary=(
            "Busca las gasolineras más baratas cerca considerando desvío y descuentos "
            "(ciudad, coords o pin de Google Maps)."
        ),
        description=(
            "Ordena gasolineras en un radio (--radio-km) por coste neto real (precio efectivo "
            "tras descuentos + combustible del desvío ida/vuelta 2x o solo ida 1x). Acepta "
            "ciudad, 'lat,lon' o enlaces cortos/largos de pin de Google Maps "
            "(maps.app.goo.gl, google.com/maps/...) sanitizando direcciones privadas en local."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Nombre de ciudad o municipio (ej. 'Valladolid').",
            "Coordenadas WGS84 'lat,lon' (ej. '41.65,-4.72').",
            "Enlace corto/largo de lugar o pin de Google Maps (maps.app.goo.gl, "
            "google.com/maps/place/... o /maps/search/...).",
        ),
        profile_integration=(
            "Usa `carburante`, `litros_repostaje`, `consumo_l_100km`, filtros de marca y "
            "`descuentos_marca` de `peseta perfil` salvo que se sobrescriban por flag."
        ),
        privacy_and_fallback=(
            "Expande enlaces cortos bajo allowlist HTTPS anti-SSRF (<=5 saltos), sanitiza "
            "direcciones privadas en local y nunca guarda la URL cruda de Maps ni PII.",
            "Consulta MITECO provincial (IPv4 preferente, 1 reintento transitorio y fallback "
            "a caché SQLite caducada). Si MITECO falla sin caché devuelve exit 1 con "
            "FUEL_OPTIMIZATION_FAILED y details.cause (http_status/timeout/connect_error).",
        ),
        examples=(
            ("Buscar gasolineras demo offline en JSON", "peseta ruta cerca --demo --json"),
            (
                "Buscar cerca de una ciudad aplicando descuento Waylet",
                'peseta ruta cerca "Valladolid" --carburante G95E5 --descuento waylet:0.10 --json',
            ),
            (
                "Buscar cerca de un pin corto de Google Maps",
                'peseta ruta cerca "https://maps.app.goo.gl/ejemploPin" --radio-km 10 --json',
            ),
        ),
        exit_codes=(
            (0, "Estaciones encontradas y rankeadas; NearbyFuelResult en stdout con --json."),
            (1, "MITECO no disponible sin caché (FUEL_OPTIMIZATION_FAILED + details.cause)."),
            (2, "URL de Maps inválida/bloqueada, ruta completa en vez de pin o parámetros <=0."),
        ),
        params=(
            ParamHelpSpec(
                name="ubicacion",
                kind="argument",
                flags=("UBICACION",),
                type="string | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field=None,
                description=(
                    "Ciudad, 'lat,lon' o enlace corto/largo de pin de Google Maps "
                    "(maps.app.goo.gl, google.com/maps/...). Direcciones privadas sanitizadas "
                    "en local."
                ),
            ),
            ParamHelpSpec(
                name="carburante",
                kind="option",
                flags=("--carburante", "--fuel"),
                type="string | null",
                required=False,
                allowed_values=("G95E5", "G98E5", "GOA", "GOA+", "GLP"),
                factory_default="G95E5",
                profile_field="carburante",
                description="Tipo de combustible del vehículo.",
            ),
            ParamHelpSpec(
                name="radio_km",
                kind="option",
                flags=("--radio-km",),
                type="decimal",
                required=False,
                allowed_values=None,
                factory_default="10",
                profile_field=None,
                description="Radio de búsqueda alrededor de la ubicación en km.",
            ),
            ParamHelpSpec(
                name="descuento",
                kind="option",
                flags=("--descuento",),
                type="list[string] | null",
                required=False,
                allowed_values=None,
                factory_default=None,
                profile_field="descuentos_marca",
                description="Descuento fidelización clave:valor (€/L o %, ej. waylet:0.10).",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite NearbyFuelResult en stdout y errores estructurados en stderr.",
            ),
        ),
    ),
    "hipoteca": CommandHelpSpec(
        name="hipoteca",
        panel="Comandos principales",
        summary="Analiza bonificaciones, amortización parcial y cambio hipotecario (BdE).",
        description=(
            "Optimiza hipotecas en España 100% en local y en Decimal exacto: "
            "`bonificaciones` evalúa todos los subconjuntos 2^k de productos vinculados; "
            "`amortizar` compara reducir cuota vs plazo con topes Ley 5/2019 (LCCI Art. 23) "
            "e IRPF del ahorro (19-28%); `cambiar` evalúa subrogación/novación con "
            "Euríbor 12M oficial del Banco de España (`ti_1_7.csv`)."
        ),
        legacy_aliases=("mortgage",),
        autodetected_formats=(
            "Subcomando `bonificaciones` con --producto 'nombre:coste_banco:coste_mercado:dto'.",
            "Subcomando `amortizar` con capital, TIN, plazo e importe a amortizar.",
            "Subcomando `cambiar` con Euríbor 12M en vivo de BdE o --euribor manual.",
        ),
        profile_integration=(
            "Totalmente independiente del perfil de suministros; guarda únicamente resumen "
            "numérico cero-PII en `recent_analyses` (vertical 'hipoteca')."
        ),
        privacy_and_fallback=(
            "Cero datos personales (sin nombres, IBAN, DNI ni direcciones).",
            "Consulta `bde.es` solo cuando se requiere Euríbor 12M en `cambiar` (caché SQLite "
            "24 h); cae a caché caducada o referencia verificada con `--offline`.",
        ),
        examples=(
            ("Analizar bonificaciones en demo", "peseta hipoteca bonificaciones --demo --json"),
            ("Simular amortización parcial", "peseta hipoteca amortizar --demo --json"),
            ("Evaluar cambio variable a fija", "peseta hipoteca cambiar --demo --json"),
        ),
        exit_codes=(
            (0, "Análisis hipotecario completado."),
            (1, "Error operativo o de privacidad."),
            (2, "Parámetros inválidos o incompletos."),
        ),
        params=(
            ParamHelpSpec(
                name="demo",
                kind="option",
                flags=("--demo",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Ejecuta el escenario de demostración 100% offline.",
            ),
            ParamHelpSpec(
                name="json",
                kind="option",
                flags=("--json",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Emite JSON estricto en stdout.",
            ),
            ParamHelpSpec(
                name="tui",
                kind="option",
                flags=("--tui",),
                type="boolean",
                required=False,
                allowed_values=None,
                factory_default=False,
                profile_field=None,
                description="Abre el resultado en la pestaña Hipoteca de Textual.",
            ),
        ),
    ),
    "gas calefaccion": CommandHelpSpec(
        name="gas calefaccion",
        panel="Comandos principales",
        summary=(
            "Compara coste anual y amortización entre gas natural (TUR/libre), "
            "aerotermia, radiadores eléctricos (o acumuladores valle P3) y gasóleo C."
        ),
        description=(
            "Estima el coste anual total (energía, término fijo e impuestos/IVA/IGIC) "
            "para cubrir la demanda térmica anual explícita o calculada según zona "
            "climática CTE (A-E) y aislamiento. Calcula ahorro anual y payback cuando "
            "se indica sistema actual e inversión."
        ),
        legacy_aliases=(),
        autodetected_formats=(
            "Demanda térmica explícita (--demanda-kwh-termicos).",
            "Estimación orientativa CTE España por superficie (--m2), zona (A-E) y aislamiento.",
        ),
        profile_integration="Hereda 'territorio' desde 'peseta perfil' si no pasas --cp.",
        privacy_and_fallback=(
            "100% local sin PII; reutiliza catálogos CNMC/VPS/SQLite o curado sin APIs nuevas.",
        ),
        examples=(
            ("Escenario demo 90 m² zona D", "peseta gas calefaccion --demo"),
            (
                "Vivienda real con payback",
                "peseta gas calefaccion --m2 90 --zona-climatica D "
                "--sistema-actual gasoleo --coste-cambio-eur 8500 --json",
            ),
        ),
        exit_codes=GLOBAL_EXIT_CODES,
        params=(),
    ),
    "seguros franquicia": CommandHelpSpec(
        name="seguros franquicia",
        panel="Comandos principales",
        summary=(
            "Calcula punto de equilibrio y escenarios 1/3/5 años entre todo riesgo "
            "sin franquicia, con franquicia y terceros ampliado."
        ),
        description=(
            "Compara de forma determinista (Decimal, 100% offline) tus presupuestos reales "
            "de seguro de coche sin inventar probabilidades de siniestro ni recargos "
            "bonus-malus. Avisa si la prima todo riesgo supera el 12% del valor venal."
        ),
        legacy_aliases=(),
        autodetected_formats=("Primas anuales en EUR e importe de franquicia por parte culpable.",),
        profile_integration="Independiente del perfil local; no requiere configuración previa.",
        privacy_and_fallback=("100% offline, cero red y cero datos personales.",),
        examples=(
            ("Escenario demo offline", "peseta seguros franquicia --demo"),
            (
                "Presupuestos reales con valor venal",
                "peseta seguros franquicia --prima-todo-riesgo 820 --prima-franquicia 490 "
                "--franquicia 300 --prima-terceros 260 --valor-venal 5500 --json",
            ),
        ),
        exit_codes=GLOBAL_EXIT_CODES,
        params=(),
    ),
}


def resolve_canonical_command(raw: str) -> str | None:
    """Resuelve nombre canónico en español o alias legacy hacia un comando válido."""
    key = " ".join(raw.strip().lower().split())
    if key in COMMAND_SPECS:
        return key
    return LEGACY_COMMAND_ALIASES.get(key)


def format_command_epilog(command_name: str) -> str | None:
    """Construye el bloque extendido `--help` de un comando para divulgación progresiva."""
    mapped = {
        "cerca": "ruta cerca",
        "calefaccion": "gas calefaccion",
        "franquicia": "seguros franquicia",
    }.get(command_name, command_name)
    spec = COMMAND_SPECS.get(mapped)
    if spec is None:
        return None

    lines: list[str] = ["\b", "Formatos autodetectados:"]
    lines.extend(f"  • {item}" for item in spec.autodetected_formats)
    lines.extend(["", "Integración con `peseta perfil`:", f"  • {spec.profile_integration}"])
    lines.extend(["", "Privacidad y fallback:"])
    lines.extend(f"  • {item}" for item in spec.privacy_and_fallback)
    lines.extend(["", "Ejemplos:"])
    for desc, cmd in spec.examples:
        lines.append(f"  # {desc}")
        lines.append(f"  {cmd}")
    lines.extend(["", "Códigos de salida:"])
    for code, meaning in spec.exit_codes:
        lines.append(f"  • {code}: {meaning}")
    return "\n".join(lines)
