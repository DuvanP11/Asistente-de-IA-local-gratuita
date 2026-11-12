"""NovaCode: el agente de programación de Nova, en la terminal.

Nova ya sabía escribir código (`nova/workflows/code_loop.py`), buscarlo
(`nova/code/index.py`), ejecutarlo con guardas (`nova/computer`) y manejar git
(`nova/vcs`). Lo que no tenía era la **conversación** que ata todo eso: una
sesión donde pedir algo en una frase, ver qué mira el agente, aprobar cada
cambio con su diff delante y seguir tirando del hilo.

    novacode                 # sobre la carpeta actual
    novacode ~/dev/proyecto
    novacode -p "¿dónde se valida el token?"

Los submódulos se cargan de forma perezosa, por la misma razón que en
`nova/brain`: un `__init__` que importa sus submódulos puede formar un ciclo
de locks con cualquier hilo que importe uno directamente.
"""

from __future__ import annotations

__all__ = ["main", "Agente", "Sesion"]


def __getattr__(name: str):
    if name == "main":
        from nova.novacode.cli import main
        return main
    if name == "Agente":
        from nova.novacode.agent import Agente
        return Agente
    if name == "Sesion":
        from nova.novacode.session import Sesion
        return Sesion
    raise AttributeError(f"module 'nova.novacode' has no attribute {name!r}")
