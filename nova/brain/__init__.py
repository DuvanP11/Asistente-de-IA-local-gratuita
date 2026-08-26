"""Cerebro de texto de Nova: Ollama local con respaldo a Gemini.

Los submódulos se cargan de forma **perezosa**, y no es una optimización:
importarlos aquí arriba provocaba un deadlock real en cada arranque.

El ciclo era este. `_find_and_load` toma el lock del módulo completo *antes*
de importar su paquete padre, así que:

    hilo nova-reindex:  toma lock(nova.brain.ollama_client)
                        → espera lock(nova.brain)
    hilo principal:     toma lock(nova.brain), ejecuta este __init__
                        → espera lock(nova.brain.ollama_client)

Cada uno tenía lo que el otro necesitaba. Python lo detecta y lanza
`_DeadlockError`, que `facade.start()` recogía como "router no arrancó": el
cerebro local se quedaba sin arrancar en silencio y Nova seguía con Gemini
sin que se notara, salvo por unos embeddings que empezaban a fallar.

Con `__getattr__` este archivo no pide ningún lock de submódulo, así que no
hay nada con lo que formar un ciclo. Es el mismo patrón que ya usa
`nova/__init__.py`, y por el mismo motivo: ningún import de `nova/` puede
tumbar a Nova.

La API pública no cambia: `from nova.brain import think, get_ollama` sigue
funcionando igual.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = [
    "OllamaClient", "get_ollama", "OllamaError",
    "LLMRouter", "get_router", "think", "think_stream",
]

# Solo para los type checkers y los editores: `TYPE_CHECKING` es False en
# ejecución, así que estas líneas no importan nada de verdad.
if TYPE_CHECKING:  # pragma: no cover
    from nova.brain.ollama_client import OllamaClient, OllamaError, get_ollama
    from nova.brain.router import (LLMRouter, get_router, think, think_stream)


_ORIGEN = {
    "OllamaClient": "nova.brain.ollama_client",
    "get_ollama": "nova.brain.ollama_client",
    "OllamaError": "nova.brain.ollama_client",
    "LLMRouter": "nova.brain.router",
    "get_router": "nova.brain.router",
    "think": "nova.brain.router",
    "think_stream": "nova.brain.router",
}


def __getattr__(name: str):
    modulo = _ORIGEN.get(name)
    if modulo is None:
        raise AttributeError(f"module 'nova.brain' has no attribute {name!r}")
    import importlib
    return getattr(importlib.import_module(modulo), name)


def __dir__() -> list[str]:
    return sorted(__all__)
