"""
Control de versiones para Nova.

Nova ya sabía escribir código, ejecutarlo y corregirlo. Lo que no sabía era
versionarlo: no había una sola llamada a git en todo el proyecto. Esta capa
cubre ese hueco con las guardas del resto del sistema — rutas validadas por
`nova.security`, ramas principales protegidas y confirmación obligatoria antes
de descartar trabajo.
"""

from nova.vcs.git import (
    GitRepo, GitResult, ConfirmacionRequerida, RAMAS_PROTEGIDAS, abrir,
)

__all__ = ["GitRepo", "GitResult", "ConfirmacionRequerida",
           "RAMAS_PROTEGIDAS", "abrir"]
