"""
Validación de rutas y saneamiento de comandos.

Este módulo es la única puerta por la que Nova toca el disco o la shell.
No pretende ser una cárcel criptográfica — Nova corre con los permisos del
usuario y podría saltárselo. Lo que evita es la clase de accidente real:
un modelo que alucina `rm -rf /`, una ruta con `../../..` que se escapa del
proyecto, o un `sudo` colado dentro de un script generado.

Diseño: lista negra explícita + confirmación obligatoria, nunca borrado
silencioso. Ante la duda, se bloquea y se pide confirmación al usuario.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("interpreter")


class SecurityError(Exception):
    """Se intentó una operación bloqueada por política."""


@dataclass
class Verdict:
    """Resultado de evaluar una operación."""
    allowed: bool
    needs_confirmation: bool = False
    reason: str = ""

    def __bool__(self) -> bool:
        return self.allowed and not self.needs_confirmation


# ──────────────────────────────────────────────────────────────────────
#  Comandos: prohibidos siempre vs. requieren confirmación explícita
# ──────────────────────────────────────────────────────────────────────

# Destrucción irreversible a escala. No hay confirmación que valga: se niegan.
_FORBIDDEN_PATTERNS = [
    (r"\brm\s+(-[a-zA-Z]*\s+)*-?[rRfF]*\s*/\s*$", "borrado de la raíz del sistema"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+/(\s|$)", "borrado recursivo desde la raíz"),
    (r"\bmkfs(\.\w+)?\b", "formateo de disco"),
    (r"\bdiskutil\s+(erase|reformat|partitionDisk)", "borrado de disco (diskutil)"),
    (r"\bdd\s+[^|]*of=/dev/(disk|sd|nvme|hd)", "escritura directa sobre un disco"),
    (r":\(\)\s*\{\s*:\|:&\s*\}\s*;\s*:", "fork bomb"),
    (r"\bshutdown\s+-[hr]\b", "apagado o reinicio del equipo"),
    (r"\bkillall\s+-9\s+(kernel|launchd|systemd)", "muerte de procesos críticos"),
    (r">\s*/dev/(disk|sd|nvme)\w*", "redirección sobre un dispositivo de bloque"),
    (r"\bchmod\s+-R\s+777\s+/(\s|$)", "permisos 777 sobre la raíz"),
    (r"\bcurl\b[^|]*\|\s*(sudo\s+)?(ba|z|k)?sh", "ejecutar directamente lo descargado de internet"),
    (r"\bwget\b[^|]*\|\s*(sudo\s+)?(ba|z|k)?sh", "ejecutar directamente lo descargado de internet"),
    (r"\bgit\s+push\s+.*--force", "push forzado (reescribe historia remota)"),
]

# Peligroso pero legítimo. Se permite solo con confirmación explícita.
_CONFIRM_PATTERNS = [
    (r"\bsudo\b", "requiere privilegios de administrador"),
    (r"\brm\s+-[a-zA-Z]*r", "borrado recursivo"),
    (r"\brmdir\b", "borrado de carpeta"),
    (r"\bmv\s+.*\s+/dev/null", "descarte de archivos"),
    (r"\bpip\s+(install|uninstall)\b", "cambia las dependencias del entorno"),
    (r"\bpip3\s+(install|uninstall)\b", "cambia las dependencias del entorno"),
    (r"\bbrew\s+(install|uninstall|remove)\b", "instala o quita software del sistema"),
    (r"\bnpm\s+(install|uninstall)\s+-g", "instala software global"),
    (r"\bdefaults\s+write\b", "modifica preferencias del sistema"),
    (r"\blaunchctl\s+(load|unload|bootout)", "modifica servicios del sistema"),
    (r"\bgit\s+(reset\s+--hard|clean\s+-[a-zA-Z]*f)", "descarta cambios sin recuperación"),
    (r"\bcrontab\b", "modifica tareas programadas"),
    (r"\bkill(all)?\b", "termina procesos"),
    (r">\s*/etc/", "escribe en configuración del sistema"),
]

_FORBIDDEN = [(re.compile(p, re.IGNORECASE), why) for p, why in _FORBIDDEN_PATTERNS]
_CONFIRM = [(re.compile(p, re.IGNORECASE), why) for p, why in _CONFIRM_PATTERNS]


def check_command(command: str) -> Verdict:
    """Clasifica un comando de shell antes de ejecutarlo."""
    if not command or not command.strip():
        return Verdict(False, reason="comando vacío")

    text = command.strip()

    for pattern, why in _FORBIDDEN:
        if pattern.search(text):
            _log.warning("Comando BLOQUEADO (%s): %s", why, text[:200])
            return Verdict(False, reason=f"bloqueado — {why}")

    for pattern, why in _CONFIRM:
        if pattern.search(text):
            _log.info("Comando requiere confirmación (%s): %s", why, text[:200])
            return Verdict(True, needs_confirmation=True, reason=why)

    return Verdict(True)


def sanitize_command(command: str) -> str:
    """Quita inyecciones obvias de nueva línea y caracteres de control.

    No intenta reescribir el comando (eso genera más bugs de los que evita):
    solo normaliza para que lo evaluado sea exactamente lo ejecutado.
    """
    cleaned = command.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", cleaned)
    return cleaned.strip()


def quote(value: str) -> str:
    """Cita un valor para interpolarlo con seguridad en una shell."""
    return shlex.quote(str(value))


# ──────────────────────────────────────────────────────────────────────
#  Rutas
# ──────────────────────────────────────────────────────────────────────

# Rutas que nunca se tocan, ni con confirmación.
_PROTECTED_ROOTS = [
    Path("/System"), Path("/usr/bin"), Path("/usr/sbin"), Path("/bin"),
    Path("/sbin"), Path("/Library/LaunchDaemons"), Path("/private/var/db"),
    Path("C:/Windows"), Path("C:/Program Files"),
]


def _allowed_roots() -> list[Path]:
    """Zonas donde Nova puede trabajar sin pedir permiso."""
    from nova.settings import get_settings
    s = get_settings()
    roots = [
        s.base_dir.resolve(),
        s.workspace_dir.resolve(),
        (Path.home() / "Desktop").resolve(),      # dev_agent y code_helper ya escriben aquí
        (Path.home() / "Downloads").resolve(),
        (Path.home() / "Documents").resolve(),
    ]
    extra = os.environ.get("NOVA_EXTRA_ALLOWED_PATHS", "")
    for chunk in extra.split(os.pathsep):
        if chunk.strip():
            try:
                roots.append(Path(chunk.strip()).expanduser().resolve())
            except Exception:
                pass
    return roots


def resolve_path(raw: str | Path, *, must_exist: bool = False) -> Path:
    """Convierte una ruta de usuario en absoluta y real.

    Resuelve `~`, symlinks y `..` ANTES de validar. Sin esto, un
    `proyecto/../../.ssh/id_rsa` pasaría cualquier comprobación textual.
    """
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        # Una ruta relativa se busca donde el usuario esperaría encontrarla,
        # en este orden: directorio actual, raíz del proyecto, workspace.
        # Resolver siempre contra el workspace convertía "workspace/x.py" en
        # "workspace/workspace/x.py", que es un fallo desconcertante.
        from nova.settings import get_settings
        settings = get_settings()
        candidates = [
            Path.cwd() / path,
            settings.base_dir / path,
            settings.workspace_dir / path,
        ]
        path = next((c for c in candidates if c.exists()), candidates[-1])
    try:
        resolved = path.resolve(strict=must_exist)
    except FileNotFoundError:
        raise SecurityError(f"la ruta no existe: {path}")
    except Exception as exc:
        raise SecurityError(f"ruta inválida {path}: {exc}")
    return resolved


def check_path(raw: str | Path, *, write: bool = False,
               must_exist: bool = False) -> Verdict:
    """Decide si Nova puede leer/escribir una ruta."""
    try:
        path = resolve_path(raw, must_exist=must_exist)
    except SecurityError as exc:
        return Verdict(False, reason=str(exc))

    for protected in _PROTECTED_ROOTS:
        try:
            if path == protected or protected in path.parents:
                _log.warning("Ruta protegida rechazada: %s", path)
                return Verdict(False, reason=f"ruta protegida del sistema: {protected}")
        except Exception:
            continue

    from nova.settings import get_settings
    s = get_settings()

    for root in _allowed_roots():
        try:
            if path == root or root in path.parents:
                return Verdict(True)
        except Exception:
            continue

    if s.allow_outside_project:
        return Verdict(True, needs_confirmation=True,
                       reason=f"fuera de las carpetas de trabajo ({path})")

    verb = "escribir en" if write else "leer"
    return Verdict(False, reason=(
        f"{verb} {path} está fuera de las carpetas permitidas. "
        f"Activa ALLOW_OUTSIDE_PROJECT=true en .env o añade la ruta a "
        f"NOVA_EXTRA_ALLOWED_PATHS si de verdad lo necesitas."
    ))


def assert_path(raw: str | Path, *, write: bool = False,
                must_exist: bool = False) -> Path:
    """check_path pero lanzando SecurityError. Para usar en un `with`/guard."""
    verdict = check_path(raw, write=write, must_exist=must_exist)
    if not verdict.allowed:
        raise SecurityError(verdict.reason)
    if verdict.needs_confirmation:
        raise SecurityError(f"requiere confirmación: {verdict.reason}")
    return resolve_path(raw, must_exist=must_exist)


def redact(text: str) -> str:
    """Tapa secretos evidentes antes de escribirlos en un log.

    Se aplica a todo lo que va a interpreter.log y app.log: los modelos a
    veces repiten la clave que acaban de leer, y un log rotado es justo el
    sitio donde nadie se acuerda de que quedó una API key.
    """
    if not text:
        return text
    patterns = [
        (r"(AIza[0-9A-Za-z_\-]{30,})", "AIza***"),
        (r"(sk-[A-Za-z0-9]{20,})", "sk-***"),
        (r"(ghp_[A-Za-z0-9]{20,})", "ghp_***"),
        (r"((?i:password|passwd|contrase(?:ñ|n)a|token|api[_-]?key|secret)\s*[=:]\s*)(\S+)", r"\1***"),
        (r"(Bearer\s+)([A-Za-z0-9._\-]{16,})", r"\1***"),
    ]
    out = str(text)
    for pattern, repl in patterns:
        out = re.sub(pattern, repl, out)
    return out
