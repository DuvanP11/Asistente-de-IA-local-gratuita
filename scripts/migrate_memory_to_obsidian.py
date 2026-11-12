#!/usr/bin/env python3
"""
Migra `memory/long_term.json` al vault de Obsidian.

Es idempotente: se puede ejecutar las veces que haga falta. Y no destruye
nada — el JSON original se conserva y además se hace copia con fecha.

Además de copiar, arregla tres cosas concretas que venían del JSON:

  * **Duplicados por formato de clave.** `soporte_persianas_status` y
    `Soporte Persianas Status` eran dos recuerdos distintos de lo mismo. Se
    agrupan por clave canónica y se queda el más reciente.

  * **Categorías fantasma.** `user_mood` no existe en `_empty_memory()`, así
    que `format_memory_for_prompt` no la renderizaba nunca: ocupaba
    presupuesto y Nova no la veía. Se reubica en `notes`.

  * **Valores recortados.** El JSON cortaba a 380 caracteres con `…`. Eso ya
    no se puede recuperar, pero sí se marca para que se vea cuál quedó a
    medias.

Uso:
    python3 scripts/migrate_memory_to_obsidian.py            # migra
    python3 scripts/migrate_memory_to_obsidian.py --dry-run  # solo enseña
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from nova.memory import obsidian                    # noqa: E402

JSON_PATH = BASE_DIR / "memory" / "long_term.json"

# Categorías que el JSON acumuló y que no existen en el esquema. Se reubican
# en vez de tirarse: son recuerdos reales, solo estaban mal archivados.
CATEGORY_ALIASES = {
    "user_mood": "notes",
    "mood": "notes",
    "health": "notes",
}


def _load_json() -> dict:
    if not JSON_PATH.exists():
        print(f"⚠️  No existe {JSON_PATH}; no hay nada que migrar.")
        return {}
    try:
        data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"❌ No pude leer el JSON: {exc!r}")
        return {}


def _collect(data: dict) -> tuple[dict, list[str]]:
    """JSON → {categoria: {clave: entrada}} ya deduplicado."""
    notes: list[str] = []
    # clave canónica → (categoria, clave original, entrada)
    best: dict[tuple[str, str], tuple[str, str, dict]] = {}

    for raw_category, entries in data.items():
        if not isinstance(entries, dict):
            continue
        category = CATEGORY_ALIASES.get(raw_category, raw_category)
        if category not in obsidian.CATEGORIES:
            notes.append(f"   ↪︎  categoría «{raw_category}» desconocida → notes")
            category = "notes"
        elif category != raw_category:
            notes.append(f"   ↪︎  «{raw_category}» reubicada en «{category}» "
                         f"(no se renderizaba nunca en el prompt)")

        for key, entry in entries.items():
            value = entry.get("value") if isinstance(entry, dict) else entry
            if not value or not str(value).strip():
                continue
            updated = entry.get("updated", "") if isinstance(entry, dict) else ""
            canon = (category, obsidian._canonical_key(key))
            candidate = (category, key, {"value": str(value).strip(), "updated": updated})

            if canon in best:
                _, prev_key, prev = best[canon]
                # Gana el más reciente; a igualdad de fecha, el texto más largo
                # (el corto suele ser una versión truncada del mismo hecho).
                newer = (updated, len(str(value))) > (prev.get("updated", ""), len(prev["value"]))
                notes.append(
                    f"   ⚠︎  duplicado: «{prev_key}» y «{key}» → me quedo con "
                    f"«{key if newer else prev_key}»"
                )
                if not newer:
                    continue
            best[canon] = candidate

    out: dict[str, dict] = {}
    for category, key, entry in best.values():
        out.setdefault(category, {})[key] = entry
    return out, notes


def main() -> int:
    dry_run = "--dry-run" in sys.argv

    if not obsidian.is_available():
        print("❌ El vault de Obsidian no está accesible.")
        print("   Revisa OBSIDIAN_VAULT en el .env y que la carpeta exista.")
        return 1

    root = obsidian.get_vault_dir()
    print(f"📁 Vault: {root}")

    data = _load_json()
    if not data:
        return 1

    collected, notes = _collect(data)
    total = sum(len(v) for v in collected.values())

    print(f"\n📦 {total} recuerdos para migrar:\n")
    for category in obsidian.CATEGORIES:
        entries = collected.get(category, {})
        marker = "  " if entries else "  "
        print(f"{marker}{obsidian.CATEGORIES[category]:<14} {len(entries)}")
        for key, entry in entries.items():
            flag = " ✂️ truncado en el JSON" if entry["value"].endswith("…") else ""
            print(f"      · {key}{flag}")

    if notes:
        print("\n🔧 Arreglos aplicados:")
        for line in notes:
            print(line)

    if dry_run:
        print("\n(--dry-run: no se ha escrito nada)")
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = JSON_PATH.with_name(f"long_term.{stamp}.bak.json")
    shutil.copy2(JSON_PATH, backup)
    print(f"\n💾 Copia de seguridad: {backup.name}")

    obsidian.update_memory(collected)
    obsidian.rebuild_index()

    written = obsidian.load_memory()
    written_total = sum(len(v) for v in written.values())
    print(f"✅ {written_total} notas en el vault.")

    if written_total < total:
        print(f"⚠️  Esperaba {total}. Revisa el log de Nova.")
        return 1

    indexed = obsidian.reindex_all()
    if indexed:
        print(f"🔎 {indexed} notas indexadas en la memoria semántica.")
    else:
        print("ℹ️  Sin indexado semántico (Ollama apagado). El vault funciona igual;")
        print("   solo la búsqueda por significado queda pendiente.")

    print(f"\n📖 Abre «{obsidian.CATEGORIES['identity']}» en Obsidian: está vacía.")
    print("   Nova no sabe tu nombre ni a qué te dedicas — es lo primero que")
    print("   conviene rellenar, a mano o contándoselo a ella.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
