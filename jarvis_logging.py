"""
==========================================================
JARVIS_LOGGING.PY  —  Logger UTF-8 seguro para Windows
==========================================================

Este módulo arregla el bug de UnicodeEncodeError que crashea
el thread de JARVIS en Windows cuando intenta imprimir emojis
(🔌, ⚠️, ✅, 🔴, 🔄) en una consola que usa codec cp1252.

CAUSA RAÍZ:
  - PYTHONIOENCODING=utf-8 solo se aplica si Python detecta
    una consola real (tty).
  - Cuando el .bat usa `pythonw.exe` o cuando JARVIS se lanza
    desde el Wake-Listener (que usa CREATE_NO_WINDOW),
    sys.stdout cae al codec por defecto del sistema (cp1252
    en Windows ES), que NO soporta emojis fuera del BMP.
  - El print('\U0001f50c') lanza UnicodeEncodeError dentro del
    bloque de manejo de excepciones, mata el thread runner, y
    JARVIS se queda colgado sin que el usuario sepa por qué.

USO:
  Al inicio de main.py (línea 1), reemplazar:
      import asyncio
  por:
      from jarvis_logging import install_safe_stdio
      install_safe_stdio()
      import asyncio

  Luego, donde haya prints con emoji, dejar tal cual.
  Ahora funcionarán siempre.
"""

import io
import sys


def install_safe_stdio() -> None:
    """
    Fuerza sys.stdout/stderr a UTF-8 con errors='replace'.

    'replace' significa: si por alguna razón el flujo subyacente
    no soporta UTF-8, los emojis se reemplazan por '?' en vez
    de hacer crashear el programa. Es la opción correcta para
    logging: prefieres ver '? Connecting...' que perder el thread.

    También funciona cuando stdout es None (pythonw.exe sin consola):
    en ese caso lo reemplaza por un sink que descarta los bytes,
    en lugar de explotar al primer print.
    """
    for stream_name in ("stdout", "stderr"):
        original = getattr(sys, stream_name, None)

        # Caso 1: pythonw sin consola → stdout es None
        if original is None:
            # /dev/null estilo: descarta todo lo escrito, no falla
            setattr(sys, stream_name, _NullStream())
            continue

        # Caso 2: stdout existe pero su buffer no es UTF-8
        # Lo envolvemos en un TextIOWrapper UTF-8 con replace
        try:
            buffer = getattr(original, "buffer", None)
            if buffer is None:
                # Algunos streams no exponen .buffer (ej. IDLE).
                # En ese caso reconfiguramos el stream existente.
                if hasattr(original, "reconfigure"):
                    original.reconfigure(encoding="utf-8", errors="replace")
                continue

            wrapped = io.TextIOWrapper(
                buffer,
                encoding="utf-8",
                errors="replace",
                line_buffering=True,  # flush por línea, útil para logs
            )
            setattr(sys, stream_name, wrapped)
        except Exception:
            # Si todo falla, al menos no hacemos peor el problema.
            # Dejamos el stream original y aceptamos que algunos
            # emojis se perderán, pero el programa no crashea.
            pass


class _NullStream:
    """Stream silencioso para cuando no hay consola (pythonw.exe)."""

    encoding = "utf-8"
    errors = "replace"

    def write(self, _data: str) -> int:
        return 0

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False


if __name__ == "__main__":
    # Smoke test: si ejecutas este archivo directamente,
    # debería imprimir emojis sin crashear en cualquier shell.
    install_safe_stdio()
    print("Test UTF-8: 🔌 ⚠️ ✅ 🔴 🔄 funciona.")
