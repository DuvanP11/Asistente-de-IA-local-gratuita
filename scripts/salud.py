#!/usr/bin/env python3
"""Los comandos de salud de Flux, desde la terminal.

Flux se maneja por voz, así que los `/health` y `/diagnose` del pliego viven
aquí: el modelo llega a lo mismo por la tool `nova_health`, y desde la
terminal se llega por este script. Una sola implementación detrás
(`nova.healing.facade`), dos puertas.

    ./.venv/bin/python scripts/salud.py health
    ./.venv/bin/python scripts/salud.py diagnose
    ./.venv/bin/python scripts/salud.py report
    ./.venv/bin/python scripts/salud.py history
    ./.venv/bin/python scripts/salud.py watch --cada 60

Todo es de solo lectura: ninguno de estos comandos modifica nada.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="Salud de Flux.")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("health", help="Health Score y estado por áreas")
    sub.add_parser("diagnose", help="Qué falla, por qué y qué lo arreglaría")
    sub.add_parser("report", help="Informe completo del sistema")

    p_hist = sub.add_parser("history", help="Incidentes y reparaciones")
    p_hist.add_argument("--limite", type=int, default=10)

    p_watch = sub.add_parser("watch", help="Vigilar en bucle")
    p_watch.add_argument("--cada", type=int, default=60, help="segundos")
    p_watch.add_argument("--veces", type=int, default=0, help="0 = sin fin")

    sub.add_parser("json", help="Estado en JSON, para el dashboard")

    p_rep = sub.add_parser("repair", help="Reparar el problema más grave")
    p_rep.add_argument("--firma", default="", help="Incidente concreto")
    p_rep.add_argument("--confirmar", action="store_true",
                       help="Autorizar la reparación")
    p_rep.add_argument("--seco", action="store_true",
                       help="Enseñar qué haría, sin hacerlo")
    p_rep.add_argument("--sin-tests", action="store_true",
                       help="Saltar la suite (más rápido, menos seguro)")

    sub.add_parser("repair_status", help="Estado del circuit breaker")

    p_roll = sub.add_parser("rollback", help="Deshacer la última reparación")
    p_roll.add_argument("--snapshot", default="", help="Cuál deshacer")
    p_roll.add_argument("--forzar", action="store_true",
                        help="Pisar archivos cambiados por fuera")

    sub.add_parser("system_report", help="Informe completo")
    sub.add_parser("allowlist", help="Qué puede tocar el reparador")
    sub.add_parser("catalog", help="Catálogo de reparaciones")

    p_rearm = sub.add_parser("rearmar", help="Cerrar el circuit breaker")
    p_rearm.add_argument("--si", action="store_true", help="Confirmar")

    p_backups = sub.add_parser("backups", help="Snapshots guardados")
    p_backups.add_argument("--limpiar", action="store_true",
                           help="Borrar los que pasen del plazo")

    p_patch = sub.add_parser("proponer", help="Parche probado en sandbox (§9)")
    p_patch.add_argument("archivo", help="Ruta relativa del archivo")
    p_patch.add_argument("problema", help="Qué hay que arreglar")
    p_patch.add_argument("--tests", default="tests",
                         help="Qué tests correr en el sandbox")

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 1

    from nova.healing import get_healing
    healing = get_healing()

    if args.cmd == "health":
        print(healing.health_texto())
        return 0

    if args.cmd == "diagnose":
        print(healing.diagnostico_texto())
        return 0

    if args.cmd == "report":
        from nova.healing.tools import informe_completo
        print(informe_completo())
        return 0

    if args.cmd == "history":
        from nova.healing.tools import historial
        print(historial(limite=args.limite))
        return 0

    if args.cmd == "json":
        import json
        print(json.dumps(healing.estado(), indent=2, ensure_ascii=False,
                         default=str))
        return 0

    if args.cmd == "repair":
        print(healing.reparar_texto(args.firma, confirmado=args.confirmar,
                                    dry_run=args.seco))
        return 0

    if args.cmd == "repair_status":
        print(healing.breaker_texto())
        return 0

    if args.cmd == "rollback":
        print(healing.rollback(args.snapshot, forzar=args.forzar))
        return 0

    if args.cmd == "system_report":
        from nova.healing.tools import informe_completo
        print(informe_completo())
        return 0

    if args.cmd == "allowlist":
        from nova.healing import allowlist
        print(allowlist.resumen())
        return 0

    if args.cmd == "catalog":
        from nova.healing import catalog
        print(catalog.resumen())
        return 0

    if args.cmd == "rearmar":
        if not args.si:
            print("Rearmar el breaker reactiva las reparaciones automáticas.")
            print("Mira antes qué lo abrió: salud.py repair_status")
            print("Si estás seguro: salud.py rearmar --si")
            return 1
        print(healing.rearmar("terminal"))
        return 0

    if args.cmd == "backups":
        from nova.healing import backup
        if args.limpiar:
            print(f"{backup.limpiar()} snapshot(s) viejos borrados.")
            return 0
        snaps = backup.listar(limite=20)
        if not snaps:
            print("Sin backups todavía.")
            return 0
        for snap in snaps:
            marca = time.strftime("%Y-%m-%d %H:%M",
                                  time.localtime(snap.creado))
            print(f"{snap.id:<32} {marca}  {snap.reparacion or '(sin acción)':<28} "
                  f"{len(snap.archivos)} archivo(s)")
        return 0

    if args.cmd == "proponer":
        from nova.healing import selfmod
        print(f"Analizando {args.archivo} y probando en sandbox…\n")
        propuesta = selfmod.proponer(args.archivo, args.problema,
                                     tests=args.tests)
        print(propuesta)
        if propuesta.aplicable:
            print("\nEl parche pasa las pruebas. Aplicarlo lo decides tú:")
            print("  no hay comando automático — revisa el diff y edita a mano,")
            print("  o usa nova.healing.selfmod.aplicar(propuesta, confirmado=True)")
        return 0

    if args.cmd == "watch":
        vuelta = 0
        try:
            while True:
                vuelta += 1
                informe = healing.health()
                marca = time.strftime("%H:%M:%S")
                problemas = [c.name for c in informe.problemas()]
                print(f"[{marca}] {informe.score:3d}% {informe.estado:<9} "
                      f"{informe.duracion_ms:5.0f}ms "
                      f"{'· ' + ', '.join(problemas) if problemas else ''}")
                if args.veces and vuelta >= args.veces:
                    return 0
                time.sleep(max(5, args.cada))
        except KeyboardInterrupt:
            print("\nvigilancia interrumpida")
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
