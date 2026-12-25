"""
Sesiones recuperables: la respuesta a "¿deseas continuar la tarea anterior?".

Modelo mental: una **sesión** es un arranque de Flux. Guarda su conversación,
sus tareas y sus archivos temporales. Cuando Flux arranca:

1. Busca la última sesión que quedó marcada `active` (o sea: que no cerró bien).
2. Si es reciente (< SESSION_STALE_HOURS) y tiene algo que retomar, la ofrece.
3. Si el usuario acepta, se reanuda esa misma sesión con su contexto.
4. Si la rechaza, se marca `abandoned` y se abre una nueva.

Las sesiones que sí cerraron bien quedan `closed` y nunca se ofrecen.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class RecoverableSession:
    """Lo que se le ofrece al usuario al arrancar."""

    session_id: str
    started_at: float
    last_seen_at: float
    summary: str = ""
    metadata: dict = field(default_factory=dict)
    pending_tasks: list[dict] = field(default_factory=list)
    last_messages: list[dict] = field(default_factory=list)
    temp_files: list[str] = field(default_factory=list)

    @property
    def age_hours(self) -> float:
        return (time.time() - self.last_seen_at) / 3600.0

    @property
    def has_work(self) -> bool:
        """¿Vale la pena preguntar? Sin esto se ofrecería recuperar la nada."""
        return bool(self.pending_tasks or self.last_messages)

    def describe(self) -> str:
        """Frase corta para que Flux la diga en voz alta."""
        parts = []
        if self.pending_tasks:
            goal = self.pending_tasks[0].get("goal", "")
            extra = f" y {len(self.pending_tasks) - 1} más" if len(self.pending_tasks) > 1 else ""
            parts.append(f"tenías pendiente: {goal[:120]}{extra}")
        elif self.last_messages:
            last = self.last_messages[-1].get("content", "")
            parts.append(f"lo último que hablamos fue: {last[:120]}")
        if self.age_hours < 1:
            cuando = f"hace {int(self.age_hours * 60)} minutos"
        elif self.age_hours < 24:
            cuando = f"hace {int(self.age_hours)} horas"
        else:
            cuando = f"hace {int(self.age_hours / 24)} días"
        return f"La sesión anterior se cortó {cuando}. " + (
            parts[0] if parts else "no quedó nada a medias."
        )


class SessionManager:
    """Ciclo de vida de las sesiones y de lo que cuelga de ellas."""

    def __init__(self):
        self._lock = threading.RLock()
        self._current_id: str | None = None
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    # ── Ciclo de vida ─────────────────────────────────────────────────

    @property
    def current_id(self) -> str | None:
        return self._current_id

    def start_session(self, resume_id: str | None = None,
                      metadata: dict | None = None) -> str:
        """Abre una sesión nueva o reanuda una existente."""
        from nova.persistence.db import get_db
        db = get_db()
        now = time.time()

        with self._lock:
            if resume_id:
                db.execute(
                    "UPDATE sessions SET status='active', last_seen_at=? WHERE id=?",
                    (now, resume_id),
                )
                self._current_id = resume_id
                _log.info("Sesión reanudada: %s", resume_id)
            else:
                session_id = uuid.uuid4().hex[:16]
                meta = dict(metadata or {})
                meta.setdefault("pid", os.getpid())
                db.execute(
                    "INSERT INTO sessions (id, started_at, last_seen_at, status, metadata) "
                    "VALUES (?, ?, ?, 'active', ?)",
                    (session_id, now, now, json.dumps(meta, ensure_ascii=False, default=str)),
                )
                self._current_id = session_id
                _log.info("Sesión nueva: %s", session_id)

            self._start_heartbeat()
            return self._current_id

    def close_session(self, summary: str = "") -> None:
        """Cierre limpio. Una sesión cerrada así ya no se ofrece recuperar."""
        with self._lock:
            session_id = self._current_id
            if not session_id:
                return
            try:
                from nova.persistence.db import get_db
                get_db().execute(
                    "UPDATE sessions SET status='closed', last_seen_at=?, summary=? "
                    "WHERE id=?",
                    (time.time(), summary or "", session_id),
                )
                _log.info("Sesión cerrada: %s", session_id)
            except Exception as exc:
                _log.error("Cierre de sesión falló: %r", exc)
            self._stop_heartbeat()
            self._current_id = None

    def touch(self) -> None:
        """Marca la sesión como viva. Lo llama el latido cada 30 s."""
        session_id = self._current_id
        if not session_id:
            return
        try:
            from nova.persistence.db import get_db
            get_db().execute(
                "UPDATE sessions SET last_seen_at=? WHERE id=?",
                (time.time(), session_id),
            )
        except Exception as exc:
            _log.debug("touch de sesión falló: %r", exc)

    def _start_heartbeat(self) -> None:
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._heartbeat_stop.clear()

        def _beat():
            while not self._heartbeat_stop.wait(30.0):
                self.touch()

        self._heartbeat_thread = threading.Thread(
            target=_beat, name="nova-session-heartbeat", daemon=True
        )
        self._heartbeat_thread.start()

    def _stop_heartbeat(self) -> None:
        self._heartbeat_stop.set()
        thread = self._heartbeat_thread
        if thread and thread.is_alive():
            thread.join(timeout=1.0)
        self._heartbeat_thread = None

    # ── Recuperación ──────────────────────────────────────────────────

    def find_recoverable(self) -> RecoverableSession | None:
        """Última sesión que quedó abierta y todavía tiene sentido retomar."""
        try:
            from nova.persistence.db import get_db
            from nova.settings import get_settings

            s = get_settings()
            if not s.enable_session_recovery:
                return None

            db = get_db()
            cutoff = time.time() - s.session_stale_hours * 3600

            # La sesión en curso se excluye EN LA CONSULTA, no después de
            # traerla. Al arrancar, la sesión nueva es siempre la de
            # `last_seen_at` más reciente: si se filtrara a posteriori, la
            # primera fila sería siempre ella y la recuperación no se
            # ofrecería jamás.
            row = db.query_one(
                "SELECT * FROM sessions WHERE status='active' AND last_seen_at >= ? "
                "AND id != ? ORDER BY last_seen_at DESC LIMIT 1",
                (cutoff, self._current_id or ""),
            )
            if row is None:
                return None

            session_id = row["id"]

            try:
                metadata = json.loads(row["metadata"] or "{}")
            except Exception:
                metadata = {}

            tasks = [
                {"id": r["id"], "goal": r["goal"], "status": r["status"],
                 "progress": r["progress"], "step": r["step"]}
                for r in db.query(
                    "SELECT * FROM tasks WHERE session_id=? AND status IN "
                    "('pending','running') ORDER BY updated_at DESC LIMIT 10",
                    (session_id,),
                )
            ]
            messages = [
                {"role": r["role"], "content": r["content"], "created_at": r["created_at"]}
                for r in reversed(db.query(
                    "SELECT * FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 12",
                    (session_id,),
                ))
            ]
            temp_files = [
                r["path"] for r in db.query(
                    "SELECT path FROM temp_files WHERE session_id=?", (session_id,)
                )
            ]

            session = RecoverableSession(
                session_id=session_id,
                started_at=row["started_at"],
                last_seen_at=row["last_seen_at"],
                summary=row["summary"] or "",
                metadata=metadata,
                pending_tasks=tasks,
                last_messages=messages,
                temp_files=temp_files,
            )
            if not session.has_work:
                # Nada que retomar: se cierra sola para no volver a preguntar.
                self.abandon(session_id, reason="sin trabajo pendiente")
                return None
            return session
        except Exception as exc:
            _log.error("Búsqueda de sesión recuperable falló: %r", exc)
            return None

    def abandon(self, session_id: str, reason: str = "") -> None:
        """Marca una sesión como descartada para no volver a ofrecerla."""
        try:
            from nova.persistence.db import get_db
            get_db().execute(
                "UPDATE sessions SET status='abandoned', summary=? WHERE id=?",
                (reason, session_id),
            )
        except Exception as exc:
            _log.error("No pude marcar la sesión como abandonada: %r", exc)

    def mark_orphans(self) -> int:
        """Cierra sesiones 'activas' viejas de procesos que ya no existen.

        Sin esto, cada cierre a lo bruto deja una sesión activa para siempre y
        la lista de recuperables se llena de basura.
        """
        try:
            from nova.persistence.db import get_db
            from nova.settings import get_settings
            cutoff = time.time() - get_settings().session_stale_hours * 3600
            cursor = get_db().execute(
                "UPDATE sessions SET status='abandoned' "
                "WHERE status='active' AND last_seen_at < ?",
                (cutoff,),
            )
            count = cursor.rowcount or 0
            if count:
                _log.info("%d sesiones huérfanas cerradas", count)
            return count
        except Exception as exc:
            _log.error("Limpieza de huérfanas falló: %r", exc)
            return 0

    # ── Conversación ──────────────────────────────────────────────────

    def add_message(self, role: str, content: str) -> None:
        """Registra un turno. Silencioso ante fallo: nunca corta la charla."""
        session_id = self._current_id
        if not session_id or not content:
            return
        try:
            from nova.persistence.db import get_db
            get_db().execute(
                "INSERT INTO messages (session_id, role, content, created_at) "
                "VALUES (?, ?, ?, ?)",
                (session_id, role, content[:8000], time.time()),
            )
        except Exception as exc:
            _log.debug("registro de mensaje falló: %r", exc)

    def get_messages(self, session_id: str | None = None,
                     limit: int = 50) -> list[dict]:
        sid = session_id or self._current_id
        if not sid:
            return []
        try:
            from nova.persistence.db import get_db
            rows = get_db().query(
                "SELECT role, content, created_at FROM messages "
                "WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (sid, limit),
            )
            return [dict(r) for r in reversed(rows)]
        except Exception as exc:
            _log.error("Lectura de mensajes falló: %r", exc)
            return []

    # ── Tareas ────────────────────────────────────────────────────────

    def save_task(self, task_id: str, goal: str, status: str = "pending",
                  progress: float = 0.0, step: str = "", result: str = "",
                  error: str = "", payload: dict | None = None) -> None:
        try:
            from nova.persistence.db import get_db
            now = time.time()
            get_db().execute(
                "INSERT INTO tasks (id, session_id, goal, status, progress, step, "
                "  result, error, payload, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
                "  progress=excluded.progress, step=excluded.step, "
                "  result=excluded.result, error=excluded.error, "
                "  payload=excluded.payload, updated_at=excluded.updated_at",
                (task_id, self._current_id, goal, status, progress, step,
                 result[:4000], error[:2000],
                 json.dumps(payload or {}, ensure_ascii=False, default=str), now, now),
            )
        except Exception as exc:
            _log.error("Guardado de tarea falló: %r", exc)

    def get_task(self, task_id: str) -> dict | None:
        try:
            from nova.persistence.db import get_db
            row = get_db().query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
            return dict(row) if row else None
        except Exception:
            return None

    def pending_tasks(self) -> list[dict]:
        try:
            from nova.persistence.db import get_db
            rows = get_db().query(
                "SELECT * FROM tasks WHERE status IN ('pending','running') "
                "ORDER BY updated_at DESC"
            )
            return [dict(r) for r in rows]
        except Exception:
            return []

    # ── Archivos temporales ───────────────────────────────────────────

    def track_temp_file(self, path: str, purpose: str = "",
                        ttl_seconds: int = 86400) -> None:
        """Anota un temporal para poder barrerlo después.

        Hoy varios módulos crean archivos en Desktop y los dejan ahí para
        siempre. Registrarlos permite limpiarlos sin adivinar cuáles eran.
        """
        try:
            from nova.persistence.db import get_db
            now = time.time()
            get_db().execute(
                "INSERT OR REPLACE INTO temp_files "
                "(path, session_id, purpose, created_at, expires_at) VALUES (?,?,?,?,?)",
                (str(path), self._current_id, purpose, now, now + ttl_seconds),
            )
        except Exception as exc:
            _log.debug("registro de temporal falló: %r", exc)

    def cleanup_temp_files(self, force: bool = False) -> int:
        """Borra los temporales caducados. Devuelve cuántos eliminó."""
        from pathlib import Path
        removed = 0
        try:
            from nova.persistence.db import get_db
            db = get_db()
            now = time.time()
            rows = db.query("SELECT path, expires_at FROM temp_files") if force else \
                db.query("SELECT path, expires_at FROM temp_files WHERE expires_at < ?", (now,))
            for row in rows:
                path = Path(row["path"])
                try:
                    if path.exists() and path.is_file():
                        path.unlink()
                        removed += 1
                except Exception as exc:
                    _log.debug("no pude borrar %s: %r", path, exc)
                db.execute("DELETE FROM temp_files WHERE path=?", (str(path),))
            if removed:
                _log.info("%d archivos temporales limpiados", removed)
        except Exception as exc:
            _log.error("Limpieza de temporales falló: %r", exc)
        return removed


_manager: SessionManager | None = None
_manager_lock = threading.Lock()


def get_session_manager() -> SessionManager:
    global _manager
    if _manager is not None:
        return _manager
    with _manager_lock:
        if _manager is None:
            _manager = SessionManager()
    return _manager
