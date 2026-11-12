"""
Exportación a STL, OBJ y GLB.

Se exporta **desde Blender**, no desde la malla original de TripoSR, y esa es
la decisión que importa: lo que el usuario quiere guardar es lo que ha estado
mirando y ajustando — con su grosor, sus bordes redondeados y su escala—, no
el archivo crudo de hace veinte minutos. Los modificadores se aplican al
exportar (`apply_modifiers=True` en el addon).

Si Blender no está disponible y el modelo existe tal cual, hay un camino de
respaldo que copia el archivo. Sirve para «dame el GLB» cuando no hay nada que
ajustar; se avisa de que va sin los cambios.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from nova.logging_setup import get_logger
from nova.designer import paths

_log = get_logger("designer")

__all__ = ["export", "FORMATOS", "extension_de"]

FORMATOS = {
    "stl": "impresión 3D y CAD",
    "obj": "intercambio con casi cualquier programa",
    "glb": "web y visores, conserva color y materiales",
}


def extension_de(formato: str) -> str:
    formato = str(formato).lower().strip().lstrip(".")
    if formato == "gltf":
        formato = "glb"
    if formato not in FORMATOS:
        raise ValueError(
            f"formato no soportado: {formato}. Puedo STL, OBJ y GLB.")
    return formato


def export(project, formato: str = "stl", *, destino: str | Path | None = None,
           bridge=None, overwrite: bool = False) -> Path:
    """Exporta el diseño actual. Devuelve la ruta del archivo escrito.

    `destino` puede ser una ruta del usuario («guárdalo en el Escritorio»);
    entonces pasa por `paths.export_path`, que valida la zona y pide
    confirmación antes de sobrescribir.
    """
    formato = extension_de(formato)

    if destino:
        salida = paths.export_path(destino, overwrite=overwrite)
        if not salida.suffix:
            salida = salida.with_suffix(f".{formato}")
    else:
        salida = paths.output_path("exports", f"{project.name}", f".{formato}",
                                   overwrite=overwrite)

    if bridge is None:
        from nova.designer.blender_bridge import get_bridge
        bridge = get_bridge()

    if bridge.running:
        respuesta = bridge.send("export",
                                {"format": formato, "path": str(salida)},
                                timeout=300)
        if not respuesta.get("ok"):
            raise RuntimeError(f"la exportación falló: {respuesta.get('error')}")
        tamano = respuesta.get("bytes", 0)
    else:
        # Sin Blender solo se puede copiar el original, y únicamente si el
        # formato coincide: convertir formatos sin Blender exigiría meter otra
        # dependencia de mallas en el entorno de Nova.
        origen = Path(project.current_model or "")
        if not origen.exists():
            raise RuntimeError("no hay ningún modelo que exportar")
        if origen.suffix.lower().lstrip(".") != formato:
            raise RuntimeError(
                f"para pasar de {origen.suffix} a .{formato} necesito Blender "
                f"abierto. Pídemelo y lo abro.")
        shutil.copy2(origen, salida)
        tamano = salida.stat().st_size
        _log.warning("exportado sin Blender: va el modelo original, sin ajustes")

    project.add_asset("export", str(salida), label=f"{formato.upper()}",
                      bytes=tamano)
    project.record(f"exportar {formato}", "export",
                   {"format": formato, "path": str(salida)}, True,
                   f"{salida.name} ({tamano // 1024} KB)")
    _log.info("Exportado %s (%d KB)", salida, tamano // 1024)
    return salida
