"""Instalador seguro de configuración MCP con merge JSON, --dry-run y backup .bak."""

import difflib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

McpTarget = Literal["claude", "cursor", "vscode", "opencode"]


class McpConfigResult(BaseModel):
    """Resultado de configurar el servidor MCP de peseta en un cliente externo."""

    target: McpTarget
    config_path: Path
    backup_path: Path | None = None
    dry_run: bool
    changed: bool
    diff: str
    merged_json: str


def resolve_target_config_path(
    target: McpTarget,
    *,
    explicit_path: Path | None = None,
) -> Path:
    """Resuelve la ruta estándar de configuración JSON para el cliente MCP indicado."""
    if explicit_path is not None:
        return explicit_path

    home = Path.home()
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))

    if target == "claude":
        if sys.platform == "darwin":
            return (
                home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
            )
        return xdg_cfg / "Claude" / "claude_desktop_config.json"
    if target == "cursor":
        return home / ".cursor" / "mcp.json"
    if target == "vscode":
        return xdg_cfg / "Code" / "User" / "mcp.json"
    return xdg_cfg / "opencode" / "opencode.json"


def _merge_server_entry(data: dict[str, Any], target: McpTarget) -> dict[str, Any]:
    """Inserta o actualiza la entrada 'peseta' preservando el resto de servidores y claves."""
    merged: dict[str, Any] = dict(data)
    if target in ("claude", "cursor"):
        section = merged.get("mcpServers")
        if section is None:
            servers: dict[str, Any] = {}
        elif isinstance(section, dict):
            servers = dict(section)
        else:
            raise ValueError("La clave 'mcpServers' en la configuración previa no es un objeto.")
        servers["peseta"] = {"command": "uvx", "args": ["peseta", "mcp", "serve"]}
        merged["mcpServers"] = servers
        return merged

    if target == "vscode":
        section = merged.get("servers")
        if section is None:
            servers = {}
        elif isinstance(section, dict):
            servers = dict(section)
        else:
            raise ValueError("La clave 'servers' en la configuración previa no es un objeto.")
        servers["peseta"] = {
            "type": "stdio",
            "command": "uvx",
            "args": ["peseta", "mcp", "serve"],
        }
        merged["servers"] = servers
        return merged

    # opencode
    section = merged.get("mcp")
    if section is None:
        servers = {}
    elif isinstance(section, dict):
        servers = dict(section)
    else:
        raise ValueError("La clave 'mcp' en la configuración previa no es un objeto.")
    servers["peseta"] = {
        "type": "local",
        "command": ["uvx", "peseta", "mcp", "serve"],
        "enabled": True,
    }
    merged["mcp"] = servers
    return merged


def configure_mcp_client(
    target: McpTarget,
    *,
    dry_run: bool = False,
    config_path: Path | None = None,
) -> McpConfigResult:
    """Realiza merge JSON seguro de 'peseta' con soporte --dry-run y copia .bak."""
    target_path = resolve_target_config_path(target, explicit_path=config_path)

    original_text = ""
    original_data: dict[str, Any] = {}
    existed = target_path.exists()

    if existed:
        original_text = target_path.read_text(encoding="utf-8")
        if original_text.strip():
            loaded = json.loads(original_text)
            if not isinstance(loaded, dict):
                raise ValueError(
                    f"El fichero {target_path} no contiene un objeto JSON raíz válido."
                )
            original_data = loaded

    merged_data = _merge_server_entry(original_data, target)
    merged_json = json.dumps(merged_data, indent=2, ensure_ascii=False) + "\n"
    changed = original_text != merged_json

    diff_lines = difflib.unified_diff(
        original_text.splitlines(keepends=True),
        merged_json.splitlines(keepends=True),
        fromfile=f"{target_path} (antes)",
        tofile=f"{target_path} (después)",
    )
    diff_text = "".join(diff_lines)

    backup_path: Path | None = None
    if not dry_run:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if existed:
            backup_path = target_path.with_name(f"{target_path.name}.bak")
            shutil.copy2(target_path, backup_path)
        target_path.write_text(merged_json, encoding="utf-8")

    return McpConfigResult(
        target=target,
        config_path=target_path,
        backup_path=backup_path,
        dry_run=dry_run,
        changed=changed,
        diff=diff_text,
        merged_json=merged_json,
    )
