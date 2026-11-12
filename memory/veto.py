"""Temas que Duvan pidió no volver a recordar.

Nova sabía guardar y sabía buscar, pero no sabía *dejar de saber*. Su única
herramienta de memoria era `save_memory`, así que cuando le decían "olvida
las persianas" hacía lo único que podía: guardar «persianas: olvidado». Cada
intento de borrarlo lo hacía más visible, porque esa entrada volvía a salir
en el prompt bajo el título "Active Projects / Goals".

Este módulo es la otra mitad de `forget`. `forget` borra lo que ya está; el
veto impide que vuelva a entrar. Sin él, la siguiente frase que mencione el
tema lo reinstala.

La lista vive en `config/memoria_vetada.txt`, un término por línea. Se lee
del disco cada vez que cambia el archivo, así que se puede editar a mano sin
reiniciar Nova.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from threading import Lock

BASE_DIR  = Path(__file__).resolve().parent.parent
VETO_PATH = BASE_DIR / "config" / "memoria_vetada.txt"

_lock  = Lock()
_cache: list[str] = []
_mtime: float = -1.0


def _normalizar(texto: str) -> str:
    """Minúsculas y sin tildes: 'Persianas' y 'persiana' colisionan igual."""
    if not isinstance(texto, str):
        texto = str(texto)
    plano = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


def variantes(termino: str) -> set[str]:
    """El término y su singular.

    En español el singular es prefijo del plural, así que buscar «persiana»
    encuentra también «persianas» — pero al revés no. Sin esto, pedir
    "olvida las persianas" deja vivo todo lo que diga "la persiana".
    """
    aguja = _normalizar(termino).strip()
    if not aguja:
        return set()
    formas = {aguja}
    if aguja.endswith("es") and len(aguja) > 4:
        formas.add(aguja[:-2])
    if aguja.endswith("s") and len(aguja) > 3:
        formas.add(aguja[:-1])
    return formas


def terminos() -> list[str]:
    """Términos vetados, ya normalizados. Relee el archivo si cambió."""
    global _cache, _mtime
    try:
        stat = VETO_PATH.stat()
    except OSError:
        return []

    with _lock:
        if stat.st_mtime != _mtime:
            lineas = VETO_PATH.read_text(encoding="utf-8").splitlines()
            _cache = [_normalizar(l).strip() for l in lineas
                      if l.strip() and not l.lstrip().startswith("#")]
            _mtime = stat.st_mtime
        return list(_cache)


def esta_vetado(*textos: object) -> bool:
    """True si alguno de los textos menciona un tema vetado."""
    lista = terminos()
    if not lista:
        return False
    junto = _normalizar(" ".join(str(t) for t in textos if t))
    return any(forma in junto
               for term in lista
               for forma in variantes(term))


def vetar(termino: str) -> bool:
    """Añade un término. False si estaba ya (comparando normalizado)."""
    termino = (termino or "").strip()
    if not termino:
        return False
    if _normalizar(termino) in terminos():
        return False

    VETO_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        anterior = ""
        if VETO_PATH.exists():
            anterior = VETO_PATH.read_text(encoding="utf-8")
            if anterior and not anterior.endswith("\n"):
                anterior += "\n"
        VETO_PATH.write_text(anterior + termino + "\n", encoding="utf-8")
        globals()["_mtime"] = -1.0     # fuerza relectura
    return True


def listar() -> list[str]:
    """Los términos tal y como están escritos en el archivo (para decirlos)."""
    try:
        lineas = VETO_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [l.strip() for l in lineas
            if l.strip() and not l.lstrip().startswith("#")]
