#!/usr/bin/env python3
"""Borra un tema de la memoria de Nova, a fondo y de una sola pasada.

Es la versión de línea de comandos de la tool `forget_memory`. Sirve para
limpiar lo que quedó de antes, cuando Nova no tenía forma de olvidar y cada
"olvídalo" acababa guardado como un recuerdo más.

    ./.venv/bin/python scripts/purgar_tema.py persianas
    ./.venv/bin/python scripts/purgar_tema.py persianas --dry-run

Con Nova CERRADA: toca la base del Designer y el índice de Chroma, y los dos
están abiertos por el proceso mientras Nova corre.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def nova_corriendo() -> bool:
    r = subprocess.run(["pgrep", "-f", "main.py"], capture_output=True, text=True)
    return bool(r.stdout.strip())


def main() -> int:
    ap = argparse.ArgumentParser(description="Purga un tema de la memoria de Nova.")
    ap.add_argument("tema", help="El tema a olvidar (ej: persianas)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Enseña qué borraría, sin borrar nada")
    ap.add_argument("--igual-corriendo", action="store_true",
                    help="No abortar aunque Nova esté abierta")
    args = ap.parse_args()

    if nova_corriendo() and not args.igual_corriendo and not args.dry_run:
        print("Nova está abierta. Ciérrala antes de purgar, o pasa "
              "--igual-corriendo si sabes lo que haces.")
        return 1

    from memory.veto import esta_vetado
    from nova.memory.bridge import _menciona

    if args.dry_run:
        import json
        from memory.memory_manager import MEMORY_PATH

        print(f"— Qué se borraría con «{args.tema}» —\n")
        datos = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        for cat, items in datos.items():
            if not isinstance(items, dict):
                continue
            for k, v in items.items():
                val = v.get("value") if isinstance(v, dict) else v
                if _menciona(args.tema, k, val):
                    print(f"  memoria    {cat}/{k} = {val}")

        try:
            from nova.designer import get_designer
            for p in get_designer().store.list(limit=50):
                if _menciona(args.tema, p.name, p.brief):
                    print(f"  diseño     {p.name} ({p.status})")
        except Exception as exc:
            print(f"  (Designer no disponible: {exc!r})")

        try:
            from nova.memory.semantic import get_semantic_memory
            hits = get_semantic_memory().search(args.tema, top_k=50,
                                                aplicar_veto=False)
            n = sum(1 for h in hits if _menciona(args.tema, h.text))
            print(f"  semántica  {n} nota(s) en la primera vuelta")
        except Exception as exc:
            print(f"  (semántica no disponible: {exc!r})")

        print("\nNada se ha tocado. Quita --dry-run para hacerlo de verdad.")
        return 0

    from nova.memory import forget_topic
    print(forget_topic(args.tema))

    if esta_vetado(args.tema):
        print(f"«{args.tema}» queda vetado: no se puede volver a guardar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
