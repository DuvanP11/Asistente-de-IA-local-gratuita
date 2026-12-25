"""
Cola de tareas del Designer: lo pesado nunca corre en el hilo que habla.

Por qué hace falta. Generar cuatro conceptos con Stable Diffusion son 40–120 s
en CPU; convertir una imagen en malla con TripoSR, otro tanto; un render con
Cycles, minutos. Si eso ocurre en el hilo de la sesión de voz, Flux se queda
muda y el usuario cree que se colgó. Aquí se encola, se responde al momento
(«voy con ello») y el resultado llega cuando llega.

Decisiones:

* **Un solo worker por defecto.** No es simplicidad mal entendida: SD, TripoSR
  y Cycles compiten por los mismos núcleos. Dos a la vez tardan más que dos
  seguidas y además dejan sin CPU al audio en tiempo real de la conversación,
  que es el bug que ya se arregló una vez con la cámara.

* **El estado vive en SQLite**, en la misma tabla `tasks` que ya usa Flux para
  la recuperación de sesión. Así una tarea a medias aparece sola en el «tenías
  esto pendiente» del arranque siguiente, sin escribir nada nuevo para ello.

* **Nada de tareas zombis.** Al arrancar, lo que quedó en `running` de un
  proceso anterior se marca `error` con motivo explícito: no se puede reanudar
  un subproceso que murió con su padre, y dejarlo en `running` para siempre
  envenena la recuperación.
"""

from __future__ import annotations

import queue
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from nova.logging_setup import get_logger

_log = get_logger("designer")

# Estados. Los de la izquierda son los que se guardan; el pliego los nombra en
# español y así se traducen al hablar.
PENDING = "pending"
RUNNING = "running"
DONE = "done"
ERROR = "error"
CANCELED = "canceled"

ESTADO_ES = {
    PENDING: "pendiente",
    RUNNING: "ejecutando",
    DONE: "completada",
    ERROR: "error",
    CANCELED: "cancelada",
}


@dataclass
class Task:
    """Una unidad de trabajo pesada."""

    id: str
    kind: str                      # concept | image_to_3d | render | export…
    goal: str                      # frase legible: «4 conceptos de lámpara»
    status: str = PENDING
    progress: float = 0.0
    step: str = ""
    result: Any = None
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    _done: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def duration(self) -> float:
        end = self.finished_at or time.time()
        return round(end - self.started_at, 1) if self.started_at else 0.0

    @property
    def finished(self) -> bool:
        return self.status in (DONE, ERROR, CANCELED)

    def describe(self) -> str:
        """Cómo lo cuenta Flux en voz alta."""
        estado = ESTADO_ES.get(self.status, self.status)
        if self.status == RUNNING:
            paso = f" — {self.step}" if self.step else ""
            return f"«{self.goal}»: {estado} ({int(self.progress * 100)}%){paso}"
        if self.status == DONE:
            return f"«{self.goal}»: {estado} en {self.duration}s"
        if self.status == ERROR:
            return f"«{self.goal}»: {estado} — {self.error[:200]}"
        return f"«{self.goal}»: {estado}"

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "goal": self.goal,
            "status": self.status,
            "estado": ESTADO_ES.get(self.status, self.status),
            "progress": round(self.progress, 3),
            "step": self.step,
            "result": self.result,
            "error": self.error,
            "duration": self.duration,
            "created_at": self.created_at,
        }


class TaskQueue:
    """Cola FIFO con workers en hilos y estado persistido."""

    def __init__(self, workers: int = 1):
        self._queue: queue.Queue = queue.Queue()
        self._tasks: dict[str, Task] = {}
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._workers = max(1, int(workers))
        self._started = False

    # ── Ciclo de vida ─────────────────────────────────────────────────

    def start(self) -> None:
        """Levanta los workers. Idempotente."""
        with self._lock:
            if self._started:
                return
            self._stop.clear()
            self._recover_orphans()
            for index in range(self._workers):
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"designer-worker-{index}",
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)
            self._started = True
            _log.info("Cola del Designer arrancada con %d worker(s)", self._workers)

    def stop(self, timeout: float = 5.0) -> None:
        """Detiene los workers sin dejar tareas a medio marcar."""
        self._stop.set()
        for _ in self._threads:
            # Un centinela por worker para desbloquear el `get()`.
            try:
                self._queue.put_nowait(None)
            except Exception:
                pass
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=timeout / max(1, len(self._threads)))
        self._threads.clear()
        self._started = False
        _log.info("Cola del Designer detenida")

    def _recover_orphans(self) -> None:
        """Marca como error lo que quedó 'running' de un proceso muerto."""
        try:
            from nova.persistence.db import get_db
            cursor = get_db().execute(
                "UPDATE tasks SET status=?, error=?, updated_at=? "
                "WHERE status=? AND payload LIKE '%\"designer\": true%'",
                (ERROR, "el proceso anterior se cerró mientras corría",
                 time.time(), RUNNING),
            )
            count = cursor.rowcount or 0
            if count:
                _log.info("%d tareas de diseño interrumpidas se cerraron", count)
        except Exception as exc:
            _log.debug("recuperación de tareas huérfanas: %r", exc)

    # ── Encolar ───────────────────────────────────────────────────────

    def submit(self, kind: str, goal: str, func: Callable[..., Any],
               *args, **kwargs) -> Task:
        """Encola trabajo y devuelve la tarea ya registrada (estado pendiente).

        `func` recibe un keyword extra `progress` — una función
        `progress(fraccion, paso)` para ir informando. Es opcional: si no lo
        acepta, no se le pasa.
        """
        self.start()
        task = Task(id=uuid.uuid4().hex[:12], kind=kind, goal=goal)
        with self._lock:
            self._tasks[task.id] = task
        self._persist(task)
        self._queue.put((task, func, args, kwargs))
        _log.info("Tarea encolada [%s] %s: %s", task.id, kind, goal)
        return task

    # ── Consultar ─────────────────────────────────────────────────────

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def wait(self, task_id: str, timeout: float | None = None) -> Task | None:
        """Espera a que termine. Para quien sí puede bloquearse (la API HTTP)."""
        task = self.get(task_id)
        if task is None:
            return None
        task._done.wait(timeout)
        return task

    def list(self, *, only_active: bool = False, limit: int = 50) -> list[Task]:
        with self._lock:
            tasks = sorted(self._tasks.values(),
                           key=lambda t: t.created_at, reverse=True)
        if only_active:
            tasks = [t for t in tasks if not t.finished]
        return tasks[:limit]

    def cancel(self, task_id: str) -> bool:
        """Cancela una tarea que aún no ha empezado.

        No se interrumpe lo que ya corre: matar a medias un subproceso de
        TripoSR o un render deja archivos a medio escribir, y limpiar eso es
        peor que esperar. Lo que sí corre se deja terminar.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != PENDING:
                return False
            task.status = CANCELED
            task.error = "cancelada antes de empezar"
            task._done.set()
        self._persist(task)
        return True

    def stats(self) -> dict:
        with self._lock:
            tasks = list(self._tasks.values())
        counts: dict[str, int] = {}
        for task in tasks:
            counts[ESTADO_ES.get(task.status, task.status)] = \
                counts.get(ESTADO_ES.get(task.status, task.status), 0) + 1
        return {
            "workers": self._workers,
            "running": self._started,
            "queued": self._queue.qsize(),
            "total": len(tasks),
            "por_estado": counts,
        }

    # ── Motor ─────────────────────────────────────────────────────────

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:            # centinela de parada
                break
            task, func, args, kwargs = item
            try:
                self._run_one(task, func, args, kwargs)
            except Exception as exc:
                # El worker no muere jamás: si una tarea revienta de forma
                # inesperada, se anota y se sigue con la siguiente.
                _log.error("worker del Designer se recuperó de: %r", exc,
                           exc_info=True)
            finally:
                self._queue.task_done()

    def _run_one(self, task: Task, func: Callable, args: tuple,
                 kwargs: dict) -> None:
        if task.status == CANCELED:
            return

        task.status = RUNNING
        task.started_at = time.time()
        task.step = "empezando"
        self._persist(task)

        def progress(fraction: float, step: str = "") -> None:
            task.progress = max(0.0, min(1.0, float(fraction)))
            if step:
                task.step = step
            # No se persiste cada tic: serían decenas de escrituras por tarea.
            # El estado en RAM es el que consulta la UI; SQLite guarda los
            # cambios de fase, que es lo que importa tras un reinicio.

        call_kwargs = dict(kwargs)
        if _accepts_progress(func):
            call_kwargs["progress"] = progress

        try:
            task.result = func(*args, **call_kwargs)
            task.status = DONE
            task.progress = 1.0
            task.step = "terminada"
            _log.info("Tarea [%s] completada en %.1fs", task.id, task.duration)
        except Exception as exc:
            task.status = ERROR
            task.error = f"{type(exc).__name__}: {exc}"
            _log.error("Tarea [%s] falló: %s\n%s", task.id, task.error,
                       traceback.format_exc())
        finally:
            task.finished_at = time.time()
            # Persistir ANTES de despertar a quien espera. Al revés hay una
            # carrera: `wait()` retorna en cuanto se marca `_done`, así que
            # quien esperaba podía consultar la tarea en SQLite y no
            # encontrarla todavía. Se veía como un test intermitente y es un
            # fallo de verdad: cualquiera que espere una tarea y lea su
            # estado guardado puede leer el anterior.
            self._persist(task)
            task._done.set()

    def _persist(self, task: Task) -> None:
        """Vuelca la tarea a SQLite. Nunca lanza: es contabilidad, no la tarea."""
        try:
            from nova.persistence.session import get_session_manager
            result_text = ""
            if task.result is not None:
                result_text = str(task.result)[:4000]
            get_session_manager().save_task(
                task_id=task.id,
                goal=task.goal,
                status=task.status,
                progress=task.progress,
                step=task.step,
                result=result_text,
                error=task.error,
                payload={"designer": True, "kind": task.kind},
            )
        except Exception as exc:
            _log.debug("no pude persistir la tarea %s: %r", task.id, exc)


def _accepts_progress(func: Callable) -> bool:
    """¿La función acepta el keyword `progress`?

    Se mira la firma en vez de pasarlo siempre dentro de un try: un TypeError
    por un keyword de más es indistinguible de un TypeError legítimo dentro de
    la tarea, y eso convertiría un bug real en «la tarea no acepta progreso».
    """
    try:
        import inspect
        signature = inspect.signature(func)
        if "progress" in signature.parameters:
            return True
        return any(p.kind == inspect.Parameter.VAR_KEYWORD
                   for p in signature.parameters.values())
    except Exception:
        return False


_queue_instance: TaskQueue | None = None
_queue_lock = threading.Lock()


def get_queue() -> TaskQueue:
    """Cola única del proceso."""
    global _queue_instance
    if _queue_instance is not None:
        return _queue_instance
    with _queue_lock:
        if _queue_instance is None:
            from nova.settings import get_settings
            _queue_instance = TaskQueue(
                workers=getattr(get_settings(), "designer_workers", 1))
    return _queue_instance
