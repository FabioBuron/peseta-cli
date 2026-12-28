"""Gestión ligera (solo stdlib) de la Agent Skill oficial `SKILL.md` de peseta."""

from __future__ import annotations

import importlib.resources
import os
from pathlib import Path
from typing import Any

SKILL_NAME = "peseta"
SKILL_FILES: tuple[str, ...] = ("SKILL.md", "references/cheatsheet.md")
NAMED_TARGETS: tuple[str, ...] = ("agents", "claude", "codex", "opencode", "gemini")


def get_skill_dir() -> Path:
    """Resuelve el directorio de la skill empaquetada dentro de `peseta_cli`."""
    try:
        res = importlib.resources.files("peseta_cli").joinpath("skills", SKILL_NAME)
        candidate = Path(str(res))
        if (candidate / "SKILL.md").is_file():
            return candidate
    except (ModuleNotFoundError, TypeError, OSError):
        pass
    return Path(__file__).resolve().parent / "skills" / SKILL_NAME


def _read_skill_text(rel_path: str) -> str:
    skill_dir = get_skill_dir()
    target = skill_dir / rel_path
    if not target.is_file():
        raise FileNotFoundError(f"Archivo de skill no encontrado: {rel_path}")
    return target.read_text(encoding="utf-8")


def load_skill_bundle() -> dict[str, Any]:
    """Carga metadatos y contenido de la skill oficial sin dependencias pesadas."""
    skill_dir = get_skill_dir()
    skill_md = _read_skill_text("SKILL.md")
    cheatsheet_md = _read_skill_text("references/cheatsheet.md")
    return {
        "name": SKILL_NAME,
        "skill_dir": str(skill_dir),
        "files": list(SKILL_FILES),
        "line_count": len(skill_md.splitlines()),
        "est_tokens": (len(skill_md) + 3) // 4,
        "cheatsheet_line_count": len(cheatsheet_md.splitlines()),
        "skill_md": skill_md,
        "cheatsheet_md": cheatsheet_md,
    }


def _check_no_traversal(raw_target: str) -> None:
    if not raw_target or not raw_target.strip():
        raise ValueError("El destino (--target) no puede estar vacío.")
    if "\x00" in raw_target:
        raise ValueError("El destino (--target) contiene un byte nulo no permitido.")
    parts = Path(raw_target).parts
    if ".." in parts:
        raise ValueError("El destino (--target) no permite segmentos '..' (path traversal).")


def _reject_symlinks(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"No se permite instalar sobre un enlace simbólico: {path}")


def resolve_skill_install_dir(target: str = "agents") -> Path:
    """Resuelve el destino final `<base>/peseta` validando contra path traversal y symlinks."""
    cleaned = target.strip()
    _check_no_traversal(cleaned)
    lower = cleaned.lower()
    home = Path.home()
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))

    if lower == "agents":
        dest = home / ".agents" / "skills" / SKILL_NAME
    elif lower == "claude":
        dest = home / ".claude" / "skills" / SKILL_NAME
    elif lower == "codex":
        dest = home / ".codex" / "skills" / SKILL_NAME
    elif lower == "opencode":
        dest = xdg_cfg / "opencode" / "skills" / SKILL_NAME
    elif lower == "gemini":
        dest = home / ".gemini" / "skills" / SKILL_NAME
    else:
        raw_path = Path(cleaned).expanduser()
        _reject_symlinks(raw_path)
        base = raw_path.resolve(strict=False)
        dest = base if base.name == SKILL_NAME else (base / SKILL_NAME)

    _reject_symlinks(dest)
    return dest


def install_skill(
    target: str = "agents",
    *,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Instala `SKILL.md` y `references/cheatsheet.md` respetando archivos existentes."""
    dest_dir = resolve_skill_install_dir(target)
    source_dir = get_skill_dir()

    planned_files: list[str] = []
    conflicts: list[str] = []
    file_payloads: list[tuple[Path, str]] = []

    for rel in SKILL_FILES:
        src = source_dir / rel
        if not src.is_file():
            raise FileNotFoundError(f"Falta archivo empaquetado de skill: {src}")
        dst = dest_dir / rel
        _reject_symlinks(dst.parent)
        _reject_symlinks(dst)
        if dst.exists():
            conflicts.append(str(dst))
        planned_files.append(str(dst))
        file_payloads.append((dst, src.read_text(encoding="utf-8")))

    if conflicts and not force and not dry_run:
        joined = ", ".join(conflicts)
        raise FileExistsError(f"La skill ya existe en: {joined}. Usa --force para sobrescribir.")

    written: list[str] = []
    if not dry_run:
        for dst, content in file_payloads:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
            written.append(str(dst))

    return {
        "name": SKILL_NAME,
        "target": target,
        "install_dir": str(dest_dir),
        "dry_run": dry_run,
        "force": force,
        "conflicts": conflicts,
        "files": planned_files,
        "written": written,
    }
