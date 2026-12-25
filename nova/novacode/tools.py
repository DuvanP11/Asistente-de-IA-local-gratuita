"""Las herramientas del agente. Lo único que FluxCode sabe hacer.

El catálogo es cerrado a propósito, igual que en `nova/healing/catalog.py`:
el modelo elige un nombre de esta tabla y unos argumentos, no escribe la
acción. Si mañana hace falta que FluxCode sepa algo nuevo, se añade aquí y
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

import ast
import html
import fnmatch
import json
import mimetypes
import os
import posixpath
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urlsplit

from nova.logging_setup import get_logger

_log = get_logger("interpreter")

MAX_SALIDA = 12_000          # lo que cabe en el contexto sin ahogarlo
MAX_LINEAS_LEER = 900
_CLIMA_TIMEOUT = 4
_CLIMA_DEADLINE = 5
_CLIMA_MAX_BYTES = 256_000
_CLIMA_PRIVACY = "Aviso de privacidad: la ubicación indicada se envía a wttr.in."

# El tope efectivo arranca en el de siempre y puede bajarlo (o subirlo) la
# configuración del proyecto. Va aparte de `MAX_SALIDA` para que importar el
# módulo y ajustarlo no dependa del orden de llamadas.
_LIMITE_SALIDA = MAX_SALIDA

# Filtro de lectura: el agente instala aquí su política para las herramientas
# que barren el proyecto (`buscar`, `arbol`). Recibe la ruta RELATIVA y dice si
# se puede leer. Sin filtro, todo se puede leer (comportamiento base).
_FILTRO_LECTURA: Callable[[str], bool] = lambda rel: True

# Preview local: un solo servidor por proceso evita dejar puertos olvidados
# abiertos. El estado vive aquí, no en la sesión, porque la herramienta y los
# comandos con barra deben poder detener la misma instancia.
_PREVIEW_MAX_BYTES = 10 * 1024 * 1024
_PREVIEW_LOCK = threading.RLock()
_PREVIEW_SERVER: ThreadingHTTPServer | None = None
_PREVIEW_THREAD: threading.Thread | None = None
_PREVIEW_ID = ""


def configurar(max_salida: int | None = None,
               filtro_lectura: Callable[[str], bool] | None = None) -> None:
    """Ajusta el recorte de resultados y el filtro de lectura.

    Sin argumento, vuelve a los valores base. El filtro es la única forma de
    que `buscar` respete un `denegar leer docs/**`: esa herramienta no acepta
    una ruta concreta, así que la regla tiene que aplicarse archivo por archivo.
    """
    global _LIMITE_SALIDA, _FILTRO_LECTURA
    _LIMITE_SALIDA = MAX_SALIDA if max_salida is None else max(1, int(max_salida))
    _FILTRO_LECTURA = filtro_lectura or (lambda rel: True)


def _legible(p: Path) -> str | None:
    """Ruta relativa si se puede leer, `None` si queda fuera o prohibida.

    Dos comprobaciones: la frontera del proyecto (un symlink que sale se
    descarta) y la política de lectura del agente (un archivo denegado no se
    toca aunque el barrido lo encuentre).
    """
    try:
        rel = proyecto().rel(proyecto().resolver(p))
    except PermisoDenegado:
        return None
    return rel if _FILTRO_LECTURA(rel) else None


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
        if len(texto) > _LIMITE_SALIDA:
            texto = (texto[:_LIMITE_SALIDA]
                     + f"\n… [recortado, {len(texto) - _LIMITE_SALIDA} caracteres más]")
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


# ══════════════════════════════════════════════════════════════════════
#  INFORMACIÓN PÚBLICA — sin permiso y sin geolocalización automática
# ══════════════════════════════════════════════════════════════════════

def _hora(**_) -> Resultado:
    """Devuelve la hora local del equipo, incluyendo el desfase UTC."""
    ahora = datetime.now(timezone.utc).astimezone()
    zona = ahora.tzname() or "desconocida"
    desfase = ahora.strftime("%z")
    if len(desfase) == 5:
        desfase = f"{desfase[:3]}:{desfase[3:]}"
    return Resultado(
        True,
        f"Fecha y hora local: {ahora:%Y-%m-%d %H:%M:%S} "
        f"(Zona horaria: {zona}, UTC{desfase})",
        detalle="reloj local del equipo",
    )


registrar(Herramienta(
    nombre="hora", firma="hora()",
    descripcion="Devuelve la fecha, hora y zona horaria local actuales del equipo.",
    fn=_hora))


class _WttrRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Solo permite seguir redirecciones que permanezcan en wttr.in."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destino = urlsplit(newurl)
        hostname = (destino.hostname or "").lower()
        if (destino.scheme.lower() != "https"
                or hostname != "wttr.in"
                or destino.port not in (None, 443)
                or destino.username is not None
                or destino.password is not None):
            _log.warning("redirección de clima bloqueada: destino no permitido")
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _clima_urlopen(url: str, timeout: float):
    """Abre wttr.in con una política de redirección de origen fijo."""
    opener = urllib.request.build_opener(_WttrRedirectHandler())
    return opener.open(url, timeout=timeout)


def _clima_leer_con_deadline(url: str) -> bytes:
    """Lee la respuesta completa sin permitir que una lectura se eternice."""
    resultado: list[tuple[bool, bytes | BaseException]] = []

    def leer() -> None:
        try:
            with _clima_urlopen(url, timeout=_CLIMA_TIMEOUT) as respuesta:
                resultado.append((True, respuesta.read(_CLIMA_MAX_BYTES + 1)))
        except BaseException as exc:
            resultado.append((False, exc))

    hilo = threading.Thread(target=leer, name="novacode-clima", daemon=True)
    hilo.start()
    hilo.join(_CLIMA_DEADLINE)
    if hilo.is_alive():
        raise TimeoutError("deadline total de clima agotado")
    if not resultado:
        raise TimeoutError("la lectura de clima no produjo respuesta")
    ok, valor = resultado[0]
    if not ok:
        raise valor
    return valor  # type: ignore[return-value]


def _ubicacion_legible(ubicacion: str) -> bool:
    """Acepta únicamente el formato legible «ciudad, país»."""
    if len(ubicacion) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in ubicacion):
        return False
    if ubicacion.count(",") != 1 or any(c in "/\\@#$%?&=:+<>[]{}" for c in ubicacion):
        return False
    ciudad, pais = (parte.strip() for parte in ubicacion.split(",", 1))
    if not ciudad or not pais or len(ciudad) > 45 or len(pais) > 45:
        return False
    permitidos = " .'-"
    return all(c.isalpha() or c in permitidos for c in ciudad + pais)


def _clima(ubicacion: str = "", **_) -> Resultado:
    """Consulta el tiempo actual de una ubicación explícita en wttr.in.

    La URL tiene host fijo y la ubicación se codifica como un segmento; no se
    acepta una URL del usuario ni se intenta inferir su ubicación.
    """
    if not isinstance(ubicacion, str) or not ubicacion.strip():
        return Resultado(False, "dime una ciudad y país para consultar el clima")
    ubicacion = ubicacion.strip()
    if not _ubicacion_legible(ubicacion):
        return Resultado(False, "la ubicación debe ser una ciudad y país legibles, no coordenadas, URL, IP o ruta")

    url = f"https://wttr.in/{quote(ubicacion, safe='')}?format=j1"
    try:
        cuerpo = _clima_leer_con_deadline(url)
    except urllib.error.HTTPError as exc:
        return Resultado(False, f"{_CLIMA_PRIVACY} wttr.in respondió HTTP {exc.code}")
    except (socket.timeout, TimeoutError) as exc:
        _log.debug("consulta de clima agotó el tiempo: %r", exc)
        return Resultado(False, f"{_CLIMA_PRIVACY} no pude consultar el clima: tiempo de espera agotado")
    except urllib.error.URLError as exc:
        _log.debug("consulta de clima falló: %r", exc)
        return Resultado(False, f"{_CLIMA_PRIVACY} no pude consultar el clima por un problema de DNS o red")
    except OSError as exc:
        _log.debug("consulta de clima falló: %r", exc)
        return Resultado(False, f"{_CLIMA_PRIVACY} no pude consultar el clima por un problema de red")

    if len(cuerpo) > _CLIMA_MAX_BYTES:
        return Resultado(False, f"{_CLIMA_PRIVACY} la respuesta del servicio de clima es demasiado grande")
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
        actual = datos["current_condition"][0]
        descripcion = actual["weatherDesc"][0]["value"]
        temperatura = actual["temp_C"]
        sensacion = actual["FeelsLikeC"]
        humedad = actual["humidity"]
        viento = actual["windspeedKmph"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError,
            TypeError, ValueError, AttributeError, RecursionError) as exc:
        _log.debug("respuesta de clima inválida: %r", exc)
        return Resultado(False, f"{_CLIMA_PRIVACY} el servicio de clima devolvió un JSON con estructura inválida")

    try:
        area = datos.get("nearest_area", [{}])[0]
        nombre_area = area.get("areaName", [{}])[0].get("value", ubicacion)
        pais = area.get("country", [{}])[0].get("value", "")
        lugar = f"{nombre_area}, {pais}" if pais else str(nombre_area)
    except (IndexError, AttributeError, TypeError, RecursionError):
        lugar = ubicacion
    return Resultado(
        True,
        f"{_CLIMA_PRIVACY} Clima actual para {lugar}: {temperatura} °C; {descripcion}. "
        f"Sensación {sensacion} °C; humedad {humedad}%; viento {viento} km/h.",
        detalle="wttr.in",
    )


registrar(Herramienta(
    nombre="clima", firma="clima(ubicacion)",
    descripcion=("Consulta el clima actual de una ciudad y país explícitos; "
                 "no geolocaliza automáticamente."),
    fn=_clima, args=("ubicacion",)))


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
        # `listar` no recibe una ruta por archivo: la regla `denegar leer
        # docs/**` tiene que aplicarse a cada entrada o enseña nombres y
        # tamaños de justo lo que el usuario quiso ocultar.
        if _legible(hijo) is None:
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
        if p.is_symlink() or not p.is_file() or not _interesante(p):
            continue
        # `denegar leer docs/**` debe cubrir esto: el recurso de `buscar` es
        # el proyecto entero, así que la regla se aplica archivo por archivo.
        if _legible(p) is None:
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
    raiz = proyecto().raiz
    for c in coincidencias:
        # El índice devuelve el texto ya troceado: filtrar por `_legible` es
        # lo único que impide que `buscar_codigo` enseñe archivos denegados
        # (su recurso es `**`, así que la regla no llega a `_prohibido`).
        if _legible(raiz / c.archivo) is None:
            continue
        partes.append(f"── {c.ubicacion()}\n{c.texto[:800]}")
    if not partes:
        return Resultado(True, "sin resultados legibles; prueba con buscar()",
                         detalle="0 resultados")
    return Resultado(True, "\n\n".join(partes),
                     detalle=f"{len(partes)} fragmentos")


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
        # Sin seguir enlaces: `arbol` listaba el contenido de un directorio
        # enlazado fuera del proyecto (y `listar` sobre ese mismo enlace sí lo
        # denegaba). Un symlink se muestra como nombre, no se recorre.
        hijos = [h for h in sorted(p.iterdir(),
                                   key=lambda x: (x.is_file(), x.name))
                 if h.name not in _IGNORAR]
        hijos = [h for h in hijos if _legible(h) is not None]
        for i, hijo in enumerate(hijos[:60]):
            ultimo = i == len(hijos) - 1
            enlace = hijo.is_symlink()
            nombre = f"{hijo.name} →" if enlace else hijo.name
            lineas.append(f"{prefijo}{'└─ ' if ultimo else '├─ '}"
                          f"{nombre}{'/' if hijo.is_dir() and not enlace else ''}")
            if hijo.is_dir() and not enlace:
                caminar(hijo, nivel + 1, prefijo + ("   " if ultimo else "│  "))

    caminar(base, 1)
    return Resultado(True, "\n".join(lineas) or "(vacío)",
                     detalle=f"{len(lineas)} entradas")


registrar(Herramienta(
    nombre="arbol", firma="arbol(ruta='.', profundidad=2)",
    descripcion="Estructura de carpetas, para orientarse al empezar.",
    fn=_arbol, args=("ruta", "profundidad")))


def _calcular(expresion: str = "", **_) -> Resultado:
    """Aritmética exacta. El modelo no calcula de cabeza.

    Un 7B se equivoca en cuentas de tres cifras con total aplomo: en una
    prueba dio 204000 × 1,19 = 245.760 en vez de 242.760, con el
    procedimiento explicado paso a paso y bien. El razonamiento estaba bien;
    la multiplicación, no. Y una respuesta segura y equivocada es peor que
    una duda.

    Se evalúa sobre el AST, no con `eval`. `eval` sobre texto del modelo es
    ejecución arbitraria disfrazada de calculadora: bastaría un
    `__import__("os").system(...)` dentro de la expresión. Aquí solo pasan
    números y operadores; cualquier otro nodo se rechaza por lo que es, no
    por lo que parece.
    """
    import ast
    import math

    expresion = (expresion or "").strip()
    if not expresion:
        return Resultado(False, "dime qué calcular")
    # Los miles a la colombiana (240.000) y a la inglesa (240,000) llegan
    # los dos; se limpian los separadores que no son el decimal.
    limpia = expresion.replace("_", "")
    if re.search(r"\d,\d{3}\b", limpia):
        limpia = re.sub(r"(\d),(\d{3})\b", r"\1\2", limpia)
    if re.search(r"\d\.\d{3}\b", limpia):
        limpia = re.sub(r"(\d)\.(\d{3})\b", r"\1\2", limpia)

    permitidas = {
        "abs": abs, "round": round, "min": min, "max": max, "sum": sum,
        "int": int, "float": float, "pow": pow,
        "sqrt": math.sqrt, "floor": math.floor, "ceil": math.ceil,
        "log": math.log, "log10": math.log10, "exp": math.exp,
        "sin": math.sin, "cos": math.cos, "tan": math.tan,
        "pi": math.pi, "e": math.e,
    }
    binarios = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
                ast.Pow)

    def evaluar(nodo):
        if isinstance(nodo, ast.Expression):
            return evaluar(nodo.body)
        if isinstance(nodo, ast.Constant):
            if isinstance(nodo.value, (int, float)):
                return nodo.value
            raise ValueError(f"solo números, no {type(nodo.value).__name__}")
        if isinstance(nodo, ast.BinOp) and isinstance(nodo.op, binarios):
            return _OPERADORES[type(nodo.op)](evaluar(nodo.left),
                                              evaluar(nodo.right))
        if isinstance(nodo, ast.UnaryOp) and isinstance(nodo.op,
                                                        (ast.UAdd, ast.USub)):
            valor = evaluar(nodo.operand)
            return valor if isinstance(nodo.op, ast.UAdd) else -valor
        if isinstance(nodo, ast.Name) and nodo.id in permitidas:
            return permitidas[nodo.id]
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) \
                and nodo.func.id in permitidas:
            if nodo.keywords:
                raise ValueError("sin argumentos con nombre")
            return permitidas[nodo.func.id](*[evaluar(a) for a in nodo.args])
        if isinstance(nodo, (ast.List, ast.Tuple)):
            return [evaluar(e) for e in nodo.elts]
        raise ValueError(f"no permitido: {type(nodo).__name__}")

    try:
        arbol = ast.parse(limpia, mode="eval")
        valor = evaluar(arbol)
    except ZeroDivisionError:
        return Resultado(False, "división por cero")
    except SyntaxError:
        return Resultado(False, f"«{expresion}» no es una expresión válida")
    except Exception as exc:
        return Resultado(False, f"no puedo calcular eso: {exc}")

    if isinstance(valor, float):
        # Redondeo a 6 decimales para que 0.1+0.2 no salga con la cola de
        # coma flotante, pero sin perder precisión de verdad.
        redondeado = round(valor, 6)
        texto = (f"{int(redondeado)}" if redondeado == int(redondeado)
                 else f"{redondeado}")
    else:
        texto = str(valor)
    return Resultado(True, f"{expresion} = {texto}", detalle=texto)


import operator as _op

_OPERADORES = {
    ast.Add: _op.add, ast.Sub: _op.sub, ast.Mult: _op.mul,
    ast.Div: _op.truediv, ast.FloorDiv: _op.floordiv,
    ast.Mod: _op.mod, ast.Pow: _op.pow,
}


registrar(Herramienta(
    nombre="calcular", firma="calcular(expresion)",
    descripcion=("Calcula una expresión aritmética con exactitud. Úsala "
                 "SIEMPRE que haya números: no hagas la cuenta de cabeza."),
    fn=_calcular, args=("expresion",)))


def _git(accion: str = "estado", **_) -> Resultado:
    """Solo lectura: estado, diff y log. Commitear lo decide una persona."""
    permitidas = {
        "estado": ["git", "status", "--short", "--branch"],
        "diff": ["git", "diff"],
        "diff_staged": ["git", "diff", "--staged"],
        "log": ["git", "log", "--oneline", "-15"],
        "show": ["git", "show", "--stat", "--oneline", "HEAD"],
        "blame": ["git", "blame", "--", ""],
    }
    accion_args = _
    argv = permitidas.get(accion)
    if argv is None:
        return Resultado(False, f"git: usa {', '.join(permitidas)}")
    # `git` ejecuta comandos que vienen del `.git/config` del repositorio:
    # `diff.external`, `core.fsmonitor` o un textconv malicioso convierten
    # `git diff` en ejecución de código, y no pasa por el permiso de
    # `ejecutar`. Se desactivan explícitamente y no se lee config del sistema.
    # Las opciones `--no-ext-diff`/`--no-textconv` son del SUBCOMANDO: antes
    # del `diff` git las rechaza con «unknown option» y la herramienta
    # devolvía un error de uso en vez del diff.
    argv = ["git", "-c", "core.fsmonitor=false", "-c", "diff.external=",
             "-c", "core.pager=cat", argv[1], *argv[2:]]
    if accion == "show":
        argv[-1] = str(accion_args.get("objetivo") or "HEAD")
    if accion == "blame":
        ruta = str(accion_args.get("ruta") or "")
        if not ruta:
            return Resultado(False, "git blame necesita ruta")
        try:
            ruta = proyecto().rel(proyecto().resolver(ruta))
        except PermisoDenegado as exc:
            return Resultado(False, str(exc))
        if _legible(proyecto().raiz / ruta) is None:
            return Resultado(False, f"git blame: lectura denegada para {ruta}")
        argv[-1] = ruta
    if accion.startswith("diff"):
        argv += ["--no-ext-diff", "--no-textconv"]
    entorno = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_ATTR_NOSYSTEM": "1",
               # Los nombres que devuelve `--name-only` se reinyectan como
               # pathspec: un archivo llamado `:(top)` haría que git volcara
               # todo el repo, incluido lo denegado.
               "GIT_LITERAL_PATHSPECS": "1"}

    if accion.startswith("diff") and _FILTRO_LECTURA is not None:
        # `git diff` es otra puerta de lectura: imprimía el contenido de
        # archivos que `denegar leer` cerraba. Se piden primero los nombres
        # (sin contenido) y se diffean solo los legibles.
        nombres = [*argv[:1], *argv[1:-2], "--name-only", "-z"]
        if accion == "diff_staged":
            nombres.insert(len(nombres) - 2, "--staged")
        try:
            r = subprocess.run(nombres, cwd=str(proyecto().raiz),
                               capture_output=True, text=True, timeout=30,
                               shell=False, env=entorno)
        except Exception as exc:
            return Resultado(False, f"git falló: {exc}")
        if r.returncode != 0:
            salida = (r.stderr or r.stdout or "").strip()
            return Resultado(False, salida or f"git falló (código {r.returncode})",
                             detalle=f"código {r.returncode}")
        legibles = [n for n in (r.stdout or "").split("\0")
                    if n and _FILTRO_LECTURA(n)]
        if not legibles:
            return Resultado(True, "(sin cambios legibles)", detalle=accion)
        argv += ["--", *legibles]
    try:
        r = subprocess.run(argv, cwd=str(proyecto().raiz), capture_output=True,
                           text=True, timeout=30, shell=False, env=entorno)
    except Exception as exc:
        return Resultado(False, f"git falló: {exc}")
    salida = (r.stdout or r.stderr or "").strip()
    limite = max(1, min(int(accion_args.get("limite") or 12000), 50000))
    if len(salida) > limite:
        salida = salida[:limite] + f"\n… [salida limitada a {limite} caracteres]"
    return Resultado(r.returncode == 0,
                     salida or ("(sin cambios)" if r.returncode == 0
                                else f"git falló (código {r.returncode})"),
                     detalle=accion,
                     diff=salida if accion.startswith("diff") else "")


registrar(Herramienta(
    nombre="git", firma="git(accion='estado', objetivo='', ruta='', limite=12000)",
    descripcion="git de solo lectura: estado | diff | diff_staged | log | show | blame.",
    fn=_git, args=("accion",)))


# ══════════════════════════════════════════════════════════════════════
#  PREVIEW LOCAL — abre un puerto SOLO en la interfaz loopback
# ══════════════════════════════════════════════════════════════════════

class _PreviewHandler(BaseHTTPRequestHandler):
    """Sirve únicamente archivos bajo la raíz validada del preview.

    `SimpleHTTPRequestHandler` resuelve rutas razonablemente bien, pero este
    handler además rechaza symlinks y evita que un preview de un archivo
    termine exponiendo a sus vecinos. La revalidación con `lstat` se hace justo
    antes de cada lectura: protege contra cambios cooperativos del árbol, pero
    no pretende ser una sandbox contra un atacante que gane una carrera TOCTOU.
    """

    server: "_PreviewHTTPServer"

    def log_message(self, *_args) -> None:
        return

    def do_HEAD(self) -> None:
        self._responder(cuerpo=False)

    def do_GET(self) -> None:
        self._responder(cuerpo=True)

    def _responder(self, cuerpo: bool) -> None:
        partes = urlsplit(self.path)
        if partes.scheme or partes.netloc or "\x00" in partes.path:
            self.send_error(400, "ruta inválida")
            return
        try:
            relativa = unquote(partes.path).lstrip("/")
            if self.server.archivo is not None:
                if relativa not in ("", self.server.archivo.name):
                    self.send_error(404, "no encontrado")
                    return
                destino = self.server.archivo
            else:
                segmentos = [p for p in posixpath.normpath(relativa).split("/")
                             if p not in ("", ".")]
                destino = self.server.raiz.joinpath(*segmentos)
            if not _preview_sin_symlinks(destino, self.server.raiz):
                self.send_error(404, "no encontrado")
                return
            destino = destino.resolve()
            destino.relative_to(self.server.raiz)
        except (OSError, ValueError, UnicodeError):
            self.send_error(404, "no encontrado")
            return

        if not destino.is_file():
            if self.server.archivo is None and destino.is_dir():
                self._listar(destino, relativa, cuerpo)
            else:
                self.send_error(404, "no encontrado")
            return
        try:
            tamano = destino.stat().st_size
            if tamano > _PREVIEW_MAX_BYTES:
                self.send_error(413, "archivo demasiado grande")
                return
            datos = destino.read_bytes()
        except OSError:
            self.send_error(404, "no encontrado")
            return
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(destino))[0]
                         or "application/octet-stream")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        if cuerpo:
            self.wfile.write(datos)

    def _listar(self, carpeta: Path, relativa: str, cuerpo: bool) -> None:
        try:
            entradas = sorted(carpeta.iterdir(), key=lambda p: (not p.is_dir(), p.name))
        except OSError:
            self.send_error(404, "no encontrado")
            return
        base = "/" + (relativa.strip("/") + "/" if relativa.strip("/") else "")
        enlaces = []
        for entrada in entradas:
            try:
                # No se siguen enlaces al generar el índice; de lo contrario
                # un enlace creado después de arrancar podría convertirse en
                # una ruta servible.
                if entrada.is_symlink() or not _preview_sin_symlinks(
                        entrada, self.server.raiz):
                    continue
                real = entrada.resolve()
                real.relative_to(self.server.raiz)
            except (OSError, ValueError):
                continue
            nombre = entrada.name + ("/" if entrada.is_dir() else "")
            enlaces.append(f'<li><a href="{html.escape(base + entrada.name)}">'
                           f"{html.escape(nombre)}</a></li>")
        datos = ("<!doctype html><meta charset=utf-8><title>FluxCode preview</title>"
                 + "<ul>" + "".join(enlaces) + "</ul>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        if cuerpo:
            self.wfile.write(datos)


def _preview_sin_symlinks(destino: Path, raiz: Path) -> bool:
    """Comprueba con `lstat` cada componente de una ruta de preview.

    Se usa antes de resolver la ruta original y de nuevo justo antes de
    servirla. No sigue enlaces y por eso cubre tanto el enlace solicitado como
    cualquier componente interno de la ruta.
    """
    try:
        destino_abs = Path(os.path.abspath(os.fspath(destino)))
        raiz_abs = Path(os.path.abspath(os.fspath(raiz)))
        destino_abs.relative_to(raiz_abs)
        actual = raiz_abs
        for componente in destino_abs.relative_to(raiz_abs).parts:
            actual /= componente
            info = os.lstat(actual)
            if stat.S_ISLNK(info.st_mode):
                return False
        return not stat.S_ISLNK(os.lstat(raiz_abs).st_mode)
    except (OSError, ValueError):
        return False


class _PreviewHTTPServer(HTTPServer):
    allow_reuse_address = False

    def __init__(self, raiz: Path, archivo: Path | None, puerto: int):
        super().__init__(("127.0.0.1", puerto), _PreviewHandler)
        self.raiz = raiz
        self.archivo = archivo


def _detener_preview() -> Resultado:
    global _PREVIEW_SERVER, _PREVIEW_THREAD, _PREVIEW_ID
    with _PREVIEW_LOCK:
        servidor, hilo = _PREVIEW_SERVER, _PREVIEW_THREAD
        if servidor is None:
            return Resultado(True, "no había un preview activo", detalle="detenido")
        _PREVIEW_SERVER = _PREVIEW_THREAD = None
        _PREVIEW_ID = ""
    try:
        servidor.shutdown()
        servidor.server_close()
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=2)
    except OSError as exc:
        return Resultado(False, f"no pude detener el preview: {exc}")
    return Resultado(True, "preview local detenido", detalle="detenido")


def _preview_web(ruta: str = ".", accion: str = "iniciar",
                 puerto: int = 0, **_) -> Resultado:
    """Levanta o detiene un servidor HTTP local, sin túneles ni red externa."""
    global _PREVIEW_SERVER, _PREVIEW_THREAD, _PREVIEW_ID
    accion_normalizada = str(accion).strip().lower()
    if accion_normalizada in {"off", "stop", "detener", "cerrar"}:
        return _detener_preview()
    if accion_normalizada not in {"", "on", "start", "iniciar"}:
        return Resultado(False, "acción inválida; usa iniciar u off")
    try:
        puerto = int(puerto or 0)
    except (TypeError, ValueError):
        return Resultado(False, "el puerto debe ser un entero entre 0 y 65535")
    if not 0 <= puerto <= 65535:
        return Resultado(False, "el puerto debe ser un entero entre 0 y 65535")
    try:
        # Validar la ruta textual antes de `resolve()`: resolver primero haría
        # desaparecer el enlace interno y permitiría aceptarlo por accidente.
        original = Path(str(ruta)).expanduser()
        original = original if original.is_absolute() else proyecto().raiz / original
        original = Path(os.path.abspath(os.fspath(original)))
        try:
            original.relative_to(proyecto().raiz)
        except ValueError:
            # Deja que el validador existente produzca el mensaje de frontera
            # del proyecto, en vez de reportar un traversal como symlink.
            destino = proyecto().resolver(ruta)
        if not _preview_sin_symlinks(original, proyecto().raiz):
            return Resultado(False, "el preview no acepta enlaces simbólicos")
        destino = proyecto().resolver(ruta)
    except PermisoDenegado as exc:
        return Resultado(False, str(exc))
    if not destino.exists():
        return Resultado(False, f"{ruta} no existe")
    if destino.is_symlink():
        return Resultado(False, "el preview no acepta enlaces simbólicos")
    if destino.is_file() and destino.stat().st_size > _PREVIEW_MAX_BYTES:
        return Resultado(False, f"el archivo supera el límite de {_PREVIEW_MAX_BYTES} bytes")
    if not destino.is_file() and not destino.is_dir():
        return Resultado(False, f"{ruta} no es un archivo ni una carpeta")
    try:
        raiz = destino if destino.is_dir() else destino.parent
        archivo = destino if destino.is_file() else None
        with _PREVIEW_LOCK:
            if _PREVIEW_SERVER is not None:
                return Resultado(False, "ya hay un preview activo; usa preview(off)")
            servidor = _PreviewHTTPServer(raiz, archivo, puerto)
            identificador = uuid.uuid4().hex[:12]
            hilo = threading.Thread(target=servidor.serve_forever,
                                    name="novacode-preview", daemon=True)
            _PREVIEW_SERVER = servidor
            _PREVIEW_THREAD = hilo
            _PREVIEW_ID = identificador
            hilo.start()
        url = f"http://localhost:{servidor.server_address[1]}/"
        return Resultado(True, f"preview local activo: {url} (id {identificador})",
                         detalle=url)
    except (OSError, ValueError, RuntimeError) as exc:
        # `Thread.start()` puede fallar después de abrir el socket. Nunca
        # dejamos un servidor huérfano ni referencias globales a un preview
        # que el usuario no puede detener.
        servidor_fallido = locals().get("servidor")
        with _PREVIEW_LOCK:
            if servidor_fallido is not None and _PREVIEW_SERVER is servidor_fallido:
                _PREVIEW_SERVER = _PREVIEW_THREAD = None
                _PREVIEW_ID = ""
        if servidor_fallido is not None:
            servidor_fallido.server_close()
        return Resultado(False, f"no pude iniciar el preview: {exc}")


registrar(Herramienta(
    nombre="preview", firma="preview(ruta='.', accion='iniciar', puerto=0)",
    descripcion=("Sirve un archivo o carpeta SOLO en localhost con un puerto "
                 "efímero por defecto. Usa accion='detener' para cerrarlo; "
                 "no crea túneles públicos."),
    fn=_preview_web, muta=True, args=("ruta", "accion", "puerto")))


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


def _patch(ruta: str, parche: str = "", **_) -> Resultado:
    """Aplica todos los hunks de un unified diff, o ninguno."""
    try:
        p = proyecto().resolver(ruta)
        antes = p.read_text(encoding="utf-8", errors="surrogateescape")
    except (OSError, UnicodeError, PermisoDenegado) as exc:
        return Resultado(False, f"no pude preparar patch: {exc}")
    if not parche.strip():
        return Resultado(False, "patch necesita un unified diff")
    lineas = antes.splitlines(keepends=True)
    hunks = []
    actual = None
    for linea in parche.splitlines(keepends=True):
        if linea.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", linea)
            if not m:
                return Resultado(False, f"hunk inválido: {linea.strip()}")
            actual = [int(m.group(1)), int(m.group(2) or 1),
                      int(m.group(3)), int(m.group(4) or 1), []]
            hunks.append(actual)
        elif actual is not None and linea[:1] in (" ", "+", "-"):
            actual[4].append((linea[0], linea[1:]))
        elif linea.startswith(("---", "+++", "\\ No newline")):
            continue
        elif linea.strip():
            return Resultado(False, f"línea de patch inválida: {linea.strip()}")
    if not hunks:
        return Resultado(False, "patch no contiene hunks")

    # Validar primero toda la declaración: un parche parcial nunca debe tocar
    # el archivo. Los conteos del encabezado son parte del contrato unified
    # diff, no un comentario para el lector.
    anterior_fin = -1
    for viejo, cuenta_vieja, nuevo, cuenta_nuevo, cambios in hunks:
        reales_viejos = sum(marca in (" ", "-") for marca, _ in cambios)
        reales_nuevos = sum(marca in (" ", "+") for marca, _ in cambios)
        if (reales_viejos != cuenta_vieja or reales_nuevos != cuenta_nuevo):
            return Resultado(False, "conteos declarados del hunk no coinciden")
        if viejo < (0 if cuenta_vieja == 0 else 1) or nuevo < (0 if cuenta_nuevo == 0 else 1):
            return Resultado(False, "rango inválido en hunk")
        if cuenta_vieja and viejo + cuenta_vieja - 1 > len(lineas):
            return Resultado(False, "rango del hunk fuera del archivo")
        if not cuenta_vieja and viejo > len(lineas) + 1:
            return Resultado(False, "rango de inserción fuera del archivo")
        if viejo <= anterior_fin:
            return Resultado(False, "hunks fuera de orden o solapados")
        anterior_fin = viejo + cuenta_vieja - 1

    salida = list(lineas)
    desplazamiento = 0
    for inicio, cuenta_vieja, _, _, cambios in hunks:
        posicion = (0 if cuenta_vieja == 0 and inicio == 0 else inicio - 1)
        posicion += desplazamiento
        esperadas = [texto for marca, texto in cambios if marca != "+"]
        if salida[posicion:posicion + len(esperadas)] != esperadas:
            return Resultado(False, "un hunk no coincide; no se modificó el archivo")
        reemplazo = [texto for marca, texto in cambios if marca != "-"]
        salida[posicion:posicion + len(esperadas)] = reemplazo
        desplazamiento += len(reemplazo) - len(esperadas)
    despues = "".join(salida)
    if despues == antes:
        return Resultado(True, "el archivo ya estaba así", detalle="sin cambios")
    try:
        modo = p.stat().st_mode & 0o7777
        fd, nombre = tempfile.mkstemp(dir=str(p.parent), prefix=".novacode-patch-")
        temporal = Path(nombre)
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(despues)
        os.chmod(temporal, modo)
        os.replace(temporal, p)
    except OSError as exc:
        try:
            temporal.unlink(missing_ok=True)
        except Exception:
            pass
        return Resultado(False, f"no pude aplicar patch: {exc}")
    rel = proyecto().rel(p)
    return Resultado(True, f"{rel} parcheado", detalle=f"{len(hunks)} hunks",
                     diff=_diff_texto(rel, antes, despues), archivos=[rel])


registrar(Herramienta(
    nombre="patch", firma="patch(ruta, parche)",
    descripcion="Aplica varios hunks de un unified diff de forma atómica.",
    fn=_patch, muta=True, args=("ruta", "parche")))


def restaurar_archivo(rel: str, contenido: bytes | None) -> Resultado:
    """Restaura un snapshot binario; solo recibe rutas ya relativas."""
    try:
        p = proyecto().resolver(rel)
        if contenido is None:
            if p.exists():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, nombre = tempfile.mkstemp(dir=str(p.parent), prefix=".novacode-revert-")
            temporal = Path(nombre)
            with os.fdopen(fd, "wb") as f:
                f.write(contenido)
            os.replace(temporal, p)
        return Resultado(True, f"{rel} restaurado", archivos=[rel])
    except (OSError, PermisoDenegado) as exc:
        return Resultado(False, f"no pude restaurar {rel}: {exc}")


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
