#!/usr/bin/env python3
"""
Ejemplos de uso del Designer sin pasar por la voz.

Sirve para probar el módulo, para automatizar un diseño repetitivo y como
documentación ejecutable: si algo de esto deja de funcionar, el módulo está
roto aunque los tests pasen.

    .venv/bin/python scripts/ejemplo_designer.py --listar
    .venv/bin/python scripts/ejemplo_designer.py conversacion
    .venv/bin/python scripts/ejemplo_designer.py conceptos "una lámpara de mesa"
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nova.designer import get_designer                      # noqa: E402
from nova.designer.tools import execute_designer_tool       # noqa: E402


def esperar(designer, timeout: float = 900) -> None:
    """Espera a que la cola se vacíe, contando lo que va pasando."""
    limite = time.time() + timeout
    ultimo = ""
    while time.time() < limite:
        activas = designer.queue.list(only_active=True)
        if not activas:
            return
        estado = activas[0].describe()
        if estado != ultimo:
            print(f"    · {estado}")
            ultimo = estado
        time.sleep(2)
    print("    ! se acabó el tiempo de espera")


# ── Ejemplo 1: la conversación completa ───────────────────────────────

def conversacion(brief: str = "un soporte de pared para persianas") -> None:
    """De la frase al STL, que es el camino que importa."""
    designer = get_designer()
    designer.start()

    def turno(quien: str, texto: str) -> None:
        print(f"\n{quien}: {texto}")

    turno("Usuario", f"Diseña {brief}.")
    turno("Flux", execute_designer_tool("nova_design", {
        "action": "concept", "brief": brief, "count": 4,
        "style": "impresión 3d", "name": brief[:30]}))
    esperar(designer)

    turno("Usuario", "Usa el concepto 2.")
    turno("Flux", execute_designer_tool("nova_design",
                                        {"action": "select", "which": "2"}))

    turno("Usuario", "Conviértelo en 3D.")
    turno("Flux", execute_designer_tool("nova_model3d", {"action": "convert"}))
    esperar(designer)

    for orden in ("vista frontal", "gíralo 45 grados", "aluminio negro",
                  "iluminación de estudio", "redondea los bordes 1 mm",
                  "centra el objeto"):
        turno("Usuario", orden.capitalize())
        turno("Flux", execute_designer_tool("nova_blender", {"command": orden}))

    turno("Usuario", "Exporta STL.")
    turno("Flux", execute_designer_tool("nova_model3d",
                                        {"action": "export", "format": "stl"}))

    proyecto = designer.project(create_if_missing=False)
    print(f"\n  Proyecto «{proyecto.name}»")
    print(f"  Conceptos: {len(proyecto.concepts())}")
    print(f"  Malla:     {proyecto.current_model}")
    print(f"  Escena:    {proyecto.blend_file}")


# ── Ejemplo 2: solo conceptos, en primer plano ────────────────────────

def conceptos(brief: str = "una lámpara de mesa minimalista",
              cantidad: int = 2) -> None:
    """Generación síncrona: útil en scripts, donde no hay a quién avisar."""
    designer = get_designer()
    designer.start()

    proyecto = designer.new_project(brief[:30], brief=brief)
    print(f"  Proyecto: {proyecto.name}")

    resultado = designer.concepts(brief, count=cantidad,
                                  style="minimalista", background=False,
                                  project=proyecto)
    for ruta in resultado.get("concepts", []):
        print(f"    ✓ {ruta}")


# ── Ejemplo 3: control de Blender sobre una malla propia ──────────────

def blender(malla: str = "") -> None:
    """Importa un modelo tuyo y le da órdenes. Sin pasar por SD ni TripoSR."""
    designer = get_designer()
    designer.start()

    proyecto = designer.project(name="modelo propio")
    if malla:
        designer.bridge.ensure()
        respuesta = designer.bridge.send("import_mesh", {"path": malla})
        print(f"  importado: {respuesta}")
        proyecto.set_model(malla)

    for orden in ("vista isométrica", "plástico mate", "zoom x1.5",
                  "muéstrame cómo va"):
        salida = designer.command(orden)
        print(f"  {orden:28} → {salida.get('say')}")
        if salida.get("preview"):
            print(f"  {'':28}   {salida['preview']}")


# ── Ejemplo 4: estado y diagnóstico ───────────────────────────────────

def estado() -> None:
    designer = get_designer()
    print(designer.doctor())
    print("\nCola:", designer.say_tasks())

    proyectos = designer.store.list(limit=10)
    if proyectos:
        print("\nProyectos guardados:")
        for proyecto in proyectos:
            print(f"  · {proyecto.describe()}")


EJEMPLOS = {
    "conversacion": (conversacion, "el flujo completo, de la frase al STL"),
    "conceptos": (conceptos, "generar conceptos y nada más"),
    "blender": (blender, "controlar Blender con una malla propia"),
    "estado": (estado, "diagnóstico y proyectos guardados"),
}


def main() -> int:
    argumentos = sys.argv[1:]
    if not argumentos or argumentos[0] in ("--listar", "-l", "-h", "--help"):
        print("Ejemplos disponibles:\n")
        for nombre, (_, descripcion) in EJEMPLOS.items():
            print(f"  {nombre:14} {descripcion}")
        print("\n  .venv/bin/python scripts/ejemplo_designer.py conversacion")
        return 0

    nombre = argumentos[0]
    if nombre not in EJEMPLOS:
        print(f"No conozco el ejemplo {nombre!r}. Usa --listar.")
        return 2

    funcion, _ = EJEMPLOS[nombre]
    try:
        funcion(*argumentos[1:])
        return 0
    except KeyboardInterrupt:
        print("\nInterrumpido.")
        return 130
    except Exception as exc:
        print(f"\nFalló: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
