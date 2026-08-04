"""
Designer: diseño 3D conversacional dentro de Nova.

Se añade sin tocar nada de lo que ya había. El paquete se importa perezosamente
desde la fachada (`nova.api.facade.Nova.designer`), sus tools llevan prefijo
propio y todo cuelga de interruptores en `.env`. Si este paquete falla al
importar, Nova arranca igual y lo único que se pierde es el diseño 3D.

Mapa del módulo — cada carpeta es una etapa del pliego:

    concept/         etapa 1 — texto o boceto → imágenes (Stable Diffusion)
    image_to_3d/     etapa 2 — imagen → malla (TripoSR)
    blender_bridge/  etapa 3 — control interactivo de Blender
    viewer/          etapa 4 — captura del viewport tras cada acción
    exports/         STL, OBJ y GLB
    history.py       etapa 5 — proyectos que sobreviven a los reinicios
    tasks.py         etapa 6 — cola de trabajo pesado en segundo plano
    paths.py         etapa 7 — rutas validadas, nada se sobrescribe solo
    facade.py        la cara que ve el resto de Nova
    tools.py         las tools que ve el modelo

Los backends que necesitan torch (`backends/`) NO corren en el intérprete de
Nova: viven en `DESIGNER_PYTHON`, un venv aparte, y se les habla por HTTP o
por subproceso.
"""

from __future__ import annotations

__all__ = ["get_designer", "is_available", "__version__"]

__version__ = "1.0.0"


def get_designer():
    """Fachada del Designer. Import perezoso: no arrastra nada al importar."""
    from nova.designer.facade import get_designer as _get
    return _get()


def is_available() -> bool:
    """¿Está el módulo activo y con lo mínimo para funcionar?"""
    try:
        from nova.settings import get_settings
        return bool(get_settings().enable_designer)
    except Exception:
        return False
