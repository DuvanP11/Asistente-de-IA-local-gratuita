"""
Comprensión de código: indexar un proyecto y buscar en él por significado.

Complementa a `nova/memory/`, no lo sustituye. La memoria guarda lo que Flux
sabe del usuario; esto guarda lo que hay dentro de un repositorio. Van en
tablas distintas a propósito: preguntar «¿qué sabes de mí?» no debe devolver
funciones.
"""

from nova.code.index import (
    CodeIndex, Coincidencia, Trozo, trocear,
    indexar_proyecto, buscar_en_proyecto,
)

__all__ = ["CodeIndex", "Coincidencia", "Trozo", "trocear",
           "indexar_proyecto", "buscar_en_proyecto"]
