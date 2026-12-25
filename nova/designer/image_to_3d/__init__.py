"""
Etapa 2 — de una imagen a una malla 3D, con TripoSR.

TripoSR se ejecuta **como subproceso** en el intérprete del Designer, no
importado dentro de Flux. Tres motivos, por orden de importancia:

1. TripoSR necesita torch y `transformers < 5` (la 5.x renombró las capas del
   ViT y sus pesos ya no cargan). Meter esa restricción en el entorno de Flux
   sería atar el asistente a las dependencias de una librería de reconstrucción
   3D.
2. Un subproceso que se va de memoria o se cuelga se mata; un import que hace
   lo mismo se lleva a Flux por delante.
3. Se puede cambiar TripoSR por otro modelo tocando solo este archivo.

El coste es arrancar un intérprete y cargar los pesos en cada conversión
(~15 s en este equipo). Es asumible porque la conversión ya va por la cola de
tareas y el usuario no está esperando en silencio.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger
from nova.designer import paths

_log = get_logger("image3d")

__all__ = ["Image3DError", "image_to_mesh", "status"]


class Image3DError(Exception):
    """La conversión a 3D no salió. Mensaje apto para decir en voz alta."""


def _settings():
    from nova.settings import get_settings
    return get_settings()


def status() -> dict:
    """¿Está lo necesario para convertir imágenes en mallas?"""
    s = _settings()
    interprete = Path(s.designer_python).expanduser()
    directorio = Path(s.designer_triposr_dir).expanduser()
    return {
        "enabled": s.enable_image_to_3d,
        "python": str(interprete),
        "python_ok": interprete.exists(),
        "triposr": str(directorio),
        "triposr_ok": (directorio / "run.py").exists(),
        "mc_resolution": s.designer_mc_resolution,
    }


def _check_ready() -> tuple[Path, Path]:
    s = _settings()
    if not s.enable_image_to_3d:
        raise Image3DError("la conversión a 3D está desactivada "
                           "(ENABLE_IMAGE_TO_3D=false)")

    interprete = Path(s.designer_python).expanduser()
    if not interprete.exists():
        raise Image3DError(
            f"no encuentro el intérprete del Designer en {interprete}. "
            f"Ejecuta scripts/install_designer.sh.")

    directorio = Path(s.designer_triposr_dir).expanduser()
    if not (directorio / "run.py").exists():
        raise Image3DError(
            f"no encuentro TripoSR en {directorio}. "
            f"Ejecuta scripts/install_designer.sh.")
    return interprete, directorio


def image_to_mesh(project, image: str | Path, *, name: str = "",
                  fmt: str = "glb", mc_resolution: int | None = None,
                  remove_background: bool = True,
                  progress: Any = None) -> Any:
    """Convierte una imagen en malla y la registra en el proyecto.

    Devuelve el `Asset` de la malla. `fmt` es "glb" (con color) u "obj".
    """
    interprete, directorio = _check_ready()
    s = _settings()

    origen = paths.input_path(image)
    formato = fmt.lower().strip()
    if formato not in ("glb", "obj"):
        raise Image3DError(f"formato no soportado: {fmt}. Uso glb u obj.")

    if progress:
        progress(0.05, "preparando la conversión")

    # Directorio de trabajo propio: TripoSR escribe `0/mesh.glb` y algún
    # intermedio, y no conviene que eso aterrice en la carpeta de modelos.
    trabajo = Path(tempfile.mkdtemp(prefix="triposr-", dir=str(paths.subdir("tmp"))))
    paths.track_temp(trabajo, purpose="triposr", ttl_seconds=3600)

    comando = [
        str(interprete), "run.py", str(origen),
        "--output-dir", str(trabajo),
        "--model-save-format", formato,
        "--mc-resolution", str(int(mc_resolution or s.designer_mc_resolution)),
    ]
    if not remove_background:
        comando.append("--no-remove-bg")

    _log.info("TripoSR: %s → %s", origen.name, formato)
    inicio = time.time()

    if progress:
        progress(0.15, "cargando el modelo 3D")

    try:
        proceso = subprocess.run(
            comando, cwd=str(directorio), capture_output=True, text=True,
            timeout=s.designer_3d_timeout,
        )
    except subprocess.TimeoutExpired:
        shutil.rmtree(trabajo, ignore_errors=True)
        raise Image3DError(
            f"TripoSR tardó más de {s.designer_3d_timeout}s. Prueba a bajar "
            f"DESIGNER_MC_RESOLUTION (ahora {s.designer_mc_resolution}).")

    if proceso.returncode != 0:
        # La última línea del traceback dice más que las 200 anteriores, y es
        # lo que cabe en una respuesta hablada.
        cola = (proceso.stderr or proceso.stdout or "").strip().splitlines()
        detalle = cola[-1] if cola else "sin detalle"
        _log.error("TripoSR falló (%d): %s", proceso.returncode,
                   "\n".join(cola[-15:]))
        shutil.rmtree(trabajo, ignore_errors=True)
        raise Image3DError(f"TripoSR falló: {detalle}")

    if progress:
        progress(0.85, "guardando la malla")

    generado = next(trabajo.rglob(f"mesh.{formato}"), None)
    if generado is None:
        shutil.rmtree(trabajo, ignore_errors=True)
        raise Image3DError("TripoSR terminó pero no encuentro la malla")

    etiqueta = name or f"{project.name}-modelo"
    destino = paths.output_path("models", etiqueta, f".{formato}")
    shutil.move(str(generado), str(destino))
    shutil.rmtree(trabajo, ignore_errors=True)

    duracion = time.time() - inicio
    tamano = destino.stat().st_size
    _log.info("Malla lista en %.1fs: %s (%d KB)", duracion, destino,
              tamano // 1024)

    asset = project.add_asset(
        "model", str(destino), label=destino.stem,
        source_image=str(origen), format=formato, seconds=round(duracion, 1),
    )
    project.set_model(str(destino))
    project.record(f"convertir {origen.name} a 3D", "image_to_mesh",
                   {"format": formato, "source": str(origen)}, True,
                   f"{destino.name} en {duracion:.0f}s")
    return asset
