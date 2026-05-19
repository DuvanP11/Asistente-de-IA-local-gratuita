"""
Play music tool for JARVIS.

Searches YouTube for the requested query and opens the first result directly,
so playback starts immediately. Falls back to the search results page if it
cannot resolve a video id.

100% stdlib + urllib — no extra dependencies.
"""

from __future__ import annotations

import re as _re
import urllib.parse
import urllib.request
import webbrowser

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                  " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "es-CO,es;q=0.9,en;q=0.7",
}

_VIDEO_ID_RE = _re.compile(r'"videoId":"([\w-]{11})"')


def _first_video_id(query: str, timeout: float = 6.0) -> str | None:
    """Scrape YouTube search results for the first videoId."""
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query})
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    m = _VIDEO_ID_RE.search(html)
    return m.group(1) if m else None


def play_music(parameters: dict | None = None, **_) -> str:
    """Open YouTube playing the requested song.

    Parameters:
      query: free text. Example: "Billie Jean Michael Jackson".
             If absent, plays Billie Jean by default (because mornings).
    """
    parameters = parameters or {}
    query = (parameters.get("query") or "Billie Jean Michael Jackson").strip()
    if not query:
        query = "Billie Jean Michael Jackson"

    video_id = _first_video_id(query)
    if video_id:
        url = f"https://www.youtube.com/watch?v={video_id}"
        webbrowser.open(url, new=2)
        return f"Reproduciendo «{query}» en YouTube, señor."

    # Fallback: open search page; user clicks first result.
    search_url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query})
    webbrowser.open(search_url, new=2)
    return f"No conseguí resolver el video directamente, señor. Abrí los resultados de búsqueda para «{query}»."


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "Billie Jean Michael Jackson"
    print(play_music({"query": q}))
