"""Los comandos con barra. Lo que no se le pide al modelo.

Todo lo que aquí se resuelve es determinista: cambiar de carpeta, ver el
diff, vaciar la conversación. Pasar eso por el modelo sería lento, caro y
—lo peor— incierto: `/clear` tiene que vaciar la conversación siempre, no
cuando al modelo le parezca.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from nova.novacode import render, session, tools

# Devuelto por un comando que debe cerrar el REPL.
SALIR = "__salir__"


def es_comando(texto: str) -> bool:
    return texto.startswith("/")


def ejecutar(agente, linea: str) -> str | None:
    partes = linea[1:].split(maxsplit=1)
    nombre = (partes[0] if partes else "").lower()
    resto = partes[1].strip() if len(partes) > 1 else ""

    fn = _COMANDOS.get(nombre)
    if fn is None:
        render.aviso(f"No conozco /{nombre}. Prueba /help.")
        return None
    return fn(agente, resto)


# ── Comandos ──────────────────────────────────────────────────────────

def _help(agente, resto: str) -> None:
    render.console.print()
    for nombre, ayuda in _AYUDA.items():
        render.console.print(f"  [bold cyan]/{nombre:<10}[/] "
                             f"[grey50]{ayuda}[/]")
    render.console.print()
    render.info("Ctrl-C corta lo que esté haciendo · Ctrl-D sale")


def _salir(agente, resto: str) -> str:
    agente.sesion.guardar()
    render.info(f"Sesión guardada: {agente.sesion.id}")
    return SALIR


def _clear(agente, resto: str) -> None:
    agente.sesion.limpiar()
    agente.estado.archivos_tocados.clear()
    render.info("Conversación vaciada. El proyecto sigue siendo el mismo.")


def _model(agente, resto: str) -> None:
    if not resto:
        try:
            from nova.brain.ollama_client import get_ollama
            modelos = get_ollama().list_models()
        except Exception as exc:
            render.aviso(f"no pude listar los modelos: {exc}")
            return
        render.console.print()
        for m in modelos:
            nombre = m if isinstance(m, str) else m.get("name", str(m))
            marca = "→" if nombre == agente.modelo else " "
            render.console.print(f"  {marca} {nombre}")
        return
    agente.modelo = resto
    agente.sesion.modelo = resto
    render.info(f"Ahora uso {resto}")


def _files(agente, resto: str) -> None:
    tocados = sorted(agente.estado.archivos_tocados)
    if not tocados:
        render.info("Todavía no he tocado ningún archivo.")
        return
    render.console.print()
    for f in tocados:
        render.console.print(f"  [green]{f}[/]")


def _diff(agente, resto: str) -> None:
    r = tools._git("diff")
    if not r.salida.strip() or r.salida == "(sin cambios)":
        render.info("Sin cambios sin commitear.")
        return
    render.diff(r.salida, compacto=False, maximo=500)


def _estado(agente, resto: str) -> None:
    r = tools._git("estado")
    render.console.print()
    for linea in r.salida.splitlines():
        render.console.print(f"  [grey50]{linea}[/]")


def _cd(agente, resto: str) -> None:
    if not resto:
        render.info(f"Proyecto: {agente.proyecto.raiz}")
        return
    destino = Path(resto).expanduser()
    if not destino.is_absolute():
        destino = agente.proyecto.raiz / destino
    if not destino.is_dir():
        render.aviso(f"{destino} no es una carpeta")
        return
    agente.proyecto = tools.usar_proyecto(destino)
    agente.sesion.raiz = agente.proyecto.raiz
    agente.sesion.contexto_proyecto(refrescar=True)
    render.info(f"Proyecto: {agente.proyecto.raiz}")


def _index(agente, resto: str) -> None:
    """Indexa el proyecto para que `buscar_codigo` funcione."""
    render.info("Indexando… (la primera vez tarda)")
    try:
        from nova.code.index import indexar_proyecto
        inicio = time.time()
        r = indexar_proyecto(agente.proyecto.raiz)
    except Exception as exc:
        render.aviso(f"no pude indexar: {exc}")
        return
    render.info(f"{r} en {time.time() - inicio:.0f}s")


def _context(agente, resto: str) -> None:
    s = agente.sesion
    ctx = s.contexto()
    usados = int(sum(len(m["content"]) / session.CHARS_POR_TOKEN for m in ctx))
    render.console.print()
    render.console.print(f"  [grey50]turnos:[/] {len(s.turnos)}")
    render.console.print(f"  [grey50]sin podar:[/] ~{s.tokens_aprox} tokens")
    render.console.print(f"  [grey50]al modelo:[/] ~{usados} de "
                         f"{s.presupuesto} tokens de presupuesto")
    if s.podados:
        render.console.print(f"  [yellow]recortes:[/] {s.podados}")


def _tools(agente, resto: str) -> None:
    render.console.print()
    for h in tools.catalogo().values():
        marca = "[yellow]permiso[/]" if h.muta else "[grey50]libre  [/]"
        render.console.print(f"  {marca}  [bold]{h.firma}[/]")
        render.console.print(f"           [grey50]{h.descripcion}[/]")


def _auto(agente, resto: str) -> None:
    """Autoriza de golpe, o revoca. El equivalente a bajar la guardia."""
    if resto.lower() in ("off", "no", "reset"):
        agente.estado.siempre.clear()
        render.info("Vuelvo a preguntar antes de cada escritura.")
        return
    mutantes = {h.nombre for h in tools.catalogo().values() if h.muta}
    agente.estado.siempre.update(mutantes)
    render.aviso("No preguntaré más en esta sesión: puedo editar, escribir "
                 "y ejecutar sin confirmación. /auto off lo revierte.")


def _resume(agente, resto: str) -> None:
    recientes = session.sesiones_recientes()
    if not recientes:
        render.info("No hay sesiones guardadas.")
        return
    if not resto:
        render.console.print()
        for s in recientes:
            cuando = time.strftime("%d %b %H:%M", time.localtime(s["actualizada"]))
            render.console.print(
                f"  [cyan]{s['id']}[/]  [grey50]{cuando}  "
                f"{s['turnos']:>3} turnos[/]  {s['titulo']}")
        render.info("\n  /resume <id> para retomarla")
        return

    cargada = session.Sesion.cargar(resto)
    if cargada is None:
        render.aviso(f"No encuentro la sesión {resto}")
        return
    agente.sesion = cargada
    agente.proyecto = tools.usar_proyecto(cargada.raiz)
    render.info(f"Retomada {cargada.id}: {len(cargada.turnos)} turnos "
                f"sobre {cargada.raiz.name}")


def _guardar(agente, resto: str) -> None:
    ruta = agente.sesion.guardar()
    render.info(f"Guardada en {ruta}")


_COMANDOS = {
    "help": _help, "h": _help, "?": _help,
    "exit": _salir, "quit": _salir, "q": _salir, "salir": _salir,
    "clear": _clear, "nuevo": _clear,
    "model": _model, "modelo": _model,
    "files": _files, "archivos": _files,
    "diff": _diff,
    "status": _estado, "estado": _estado,
    "cd": _cd,
    "index": _index, "indexar": _index,
    "context": _context, "contexto": _context,
    "tools": _tools, "herramientas": _tools,
    "auto": _auto,
    "resume": _resume, "sesiones": _resume,
    "save": _guardar, "guardar": _guardar,
}

_AYUDA = {
    "help": "esta ayuda",
    "clear": "vacía la conversación (el proyecto sigue igual)",
    "context": "cuánto contexto llevas gastado",
    "model": "lista modelos, o /model <nombre> para cambiar",
    "cd": "cambia de proyecto, o lo enseña",
    "index": "indexa el proyecto para buscar_codigo",
    "files": "archivos tocados en esta sesión",
    "diff": "git diff del proyecto",
    "status": "git status",
    "tools": "qué herramientas tengo y cuáles piden permiso",
    "auto": "deja de preguntar (o /auto off para volver a preguntar)",
    "resume": "lista sesiones, o /resume <id> para retomar una",
    "save": "guarda la sesión ahora",
    "exit": "salir",
}
