"""
Fachada de Nova: un objeto que reúne todas las capacidades nuevas.

Es la única clase que el código existente necesita conocer. Cada subsistema
se construye **al primer uso**, no al crear la fachada: `get_nova()` cuesta
microsegundos y no abre ni el navegador ni la base de datos ni carga el
modelo. Eso importa porque `main.py` la instancia durante el arranque, y ahí
cualquier segundo extra es un segundo de retraso antes de que Nova salude.

Contrato de errores: los métodos de la fachada **devuelven texto**, no lanzan.
Quien la llama suele ser una tool de voz que necesita algo que decir en alto;
un traceback ahí sería silencio y una sesión rota.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from nova.logging_setup import get_logger

_log = get_logger("app")


class Nova:
    """Punto de entrada único a las capacidades modulares."""

    def __init__(self):
        from nova.settings import get_settings
        self.settings = get_settings()
        self._lock = threading.RLock()
        self._started = False
        self._start_time = 0.0
        self._confirm_callback: Callable | None = None
        self._session_id: str | None = None

    # ── Arranque y cierre ─────────────────────────────────────────────

    def start(self, *, warmup: bool = False) -> dict:
        """Levanta lo imprescindible. Idempotente y tolerante a fallos.

        Devuelve un informe de qué quedó activo, para poder enseñarlo en el
        log de arranque y en `doctor()`.
        """
        with self._lock:
            if self._started:
                return self.status()

            self._start_time = time.time()
            report: dict[str, Any] = {}

            # 1. Base de datos y limpieza de restos de ejecuciones anteriores.
            try:
                from nova.persistence.db import get_db
                from nova.persistence.session import get_session_manager
                database = get_db()
                report["db_version"] = database.current_version()
                manager = get_session_manager()
                report["orphan_sessions_closed"] = manager.mark_orphans()
                report["temp_files_cleaned"] = manager.cleanup_temp_files()
            except Exception as exc:
                _log.error("persistencia no arrancó: %r", exc)
                report["db_error"] = str(exc)

            # 2. Estado con autoguardado.
            try:
                from nova.persistence.state_store import get_state
                get_state()
                report["autosave"] = self.settings.enable_autosave
            except Exception as exc:
                _log.error("estado no arrancó: %r", exc)

            # 3. Memoria semántica (indexado inicial en segundo plano: leer
            #    y vectorizar la memoria entera puede tardar y no debe
            #    retrasar el saludo de Nova).
            if self.settings.enable_memory:
                try:
                    from nova.memory.semantic import get_semantic_memory
                    memory = get_semantic_memory()
                    report["memory_backend"] = memory.backend

                    def _reindex():
                        try:
                            from nova.memory.bridge import reindex_all
                            reindex_all()
                        except Exception as exc:
                            _log.debug("reindexado en segundo plano: %r", exc)

                    threading.Thread(target=_reindex, name="nova-reindex",
                                     daemon=True).start()
                except Exception as exc:
                    _log.error("memoria semántica no arrancó: %r", exc)

            # 4. Cerebro: solo se comprueba, no se carga.
            try:
                from nova.brain.router import get_router
                status = get_router().status()
                report["llm"] = status.get("effective", "?")
                report["ollama_available"] = status.get("ollama_available", False)
                if warmup and status.get("ollama_available"):
                    def _warm():
                        try:
                            from nova.brain.ollama_client import get_ollama
                            get_ollama().warmup()
                        except Exception as exc:
                            _log.debug("precarga: %r", exc)
                    threading.Thread(target=_warm, name="nova-warmup",
                                     daemon=True).start()
            except Exception as exc:
                _log.error("router no arrancó: %r", exc)

            # 5. Visión: solo se indexa la biblioteca de rostros, no se abre
            #    la cámara. Encenderla al arrancar sería intrusivo y además
            #    el indicador se quedaría fijo sin que nadie lo haya pedido.
            if self.settings.enable_vision:
                def _sync_faces():
                    try:
                        from nova.vision.faces import get_recognizer
                        resultado = get_recognizer().sync_library()
                        if resultado.get("images"):
                            _log.info("Rostros indexados: %s", resultado)
                    except Exception as exc:
                        _log.debug("indexado de rostros omitido: %r", exc)

                threading.Thread(target=_sync_faces, name="nova-faces",
                                 daemon=True).start()
                report["vision"] = True

            # 6. API local, si se pidió explícitamente.
            if self.settings.enable_api:
                try:
                    from nova.api.server import start_api
                    api = start_api()
                    report["api"] = api.get("url", "") if api.get("ok") else api.get("error")
                except Exception as exc:
                    _log.error("la API local no arrancó: %r", exc)
                    report["api"] = f"error: {exc}"

            self._started = True
            _log.info("Nova modular lista: %s", report)
            return report

    def shutdown(self, summary: str = "") -> None:
        """Cierre ordenado: vuelca estado, cierra sesión y suelta recursos."""
        _log.info("Cerrando Nova modular…")
        for step, action in (
            ("estado", lambda: __import__(
                "nova.persistence.state_store", fromlist=["get_state"]
            ).get_state().stop(final_flush=True)),
            ("sesión", lambda: self.session.close_session(summary)),
            # La cámara va antes que el resto: en macOS, no soltarla deja el
            # indicador verde encendido y bloquea a las demás aplicaciones.
            ("cámara", lambda: __import__(
                "nova.vision.camera", fromlist=["get_camera"]
            ).get_camera().stop()),
            ("api", lambda: __import__(
                "nova.api.server", fromlist=["stop_api"]
            ).stop_api()),
            # El Designer va antes que el navegador y los procesos: cierra su
            # cola y el servidor de conceptos, que son subprocesos con
            # gigabytes cargados. A Blender no lo toca si lo abrió el usuario.
            ("designer", lambda: __import__(
                "nova.designer.facade", fromlist=["get_designer"]
            ).get_designer().shutdown()),
            ("navegador", lambda: __import__(
                "nova.browser.manager", fromlist=["close_all_browsers"]
            ).close_all_browsers()),
            ("procesos", lambda: self.computer.kill_all()),
            ("credenciales", lambda: self.credentials.clear()),
            ("temporales", lambda: self.session.cleanup_temp_files()),
        ):
            try:
                action()
            except Exception as exc:
                _log.debug("cierre de %s: %r", step, exc)
        self._started = False

    # ── Subsistemas (perezosos) ───────────────────────────────────────

    @property
    def brain(self):
        from nova.brain.router import get_router
        return get_router()

    @property
    def ollama(self):
        from nova.brain.ollama_client import get_ollama
        return get_ollama()

    @property
    def state(self):
        from nova.persistence.state_store import get_state
        return get_state()

    @property
    def session(self):
        from nova.persistence.session import get_session_manager
        return get_session_manager()

    @property
    def db(self):
        from nova.persistence.db import get_db
        return get_db()

    @property
    def semantic(self):
        from nova.memory.semantic import get_semantic_memory
        return get_semantic_memory()

    @property
    def computer(self):
        from nova.computer.executor import get_computer
        controller = get_computer()
        if self._confirm_callback is not None:
            controller.set_confirm_callback(self._confirm_callback)
        return controller

    @property
    def credentials(self):
        from nova.credentials.vault import get_vault
        return get_vault()

    @property
    def code(self):
        from nova.workflows.code_loop import get_code_loop
        return get_code_loop()

    @property
    def reports(self):
        from nova.workflows.reports import get_reports
        return get_reports()

    def browser(self, profile: str = "default"):
        from nova.browser.manager import get_browser
        return get_browser(profile)

    @property
    def vision(self):
        from nova.vision.faces import get_recognizer
        return get_recognizer()

    @property
    def camera(self):
        from nova.vision.camera import get_camera
        return get_camera()

    @property
    def designer(self):
        """Diseño 3D. Import perezoso: no abre Blender ni carga nada."""
        from nova.designer.facade import get_designer
        return get_designer()

    # ── Canales con la UI ─────────────────────────────────────────────

    def set_confirm_callback(self, callback: Callable[[str, str], bool]) -> None:
        """Registra quién confirma las acciones peligrosas (la UI de Nova)."""
        self._confirm_callback = callback
        try:
            from nova.computer.executor import get_computer
            get_computer().set_confirm_callback(callback)
        except Exception as exc:
            _log.debug("no pude instalar el canal de confirmación: %r", exc)

    def set_credential_prompt(self, callback: Callable[[str, str], tuple]) -> None:
        try:
            self.credentials.set_prompt_callback(callback)
        except Exception as exc:
            _log.debug("no pude instalar el canal de credenciales: %r", exc)

    # ── Sesiones ──────────────────────────────────────────────────────

    def begin_session(self, resume_id: str | None = None) -> str:
        self._session_id = self.session.start_session(resume_id=resume_id)
        self.state.set("session_id", self._session_id, important=True)
        return self._session_id

    def check_recovery(self):
        """Sesión anterior recuperable, o None. Para preguntar al usuario."""
        try:
            return self.session.find_recoverable()
        except Exception as exc:
            _log.error("comprobación de recuperación falló: %r", exc)
            return None

    def checkpoint(self, label: str = "", payload: dict | None = None) -> None:
        session_id = self._session_id or self.session.current_id
        if session_id:
            self.state.checkpoint(session_id, kind="auto", label=label, payload=payload)

    # ── Atajos de uso frecuente ───────────────────────────────────────

    def think(self, prompt: str, **kwargs) -> str:
        """Pregunta al modelo local (o al de respaldo). Devuelve texto."""
        try:
            return self.brain.think(prompt, **kwargs)
        except Exception as exc:
            _log.error("think falló: %r", exc)
            return f"No pude pensar en eso: {exc}"

    def remember(self, key: str, value: str, category: str = "notes") -> str:
        try:
            from nova.memory.bridge import remember
            return remember(key, value, category)
        except Exception as exc:
            _log.error("remember falló: %r", exc)
            return f"No pude guardarlo: {exc}"

    def recall(self, query: str, top_k: int = 5) -> list:
        try:
            from nova.memory.bridge import recall
            return recall(query, top_k)
        except Exception as exc:
            _log.error("recall falló: %r", exc)
            return []

    def note(self, text: str, source: str = "conversation", **metadata) -> None:
        try:
            from nova.memory.bridge import note
            note(text, source, **metadata)
        except Exception as exc:
            _log.debug("note falló: %r", exc)

    def memory_context(self, query: str, max_chars: int = 1200) -> str:
        try:
            from nova.memory.bridge import build_context
            return build_context(query, max_chars)
        except Exception as exc:
            _log.debug("memory_context falló: %r", exc)
            return ""

    def run(self, command: str, **kwargs) -> str:
        """Comando de shell. Devuelve su salida como texto."""
        try:
            return self.computer.run_shell(command, **kwargs).summary()
        except Exception as exc:
            return f"No pude ejecutarlo: {exc}"

    def python(self, code: str, **kwargs) -> str:
        try:
            return self.computer.run_python(code, **kwargs).summary()
        except Exception as exc:
            return f"No pude ejecutar el código: {exc}"

    # ── Diagnóstico ───────────────────────────────────────────────────

    def status(self) -> dict:
        """Resumen del estado. Barato: no arranca nada que esté dormido."""
        info: dict[str, Any] = {
            "version": _version(),
            "started": self._started,
            "uptime": round(time.time() - self._start_time, 1) if self._start_time else 0,
            "session_id": self._session_id,
        }
        for key, getter in (
            ("llm", lambda: self.brain.status()),
            ("state", lambda: self.state.stats),
            ("memory", lambda: self.semantic.stats()),
            ("computer", lambda: self.computer.stats()),
            ("credentials", lambda: self.credentials.stats()),
            ("db", lambda: self.db.stats()),
        ):
            try:
                info[key] = getter()
            except Exception as exc:
                info[key] = {"error": str(exc)}
        return info

    def doctor(self) -> str:
        """Diagnóstico legible. Lo primero que mirar cuando algo va raro."""
        lines = ["═" * 58, "  NOVA — DIAGNÓSTICO", "═" * 58]
        info = self.status()

        llm = info.get("llm", {})
        ok = "✓" if llm.get("ollama_available") else "✗"
        lines.append(f"\n[CEREBRO]")
        lines.append(f"  {ok} Ollama {llm.get('ollama_host','')} — modelo {llm.get('ollama_model','')}")
        if llm.get("ollama_available") and not llm.get("ollama_has_model"):
            lines.append(f"    ⚠ el modelo no está descargado: ollama pull {llm.get('ollama_model')}")
        lines.append(f"  {'✓' if llm.get('gemini_configured') else '✗'} Gemini configurado (voz + respaldo)")
        lines.append(f"  → política '{llm.get('policy')}', ahora mismo usa: {llm.get('effective')}")

        memory = info.get("memory", {})
        lines.append(f"\n[MEMORIA]")
        lines.append(f"  backend: {memory.get('backend','?')} — {memory.get('documents',0)} documentos")
        if memory.get("embed_failures", 0) >= 3:
            lines.append("    ⚠ los embeddings fallan; la búsqueda es solo léxica")

        state = info.get("state", {})
        db = info.get("db", {})
        lines.append(f"\n[PERSISTENCIA]")
        lines.append(f"  autoguardado: {'activo' if state.get('running') else 'parado'} "
                     f"cada {state.get('interval','?')}s — {state.get('saves',0)} guardados")
        lines.append(f"  sesiones: {db.get('sessions',0)} · mensajes: {db.get('messages',0)} "
                     f"· checkpoints: {db.get('checkpoints',0)} · tareas: {db.get('tasks',0)}")

        computer = info.get("computer", {})
        lines.append(f"\n[EQUIPO]")
        lines.append(f"  control: {'activo' if computer.get('enabled') else 'desactivado'} "
                     f"({computer.get('backend','?')}) en {computer.get('os','?')}")
        if not computer.get("confirm_channel"):
            lines.append("    ⚠ sin canal de confirmación: las acciones peligrosas se niegan solas")

        credentials = info.get("credentials", {})
        bitwarden = credentials.get("bitwarden", {})
        lines.append(f"\n[CREDENCIALES]")
        lines.append(f"  Bitwarden: {bitwarden.get('status','?')} · "
                     f"{credentials.get('cached',0)} en caché RAM")

        lines.append(f"\n[NAVEGADOR]")
        lines.append(f"  {'activo' if self.settings.enable_browser else 'desactivado'} "
                     f"— canal {self.settings.browser_channel}, perfil propio")

        lines.append(f"\n[VISIÓN]")
        if not self.settings.enable_vision:
            lines.append("  desactivada")
        else:
            try:
                from nova.vision.engines import engine_status
                motor = engine_status()
                disponibles = [k for k, v in motor.get("available", {}).items() if v]
                lines.append(f"  motores disponibles: {', '.join(disponibles) or 'ninguno'}"
                             f"{' (cargado: ' + motor['engine'] + ')' if motor.get('loaded') else ''}")
                acelerador = [p for p in motor.get("providers", [])
                              if p not in ("CPUExecutionProvider", "AzureExecutionProvider")]
                lines.append(f"  aceleración: {acelerador[0] if acelerador else 'CPU'}")
                gente = self.vision.list_people()
                lines.append(f"  personas registradas: {len(gente)}"
                             + (f" ({', '.join(p['name'] for p in gente[:5])})" if gente else ""))
                camara = self.camera.stats()
                lines.append(f"  cámara: {'encendida' if camara['running'] else 'apagada'}"
                             + (f" — {camara['current_person'] or 'sin reconocer a nadie'}"
                                if camara["running"] else ""))
                if not disponibles:
                    lines.append("    ⚠ instala InsightFace: pip install insightface onnxruntime")
            except Exception as exc:
                lines.append(f"  no disponible: {exc}")

        lines.append(f"\n[DISEÑO 3D]")
        try:
            if not self.settings.enable_designer:
                lines.append("  desactivado (ENABLE_DESIGNER=false)")
            else:
                estado = self.designer.status()
                generador = (estado.get("concept") or {}).get("activo")
                blender = estado.get("blender") or {}
                proyecto = estado.get("project")
                lines.append(f"  conceptos: {'listo (' + generador.get('device','?') + ')' if generador else 'sin generador activo'}")
                lines.append(f"  Blender: {'abierto' if blender.get('running') else 'cerrado'}")
                lines.append(f"  proyecto: {proyecto['name'] if proyecto else 'ninguno'}")
                lines.append("  → detalle completo con nova_design action='status'")
        except Exception as exc:
            lines.append(f"  no disponible: {exc}")

        lines.append(f"\n[API LOCAL]")
        try:
            from nova.api.server import api_status
            api = api_status()
            if not api["enabled"]:
                lines.append("  desactivada (ENABLE_API=false)")
            else:
                lines.append(f"  {'escuchando' if api['running'] else 'parada'} en "
                             f"http://{api['host']}:{api['port']}")
        except Exception as exc:
            lines.append(f"  no disponible: {exc}")

        lines.append("\n" + "═" * 58)
        return "\n".join(lines)


def _version() -> str:
    try:
        import nova
        return nova.__version__
    except Exception:
        return "?"


_nova: Nova | None = None
_nova_lock = threading.Lock()


def get_nova() -> Nova:
    """Fachada única del proceso."""
    global _nova
    if _nova is not None:
        return _nova
    with _nova_lock:
        if _nova is None:
            _nova = Nova()
    return _nova
