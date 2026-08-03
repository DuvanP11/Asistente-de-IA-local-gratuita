"""ByteNova — cola de posts para la publicación automática en redes.

Persistencia en config/bytenova_posts.json. Cada post:
    {id, title, image, text, status (pending|published), published_at, url}

El runner (bytenova_post_runner.py) toma el siguiente pendiente y lo publica.
Thread-safe y con escritura atómica, igual que portal_store.py.
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
from pathlib import Path
from typing import Any, Optional

_BASE = Path(__file__).resolve().parent.parent
_PATH = _BASE / "config" / "bytenova_posts.json"
_LOCK = threading.Lock()


def _load() -> dict[str, Any]:
    if not _PATH.exists():
        return {"posts": []}
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"posts": []}
        data.setdefault("posts", [])
        return data
    except Exception:
        return {"posts": []}


def _save(data: dict[str, Any]) -> None:
    tmp = _PATH.with_name(_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_PATH)


def list_posts() -> list[dict[str, Any]]:
    with _LOCK:
        return list(_load()["posts"])


def next_pending() -> Optional[dict[str, Any]]:
    """El siguiente post sin publicar, en el orden de la lista."""
    with _LOCK:
        for p in _load()["posts"]:
            if p.get("status") != "published":
                return dict(p)
    return None


def mark_published(post_id: str, url: str = "") -> bool:
    with _LOCK:
        data = _load()
        for p in data["posts"]:
            if p.get("id") == post_id:
                p["status"]       = "published"
                p["published_at"] = _dt.date.today().isoformat()
                p["url"]          = url
                _save(data)
                return True
    return False


def queue_status() -> dict[str, int]:
    with _LOCK:
        posts = _load()["posts"]
    published = sum(1 for p in posts if p.get("status") == "published")
    return {
        "total":     len(posts),
        "published": published,
        "pending":   len(posts) - published,
    }


def update_text(post_id: str, text: str) -> Optional[dict[str, Any]]:
    """Reemplaza el texto de un post. Devuelve el post, o None si no existe."""
    text = (text or "").strip()
    if not text:
        raise ValueError("El texto no puede estar vacío.")
    with _LOCK:
        data = _load()
        for p in data["posts"]:
            if p.get("id") == post_id:
                p["text"] = text
                _save(data)
                return dict(p)
    return None


def get_queue() -> dict[str, Any]:
    """Payload para el portal: lista de posts + resumen + cuál sigue."""
    with _LOCK:
        posts = list(_load()["posts"])
    published = sum(1 for p in posts if p.get("status") == "published")
    next_id = ""
    for p in posts:
        if p.get("status") != "published":
            next_id = p.get("id", "")
            break
    return {
        "posts":     posts,
        "next_id":   next_id,
        "total":     len(posts),
        "published": published,
        "pending":   len(posts) - published,
    }


if __name__ == "__main__":
    st = queue_status()
    print(f"Cola: {st['pending']} pendientes / {st['published']} publicados "
          f"/ {st['total']} total")
    nxt = next_pending()
    print("Siguiente:", nxt["title"] if nxt else "— (vacía)")
