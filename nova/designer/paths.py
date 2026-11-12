"""
Rutas del Designer y la única puerta por la que escribe en disco.

Todo lo que genera el módulo — conceptos, mallas, renders, exportaciones —
cuelga de `data/designer/`. Está dentro de `base_dir`, así que
`nova.security.check_path` ya lo considera zona de trabajo y no hace falta
ampliar la lista de rutas permitidas: el Designer no relaja la seguridad
existente, se acomoda a ella.

Dos reglas que gobiernan el módulo:

* **Nada se escribe fuera del workspace.** `output_path()` no acepta rutas
  absolutas ni `..`; construye el destino a partir de un nombre limpio. La
  única excepción es `export_path()`, para cuando el usuario pide guardar un
  STL en su Escritorio — y ahí sí pasa por `check_path` y por confirmación.

* **Nada se sobrescribe en silencio.** Si el archivo existe, se numera
  (`concepto.png` → `concepto-2.png`) salvo que quien llama pida
  explícitamente sobrescribir, y entonces se pide confirmación al usuario.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable

from nova.logging_setup import get_logger

_log = get_logger("designer")

# Subcarpetas del workspace. El nombre es la clave que usa el resto del módulo.
SUBDIRS = {
    "concepts": "concepts",      # PNG de Stable Diffusion (etapa 1)
    "models": "models",          # OBJ/GLB de TripoSR (etapa 2)
    "renders": "renders",        # renders de Blender (etapa 3)
    "previews": "previews",      # capturas del viewport (etapa 4)
    "exports": "exports",        # STL/OBJ/GLB pedidos por el usuario
    "sessions": "sessions",      # .blend y estado de escena (etapa 5)
    "tmp": "tmp",                # intermedios; se barren solos
}

_confirm_callback: Callable[[str, str], bool] | None = None
_confirm_lock = threading.Lock()


def set_confirm_callback(callback: Callable[[str, str], bool] | None) -> None:
    """Instala el canal por el que se pregunta antes de sobrescribir.

    Es el mismo que usa `nova.computer.executor`: la UI de Nova, o la consola
    si no hay UI. Sin canal, sobrescribir se **niega** — que es el
    comportamiento seguro y el que ya sigue el resto del proyecto.
    """
    global _confirm_callback
    with _confirm_lock:
        _confirm_callback = callback


def _ask_confirm(reason: str, detail: str) -> bool:
    callback = _confirm_callback
    if callback is None:
        return False
    try:
        return bool(callback(reason, detail))
    except Exception as exc:
        _log.debug("canal de confirmación falló: %r", exc)
        return False


def designer_root() -> Path:
    from nova.settings import get_settings
    return get_settings().data_dir / "designer"


def subdir(kind: str) -> Path:
    """Carpeta de una categoría, creada al vuelo."""
    name = SUBDIRS.get(kind)
    if name is None:
        raise ValueError(f"categoría desconocida: {kind!r}")
    path = designer_root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_dirs() -> None:
    """Crea el workspace entero. Silencioso ante errores de permisos."""
    for kind in SUBDIRS:
        try:
            subdir(kind)
        except Exception as exc:
            _log.warning("no pude crear la carpeta %s: %r", kind, exc)


def slugify(text: str, *, max_length: int = 60) -> str:
    """Convierte una frase del usuario en un nombre de archivo seguro.

    «Lámpara minimalista de mesa» → «lampara-minimalista-de-mesa». Se quitan
    los acentos a propósito: los nombres viajan a Blender, a exportadores y a
    scripts de shell, y ahí un carácter compuesto en UTF-8 acaba dando
    sorpresas según el sistema de archivos.
    """
    normalized = unicodedata.normalize("NFKD", str(text))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return (cleaned[:max_length].strip("-")) or "sin-nombre"


def stamp() -> str:
    """Marca de tiempo ordenable para nombres de archivo."""
    return time.strftime("%Y%m%d-%H%M%S")


def output_path(kind: str, name: str, extension: str, *,
                overwrite: bool = False) -> Path:
    """Ruta de salida DENTRO del workspace, sin colisiones.

    `name` se sanea siempre: aunque llegue «../../.ssh/id_rsa» del modelo, lo
    que sale es «ssh-id-rsa» dentro de la carpeta que toca. No es que se
    espere ese caso — es que el nombre viene de un LLM y no se le concede el
    beneficio de la duda.
    """
    folder = subdir(kind)
    safe = slugify(name)
    ext = extension if extension.startswith(".") else f".{extension}"
    candidate = folder / f"{safe}{ext}"

    if not candidate.exists():
        return candidate

    if overwrite:
        if not _ask_confirm("sobrescribe un archivo que ya existe", str(candidate)):
            _log.info("sobrescritura denegada, se numera: %s", candidate)
        else:
            return candidate

    for index in range(2, 1000):
        candidate = folder / f"{safe}-{index}{ext}"
        if not candidate.exists():
            return candidate

    # Mil versiones del mismo nombre es una señal de que algo está en bucle;
    # el sello de tiempo corta la serie sin fallar.
    return folder / f"{safe}-{stamp()}{ext}"


def export_path(raw: str | Path, *, overwrite: bool = False) -> Path:
    """Destino ELEGIDO POR EL USUARIO, fuera del workspace.

    Aquí sí puede ser el Escritorio o Documentos, pero pasa por las mismas
    guardas que el resto de Nova: `check_path` decide si la zona es válida y
    la sobrescritura se confirma.
    """
    from nova.security import check_path, resolve_path, SecurityError

    verdict = check_path(raw, write=True)
    if not verdict.allowed:
        raise SecurityError(verdict.reason)
    if verdict.needs_confirmation:
        if not _ask_confirm("escribe fuera de las carpetas de trabajo", str(raw)):
            raise SecurityError(f"escritura no autorizada en {raw}")

    path = resolve_path(raw)
    if path.exists() and not overwrite:
        if not _ask_confirm("sobrescribe un archivo que ya existe", str(path)):
            raise SecurityError(
                f"{path} ya existe y no autorizaste sobrescribirlo")

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def input_path(raw: str | Path, *, must_exist: bool = True) -> Path:
    """Valida una ruta de ENTRADA (una imagen, un modelo) que da el usuario."""
    from nova.security import check_path, resolve_path, SecurityError

    verdict = check_path(raw, write=False, must_exist=must_exist)
    if not verdict.allowed:
        raise SecurityError(verdict.reason)
    if verdict.needs_confirmation and not _ask_confirm(
            "lee un archivo fuera de las carpetas de trabajo", str(raw)):
        raise SecurityError(f"lectura no autorizada de {raw}")
    return resolve_path(raw, must_exist=must_exist)


def is_inside_workspace(path: str | Path) -> bool:
    """¿Esta ruta cuelga de data/designer/?"""
    try:
        root = designer_root().resolve()
        target = Path(path).expanduser().resolve()
        return target == root or root in target.parents
    except Exception:
        return False


def track_temp(path: str | Path, purpose: str = "designer",
               ttl_seconds: int = 86400) -> None:
    """Apunta un intermedio para que la limpieza de Nova lo barra luego.

    Los `.png` que TripoSR usa como entrada, los `.blend` de trabajo y los
    volcados de escena son exactamente los «archivos temporales huérfanos»
    que pedía el pliego: en vez de borrarlos a mano en cada rama de error, se
    registran aquí y `cleanup_temp_files()` se encarga.
    """
    try:
        from nova.persistence.session import get_session_manager
        get_session_manager().track_temp_file(str(path), purpose, ttl_seconds)
    except Exception as exc:
        _log.debug("no pude registrar el temporal %s: %r", path, exc)


def relative(path: str | Path) -> str:
    """Ruta legible para enseñar al usuario, relativa al proyecto si se puede."""
    try:
        from nova.settings import get_settings
        return str(Path(path).resolve().relative_to(get_settings().base_dir.resolve()))
    except Exception:
        return str(path)


def disk_usage() -> dict:
    """Cuánto ocupa el workspace, por categoría. Para el diagnóstico."""
    out: dict[str, dict] = {}
    for kind in SUBDIRS:
        try:
            folder = designer_root() / SUBDIRS[kind]
            if not folder.exists():
                out[kind] = {"files": 0, "bytes": 0}
                continue
            files = [f for f in folder.rglob("*") if f.is_file()]
            out[kind] = {
                "files": len(files),
                "bytes": sum(f.stat().st_size for f in files),
            }
        except Exception:
            out[kind] = {"files": -1, "bytes": -1}
    return out
