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
    #
    # Se olvida entrada por entrada con `forget` y no reescribiendo el diccionario
    # entero: `save_memory` del vault solo AÑADE, nunca borra lo que falta, así
    # que un "del + save_memory" dejaba las notas intactas en Obsidian. `forget`
    # funciona igual con los dos almacenes (en el vault mueve la nota a Papelera/,
    # de donde se puede rescatar si Nova se equivocó de tema).
    try:
        memoria = load_memory()
        for categoria, entradas in list(memoria.items()):
            if not isinstance(entradas, dict):
                continue
            for clave, entrada in list(entradas.items()):
                valor = entrada.get("value") if isinstance(entrada, dict) else entrada
                if _menciona(topic, clave, valor):
                    forget(clave, categoria)
                    borrados.append(f"{categoria}/{clave}")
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
    "remember", "forget", "forget_memory", "forget_topic", "recall", "note",
    "build_context", "reindex_all", "active_backend", "stats",
]
