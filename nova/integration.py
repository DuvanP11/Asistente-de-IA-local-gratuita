"""
Cableado entre el Flux de siempre y el paquete modular.

Este archivo existe para que los cambios en `main.py` y `ui.py` sean cuatro
líneas envueltas en `try/except` en lugar de una reescritura. Toda la lógica
vive aquí; allí solo quedan los puntos de enganche.

Regla que gobierna el módulo: **si algo de aquí falla, Flux sigue como
siempre**. Cada función pública devuelve un valor seguro ante excepciones y
ninguna propaga nada hacia arriba. Por eso hay tantos `try`: no es
paranoia, es el contrato.

Puntos de enganche en main.py:
    1. install(ui)                      — tras crear la UI
    2. extend_tools(TOOL_DECLARATIONS)  — al construir la config de Gemini
    3. handle_tool(name, args)          — al principio de _execute_tool
    4. record_turn(role, texto)         — donde ya se llama a ui.write_log
    5. shutdown()                       — al apagar
"""

from __future__ import annotations

import atexit
import threading
from typing import Any

_installed = False
_install_lock = threading.Lock()
_ui = None


def _log():
    from nova.logging_setup import get_logger
    return get_logger("app")


# ──────────────────────────────────────────────────────────────────────
#  1. Instalación
# ──────────────────────────────────────────────────────────────────────

def install(ui: Any = None, *, warmup: bool = True) -> bool:
    """Arranca el Flux modular y lo conecta con la UI. Idempotente.

    Devuelve True si quedó activo. False significa que Flux funciona en modo
    clásico — sin memoria semántica ni persistencia — pero funciona.
    """
    global _installed, _ui

    with _install_lock:
        if _installed:
            return True
        try:
            from nova.logging_setup import install_global_excepthook
            install_global_excepthook()

            from nova.api.facade import get_nova
            nova = get_nova()

            _ui = ui
            if ui is not None:
                _wire_ui(nova, ui)

            report = nova.start(warmup=warmup)
            nova.begin_session()

            atexit.register(_atexit_shutdown)

            _installed = True
            _log().info("Integración modular instalada: %s", report)

            if ui is not None:
                _safe_ui_log(ui, f"SYS: Flux modular activa "
                                 f"({report.get('llm','?')}, memoria "
                                 f"{report.get('memory_backend','?')}).")
            return True
        except Exception as exc:
            print(f"[Flux] integración modular no disponible: {exc!r}")
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass
            return False


def is_installed() -> bool:
    return _installed


def _wire_ui(nova, ui) -> None:
    """Conecta los canales de confirmación y credenciales con la UI.

    Si la UI no ofrece diálogos (o falla), se usa la consola. Y si tampoco hay
    consola, las acciones peligrosas simplemente se niegan — que es el
    comportamiento seguro por defecto.
    """
    def confirm(reason: str, detail: str) -> bool:
        try:
            asker = getattr(ui, "ask_confirmation", None)
            if callable(asker):
                return bool(asker(reason, detail))
        except Exception as exc:
            _log().debug("diálogo de confirmación de la UI falló: %r", exc)

        try:
            import sys
            if sys.stdin is not None and sys.stdin.isatty():
                print(f"\n⚠️  Flux quiere hacer algo que {reason}:")
                print(f"    {detail[:500]}")
                return input("    ¿Lo autorizas? (s/N): ").strip().lower() in ("s", "si", "sí", "y")
        except Exception:
            pass
        return False

    def ask_credential(name: str, message: str):
        try:
            asker = getattr(ui, "ask_credential", None)
            if callable(asker):
                return asker(name, message)
        except Exception as exc:
            _log().debug("diálogo de credencial de la UI falló: %r", exc)
        return ("", "")

    nova.set_confirm_callback(confirm)
    nova.set_credential_prompt(ask_credential)


def _safe_ui_log(ui, message: str) -> None:
    try:
        writer = getattr(ui, "write_log", None)
        if callable(writer):
            writer(message)
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────
#  Visión: conectar los eventos de la cámara con la conversación
# ──────────────────────────────────────────────────────────────────────

def watch_camera(speak=None, ui=None) -> dict:
    """Enciende la cámara y hace que Flux reaccione a lo que ve.

    `speak(texto)` es opcional: si se pasa, Flux comenta en voz alta cuando
    reconoce a alguien. Sin él, los eventos solo se registran.

    No se llama sola en el arranque. Encender la cámara del usuario sin que
    lo haya pedido no es una función, es una cámara encendida sin permiso.
    """
    if not _installed:
        return {"ok": False, "error": "la integración modular no está activa"}
    try:
        from nova.api.facade import get_nova
        from nova.vision.camera import (
            get_camera, EVENT_PERSON_RECOGNIZED, EVENT_PERSON_UNKNOWN,
            EVENT_CAMERA_DISCONNECTED, EVENT_CAMERA_RECOVERED,
        )

        nova = get_nova()
        camara = get_camera()

        def _on_event(evento):
            texto = evento.describe()
            if ui is not None:
                _safe_ui_log(ui, f"VISION: {texto}")

            # A la memoria semántica van los reconocimientos, que son
            # información útil ("¿cuándo viste a X por última vez?"). Los
            # desconocidos y los fallos de cámara no: llenarían la memoria
            # de ruido sin aportar nada recuperable.
            if evento.kind == EVENT_PERSON_RECOGNIZED:
                nova.note(f"Vi a {evento.person} por la cámara",
                          source="vision", person=evento.person)

            if speak is None:
                return
            if evento.kind == EVENT_PERSON_RECOGNIZED:
                speak(f"[La cámara acaba de reconocer a {evento.person}. "
                      f"Salúdale con naturalidad si viene a cuento.]")
            elif evento.kind == EVENT_CAMERA_DISCONNECTED:
                speak("[Se perdió la cámara. Menciónalo solo si es relevante.]")
            elif evento.kind == EVENT_CAMERA_RECOVERED:
                speak("[La cámara volvió a funcionar. No hace falta anunciarlo.]")

        camara.on_event(_on_event)
        resultado = camara.start()
        if resultado.get("ok"):
            _log().info("Vigilancia por cámara activa")
        return resultado
    except Exception as exc:
        _log().error("watch_camera falló: %r", exc)
        return {"ok": False, "error": str(exc)}


def unwatch_camera() -> dict:
    """Apaga la cámara."""
    if not _installed:
        return {"ok": True}
    try:
        from nova.vision.camera import get_camera
        return get_camera().stop()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ──────────────────────────────────────────────────────────────────────
#  2. Tools
# ──────────────────────────────────────────────────────────────────────

def extend_tools(declarations: list) -> list:
    """Añade las tools de Flux a las que ya existen.

    Ante cualquier problema devuelve la lista original intacta: perder las
    tools nuevas es un inconveniente; perder las 29 originales sería romper
    a Flux entera.
    """
    try:
        if not _installed:
            return declarations
        from nova.api.tools import NOVA_TOOL_DECLARATIONS
        existing = {d.get("name") for d in declarations if isinstance(d, dict)}
        added = [d for d in NOVA_TOOL_DECLARATIONS if d["name"] not in existing]
        if added:
            _log().info("Tools añadidas: %s", [d["name"] for d in added])
        return list(declarations) + added
    except Exception as exc:
        print(f"[Flux] no pude añadir las tools modulares: {exc!r}")
        return declarations


def handle_tool(name: str, args: dict) -> str | None:
    """Atiende una tool `nova_*`. Devuelve None si no es suya.

    El None es lo que permite insertar esto al principio de `_execute_tool`
    sin alterar el flujo: si no es una tool de Flux, el `if` no entra y todo
    sigue igual que antes.
    """
    try:
        if not _installed or not name.startswith("nova_"):
            return None
        from nova.api.tools import NOVA_TOOL_NAMES, execute_nova_tool
        if name not in NOVA_TOOL_NAMES:
            return None
        return execute_nova_tool(name, args)
    except Exception as exc:
        _log().error("handle_tool(%s) falló: %r", name, exc)
        return f"La herramienta {name} falló: {exc}"


# ──────────────────────────────────────────────────────────────────────
#  3. Conversación y contexto
# ──────────────────────────────────────────────────────────────────────

def record_turn(role: str, text: str) -> None:
    """Registra un turno en SQLite y en la memoria semántica.

    `role` es "user" o "assistant". Se llama desde donde main.py ya escribe
    en el log de la UI, así que no añade ninguna llamada nueva al flujo.
    """
    if not _installed or not text or not text.strip():
        return
    try:
        from nova.api.facade import get_nova
        nova = get_nova()
        nova.session.add_message(role, text)

        # Solo se indexan los turnos con sustancia: llenar la memoria de
        # "sí", "vale" y "gracias" degrada todas las búsquedas posteriores.
        if len(text.strip()) >= 40:
            nova.note(f"{'Duvan' if role == 'user' else 'Flux'}: {text.strip()}",
                      source="conversation", role=role)
    except Exception as exc:
        _log().debug("record_turn falló: %r", exc)


def memory_context(query: str, max_chars: int = 900) -> str:
    """Memoria relevante para inyectar en el prompt del sistema."""
    if not _installed:
        return ""
    try:
        from nova.api.facade import get_nova
        return get_nova().memory_context(query, max_chars)
    except Exception as exc:
        _log().debug("memory_context falló: %r", exc)
        return ""


def checkpoint(label: str = "", payload: dict | None = None) -> None:
    if not _installed:
        return
    try:
        from nova.api.facade import get_nova
        get_nova().checkpoint(label, payload)
    except Exception as exc:
        _log().debug("checkpoint falló: %r", exc)


# ──────────────────────────────────────────────────────────────────────
#  4. Recuperación de sesión
# ──────────────────────────────────────────────────────────────────────

def pending_recovery() -> str:
    """Texto que Flux debe decir si hay una sesión anterior que retomar.

    Devuelve "" cuando no hay nada. El diseño es deliberado: no pregunta
    nada por sí misma, solo entrega la frase para que main.py la mande por
    el canal que ya usa para hablar. Así la pregunta suena como Flux, no
    como un cuadro de diálogo.
    """
    if not _installed:
        return ""

    partes: list[str] = []

    try:
        from nova.api.facade import get_nova
        nova = get_nova()
        session = nova.check_recovery()
        if session is not None:
            nova.state.set("pending_recovery_id", session.session_id,
                           important=True)
            _log().info("Sesión recuperable: %s", session.session_id)
            partes.append(
                f"[RECUPERACIÓN DE SESIÓN — dile esto al usuario con tus palabras, "
                f"en tu tono, y espera su respuesta]\n"
                f"{session.describe()}\n"
                f"Pregúntale si desea continuar la tarea anterior. "
                f"Si dice que sí, llama a nova_recall para recuperar el contexto "
                f"y retoma desde donde iba. Si dice que no, sigue con normalidad.\n"
            )
    except Exception as exc:
        _log().error("pending_recovery falló: %r", exc)

    # Un diseño 3D a medias se ofrece igual que una tarea a medias, y por el
    # mismo canal: el texto va al prompt del sistema y Flux lo dice con su
    # voz. Va aparte porque un proyecto de diseño sobrevive a la sesión — el
    # usuario puede haber cerrado Flux hace tres días y el diseño sigue ahí.
    try:
        partes.append(designer_recovery())
    except Exception as exc:
        _log().debug("recuperación del Designer omitida: %r", exc)

    return "\n".join(p for p in partes if p)


def designer_recovery() -> str:
    """Texto para ofrecer retomar un proyecto de diseño 3D. "" si no hay."""
    if not _installed:
        return ""
    try:
        from nova.settings import get_settings
        if not get_settings().enable_designer:
            return ""
        from nova.designer import get_designer
        return get_designer().resume_text()
    except Exception as exc:
        _log().debug("designer_recovery falló: %r", exc)
        return ""


def resume_confirmed(yes: bool) -> str:
    """Registra la respuesta del usuario a la pregunta de recuperación."""
    if not _installed:
        return ""
    try:
        from nova.api.facade import get_nova
        nova = get_nova()
        session_id = nova.state.get("pending_recovery_id")
        if not session_id:
            return ""
        nova.state.delete("pending_recovery_id")

        if not yes:
            nova.session.abandon(session_id, reason="el usuario no quiso continuar")
            return "De acuerdo, empezamos de cero."

        messages = nova.session.get_messages(session_id, limit=20)
        tasks = [t for t in nova.session.pending_tasks()
                 if t.get("session_id") == session_id]
        lines = ["[CONTEXTO RECUPERADO DE LA SESIÓN ANTERIOR]"]
        for task in tasks[:5]:
            lines.append(f"- Tarea pendiente: {task.get('goal','')} "
                         f"({int((task.get('progress') or 0) * 100)}% — "
                         f"{task.get('step','')})")
        for message in messages[-10:]:
            who = "Duvan" if message.get("role") == "user" else "Flux"
            lines.append(f"{who}: {message.get('content','')[:200]}")
        return "\n".join(lines)
    except Exception as exc:
        _log().error("resume_confirmed falló: %r", exc)
        return ""


# ──────────────────────────────────────────────────────────────────────
#  5. Cierre
# ──────────────────────────────────────────────────────────────────────

def shutdown(summary: str = "") -> None:
    """Cierre ordenado. Seguro de llamar varias veces."""
    global _installed
    if not _installed:
        return
    try:
        from nova.api.facade import get_nova
        get_nova().shutdown(summary)
    except Exception as exc:
        print(f"[Flux] cierre modular: {exc!r}")
    finally:
        _installed = False


def _atexit_shutdown() -> None:
    try:
        shutdown("cierre del proceso")
    except Exception:
        pass
