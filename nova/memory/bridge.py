"""
Punto único de entrada a la memoria de Nova.

`main.py` importa de aquí y no se entera de dónde vive el dato. Debajo hay
tres almacenes y este módulo decide cuál manda:

  1. **Obsidian** (`nova/memory/obsidian.py`) — la fuente de verdad. Un
     Markdown por recuerdo dentro del vault, sin tope de tamaño y editable a
     mano. Es lo que se usa siempre que la carpeta esté accesible.

  2. **JSON** (`memory/memory_manager.py`) — el almacén de antes. Queda como
     red de seguridad: si el vault no está (carpeta movida, iCloud sin bajar,
     permisos), Nova sigue arrancando con memoria en vez de sin ella.

  3. **Semántica** (`nova/memory/semantic.py`) — índice de recuperación por
     significado. No sustituye a nada: es lo que permite encontrar un recuerdo
     que no cupo en el prompt.

Sobre el orden de las escrituras
--------------------------------
Primero se guarda en el almacén principal, después se indexa en la semántica.
Ese orden es deliberado: si la indexación falla, el recuerdo ya está a salvo.
Al revés se podría perder.
"""

from __future__ import annotations

from nova.logging_setup import get_logger

_log = get_logger("memory")


# El almacén de siempre, importado con su nombre completo para poder llamarlo
# explícitamente cuando toque hacer de red de seguridad.
from memory import memory_manager as _json_store        # noqa: E402
from nova.memory import obsidian as _vault              # noqa: E402


def _store():
    """Devuelve el almacén activo: el vault si se puede, si no el JSON."""
    try:
        if _vault.is_available():
            return _vault
    except Exception as exc:
        _log.warning("Vault no utilizable, uso el JSON: %r", exc)
    return _json_store


def active_backend() -> str:
    return "obsidian" if _store() is _vault else "json"


# ── API que consume main.py ───────────────────────────────────────────

def load_memory() -> dict:
    return _store().load_memory()


def save_memory(memory: dict) -> None:
    _store().save_memory(memory)


def update_memory(memory_update: dict) -> dict:
    return _store().update_memory(memory_update)


def format_memory_for_prompt(memory: dict | None) -> str:
    return _store().format_memory_for_prompt(memory)


def remember(key: str, value: str, category: str = "notes") -> str:
    return _store().remember(key, value, category)


def forget(key: str, category: str = "notes") -> str:
    return _store().forget(key, category)


forget_memory = forget


# ── Recuperación semántica ────────────────────────────────────────────

def recall(query: str, top_k: int = 5) -> list:
    """Busca por significado. Devuelve lista de MemoryHit, o [] si falla."""
    try:
        from nova.memory.semantic import get_semantic_memory
        return get_semantic_memory().search(query, top_k=top_k)
    except Exception as exc:
        _log.debug("recall falló: %r", exc)
        return []


def note(text: str, source: str = "conversation", **metadata) -> None:
    """Guarda algo solo en la semántica.

    Para material que no merece una nota propia en el vault: turnos de
    conversación, resultados de tareas, observaciones sueltas. No entra en el
    prompt salvo que una búsqueda lo recupere.
    """
    meta = {"source": source}
    meta.update({k: v for k, v in metadata.items()
                 if isinstance(v, (str, int, float, bool))})
    try:
        from nova.settings import get_settings
        if not get_settings().enable_memory:
            return
        from nova.memory.semantic import get_semantic_memory
        get_semantic_memory().add(text, meta)
    except Exception as exc:
        _log.debug("indexado semántico omitido: %r", exc)


def build_context(query: str, max_chars: int = 1200) -> str:
    """Bloque de memoria relevante para una consulta concreta."""
    try:
        from nova.memory.semantic import get_semantic_memory
        return get_semantic_memory().context_for(query, max_chars=max_chars)
    except Exception as exc:
        _log.debug("build_context falló: %r", exc)
        return ""


def reindex_all() -> int:
    """Vuelca el almacén activo entero en la memoria semántica."""
    store = _store()
    if store is _vault:
        return _vault.reindex_all()

    count = 0
    try:
        for category, entries in (_json_store.load_memory() or {}).items():
            if not isinstance(entries, dict):
                continue
            for key, entry in entries.items():
                value = entry.get("value") if isinstance(entry, dict) else entry
                if value:
                    note(f"{category}/{key}: {value}", source="long_term",
                         category=category, key=key)
                    count += 1
    except Exception as exc:
        _log.error("Reindexado falló: %r", exc)
    return count


def stats() -> dict:
    """Estado de la memoria, para diagnóstico."""
    out = {"backend": active_backend()}
    try:
        out["vault"] = _vault.stats()
    except Exception:
        out["vault"] = {"available": False}
    try:
        from nova.memory.semantic import get_semantic_memory
        out["semantic"] = get_semantic_memory().stats()
    except Exception:
        out["semantic"] = {"enabled": False}
    return out


__all__ = [
    "load_memory", "save_memory", "update_memory", "format_memory_for_prompt",
    "remember", "forget", "forget_memory", "recall", "note",
    "build_context", "reindex_all", "active_backend", "stats",
]
