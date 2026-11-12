"""
Memoria de Nova, en tres capas que no compiten entre sí.

* **Memoria en Obsidian** (`obsidian.py`) — la fuente de verdad. Un Markdown
  por recuerdo dentro del vault, sin tope de tamaño, editable a mano desde
  Obsidian. Lo que no cabe en el prompt se omite del prompt, nunca se borra.

* **Memoria en JSON** (`memory/memory_manager.py`) — el almacén anterior.
  Se queda como red de seguridad para cuando el vault no esté accesible.

* **Memoria semántica** (`semantic.py`) — índice para recuperar por
  significado. Es lo que permite encontrar un recuerdo que no entró en el
  prompt de esta conexión.

`bridge.py` es el único punto de entrada: elige almacén, mantiene el índice
semántico al día y expone exactamente las mismas firmas de siempre.
"""

from nova.memory.semantic import SemanticMemory, get_semantic_memory
from nova.memory.bridge import (
    remember, recall, forget, forget_memory, forget_topic, note,
    load_memory, save_memory, update_memory,
    format_memory_for_prompt, build_context, reindex_all,
    active_backend, stats,
)

__all__ = [
    "SemanticMemory", "get_semantic_memory",
    "remember", "recall", "forget", "forget_memory", "forget_topic", "note",
    "load_memory", "save_memory", "update_memory",
    "format_memory_for_prompt", "build_context", "reindex_all",
    "active_backend", "stats",
]
