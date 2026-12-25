"""
Capa SQLite de Flux: conexión por hilo, migraciones versionadas y WAL.

Decisiones que importan:

* **Una conexión por hilo.** Los objetos sqlite3 no se pueden compartir entre
  hilos, y Flux es intensamente multihilo (mic, UI Qt, uvicorn del dashboard,
  cola de tareas). Se usa `threading.local()` en lugar de
  `check_same_thread=False`, que es la solución fácil y la que produce
  corrupción bajo escritura concurrente.

* **WAL activado.** Permite que el dashboard lea mientras el hilo principal
  escribe, sin bloqueos de "database is locked".

* **busy_timeout de 5 s.** Ante escritura concurrente, SQLite espera en vez de
  fallar en el acto.

* **Migraciones idempotentes y versionadas** en `MIGRATIONS`. Cada arranque
  aplica solo lo que falte. Nunca se borra ni se reescribe una migración ya
  publicada: se añade la siguiente.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from nova.logging_setup import get_logger

_log = get_logger("app")

SCHEMA_VERSION = 7

# ──────────────────────────────────────────────────────────────────────
#  Migraciones. La posición en la lista es el número de versión (1-based).
# ──────────────────────────────────────────────────────────────────────
MIGRATIONS: list[str] = [
    # ── v1: estado clave-valor + sesiones + checkpoints ───────────────
    """
    CREATE TABLE IF NOT EXISTS kv_state (
        key         TEXT PRIMARY KEY,
        value       TEXT NOT NULL,
        updated_at  REAL NOT NULL
    );

    CREATE TABLE IF NOT EXISTS sessions (
        id            TEXT PRIMARY KEY,
        started_at    REAL NOT NULL,
        last_seen_at  REAL NOT NULL,
        status        TEXT NOT NULL DEFAULT 'active',
        summary       TEXT DEFAULT '',
        metadata      TEXT DEFAULT '{}'
    );
    CREATE INDEX IF NOT EXISTS idx_sessions_status
        ON sessions(status, last_seen_at DESC);

    CREATE TABLE IF NOT EXISTS messages (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id  TEXT NOT NULL,
        role        TEXT NOT NULL,
        content     TEXT NOT NULL,
        created_at  REAL NOT NULL,
        FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_messages_session
        ON messages(session_id, id);

    CREATE TABLE IF NOT EXISTS checkpoints (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id  TEXT NOT NULL,
        kind        TEXT NOT NULL,
        label       TEXT DEFAULT '',
        payload     TEXT NOT NULL,
        created_at  REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_checkpoints_session
        ON checkpoints(session_id, created_at DESC);
    """,

    # ── v2: tareas recuperables y archivos temporales rastreados ──────
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id           TEXT PRIMARY KEY,
        session_id   TEXT,
        goal         TEXT NOT NULL,
        status       TEXT NOT NULL DEFAULT 'pending',
        progress     REAL NOT NULL DEFAULT 0.0,
        step         TEXT DEFAULT '',
        result       TEXT DEFAULT '',
        error        TEXT DEFAULT '',
        payload      TEXT DEFAULT '{}',
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_tasks_status
        ON tasks(status, updated_at DESC);

    CREATE TABLE IF NOT EXISTS temp_files (
        path        TEXT PRIMARY KEY,
        session_id  TEXT,
        purpose     TEXT DEFAULT '',
        created_at  REAL NOT NULL,
        expires_at  REAL
    );
    CREATE INDEX IF NOT EXISTS idx_temp_expires
        ON temp_files(expires_at);
    """,

    # ── v3: memoria semántica de respaldo (cuando no hay ChromaDB) ────
    """
    CREATE TABLE IF NOT EXISTS semantic_memory (
        id          TEXT PRIMARY KEY,
        text        TEXT NOT NULL,
        metadata    TEXT DEFAULT '{}',
        embedding   BLOB,
        created_at  REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_semantic_created
        ON semantic_memory(created_at DESC);

    CREATE VIRTUAL TABLE IF NOT EXISTS semantic_fts
        USING fts5(id UNINDEXED, text, tokenize='unicode61');
    """,

    # ── v4: reconocimiento facial ─────────────────────────────────────
    # Los embeddings se guardan en SQLite y no se recalculan en cada
    # arranque: extraer el vector de una cara cuesta ~50 ms, y con una
    # base de 200 fotos eso serían 10 s de espera en cada inicio.
    """
    CREATE TABLE IF NOT EXISTS face_people (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL UNIQUE,
        created_at  REAL NOT NULL,
        metadata    TEXT DEFAULT '{}'
    );

    CREATE TABLE IF NOT EXISTS face_embeddings (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        person_id    INTEGER NOT NULL,
        source_image TEXT NOT NULL,
        image_hash   TEXT NOT NULL,
        embedding    BLOB NOT NULL,
        dim          INTEGER NOT NULL,
        model        TEXT NOT NULL,
        created_at   REAL NOT NULL,
        UNIQUE (person_id, image_hash, model),
        FOREIGN KEY (person_id) REFERENCES face_people(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_face_emb_person
        ON face_embeddings(person_id);

    -- Solo eventos y, si se pide, una captura. Nunca vídeo continuo.
    CREATE TABLE IF NOT EXISTS face_events (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        kind         TEXT NOT NULL,
        person       TEXT DEFAULT '',
        confidence   REAL DEFAULT 0.0,
        snapshot     TEXT DEFAULT '',
        session_id   TEXT DEFAULT '',
        created_at   REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_face_events_time
        ON face_events(created_at DESC);
    """,

    # ── v5: diseño 3D (módulo designer) ───────────────────────────────
    # Un «proyecto» es un objeto que se está diseñando: su brief, sus
    # conceptos, su malla, su escena de Blender. Vive por encima de la
    # sesión de Flux porque un diseño dura varios días y varias sesiones,
    # mientras que una sesión es un arranque del programa.
    #
    # La escena se guarda como JSON y no como columnas: cámara, materiales
    # y visibilidad cambian de forma cada vez que se añade un comando, y
    # migrar el esquema por cada ajuste de iluminación no compensa.
    """
    CREATE TABLE IF NOT EXISTS designer_projects (
        id                TEXT PRIMARY KEY,
        name              TEXT NOT NULL,
        session_id        TEXT DEFAULT '',
        status            TEXT NOT NULL DEFAULT 'active',
        brief             TEXT DEFAULT '',
        style             TEXT DEFAULT '',
        selected_concept  TEXT DEFAULT '',
        current_model     TEXT DEFAULT '',
        blend_file        TEXT DEFAULT '',
        scene_state       TEXT DEFAULT '{}',
        created_at        REAL NOT NULL,
        updated_at        REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_designer_projects_status
        ON designer_projects(status, updated_at DESC);

    -- Un archivo generado: concepto, malla, render, vista previa o export.
    CREATE TABLE IF NOT EXISTS designer_assets (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id  TEXT NOT NULL,
        kind        TEXT NOT NULL,
        path        TEXT NOT NULL,
        label       TEXT DEFAULT '',
        position    INTEGER DEFAULT 0,
        metadata    TEXT DEFAULT '{}',
        created_at  REAL NOT NULL,
        FOREIGN KEY (project_id) REFERENCES designer_projects(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_designer_assets_project
        ON designer_assets(project_id, kind, position);

    -- Historial de órdenes. Guarda tanto la frase del usuario («gíralo 45
    -- grados») como la acción estructurada en que se tradujo, para poder
    -- reconstruir la escena y para ver por qué una orden hizo algo raro.
    CREATE TABLE IF NOT EXISTS designer_operations (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id  TEXT NOT NULL,
        utterance   TEXT DEFAULT '',
        action      TEXT DEFAULT '',
        params      TEXT DEFAULT '{}',
        ok          INTEGER DEFAULT 1,
        detail      TEXT DEFAULT '',
        created_at  REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_designer_ops_project
        ON designer_operations(project_id, id DESC);
    """,

    # ── v6: índice de código ──────────────────────────────────────────
    # Tabla propia y no `semantic_memory` a propósito: ahí viven los
    # recuerdos personales, y mezclar código con ellos haría que preguntar
    # «¿qué sabes de mí?» devolviera funciones. Además el código se reindexa
    # entero al cambiar un archivo, y ese borrado masivo no puede compartir
    # tabla con la memoria del usuario.
    """
    CREATE TABLE IF NOT EXISTS code_chunks (
        id           TEXT PRIMARY KEY,
        proyecto     TEXT NOT NULL,
        archivo      TEXT NOT NULL,
        linea_inicio INTEGER NOT NULL DEFAULT 1,
        linea_fin    INTEGER NOT NULL DEFAULT 1,
        simbolo      TEXT DEFAULT '',
        texto        TEXT NOT NULL,
        embedding    BLOB,
        hash_archivo TEXT DEFAULT '',
        created_at   REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_code_proyecto ON code_chunks(proyecto);
    CREATE INDEX IF NOT EXISTS idx_code_archivo  ON code_chunks(proyecto, archivo);

    CREATE VIRTUAL TABLE IF NOT EXISTS code_fts
        USING fts5(id UNINDEXED, texto, simbolo, archivo);
    """,

    # ── v7: memoria de incidentes del self-healing ────────────────────
    # `firma` es la clave de todo: un hash estable del síntoma, para que el
    # mismo fallo dos semanas después caiga en la misma fila y Flux pueda
    # mirar qué funcionó la vez pasada antes de improvisar.
    """
    CREATE TABLE IF NOT EXISTS healing_incidents (
        firma        TEXT PRIMARY KEY,
        titulo       TEXT NOT NULL,
        sintomas     TEXT NOT NULL DEFAULT '',
        causa_raiz   TEXT NOT NULL DEFAULT '',
        veces        INTEGER NOT NULL DEFAULT 1,
        primera_vez  REAL NOT NULL,
        ultima_vez   REAL NOT NULL,
        resuelto     INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_healing_inc_ultima
        ON healing_incidents(ultima_vez DESC);

    CREATE TABLE IF NOT EXISTS healing_repairs (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        firma          TEXT NOT NULL,
        event_id       TEXT NOT NULL DEFAULT '',
        accion         TEXT NOT NULL,
        parametros     TEXT NOT NULL DEFAULT '{}',
        riesgo         TEXT NOT NULL DEFAULT 'LOW',
        confianza      REAL NOT NULL DEFAULT 0.0,
        diagnostico    TEXT NOT NULL DEFAULT '',
        archivos       TEXT NOT NULL DEFAULT '[]',
        comandos       TEXT NOT NULL DEFAULT '[]',
        pruebas        TEXT NOT NULL DEFAULT '[]',
        resultado      TEXT NOT NULL DEFAULT '',
        rollback       INTEGER NOT NULL DEFAULT 0,
        health_before  INTEGER,
        health_after   INTEGER,
        backup_dir     TEXT NOT NULL DEFAULT '',
        created_at     REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_healing_rep_firma
        ON healing_repairs(firma, created_at DESC);
    """,
]


class Database:
    """Envoltorio fino sobre sqlite3 con conexión por hilo y migraciones."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._migration_lock = threading.Lock()
        self._migrated = False

    # ── Conexión ──────────────────────────────────────────────────────

    @property
    def conn(self) -> sqlite3.Connection:
        """Conexión propia del hilo actual, creada al vuelo."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn

        conn = sqlite3.connect(
            str(self.path),
            timeout=10.0,
            isolation_level=None,      # autocommit; las transacciones son explícitas
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        self._local.conn = conn
        return conn

    def close(self) -> None:
        """Cierra la conexión del hilo actual (si la hay)."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception as exc:
                _log.debug("cierre de conexión: %r", exc)
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Transacción explícita con rollback ante cualquier excepción."""
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        else:
            conn.execute("COMMIT")

    # ── Migraciones ───────────────────────────────────────────────────

    def migrate(self) -> int:
        """Aplica las migraciones pendientes. Devuelve la versión final."""
        if self._migrated:
            return self.current_version()

        with self._migration_lock:
            if self._migrated:
                return self.current_version()

            conn = self.conn
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version ("
                "  version INTEGER PRIMARY KEY,"
                "  applied_at REAL NOT NULL)"
            )
            current = self.current_version()

            for index, script in enumerate(MIGRATIONS, start=1):
                if index <= current:
                    continue
                # BEGIN/COMMIT van DENTRO del texto del script: executescript()
                # hace commit implícito de cualquier transacción abierta antes
                # de empezar, así que abrirla desde fuera con conn.execute()
                # no sirve — al llegar al COMMIT ya no habría transacción.
                bundled = (
                    "BEGIN;\n"
                    + script
                    + f"\nINSERT OR REPLACE INTO schema_version (version, applied_at) "
                      f"VALUES ({index}, {time.time()});\n"
                    + "COMMIT;\n"
                )
                try:
                    conn.executescript(bundled)
                    _log.info("Migración %d aplicada", index)
                except Exception as exc:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    _log.error("Migración %d falló: %r", index, exc)
                    raise

            self._migrated = True
            return self.current_version()

    def current_version(self) -> int:
        try:
            row = self.conn.execute(
                "SELECT MAX(version) AS v FROM schema_version"
            ).fetchone()
            return int(row["v"] or 0)
        except Exception:
            return 0

    # ── Ayudas de consulta ────────────────────────────────────────────

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    # ── Clave-valor con JSON, el uso más común ────────────────────────

    def set_state(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO kv_state (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False, default=str), time.time()),
        )

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value FROM kv_state WHERE key = ?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default

    def delete_state(self, key: str) -> None:
        self.conn.execute("DELETE FROM kv_state WHERE key = ?", (key,))

    def all_state(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for row in self.query("SELECT key, value FROM kv_state"):
            try:
                out[row["key"]] = json.loads(row["value"])
            except Exception:
                continue
        return out

    # ── Mantenimiento ─────────────────────────────────────────────────

    def vacuum(self) -> None:
        """Compacta el archivo. Barato de llamar de vez en cuando."""
        try:
            self.conn.execute("VACUUM")
        except Exception as exc:
            _log.debug("VACUUM omitido: %r", exc)

    def stats(self) -> dict[str, int]:
        """Conteo por tabla, útil para el diagnóstico de `nova doctor`."""
        tables = ["kv_state", "sessions", "messages", "checkpoints",
                  "tasks", "temp_files", "semantic_memory"]
        out: dict[str, int] = {}
        for table in tables:
            try:
                row = self.query_one(f"SELECT COUNT(*) AS c FROM {table}")
                out[table] = int(row["c"]) if row else 0
            except Exception:
                out[table] = -1
        return out


_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    """Base de datos única del proceso, ya migrada."""
    global _db
    if _db is not None:
        return _db
    with _db_lock:
        if _db is None:
            from nova.settings import get_settings
            db = Database(get_settings().db_path)
            db.migrate()
            _db = db
    return _db
