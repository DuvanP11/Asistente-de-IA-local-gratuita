"""El REPL de NovaCode.

Corre aparte de Nova a propósito. Nova es una sesión de voz con el micrófono
abierto y una ventana de PyQt; meter aquí un agente de código que tarda
minutos y pide confirmaciones significaría o bloquear el audio o pelearse por
la ventana. Dos procesos, sin estado compartido salvo la base de datos y la
configuración, que ya están pensadas para eso.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="novacode",
        description="Agente de programación de Nova, en la terminal.")
    ap.add_argument("carpeta", nargs="?", default=".",
                    help="Proyecto sobre el que trabajar (por defecto, aquí)")
    ap.add_argument("-m", "--model", default="",
                    help="Modelo de Ollama a usar")
    ap.add_argument("-p", "--print", dest="pedido", default="",
                    help="Ejecuta una petición y sale, sin entrar al REPL")
    ap.add_argument("--auto", action="store_true",
                    help="No preguntar antes de escribir (úsalo con git limpio)")
    ap.add_argument("--resume", default="",
                    help="Retoma una sesión por id")
    ap.add_argument("-c", "--continue", dest="continuar", action="store_true",
                    help="Retoma la última sesión de este proyecto")
    args = ap.parse_args(argv)

    raiz = Path(args.carpeta).expanduser().resolve()
    if not raiz.is_dir():
        print(f"«{raiz}» no es una carpeta")
        return 1

    from nova.novacode import commands, config, render, tools
    from nova.novacode.agent import Agente
    from nova.novacode.config import ConfigInvalida
    from nova.novacode.permissions import PermisoInvalido
    from nova.novacode.session import Sesion

    try:
        agente = Agente(raiz, modelo=args.model)
    except (ConfigInvalida, PermisoInvalido, OSError, ValueError) as exc:
        # Un archivo de configuración mal escrito se arregla en un segundo;
        # arrancar ignorándolo haría creer que las reglas están activas.
        print(f"novacode.json inválido: {exc}")
        return 2

    for aviso in agente.avisos_config():
        render.aviso(aviso)

    auto = args.auto or agente.config.auto

    id_sesion = args.resume
    if args.continuar and not id_sesion:
        from nova.novacode.session import ultima_sesion
        id_sesion = ultima_sesion(raiz)
        if not id_sesion:
            print(f"No hay ninguna sesión anterior sobre {raiz.name}.")

    if id_sesion:
        cargada = Sesion.cargar(id_sesion)
        if cargada is None:
            print(f"No encuentro la sesión {id_sesion}")
            return 1
        # Mismo camino que `/resume`: valida el novacode.json del proyecto
        # retomado, no hereda las autorizaciones «siempre» del arranque y, si
        # el archivo está roto, sale con error limpio en vez de traceback.
        try:
            agente.cambiar_proyecto(cargada.raiz)
        except (config.ConfigInvalida, PermisoInvalido, OSError,
                ValueError) as exc:
            print(f"no retomo {cargada.id}: novacode.json inválido ({exc})")
            return 2
        agente.sesion = cargada
        agente.estado.previos = dict(getattr(cargada, "previos", {}))

    if auto:
        agente.estado.siempre.update(
            h.nombre for h in tools.catalogo().values() if h.muta)

    # ── Modo de un solo tiro ──────────────────────────────────────────
    if args.pedido:
        try:
            agente.turno(args.pedido, automatico=True)
            agente.sesion.guardar()
        finally:
            tools._detener_preview()
        return 0

    # ── REPL ──────────────────────────────────────────────────────────
    render.banner(agente.proyecto.raiz, agente.modelo)
    if auto:
        render.aviso("Modo --auto: no voy a preguntar antes de escribir.")
    if agente.sesion.turnos:
        render.info(f"Sesión {agente.sesion.id} retomada, "
                    f"{len(agente.sesion.turnos)} turnos.")

    while True:
        try:
            linea = render.prompt_usuario()
        except KeyboardInterrupt:
            render.console.print()
            continue
        if linea is None:            # Ctrl-D, y solo Ctrl-D
            render.console.print()
            break
        if not linea:                # Enter en vacío: no pasa nada
            continue

        if commands.es_comando(linea):
            if commands.ejecutar(agente, linea) == commands.SALIR:
                return 0
            continue

        try:
            agente.turno(linea, automatico=auto)
        except KeyboardInterrupt:
            render.console.print()
            render.aviso("Cortado.")
        except Exception as exc:
            render.error(f"{exc.__class__.__name__}: {exc}")
        finally:
            agente.sesion.guardar()

    agente.sesion.guardar()
    tools._detener_preview()
    render.info(f"Hasta luego. Sesión {agente.sesion.id} guardada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
