"""
News headlines tool for JARVIS.

Fetches top headlines from RSS feeds — BBC News (world) and El Tiempo (Colombia).
Uses stdlib only (no feedparser dependency). Returns a compact, butler-friendly
text block ready for JARVIS to read.
"""

from __future__ import annotations

import html as _html
import re as _re
import urllib.request
import xml.etree.ElementTree as _ET
from typing import Iterable

# Feeds. If one fails, the tool returns whatever it managed to fetch.
_WORLD_FEEDS: list[tuple[str, str]] = [
    ("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml"),
]

_COLOMBIA_FEEDS: list[tuple[str, str]] = [
    ("El Tiempo", "https://www.eltiempo.com/rss/colombia.xml"),
    # Fallback in case El Tiempo's feed misbehaves:
    ("Semana", "https://www.semana.com/rss/"),
]

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JARVIS-Mark-XXXIX)"}


_TAG_RE = _re.compile(r"<[^>]+>")


def _strip_tags(text: str) -> str:
    if not text:
        return ""
    text = _TAG_RE.sub("", text)
    text = _html.unescape(text)
    return _re.sub(r"\s+", " ", text).strip()


def _fetch_feed(url: str, timeout: float = 6.0) -> list[dict[str, str]]:
    """Return a list of {title, summary} dicts from an RSS 2.0 feed."""
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    root = _ET.fromstring(data)
    items = root.findall(".//item")
    out: list[dict[str, str]] = []
    for it in items:
        title = _strip_tags(it.findtext("title") or "")
        desc  = _strip_tags(it.findtext("description") or "")
        if title:
            out.append({"title": title, "summary": desc})
    return out


def _take(feeds: Iterable[tuple[str, str]], count: int) -> list[tuple[str, str]]:
    """Try each feed in order; return up to `count` items as (source, title)."""
    collected: list[tuple[str, str]] = []
    for source, url in feeds:
        if len(collected) >= count:
            break
        try:
            items = _fetch_feed(url)
        except Exception:
            continue
        for it in items:
            if len(collected) >= count:
                break
            collected.append((source, it["title"]))
    return collected


def news_headlines(parameters: dict | None = None, **_) -> str:
    """Main entry point.

    Parameters:
      world_count:    int  — number of world headlines (default 5)
      colombia_count: int  — number of Colombia headlines (default 3)
      include_colombia: bool — set False for world only
    """
    parameters = parameters or {}
    world_count    = int(parameters.get("world_count")    or 5)
    colombia_count = int(parameters.get("colombia_count") or 3)
    include_col    = parameters.get("include_colombia")
    if include_col is None:
        include_col = True

    world = _take(_WORLD_FEEDS, world_count)
    colombia = _take(_COLOMBIA_FEEDS, colombia_count) if include_col else []

    if not world and not colombia:
        return "No conseguí cargar las fuentes de noticias en este momento, señor."

    lines: list[str] = []
    if world:
        lines.append(f"Mundo — {world_count} titulares de {world[0][0]}:")
        for _src, title in world:
            lines.append(f"- {title}")
    if colombia:
        if lines:
            lines.append("")
        lines.append(f"Colombia — {colombia_count} titulares ({colombia[0][0]}):")
        for _src, title in colombia:
            lines.append(f"- {title}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(news_headlines())
