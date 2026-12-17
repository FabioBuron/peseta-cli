# Seguridad y Privacidad (`SECURITY.md`)

## 1. Modelo de amenazas y fronteras de confianza

`peseta` sigue una arquitectura **local-first**: los datos privados del usuario (CUPS, consumos horarios, facturas, pólizas PDF y auditorías) permanecen en el SQLite local (`~/.local/share/peseta/peseta.db`) y **nunca** se sincronizan con el VPS de `peseta-server`.

| Frontera | Qué viaja por ella | Riesgo mitigado |
| :--- | :--- | :--- |
| **Cliente ↔ VPS (`PESETA_API_URL`)** | Solo consultas de datos públicos (PVPC por `geo_id`, ofertas CNMC, geocoding de ruta, gasolineras MITECO) | Ningún CUPS, DNI, IBAN ni consumo privado sale hacia el servidor |
| **Cliente ↔ LLM externo (BYOK `peseta[ai]`)** | Texto de páginas PDF estrictamente redactado | Fuga de identificadores fiscales, bancarios, matrículas, nombres o direcciones |
| **Cliente ↔ Agentes MCP (`stdio`)** | Resultados agregados bajo `McpToolResponse` con `cups_masked` | Exposición accidental de PII hacia clientes/prompts de terceros |
| **Evals ↔ Langfuse** | Métricas de evaluación (`latency_ms`, tokens, coste y 4 *scores*) | Envío de datos personales en metadatos o trazas |

---

## 2. Pipeline PII *fail-closed* de 2 capas

Antes de enviar cualquier texto procedente de un PDF a un proveedor LLM externo (`openai`, `anthropic`, `gemini`), `peseta_cli.ai.privacy` ejecuta dos capas secuenciales obligatorias:

1. **Capa 1 determinista (`peseta_core.privacy.redact_pii`, siempre activa sin ML):**
   - **DNI / NIE:** regex + dígito/letra de control módulo 23.
   - **CIF:** regex + validación de dígito/letra de control.
   - **IBAN español:** regex + validación ISO 7064 módulo 97.
   - **CUPS eléctrico:** regex + letras de control módulo 529.
   - **Matrículas españolas** (modernas y provinciales), **teléfonos** y **correos electrónicos**.
   - Sustitución por *placeholders* deterministas (`[DNI_NIE_1]`, `[IBAN_1]`, `[CUPS_1]`, etc.).
2. **Capa 2 NER local (`PresidioSpacyNerRedactor` en `peseta[ai]`):**
   - Ofusca nombres propios (`[PERSONA_N]`) y direcciones postales libres (`[DIRECCION_N]`) en español.
   - **Bloqueo *fail-closed* (`NerUnavailableError`):** si falta el modelo spaCy español al invocar un LLM externo, la petición se aborta antes de tocar la red. Con Ollama en *loopback* local (`localhost`/`127.0.0.1`/`::1`) se permite ejecución controlada con aviso explícito manteniendo activa la Capa 1.

---

## 3. Política cero-PII en salidas y persistencia

La puerta determinista `assert_no_pii` se ejecuta de forma obligatoria antes de:
- Guardar CUPS o auditorías en SQLite (`user_supplies` solo almacena `cups_hash` SHA-256 y `cups_masked`; `policy_audits` valida `assert_no_pii` en `insurer` y `audit_json`).
- Serializar cualquier respuesta `--json` o informe Markdown (`peseta_core.reporting.render_markdown_report`).
- Responder cualquier *tool* del servidor MCP (`McpToolResponse.to_safe_json()` / `to_safe_dict()`).
- Enviar cualquier traza o metadato a Langfuse (`LangfuseEvalTracer` y `NoOpEvalTracer`).

Si la puerta detecta cualquier entidad válida sin redactar, lanza `PiiLeakError` **sin incluir el valor secreto en el mensaje de error**.

---

## 4. Reporte de vulnerabilidades

Si detectas una fuga de PII, fallo de validación o vulnerabilidad de seguridad:
1. **No** abras un *issue* público con documentos reales ni PII en claro.
2. Reproduce el problema usando datos sintéticos y repórtalo de forma privada a través de **GitHub Security Advisories** (*Report a vulnerability* en la pestaña **Security** del repositorio).
3. Incluye versión (`peseta --version`), comando ejecutado y el tipo de entidad afectada sin adjuntar datos personales reales.
