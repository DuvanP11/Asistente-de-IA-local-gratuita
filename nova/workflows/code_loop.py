"""
Ciclo escribir → ejecutar → corregir, con tope de intentos y diff previo.

El proyecto ya tiene dos cosas parecidas: `actions/code_helper.py` (genera y
guarda) y `actions/dev_agent.py` (proyectos multiarchivo, hasta 5 arreglos).
Ninguna de las dos se toca. Lo que aporta este módulo:

* **Backend intercambiable** — usa Ollama local si está, Gemini si no, sin
  que quien llama tenga que enterarse.
* **Diff obligatorio antes de sobrescribir** — el pliego lo pide y ninguna de
  las dos anteriores lo hace: sobrescriben directamente.
* **Ejecución con guardas** — pasa por `nova.computer`, con timeout, sandbox
  de rutas y sin poder ejecutar comandos destructivos.
* **Rastro persistente** — cada intento queda en SQLite, así que si Nova se
  reinicia a mitad se sabe en qué iba.

El tope de intentos (`MAX_FIX_ATTEMPTS`, 3 por defecto) no es decorativo: sin
él, un modelo puede quedarse corrigiendo el mismo error en bucle indefinido,
consumiendo tiempo y contexto sin acercarse a nada.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("interpreter")


@dataclass
class CodeAttempt:
    """Un intento del ciclo."""
    number: int
    code: str
    ok: bool
    output: str = ""
    error: str = ""
    duration: float = 0.0


@dataclass
class CodeResult:
    """Resultado final del ciclo completo."""
    ok: bool
    code: str = ""
    output: str = ""
    error: str = ""
    attempts: list[CodeAttempt] = field(default_factory=list)
    saved_to: str = ""
    diff: str = ""

    @property
    def attempt_count(self) -> int:
        return len(self.attempts)

    def summary(self) -> str:
        if self.ok:
            extra = (f" tras {self.attempt_count} intentos"
                     if self.attempt_count > 1 else "")
            where = f" Guardado en {self.saved_to}." if self.saved_to else ""
            return f"Listo{extra}.{where}\n\n{self.output[:800]}"
        return (f"No lo conseguí tras {self.attempt_count} intentos. "
                f"Último error:\n{self.error[:600]}")


_FENCE = re.compile(r"^```[a-zA-Z0-9_+\-]*\s*\n?|```\s*$", re.MULTILINE)


def _strip_code_fences(text: str) -> str:
    """Quita los ``` que los modelos añaden pese a pedirles que no."""
    cleaned = (text or "").strip()
    cleaned = _FENCE.sub("", cleaned)
    return cleaned.strip()


class CodeLoop:
    """Genera código, lo ejecuta y lo corrige hasta que funcione o se agote."""

    SYSTEM = (
        "Eres el módulo de programación de Nova. Escribes Python 3 completo y "
        "ejecutable.\n"
        "REGLAS:\n"
        "- Respondes SOLO con el código. Sin explicaciones, sin ```.\n"
        "- El código debe correr tal cual, sin editar nada.\n"
        "- Usa solo la librería estándar salvo que se te pida lo contrario.\n"
        "- Imprime resultados con print() para que se vean al ejecutarlo.\n"
        "- Nada de input(): se ejecuta sin nadie delante.\n"
        "- Nada de borrar archivos ni tocar rutas del sistema."
    )

    def __init__(self):
        from nova.settings import get_settings
        self._settings = get_settings()

    # ── Generación ────────────────────────────────────────────────────

    def _generate(self, task: str, context: str = "") -> str:
        from nova.brain.router import get_router
        prompt = f"Tarea: {task}"
        if context:
            prompt += f"\n\nContexto adicional:\n{context}"
        raw = get_router().think(prompt, system=self.SYSTEM, temperature=0.2,
                                 model=self._modelo_codigo())
        return _strip_code_fences(raw)

    def _fix(self, task: str, code: str, error: str, attempt: int) -> str:
        from nova.brain.router import get_router
        prompt = (
            f"Este código Python falló. Corrígelo.\n\n"
            f"TAREA ORIGINAL:\n{task}\n\n"
            f"CÓDIGO ACTUAL:\n{code}\n\n"
            f"ERROR AL EJECUTARLO:\n{error[:2500]}\n\n"
            f"Intento {attempt}. Devuelve el archivo COMPLETO y corregido, "
            f"solo código."
        )
        raw = get_router().think(prompt, system=self.SYSTEM, temperature=0.1,
                                 model=self._modelo_codigo())
        return _strip_code_fences(raw)

    def _modelo_codigo(self) -> str | None:
        """Modelo especializado, o None para usar el general de Nova.

        Devuelve None si no está descargado en vez de fallar: pedirle a Ollama
        un modelo que no tiene aborta la tarea entera, y programar con el
        modelo general es peor pero funciona.
        """
        nombre = getattr(self._settings, "ollama_code_model", "").strip()
        if not nombre or nombre == self._settings.ollama_model:
            return None
        try:
            from nova.brain.ollama_client import get_ollama
            if nombre.split(":")[0] not in str(get_ollama().list_models()):
                _log.info("«%s» no está descargado; uso el modelo general", nombre)
                return None
        except Exception:
            return None
        return nombre

    # ── Ciclo principal ───────────────────────────────────────────────

    def run(self, task: str, *, save_to: str | Path | None = None,
            context: str = "", max_attempts: int | None = None,
            confirmed_overwrite: bool = False,
            on_progress=None) -> CodeResult:
        """Ejecuta el ciclo completo.

        `on_progress(fase, detalle)` permite a la UI ir contando lo que pasa
        sin que este módulo sepa nada de la UI.
        """
        from nova.computer import get_computer

        max_attempts = max_attempts or self._settings.max_fix_attempts
        computer = get_computer()
        result = CodeResult(ok=False)

        def progress(phase: str, detail: str = ""):
            _log.info("[code_loop] %s %s", phase, detail[:120])
            if on_progress:
                try:
                    on_progress(phase, detail)
                except Exception as exc:
                    _log.debug("callback de progreso falló: %r", exc)

        # Rastro en SQLite para poder retomar tras un reinicio.
        task_id = f"code_{int(time.time())}"
        try:
            from nova.persistence.session import get_session_manager
            session = get_session_manager()
            session.save_task(task_id, f"código: {task[:200]}", status="running")
        except Exception:
            session = None

        progress("generando", task[:100])
        try:
            code = self._generate(task, context)
        except Exception as exc:
            result.error = f"No pude generar el código: {exc}"
            _log.error("generación falló: %r", exc)
            if session:
                session.save_task(task_id, task[:200], status="failed", error=result.error)
            return result

        if not code:
            result.error = "El modelo devolvió código vacío."
            return result

        for attempt_number in range(1, max_attempts + 1):
            progress("ejecutando", f"intento {attempt_number}/{max_attempts}")
            start = time.time()
            execution = computer.run_python(code, timeout=self._settings.exec_timeout)
            duration = time.time() - start

            attempt = CodeAttempt(
                number=attempt_number, code=code, ok=execution.ok,
                output=execution.stdout, error=execution.stderr or execution.blocked_reason,
                duration=duration,
            )
            result.attempts.append(attempt)

            if session:
                session.save_task(
                    task_id, task[:200], status="running",
                    progress=attempt_number / max_attempts,
                    step=f"intento {attempt_number}: {'ok' if execution.ok else 'error'}",
                )

            if execution.ok:
                result.ok = True
                result.code = code
                result.output = execution.stdout
                progress("ok", f"funcionó al intento {attempt_number}")
                break

            error_text = execution.stderr or execution.blocked_reason or "sin detalle"
            result.error = error_text

            if execution.blocked_reason:
                # No es un error de programación: corregir no lo va a arreglar.
                progress("bloqueado", execution.blocked_reason)
                break

            if attempt_number >= max_attempts:
                progress("agotado", f"{max_attempts} intentos sin éxito")
                break

            progress("corrigiendo", error_text[:120])
            try:
                fixed = self._fix(task, code, error_text, attempt_number + 1)
            except Exception as exc:
                result.error = f"No pude pedir la corrección: {exc}"
                break
            if not fixed or fixed == code:
                # Mismo código otra vez: el modelo no sabe cómo arreglarlo y
                # repetir la ejecución daría exactamente el mismo error.
                progress("estancado", "el modelo devolvió el mismo código")
                break
            code = fixed

        result.code = code

        # ── Guardado, siempre con diff si el archivo ya existía ────────
        if result.ok and save_to:
            target = Path(save_to)

            # La rama se crea ANTES de escribir, no después. Si se creara
            # después, el archivo ya estaría sobrescrito cuando falle la
            # creación de la rama, que es exactamente el caso en el que hace
            # falta poder volver atrás.
            repo = self._preparar_rama(target, task, progress)

            if target.exists():
                result.diff = computer.diff_preview(target, code)
                progress("diff", f"{target.name} ya existe")
            write = computer.write_file(target, code, confirmed=confirmed_overwrite)
            if write.ok:
                result.saved_to = str(target)
                progress("guardado", str(target))
                self._commit(repo, target, task, progress)
            else:
                result.output += f"\n[No se guardó: {write.blocked_reason or write.stderr}]"

        if session:
            session.save_task(
                task_id, task[:200],
                status="completed" if result.ok else "failed",
                progress=1.0,
                result=result.output[:2000], error=result.error[:1000],
            )

        # La memoria semántica guarda lo aprendido: si el mismo error vuelve
        # dentro de un mes, el contexto recuperado ya trae la solución.
        try:
            from nova.memory.bridge import note
            note(
                f"Tarea de código: {task[:200]} → "
                f"{'resuelta' if result.ok else 'fallida'} en {result.attempt_count} intentos"
                + (f". Error final: {result.error[:200]}" if not result.ok else ""),
                source="code_loop",
            )
        except Exception:
            pass

        return result

    # ── Integración con Git ───────────────────────────────────────────
    #
    # Hasta ahora el ciclo sobrescribía el archivo y ya está: si el resultado
    # era peor que el original, no había forma de volver. Con esto cada tarea
    # deja un commit propio en una rama propia, así que revertir es `git
    # checkout` en vez de reescribir a mano.
    #
    # Todo aquí es best-effort: si el archivo no está en un repo, o git falla,
    # el ciclo sigue exactamente como antes. Versionar es una red, no un
    # requisito para poder trabajar.

    def _preparar_rama(self, target: Path, task: str, progress):
        """Repo listo y en rama de trabajo, o None si no aplica."""
        if not getattr(self._settings, "code_git_integration", True):
            return None
        try:
            from nova.vcs import GitRepo
            repo = GitRepo(target.parent if target.suffix else target)
            if not repo.es_repo():
                return None
            r = repo.asegurar_rama_de_trabajo(f"nova/{_slug_tarea(task)}")
            if r.ok and r.datos.get("creada"):
                progress("rama", f"creada {r.datos['rama']}")
            elif r.ok:
                progress("rama", f"en {r.datos['rama']}")
            return repo if r.ok else None
        except Exception as exc:
            _log.debug("integración git omitida: %r", exc)
            return None

    def _commit(self, repo, target: Path, task: str, progress) -> None:
        if repo is None:
            return
        try:
            mensaje = f"nova: {task.strip().splitlines()[0][:70]}"
            r = repo.commit(mensaje, rutas=(str(target),))
            if r.ok:
                progress("commit", f"{r.datos.get('sha','')} en {r.datos.get('rama','')}")
            else:
                # No es un error del ciclo: el código está guardado igual.
                _log.info("sin commit: %s", r.error)
        except Exception as exc:
            _log.debug("commit omitido: %r", exc)

    # ── Utilidades sueltas ────────────────────────────────────────────

    def fix_file(self, file_path: str | Path, description: str = "",
                 confirmed: bool = False) -> CodeResult:
        """Arregla un archivo Python existente ejecutándolo y corrigiéndolo."""
        from nova.computer import get_computer
        computer = get_computer()

        read = computer.read_file(file_path)
        if not read.ok:
            return CodeResult(ok=False, error=read.blocked_reason or read.stderr)

        task = (f"Corrige este archivo Python para que funcione."
                + (f" Problema reportado: {description}" if description else ""))
        return self.run(task, save_to=file_path,
                        context=f"CONTENIDO ACTUAL:\n{read.stdout[:6000]}",
                        confirmed_overwrite=confirmed)

    def explain(self, code: str) -> str:
        """Explica qué hace un fragmento de código, en español y en corto."""
        from nova.brain.router import get_router
        return get_router().think(
            f"Explica en español, en 5 líneas como máximo, qué hace este código:\n\n{code[:4000]}",
            temperature=0.3,
        )


_loop: CodeLoop | None = None


def _slug_tarea(task: str) -> str:
    """Descripción de la tarea → fragmento de nombre de rama legible."""
    import re
    import unicodedata
    texto = unicodedata.normalize("NFKD", (task or "cambios").strip().lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^\w\s-]", "", texto)
    texto = re.sub(r"[\s_-]+", "-", texto).strip("-")
    return texto[:40] or "cambios"


def get_code_loop() -> CodeLoop:
    global _loop
    if _loop is None:
        _loop = CodeLoop()
    return _loop
