"""
Quién genera las imágenes: detección y arranque del backend.

Orden de preferencia, y el porqué de cada paso:

1. **Un WebUI que ya esté corriendo** (`SD_API`, por defecto el 7860 de
   AUTOMATIC1111). Si el usuario tiene su A1111 abierto con sus modelos, sus
   LoRAs y sus ajustes, esa instalación gana siempre: es la suya.
2. **El servidor propio de Nova**, arrancado bajo demanda en el 7861 con el
   intérprete del Designer. Es lo que hace que la etapa 1 funcione en un
   equipo recién instalado.
3. **Nada**, y entonces se dice con claridad qué falta y cómo arreglarlo, en
   vez de un traceback.

El servidor propio se arranca **perezosamente** — al primer concepto, no al
importar el módulo ni al arrancar Nova. Levantarlo cuesta ~1 s y no carga el
modelo hasta que se le pide algo, pero aun así no se hace hasta que hace
falta: Nova puede pasar una sesión entera sin generar una sola imagen.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from nova.logging_setup import get_logger
from nova.designer.concept.client import ConceptClient, ConceptError

_log = get_logger("concept")

_process: subprocess.Popen | None = None
_lock = threading.RLock()
_client: ConceptClient | None = None


def _settings():
    from nova.settings import get_settings
    return get_settings()


def _server_script() -> Path:
    return Path(__file__).resolve().parent.parent / "backends" / "sd_server.py"


def status() -> dict:
    """Qué backend hay disponible, sin arrancar nada."""
    s = _settings()
    info: dict = {
        "enabled": s.enable_designer,
        "externo": s.designer_sd_api,
        "propio": f"http://127.0.0.1:{s.designer_sd_port}",
        "python": s.designer_python,
        "modelo": s.designer_sd_model,
        "proceso_propio": bool(_process and _process.poll() is None),
    }
    externo = ConceptClient(s.designer_sd_api).ping(timeout=1.5)
    propio = ConceptClient(f"http://127.0.0.1:{s.designer_sd_port}").ping(timeout=1.5)
    info["activo"] = externo or propio
    info["cual"] = "externo" if externo else ("propio" if propio else "ninguno")
    return info


def get_client(*, autostart: bool = True, wait: float = 90.0) -> ConceptClient:
    """Devuelve un cliente contra un backend que responde. O lanza."""
    global _client

    s = _settings()
    if not s.enable_designer:
        raise ConceptError("el módulo Designer está desactivado (ENABLE_DESIGNER=false)")

    # 1. WebUI externo del usuario.
    externo = ConceptClient(s.designer_sd_api, timeout=s.designer_sd_timeout)
    if externo.ping(timeout=2.0):
        _log.debug("uso el WebUI externo en %s", s.designer_sd_api)
        return externo

    # 2. Servidor propio, si ya está en pie.
    propio = ConceptClient(f"http://127.0.0.1:{s.designer_sd_port}",
                           timeout=s.designer_sd_timeout)
    if propio.ping(timeout=2.0):
        _client = propio
        return propio

    if not autostart or not s.designer_autostart_sd:
        raise ConceptError(
            f"no hay generador de imágenes. Arranca tu WebUI en "
            f"{s.designer_sd_api} o pon DESIGNER_AUTOSTART_SD=true.")

    # 3. Arrancarlo.
    start_server(wait=wait)
    if propio.ping(timeout=3.0):
        _client = propio
        return propio
    raise ConceptError("arranqué el generador de imágenes pero no responde")


def start_server(wait: float = 90.0) -> dict:
    """Arranca el servidor propio de conceptos en segundo plano."""
    global _process

    s = _settings()
    with _lock:
        if _process is not None and _process.poll() is None:
            return {"ok": True, "already_running": True}

        interprete = Path(s.designer_python).expanduser()
        modelo = Path(s.designer_sd_model).expanduser()
        script = _server_script()

        if not interprete.exists():
            raise ConceptError(
                f"no encuentro el intérprete del Designer en {interprete}. "
                f"Ejecuta scripts/install_designer.sh o ajusta DESIGNER_PYTHON.")
        if not modelo.exists():
            raise ConceptError(
                f"no encuentro el checkpoint en {modelo}. "
                f"Descárgalo con scripts/install_designer.sh o ajusta "
                f"DESIGNER_SD_MODEL.")
        if not script.exists():
            raise ConceptError(f"falta el servidor de conceptos: {script}")

        log_path = s.logs_dir / "sd_server.log"
        try:
            log_file = open(log_path, "ab")
        except Exception:
            log_file = subprocess.DEVNULL

        _log.info("Arrancando el servidor de conceptos en el puerto %d",
                  s.designer_sd_port)
        _process = subprocess.Popen(
            [str(interprete), str(script),
             "--model", str(modelo),
             "--host", "127.0.0.1",
             "--port", str(s.designer_sd_port)],
            stdout=log_file, stderr=subprocess.STDOUT,
            # start_new_session: que no muera si alguien manda Ctrl-C al
            # terminal de Nova, y que el cierre lo controle `stop_server`.
            start_new_session=True,
        )

    cliente = ConceptClient(f"http://127.0.0.1:{s.designer_sd_port}")
    limite = time.time() + wait
    while time.time() < limite:
        if _process.poll() is not None:
            raise ConceptError(
                f"el servidor de conceptos se cerró solo (código "
                f"{_process.returncode}). Mira {log_path}")
        if cliente.ping(timeout=2.0):
            _log.info("Servidor de conceptos listo")
            _save_pid(_process.pid)
            return {"ok": True, "url": cliente.base_url, "pid": _process.pid}
        time.sleep(1.0)

    raise ConceptError(
        f"el servidor de conceptos no arrancó en {int(wait)}s. Mira {log_path}")


def _pid_file():
    from nova.designer import paths
    return paths.designer_root() / "sd_server.json"


def _save_pid(pid: int) -> None:
    """Deja el PID en disco para poder pararlo desde otro proceso.

    Hace falta porque `start_designer.sh` arranca el servidor desde un Python
    que termina en seguida: sin esto, el servidor quedaba huérfano con 4 GB en
    memoria y `--stop` no tenía forma de encontrarlo.
    """
    import json
    try:
        destino = _pid_file()
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(json.dumps({
            "pid": pid, "port": _settings().designer_sd_port,
            "started_at": time.time()}), encoding="utf-8")
    except Exception as exc:
        _log.debug("no pude guardar el pid del servidor: %r", exc)


def _orphan_pid() -> int | None:
    """PID de un servidor que dejamos vivo en otra ejecución, si sigue ahí."""
    import json
    import os
    try:
        archivo = _pid_file()
        if not archivo.exists():
            return None
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        if int(datos.get("port", 0)) != _settings().designer_sd_port:
            return None
        pid = int(datos.get("pid", 0))
        if pid <= 0:
            return None
        os.kill(pid, 0)          # señal 0: solo comprueba que existe
        return pid
    except Exception:
        return None


def stop_server() -> dict:
    """Para el servidor propio, aunque lo arrancara otra ejecución."""
    global _process, _client
    import os
    with _lock:
        process = _process
        _process = None
        _client = None

    if process is None or process.poll() is not None:
        huerfano = _orphan_pid()
        if huerfano is not None:
            try:
                os.kill(huerfano, 15)
                _log.info("Servidor de conceptos huérfano (pid %d) detenido",
                          huerfano)
                _pid_file().unlink(missing_ok=True)
                return {"ok": True, "pid": huerfano, "orphan": True}
            except Exception as exc:
                return {"ok": False, "error": f"no pude pararlo: {exc}"}
        return {"ok": True, "note": "no estaba arrancado"}

    try:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # Un proceso con 4 GB de pesos cargados puede tardar en morir;
            # pasados 10 s se le fuerza para no dejarlo colgado ocupando RAM.
            _log.warning("el servidor de conceptos no cerró; lo fuerzo")
            process.kill()
            process.wait(timeout=5)
        _log.info("Servidor de conceptos detenido")
        return {"ok": True}
    except Exception as exc:
        _log.error("no pude parar el servidor de conceptos: %r", exc)
        return {"ok": False, "error": str(exc)}
