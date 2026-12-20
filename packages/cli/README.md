# `peseta`

Auditor y optimizador **local-first** de gastos fijos, suministros y rutas en España:

- **Luz (`peseta luz`):** QR CNMC, curvas Datadis, fiscalidad exacta 2.0TD (Península, Baleares, Canarias, Ceuta/Melilla), bono social y potencia óptima.
- **Gas (`peseta gas`):** QR oficial CNMC de gas, conversión `m³ → kWh`, TUR BOE y comparativa multiempresa (`RL.1`/`RL.2`/`RL.3`).
- **Ruta (`peseta ruta`):** optimización de repostaje con desvío real (enlaces Google/Apple Maps con protección anti-SSRF).
- **Telco (`peseta telco`):** optimizador combinatorio exacto de fibra, fijo y hasta 10 líneas móviles.
- **Seguros (`peseta seguros`):** auditoría de pólizas, comparativa interanual y carta de baja art. 22 LCS.
- **Agentes y MCP (`peseta mcp serve`, `peseta describe --json`):** salida JSON versionada y servidor MCP `stdio`.

```bash
uvx peseta --demo
```

- **Repositorio:** https://github.com/FabioBuron/peseta-cli
- **Documentación y capturas:** https://github.com/FabioBuron/peseta-cli#readme
- **Licencia:** MIT
