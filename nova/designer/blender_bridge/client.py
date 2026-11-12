"""
Lado Nova del puente con Blender: arrancarlo, hablarle y cerrarlo.

La sesión de Blender **se mantiene abierta** entre comandos, que es lo que
pedía la etapa 3. Abrir Blender cuesta entre tres y ocho segundos y perder la
escena entre órdenes convertiría «gíralo 45 grados» en «espera, que lo abro
otra vez y vuelvo a importar». Así que el proceso vive mientras dure el
diseño, y Nova solo le manda acciones.

Contrato: `send(accion, params)` devuelve el dict que respondió Blender, con
`ok` booleano. Nunca lanza por un fallo del otro lado — lanza `BridgeError`
solo cuando el puente en sí no está disponible, que es una situación distinta
y se cuenta distinto al usuario.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("blender")


class BridgeError(Exception):
    """No hay puente con Blender, o se cayó."""


class BlenderBridge:
    """Un proceso de Blender con el servidor de Nova dentro."""

    def __init__(self):
        self._process: subprocess.Popen | None = None
        self._token = ""
        self._lock = threading.RLock()
        self._launched_by_us = False

    # ── Configuración ─────────────────────────────────────────────────

    @property
    def _settings(self):
        from nova.settings import get_settings
        return get_settings()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._settings.blender_port}"

    def _script_path(self) -> Path:
        return Path(__file__).resolve().parent / "addon_server.py"

    def _executable(self) -> Path:
        """Ruta al binario de Blender, con los sitios habituales de macOS."""
        configurado = self._settings.blender_path
        if configurado:
            ruta = Path(configurado).expanduser()
            if ruta.exists():
                return ruta

        candidatos = [
            Path("/Applications/Blender.app/Contents/MacOS/Blender"),
            Path.home() / "Applications/Blender.app/Contents/MacOS/Blender",
            Path("/usr/local/bin/blender"),
            Path("/opt/homebrew/bin/blender"),
        ]
        for candidato in candidatos:
            if candidato.exists():
                return candidato

        from shutil import which
        encontrado = which("blender")
        if encontrado:
            return Path(encontrado)

        raise BridgeError(
            "no encuentro Blender. Instálalo desde blender.org o pon la ruta "
            "en BLENDER_PATH dentro de .env")

    # ── Estado ────────────────────────────────────────────────────────

    # ── Token persistido ──────────────────────────────────────────────
    #
    # El token vive en un archivo y no solo en memoria porque Blender
    # sobrevive a Nova: si el usuario reinicia el asistente con Blender
    # abierto, la sesión de diseño debe poder retomarse — que es justo lo que
    # pide la etapa 3. Sin esto, un Nova nuevo se encontraba un puente vivo
    # cuyo token no conocía y no podía ni usarlo ni cerrarlo.

    def _token_file(self) -> Path:
        from nova.designer import paths
        return paths.designer_root() / "bridge.json"

    def _save_token(self, pid: int) -> None:
        import json
        try:
            destino = self._token_file()
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text(json.dumps({
                "token": self._token,
                "pid": pid,
                "port": self._settings.blender_port,
                "started_at": time.time(),
            }), encoding="utf-8")
            destino.chmod(0o600)     # el token da control sobre la escena
        except Exception as exc:
            _log.debug("no pude guardar el token del puente: %r", exc)

    def _load_token(self) -> dict | None:
        import json
        try:
            archivo = self._token_file()
            if not archivo.exists():
                return None
            datos = json.loads(archivo.read_text(encoding="utf-8"))
            if int(datos.get("port", 0)) != self._settings.blender_port:
                return None        # es de otra configuración, no sirve
            return datos
        except Exception:
            return None

    def _forget_token(self) -> None:
        self._token = ""
        try:
            self._token_file().unlink(missing_ok=True)
        except Exception:
            pass

    def _adopt_running(self) -> bool:
        """Intenta hablar con un puente que ya estaba abierto.

        Devuelve True si se adoptó la sesión. Es lo que permite reiniciar Nova
        sin perder la escena de Blender.
        """
        datos = self._load_token()
        if not datos or not datos.get("token"):
            return False
        anterior, self._token = self._token, datos["token"]
        try:
            respuesta = self.send("ping", {}, timeout=10, autostart=False)
            if respuesta.get("ok"):
                self._launched_by_us = False
                _log.info("Reutilizo la sesión de Blender que ya estaba abierta")
                return True
        except Exception as exc:
            _log.debug("no pude adoptar el puente existente: %r", exc)
        self._token = anterior
        return False

    def health(self, timeout: float = 2.0) -> bool:
        """¿Hay un puente NUESTRO vivo escuchando?

        Se comprueba la firma del servicio, no solo que algo responda 200: en
        ese puerto podría haber cualquier otro programa, y tratarlo como
        Blender daría errores incomprensibles más adelante.
        """
        import requests
        try:
            response = requests.get(f"{self.base_url}/health", timeout=timeout)
            if response.status_code != 200:
                return False
            return response.json().get("service") == "nova-blender-bridge"
        except Exception:
            return False

    def port_taken_by_other(self, timeout: float = 1.5) -> bool:
        """¿Hay algo que NO es nuestro puente ocupando el puerto?"""
        import socket
        try:
            with socket.create_connection(("127.0.0.1",
                                           self._settings.blender_port),
                                          timeout=timeout):
                pass
        except Exception:
            return False           # nadie escucha: el puerto está libre
        return not self.health(timeout=timeout)

    @property
    def running(self) -> bool:
        if self._process is not None and self._process.poll() is None:
            return True
        # Puede haber un Blender con el puente que no arrancamos nosotros (por
        # ejemplo, tras reiniciar Nova sin cerrar Blender). Cuenta igual.
        return self.health(timeout=1.0)

    def stats(self) -> dict:
        return {
            "running": self.running,
            "url": self.base_url,
            "nuestro_proceso": bool(self._process and self._process.poll() is None),
            "pid": self._process.pid if self._process else None,
            "blender": str(self._try_executable()),
        }

    def _try_executable(self) -> str:
        try:
            return str(self._executable())
        except BridgeError:
            return "no encontrado"

    # ── Ciclo de vida ─────────────────────────────────────────────────

    def start(self, *, headless: bool = False, wait: float = 60.0,
              blend_file: str | None = None) -> dict:
        """Abre Blender con el puente dentro. Idempotente."""
        with self._lock:
            if self.running:
                # Vivo: o es nuestro (ya tenemos token) o quedó de una
                # ejecución anterior y hay que adoptarlo.
                if self._token or self._adopt_running():
                    return {"ok": True, "already_running": True,
                            "url": self.base_url}
                raise BridgeError(
                    f"hay un puente en el puerto {self._settings.blender_port} "
                    f"cuyo token no tengo. Cierra ese Blender, o cambia "
                    f"BLENDER_PORT en .env.")

            if self.port_taken_by_other():
                raise BridgeError(
                    f"el puerto {self._settings.blender_port} ya está ocupado "
                    f"por otro programa. Cambia BLENDER_PORT en .env.")

            ejecutable = self._executable()
            script = self._script_path()
            if not script.exists():
                raise BridgeError(f"falta el servidor del puente: {script}")

            from nova.designer import paths
            paths.ensure_dirs()
            workspace = str(paths.designer_root())

            self._token = secrets.token_urlsafe(24)

            comando = [str(ejecutable)]
            if headless:
                comando.append("-b")
            if blend_file and Path(blend_file).exists():
                comando.append(str(blend_file))
            comando += ["--python", str(script), "--",
                        "--port", str(self._settings.blender_port),
                        "--host", "127.0.0.1",
                        "--workspace", workspace]

            entorno = dict(os.environ)
            entorno["NOVA_BRIDGE_TOKEN"] = self._token

            log_path = self._settings.logs_dir / "blender_stdout.log"
            try:
                salida = open(log_path, "ab")
            except Exception:
                salida = subprocess.DEVNULL

            _log.info("Abriendo Blender (%s)…", "sin ventana" if headless else "con ventana")
            self._process = subprocess.Popen(
                comando, stdout=salida, stderr=subprocess.STDOUT,
                start_new_session=True, env=entorno,
            )
            self._launched_by_us = True

        limite = time.time() + wait
        while time.time() < limite:
            if self._process.poll() is not None:
                raise BridgeError(
                    f"Blender se cerró al arrancar (código "
                    f"{self._process.returncode}). Mira {log_path}")
            if self.health(timeout=1.5):
                _log.info("Puente con Blender listo en %s", self.base_url)
                self._save_token(self._process.pid)
                return {"ok": True, "url": self.base_url,
                        "pid": self._process.pid}
            time.sleep(0.7)

        raise BridgeError(
            f"Blender no levantó el puente en {int(wait)}s. Mira {log_path}")

    def ensure(self, **kwargs) -> None:
        """Arranca —o adopta— el puente. El atajo que usan todos los comandos.

        La condición incluye «no tengo token» y no solo «no está corriendo»:
        tras reiniciar Nova con Blender abierto, el puente está vivo pero este
        proceso aún no sabe hablarle. `start()` es quien resuelve ese caso
        leyendo el token del archivo.
        """
        if not self.running or not self._token:
            self.start(**kwargs)

    def stop(self, *, force: bool = False) -> dict:
        """Cierra Blender.

        Por defecto solo cierra el que abrimos nosotros: si el usuario tenía
        Blender abierto con su trabajo, cerrárselo porque Nova se apaga sería
        una forma rápida de que le perdiera el respeto al asistente.
        """
        with self._lock:
            process = self._process
            self._process = None

        # Sin proceso propio: puede haber uno adoptado (Nova se reinició con
        # Blender abierto). Con `force` se le pide que cierre; sin `force` se
        # deja en paz, que es lo correcto al apagar Nova.
        if process is None or process.poll() is not None:
            if force and self.health(timeout=1.0) and self._token:
                try:
                    self.send("shutdown", {}, timeout=10, autostart=False)
                except Exception as exc:
                    _log.debug("cierre del puente adoptado: %r", exc)
            self._forget_token()
            return {"ok": True, "note": "no había proceso nuestro"}

        try:
            self.send("shutdown", {}, timeout=10, autostart=False)
            try:
                process.wait(timeout=15)
                _log.info("Blender cerrado ordenadamente")
                self._forget_token()
                return {"ok": True}
            except subprocess.TimeoutExpired:
                pass
        except Exception as exc:
            _log.debug("cierre ordenado falló: %r", exc)

        try:
            process.terminate()
            process.wait(timeout=10)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        self._forget_token()
        _log.info("Blender cerrado")
        return {"ok": True, "forced": True}

    # ── Comandos ──────────────────────────────────────────────────────

    def send(self, action: str, params: dict | None = None,
             timeout: float = 300.0, *, autostart: bool = True) -> dict:
        """Manda una acción a Blender y devuelve su respuesta."""
        import requests

        if autostart:
            self.ensure()
        elif not self.running:
            raise BridgeError("Blender no está abierto")

        if not self._token:
            # Sin token no hay conversación posible. `start()` ya intenta
            # adoptar la sesión existente; si llegamos aquí sin token es que
            # tampoco pudo, y reintentar en bucle solo generaría ruido.
            raise BridgeError(
                "no tengo el token del puente con Blender. Cierra Blender y "
                "vuelve a pedirme que lo abra.")

        try:
            response = requests.post(
                self.base_url,
                json={"action": action, "params": params or {}, "timeout": timeout},
                headers={"X-Nova-Token": self._token},
                timeout=timeout + 15,
            )
        except requests.exceptions.ConnectionError:
            raise BridgeError("se perdió la conexión con Blender")
        except requests.exceptions.Timeout:
            raise BridgeError(f"Blender no respondió en {int(timeout)}s")

        if response.status_code == 401:
            raise BridgeError("Blender rechazó el token del puente")

        try:
            datos = response.json()
        except Exception:
            raise BridgeError(f"Blender respondió algo ilegible: {response.text[:200]}")

        if not datos.get("ok"):
            _log.warning("acción %s falló: %s", action, datos.get("error", "?"))
        return datos


_bridge: BlenderBridge | None = None
_bridge_lock = threading.Lock()


def get_bridge() -> BlenderBridge:
    """Puente único del proceso."""
    global _bridge
    if _bridge is not None:
        return _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = BlenderBridge()
    return _bridge
