#!/usr/bin/env python3
"""Los comandos de salud de Nova, desde la terminal.

Nova se maneja por voz, así que los `/health` y `/diagnose` del pliego viven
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
    ap = argparse.ArgumentParser(description="Salud de Nova.")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("health", help="Health Score y estado por áreas")
    sub.add_parser("diagnose", help="Qué falla, por qué y qué lo arreglaría")
    sub.add_parser("report", help="Informe completo del sistema")

    p_hist = sub.add_parser("history", help="Incidentes y reparaciones")
    p_hist.add_argument("--limite", type=int, default=10)

    p_watch = sub.add_parser("watch", help="Vigilar en bucle")
    p_watch.add_argument("--cada", type=int, default=60, help="segundos")
    p_watch.add_argument("--veces", type=int, default=0, help="0 = sin fin")

    p_json = sub.add_parser("json", help="Estado en JSON, para el dashboard")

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
