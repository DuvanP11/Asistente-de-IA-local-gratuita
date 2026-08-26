"""Las herramientas del agente. Lo único que NovaCode sabe hacer.

El catálogo es cerrado a propósito, igual que en `nova/healing/catalog.py`:
el modelo elige un nombre de esta tabla y unos argumentos, no escribe la
acción. Si mañana hace falta que NovaCode sepa algo nuevo, se añade aquí y
se revisa aquí.

Cada herramienta declara si **muta** algo. Esa bandera es la que decide si
hay que parar y preguntar: leer y buscar salen gratis, escribir y ejecutar
pasan por el visto bueno de una persona. Es la diferencia entre un chat con
acceso al disco y un agente en el que se puede confiar.

Casi nada de esto es código nuevo: la seguridad de rutas viene de
`nova.security`, la ejecución de `nova.computer`, la búsqueda semántica del
índice de `nova.code` y el git de `nova.vcs`. Aquí solo se envuelven con una
firma que un modelo de 7B pueda acertar a la primera.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nova.logging_setup import get_logger

_log = get_logger("interpreter")

MAX_SALIDA = 12_000          # lo que cabe en el contexto sin ahogarlo
MAX_LINEAS_LEER = 900


@dataclass
class Resultado:
    ok: bool
    salida: str = ""
    # Para que la UI pinte algo mejor que un bloque de texto.
    detalle: str = ""
    diff: str = ""
    archivos: list[str] = field(default_factory=list)

    def para_el_modelo(self) -> str:
        """Lo que ve el modelo. Recortado: el contexto es finito."""
        texto = self.salida if self.ok else f"ERROR: {self.salida}"
        if len(texto) > MAX_SALIDA:
            texto = (texto[:MAX_SALIDA]
                     + f"\n… [recortado, {len(texto) - MAX_SALIDA} caracteres más]")
        return texto


@dataclass
class Herramienta:
    nombre: str
    firma: str
    descripcion: str
    fn: Callable[..., Resultado]
    muta: bool = False           # ¿necesita permiso?
    args: tuple[str, ...] = ()


_CATALOGO: dict[str, Herramienta] = {}


def registrar(h: Herramienta) -> Herramienta:
    _CATALOGO[h.nombre] = h
    return h


def get(nombre: str) -> Herramienta | None:
    return _CATALOGO.get(nombre)


def catalogo() -> dict[str, Herramienta]:
    return dict(_CATALOGO)


# ── Contexto de trabajo ───────────────────────────────────────────────

class Proyecto:
    """La carpeta sobre la que trabaja esta sesión.

    Todo se resuelve contra ella y nada puede salirse: es el equivalente a
    abrir Claude Code dentro de un repo. Sin esto, un `../..` en una ruta
    convertiría al agente en un explorador de todo el disco.
    """

    def __init__(self, raiz: str | Path):
        self.raiz = Path(raiz).expanduser().resolve()

    def resolver(self, ruta: str | Path) -> Path:
        p = Path(str(ruta)).expanduser()
        if not p.is_absolute():
            p = self.raiz / p
        p = p.resolve()
        try:
            p.relative_to(self.raiz)
        except ValueError:
            raise PermisoDenegado(
                f"«{ruta}» está fuera del proyecto ({self.raiz.name})")
        return p

    def rel(self, ruta: Path) -> str:
        try:
            return ruta.resolve().relative_to(self.raiz).as_posix()
        except ValueError:
            return str(ruta)


class PermisoDenegado(Exception):
    pass


_proyecto: Proyecto | None = None


def usar_proyecto(raiz: str | Path) -> Proyecto:
    global _proyecto
    _proyecto = Proyecto(raiz)
    return _proyecto


def proyecto() -> Proyecto:
    if _proyecto is None:
        return usar_proyecto(Path.cwd())
    return _proyecto


# Carpetas que no interesan nunca y que además harían lentísima cada
# búsqueda. Es la misma lista que usa el índice de código.
_IGNORAR = {".git", ".venv", "venv", "node_modules", "__pycache__",
            ".pytest_cache", "dist", "build", ".mypy_cache", ".idea",
            "browser_profiles", ".DS_Store"}


def _interesante(p: Path) -> bool:
    return not _IGNORAR.intersection(p.parts)


# ══════════════════════════════════════════════════════════════════════
#  LECTURA — sin permiso
# ══════════════════════════════════════════════════════════════════════

def _leer(ruta: str, desde: int = 1, hasta: int = 0, **_) -> Resultado:
    try:
        p = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))
    if not p.exists():
        return Resultado(False, f"{ruta} no existe")
    if p.is_dir():
        return Resultado(False, f"{ruta} es una carpeta; usa listar()")

    try:
        lineas = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return Resultado(False, f"no pude leer {ruta}: {exc}")

    desde = max(1, int(desde or 1))
    hasta = int(hasta or 0) or min(len(lineas), desde + MAX_LINEAS_LEER - 1)
    trozo = lineas[desde - 1:hasta]
    # Numeradas: el modelo necesita poder decir "la línea 42" y acertar.
    cuerpo = "\n".join(f"{i:>5}  {l}" for i, l in enumerate(trozo, start=desde))
    cola = ""
    if hasta < len(lineas):
        cola = f"\n… [{len(lineas) - hasta} líneas más; usa desde/hasta]"
    return Resultado(True, cuerpo + cola,
                     detalle=f"{len(trozo)} de {len(lineas)} líneas",
                     archivos=[proyecto().rel(p)])


registrar(Herramienta(
    nombre="leer", firma="leer(ruta, desde=1, hasta=0)",
    descripcion="Lee un archivo. Las líneas vienen numeradas.",
    fn=_leer, args=("ruta", "desde", "hasta")))


def _listar(ruta: str = ".", **_) -> Resultado:
    try:
        p = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))
    if not p.is_dir():
        return Resultado(False, f"{ruta} no es una carpeta")

    entradas = []
    for hijo in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name)):
        if hijo.name in _IGNORAR:
            continue
        if hijo.is_dir():
            entradas.append(f"{hijo.name}/")
        else:
            entradas.append(f"{hijo.name}  ({hijo.stat().st_size} b)")
    return Resultado(True, "\n".join(entradas) or "(vacía)",
                     detalle=f"{len(entradas)} entradas")


registrar(Herramienta(
    nombre="listar", firma="listar(ruta='.')",
    descripcion="Lista una carpeta del proyecto.",
    fn=_listar, args=("ruta",)))


def _buscar(patron: str, glob: str = "", **_) -> Resultado:
    """grep por el proyecto. Literal si el regex no compila."""
    if not patron:
        return Resultado(False, "dime qué buscar")
    try:
        rx = re.compile(patron)
    except re.error:
        rx = re.compile(re.escape(patron))

    raiz = proyecto().raiz
    hits, archivos = [], set()
    for p in raiz.rglob("*"):
        if not p.is_file() or not _interesante(p):
            continue
        if glob and not fnmatch.fnmatch(p.name, glob):
            continue
        if p.stat().st_size > 2_000_000:
            continue
        try:
            for n, linea in enumerate(
                    p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(linea):
                    rel = proyecto().rel(p)
                    archivos.add(rel)
                    hits.append(f"{rel}:{n}: {linea.strip()[:160]}")
                    if len(hits) >= 120:
                        break
        except OSError:
            continue
        if len(hits) >= 120:
            break

    if not hits:
        return Resultado(True, f"sin coincidencias de «{patron}»",
                         detalle="0 coincidencias")
    return Resultado(True, "\n".join(hits),
                     detalle=f"{len(hits)} en {len(archivos)} archivos",
                     archivos=sorted(archivos))


registrar(Herramienta(
    nombre="buscar", firma="buscar(patron, glob='')",
    descripcion="Busca texto o regex por todo el proyecto.",
    fn=_buscar, args=("patron", "glob")))


def _buscar_codigo(consulta: str, **_) -> Resultado:
    """Búsqueda por significado, usando el índice de `nova.code`."""
    if not consulta:
        return Resultado(False, "dime qué buscar")
    try:
        from nova.code.index import buscar_en_proyecto
        coincidencias = buscar_en_proyecto(proyecto().raiz, consulta, top_k=8)
    except Exception as exc:
        return Resultado(False, f"el índice de código no responde: {exc}. "
                                f"Usa buscar() para una búsqueda de texto.")
    if not coincidencias:
        return Resultado(True, "sin resultados; prueba con buscar()",
                         detalle="0 resultados")
    partes = []
    for c in coincidencias:
        partes.append(f"── {c.ubicacion()}\n{c.texto[:800]}")
    return Resultado(True, "\n\n".join(partes),
                     detalle=f"{len(coincidencias)} fragmentos")


registrar(Herramienta(
    nombre="buscar_codigo", firma="buscar_codigo(consulta)",
    descripcion=("Busca por significado, no por palabras exactas: «dónde se "
                 "valida el token». Requiere el índice del proyecto."),
    fn=_buscar_codigo, args=("consulta",)))


def _arbol(ruta: str = ".", profundidad: int = 2, **_) -> Resultado:
    try:
        base = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))

    lineas: list[str] = []

    def caminar(p: Path, nivel: int, prefijo: str = "") -> None:
        if nivel > int(profundidad):
            return
        hijos = [h for h in sorted(p.iterdir(),
                                   key=lambda x: (x.is_file(), x.name))
                 if h.name not in _IGNORAR]
        for i, hijo in enumerate(hijos[:60]):
            ultimo = i == len(hijos) - 1
            lineas.append(f"{prefijo}{'└─ ' if ultimo else '├─ '}"
                          f"{hijo.name}{'/' if hijo.is_dir() else ''}")
            if hijo.is_dir():
                caminar(hijo, nivel + 1, prefijo + ("   " if ultimo else "│  "))

    caminar(base, 1)
    return Resultado(True, "\n".join(lineas) or "(vacío)",
                     detalle=f"{len(lineas)} entradas")


registrar(Herramienta(
    nombre="arbol", firma="arbol(ruta='.', profundidad=2)",
    descripcion="Estructura de carpetas, para orientarse al empezar.",
    fn=_arbol, args=("ruta", "profundidad")))


def _git(accion: str = "estado", **_) -> Resultado:
    """Solo lectura: estado, diff y log. Commitear lo decide una persona."""
    permitidas = {
        "estado": ["git", "status", "--short", "--branch"],
        "diff": ["git", "diff"],
        "diff_staged": ["git", "diff", "--staged"],
        "log": ["git", "log", "--oneline", "-15"],
    }
    argv = permitidas.get(accion)
    if argv is None:
        return Resultado(False, f"git: usa {', '.join(permitidas)}")
    try:
        r = subprocess.run(argv, cwd=str(proyecto().raiz), capture_output=True,
                           text=True, timeout=30, shell=False)
    except Exception as exc:
        return Resultado(False, f"git falló: {exc}")
    salida = (r.stdout or r.stderr or "").strip()
    return Resultado(True, salida or "(sin cambios)",
                     detalle=accion,
                     diff=salida if accion.startswith("diff") else "")


registrar(Herramienta(
    nombre="git", firma="git(accion='estado')",
    descripcion="git de solo lectura: estado | diff | diff_staged | log.",
    fn=_git, args=("accion",)))


# ══════════════════════════════════════════════════════════════════════
#  ESCRITURA — pide permiso
# ══════════════════════════════════════════════════════════════════════

def _diff_texto(rel: str, antes: str, despues: str) -> str:
    import difflib
    return "".join(difflib.unified_diff(
        antes.splitlines(keepends=True), despues.splitlines(keepends=True),
        fromfile=f"a/{rel}", tofile=f"b/{rel}", n=3))


def _preparar_editar(ruta: str, buscar: str = "", reemplazar: str = "",
                     **_) -> tuple[Path, str, str, str] | Resultado:
    """Calcula el resultado de una edición SIN escribir. Para el diff previo."""
    try:
        p = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))
    if not p.exists():
        return Resultado(False, f"{ruta} no existe; usa escribir() para crearlo")
    if not buscar:
        return Resultado(False, "editar() necesita el texto a buscar")

    antes = p.read_text(encoding="utf-8", errors="replace")
    apariciones = antes.count(buscar)
    if apariciones == 0:
        return Resultado(False, f"no encuentro ese texto en {ruta}")
    if apariciones > 1:
        return Resultado(
            False,
            f"«{buscar[:40]}…» aparece {apariciones} veces en {ruta}. "
            f"Dame más contexto para que sea único.")
    despues = antes.replace(buscar, reemplazar, 1)
    return p, antes, despues, proyecto().rel(p)


def _editar(ruta: str, buscar: str = "", reemplazar: str = "", **_) -> Resultado:
    preparado = _preparar_editar(ruta, buscar, reemplazar)
    if isinstance(preparado, Resultado):
        return preparado
    p, antes, despues, rel = preparado
    if antes == despues:
        return Resultado(True, "el archivo ya estaba así", detalle="sin cambios")
    try:
        p.write_text(despues, encoding="utf-8")
    except OSError as exc:
        return Resultado(False, f"no pude escribir {ruta}: {exc}")
    diff = _diff_texto(rel, antes, despues)
    return Resultado(True, f"{rel} editado", detalle="1 sustitución",
                     diff=diff, archivos=[rel])


registrar(Herramienta(
    nombre="editar", firma="editar(ruta, buscar, reemplazar)",
    descripcion=("Sustituye un fragmento EXACTO por otro. El texto de "
                 "`buscar` debe aparecer una sola vez."),
    fn=_editar, muta=True, args=("ruta", "buscar", "reemplazar")))


def _escribir(ruta: str, contenido: str = "", **_) -> Resultado:
    try:
        p = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))
    antes = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
    rel = proyecto().rel(p)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(contenido, encoding="utf-8")
    except OSError as exc:
        return Resultado(False, f"no pude escribir {ruta}: {exc}")
    return Resultado(True, f"{rel} {'reescrito' if antes else 'creado'}",
                     detalle=f"{len(contenido.splitlines())} líneas",
                     diff=_diff_texto(rel, antes, contenido), archivos=[rel])


registrar(Herramienta(
    nombre="escribir", firma="escribir(ruta, contenido)",
    descripcion="Crea un archivo o reescribe uno entero.",
    fn=_escribir, muta=True, args=("ruta", "contenido")))


def _ejecutar(comando: str, **_) -> Resultado:
    """Corre un comando en el proyecto, con la guarda de `nova.security`."""
    if not comando.strip():
        return Resultado(False, "dime qué comando")

    try:
        from nova.security import check_command
        veredicto = check_command(comando)
        if not veredicto.allowed:
            return Resultado(False, f"comando bloqueado: {veredicto.reason}")
    except Exception as exc:
        _log.debug("check_command no disponible: %r", exc)

    # El venv del proyecto, delante del PATH. Sin esto `pytest` o `python`
    # resuelven al del sistema —o a nada— y el agente concluye que la
    # herramienta no está instalada cuando lo que falta es el entorno.
    entorno = dict(os.environ)
    for candidato in (".venv/bin", "venv/bin", ".venv/Scripts"):
        bin_dir = proyecto().raiz / candidato
        if bin_dir.is_dir():
            entorno["PATH"] = f"{bin_dir}{os.pathsep}{entorno.get('PATH', '')}"
            entorno["VIRTUAL_ENV"] = str(bin_dir.parent)
            break

    try:
        r = subprocess.run(comando, cwd=str(proyecto().raiz), shell=True,
                           capture_output=True, text=True, timeout=180,
                           env=entorno)
    except subprocess.TimeoutExpired:
        return Resultado(False, "el comando pasó de 180 s")
    except Exception as exc:
        return Resultado(False, f"no pude ejecutarlo: {exc}")

    salida = ((r.stdout or "") + (r.stderr or "")).strip()
    return Resultado(r.returncode == 0,
                     salida or f"(sin salida, código {r.returncode})",
                     detalle=f"código {r.returncode}")


registrar(Herramienta(
    nombre="ejecutar", firma="ejecutar(comando)",
    descripcion=("Ejecuta un comando de shell en la carpeta del proyecto: "
                 "tests, linters, build. Siempre pide confirmación."),
    fn=_ejecutar, muta=True, args=("comando",)))


def prompt_de_herramientas() -> str:
    """La chuleta que va en el system prompt."""
    lineas = []
    for h in _CATALOGO.values():
        marca = " [pide permiso]" if h.muta else ""
        lineas.append(f"- {h.firma}{marca}\n    {h.descripcion}")
    return "\n".join(lineas)
