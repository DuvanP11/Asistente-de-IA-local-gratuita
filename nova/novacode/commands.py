"""Los comandos con barra. Lo que no se le pide al modelo.

Todo lo que aquí se resuelve es determinista: cambiar de carpeta, ver el
diff, vaciar la conversación. Pasar eso por el modelo sería lento, caro y
—lo peor— incierto: `/clear` tiene que vaciar la conversación siempre, no
cuando al modelo le parezca.
"""

from __future__ import annotations

import shlex
import subprocess
import time
from pathlib import Path

from nova.novacode import config, permissions, render, session, tools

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
    tools._detener_preview()
    agente.sesion.guardar()
    render.info(f"Sesión guardada: {agente.sesion.id}")
    return SALIR


def _clear(agente, resto: str) -> None:
    agente.sesion.limpiar()
    agente.estado.archivos_tocados.clear()
    agente.estado.previos.clear()
    agente.sesion.previos.clear()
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
    # Las reglas son del proyecto: las del anterior seguían vigentes tras
    # cambiar de carpeta y las del nuevo nunca se leían. `cambiar_proyecto`
    # carga y valida el novacode.json del destino ANTES de moverse, así que un
    # archivo roto no deja el proyecto nuevo con la política vieja.
    try:
        agente.cambiar_proyecto(destino)
    except (config.ConfigInvalida, permissions.PermisoInvalido, OSError,
            ValueError) as exc:
        render.aviso(f"no cambio de proyecto: novacode.json inválido ({exc})")
        return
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
    if s.resumen:
        cola = max(0, len(s.turnos) - s.corte)
        render.console.print(f"  [grey50]compactado:[/] resumen activo, "
                             f"cola literal de {cola} turnos")


def _compactar(agente, resto: str) -> None:
    agente.compactar(forzar=True)


def _preview(agente, resto: str) -> None:
    """Preview explícito del usuario; no permite rutas fuera del proyecto."""
    if resto.strip().lower() in ("off", "stop", "detener", "cerrar"):
        resultado = tools._detener_preview()
    else:
        ruta = resto.strip() or "."
        resultado = tools._preview_web(ruta=ruta)
    (render.info if resultado.ok else render.error)(resultado.salida)


def _tools(agente, resto: str) -> None:
    render.console.print()
    for h in tools.catalogo().values():
        marca = "[yellow]permiso[/]" if h.muta else "[grey50]libre  [/]"
        render.console.print(f"  {marca}  [bold]{h.firma}[/]")
        render.console.print(f"           [grey50]{h.descripcion}[/]")


def _revertir(agente, resto: str) -> None:
    agente.revertir()


def _skill(agente, resto: str) -> None:
    if not resto:
        activos = ", ".join(sorted(agente.skills_activas)) or "ninguna"
        render.info(f"Skills activas: {activos}")
        return
    if agente.activar_skill(resto.split()[0]):
        render.info(f"Skill activa: {resto.split()[0]} (se inyectará en el próximo turno)")
    else:
        render.aviso(f"No encuentro la skill local «{resto.split()[0]}»")


def _agente(agente, resto: str) -> None:
    nombre = resto.split()[0] if resto else ""
    if not nombre:
        render.info("Subagente activo: " + (agente.agente_activo or "ninguno"))
        return
    if nombre not in agente.config.agentes:
        render.aviso(f"No encuentro el subagente declarativo «{nombre}»")
        return
    definicion = agente.config.agentes[nombre]
    if not isinstance(definicion, dict):
        render.aviso(f"La definición de «{nombre}» no es un objeto")
        return
    agente.agente_activo = nombre
    render.info(f"Subagente activo: {nombre} (comparte sesión y permisos)")



def _permisos(agente, resto: str) -> None:
    """Qué está permitido, prohibido y por preguntar, ahora mismo."""
    render.console.print()
    if not agente.reglas:
        render.console.print("  [grey50]sin reglas: lo que muta pregunta[/]")
    for numero, regla in enumerate(agente.reglas, 1):
        color = {"permitir": "green", "denegar": "red"}.get(regla.efecto,
                                                            "yellow")
        render.console.print(f"  {numero:>2}. [{color}]{regla.efecto:<9}[/]"
                             f"[bold]{regla.accion}[/] sobre {regla.recurso}")
    if agente.estado.siempre:
        render.console.print(f"  [grey50]sesión:[/] "
                             f"{', '.join(sorted(agente.estado.siempre))}")
    render.console.print()
    render.info("Si dos reglas coinciden, gana la de más abajo "
                "(la última). /permitir añade una al final.")


def _permitir(agente, resto: str) -> None:
    """Guarda una regla: las que autorizan, en la global; el resto, local."""
    # `shlex` y no `split()`: `/permitir ejecutar "pytest -q *"` llegaba como
    # cuatro trozos y el recurso se cortaba en `pytest` (o se guardaba una
    # regla que no era la que el usuario escribió).
    try:
        partes = shlex.split(resto)
    except ValueError as exc:
        render.error(f"no pude leer la regla: {exc}")
        return
    if len(partes) < 2:
        render.aviso("Uso: /permitir <herramienta> <recurso> "
                     "[permitir|denegar]")
        render.info("Ejemplo: /permitir editar 'docs/**'  "
                    "(edita la documentación sin preguntar)")
        return
    if len(partes) > 3:
        render.aviso("Demasiadas partes: el recurso con espacios va entre "
                     "comillas. Ejemplo: /permitir ejecutar \"pytest -q *\"")
        return

    accion, recurso = partes[0], partes[1]
    efecto = partes[2] if len(partes) > 2 else "permitir"
    if accion not in tools.catalogo() and accion != "leer":
        render.aviso(f"«{accion}» no es una herramienta; usa una de: "
                     + ", ".join(sorted(tools.catalogo())))
        return
    try:
        regla = permissions.normalizar(
            [{"action": accion, "resource": recurso,
              "effect": efecto}])[0]
    except permissions.PermisoInvalido as exc:
        render.error(str(exc))
        return
    if (regla.efecto == permissions.PREGUNTAR
            and regla.accion in ("buscar", "buscar_codigo", "arbol", "git")
            and regla.recurso != "**"):
        # En un barrido el recurso que llega al motor es `**`; para archivos
        # concretos la regla tiene que ser sobre `leer` (que sí los cubre).
        render.aviso("sobre un barrido la regla solo casa con recurso `**`; "
                     "para archivos concretos usa `leer <ruta>`")

    # Una regla que AUTORIZA escribir o ejecutar va a la config global: si se
    # escribiera en novacode.json, el archivo que un repo clonado puede traer
    # pasaría a conceder ejecución. Quien teclea `/permitir` decide a nivel de
    # máquina. Las que restringen siguen siendo del proyecto.
    herramienta = tools.catalogo().get(regla.accion)
    mutante = regla.accion == "*" or bool(herramienta and herramienta.muta)
    destino = (config.ruta_global()
               if mutante and regla.efecto == permissions.PERMITIR
               else config.ruta_proyecto(agente.proyecto.raiz))
    try:
        ruta = config.agregar_regla_en(destino, regla.accion,
                                       regla.recurso, regla.efecto)
    except (config.ConfigInvalida, OSError) as exc:
        render.error(f"no pude guardar la regla: {exc}")
        return

    total = agente.recargar_reglas()
    donde = "config global" if destino == config.ruta_global() else "proyecto"
    render.info(f"{regla.efecto} {regla.accion} sobre {regla.recurso} "
                f"guardado en la {donde} ({total} reglas)")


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
    # Retomar una sesión de otro proyecto es cambiar de proyecto: mismas
    # reglas y mismas autorizaciones «siempre». Sin esto, un «a» dado en el
    # repo A seguía autorizando escrituras en el repo B.
    #
    # El proyecto se mueve ANTES de asignar la sesión: si el destino tiene un
    # novacode.json roto, el usuario se queda donde estaba y sin el historial
    # del otro repo en el contexto (antes la sesión cambiaba igual y el
    # modelo podía volcar datos de B en archivos de A).
    try:
        agente.cambiar_proyecto(cargada.raiz)
    except (config.ConfigInvalida, permissions.PermisoInvalido, OSError,
            ValueError) as exc:
        render.aviso(f"no retomo {cargada.id}: novacode.json inválido ({exc})")
        return
    agente.sesion = cargada
    agente.estado.previos = dict(getattr(cargada, "previos", {}))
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
    "permisos": _permisos, "permissions": _permisos,
    "permitir": _permitir, "allow": _permitir,
    "resume": _resume, "sesiones": _resume,
    "save": _guardar, "guardar": _guardar,
    "compactar": _compactar, "compact": _compactar,
    "preview": _preview,
    "revertir": _revertir, "revert": _revertir,
    "skill": _skill,
    "agente": _agente, "agent": _agente,
}

_AYUDA = {
    "help": "esta ayuda",
    "clear": "vacía la conversación (el proyecto sigue igual)",
    "context": "cuánto contexto llevas gastado",
    "compactar": "resume la conversación para liberar contexto",
    "preview": "sirve localmente una carpeta/archivo; /preview off lo detiene",
    "model": "lista modelos, o /model <nombre> para cambiar",
    "cd": "cambia de proyecto, o lo enseña",
    "index": "indexa el proyecto para buscar_codigo",
    "files": "archivos tocados en esta sesión",
    "diff": "git diff del proyecto",
    "status": "git status",
    "tools": "qué herramientas tengo y cuáles piden permiso",
    "auto": "deja de preguntar (o /auto off para volver a preguntar)",
    "permisos": "qué reglas de permiso hay y cuál gana",
    "permitir": "guarda una regla: /permitir <herramienta> <recurso> [permitir|denegar]",
    "resume": "lista sesiones, o /resume <id> para retomar una",
    "save": "guarda la sesión ahora",
    "revertir": "restaura las ediciones de esta sesión",
    "skill": "activa una skill local explícitamente",
    "agente": "selecciona un subagente declarativo local",
    "exit": "salir",
}
