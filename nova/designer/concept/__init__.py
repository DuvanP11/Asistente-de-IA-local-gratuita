"""
Etapa 1 — conceptos visuales: de una frase a imágenes de producto.

Lo que aporta este módulo sobre «llamar a Stable Diffusion» es el oficio que
hay entre «diseña una lámpara minimalista» y un prompt que devuelve algo
utilizable como concepto de producto:

* un **encuadre de producto** fijo (fondo neutro, luz de estudio, vista de
  tres cuartos) para que los cuatro conceptos sean comparables entre sí y no
  cuatro fotos con estéticas distintas;
* un **negativo** que quita lo que arruina un concepto industrial: texto,
  marcas de agua, manos, recortes;
* **estilos con nombre** («industrial negro mate») que el usuario pide por voz
  y aquí se traducen a modificadores concretos.

Todo lo generado se guarda en `data/designer/concepts/` y se registra en el
proyecto, para que «usa el concepto 3» siga significando algo mañana.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger
from nova.designer import paths
from nova.designer.concept.client import ConceptClient, ConceptError
from nova.designer.concept.service import get_client, start_server, stop_server, status

_log = get_logger("concept")

__all__ = [
    "ConceptClient", "ConceptError", "get_client", "start_server",
    "stop_server", "status", "generate_concepts", "refine_concept",
    "sketch_to_concept", "STYLES", "describe_styles",
]


# El encuadre común. Sin esto, «una lámpara» sale unas veces como render de
# producto y otras como foto de salón, y no se pueden comparar.
PRODUCT_FRAMING = (
    "product design concept, industrial design render, three-quarter view, "
    "seamless neutral studio background, soft studio lighting, sharp focus, "
    "centered composition, high detail"
)

# Lo que nunca debe salir en un concepto de producto.
DEFAULT_NEGATIVE = (
    "text, watermark, signature, logo, letters, blurry, low quality, "
    "jpeg artifacts, deformed, cropped, out of frame, multiple objects, "
    "cluttered background, hands, people, cartoon"
)

# Estilos que el usuario nombra en voz alta.
STYLES: dict[str, str] = {
    "minimalista": "minimalist design, clean lines, few elements, white and light grey, matte finish",
    "industrial": "industrial design, functional, exposed fasteners, brushed metal, utilitarian",
    "industrial negro mate": "industrial design, matte black finish, anodized aluminium, utilitarian, subtle texture",
    "elegante": "elegant premium design, refined proportions, polished materials, subtle gold or chrome accents",
    "orgánico": "organic shapes, smooth curves, biomorphic form, seamless surfaces",
    "técnico": "technical engineering part, precise geometry, CAD-like render, measurable features",
    "impresión 3d": "3d printable part, simple geometry, flat base, no overhangs, functional plastic part",
    "madera": "natural wood construction, visible grain, warm tones, joinery details",
    "vidrio": "transparent glass material, refractions, thin edges, clean reflections",
    "retro": "retro industrial design, 1970s aesthetic, warm muted colors, rounded corners",
}

# Sinónimos: lo que dice el usuario no siempre coincide con la clave.
_STYLE_ALIASES = {
    "negro mate": "industrial negro mate",
    "aluminio negro": "industrial negro mate",
    "minimal": "minimalista",
    "sencillo": "minimalista",
    "premium": "elegante",
    "lujo": "elegante",
    "organico": "orgánico",
    "tecnico": "técnico",
    "para imprimir": "impresión 3d",
    "impresion 3d": "impresión 3d",
    "printable": "impresión 3d",
    "vintage": "retro",
}


def describe_styles() -> str:
    """Lista de estilos para que Flux la diga si le preguntan."""
    return ", ".join(sorted(STYLES))


def resolve_style(raw: str | None) -> tuple[str, str]:
    """Devuelve (nombre_canónico, modificadores). Acepta texto libre.

    Si el estilo no está en la tabla no se descarta: se pasa tal cual al
    prompt. Que el usuario invente «estilo bauhaus» y funcione es mejor que
    responderle que solo se admiten diez estilos.
    """
    if not raw or not str(raw).strip():
        return "", ""
    texto = str(raw).strip().lower()
    if texto in STYLES:
        return texto, STYLES[texto]
    if texto in _STYLE_ALIASES:
        clave = _STYLE_ALIASES[texto]
        return clave, STYLES[clave]
    for clave, modificadores in STYLES.items():
        if clave in texto or texto in clave:
            return clave, modificadores
    return texto, texto


def build_prompt(brief: str, style: str = "", extra: str = "") -> str:
    """Compone el prompt final a partir de lo que pidió el usuario."""
    _, modificadores = resolve_style(style)
    partes = [p.strip() for p in (brief, modificadores, extra, PRODUCT_FRAMING)
              if p and p.strip()]
    return ", ".join(partes)


def generate_concepts(project, brief: str, *, count: int = 4, style: str = "",
                      steps: int = 25, size: int = 512, seed: int = -1,
                      extra: str = "", progress: Any = None) -> list:
    """Genera `count` conceptos y los registra en el proyecto.

    Devuelve los `Asset` creados. Es la función que ejecuta la cola de tareas,
    de ahí el `progress` opcional.
    """
    cliente = get_client()
    prompt = build_prompt(brief, style, extra)

    if progress:
        progress(0.05, "preparando el generador")

    imagenes = cliente.txt2img(
        prompt, negative=DEFAULT_NEGATIVE, count=max(1, min(8, int(count))),
        steps=steps, width=size, height=size, seed=seed, progress=progress,
    )

    if progress:
        progress(0.95, "guardando conceptos")

    # La numeración sigue a lo que ya había: si el usuario pide «otros cuatro»
    # sobre un proyecto con cuatro, los nuevos son el 5, 6, 7 y 8. Reiniciar
    # en 1 haría que «usa el concepto 2» fuera ambiguo.
    existentes = len(project.concepts())
    creados = []
    for offset, png in enumerate(imagenes):
        posicion = existentes + offset + 1
        destino = paths.output_path(
            "concepts", f"{project.name}-concepto-{posicion}", ".png")
        destino.write_bytes(png)
        creados.append(project.add_asset(
            "concept", str(destino), label=f"concepto {posicion}",
            position=posicion, prompt=prompt, style=style, steps=steps,
            size=size,
        ))
        _log.info("Concepto %d guardado en %s", posicion, destino)

    project.record(brief, "generate_concepts",
                   {"count": len(creados), "style": style}, True,
                   f"{len(creados)} conceptos")
    if style and not project.style:
        from nova.designer.history import get_store
        get_store().update(project.id, style=style)
    return creados


def refine_concept(project, source: str | Path, instruction: str, *,
                   count: int = 1, strength: float = 0.55, steps: int = 25,
                   style: str = "", progress: Any = None) -> list:
    """Variante de un concepto existente: «hazlo más elegante».

    Va por img2img con fuerza media: mantiene la silueta y cambia acabado y
    proporciones. Con fuerza alta saldría un objeto distinto, que no es lo que
    pide alguien que dice «una versión más elegante» — pide *ese* objeto,
    mejor.
    """
    cliente = get_client()
    origen = paths.input_path(source)
    prompt = build_prompt(project.brief or instruction, style or project.style,
                          extra=instruction)

    imagenes = cliente.img2img(
        origen, prompt, negative=DEFAULT_NEGATIVE, strength=strength,
        count=max(1, min(4, int(count))), steps=steps, progress=progress,
    )

    existentes = len(project.concepts())
    creados = []
    for offset, png in enumerate(imagenes):
        posicion = existentes + offset + 1
        destino = paths.output_path(
            "concepts", f"{project.name}-concepto-{posicion}", ".png")
        destino.write_bytes(png)
        creados.append(project.add_asset(
            "concept", str(destino), label=f"concepto {posicion}",
            position=posicion, prompt=prompt, derived_from=str(origen),
            instruction=instruction,
        ))

    project.record(instruction, "refine_concept",
                   {"source": str(origen), "strength": strength}, True,
                   f"{len(creados)} variante(s)")
    return creados


def sketch_to_concept(project, sketch: str | Path, brief: str = "", *,
                      style: str = "", strength: float = 0.72,
                      count: int = 1, steps: int = 28,
                      progress: Any = None) -> list:
    """Boceto → concepto limpio.

    La fuerza por defecto es más alta que en `refine_concept` porque aquí sí
    hay que reinterpretar: un boceto a lápiz tiene que salir como render, no
    como el mismo boceto con mejor contraste.
    """
    return refine_concept(project, sketch, brief or "clean product render of this sketch",
                          count=count, strength=strength, steps=steps,
                          style=style, progress=progress)
