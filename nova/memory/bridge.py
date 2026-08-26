"""
Puente entre la memoria de siempre y la nueva memoria semántica.

Este archivo es una **capa de compatibilidad**, no un reemplazo. Reexporta
`load_memory`, `update_memory`, `format_memory_for_prompt`, `remember` y
`forget` con exactamente la misma firma y el mismo comportamiento que
`memory/memory_manager.py` — main.py puede seguir importando de donde importa
hoy sin notar nada.

Lo único que añade: cada vez que algo se guarda en la memoria estructurada,
también se indexa en la semántica. Si la indexación falla, la operación
original ya se completó igual. Ese orden es deliberado: la memoria de siempre
manda, la nueva es un extra.
"""

from __future__ import annotations

from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("memory")


# ── Reexportación literal de la API vieja ─────────────────────────────
# Se importa aquí y no dentro de cada función para que `from nova.memory
# import load_memory` sea idéntico a importarlo del módulo original.

from memory.memory_manager import (          # noqa: E402
    load_memory,
    save_memory,
    format_memory_for_prompt,
    forget as _legacy_forget,
    update_memory as _legacy_update_memory,
)


def _index(text: str, metadata: dict | None = None) -> None:
    """Indexa en la memoria semántica sin poder fallar hacia arriba."""
    try:
        from nova.settings import get_settings
        if not get_settings().enable_memory:
            return
        from nova.memory.semantic import get_semantic_memory
        get_semantic_memory().add(text, metadata)
    except Exception as exc:
        _log.debug("indexado semántico omitido: %r", exc)


def update_memory(memory_update: dict) -> dict:
    """Igual que la original, más el indexado semántico de lo guardado."""
    result = _legacy_update_memory(memory_update)

    try:
        for category, entries in (memory_update or {}).items():
            if not isinstance(entries, dict):
                continue
            for key, value in entries.items():
                raw = value.get("value") if isinstance(value, dict) else value
                if not raw:
                    continue
                _index(
                    f"{category}/{key}: {raw}",
                    {"source": "long_term", "category": category, "key": key},
                )
    except Exception as exc:
        _log.debug("indexado de update_memory omitido: %r", exc)

    return result


def remember(key: str, value: str, category: str = "notes") -> str:
    """Misma firma que memory_manager.remember."""
    valid = {"identity", "preferences", "projects", "relationships", "wishes", "notes"}
    if category not in valid:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def forget(key: str, category: str = "notes") -> str:
    """Borra de la estructurada y de la semántica a la vez."""
    result = _legacy_forget(key, category)
    try:
        from nova.memory.semantic import get_semantic_memory, _make_id
        memory = get_semantic_memory()
        for hit in memory.search(f"{category} {key}", top_k=5):
            if hit.metadata.get("key") == key and hit.metadata.get("category") == category:
                memory.delete(hit.id)
    except Exception as exc:
        _log.debug("borrado semántico omitido: %r", exc)
    return result


forget_memory = forget      # alias que ya existía en el módulo original


def forget_topic(topic: str, permanente: bool = True) -> str:
    """Olvida un tema entero, lo busque donde lo busque.

    `forget` exige categoría y clave exactas, y ese es justo el dato que no
    se tiene cuando alguien dice "olvida lo de las persianas": el modelo se
    inventa una clave nueva cada vez. Esto barre por texto, en los tres
    sitios desde los que un tema puede reaparecer:

      1. la memoria estructurada (lo que entra en el prompt de arranque),
      2. los proyectos de diseño abiertos (la oferta de "¿lo retomamos?"),
      3. la memoria semántica (lo que devuelve `nova_recall`).

    Con `permanente`, además veta el término: sin eso, la siguiente frase
    que lo mencione lo vuelve a guardar y volvemos a empezar.
    """
    topic = (topic or "").strip()
    if not topic:
        return "Dime qué tema quieres que olvide."

    from memory.veto import vetar

    borrados: list[str] = []

    # 1. Memoria estructurada
    try:
        memoria = load_memory()
        for categoria, entradas in list(memoria.items()):
            if not isinstance(entradas, dict):
                continue
            for clave, entrada in list(entradas.items()):
                valor = entrada.get("value") if isinstance(entrada, dict) else entrada
                if _menciona(topic, clave, valor):
                    del memoria[categoria][clave]
                    borrados.append(f"{categoria}/{clave}")
        if borrados:
            save_memory(memoria)
    except Exception as exc:
        _log.error("olvido estructurado falló: %r", exc)

    # 2. Proyectos de diseño
    cerrados = 0
    try:
        from nova.designer import get_designer
        store = get_designer().store
        for proyecto in store.list(limit=50):
            if _menciona(topic, proyecto.name, proyecto.brief):
                proyecto.close()
                cerrados += 1
    except Exception as exc:
        _log.debug("cierre de proyectos de diseño omitido: %r", exc)

    # 3. Memoria semántica
    #
    # En vueltas y no en una sola búsqueda: un tema muy hablado deja más
    # menciones que las que devuelve un top_k, y las que sobran son justo
    # las que lo resucitan después. Se repite hasta que una vuelta no borre
    # nada, con tope por si la búsqueda devuelve siempre lo mismo.
    semanticos = 0
    try:
        from nova.memory.semantic import get_semantic_memory
        memoria_sem = get_semantic_memory()
        vistos: set[str] = set()
        for _ in range(20):
            borrados_vuelta = 0
            for hit in memoria_sem.search(topic, top_k=50, aplicar_veto=False):
                if hit.id in vistos:
                    continue
                vistos.add(hit.id)
                if _menciona(topic, hit.text) and memoria_sem.delete(hit.id):
                    semanticos += 1
                    borrados_vuelta += 1
            if not borrados_vuelta:
                break
    except Exception as exc:
        _log.debug("olvido semántico omitido: %r", exc)

    if permanente:
        vetar(topic)

    _log.info("forget_topic(%r): %d entradas, %d proyectos, %d semánticos",
              topic, len(borrados), cerrados, semanticos)
    return (f"Olvidado «{topic}»: {len(borrados)} recuerdo(s), "
            f"{cerrados} proyecto(s) de diseño y {semanticos} nota(s). "
            f"No lo vuelvo a sacar.")


def _menciona(topic: str, *textos: object) -> bool:
    """True si el tema aparece en alguno de los textos.

    Sin tildes, sin mayúsculas y cubriendo el singular: quien dice "olvida
    las persianas" quiere que se vaya también "la persiana".
    """
    from memory.veto import _normalizar, variantes
    formas = variantes(topic)
    if not formas:
        return False
    pajar = _normalizar(" ".join(str(t) for t in textos if t))
    return any(forma in pajar for forma in formas)


# ── Añadidos (no sustituyen a nada) ───────────────────────────────────

def recall(query: str, top_k: int = 5) -> list:
    """Busca en la memoria semántica. Devuelve lista de MemoryHit."""
    try:
        from nova.memory.semantic import get_semantic_memory
        return get_semantic_memory().search(query, top_k=top_k)
    except Exception as exc:
        _log.debug("recall falló: %r", exc)
        return []


def note(text: str, source: str = "conversation", **metadata) -> None:
    """Guarda algo solo en la semántica.

    Para el material que no cabe en la estructurada: turnos de conversación,
    resultados de tareas, observaciones. Sin tope de tamaño porque no entra
    en el prompt salvo que una búsqueda lo recupere.
    """
    meta = {"source": source}
    meta.update({k: v for k, v in metadata.items()
                 if isinstance(v, (str, int, float, bool))})
    _index(text, meta)


def build_context(query: str, max_chars: int = 1200) -> str:
    """Bloque de memoria relevante para inyectar en un prompt."""
    try:
        from nova.memory.semantic import get_semantic_memory
        return get_semantic_memory().context_for(query, max_chars=max_chars)
    except Exception as exc:
        _log.debug("build_context falló: %r", exc)
        return ""


def reindex_all() -> int:
    """Vuelca la memoria estructurada entera a la semántica.

    Se llama una vez al arrancar (barato: los ids son deterministas, así que
    reindexar lo mismo actualiza en vez de duplicar).
    """
    count = 0
    try:
        memory = load_memory()
        for category, entries in (memory or {}).items():
            if not isinstance(entries, dict):
                continue
            for key, entry in entries.items():
                value = entry.get("value") if isinstance(entry, dict) else entry
                if not value:
                    continue
                _index(f"{category}/{key}: {value}",
                       {"source": "long_term", "category": category, "key": key})
                count += 1
        if count:
            _log.info("Memoria estructurada reindexada: %d entradas", count)
    except Exception as exc:
        _log.error("Reindexado falló: %r", exc)
    return count


__all__ = [
    "load_memory", "save_memory", "update_memory", "format_memory_for_prompt",
    "remember", "forget", "forget_memory", "forget_topic", "recall", "note",
    "build_context", "reindex_all",
]
