"""Motor de permisos declarativos para NovaCode.

Hoy NovaCode pregunta sí/no por cada herramienta que muta. Eso sirve para
una sesión vigilada, pero no para dejar al agente trabajar en `docs/**`
sin interrupciones ni para prohibir `ejecutar` de forma permanente. La
política se expresa como reglas ordenadas `{accion, recurso, efecto}` y se
evalúa de la última a la primera: la última regla que coincide gana.

    [Regla("editar", "**", DENEGAR), Regla("editar", "docs/**", PERMITIR)]
    decidir(..., "editar", "docs/a.md") -> PERMITIR

Así una excepción se declara después de la regla general, sin inventar
prioridades por gravedad ni por especificidad. Es el mismo contrato que el
`findLast` de OpenCode, pero con tipos y nombres en español y sin adoptar
su arquitectura Effect.
"""

import posixpath
import re
import sys
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

PERMITIR = "permitir"
DENEGAR = "denegar"
PREGUNTAR = "preguntar"

_EFECTOS = {
    PERMITIR: PERMITIR,
    DENEGAR: DENEGAR,
    PREGUNTAR: PREGUNTAR,
    "allow": PERMITIR,
    "deny": DENEGAR,
    "ask": PREGUNTAR,
}

# Herramientas cuyo recurso es una ruta del proyecto. `arbol` entró aquí al
# descubrirse que `denegar listar` no la cubría: lista el árbol igual.
_HERRAMIENTAS_DE_RUTA = {"editar", "escribir", "leer", "listar", "arbol", "patch", "preview"}

# Herramientas que leen todo el proyecto y no aceptan una ruta: su recurso es
# el proyecto entero. Sin esto, `denegar leer **` no las alcanzaba.
_HERRAMIENTAS_AMPLIAS = {"buscar", "buscar_codigo", "git"}

# Acciones que cuentan como «leer» para las reglas. Un `denegar leer **`
# debe impedir también `buscar`, `arbol`, `listar`, `git` y la búsqueda
# semántica: son canales de lectura distintos con el mismo riesgo.
ACCIONES_DE_LECTURA = {"leer", "listar", "buscar", "buscar_codigo", "arbol",
                       "git"}


def acciones_equivalentes(accion: str) -> tuple[str, ...]:
    """Las acciones que deben consultarse además de la propia.

    `leer` es el paraguas de todas las lecturas. La acción concreta se
    consulta primero, así una regla `buscar permitir` puede abrir lo que un
    `leer denegar` cerraba.
    """
    if accion in ACCIONES_DE_LECTURA and accion != "leer":
        return ("leer",)
    return ()


class PermisoInvalido(Exception):
    """Una regla de permiso no se puede interpretar."""


@dataclass(frozen=True)
class Regla:
    """Una regla declarativa: si acción y recurso coinciden, aplica efecto."""

    accion: str
    recurso: str
    efecto: str


def _campo(regla: dict, espanol: str, ingles: str, posicion: int) -> str:
    """Lee una clave con alias en inglés y falla con un mensaje útil."""
    if espanol in regla:
        clave, valor = espanol, regla[espanol]
    elif ingles in regla:
        clave, valor = ingles, regla[ingles]
    else:
        raise PermisoInvalido(
            f"regla {posicion}: falta la clave «{espanol}» (o «{ingles}»)")
    if not isinstance(valor, str):
        raise PermisoInvalido(
            f"regla {posicion}: «{clave}» debe ser texto, "
            f"no {type(valor).__name__}")
    return valor


def _efecto(valor: str, posicion: int) -> str:
    """Traduce allow/deny/ask y valida que el efecto exista."""
    normalizado = valor.strip().lower()
    if normalizado not in _EFECTOS:
        raise PermisoInvalido(
            f"regla {posicion}: efecto «{valor}» no válido; usa "
            f"permitir, denegar o preguntar (allow, deny, ask)")
    return _EFECTOS[normalizado]


def normalizar(reglas: list[dict] | None) -> list[Regla]:
    """Convierte la configuración cruda en reglas validadas.

    Acepta `None` como lista vacía. Cada elemento debe ser un diccionario
    con `accion`/`action`, `recurso`/`resource` y `efecto`/`effect`. Los
    alias en inglés son válidos y los efectos se traducen a español.
    """
    if reglas is None:
        return []
    if not isinstance(reglas, list):
        raise PermisoInvalido(
            f"las reglas deben ser una lista, no {type(reglas).__name__}")

    normalizadas: list[Regla] = []
    for posicion, item in enumerate(reglas, start=1):
        if not isinstance(item, dict):
            raise PermisoInvalido(
                f"regla {posicion}: se esperaba un diccionario, "
                f"no {type(item).__name__}")
        accion = _campo(item, "accion", "action", posicion).strip().lower()
        recurso = _campo(item, "recurso", "resource", posicion)
        efecto = _efecto(_campo(item, "efecto", "effect", posicion), posicion)
        # Se normaliza al guardar, no solo al evaluar: `"./docs/**"` o
        # `"Docs/**"` guardados tal cual quedaban inertes y el usuario veía
        # «regla guardada» sin que nada cambiara.
        if accion in _ACCIONES_DE_RUTA:
            recurso = _normalizar_comodin(recurso)
        normalizadas.append(Regla(accion, recurso, efecto))
    return normalizadas


@lru_cache(maxsize=512)
def _regex_de(patron: str) -> re.Pattern[str]:
    """Traduce un patrón con `*`/`**` a una regex anclada.

    `*` se convierte en `[^/]*` (no cruza segmentos) y `**` en `.*`
    (cruza todo, incluido `/`). El resto se escapa carácter a carácter
    para que `?`, `[` o `.` sean literales y no sintaxis de regex.
    """
    partes: list[str] = []
    i = 0
    while i < len(patron):
        if patron[i] == "*":
            if i + 1 < len(patron) and patron[i + 1] == "*":
                # `**/x` debe casar también con `x` en la raíz: si va seguido
                # de `/`, el directorio entero es opcional. Sin esto, la forma
                # natural de escribir un `denegar` (`**/*.pem`) no protegía
                # los archivos sueltos de la raíz.
                if i + 2 < len(patron) and patron[i + 2] == "/":
                    partes.append("(?:.*/)?")
                    i += 3
                else:
                    partes.append(".*")
                    i += 2
            else:
                partes.append("[^/]*")
                i += 1
        else:
            partes.append(re.escape(patron[i]))
            i += 1
    return re.compile("".join(partes), re.DOTALL)


def coincide(patron: str, valor: str) -> bool:
    """Compara un patrón glob de dos niveles contra un valor.

    Sin comodines es igualdad exacta. Con comodines, `*` casa dentro de un
    segmento y `**` casa cualquier cosa, incluido `/`.

    En macOS el sistema de archivos no distingue mayúsculas: `Docs/a.md` y
    `docs/a.md` son el mismo archivo. Comparar con distinción dejaría que
    un `denegar docs/**` se esquivara escribiendo `Docs/`. Se pliega solo
    cuando el sistema es insensible; en uno sensible, plegar convertiría
    `docs/**` en un permiso sobre un directorio distinto.
    """
    patron, valor = _plegar(patron), _plegar(valor)
    if "*" not in patron:
        return patron == valor
    return _regex_de(patron).fullmatch(valor) is not None


# Por defecto se asume lo de macOS, pero el agente lo ajusta al volumen real
# del proyecto: un APFS formateado como sensible distingue `Docs` de `docs`.
_MAYUSCULAS_INSENSIBLES = sys.platform == "darwin"


def configurar_casefold(insensible: bool) -> None:
    """Declara si el sistema de archivos del proyecto ignora mayúsculas."""
    global _MAYUSCULAS_INSENSIBLES
    _MAYUSCULAS_INSENSIBLES = bool(insensible)


def _plegar(texto: str) -> str:
    """Unifica mayúsculas y forma Unicode si el sistema no las distingue."""
    texto = unicodedata.normalize("NFC", texto)
    if _MAYUSCULAS_INSENSIBLES:
        return texto.casefold()
    return texto


def decidir(reglas: list[Regla], accion: str, recurso: str,
            alternas: tuple[str, ...] = ()) -> str:
    """Devuelve el efecto de la última regla que coincide.

    Sin regla que aplique, la respuesta segura es preguntar.
    """
    efecto = decidir_explicito(reglas, accion, recurso, alternas)
    return PREGUNTAR if efecto is None else efecto


def regla_que_decide(reglas: list[Regla], accion: str, recurso: str,
                     alternas: tuple[str, ...] = ()) -> Regla | None:
    """La regla concreta que gana, para poder mirar su patrón.

    `decidir` dice el efecto pero no si la regla era `ejecutar git *` o
    `ejecutar **`; la diferencia importa cuando el comando lleva `&&`.
    """
    for nombre in (accion, *alternas):
        for regla in reversed(reglas):
            if (coincide(regla.accion, nombre)
                    and coincide(regla.recurso, recurso)):
                return regla
    return None


def decidir_explicito(reglas: list[Regla], accion: str, recurso: str,
                      alternas: tuple[str, ...] = ()) -> str | None:
    """Efecto de la última regla que coincide, o None si no hay ninguna.

    La diferencia importa: el efecto por defecto también es `preguntar`, así
    que un `preguntar` escrito a mano en `leer` se confundía con «no hay
    regla» y la lectura ocurría sin preguntar. Con esto se cumple.
    """
    for nombre in (accion, *alternas):
        for regla in reversed(reglas):
            if (coincide(regla.accion, nombre)
                    and coincide(regla.recurso, recurso)):
                return regla.efecto
    return None


# Acciones cuyo recurso es una ruta y, por tanto, se puede normalizar como tal.
# `ejecutar` queda fuera a propósito: pasar un comando por `normpath` convierte
# `cat docs/../x` en `x` y una regla `cat *` deja de casar.
_ACCIONES_DE_RUTA = _HERRAMIENTAS_DE_RUTA | {"*"}


def _normalizar_comodin(valor: str) -> str:
    """Normaliza un patrón de ruta sin comerse los comodines.

    Colapsa `\\`, `//` y el `./` inicial, y resuelve `a/../b`. Se detiene
    cuando el segmento anterior es un comodín: `**/../x` no se puede resolver
    sin conocer los archivos, y comerlo cambiaría el significado de la regla.
    """
    texto = re.sub(r"/{2,}", "/", valor.replace("\\", "/")).strip()
    absoluto = texto.startswith("/")
    while texto.startswith("./"):
        texto = texto[2:]
    salida: list[str] = []
    for segmento in texto.split("/"):
        if segmento in ("", "."):
            continue
        if segmento == ".." and salida and "*" not in salida[-1]:
            salida.pop()
        else:
            # Un `..` que no se puede resolver (al principio, o detrás de un
            # comodín) se CONSERVA. Descartarlo convertía `../**` en `**`, es
            # decir, un `permitir leer ../**` abría todo el proyecto.
            salida.append(segmento)
    # Un patrón absoluto se conserva con su `/` inicial: así nunca casa con
    # recursos relativos y no se convierte en una regla sobre `tmp/**`.
    return "/" + "/".join(salida) if absoluto else "/".join(salida) or "."


def _normalizar_recurso(valor: str) -> str:
    """Unifica separadores y colapsa `.`, `..` y las barras dobles.

    Colapsar `..` no es cosmética: `docs/../nova/x.py` casa con `docs/**`
    pero la herramienta escribe en `nova/x.py`. Si se evaluara la ruta cruda,
    una regla para la documentación autorizaría el código. `normpath` es
    léxico (no toca el disco) y deja `../fuera` como tal, que no casa con
    ningún patrón relativo al proyecto.
    """
    texto = valor.replace("\\", "/")
    texto = re.sub(r"/{2,}", "/", texto)
    texto = posixpath.normpath(texto or ".")
    # `normpath` conserva el `./` de un único punto; para las reglas es «.».
    return texto[2:] if texto.startswith("./") else texto


def es_de_ruta(nombre: str) -> bool:
    """¿El recurso de esta herramienta es una ruta del proyecto?"""
    return nombre in _HERRAMIENTAS_DE_RUTA


def recurso_de(herramienta: object, args: dict) -> str:
    """Extrae el recurso sobre el que actúa una llamada a herramienta.

    Las herramientas de archivos usan su `ruta`; `ejecutar` usa el
    `comando` sin normalizar (un comando no es una ruta); las que leen todo
    el proyecto valen `**`; cualquier otra se identifica por su nombre.
    """
    nombre = str(getattr(herramienta, "nombre", "") or "")
    argumentos = args if isinstance(args, dict) else {}

    if nombre in _HERRAMIENTAS_DE_RUTA:
        valor = argumentos.get("ruta")
        if not isinstance(valor, str) or not valor.strip():
            valor = "."
        return _normalizar_recurso(valor)
    if nombre == "ejecutar":
        valor = argumentos.get("comando")
        if not isinstance(valor, str):
            valor = "" if valor is None else str(valor)
        return valor.strip()
    if nombre in _HERRAMIENTAS_AMPLIAS:
        return "**"
    return nombre


def agregar(reglas: list[Regla], regla: Regla) -> list[Regla]:
    """Devuelve una lista nueva con la regla al final, sin mutar la original.

    Se usará cuando el usuario responda «siempre»: la concesión queda como
    la regla más reciente y, por tanto, la que gana frente a las anteriores.
    """
    return [*reglas, regla]
