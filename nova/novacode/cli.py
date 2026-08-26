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
    args = ap.parse_args(argv)

    raiz = Path(args.carpeta).expanduser().resolve()
    if not raiz.is_dir():
        print(f"«{raiz}» no es una carpeta")
        return 1

    from nova.novacode import commands, render, tools
    from nova.novacode.agent import Agente
    from nova.novacode.session import Sesion

    agente = Agente(raiz, modelo=args.model)

    if args.resume:
        cargada = Sesion.cargar(args.resume)
        if cargada is None:
            print(f"No encuentro la sesión {args.resume}")
            return 1
        agente.sesion = cargada
        agente.proyecto = tools.usar_proyecto(cargada.raiz)

    if args.auto:
        agente.estado.siempre.update(
            h.nombre for h in tools.catalogo().values() if h.muta)

    # ── Modo de un solo tiro ──────────────────────────────────────────
    if args.pedido:
        agente.turno(args.pedido)
        agente.sesion.guardar()
        return 0

    # ── REPL ──────────────────────────────────────────────────────────
    render.banner(agente.proyecto.raiz, agente.modelo)
    if args.auto:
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
        if not linea:
            # Ctrl-D o línea vacía: solo se sale con la cadena vacía de EOF,
            # que es lo que devuelve prompt_usuario al capturar EOFError.
            render.console.print()
            break

        if commands.es_comando(linea):
            if commands.ejecutar(agente, linea) == commands.SALIR:
                return 0
            continue

        try:
            agente.turno(linea)
        except KeyboardInterrupt:
            render.console.print()
            render.aviso("Cortado.")
        except Exception as exc:
            render.error(f"{exc.__class__.__name__}: {exc}")
        finally:
            agente.sesion.guardar()

    agente.sesion.guardar()
    render.info(f"Hasta luego. Sesión {agente.sesion.id} guardada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
