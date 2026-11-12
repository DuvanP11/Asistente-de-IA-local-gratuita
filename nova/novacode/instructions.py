"""Instrucciones del proyecto: `AGENTS.md` y `CLAUDE.md`, completos.

Antes de este módulo el agente solo veía un fragmento de 700 caracteres del
primer `AGENTS.md`, y nada de los subdirectorios. Eso convertía las
instrucciones en decoración: las reglas de estilo, los comandos de prueba y
las rutas que el usuario escribe allí nunca llegaban al modelo.

Tres decisiones que no son obvias:

**Se leen enteros, con tope.** Un `AGENTS.md` de 300 líneas entra completo
hasta 20 000 caracteres. Si se recorta, se avisa: un archivo truncado en
silencio es peor que no cargarlo, porque el usuario cree que el agente lo
leyó.

**El orden es estable y sin duplicados.** Global, raíz, subdirectorios,
rutas extra. Un mismo archivo enlazado dos veces se lee una vez, y nunca
gana el contenido de un `CLAUDE.md` de un subdirectorio sobre el de la raíz.

**El filtro de lectura también aplica aquí.** Un `denegar leer AGENTS.md`
no puede saltarse por la puerta del system prompt, igual que no se salta
por el resumen del proyecto.
"""

from __future__ import annotations

import os
from pathlib import Path

NOMBRES = ("AGENTS.md", "CLAUDE.md")
TOPE_POR_ARCHIVO = 20_000
# Varios archivos pueden sumar más de lo que cabe en el contexto. El tope
# total evita que las instrucciones se coman el proyecto.
TOPE_TOTAL = 24_000
PROFUNDIDAD = 2

# Directorios que nunca contienen instrucciones útiles y sí muchos archivos.
_IGNORAR = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", "venv", ".venv",
    "dist", "build", ".next", ".cache", "coverage", "vendor",
}


def _candidatos(raiz: Path, extra, avisos: list[str]) -> list[Path]:
    rutas: list[Path] = []

    # 1. Instrucciones globales: valen para todos los proyectos.
    global_ = Path.home() / ".config" / "novacode"
    for nombre in NOMBRES:
        p = global_ / nombre
        if p.is_file():
            rutas.append(p)

    # 2. Raíz del proyecto.
    for nombre in NOMBRES:
        p = raiz / nombre
        if p.is_file():
            rutas.append(p)

    # 3. Subdirectorios hasta PROFUNDIDAD, en orden alfabético. Ordenar hace
    #    que dos ejecuciones den el mismo prompt; el modelo lo agradece.
    def recorrer(carpeta: Path, nivel: int) -> None:
        if nivel > PROFUNDIDAD:
            return
        try:
            hijos = sorted(
                (p for p in carpeta.iterdir()
                 if p.is_dir() and not p.name.startswith(".")
                 and p.name not in _IGNORAR),
                key=lambda p: p.name)
        except OSError:
            return
        for hijo in hijos:
            if hijo.is_symlink():
                continue          # un enlace puede apuntar fuera del proyecto
            for nombre in NOMBRES:
                p = hijo / nombre
                if p.is_file():
                    rutas.append(p)
            recorrer(hijo, nivel + 1)

    recorrer(raiz, 1)

    # 4. Rutas explícitas de la configuración (`instrucciones`).
    for bruta in extra or ():
        texto = str(bruta).strip()
        if not texto:
            continue
        if "://" in texto:
            avisos.append(
                f"instrucciones: {texto} es una URL; las remotas no se "
                "descargan (el agente es local-first)")
            continue
        p = Path(os.path.expanduser(texto))
        if not p.is_absolute():
            p = raiz / p
        if p.is_file():
            rutas.append(p)
        else:
            avisos.append(f"instrucciones: no existe {texto}")

    return rutas


def descubrir(raiz: str | Path, extra=()) -> tuple[list[Path], list[str]]:
    """Archivos de instrucciones en orden estable, sin repetir."""
    raiz = Path(raiz).resolve()
    global_dir = (Path.home() / ".config" / "novacode").resolve()
    avisos: list[str] = []
    vistos: set[Path] = set()
    rutas: list[Path] = []
    for p in _candidatos(raiz, extra, avisos):
        try:
            real = p.resolve()
        except OSError:
            continue
        # Las instrucciones globales son la única excepción intencionada a
        # estar dentro del proyecto. Las rutas extra y los enlaces del árbol
        # siguen sin poder inyectar archivos externos.
        es_global = p.parent.resolve() == global_dir
        if not es_global and real != raiz and raiz not in real.parents:
            avisos.append(f"instrucciones: {p.name} apunta fuera del proyecto; omitido")
            continue
        if real in vistos:
            continue
        vistos.add(real)
        rutas.append(real)
    return rutas, avisos


def cargar(raiz: str | Path, extra=(), filtro=None,
           tope: int = TOPE_POR_ARCHIVO,
           tope_total: int = TOPE_TOTAL) -> tuple[str, list[str]]:
    """Devuelve el bloque de instrucciones y los avisos para el usuario.

    `filtro` recibe la ruta relativa al proyecto y devuelve si puede leerse.
    Los archivos globales (fuera del proyecto) no pasan por él: no son del
    proyecto y no hay regla relativa que los cubra.
    """
    raiz = Path(raiz).resolve()
    rutas, avisos = descubrir(raiz, extra)
    bloques: list[str] = []

    for p in rutas:
        dentro = p == raiz or raiz in p.parents
        if dentro:
            rel = p.relative_to(raiz).as_posix()
            if filtro is not None and not filtro(rel):
                avisos.append(f"instrucciones: {rel} está denegado; omitido")
                continue
        else:
            rel = str(p)

        try:
            texto = p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            avisos.append(f"instrucciones: no pude leer {rel} ({exc})")
            continue

        if len(texto) > tope:
            texto = texto[:tope]
            avisos.append(
                f"instrucciones: {rel} recortado a {tope} caracteres")
        bloques.append(f"--- {rel} ---\n{texto.rstrip()}\n")

    juntas = "\n".join(bloques).strip()
    if len(juntas) > tope_total:
        avisos.append(
            f"instrucciones: el conjunto supera {tope_total} caracteres; "
            "se recortó")
        juntas = juntas[:tope_total]
    return juntas, avisos
