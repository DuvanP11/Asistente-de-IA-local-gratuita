"""Un Flux de mentira para probar cosas que no deben tocar el de verdad.

Una copia del código en un directorio temporal, con sus tests, sin sus datos
y sin su `.venv`. Se le aplica el cambio, se corre la suite dentro y se
destruye. Pase lo que pase se destruye: el `finally` del gestor de contexto
no tiene ninguna rama que se lo salte.

Qué NO se copia, y por qué importa:

* `.venv` (cientos de MB) — el sandbox usa el mismo intérprete del venv real
  vía `sys.executable`, así que los paquetes ya están.
* `data/`, `logs/`, `memory/` — si el sandbox heredara la base de datos y la
  memoria, un test suelto dentro podría escribir en ellas. La copia es de
  código; los datos se quedan fuera a propósito.
* `.git` — un experimento no necesita historial, y copiarlo invita a
  commitear desde dentro.

El `PYTHONPATH` apunta al sandbox y el `cwd` también, de modo que
`import nova` dentro resuelve a la copia y no al original.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("app")

# Lo que se copia. Lista blanca: añadir una carpeta al proyecto no la mete
# en el sandbox por accidente.
_COPIAR = ["nova", "memory", "actions", "core", "tests", "scripts",
           "main.py", "ui.py", "jarvis_logging.py", "conftest.py",
           "pytest.ini", "setup.py", "requirements.txt"]

_NUNCA = {".venv", ".git", "data", "logs", "browser_profiles", "workspace",
          "__pycache__", ".pytest_cache", "config"}


@dataclass
class ResultadoTests:
    ok: bool
    salida: str = ""
    duracion_s: float = 0.0
    codigo: int = -1

    def resumen(self, limite: int = 400) -> str:
        cola = self.salida.strip().splitlines()[-6:]
        return "\n".join(cola)[:limite]


@dataclass
class Sandbox:
    """Copia desechable del código de Flux."""

    raiz: Path
    origen: Path
    creado: float = field(default_factory=time.time)
    _vivo: bool = True

    # ── Ciclo de vida ─────────────────────────────────────────────────

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, *_exc) -> None:
        self.destruir()

    def destruir(self) -> bool:
        """Borra el sandbox entero. Idempotente."""
        if not self._vivo:
            return True
        try:
            # Un cinturón antes de un rm -rf recursivo: si la ruta no está
            # bajo el temporal del sistema, algo se torció y no se borra.
            temporal = Path(tempfile.gettempdir()).resolve()
            if temporal not in self.raiz.resolve().parents:
                _log.error("me niego a borrar %s: no está en el temporal",
                           self.raiz)
                return False
            shutil.rmtree(self.raiz, ignore_errors=True)
            self._vivo = False
            _log.info("sandbox %s destruido", self.raiz.name)
            return True
        except Exception as exc:
            _log.error("no pude destruir el sandbox: %r", exc)
            return False

    # ── Trabajo dentro ────────────────────────────────────────────────

    def ruta(self, relativa: str | Path) -> Path:
        return self.raiz / Path(relativa)

    def escribir(self, relativa: str | Path, contenido: str) -> bool:
        """Aplica un cambio DENTRO del sandbox. Nunca sale de él."""
        destino = (self.raiz / Path(relativa)).resolve()
        try:
            destino.relative_to(self.raiz.resolve())
        except ValueError:
            _log.error("intento de escribir fuera del sandbox: %s", destino)
            return False
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text(contenido, encoding="utf-8")
            return True
        except OSError as exc:
            _log.error("no pude escribir en el sandbox: %r", exc)
            return False

    def leer(self, relativa: str | Path) -> str:
        p = self.raiz / Path(relativa)
        return p.read_text(encoding="utf-8-sig") if p.exists() else ""

    def compila(self, relativa: str | Path) -> tuple[bool, str]:
        p = self.raiz / Path(relativa)
        if not p.exists():
            return False, "el archivo no existe en el sandbox"
        try:
            compile(p.read_text(encoding="utf-8-sig"), str(p), "exec")
            return True, "compila"
        except SyntaxError as exc:
            return False, f"error de sintaxis en la línea {exc.lineno}: {exc.msg}"
        except Exception as exc:
            return False, f"{exc.__class__.__name__}: {exc}"

    def correr_tests(self, objetivo: str = "tests", *,
                     timeout: int = 300) -> ResultadoTests:
        """Corre pytest dentro del sandbox, aislado del Flux real."""
        entorno = dict(os.environ)
        entorno["PYTHONPATH"] = str(self.raiz)
        entorno["NOVA_TEST_MODE"] = "1"
        # Sin esto, los módulos de Flux resolverían base_dir al proyecto real
        # y el sandbox escribiría en los datos de verdad.
        entorno["NOVA_BASE_DIR"] = str(self.raiz)

        inicio = time.perf_counter()
        try:
            r = subprocess.run(
                [sys.executable, "-m", "pytest", objetivo, "-q", "--no-header"],
                cwd=str(self.raiz), capture_output=True, text=True,
                timeout=timeout, env=entorno, shell=False)
        except subprocess.TimeoutExpired:
            return ResultadoTests(False, f"los tests pasaron de {timeout}s",
                                  time.perf_counter() - inicio)
        except Exception as exc:
            return ResultadoTests(False, f"no pude correr pytest: {exc!r}",
                                  time.perf_counter() - inicio)

        return ResultadoTests(
            ok=(r.returncode == 0),
            salida=((r.stdout or "") + (r.stderr or "")),
            duracion_s=time.perf_counter() - inicio,
            codigo=r.returncode)

    @property
    def tamano_mb(self) -> float:
        try:
            total = sum(f.stat().st_size for f in self.raiz.rglob("*")
                        if f.is_file())
            return total / 1024**2
        except Exception:
            return 0.0


def crear(origen: str | Path | None = None) -> Sandbox:
    """Levanta un sandbox con una copia del código."""
    from nova.settings import get_settings
    base = Path(origen or get_settings().base_dir).resolve()

    raiz = Path(tempfile.mkdtemp(prefix="nova-sandbox-"))
    copiados = 0
    for nombre in _COPIAR:
        fuente = base / nombre
        if not fuente.exists():
            continue
        destino = raiz / nombre
        try:
            if fuente.is_dir():
                shutil.copytree(
                    fuente, destino,
                    ignore=shutil.ignore_patterns(*_NUNCA, "*.pyc"))
            else:
                shutil.copy2(fuente, destino)
            copiados += 1
        except Exception as exc:
            _log.debug("no copié %s al sandbox: %r", nombre, exc)

    sb = Sandbox(raiz=raiz, origen=base)
    _log.info("sandbox %s creado (%d elementos, %.1f MB)",
              raiz.name, copiados, sb.tamano_mb)
    return sb
