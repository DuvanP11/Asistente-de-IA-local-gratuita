"""
Logging estructurado con rotación automática, por canal.

Problema que resuelve: hoy Nova depende de `print()` con emojis. Cuando algo
falla en un hilo de fondo (mic, dashboard, iniciativa) el rastro se pierde en
cuanto se cierra la terminal, y no hay forma de saber qué pasó ayer.

Canales (uno por archivo, como pidió el pliego):
    logs/app.log          — ciclo de vida, fachada, persistencia
    logs/browser.log      — Playwright
    logs/interpreter.log  — ejecución de código y comandos
    logs/memory.log       — memoria semántica y checkpoints

Cada canal rota a los 5 MB y guarda 5 archivos históricos. Los mensajes
también salen por consola para no perder la experiencia actual de ver a Nova
trabajar en vivo.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import threading
from pathlib import Path

_configured: dict[str, logging.Logger] = {}
_lock = threading.Lock()

CHANNELS = {
    "app": "app.log",
    "browser": "browser.log",
    "interpreter": "interpreter.log",
    # El pliego pedía computer.log; es el mismo canal que interpreter.log, así
    # que se registra con los dos nombres apuntando al mismo archivo en vez de
    # duplicar la escritura. `get_logger("computer")` funciona igual.
    "computer": "interpreter.log",
    "memory": "memory.log",
    "vision": "vision.log",
    # Diseño 3D. Cuatro canales porque los cuatro fallan por motivos
    # distintos: el bridge de Blender por el socket, Stable Diffusion por la
    # API, TripoSR por el subproceso, y el resto del módulo por lo suyo.
    # Mezclarlos haría ilegible el archivo justo cuando hay que leerlo.
    "designer": "designer.log",
    "blender": "blender.log",
    "concept": "concept.log",
    "image3d": "image3d.log",
}

_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(threadName)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


class _SafeStreamHandler(logging.StreamHandler):
    """StreamHandler que jamás tumba al programa por un error de consola.

    En macOS empaquetado y en Windows con pythonw, sys.stderr puede ser None
    o tener un codec que no admite emojis. Un log nunca debe ser la causa de
    una caída, así que aquí se traga cualquier fallo de escritura.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if self.stream is None:
                return
            super().emit(record)
        except Exception:
            pass


def _resolve_logs_dir() -> Path:
    try:
        from nova.settings import get_settings
        return get_settings().logs_dir
    except Exception:
        return Path(__file__).resolve().parent.parent / "logs"


def get_logger(channel: str = "app") -> logging.Logger:
    """Devuelve el logger del canal, configurándolo la primera vez.

    Idempotente y seguro entre hilos: llamarlo en cada función es barato y
    no duplica handlers (el bug clásico que multiplica cada línea por N).
    """
    channel = channel if channel in CHANNELS else "app"
    cached = _configured.get(channel)
    if cached is not None:
        return cached

    with _lock:
        cached = _configured.get(channel)
        if cached is not None:
            return cached

        logger = logging.getLogger(f"nova.{channel}")
        logger.propagate = False        # sin esto, cada mensaje sale duplicado

        try:
            from nova.settings import get_settings
            s = get_settings()
            level = getattr(logging, s.log_level, logging.INFO)
            max_bytes, backups = s.log_max_bytes, s.log_backup_count
        except Exception:
            level, max_bytes, backups = logging.INFO, 5 * 1024 * 1024, 5

        logger.setLevel(level)

        if not logger.handlers:
            formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

            logs_dir = _resolve_logs_dir()
            try:
                logs_dir.mkdir(parents=True, exist_ok=True)
                file_handler = logging.handlers.RotatingFileHandler(
                    logs_dir / CHANNELS[channel],
                    maxBytes=max_bytes,
                    backupCount=backups,
                    encoding="utf-8",
                    delay=True,   # no crea el archivo hasta el primer mensaje
                )
                file_handler.setFormatter(formatter)
                logger.addHandler(file_handler)
            except Exception as exc:
                print(f"[Nova/logging] sin archivo de log para {channel}: {exc!r}")

            console = _SafeStreamHandler(stream=sys.stdout)
            console.setFormatter(logging.Formatter("[Nova/%(name)s] %(message)s"))
            console.setLevel(max(level, logging.INFO))
            logger.addHandler(console)

        _configured[channel] = logger
        return logger


def log_exception(channel: str, message: str, exc: BaseException) -> None:
    """Registra una excepción con traza completa.

    Existe para sustituir el antipatrón `except Exception: pass` que aparece
    en varios puntos del proyecto: ahora el fallo se sigue tragando (Nova no
    se cae) pero queda escrito con su traza en el log del canal.
    """
    try:
        get_logger(channel).error("%s: %r", message, exc, exc_info=True)
    except Exception:
        print(f"[Nova/{channel}] {message}: {exc!r}")


def install_global_excepthook() -> None:
    """Captura excepciones no manejadas, incluidas las de hilos.

    Antes, una excepción en un hilo daemon mataba ese hilo en silencio y Nova
    quedaba a medio funcionar sin señal alguna. Ahora queda en app.log.
    """
    logger = get_logger("app")

    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("Excepción no manejada", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_hook(args):
        if issubclass(args.exc_type, KeyboardInterrupt):
            return
        logger.critical(
            "Excepción no manejada en hilo %s",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    try:
        sys.excepthook = _hook
        threading.excepthook = _thread_hook
    except Exception as exc:
        print(f"[Nova/logging] no pude instalar excepthook: {exc!r}")
