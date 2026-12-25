"""
Proyectos de diseño: lo que sobrevive a cerrar Flux.

Un **proyecto** es el objeto que se está diseñando — «el soporte para
persianas» — con su brief, sus conceptos, su malla, su escena de Blender y el
historial de órdenes. Deliberadamente NO es lo mismo que una sesión de Flux:
una sesión es un arranque del programa y dura horas; un diseño dura días y
atraviesa varios arranques. Atarlos habría hecho que cerrar Flux perdiera el
proyecto, que es justo lo que pedía evitar la etapa 5.

Qué se guarda y qué no:

* **Se guardan rutas, no bytes.** Los PNG y los GLB ya están en disco, en
  `data/designer/`. Meterlos en SQLite haría la base inmanejable y no aporta:
  lo que hace falta recordar es cuál era el concepto 3 y qué malla salió de él.

* **Se guarda la escena como JSON** (cámara, materiales, visibilidad). Es lo
  que permite reabrir Blender y dejarlo como estaba sin depender de que el
  `.blend` se guardara a tiempo.

* **Se guarda cada orden**, tanto la frase del usuario como la acción en que
  se tradujo. Sirve para reconstruir, y sobre todo para entender por qué
  «gíralo un poco» acabó girando 45 grados.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("designer")

ACTIVE = "active"
CLOSED = "closed"


@dataclass
class Asset:
    """Un archivo generado por el Designer."""

    id: int
    project_id: str
    kind: str                  # concept | model | render | preview | export
    path: str
    label: str = ""
    position: int = 0
    metadata: dict = field(default_factory=dict)
    created_at: float = 0.0

    @property
    def exists(self) -> bool:
        from pathlib import Path
        try:
            return Path(self.path).exists()
        except Exception:
            return False


@dataclass
class Project:
    """Un diseño en curso."""

    id: str
    name: str
    session_id: str = ""
    status: str = ACTIVE
    brief: str = ""
    style: str = ""
    selected_concept: str = ""
    current_model: str = ""
    blend_file: str = ""
    scene_state: dict = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0

    # ── Consultas ─────────────────────────────────────────────────────

    def assets(self, kind: str | None = None, limit: int = 200) -> list[Asset]:
        return get_store().assets(self.id, kind=kind, limit=limit)

    def concepts(self) -> list[Asset]:
        """Conceptos ordenados como se le presentaron al usuario (1, 2, 3, 4)."""
        return sorted(self.assets("concept"), key=lambda a: (a.position, a.id))

    def operations(self, limit: int = 50) -> list[dict]:
        return get_store().operations(self.id, limit=limit)

    @property
    def age_hours(self) -> float:
        return (time.time() - self.updated_at) / 3600.0 if self.updated_at else 0.0

    def describe(self) -> str:
        """Resumen en una frase, para que Flux lo diga al retomar."""
        partes = [f"«{self.name}»"]
        conceptos = len(self.concepts())
        if conceptos:
            partes.append(f"{conceptos} concepto(s)")
        if self.selected_concept:
            partes.append("con uno elegido")
        if self.current_model:
            from nova.designer.paths import relative
            partes.append(f"malla {relative(self.current_model)}")
        if self.age_hours < 1:
            cuando = f"hace {max(1, int(self.age_hours * 60))} minutos"
        elif self.age_hours < 24:
            cuando = f"hace {int(self.age_hours)} horas"
        else:
            cuando = f"hace {int(self.age_hours / 24)} días"
        return f"{', '.join(partes)} — última vez {cuando}"

    def as_dict(self) -> dict:
        from nova.designer.paths import relative
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "brief": self.brief,
            "style": self.style,
            "selected_concept": relative(self.selected_concept) if self.selected_concept else "",
            "current_model": relative(self.current_model) if self.current_model else "",
            "blend_file": relative(self.blend_file) if self.blend_file else "",
            "scene_state": self.scene_state,
            "concepts": [
                {"label": a.label, "path": relative(a.path), "position": a.position}
                for a in self.concepts()
            ],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    # ── Mutaciones (todas persisten en el acto) ───────────────────────

    def touch(self) -> None:
        get_store().update(self.id, updated_at=time.time())
        self.updated_at = time.time()

    def add_asset(self, kind: str, path: str, label: str = "",
                  position: int = 0, **metadata) -> Asset:
        asset = get_store().add_asset(self.id, kind, path, label, position, metadata)
        self.touch()
        return asset

    def select_concept(self, which: int | str) -> Asset | None:
        """Elige el concepto por número (1-based, como lo dice el usuario) o ruta."""
        conceptos = self.concepts()
        elegido: Asset | None = None

        if isinstance(which, int) or (isinstance(which, str) and which.strip().isdigit()):
            index = int(which) - 1
            if 0 <= index < len(conceptos):
                elegido = conceptos[index]
        else:
            objetivo = str(which)
            elegido = next((a for a in conceptos
                            if a.path == objetivo or a.label == objetivo), None)

        if elegido is None:
            return None
        self.selected_concept = elegido.path
        get_store().update(self.id, selected_concept=elegido.path,
                           updated_at=time.time())
        return elegido

    def set_model(self, path: str) -> None:
        self.current_model = str(path)
        get_store().update(self.id, current_model=str(path), updated_at=time.time())

    def set_blend_file(self, path: str) -> None:
        self.blend_file = str(path)
        get_store().update(self.id, blend_file=str(path), updated_at=time.time())

    def update_scene(self, **changes) -> None:
        """Funde cambios en el estado de escena y lo guarda.

        Se funde en vez de reemplazar porque los comandos son parciales: girar
        la cámara no debe borrar el material que se puso antes.
        """
        state = dict(self.scene_state or {})
        state.update({k: v for k, v in changes.items() if v is not None})
        self.scene_state = state
        get_store().update(self.id, scene_state=json.dumps(state, ensure_ascii=False,
                                                           default=str),
                           updated_at=time.time())

    def record(self, utterance: str, action: str, params: dict | None = None,
               ok: bool = True, detail: str = "") -> None:
        get_store().add_operation(self.id, utterance, action, params or {}, ok, detail)

    def close(self, note: str = "") -> None:
        get_store().update(self.id, status=CLOSED, updated_at=time.time())
        self.status = CLOSED
        if note:
            self.record(note, "close", {}, True, note)


class ProjectStore:
    """Acceso a los proyectos. Fino a propósito: SQLite hace el trabajo."""

    def __init__(self):
        self._lock = threading.RLock()
        self._current_id: str | None = None

    # ── Interno ───────────────────────────────────────────────────────

    def _db(self):
        from nova.persistence.db import get_db
        return get_db()

    def _row_to_project(self, row) -> Project:
        try:
            scene = json.loads(row["scene_state"] or "{}")
        except Exception:
            scene = {}
        return Project(
            id=row["id"],
            name=row["name"],
            session_id=row["session_id"] or "",
            status=row["status"],
            brief=row["brief"] or "",
            style=row["style"] or "",
            selected_concept=row["selected_concept"] or "",
            current_model=row["current_model"] or "",
            blend_file=row["blend_file"] or "",
            scene_state=scene,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ── Proyectos ─────────────────────────────────────────────────────

    def create(self, name: str, brief: str = "", style: str = "") -> Project:
        from nova.persistence.session import get_session_manager

        project_id = uuid.uuid4().hex[:12]
        now = time.time()
        try:
            session_id = get_session_manager().current_id or ""
        except Exception:
            session_id = ""

        self._db().execute(
            "INSERT INTO designer_projects (id, name, session_id, status, brief, "
            "  style, selected_concept, current_model, blend_file, scene_state, "
            "  created_at, updated_at) VALUES (?,?,?,?,?,?,'','','','{}',?,?)",
            (project_id, name[:200], session_id, ACTIVE, brief[:4000],
             style[:200], now, now),
        )
        with self._lock:
            self._current_id = project_id
        _log.info("Proyecto de diseño creado [%s] %s", project_id, name)
        return Project(id=project_id, name=name, session_id=session_id,
                       brief=brief, style=style, created_at=now, updated_at=now)

    def get(self, project_id: str) -> Project | None:
        row = self._db().query_one(
            "SELECT * FROM designer_projects WHERE id=?", (project_id,))
        return self._row_to_project(row) if row else None

    def update(self, project_id: str, **fields) -> None:
        if not fields:
            return
        # Lista blanca: los nombres de columna se interpolan en el SQL, así que
        # no pueden venir de fuera sin filtrar.
        permitidos = {"name", "status", "brief", "style", "selected_concept",
                      "current_model", "blend_file", "scene_state", "updated_at"}
        usables = {k: v for k, v in fields.items() if k in permitidos}
        if not usables:
            return
        usables.setdefault("updated_at", time.time())
        asignaciones = ", ".join(f"{k}=?" for k in usables)
        try:
            self._db().execute(
                f"UPDATE designer_projects SET {asignaciones} WHERE id=?",
                (*usables.values(), project_id),
            )
        except Exception as exc:
            _log.error("no pude actualizar el proyecto %s: %r", project_id, exc)

    def current(self) -> Project | None:
        """Proyecto en el que se está trabajando ahora mismo.

        Si no hay uno marcado en esta ejecución, se toma el activo más
        reciente: es lo que hace que «gíralo 45 grados» siga funcionando tras
        reiniciar Flux sin tener que decir de qué proyecto se habla.
        """
        with self._lock:
            if self._current_id:
                project = self.get(self._current_id)
                if project is not None and project.status == ACTIVE:
                    return project
                self._current_id = None

        row = self._db().query_one(
            "SELECT * FROM designer_projects WHERE status=? "
            "ORDER BY updated_at DESC LIMIT 1", (ACTIVE,))
        if row is None:
            return None
        project = self._row_to_project(row)
        with self._lock:
            self._current_id = project.id
        return project

    def set_current(self, project_id: str | None) -> None:
        with self._lock:
            self._current_id = project_id

    def list(self, *, status: str | None = None, limit: int = 20) -> list[Project]:
        if status:
            rows = self._db().query(
                "SELECT * FROM designer_projects WHERE status=? "
                "ORDER BY updated_at DESC LIMIT ?", (status, limit))
        else:
            rows = self._db().query(
                "SELECT * FROM designer_projects ORDER BY updated_at DESC LIMIT ?",
                (limit,))
        return [self._row_to_project(r) for r in rows]

    def recoverable(self, max_age_hours: float = 24 * 30) -> Project | None:
        """Proyecto activo que valga la pena ofrecer al arrancar.

        Se exige que tenga algo hecho (conceptos o malla): ofrecer «continúas
        con tu proyecto» sobre un proyecto vacío es ruido, el mismo criterio
        que ya aplica `RecoverableSession.has_work`.
        """
        from memory.veto import esta_vetado

        for project in self.list(status=ACTIVE, limit=5):
            if project.age_hours > max_age_hours:
                continue
            # Un proyecto vetado sigue en la base con sus archivos intactos,
            # pero deja de ofrecerse al arrancar. Borrar la memoria del tema
            # no bastaba: la oferta salía de aquí, no de long_term.json.
            if esta_vetado(project.name, project.brief):
                continue
            if project.concepts() or project.current_model or project.blend_file:
                return project
        return None

    # ── Assets ────────────────────────────────────────────────────────

    def add_asset(self, project_id: str, kind: str, path: str, label: str = "",
                  position: int = 0, metadata: dict | None = None) -> Asset:
        now = time.time()
        cursor = self._db().execute(
            "INSERT INTO designer_assets (project_id, kind, path, label, position, "
            "  metadata, created_at) VALUES (?,?,?,?,?,?,?)",
            (project_id, kind, str(path), label[:200], int(position),
             json.dumps(metadata or {}, ensure_ascii=False, default=str), now),
        )
        return Asset(id=cursor.lastrowid or 0, project_id=project_id, kind=kind,
                     path=str(path), label=label, position=position,
                     metadata=metadata or {}, created_at=now)

    def assets(self, project_id: str, kind: str | None = None,
               limit: int = 200) -> list[Asset]:
        if kind:
            rows = self._db().query(
                "SELECT * FROM designer_assets WHERE project_id=? AND kind=? "
                "ORDER BY id DESC LIMIT ?", (project_id, kind, limit))
        else:
            rows = self._db().query(
                "SELECT * FROM designer_assets WHERE project_id=? "
                "ORDER BY id DESC LIMIT ?", (project_id, limit))
        out = []
        for row in rows:
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except Exception:
                metadata = {}
            out.append(Asset(id=row["id"], project_id=row["project_id"],
                             kind=row["kind"], path=row["path"],
                             label=row["label"] or "", position=row["position"] or 0,
                             metadata=metadata, created_at=row["created_at"]))
        return out

    # ── Operaciones ───────────────────────────────────────────────────

    def add_operation(self, project_id: str, utterance: str, action: str,
                      params: dict, ok: bool, detail: str) -> None:
        try:
            self._db().execute(
                "INSERT INTO designer_operations (project_id, utterance, action, "
                "  params, ok, detail, created_at) VALUES (?,?,?,?,?,?,?)",
                (project_id, utterance[:1000], action[:100],
                 json.dumps(params or {}, ensure_ascii=False, default=str),
                 1 if ok else 0, detail[:1000], time.time()),
            )
        except Exception as exc:
            _log.debug("no pude registrar la operación: %r", exc)

    def operations(self, project_id: str, limit: int = 50) -> list[dict]:
        rows = self._db().query(
            "SELECT * FROM designer_operations WHERE project_id=? "
            "ORDER BY id DESC LIMIT ?", (project_id, limit))
        out = []
        for row in reversed(rows):
            try:
                params = json.loads(row["params"] or "{}")
            except Exception:
                params = {}
            out.append({"utterance": row["utterance"], "action": row["action"],
                        "params": params, "ok": bool(row["ok"]),
                        "detail": row["detail"], "created_at": row["created_at"]})
        return out

    def stats(self) -> dict:
        try:
            activos = self._db().query_one(
                "SELECT COUNT(*) AS c FROM designer_projects WHERE status=?", (ACTIVE,))
            total = self._db().query_one("SELECT COUNT(*) AS c FROM designer_projects")
            assets = self._db().query_one("SELECT COUNT(*) AS c FROM designer_assets")
            return {"proyectos": int(total["c"]) if total else 0,
                    "activos": int(activos["c"]) if activos else 0,
                    "archivos": int(assets["c"]) if assets else 0}
        except Exception as exc:
            return {"error": str(exc)}


_store: ProjectStore | None = None
_store_lock = threading.Lock()


def get_store() -> ProjectStore:
    global _store
    if _store is not None:
        return _store
    with _store_lock:
        if _store is None:
            _store = ProjectStore()
    return _store
