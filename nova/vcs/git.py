"""
Capa Git segura para Flux.

Es la única pieza de las cinco del pliego que no existía ya en el proyecto: un
`grep` de comandos git sobre todo el repositorio devolvía cero. Flux sabía
escribir código, ejecutarlo y corregirlo (`code_helper`, `dev_agent`,
`code_loop`), pero no sabía versionarlo, así que cada corrección sobrescribía
la anterior sin red.

Qué aporta sobre llamar a `git` a pelo
--------------------------------------
Cuatro reglas que se cumplen siempre, porque el riesgo aquí no es que un
comando falle sino que funcione demasiado bien sobre el repositorio
equivocado:

1. **Nunca fuera de las zonas permitidas.** Toda ruta pasa por
   `nova.security`, igual que el resto de accesos a disco de Flux. Un
   `../../otro-proyecto` no llega a ejecutarse.

2. **Nunca commit directo sobre la rama principal.** `main`, `master` y
   `develop` están protegidas: si Flux va a tocar algo, primero crea una rama.
   Es la diferencia entre «me equivoqué» y «me equivoqué y no puedo volver».

3. **Nunca operaciones que destruyen trabajo sin confirmación.**
   `reset --hard`, `clean -fd` y `checkout --` descartan cambios no guardados
   y no hay `git reflog` que los recupere: nunca llegaron a estar en el grafo.

4. **Nunca `push --force`.** Ni siquiera con confirmación. Reescribir una rama
   remota es exactamente el tipo de decisión que no delegas en un agente.

El `git` real se llama por subprocess a propósito, sin GitPython: una
dependencia menos que instalar y que se puede romper, y aquí no se necesita
nada que `git` no dé ya por línea de comandos.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("vcs")

# Ramas sobre las que Flux nunca hace commit directo.
RAMAS_PROTEGIDAS = {"main", "master", "develop", "produccion", "production"}

# Subcomandos que descartan trabajo sin posibilidad de recuperarlo.
NECESITAN_CONFIRMACION = {"reset", "clean", "checkout-descartar", "stash-drop"}

TIMEOUT = 60


@dataclass
class GitResult:
    """Resultado de una operación. Nunca lanza: se inspecciona `ok`."""
    ok: bool
    salida: str = ""
    error: str = ""
    datos: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.ok

    def resumen(self, limite: int = 600) -> str:
        texto = self.salida if self.ok else (self.error or self.salida)
        texto = texto.strip()
        return texto[:limite] + ("…" if len(texto) > limite else "")


class ConfirmacionRequerida(Exception):
    """La operación descarta trabajo y nadie la ha autorizado."""

    def __init__(self, motivo: str, comando: str = ""):
        super().__init__(motivo)
        self.motivo = motivo
        self.comando = comando


class GitRepo:
    """Un repositorio git, con las guardas puestas."""

    def __init__(self, ruta: str | Path,
                 confirmar=None):
        """`confirmar(motivo, detalle) -> bool` se consulta antes de destruir."""
        from nova import security

        # Valida contra las zonas permitidas ANTES de tocar nada. Resuelve
        # symlinks y `..`, así que no basta con que la cadena parezca inocente.
        self.ruta = security.resolve_path(ruta, must_exist=True)
        security.assert_path(self.ruta, write=True)
        self._confirmar = confirmar

    # ── Ejecución ─────────────────────────────────────────────────────

    def _git(self, *args: str, check_seguro: bool = True) -> GitResult:
        if check_seguro and args and args[0] in ("push",) and "--force" in args:
            return GitResult(False, error="push --force está prohibido en esta capa.")
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(self.ruta), capture_output=True, text=True, timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return GitResult(False, error=f"git {args[0]} superó {TIMEOUT}s")
        except FileNotFoundError:
            return GitResult(False, error="git no está instalado o no está en el PATH")
        except Exception as exc:
            return GitResult(False, error=f"no pude ejecutar git: {exc!r}")

        if proc.returncode != 0:
            return GitResult(False, salida=proc.stdout.strip(),
                             error=(proc.stderr or proc.stdout).strip())
        return GitResult(True, salida=proc.stdout.strip())

    def _pedir_confirmacion(self, motivo: str, detalle: str) -> bool:
        if self._confirmar is None:
            return False        # sin quien autorice, se deniega
        try:
            return bool(self._confirmar(motivo, detalle))
        except Exception:
            return False

    # ── Lectura ───────────────────────────────────────────────────────

    def es_repo(self) -> bool:
        return self._git("rev-parse", "--git-dir").ok

    def rama_actual(self) -> str:
        r = self._git("rev-parse", "--abbrev-ref", "HEAD")
        return r.salida if r.ok else ""

    def estado(self) -> GitResult:
        """Qué hay cambiado, en formato legible y en datos."""
        r = self._git("status", "--porcelain=v1")
        if not r.ok:
            return r
        archivos = []
        for linea in r.salida.splitlines():
            if len(linea) > 3:
                archivos.append({"estado": linea[:2].strip(), "archivo": linea[3:]})
        rama = self.rama_actual()
        return GitResult(True, salida=r.salida, datos={
            "rama": rama,
            "protegida": rama in RAMAS_PROTEGIDAS,
            "archivos": archivos,
            "limpio": not archivos,
        })

    def diff(self, staged: bool = False, archivo: str | None = None) -> GitResult:
        args = ["diff"]
        if staged:
            args.append("--cached")
        if archivo:
            args += ["--", archivo]
        return self._git(*args)

    def log(self, n: int = 10) -> GitResult:
        return self._git("log", f"-{max(1, min(n, 100))}", "--oneline", "--no-decorate")

    # ── Escritura ─────────────────────────────────────────────────────

    def crear_rama(self, nombre: str, desde: str | None = None) -> GitResult:
        """Crea una rama y se cambia a ella."""
        nombre = _sanear_rama(nombre)
        if not nombre:
            return GitResult(False, error="Nombre de rama vacío o inválido.")
        args = ["checkout", "-b", nombre]
        if desde:
            args.append(_sanear_rama(desde))
        r = self._git(*args)
        if r.ok:
            _log.info("Rama creada: %s", nombre)
            return GitResult(True, salida=f"En la rama {nombre}", datos={"rama": nombre})
        return r

    def asegurar_rama_de_trabajo(self, sugerencia: str = "nova/cambios") -> GitResult:
        """Si estamos en una rama protegida, crea una de trabajo.

        Es el punto de entrada que deberían usar los agentes antes de editar:
        garantiza que lo que venga después no aterrice sobre `main`.
        """
        rama = self.rama_actual()
        if rama and rama not in RAMAS_PROTEGIDAS:
            return GitResult(True, salida=f"Ya en rama de trabajo: {rama}",
                             datos={"rama": rama, "creada": False})
        # Sufijo por el hash corto de HEAD: sin Date.now() ni contadores, y
        # distingue dos ramas creadas desde puntos distintos.
        h = self._git("rev-parse", "--short", "HEAD")
        sufijo = h.salida if h.ok else "inicio"
        nueva = f"{_sanear_rama(sugerencia)}-{sufijo}"
        r = self.crear_rama(nueva)
        if r.ok:
            r.datos["creada"] = True
        return r

    def add(self, *rutas: str) -> GitResult:
        return self._git("add", "--", *(rutas or (".",)))

    def commit(self, mensaje: str, *, rutas: tuple[str, ...] = (),
               permitir_rama_protegida: bool = False) -> GitResult:
        """Guarda los cambios. Se niega sobre rama protegida."""
        mensaje = (mensaje or "").strip()
        if not mensaje:
            return GitResult(False, error="Un commit necesita mensaje.")

        rama = self.rama_actual()
        if rama in RAMAS_PROTEGIDAS and not permitir_rama_protegida:
            return GitResult(False, error=(
                f"«{rama}» es una rama protegida. Crea una rama de trabajo primero "
                f"(asegurar_rama_de_trabajo) o pasa permitir_rama_protegida=True."))

        if rutas:
            r = self.add(*rutas)
            if not r.ok:
                return r
        else:
            r = self.add(".")
            if not r.ok:
                return r

        pendiente = self._git("diff", "--cached", "--stat")
        if pendiente.ok and not pendiente.salida.strip():
            return GitResult(False, error="No hay nada que guardar.")

        r = self._git("commit", "-m", mensaje)
        if r.ok:
            sha = self._git("rev-parse", "--short", "HEAD")
            _log.info("Commit en %s: %s", rama, mensaje.splitlines()[0][:60])
            return GitResult(True, salida=r.salida,
                             datos={"rama": rama, "sha": sha.salida if sha.ok else ""})
        return r

    # ── Operaciones destructivas ──────────────────────────────────────

    def descartar_cambios(self, *rutas: str, confirmado: bool = False) -> GitResult:
        """Tira los cambios no guardados. Irreversible.

        No hay `reflog` para esto: lo que se descarta nunca entró en el grafo
        de git, así que no queda en ningún sitio del que rescatarlo.
        """
        objetivo = ", ".join(rutas) if rutas else "TODO el árbol de trabajo"
        if not confirmado and not self._pedir_confirmacion(
                "Se van a descartar cambios sin guardar, y no se pueden recuperar.",
                f"git checkout -- {objetivo}"):
            raise ConfirmacionRequerida(
                "Descartar cambios necesita confirmación explícita.",
                f"git checkout -- {objetivo}")
        return self._git("checkout", "--", *(rutas or (".",)))

    def deshacer_ultimo_commit(self, mantener_cambios: bool = True) -> GitResult:
        """Deshace el último commit.

        Con `mantener_cambios` (por defecto) es `--soft`: el commit se va pero
        el trabajo se queda en el árbol. Es reversible y por eso no pide
        confirmación. Sin él es `--hard` y sí la pide.
        """
        if mantener_cambios:
            return self._git("reset", "--soft", "HEAD~1")
        if not self._pedir_confirmacion(
                "reset --hard borra el commit Y los cambios del árbol.",
                "git reset --hard HEAD~1"):
            raise ConfirmacionRequerida("reset --hard necesita confirmación.",
                                        "git reset --hard HEAD~1")
        return self._git("reset", "--hard", "HEAD~1")


def _sanear_rama(nombre: str) -> str:
    """Nombre de rama válido para git y sin sorpresas de shell.

    git rechaza espacios, `..`, `~`, `^`, `:` y algún otro. Se filtra en vez de
    dejar que falle el comando para poder dar un mensaje útil.
    """
    import re
    nombre = str(nombre or "").strip().strip("/")
    nombre = re.sub(r"\s+", "-", nombre)
    nombre = re.sub(r"[^\w\-/.]", "", nombre, flags=re.UNICODE)
    nombre = re.sub(r"\.\.+", ".", nombre).strip("./-")
    return nombre[:100]


def abrir(ruta: str | Path, confirmar=None) -> GitRepo:
    """Atajo: `abrir(ruta)` en vez de `GitRepo(ruta)`."""
    return GitRepo(ruta, confirmar=confirmar)


__all__ = ["GitRepo", "GitResult", "ConfirmacionRequerida",
           "RAMAS_PROTEGIDAS", "abrir"]
