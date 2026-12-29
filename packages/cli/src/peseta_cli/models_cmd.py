"""Renderizadores y adaptadores CLI lazy para `peseta models`."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


def _format_mb(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 B"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1_048_576:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / 1_048_576:.1f} MB"


def _use_progress_bar(*, json_output: bool) -> bool:
    if json_output:
        return False
    if os.environ.get("NO_COLOR", "").strip():
        return False
    return bool(sys.stderr.isatty() or sys.stdout.isatty())


def render_models_status_human(payload: dict[str, Any]) -> None:
    """Imprime tabla compacta (<=80 cols, sin '…') con estado de modelos y runtimes."""
    from peseta_cli.cli import make_console

    console = make_console()
    console.print(f"[bold]Directorio de modelos:[/bold] {payload['models_dir']}")
    console.print("")
    for entry in payload["models"]:
        state = str(entry["state"])
        color = {"installed": "green", "partial": "yellow", "missing": "dim"}.get(state, "white")
        all_tag = "all" if entry["include_in_all"] else "opcional"
        size_txt = _format_mb(int(entry["disk_bytes"]))
        console.print(
            f"[bold]{entry['key']}[/bold] [{color}]{state}[/{color}] ({size_txt}, {all_tag})"
        )
        console.print(f"  Repo: {entry['repo_id']}")
        if entry["key"] == "pii-ner":
            rt = entry["python_runtime"]
            rt_label = "listo" if rt["ready"] else "falta peseta[ai]"
            console.print(
                f"  Runtime NER: {rt_label} "
                f"(onnxruntime={rt['onnxruntime_installed']}, "
                f"tokenizers={rt['tokenizers_installed']})"
            )

    slm = payload.get("slm_runtime")
    if isinstance(slm, dict):
        console.print("")
        console.print("[bold]Runtime SLM local (loopback):[/bold]")
        if slm.get("error"):
            console.print(f"  [yellow]{slm['error']}[/yellow]")
        else:
            console.print(
                f"  Ollama: {'activo' if slm['ollama_reachable'] else 'inactivo'} | "
                f"llama-server: {'activo' if slm['llama_server_reachable'] else 'inactivo'}"
            )
            loaded = slm.get("models_loaded") or []
            if loaded:
                console.print(f"  Modelos cargados: {', '.join(str(m) for m in loaded)}")


def render_models_download_human(payload: dict[str, Any]) -> None:
    """Imprime resumen de descarga y comandos listos para usar sin truncamiento."""
    from peseta_cli.cli import make_console

    console = make_console()
    mode = "Previsualizacion (--dry-run)" if payload.get("dry_run") else "Descarga completada"
    console.print(f"[bold green]{mode}[/bold green] · {payload['models_dir']}")
    for item in payload["files"]:
        console.print(
            f"  - {item['model']}/{item['filename']}: {item['status']} "
            f"({_format_mb(int(item['bytes']))})"
        )
    if payload.get("dry_run"):
        return

    models_dir = Path(payload["models_dir"])
    chosen = set(payload.get("models") or ())
    console.print("")
    console.print("[bold]Siguientes pasos:[/bold]")
    if "pii-ner" in chosen:
        console.print("  peseta redactar factura.txt --tipo luz --json --no-input")
    if "extract" in chosen:
        ext_dir = models_dir / "peseta-extract"
        console.print(f"  ollama create peseta-extract -f {ext_dir / 'Modelfile'}")
        console.print(
            f"  llama-server -m {ext_dir / 'peseta-extract-0.5b-v2-q4_k_m.gguf'} --port 8080"
        )
    if "extract-1.5b" in chosen:
        ext_dir = models_dir / "peseta-extract"
        console.print(f"  ollama create peseta-extract-1.5b -f {ext_dir / 'Modelfile.1.5b'}")
        console.print(
            f"  llama-server -m {ext_dir / 'peseta-extract-1.5b-v2-q8_0.gguf'} --port 8080"
        )


def render_models_verify_human(payload: dict[str, Any]) -> None:
    """Imprime resultado de verificación SHA-256 por fichero."""
    from peseta_cli.cli import make_console

    console = make_console()
    header = "Verificacion SHA-256 OK" if payload.get("ok") else "Verificacion SHA-256 FALLIDA"
    color = "green" if payload.get("ok") else "red"
    console.print(f"[bold {color}]{header}[/bold {color}] · {payload['models_dir']}")
    for item in payload["files"]:
        console.print(f"  - {item['model']}/{item['filename']}: {item['status']}")


def render_models_remove_human(payload: dict[str, Any]) -> None:
    """Imprime resumen de eliminación de ficheros conocidos del registro."""
    from peseta_cli.cli import make_console

    console = make_console()
    removed = payload.get("removed") or []
    console.print(
        f"[bold]Modelos eliminados:[/bold] {len(removed)} archivo(s) borrado(s) "
        f"en {payload['models_dir']}"
    )
    for path_str in removed:
        console.print(f"  - {path_str}")


def run_models_download(
    target: str,
    *,
    explicit_dir: Path | None,
    force: bool,
    dry_run: bool,
    json_output: bool,
) -> dict[str, Any]:
    """Ejecuta descarga con barra Rich opcional (silenciada en --json o NO_COLOR=1)."""
    from peseta_cli.ai.model_registry import download_models, resolve_models_root_dir

    root_dir = resolve_models_root_dir(explicit_dir)
    if dry_run or not _use_progress_bar(json_output=json_output):
        return download_models(target, root_dir=root_dir, force=force, dry_run=dry_run)

    from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn

    task_ids: dict[str, Any] = {}
    with Progress(
        TextColumn("{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        transient=True,
    ) as progress:

        def _on_progress(model: str, filename: str, done: int, total: int | None) -> None:
            key = f"{model}/{filename}"
            if key not in task_ids:
                task_ids[key] = progress.add_task(key, total=total)
            progress.update(task_ids[key], completed=done, total=total)

        return download_models(
            target,
            root_dir=root_dir,
            force=force,
            dry_run=False,
            progress_callback=_on_progress,
        )
