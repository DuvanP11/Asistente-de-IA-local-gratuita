"""
Nova — arquitectura modular local.

Este paquete AÑADE capacidades a Nova; no reemplaza nada de lo que ya existe.
`main.py`, `ui.py`, `actions/`, `agent/`, `memory/` y `web/` siguen funcionando
exactamente igual aunque este paquete no llegue a importarse.

Regla de oro del paquete: **ningún import de nova/ puede tumbar a Nova**.
Por eso todo lo pesado (chromadb, playwright, open-interpreter, reportlab)
se importa de forma perezosa dentro de las funciones que lo necesitan, y
cualquier fallo degrada a un modo reducido en vez de propagar la excepción.

Uso típico desde código existente:

    from nova import get_nova
    nova = get_nova()              # idempotente, barato, no bloquea
    nova.remember("proyecto", "portal de monitoreo")

Uso desde main.py (ya cableado por nova.integration):

    import nova.integration as _nova_integration
    _nova_integration.install()
"""

from __future__ import annotations

__version__ = "1.0.0"
__all__ = ["get_nova", "settings", "__version__"]


def get_nova():
    """Devuelve la fachada única de Nova (singleton perezoso).

    Se importa aquí dentro para que `import nova` sea instantáneo y no
    arrastre SQLite, logging ni nada más hasta que de verdad se use.
    """
    from nova.api.facade import get_nova as _get
    return _get()


def __getattr__(name: str):
    # `nova.settings` sin pagar el coste de cargar el .env al importar nova.
    if name == "settings":
        from nova.settings import get_settings
        return get_settings()
    raise AttributeError(f"module 'nova' has no attribute {name!r}")
