"""
Control del computador: shell, Python, archivos y aplicaciones.

Open Interpreter se integra como **servicio interno opcional**
(`INTERPRETER_BACKEND=open-interpreter`), nunca como la vía principal. El
motor por defecto es nativo: `subprocess` con timeout, cwd controlado y las
guardas de `nova.security`. Razones concretas:

* Open Interpreter arrastra dependencias que chocan con las del proyecto.
* Ejecuta lo que decide un modelo, y aquí la política de confirmación tiene
  que ser nuestra, no suya.
* Si no está instalado, con el motor nativo Flux conserva la capacidad entera.

Todo lo que se ejecuta pasa por tres filtros, en este orden:
  1. `sanitize_command` — normaliza y quita caracteres de control.
  2. `check_command`    — lista negra (bloqueo) y lista gris (confirmación).
  3. timeout duro       — ningún proceso se queda colgado para siempre.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from nova.logging_setup import get_logger
from nova.security import (
    SecurityError, check_command, check_path, resolve_path,
    sanitize_command, redact,
)

_log = get_logger("interpreter")
_OS = platform.system()          # "Darwin" | "Windows" | "Linux"


class ConfirmationRequired(Exception):
    """La operación es legítima pero necesita un sí explícito del usuario."""

    def __init__(self, reason: str, command: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.command = command


@dataclass
class ExecResult:
    """Resultado de ejecutar algo. Siempre se devuelve, nunca se lanza."""

    ok: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    duration: float = 0.0
    command: str = ""
    timed_out: bool = False
    blocked_reason: str = ""

    @property
    def output(self) -> str:
        """stdout y stderr juntos, que es lo que se le pasa al modelo."""
        parts = []
        if self.stdout.strip():
            parts.append(self.stdout.strip())
        if self.stderr.strip():
            parts.append(f"[stderr]\n{self.stderr.strip()}")
        if self.timed_out:
            parts.append(f"[TIMEOUT tras {self.duration:.0f}s]")
        if self.blocked_reason:
            parts.append(f"[BLOQUEADO: {self.blocked_reason}]")
        return "\n".join(parts) or "(sin salida)"

    def summary(self, limit: int = 600) -> str:
        text = self.output
        return text if len(text) <= limit else text[:limit] + "…"


class ComputerController:
    """Puerta única de Flux hacia la shell, Python y el sistema de archivos."""

    def __init__(self, confirm_callback: Callable[[str, str], bool] | None = None):
        from nova.settings import get_settings
        self._settings = get_settings()
        self._confirm = confirm_callback
        self._lock = threading.Lock()
        self._interpreter = None            # instancia perezosa de Open Interpreter
        self._processes: list[subprocess.Popen] = []

    def set_confirm_callback(self, callback: Callable[[str, str], bool]) -> None:
        """Instala quién pregunta al usuario. Sin esto, lo peligroso se niega."""
        self._confirm = callback

    def _ask(self, reason: str, detail: str) -> bool:
        """Pide confirmación. Ante la duda o sin canal, NO."""
        if not self._settings.require_confirm_dangerous:
            return True
        if self._confirm is None:
            _log.warning("Acción peligrosa sin canal de confirmación: %s", reason)
            return False
        try:
            return bool(self._confirm(reason, detail))
        except Exception as exc:
            _log.error("Callback de confirmación falló: %r", exc)
            return False

    # ── Shell ─────────────────────────────────────────────────────────

    def run_shell(self, command: str, *, cwd: str | Path | None = None,
                  timeout: int | None = None, confirmed: bool = False,
                  env: dict | None = None) -> ExecResult:
        """Ejecuta un comando de shell con guardas y timeout.

        `confirmed=True` significa que el usuario YA dijo que sí a este
        comando concreto; se salta la pregunta pero no la lista negra.
        """
        if not self._settings.enable_computer_control:
            return ExecResult(False, blocked_reason="control del equipo desactivado (.env)")

        command = sanitize_command(command)
        verdict = check_command(command)

        if not verdict.allowed:
            _log.warning("Rechazado: %s", redact(command)[:200])
            return ExecResult(False, command=command, blocked_reason=verdict.reason)

        if verdict.needs_confirmation and not confirmed:
            if not self._ask(verdict.reason, command):
                return ExecResult(
                    False, command=command,
                    blocked_reason=f"sin confirmación del usuario ({verdict.reason})")

        # cwd por defecto: el workspace, no el directorio actual del proceso.
        # Así un comando relativo no toca por accidente el código de Flux.
        if cwd is None:
            work_dir = self._settings.workspace_dir
        else:
            path_verdict = check_path(cwd, write=True)
            if not path_verdict.allowed:
                return ExecResult(False, command=command,
                                  blocked_reason=path_verdict.reason)
            work_dir = resolve_path(cwd)
        work_dir.mkdir(parents=True, exist_ok=True)

        timeout = timeout or self._settings.exec_timeout
        run_env = dict(os.environ)
        if env:
            run_env.update({str(k): str(v) for k, v in env.items()})
        # Sin buffering, para que la salida llegue completa aunque haya timeout.
        run_env.setdefault("PYTHONUNBUFFERED", "1")

        _log.info("shell: %s", redact(command)[:300])
        start = time.time()
        process = None
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                cwd=str(work_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=run_env,
                # Grupo propio: al matar por timeout se lleva a los hijos,
                # que si no quedan huérfanos consumiendo CPU.
                start_new_session=(_OS != "Windows"),
            )
            with self._lock:
                self._processes.append(process)

            stdout, stderr = process.communicate(timeout=timeout)
            duration = time.time() - start
            result = ExecResult(
                ok=(process.returncode == 0),
                stdout=stdout or "", stderr=stderr or "",
                exit_code=process.returncode, duration=duration, command=command,
            )
            _log.info("shell exit=%d en %.1fs", process.returncode, duration)
            return result

        except subprocess.TimeoutExpired:
            duration = time.time() - start
            self._kill(process)
            stdout, stderr = "", ""
            try:
                stdout, stderr = process.communicate(timeout=5)
            except Exception:
                pass
            _log.warning("shell TIMEOUT tras %.0fs: %s", duration, redact(command)[:150])
            return ExecResult(False, stdout or "", stderr or "", -9,
                              duration, command, timed_out=True)
        except Exception as exc:
            _log.error("shell falló: %r", exc)
            return ExecResult(False, stderr=str(exc), command=command,
                              duration=time.time() - start)
        finally:
            if process is not None:
                with self._lock:
                    if process in self._processes:
                        self._processes.remove(process)

    def _kill(self, process: subprocess.Popen | None) -> None:
        """Mata el proceso y su grupo. SIGTERM primero, SIGKILL si insiste."""
        if process is None:
            return
        try:
            if _OS != "Windows":
                os.killpg(os.getpgid(process.pid), 15)
                time.sleep(0.3)
                if process.poll() is None:
                    os.killpg(os.getpgid(process.pid), 9)
            else:
                process.terminate()
                time.sleep(0.3)
                if process.poll() is None:
                    process.kill()
        except Exception as exc:
            _log.debug("kill: %r", exc)

    def kill_all(self) -> int:
        """Mata todo lo que Flux haya lanzado. Para el cierre ordenado."""
        with self._lock:
            processes = list(self._processes)
        for process in processes:
            self._kill(process)
        with self._lock:
            self._processes.clear()
        return len(processes)

    # ── Python ────────────────────────────────────────────────────────

    def run_python(self, code: str, *, timeout: int | None = None,
                   cwd: str | Path | None = None,
                   keep_file: bool = False) -> ExecResult:
        """Ejecuta código Python en un proceso aparte.

        Nunca con `exec()` en el proceso de Flux: un `sys.exit()`, un bucle
        infinito o una fuga de memoria en el código generado se llevarían por
        delante al asistente entero. Un subproceso se puede matar.
        """
        if not code or not code.strip():
            return ExecResult(False, blocked_reason="código vacío")

        work_dir = Path(cwd) if cwd else self._settings.workspace_dir
        work_dir.mkdir(parents=True, exist_ok=True)

        handle, temp_path = tempfile.mkstemp(
            suffix=".py", prefix="nova_", dir=str(work_dir))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                fh.write(code)

            # El intérprete del venv, no el del sistema: si no, el código
            # generado no ve las dependencias que Flux sí tiene.
            python = sys.executable or "python3"
            result = self.run_shell(
                f'{_q(python)} {_q(temp_path)}',
                cwd=work_dir, timeout=timeout, confirmed=True,
            )
            result.command = "python <código generado>"
            return result
        finally:
            if keep_file:
                # Se registra para que la limpieza de temporales lo barra luego.
                try:
                    from nova.persistence.session import get_session_manager
                    get_session_manager().track_temp_file(
                        temp_path, purpose="run_python", ttl_seconds=3600)
                except Exception:
                    pass
            else:
                try:
                    os.unlink(temp_path)
                except Exception as exc:
                    _log.debug("no pude borrar %s: %r", temp_path, exc)

    def install_package(self, package: str, confirmed: bool = False) -> ExecResult:
        """Instala una dependencia en el venv de Flux (con confirmación)."""
        import re
        # Solo nombre de paquete con extras y versión: nada de `; rm -rf`.
        if not re.fullmatch(r"[A-Za-z0-9._\-]+(\[[A-Za-z0-9,_\-]+\])?"
                            r"([=<>!~]=?[0-9A-Za-z.\-*]+)?", package.strip()):
            return ExecResult(False, blocked_reason=f"nombre de paquete inválido: {package!r}")

        python = sys.executable or "python3"
        return self.run_shell(
            f"{_q(python)} -m pip install {_q(package.strip())}",
            timeout=300, confirmed=confirmed,
        )

    # ── Archivos ──────────────────────────────────────────────────────

    def read_file(self, path: str | Path, max_bytes: int = 400_000) -> ExecResult:
        verdict = check_path(path, must_exist=True)
        if not verdict.allowed:
            return ExecResult(False, blocked_reason=verdict.reason)
        try:
            target = resolve_path(path, must_exist=True)
            data = target.read_text(encoding="utf-8", errors="replace")
            truncated = len(data.encode("utf-8")) > max_bytes
            if truncated:
                data = data[:max_bytes] + "\n… (truncado)"
            return ExecResult(True, stdout=data, exit_code=0, command=f"read {target}")
        except Exception as exc:
            return ExecResult(False, stderr=str(exc))

    def write_file(self, path: str | Path, content: str, *,
                   confirmed: bool = False, show_diff: bool = True) -> ExecResult:
        """Escribe un archivo. Si ya existe, exige confirmación con diff.

        Sobrescribir sin avisar es la forma más rápida de que un asistente
        borre el trabajo de alguien. El diff se genera antes de preguntar,
        para que la confirmación sea informada.
        """
        verdict = check_path(path, write=True)
        if not verdict.allowed:
            return ExecResult(False, blocked_reason=verdict.reason)

        target = resolve_path(path)
        diff_text = ""

        if target.exists():
            if show_diff:
                diff_text = self.diff_preview(target, content)
            if not confirmed:
                reason = f"el archivo {target.name} ya existe y se va a sobrescribir"
                if not self._ask(reason, diff_text or str(target)):
                    return ExecResult(False, blocked_reason="sobrescritura no confirmada",
                                      stdout=diff_text)
            # Copia .bak antes de tocar nada: la red de seguridad final.
            try:
                backup = target.with_suffix(target.suffix + ".bak")
                shutil.copy2(target, backup)
                _log.info("Respaldo previo: %s", backup)
            except Exception as exc:
                _log.warning("no pude respaldar %s: %r", target, exc)

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            _log.info("escrito: %s (%d bytes)", target, len(content))
            return ExecResult(True, stdout=diff_text or f"Escrito {target}",
                              exit_code=0, command=f"write {target}")
        except Exception as exc:
            _log.error("escritura falló en %s: %r", target, exc)
            return ExecResult(False, stderr=str(exc))

    def diff_preview(self, path: str | Path, new_content: str) -> str:
        """Diff unificado entre lo que hay en disco y lo que se va a escribir."""
        import difflib
        try:
            target = Path(path)
            old = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
            diff = difflib.unified_diff(
                old.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
                fromfile=f"{target.name} (actual)",
                tofile=f"{target.name} (nuevo)",
                n=3,
            )
            text = "".join(diff)
            if not text:
                return "(sin cambios)"
            lines = text.splitlines()
            if len(lines) > 200:
                text = "\n".join(lines[:200] + [f"… (+{len(lines) - 200} líneas más)"])
            return text
        except Exception as exc:
            return f"(no pude generar el diff: {exc})"

    def list_dir(self, path: str | Path = ".") -> ExecResult:
        verdict = check_path(path, must_exist=True)
        if not verdict.allowed:
            return ExecResult(False, blocked_reason=verdict.reason)
        try:
            target = resolve_path(path, must_exist=True)
            entries = []
            for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
                mark = "/" if item.is_dir() else ""
                size = "" if item.is_dir() else f"  {item.stat().st_size:,} B"
                entries.append(f"{item.name}{mark}{size}")
            return ExecResult(True, stdout="\n".join(entries) or "(vacío)", exit_code=0)
        except Exception as exc:
            return ExecResult(False, stderr=str(exc))

    def delete_file(self, path: str | Path, confirmed: bool = False) -> ExecResult:
        """Borra UN archivo, a la papelera si se puede. Nunca en bloque.

        Borrado masivo no existe en esta API a propósito: es la operación que
        el pliego prohíbe y la que ningún modelo debería poder disparar sola.
        """
        verdict = check_path(path, write=True, must_exist=True)
        if not verdict.allowed:
            return ExecResult(False, blocked_reason=verdict.reason)

        target = resolve_path(path, must_exist=True)
        if target.is_dir():
            return ExecResult(False, blocked_reason=(
                "borrar carpetas no está permitido desde aquí; hazlo tú manualmente"))

        if not confirmed and not self._ask(f"borrar el archivo {target.name}", str(target)):
            return ExecResult(False, blocked_reason="borrado no confirmado")

        try:
            try:
                from send2trash import send2trash
                send2trash(str(target))
                destination = "papelera"
            except Exception:
                target.unlink()
                destination = "disco"
            _log.info("borrado (%s): %s", destination, target)
            return ExecResult(True, stdout=f"Borrado ({destination}): {target}", exit_code=0)
        except Exception as exc:
            return ExecResult(False, stderr=str(exc))

    # ── Aplicaciones ──────────────────────────────────────────────────

    def open_app(self, name: str) -> ExecResult:
        """Abre una aplicación. Delega en actions.open_app si existe.

        Esto es una fachada, no un reemplazo: `actions/open_app.py` lleva
        tiempo funcionando y conoce los alias que usa el usuario. Solo se
        recurre al camino nativo si aquello falla.
        """
        if not name:
            return ExecResult(False, blocked_reason="falta el nombre de la app")
        try:
            from actions.open_app import open_app as legacy_open
            result = legacy_open(parameters={"app_name": name}, response=None, player=None)
            return ExecResult(True, stdout=str(result or f"Abriendo {name}"), exit_code=0)
        except Exception as exc:
            _log.debug("actions.open_app no disponible (%r); uso el camino nativo", exc)

        if _OS == "Darwin":
            command = f"open -a {_q(name)}"
        elif _OS == "Windows":
            command = f'start "" {_q(name)}'
        else:
            command = f"xdg-open {_q(name)}"
        return self.run_shell(command, timeout=15, confirmed=True)

    # ── Open Interpreter (opcional) ───────────────────────────────────

    def _get_interpreter(self):
        """Instancia de Open Interpreter apuntando a Ollama local."""
        if self._interpreter is not None:
            return self._interpreter
        try:
            from interpreter import interpreter as oi     # import perezoso
            s = self._settings
            oi.offline = True
            oi.llm.model = f"ollama/{s.ollama_model}"
            oi.llm.api_base = s.ollama_host
            oi.llm.context_window = s.ollama_num_ctx
            oi.auto_run = False          # jamás auto-ejecutar: la política es nuestra
            oi.safe_mode = "ask"
            self._interpreter = oi
            _log.info("Open Interpreter activo sobre %s", s.ollama_model)
            return oi
        except ImportError:
            _log.info("open-interpreter no instalado; se usa el motor nativo")
            return None
        except Exception as exc:
            _log.warning("Open Interpreter no arrancó: %r", exc)
            return None

    def interpret(self, instruction: str) -> ExecResult:
        """Instrucción en lenguaje natural → acción en el equipo.

        Con INTERPRETER_BACKEND=open-interpreter usa esa librería. Con el
        motor nativo (defecto), le pide el comando al modelo local y lo
        ejecuta pasando por las mismas guardas que todo lo demás.
        """
        if not self._settings.enable_computer_control:
            return ExecResult(False, blocked_reason="control del equipo desactivado (.env)")

        if self._settings.interpreter_backend == "open-interpreter":
            oi = self._get_interpreter()
            if oi is not None:
                try:
                    chunks = oi.chat(instruction, display=False, stream=False)
                    text = "\n".join(
                        str(c.get("content", "")) for c in (chunks or [])
                        if isinstance(c, dict)
                    )
                    return ExecResult(True, stdout=text, exit_code=0,
                                      command=f"interpret: {instruction[:80]}")
                except Exception as exc:
                    _log.warning("Open Interpreter falló (%r); uso el motor nativo", exc)

        return self._interpret_native(instruction)

    def _interpret_native(self, instruction: str) -> ExecResult:
        """Motor nativo: el modelo propone un comando, nosotros lo filtramos."""
        from nova.brain.router import get_router

        system = (
            f"Eres el módulo de control de un {_OS} para el asistente Flux. "
            "Traduces la petición del usuario a UN comando de shell. "
            "Respondes SOLO con el comando, sin explicaciones, sin ```. "
            "Si la petición es destructiva o no se puede resolver con un "
            "comando, respondes exactamente: NO_SEGURO"
        )
        try:
            command = get_router().think(
                f"Petición: {instruction}", system=system, temperature=0.1).strip()
        except Exception as exc:
            return ExecResult(False, stderr=f"No pude consultar al modelo: {exc}")

        command = command.strip().strip("`").split("\n")[0].strip()
        if not command or command.upper().startswith("NO_SEGURO"):
            return ExecResult(False, blocked_reason=(
                "el modelo considera que la petición no es segura o no se "
                "resuelve con un comando"))

        _log.info("interpret: %r → %s", instruction[:80], redact(command)[:150])
        return self.run_shell(command)

    # ── Diagnóstico ───────────────────────────────────────────────────

    def stats(self) -> dict:
        with self._lock:
            running = len(self._processes)
        return {
            "os": _OS,
            "enabled": self._settings.enable_computer_control,
            "backend": self._settings.interpreter_backend,
            "running_processes": running,
            "workspace": str(self._settings.workspace_dir),
            "confirm_channel": self._confirm is not None,
        }


def _q(value: str) -> str:
    """Cita para shell, con la variante de Windows."""
    if _OS == "Windows":
        return f'"{value}"'
    import shlex
    return shlex.quote(str(value))


_controller: ComputerController | None = None
_controller_lock = threading.Lock()


def get_computer() -> ComputerController:
    global _controller
    if _controller is not None:
        return _controller
    with _controller_lock:
        if _controller is None:
            _controller = ComputerController()
    return _controller
