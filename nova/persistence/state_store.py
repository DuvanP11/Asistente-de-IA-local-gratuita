"""
Estado vivo de Nova con autoguardado y checkpoints.

Cómo funciona: el estado se mantiene en un diccionario en memoria (lecturas
instantáneas, sin tocar disco) y un hilo de fondo lo vuelca a SQLite cada
`AUTOSAVE_INTERVAL` segundos — pero **solo si algo cambió**. Los cambios que
importan (`set(..., important=True)`) se escriben en el acto sin esperar al
ciclo.

Por qué un hilo y no guardar en cada `set`: el mic escribe estado varias veces
por segundo. Guardar sincrónicamente ahí metería E/S de disco en la ruta de
audio, que es exactamente cómo se producen los cortes de voz.

El hilo es daemon y además se registra en `atexit`, para que un cierre normal
(o un Ctrl-C) haga un último volcado antes de salir.
"""

from __future__ import annotations

import atexit
import copy
import json
import threading
import time
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")

# Clave bajo la que vive todo el estado vivo en kv_state.
_STATE_KEY = "nova.live_state"


class StateStore:
    """Diccionario compartido, persistente y seguro entre hilos."""

    def __init__(self, autosave_interval: float = 5.0, autostart: bool = True):
        self._data: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._dirty = False
        self._interval = max(0.5, float(autosave_interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_save = 0.0
        self._save_count = 0
        self._listeners: list = []
        self._load()
        if autostart:
            self.start()

    # ── Carga y guardado ──────────────────────────────────────────────

    def _load(self) -> None:
        try:
            from nova.persistence.db import get_db
            data = get_db().get_state(_STATE_KEY, {})
            if isinstance(data, dict):
                with self._lock:
                    self._data = data
                _log.info("Estado restaurado (%d claves)", len(data))
        except Exception as exc:
            _log.error("No pude cargar el estado previo: %r", exc)

    def flush(self, force: bool = False) -> bool:
        """Vuelca el estado a SQLite. Devuelve True si de verdad escribió."""
        with self._lock:
            if not self._dirty and not force:
                return False
            snapshot = copy.deepcopy(self._data)
            self._dirty = False

        try:
            from nova.persistence.db import get_db
            get_db().set_state(_STATE_KEY, snapshot)
            self._last_save = time.time()
            self._save_count += 1
            return True
        except Exception as exc:
            # Si falló el guardado, el estado sigue sucio: se reintenta al
            # siguiente ciclo en vez de perderse en silencio.
            with self._lock:
                self._dirty = True
            _log.error("Autoguardado falló: %r", exc)
            return False

    # ── Hilo de autoguardado ──────────────────────────────────────────

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.flush()
            except Exception as exc:
                _log.error("Ciclo de autoguardado: %r", exc)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="nova-autosave", daemon=True
        )
        self._thread.start()
        atexit.register(self._on_exit)
        _log.info("Autoguardado activo cada %.1fs", self._interval)

    def stop(self, final_flush: bool = True) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None
        if final_flush:
            self.flush(force=True)

    def _on_exit(self) -> None:
        try:
            self.flush(force=True)
        except Exception:
            pass

    # ── API de diccionario ────────────────────────────────────────────

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def set(self, key: str, value: Any, *, important: bool = False) -> None:
        """Guarda un valor. `important=True` fuerza escritura inmediata.

        Úsalo para cambios que dolería perder: inicio de tarea, cambio de
        sesión, resultado de una automatización larga.
        """
        with self._lock:
            if self._data.get(key) == value:
                return          # sin cambio real, sin escritura
            self._data[key] = value
            self._dirty = True
            listeners = list(self._listeners)

        for callback in listeners:
            try:
                callback(key, value)
            except Exception as exc:
                _log.debug("listener de estado falló: %r", exc)

        if important:
            self.flush()

    def update(self, values: dict[str, Any], *, important: bool = False) -> None:
        with self._lock:
            changed = False
            for key, value in values.items():
                if self._data.get(key) != value:
                    self._data[key] = value
                    changed = True
            if changed:
                self._dirty = True
        if important and changed:
            self.flush()

    def delete(self, key: str) -> None:
        with self._lock:
            if key in self._data:
                del self._data[key]
                self._dirty = True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def clear(self) -> None:
        with self._lock:
            self._data = {}
            self._dirty = True
        self.flush(force=True)

    def on_change(self, callback) -> None:
        """Registra un observador `callback(key, value)`.

        Se llama fuera del lock a propósito: un observador lento (por ejemplo
        uno que redibuje la UI) no debe bloquear a quien escribió el estado.
        """
        with self._lock:
            self._listeners.append(callback)

    # ── Checkpoints ───────────────────────────────────────────────────

    def checkpoint(self, session_id: str, kind: str = "auto",
                   label: str = "", payload: dict | None = None) -> int | None:
        """Guarda una foto del estado asociada a una sesión.

        Los checkpoints son el mecanismo de "deshacer" ante un cierre
        inesperado: guardan lo suficiente para retomar, no la sesión entera.
        """
        try:
            from nova.persistence.db import get_db
            from nova.settings import get_settings

            db = get_db()
            body = payload if payload is not None else self.snapshot()
            cursor = db.execute(
                "INSERT INTO checkpoints (session_id, kind, label, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, kind, label,
                 json.dumps(body, ensure_ascii=False, default=str), time.time()),
            )
            checkpoint_id = cursor.lastrowid

            # Poda: sin esto, la tabla crece sin fin y el archivo .db acaba
            # pesando cientos de MB tras unas semanas de uso.
            keep = get_settings().checkpoint_keep
            db.execute(
                "DELETE FROM checkpoints WHERE session_id = ? AND id NOT IN ("
                "  SELECT id FROM checkpoints WHERE session_id = ? "
                "  ORDER BY created_at DESC LIMIT ?)",
                (session_id, session_id, keep),
            )
            return checkpoint_id
        except Exception as exc:
            _log.error("Checkpoint falló: %r", exc)
            return None

    def last_checkpoint(self, session_id: str, kind: str | None = None) -> dict | None:
        try:
            from nova.persistence.db import get_db
            db = get_db()
            if kind:
                row = db.query_one(
                    "SELECT * FROM checkpoints WHERE session_id = ? AND kind = ? "
                    "ORDER BY created_at DESC LIMIT 1", (session_id, kind))
            else:
                row = db.query_one(
                    "SELECT * FROM checkpoints WHERE session_id = ? "
                    "ORDER BY created_at DESC LIMIT 1", (session_id,))
            if row is None:
                return None
            return {
                "id": row["id"],
                "kind": row["kind"],
                "label": row["label"],
                "created_at": row["created_at"],
                "payload": json.loads(row["payload"]),
            }
        except Exception as exc:
            _log.error("Lectura de checkpoint falló: %r", exc)
            return None

    @property
    def stats(self) -> dict:
        with self._lock:
            keys = len(self._data)
            dirty = self._dirty
        return {
            "keys": keys,
            "dirty": dirty,
            "saves": self._save_count,
            "last_save": self._last_save,
            "interval": self._interval,
            "running": bool(self._thread and self._thread.is_alive()),
        }


_state: StateStore | None = None
_state_lock = threading.Lock()


def get_state() -> StateStore:
    """StateStore único del proceso."""
    global _state
    if _state is not None:
        return _state
    with _state_lock:
        if _state is None:
            from nova.settings import get_settings
            s = get_settings()
            _state = StateStore(
                autosave_interval=s.autosave_interval,
                autostart=s.enable_autosave,
            )
    return _state
