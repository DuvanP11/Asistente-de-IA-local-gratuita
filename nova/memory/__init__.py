"""
Memoria de Nova, en dos capas que no compiten entre sí.

* **Memoria estructurada** — la de siempre: `memory/long_term.json`, con sus
  categorías (identity, preferences, projects…) y su tope de 2200 caracteres
  porque va dentro del prompt del sistema en cada conexión. No se toca.

* **Memoria semántica** — nueva y sin tope: todo lo que Nova ve y hace se
  indexa para poder recuperarlo por significado. No entra en el prompt salvo
  lo que se recupere para la consulta concreta.

`bridge.py` mantiene ambas sincronizadas: lo que se guarda en la estructurada
se indexa también en la semántica, sin cambiar ni una firma de la API vieja.
"""

from nova.memory.semantic import SemanticMemory, get_semantic_memory
from nova.memory.bridge import (
    remember, recall, forget, forget_topic, load_memory, update_memory,
    format_memory_for_prompt, build_context,
)

__all__ = [
    "SemanticMemory", "get_semantic_memory",
    "remember", "recall", "forget", "forget_topic",
    "load_memory", "update_memory", "format_memory_for_prompt",
    "build_context",
]
