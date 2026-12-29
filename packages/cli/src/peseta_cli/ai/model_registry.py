"""Registro declarativo seguro de modelos locales opcionales (Hugging Face + SHA-256).

Top-level 100% stdlib para mantener intacto el cold-start de `peseta`.
`httpx` se importa de forma estrictamente perezosa dentro de las funciones de red.
"""

from __future__ import annotations

import hashlib
import importlib.util
import ipaddress
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

DEFAULT_MODELS_SUBDIR = Path("peseta") / "models"
HF_BASE_URL = "https://huggingface.co"
_ALLOWED_EXACT_HOSTS = frozenset({"huggingface.co", "hf.co"})
_ALLOWED_HOST_SUFFIXES = (".hf.co", ".huggingface.co")
_MAX_REDIRECT_HOPS = 5
_STREAM_CHUNK_BYTES = 65_536
_USER_AGENT = "peseta-cli/models (+https://github.com/FabioBuron/peseta-cli)"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ModelRegistryError(RuntimeError):
    """Error base estructurado para operaciones del registro de modelos."""

    code: str = "MODEL_REGISTRY_ERROR"


class ModelDownloadBlockedError(ModelRegistryError):
    """Descarga bloqueada por política anti-SSRF, esquema inválido o exceso de tamaño."""

    code: str = "MODEL_DOWNLOAD_BLOCKED"


class ModelChecksumMismatchError(ModelRegistryError):
    """El SHA-256 del archivo descargado no coincide con el digest fijado."""

    code: str = "MODEL_CHECKSUM_MISMATCH"


class ModelDownloadFailedError(ModelRegistryError):
    """Error operativo o de red durante la descarga desde Hugging Face."""

    code: str = "MODEL_DOWNLOAD_FAILED"


class ModelPathError(ValueError):
    """Ruta de almacenamiento de modelos inválida o insegura."""

    code: str = "INVALID_MODELS_DIR"


@dataclass(frozen=True)
class ModelFileSpec:
    """Especificación inmutable de un fichero oficial fijado por SHA-256."""

    filename: str
    repo_id: str
    sha256: str
    max_bytes: int
    approx_bytes: int

    @property
    def url(self) -> str:
        return f"{HF_BASE_URL}/{self.repo_id}/resolve/main/{self.filename}"


@dataclass(frozen=True)
class ModelSpec:
    """Especificación inmutable de un modelo local opcional."""

    key: str
    aliases: tuple[str, ...]
    repo_id: str
    subdir: str
    include_in_all: bool
    description: str
    files: tuple[ModelFileSpec, ...]


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "pii-ner": ModelSpec(
        key="pii-ner",
        aliases=(),
        repo_id="FABIOLO222/peseta-pii-ner",
        subdir="peseta-pii-ner",
        include_in_all=True,
        description="Escudo NER neuronal INT8 ONNX para Capa 2 PII en español.",
        files=(
            ModelFileSpec(
                filename="model_int8.onnx",
                repo_id="FABIOLO222/peseta-pii-ner",
                sha256="dfc80e6bc41c14d86cd1b8a3ad5d3126d6ef4a65423c6eb70bdfd4e5b2053d2d",
                max_bytes=140_000_000,
                approx_bytes=110_090_000,
            ),
            ModelFileSpec(
                filename="tokenizer.json",
                repo_id="FABIOLO222/peseta-pii-ner",
                sha256="02beb5537c0072c4cdf03b41961e7ccc890d2f01c1af269725126a0077ef511e",
                max_bytes=10_000_000,
                approx_bytes=730_000,
            ),
            ModelFileSpec(
                filename="peseta_ner_config.json",
                repo_id="FABIOLO222/peseta-pii-ner",
                sha256="20f96a1e95672fe72705f4afcaab34c7cc621b0b6d1987988b865a7feb12ad28",
                max_bytes=1_000_000,
                approx_bytes=1_900,
            ),
            ModelFileSpec(
                filename="metrics.json",
                repo_id="FABIOLO222/peseta-pii-ner",
                sha256="6548bf3c3e5dc16736543b1987a3c0fa3540d16357b2d201b16b8894f03dc2df",
                max_bytes=1_000_000,
                approx_bytes=7_000,
            ),
        ),
    ),
    "extract": ModelSpec(
        key="extract",
        aliases=("extract-0.5b",),
        repo_id="FABIOLO222/peseta-extract",
        subdir="peseta-extract",
        include_in_all=True,
        description="Extractor local de facturas GGUF 0.5B v2 Q4_K_M (recomendado).",
        files=(
            ModelFileSpec(
                filename="peseta-extract-0.5b-v2-q4_k_m.gguf",
                repo_id="FABIOLO222/peseta-extract",
                sha256="737431a90c4bdca0223c8841abf2ab38cac6d43e40c8ad407357ff4263e3bc9c",
                max_bytes=460_000_000,
                approx_bytes=397_813_312,
            ),
            ModelFileSpec(
                filename="Modelfile",
                repo_id="FABIOLO222/peseta-extract",
                sha256="e91e050a90b19e33fc750a7549dc3085fe76e1ce068ba5deeba0d48ef61c413a",
                max_bytes=1_000_000,
                approx_bytes=678,
            ),
        ),
    ),
    "extract-1.5b": ModelSpec(
        key="extract-1.5b",
        aliases=(),
        repo_id="FABIOLO222/peseta-extract",
        subdir="peseta-extract",
        include_in_all=False,
        description="Extractor local opcional GGUF 1.5B v2 Q8_0 (1,57 GB; no en 'all').",
        files=(
            ModelFileSpec(
                filename="peseta-extract-1.5b-v2-q8_0.gguf",
                repo_id="FABIOLO222/peseta-extract",
                sha256="642202dc0bf24fbddae60480f628891654f224f10db00a55f58b0375a247a516",
                max_bytes=1_800_000_000,
                approx_bytes=1_646_579_360,
            ),
            ModelFileSpec(
                filename="Modelfile.1.5b",
                repo_id="FABIOLO222/peseta-extract",
                sha256="f942988d3f04b97f33202c176733522a9c042eb1699cf5a441903f89a6f35454",
                max_bytes=1_000_000,
                approx_bytes=676,
            ),
        ),
    ),
}

MODEL_TARGET_ORDER: tuple[str, ...] = ("pii-ner", "extract", "extract-1.5b")
_MODEL_ALIAS_MAP: dict[str, str] = {
    alias: key for key, spec in MODEL_REGISTRY.items() for alias in (key, *spec.aliases)
}
VALID_MODEL_TARGETS: tuple[str, ...] = ("pii-ner", "extract", "extract-0.5b", "extract-1.5b", "all")


def resolve_model_specs(target: str) -> list[ModelSpec]:
    """Resuelve un selector (`pii-ner`, `extract`, `extract-0.5b`, `extract-1.5b`, `all`)."""
    norm = target.strip().lower()
    if norm == "all":
        return [MODEL_REGISTRY[k] for k in MODEL_TARGET_ORDER if MODEL_REGISTRY[k].include_in_all]
    canonical = _MODEL_ALIAS_MAP.get(norm)
    if canonical is None:
        valid = ", ".join(VALID_MODEL_TARGETS)
        raise ValueError(f"Modelo desconocido {target!r}. Valores válidos: {valid}.")
    return [MODEL_REGISTRY[canonical]]


def _validate_raw_path_string(raw: str, *, label: str) -> None:
    if not raw or not raw.strip():
        raise ModelPathError(f"{label} vacío.")
    if "\x00" in raw:
        raise ModelPathError(f"{label} contiene bytes nulos no permitidos.")
    # Inspecciona ambos separadores para evitar evasiones cross-platform
    parts = raw.replace("\\", "/").split("/")
    if ".." in parts:
        raise ModelPathError(f"{label} no puede contener segmentos '..' (anti path-traversal).")


def resolve_models_root_dir(explicit_dir: Path | str | None = None) -> Path:
    """Resuelve el directorio raíz: --dir -> PESETA_MODELS_DIR -> XDG_DATA_HOME/peseta/models."""
    raw_choice: str | None = None
    label = "PESETA_MODELS_DIR"
    if explicit_dir is not None:
        raw_choice = str(explicit_dir)
        label = "--dir"
    else:
        env_models = os.environ.get("PESETA_MODELS_DIR", "").strip()
        if env_models:
            raw_choice = env_models
        else:
            xdg = os.environ.get("XDG_DATA_HOME", "").strip()
            if xdg:
                _validate_raw_path_string(xdg, label="XDG_DATA_HOME")
                base = Path(xdg).expanduser()
            else:
                base = Path.home() / ".local" / "share"
            candidate = base / DEFAULT_MODELS_SUBDIR
            if candidate.is_symlink():
                raise ModelPathError(f"El directorio de modelos no puede ser symlink: {candidate}")
            return candidate

    _validate_raw_path_string(raw_choice, label=label)
    candidate = Path(raw_choice).expanduser()
    if candidate.is_symlink():
        raise ModelPathError(f"{label} no puede ser un enlace simbólico: {candidate}")
    # Evita que algún componente existente entre CWD/raíz del argumento sea symlink
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    for ancestor in (candidate, *candidate.parents):
        if ancestor == ancestor.parent:
            break
        if ancestor.exists() and ancestor.is_symlink():
            raise ModelPathError(f"{label} atraviesa un enlace simbólico no permitido: {ancestor}")
    return candidate


def safe_model_file_path(root_dir: Path, spec: ModelSpec, file_spec: ModelFileSpec) -> Path:
    """Construye la ruta segura a un fichero del registro impidiendo traversal y symlinks."""
    for seg_label, seg in (("subdir", spec.subdir), ("filename", file_spec.filename)):
        _validate_raw_path_string(seg, label=seg_label)
        if "/" in seg or "\\" in seg or seg in {".", ".."}:
            raise ModelPathError(f"Segmento inválido en {seg_label}: {seg!r}")

    if root_dir.exists() and root_dir.is_symlink():
        raise ModelPathError(f"Directorio de modelos es un symlink no permitido: {root_dir}")
    subdir_path = root_dir / spec.subdir
    if subdir_path.exists() and subdir_path.is_symlink():
        raise ModelPathError(f"Subdirectorio de modelo es un symlink no permitido: {subdir_path}")
    dest_path = subdir_path / file_spec.filename
    if dest_path.exists() and dest_path.is_symlink():
        raise ModelPathError(f"Fichero destino es un symlink no permitido: {dest_path}")

    root_resolved = root_dir.resolve()
    dest_resolved = dest_path.resolve()
    try:
        dest_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ModelPathError(f"Ruta destino escapa del directorio de modelos: {dest_path}") from exc
    return dest_path


def validate_hf_download_url(url: str) -> str:
    """Allowlist SSRF cerrada: HTTPS únicamente hacia huggingface.co / hf.co y sus CDNs."""
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 33 for ch in cleaned):
        raise ModelDownloadBlockedError("URL de descarga inválida o con caracteres de control.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ModelDownloadBlockedError(
            f"Esquema bloqueado ({parsed.scheme!r}); solo se permite HTTPS desde Hugging Face."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ModelDownloadBlockedError("No se permiten credenciales incrustadas en la URL.")
    if parsed.port is not None and parsed.port != 443:
        raise ModelDownloadBlockedError(
            f"Puerto no permitido ({parsed.port}); solo se permite el puerto HTTPS 443."
        )
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ModelDownloadBlockedError("URL sin host válido.")
    # Bloquea literales IP (IPv4/IPv6) y cualquier host fuera de la allowlist cerrada
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ModelDownloadBlockedError(f"Se bloquean direcciones IP literales en descarga: {host}")
    if host not in _ALLOWED_EXACT_HOSTS and not host.endswith(_ALLOWED_HOST_SUFFIXES):
        raise ModelDownloadBlockedError(
            f"Host no autorizado para descarga de modelos: {host!r} "
            "(permitidos: huggingface.co, hf.co, *.hf.co, *.huggingface.co)."
        )
    return cleaned


def compute_sha256(path: Path) -> str:
    """Calcula el SHA-256 en streaming de un fichero en disco."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _unlink_quietly(path: Path) -> None:
    try:
        if path.exists() or path.is_symlink():
            path.unlink()
    except OSError:
        pass


def _download_stream_to_part(
    client: Any,
    initial_url: str,
    file_spec: ModelFileSpec,
    part_path: Path,
    *,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> tuple[int, str]:
    current_url = validate_hf_download_url(initial_url)
    for hop in range(_MAX_REDIRECT_HOPS + 1):
        with client.stream(
            "GET",
            current_url,
            follow_redirects=False,
            headers={"User-Agent": _USER_AGENT},
        ) as resp:
            status = int(resp.status_code)
            if status in {301, 302, 303, 307, 308}:
                if hop >= _MAX_REDIRECT_HOPS:
                    raise ModelDownloadBlockedError(
                        f"Demasiadas redirecciones ({_MAX_REDIRECT_HOPS}) descargando "
                        f"{file_spec.filename}."
                    )
                location = str(resp.headers.get("location") or "").strip()
                if not location:
                    raise ModelDownloadBlockedError(
                        f"Redirección sin cabecera Location para {file_spec.filename}."
                    )
                next_url = urljoin(current_url, location)
                current_url = validate_hf_download_url(next_url)
                continue

            if status != 200:
                raise ModelDownloadFailedError(
                    f"HTTP {status} descargando {file_spec.filename} desde Hugging Face."
                )

            total_bytes: int | None = None
            raw_cl = str(resp.headers.get("content-length") or "").strip()
            if raw_cl.isdigit():
                total_bytes = int(raw_cl)
                if total_bytes > file_spec.max_bytes:
                    raise ModelDownloadBlockedError(
                        f"{file_spec.filename} declara {total_bytes} B, por encima del tope "
                        f"de seguridad ({file_spec.max_bytes} B)."
                    )

            digest = hashlib.sha256()
            written = 0
            with part_path.open("wb") as out_fh:
                for chunk in resp.iter_bytes(chunk_size=_STREAM_CHUNK_BYTES):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > file_spec.max_bytes:
                        raise ModelDownloadBlockedError(
                            f"{file_spec.filename} superó el tope máximo permitido "
                            f"({file_spec.max_bytes} B)."
                        )
                    digest.update(chunk)
                    out_fh.write(chunk)
                    if on_progress is not None:
                        on_progress(written, total_bytes)
            return written, digest.hexdigest()

    raise ModelDownloadBlockedError(f"Se excedió el límite de redirecciones: {file_spec.filename}")


def download_model_file(
    spec: ModelSpec,
    file_spec: ModelFileSpec,
    root_dir: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
    http_client: Any = None,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> dict[str, Any]:
    """Descarga un fichero oficial a `.part`, valida SHA-256 y hace `os.replace()` atómico."""
    dest = safe_model_file_path(root_dir, spec, file_spec)
    exists = dest.is_file()
    if exists and not force:
        current_sha = compute_sha256(dest)
        if current_sha == file_spec.sha256:
            return {
                "model": spec.key,
                "filename": file_spec.filename,
                "path": str(dest),
                "status": "already_verified",
                "bytes": dest.stat().st_size,
                "sha256": current_sha,
            }

    if dry_run:
        return {
            "model": spec.key,
            "filename": file_spec.filename,
            "path": str(dest),
            "status": "would_download",
            "bytes": file_spec.approx_bytes,
            "sha256": file_spec.sha256,
            "url": file_spec.url,
        }

    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.parent / f"{file_spec.filename}.part"
    if part_path.is_symlink():
        raise ModelPathError(f"Fichero temporal .part es un symlink no permitido: {part_path}")
    _unlink_quietly(part_path)

    def _run_with(client: Any) -> tuple[int, str]:
        return _download_stream_to_part(
            client,
            file_spec.url,
            file_spec,
            part_path,
            on_progress=on_progress,
        )

    try:
        if http_client is not None:
            written, digest = _run_with(http_client)
        else:
            import httpx

            timeout = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                written, digest = _run_with(client)
    except (ModelRegistryError, ModelPathError):
        _unlink_quietly(part_path)
        raise
    except Exception as exc:
        _unlink_quietly(part_path)
        raise ModelDownloadFailedError(
            f"Error de red descargando {file_spec.filename}: {exc}"
        ) from exc

    if digest != file_spec.sha256:
        _unlink_quietly(part_path)
        raise ModelChecksumMismatchError(
            f"SHA-256 inválido para {file_spec.filename}: "
            f"esperado {file_spec.sha256}, recibido {digest}."
        )

    try:
        os.replace(part_path, dest)
    except OSError as exc:
        _unlink_quietly(part_path)
        raise ModelDownloadFailedError(
            f"No se pudo mover atómicamente {part_path} a {dest}: {exc}"
        ) from exc

    return {
        "model": spec.key,
        "filename": file_spec.filename,
        "path": str(dest),
        "status": "downloaded",
        "bytes": written,
        "sha256": digest,
    }


def download_models(
    target: str,
    *,
    root_dir: Path,
    force: bool = False,
    dry_run: bool = False,
    http_client: Any = None,
    progress_callback: Callable[[str, str, int, int | None], None] | None = None,
) -> dict[str, Any]:
    """Descarga o planifica uno o varios modelos oficiales del registro."""
    specs = resolve_model_specs(target)
    results: list[dict[str, Any]] = []
    for spec in specs:
        for file_spec in spec.files:
            cb: Callable[[int, int | None], None] | None = None
            if progress_callback is not None:

                def _cb(
                    done: int,
                    total: int | None,
                    *,
                    _m: str = spec.key,
                    _f: str = file_spec.filename,
                ) -> None:
                    progress_callback(_m, _f, done, total)

                cb = _cb
            results.append(
                download_model_file(
                    spec,
                    file_spec,
                    root_dir,
                    force=force,
                    dry_run=dry_run,
                    http_client=http_client,
                    on_progress=cb,
                )
            )
    return {
        "models_dir": str(root_dir),
        "target": target.strip().lower(),
        "dry_run": dry_run,
        "ok": True,
        "models": [spec.key for spec in specs],
        "files": results,
    }


def _check_python_ner_runtime() -> dict[str, bool]:
    ort_ok = importlib.util.find_spec("onnxruntime") is not None
    tok_ok = importlib.util.find_spec("tokenizers") is not None
    return {
        "onnxruntime_installed": ort_ok,
        "tokenizers_installed": tok_ok,
        "ready": ort_ok and tok_ok,
    }


def _is_loopback_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_local_slm_runtime(
    *, timeout_seconds: float = 1.0, http_client: Any = None
) -> dict[str, Any]:
    """Comprueba Ollama / `llama-server` únicamente en loopback con timeout <= 1 s."""
    eff_timeout = max(0.1, min(1.0, float(timeout_seconds)))
    env_url = os.environ.get("PESETA_LOCAL_SLM_URL", "").strip().rstrip("/")
    configured_valid = _is_loopback_url(env_url) if env_url else True

    ollama_url = env_url if (env_url and configured_valid) else "http://127.0.0.1:11434"
    llama_url = env_url if (env_url and configured_valid) else "http://127.0.0.1:8080"

    info: dict[str, Any] = {
        "configured_url": env_url or None,
        "configured_url_loopback": configured_valid,
        "ollama_reachable": False,
        "llama_server_reachable": False,
        "models_loaded": [],
    }
    if env_url and not configured_valid:
        info["error"] = "PESETA_LOCAL_SLM_URL bloqueada: solo se permite loopback."
        return info

    def _probe(client: Any) -> None:
        loaded: list[str] = []
        try:
            r_ollama = client.get(f"{ollama_url}/api/tags", timeout=eff_timeout)
            if r_ollama.status_code == 200:
                info["ollama_reachable"] = True
                data = r_ollama.json()
                for item in data.get("models", []) if isinstance(data, dict) else []:
                    if isinstance(item, dict) and isinstance(item.get("name"), str):
                        loaded.append(item["name"])
        except Exception:
            pass
        try:
            r_llama = client.get(f"{llama_url}/v1/models", timeout=eff_timeout)
            if r_llama.status_code == 200:
                info["llama_server_reachable"] = True
                data = r_llama.json()
                for item in data.get("data", []) if isinstance(data, dict) else []:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        loaded.append(item["id"])
        except Exception:
            pass
        info["models_loaded"] = sorted(set(loaded))

    if http_client is not None:
        _probe(http_client)
    else:
        import httpx

        with httpx.Client(timeout=eff_timeout, trust_env=False, follow_redirects=False) as client:
            _probe(client)
    return info


def get_models_status(
    *,
    root_dir: Path,
    check_runtime: bool = False,
    http_client: Any = None,
) -> dict[str, Any]:
    """Inspecciona estado local (`installed`, `partial`, `missing`) y disponibilidad de runtimes."""
    py_ner = _check_python_ner_runtime()
    models_out: list[dict[str, Any]] = []
    for key in MODEL_TARGET_ORDER:
        spec = MODEL_REGISTRY[key]
        files_out: list[dict[str, Any]] = []
        present = 0
        disk_bytes = 0
        for file_spec in spec.files:
            dest = safe_model_file_path(root_dir, spec, file_spec)
            exists = dest.is_file()
            size = dest.stat().st_size if exists else 0
            if exists:
                present += 1
                disk_bytes += size
            files_out.append(
                {
                    "filename": file_spec.filename,
                    "exists": exists,
                    "bytes": size,
                    "approx_bytes": file_spec.approx_bytes,
                    "sha256": file_spec.sha256,
                }
            )
        if present == 0:
            state = "missing"
        elif present == len(spec.files):
            state = "installed"
        else:
            state = "partial"
        entry: dict[str, Any] = {
            "key": spec.key,
            "repo_id": spec.repo_id,
            "dir": str(root_dir / spec.subdir),
            "include_in_all": spec.include_in_all,
            "description": spec.description,
            "state": state,
            "disk_bytes": disk_bytes,
            "files": files_out,
        }
        if spec.key == "pii-ner":
            entry["python_runtime"] = py_ner
        models_out.append(entry)

    slm_runtime = check_local_slm_runtime(http_client=http_client) if check_runtime else None
    return {
        "models_dir": str(root_dir),
        "ok": True,
        "models": models_out,
        "python_ner_runtime": py_ner,
        "slm_runtime": slm_runtime,
    }


def verify_models(target: str, *, root_dir: Path) -> dict[str, Any]:
    """Recalcula SHA-256 en disco de los archivos del target solicitado."""
    specs = resolve_model_specs(target)
    files_out: list[dict[str, Any]] = []
    all_ok = True
    for spec in specs:
        for file_spec in spec.files:
            dest = safe_model_file_path(root_dir, spec, file_spec)
            if not dest.is_file():
                all_ok = False
                files_out.append(
                    {
                        "model": spec.key,
                        "filename": file_spec.filename,
                        "path": str(dest),
                        "status": "missing",
                        "expected_sha256": file_spec.sha256,
                        "actual_sha256": None,
                    }
                )
                continue
            actual = compute_sha256(dest)
            status = "verified" if actual == file_spec.sha256 else "corrupted"
            if status != "verified":
                all_ok = False
            files_out.append(
                {
                    "model": spec.key,
                    "filename": file_spec.filename,
                    "path": str(dest),
                    "status": status,
                    "expected_sha256": file_spec.sha256,
                    "actual_sha256": actual,
                }
            )
    return {
        "models_dir": str(root_dir),
        "target": target.strip().lower(),
        "ok": all_ok,
        "models": [spec.key for spec in specs],
        "files": files_out,
    }


def remove_models(target: str, *, root_dir: Path) -> dict[str, Any]:
    """Elimina exclusivamente los ficheros conocidos del registro (nunca carpetas arbitrarias)."""
    specs = resolve_model_specs(target)
    removed: list[str] = []
    missing: list[str] = []
    touched_dirs: set[Path] = set()
    for spec in specs:
        for file_spec in spec.files:
            dest = safe_model_file_path(root_dir, spec, file_spec)
            touched_dirs.add(dest.parent)
            if dest.exists() or dest.is_symlink():
                dest.unlink()
                removed.append(str(dest))
            else:
                missing.append(str(dest))
            part = dest.parent / f"{file_spec.filename}.part"
            if part.exists() and not part.is_symlink():
                part.unlink()
                removed.append(str(part))

    # Limpia la subcarpeta del modelo únicamente si quedó vacía al 100%
    for subdir in sorted(touched_dirs):
        try:
            if subdir.is_dir() and not subdir.is_symlink() and not any(subdir.iterdir()):
                subdir.rmdir()
        except OSError:
            pass

    return {
        "models_dir": str(root_dir),
        "target": target.strip().lower(),
        "ok": True,
        "models": [spec.key for spec in specs],
        "removed": removed,
        "already_absent": missing,
    }
