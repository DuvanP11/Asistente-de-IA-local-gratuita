"""
Shared singleton for the live JarvisLive instance.

This module exists ONLY to dodge Python's `__main__` vs `main` module-identity
trap: when you run `python main.py`, the script is loaded as `__main__`. A
later `from main import ...` (e.g. by web/dashboard.py) re-imports it as `main`,
creating a SEPARATE module object with its own globals. Any module-level
state set in `main.py` is therefore invisible to importers.

Both `main.py` and `web/dashboard.py` import THIS module the same way, so they
share the same instance pointer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Avoid an import cycle at runtime — only the type checker sees this.
    from main import JarvisLive

_INSTANCE: "JarvisLive | None" = None


def set_instance(instance: "JarvisLive") -> None:
    global _INSTANCE
    _INSTANCE = instance


def get_instance() -> "JarvisLive | None":
    return _INSTANCE
