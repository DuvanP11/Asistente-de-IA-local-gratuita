"""
Memoria de Flux sobre un vault de Obsidian.

Sustituye a `memory/long_term.json` como fuente de verdad, manteniendo exacta
la API que `main.py` ya usa (`load_memory`, `update_memory`,
`format_memory_for_prompt`, `remember`, `forget`). Quien llama no nota el
cambio; lo que cambia es dónde vive el dato y qué se puede perder.

El problema que resuelve
------------------------
El JSON tenía un tope duro de 2200 caracteres y, al pasarse, `_trim_to_limit`
**borraba** las entradas más viejas para hacer sitio. Es decir: el límite del
prompt se pagaba con pérdida de datos permanente.

Aquí esas dos cosas se separan, que es el arreglo de fondo:

  * **En disco no hay tope.** Un archivo Markdown por hecho, dentro del vault.
    Nada se borra nunca para hacer sitio.
  * **En el prompt sí hay tope** (`memory_prompt_budget`), pero se resuelve
    *dejando fuera* lo menos relevante, no destruyéndolo. Lo que no entra hoy
    sigue en el vault y puede entrar mañana, o recuperarse por búsqueda
    semántica.

Estructura dentro del vault
---------------------------
    <vault>/Nova/
        MEMORY.md            índice legible, se regenera solo
        Identidad/…          una nota por hecho
        Preferencias/…
        Proyectos/…
        Relaciones/…
        Deseos/…
        Notas/…
        Papelera/…           lo que Flux "olvida" aterriza aquí, no se borra

Cada nota lleva frontmatter plano (sin dependencia de PyYAML):

    ---
    categoria: projects
    clave: monitoring_portal_goal
    actualizado: 2026-08-11
    prioridad: normal
    ---

    El texto del recuerdo, sin límite de longitud.

`prioridad: alta` fija la nota: entra siempre en el prompt, la primera. Se
edita a mano desde Obsidian, que es justamente la gracia de tener esto en
archivos y no en un JSON opaco.

Degradación
-----------
Si el vault no está accesible (carpeta movida, iCloud sin bajar, permisos),
todo cae de vuelta a `memory/memory_manager.py` y Flux sigue funcionando con
la memoria de antes. Una memoria rota no puede tumbar al asistente.
"""

from __future__ import annotations

import re
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path
from threading import RLock

from nova.logging_setup import get_logger

_log = get_logger("memory")
_lock = RLock()


# ── Categorías ────────────────────────────────────────────────────────
# Las claves internas siguen en inglés porque son las que `main.py` y la
# declaración de herramientas de Gemini ya envían. Solo cambia el nombre de
# la carpeta, que es lo que se ve en Obsidian.

CATEGORIES: dict[str, str] = {
    "identity":      "Identidad",
    "preferences":   "Preferencias",
    "projects":      "Proyectos",
    "relationships": "Relaciones",
    "wishes":        "Deseos",
    "notes":         "Notas",
}

# Orden en que se rellena el prompt cuando el presupuesto aprieta. La
# identidad va primero porque es lo que más se echa en falta al reiniciar:
# sin ella Flux no sabe ni con quién habla.
PROMPT_ORDER = ["identity", "preferences", "projects", "relationships", "wishes", "notes"]

TRASH_DIR = "Papelera"
INDEX_FILE = "MEMORY.md"

# Recorte solo al renderizar el prompt. En disco el valor va entero.
PROMPT_VALUE_MAX = 320


# ── Localización del vault ────────────────────────────────────────────

def get_vault_dir() -> Path | None:
    """Carpeta `Nova/` dentro del vault, o None si no se puede usar."""
    try:
        from nova.settings import get_settings
        settings = get_settings()
        if not settings.enable_memory or not settings.enable_obsidian_memory:
            return None
        root = settings.obsidian_nova_dir
        root.mkdir(parents=True, exist_ok=True)
        # Todas las carpetas se crean desde el principio, aunque estén vacías:
        # el vault es para abrirlo tú, y si «Identidad» no aparece en la barra
        # lateral no hay forma de saber que ahí se puede escribir a mano.
        for folder in CATEGORIES.values():
            (root / folder).mkdir(exist_ok=True)
        return root
    except Exception as exc:
        _log.warning("Vault de Obsidian no disponible: %r", exc)
        return None


def is_available() -> bool:
    return get_vault_dir() is not None


# ── Nombres de archivo ────────────────────────────────────────────────

def _slug(key: str) -> str:
    """Clave → nombre de archivo seguro, legible y estable.

    Estable importa más de lo que parece: el nombre se deriva de la clave, así
    que reguardar la misma clave sobrescribe su nota en vez de crear una
    segunda. Es lo que evita el duplicado que ya había en el JSON, donde
    `soporte_persianas_status` y `Soporte Persianas Status` convivían como dos
    recuerdos distintos de la misma cosa.
    """
    text = unicodedata.normalize("NFKD", str(key))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("_", " ").replace("/", " ").strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"[\s-]+", "-", text).strip("-")
    return (text or "sin-titulo")[:80]


def _canonical_key(key: str) -> str:
    """Clave canónica para deduplicar. `Mi Cosa` y `mi_cosa` son la misma."""
    return _slug(key).replace("-", "_")


# ── Frontmatter ───────────────────────────────────────────────────────

def _parse_note(raw: str) -> tuple[dict, str]:
    """Separa frontmatter plano y cuerpo. Tolera notas sin frontmatter."""
    if not raw.startswith("---"):
        return {}, raw.strip()
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw.strip()
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        name, _, value = line.partition(":")
        meta[name.strip().lower()] = value.strip().strip('"').strip("'")
    return meta, parts[2].strip()


def _render_note(category: str, key: str, value: str,
                 updated: str, priority: str = "normal") -> str:
    return (
        "---\n"
        f"categoria: {category}\n"
        f"clave: {key}\n"
        f"actualizado: {updated}\n"
        f"prioridad: {priority}\n"
        "---\n\n"
        f"{value}\n"
    )


# ── Lectura ───────────────────────────────────────────────────────────

def load_memory() -> dict:
    """Vault → el mismo dict que devolvía el JSON.

    Forma: {categoria: {clave: {"value": str, "updated": str, ...}}}
    """
    base = {cat: {} for cat in CATEGORIES}
    root = get_vault_dir()
    if root is None:
        return base

    with _lock:
        for category, folder in CATEGORIES.items():
            directory = root / folder
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                try:
                    meta, body = _parse_note(path.read_text(encoding="utf-8"))
                except Exception as exc:
                    _log.warning("No pude leer %s: %r", path.name, exc)
                    continue
                if not body:
                    continue
                # La clave del frontmatter manda; si falta (nota creada a mano
                # en Obsidian), se usa el nombre del archivo. Así una nota
                # escrita por el usuario cuenta como recuerdo igual que las de
                # Flux, que es justo lo que se busca al mover esto a un vault.
                key = meta.get("clave") or path.stem
                entry = {
                    "value": body,
                    "updated": meta.get("actualizado", ""),
                    "priority": meta.get("prioridad", "normal").lower(),
                    "_path": str(path),
                }
                base[category][key] = entry
    return base


# ── Escritura ─────────────────────────────────────────────────────────

def _write_entry(root: Path, category: str, key: str,
                 value: str, priority: str = "normal") -> bool:
    """Escribe una nota. Devuelve True si el contenido cambió."""
    folder = root / CATEGORIES[category]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_slug(key)}.md"

    existing_priority = priority
    if path.exists():
        try:
            meta, body = _parse_note(path.read_text(encoding="utf-8"))
            # La prioridad la fija el usuario desde Obsidian: si ya está
            # puesta, un guardado de Flux no debe pisarla.
            existing_priority = meta.get("prioridad", priority).lower()
            if body == value.strip():
                return False
        except Exception:
            pass

    updated = datetime.now().strftime("%Y-%m-%d")
    note = _render_note(category, key, value.strip(), updated, existing_priority)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(note, encoding="utf-8")
    tmp.replace(path)        # atómico: Obsidian nunca ve media nota
    return True


def _flatten(update: dict) -> list[tuple[str, str, str]]:
    """{cat: {clave: valor | {"value": …}}} → [(cat, clave, valor)]."""
    out: list[tuple[str, str, str]] = []
    for category, entries in (update or {}).items():
        if category not in CATEGORIES or not isinstance(entries, dict):
            continue
        for key, value in entries.items():
            if isinstance(value, dict):
                value = value.get("value")
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                continue
            # Un tema vetado no vuelve a guardarse: sin esto, "olvida X" servía
            # hasta la siguiente frase que lo mencionara.
            try:
                from memory.veto import esta_vetado
                if esta_vetado(key, text):
                    print(f"[Memory] 🚫 Vetado, no se guarda: {key}")
                    continue
            except Exception:
                pass
            out.append((category, key, text))
    return out


def save_memory(memory: dict) -> None:
    """Vuelca un dict completo al vault. No borra lo que no venga en él."""
    root = get_vault_dir()
    if root is None:
        return
    with _lock:
        for category, key, value in _flatten(memory):
            try:
                _write_entry(root, category, key, value)
            except Exception as exc:
                _log.error("No pude guardar %s/%s: %r", category, key, exc)
        _rebuild_index(root)


def update_memory(memory_update: dict) -> dict:
    """Guarda lo que venga y devuelve la memoria completa, como la de antes."""
    root = get_vault_dir()
    if root is None:
        return load_memory()

    changed: list[str] = []
    with _lock:
        for category, key, value in _flatten(memory_update):
            try:
                if _write_entry(root, category, key, value):
                    changed.append(f"{category}/{key}")
            except Exception as exc:
                _log.error("No pude guardar %s/%s: %r", category, key, exc)

        if changed:
            _rebuild_index(root)
            _log.info("Memoria actualizada: %s", ", ".join(changed))
            print(f"[Memory] 💾 Obsidian: {', '.join(changed)}")
            _schedule_sync()

    # Indexado semántico, siempre después de que el guardado ya esté hecho:
    # si esto falla, el recuerdo ya está a salvo en el vault.
    for category, key, value in _flatten(memory_update):
        _index_semantic(f"{category}/{key}: {value}",
                        {"source": "obsidian", "category": category, "key": key})

    return load_memory()


def remember(key: str, value: str, category: str = "notes") -> str:
    if category not in CATEGORIES:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def forget(key: str, category: str = "notes") -> str:
    """Mueve la nota a Papelera/. Nunca la borra del disco.

    Flux puede equivocarse al decidir qué sobra, y en el JSON un olvido era
    irreversible. Aquí el archivo sigue ahí y se puede rescatar arrastrándolo
    de vuelta desde Obsidian.
    """
    root = get_vault_dir()
    if root is None:
        return f"Not found: {category}/{key}"
    if category not in CATEGORIES:
        category = "notes"

    with _lock:
        path = root / CATEGORIES[category] / f"{_slug(key)}.md"
        if not path.exists():
            return f"Not found: {category}/{key}"
        trash = root / TRASH_DIR
        trash.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            shutil.move(str(path), str(trash / f"{stamp}-{category}-{path.name}"))
        except Exception as exc:
            _log.error("No pude archivar %s/%s: %r", category, key, exc)
            return f"Not found: {category}/{key}"
        _rebuild_index(root)
        _schedule_sync()

    _forget_semantic(category, key)
    return f"Forgotten: {category}/{key}"


forget_memory = forget


# ── Prompt ────────────────────────────────────────────────────────────

def _entry_sort_key(item: tuple[str, dict]) -> tuple:
    """Fijadas primero, luego lo más reciente."""
    key, entry = item
    pinned = 0 if entry.get("priority") == "alta" else 1
    return (pinned, _negated_date(entry.get("updated", "")), key)


def _negated_date(value: str) -> str:
    """Truco para ordenar fechas descendente con una clave ascendente."""
    if not value:
        return "9999-99-99"
    return "".join(chr(ord("9") - int(c)) if c.isdigit() else c for c in value)


def _clip(value: str) -> str:
    value = " ".join(str(value).split())
    if len(value) > PROMPT_VALUE_MAX:
        return value[:PROMPT_VALUE_MAX].rstrip() + "…"
    return value


def format_memory_for_prompt(memory: dict | None) -> str:
    """Bloque de memoria para el prompt, dentro de presupuesto.

    Diferencia clave con la versión del JSON: cuando no cabe todo, aquí se
    **omite** lo menos relevante. Antes se borraba del disco.
    """
    if not memory:
        return ""

    try:
        from nova.settings import get_settings
        budget = get_settings().memory_prompt_budget
    except Exception:
        budget = 6000

    header = "[LO QUE SABES DE ESTA PERSONA — úsalo con naturalidad, nunca lo recites como lista]\n"
    titles = {
        "identity":      None,                    # la identidad va sin encabezado
        "preferences":   "Preferencias:",
        "projects":      "Proyectos y objetivos activos:",
        "relationships": "Personas en su vida:",
        "wishes":        "Deseos y planes:",
        "notes":         "Otras notas:",
    }
    # Campos de identidad que van primero y en este orden concreto.
    id_fields = ["nombre", "name", "edad", "age", "cumpleanos", "birthday",
                 "ciudad", "city", "trabajo", "job", "idioma", "language"]

    lines: list[str] = []
    used = len(header)
    omitted = 0

    for category in PROMPT_ORDER:
        entries = (memory.get(category) or {})
        if not isinstance(entries, dict) or not entries:
            continue

        items = sorted(entries.items(), key=_entry_sort_key)
        if category == "identity":
            rank = {name: i for i, name in enumerate(id_fields)}
            items.sort(key=lambda it: rank.get(_canonical_key(it[0]), len(id_fields)))

        block: list[str] = []
        title = titles.get(category)
        for key, entry in items:
            value = entry.get("value") if isinstance(entry, dict) else entry
            if not value:
                continue
            label = key.replace("_", " ").replace("-", " ").strip().title()
            text = _clip(value)
            line = f"{label}: {text}" if category == "identity" else f"  - {label}: {text}"

            cost = len(line) + 1 + (len(title) + 2 if title and not block else 0)
            pinned = isinstance(entry, dict) and entry.get("priority") == "alta"
            if used + cost > budget and not pinned:
                omitted += 1
                continue
            if title and not block:
                block.append("")
                block.append(title)
            block.append(line)
            used += cost

        lines.extend(block)

    if not lines:
        return ""

    if omitted:
        # Que Flux sepa que hay más es importante: así puede buscarlo en vez
        # de dar por hecho que no lo sabe.
        lines.append("")
        lines.append(f"(Hay {omitted} recuerdo(s) más en el vault que no caben aquí. "
                     f"Si hace falta algo que no ves, búscalo en la memoria.)")

    return header + "\n".join(lines) + "\n"


# ── Índice MEMORY.md ──────────────────────────────────────────────────

def _rebuild_index(root: Path) -> None:
    """Regenera MEMORY.md: la portada del vault, para leerla tú, no Flux."""
    try:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        out = [
            "# Memoria de Flux",
            "",
            "Índice generado automáticamente. **No lo edites**: se reescribe solo.",
            "Para cambiar un recuerdo, abre su nota y edítala; para que entre",
            "siempre en el prompt, pon `prioridad: alta` en su frontmatter.",
            "",
            f"*Actualizado: {stamp}*",
            "",
        ]
        total = 0
        for category, folder in CATEGORIES.items():
            directory = root / folder
            paths = sorted(directory.glob("*.md")) if directory.is_dir() else []
            out.append(f"## {folder} ({len(paths)})")
            out.append("")
            if not paths:
                out.append("*(vacío)*")
                out.append("")
                continue
            for path in paths:
                try:
                    meta, body = _parse_note(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                total += 1
                pin = " 📌" if meta.get("prioridad", "").lower() == "alta" else ""
                fecha = meta.get("actualizado", "")
                resumen = " ".join(body.split())[:100]
                if len(" ".join(body.split())) > 100:
                    resumen += "…"
                out.append(f"- [[{path.stem}]]{pin} — {resumen} *({fecha})*")
            out.append("")

        out.append("---")
        out.append("")
        out.append(f"**{total} recuerdos en total.** Sin límite de tamaño: lo que no")
        out.append("cabe en el prompt se queda aquí, no se borra.")
        (root / INDEX_FILE).write_text("\n".join(out) + "\n", encoding="utf-8")
    except Exception as exc:
        _log.warning("No pude regenerar %s: %r", INDEX_FILE, exc)


def rebuild_index() -> bool:
    root = get_vault_dir()
    if root is None:
        return False
    with _lock:
        _rebuild_index(root)
    return True


# ── Respaldo automático al repo privado ───────────────────────────────
#
# Lo hace Flux y no un agente de launchd por una razón de macOS: TCC bloquea
# a los agentes el acceso a ~/Documents y ~/Downloads, así que un LaunchAgent
# no puede ni leer el script ni tocar el vault sin Acceso a Disco Completo —
# que habría que concederle a /bin/bash, es decir, a cualquier script del
# sistema. Flux ya tiene ese acceso porque la lanza el usuario.
#
# Y encima el disparador es mejor: se respalda cuando la memoria cambia, que
# es exactamente cuando hay algo que respaldar.

_sync_timer = None


def _schedule_sync() -> None:
    """Programa un respaldo, agrupando los cambios seguidos en uno solo.

    Flux suele guardar varias cosas en ráfaga (una conversación deja tres o
    cuatro recuerdos). Sin agrupar saldrían tres o cuatro commits de un
    segundo de diferencia y otros tantos push. El temporizador se reinicia con
    cada cambio: se sincroniza cuando la ráfaga para.
    """
    global _sync_timer
    try:
        from nova.settings import get_settings
        settings = get_settings()
        if not settings.obsidian_autosync:
            return
        script = settings.base_dir / "scripts" / "sync_vault.sh"
        if not script.exists():
            return

        import subprocess
        import threading

        def lanzar() -> None:
            try:
                log = settings.logs_dir / "vault-sync.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with open(log, "a", encoding="utf-8") as salida:
                    salida.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
                    salida.flush()
                    # Sin `check`: que falle el respaldo (sin red, conflicto)
                    # no puede propagarse a Flux. El recuerdo ya está en disco;
                    # el respaldo se reintenta al siguiente cambio.
                    subprocess.run(
                        ["/bin/bash", str(script)],
                        stdout=salida, stderr=salida,
                        timeout=120, cwd=str(settings.base_dir),
                    )
            except Exception as exc:
                _log.debug("respaldo del vault omitido: %r", exc)

        with _lock:
            if _sync_timer is not None:
                _sync_timer.cancel()
            _sync_timer = threading.Timer(settings.obsidian_autosync_delay, lanzar)
            _sync_timer.daemon = True     # no impide que Flux cierre
            _sync_timer.start()
    except Exception as exc:
        _log.debug("no pude programar el respaldo: %r", exc)


# ── Memoria semántica (opcional, nunca bloqueante) ────────────────────

def _index_semantic(text: str, metadata: dict) -> None:
    try:
        from nova.settings import get_settings
        if not get_settings().enable_semantic_memory:
            return
        from nova.memory.semantic import get_semantic_memory
        get_semantic_memory().add(text, metadata)
    except Exception as exc:
        _log.debug("indexado semántico omitido: %r", exc)


def _forget_semantic(category: str, key: str) -> None:
    try:
        from nova.memory.semantic import get_semantic_memory
        memory = get_semantic_memory()
        for hit in memory.search(f"{category} {key}", top_k=5):
            if (hit.metadata.get("key") == key
                    and hit.metadata.get("category") == category):
                memory.delete(hit.id)
    except Exception as exc:
        _log.debug("borrado semántico omitido: %r", exc)


def reindex_all() -> int:
    """Reindexa el vault entero en la memoria semántica."""
    count = 0
    for category, entries in (load_memory() or {}).items():
        for key, entry in entries.items():
            value = entry.get("value") if isinstance(entry, dict) else entry
            if not value:
                continue
            _index_semantic(f"{category}/{key}: {value}",
                            {"source": "obsidian", "category": category, "key": key})
            count += 1
    if count:
        _log.info("Vault reindexado en la memoria semántica: %d notas", count)
    return count


def stats() -> dict:
    root = get_vault_dir()
    if root is None:
        return {"available": False, "vault": None, "total": 0}
    memory = load_memory()
    return {
        "available": True,
        "vault": str(root),
        "total": sum(len(v) for v in memory.values()),
        "by_category": {k: len(v) for k, v in memory.items()},
    }


__all__ = [
    "CATEGORIES", "load_memory", "save_memory", "update_memory",
    "format_memory_for_prompt", "remember", "forget", "forget_memory",
    "rebuild_index", "reindex_all", "is_available", "get_vault_dir", "stats",
]
