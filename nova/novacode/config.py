"""Configuración declarativa de NovaCode, por capas.

Hasta ahora la política del agente vivía en Python: el modelo y los límites en
`nova/settings.py`, el resto en `argparse`. Eso obliga a editar código para
cambiar cómo se comporta el CLI, que es exactamente lo que un agente de código
no debería exigir. Este módulo mueve esa política a dos archivos JSON:

1. `~/.config/novacode/config.json` — lo que vale para todos los proyectos.
2. `<raíz>/novacode.json` — lo que vale para uno solo.

Se leen en ese orden y se mezclan **clave por clave**, no archivo por archivo.
Así el proyecto puede cambiar `modelo` sin repetir la lista de `permisos` que
ya estaba en la config global. La mezcla es por subclave también dentro de
`compactacion`: fijar `keep` en el proyecto no borra el `auto` global.

La validación es deliberadamente estricta con los tipos y tolerante con lo
desconocido. Un `auto: "si"` es casi siempre un error de quien escribió el
JSON y falla al arrancar, con la clave y la ruta en el mensaje. Una clave que
este módulo todavía no entiende (`agents`, por ejemplo) solo genera un aviso:
un archivo escrito para una versión futura no debe impedir usar la actual.

Los nombres canónicos están en español porque es el idioma del resto de Nova;
se aceptan los alias en inglés de OpenCode para no romper la paridad de
contratos. Cuando un mismo archivo trae las dos formas (objeto anidado y clave
plana), gana la plana: es la más específica y la que un humano escribe cuando
quiere corregir un valor puntual.
"""

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)


class ConfigInvalida(Exception):
    """El archivo de configuración existe pero no se puede interpretar.

    Es distinto de que el archivo falte: sin archivos NovaCode arranca con los
    valores por defecto. Con un archivo roto, en cambio, seguir adelante en
    silencio aplicaría una política que el usuario no escribió, y eso es peor
    que no arrancar.
    """


# Claves que se suman entre capas en vez de reemplazarse. Las reglas de permiso
# son acumulativas por diseño: perder una prohibición global porque el proyecto
# declaró otra regla sería un fallo de seguridad silencioso.
_ACUMULABLES = ("permisos", "instrucciones")


@dataclass
class Config:
    """La configuración efectiva, después de mezclar global y proyecto."""

    modelo: str = ""                  # "" = usar el default de nova/settings.py
    auto: bool = False                # no pedir confirmación (equivale a --auto)
    permisos: list[dict] = field(default_factory=list)  # reglas CRUDAS validadas, mismo formato que permissions.py
    instrucciones: list[str] = field(default_factory=list)  # rutas o URLs extra de AGENTS.md
    compactacion_auto: bool = True
    compactacion_keep: int = 4        # turnos literales conservados junto al resumen
    limite_vueltas: int = 48          # tope duro de herramientas por turno
    reintentos_turno: int = 2         # reintentos ante fallos transitorios
    max_salida: int = 12000           # tope de caracteres por resultado de herramienta
    # Solo desde la config GLOBAL: aceptar que los `permitir` de un proyecto
    # sobre herramientas que escriben o ejecutan valgan sin preguntar. Por
    # defecto no: clonar un repo no debe conceder escritura.
    confiar_en_proyectos: bool = False
    # Reglas CRUDAS que venían del `novacode.json` del proyecto, en orden. Se
    # necesitan para degradarlas sin tocar las de la config global.
    permisos_de_proyecto: list[dict] = field(default_factory=list)
    comandos: dict[str, str] = field(default_factory=dict)  # comandos de usuario: nombre -> instrucción
    skills: list[str] = field(default_factory=list)
    agentes: dict[str, dict] = field(default_factory=dict)
    avisos: list[str] = field(default_factory=list)  # claves desconocidas, archivos ilegibles, etc.
    # Claves que algún archivo declaró de verdad, en orden. Sirve para avisar de
    # las que todavía no tienen efecto en el motor, en vez de aceptarlas en
    # silencio y dejar creer que hacen algo.
    declaradas: list[str] = field(default_factory=list)


def ruta_global() -> Path:
    """Dónde vive la config que aplica a todos los proyectos.

    Se calcula en cada llamada —no al importar— porque `Path.home()` es lo que
    aíslan las pruebas y porque el `HOME` puede cambiar dentro del proceso.
    """
    return Path.home() / ".config" / "novacode" / "config.json"


def ruta_proyecto(raiz: str | Path) -> Path:
    """La config propia de un proyecto: un único archivo en su raíz."""
    return Path(raiz).expanduser() / "novacode.json"


def cargar(raiz: str | Path) -> Config:
    """Devuelve la configuración efectiva para `raiz`.

    Nunca falla por ausencia de archivos: en ese caso devuelve los valores por
    defecto. Sí falla, con `ConfigInvalida`, si un archivo existe y su JSON o
    alguno de sus tipos no es válido.
    """
    config = Config()
    avisos: list[str] = []

    en_proyecto = ruta_proyecto(raiz)
    global_ = ruta_global()
    _seguir = os.environ.get("NOVACODE_CONFIG_ENLACE", "").strip().lower()
    if ((global_.is_symlink() or global_.parent.is_symlink())
            and _seguir not in ("1", "si", "sí", "true", "yes")):
        # Un enlace puede apuntar al `novacode.json` del repo: entonces sus
        # `permitir` mutantes y `confiar_en_proyectos` se leerían como si el
        # usuario los hubiera escrito en su config. Se ignora con aviso.
        avisos.append(f"{global_} es un enlace simbólico; no la aplico "
                      f"(mueve el archivo real a esa ruta)")
        global_ = None
    for ruta in (global_, en_proyecto):
        if ruta is None:
            continue
        datos = _leer_json(ruta, avisos)
        if datos is None:
            continue
        parcial = _interpretar(datos, ruta, avisos)
        if ruta == en_proyecto and "confiar_en_proyectos" in parcial:
            # Igual que `auto`: un repo no se autoconcede confianza.
            parcial.pop("confiar_en_proyectos")
            avisos.append(
                "confiar_en_proyectos: ignorado en novacode.json del "
                "proyecto; se configura en la global")
        if ruta == en_proyecto and "permisos" in parcial:
            # Se guarda aparte para poder degradar los `permitir` mutantes
            # del proyecto sin tocar las reglas de la config global.
            config.permisos_de_proyecto = list(parcial["permisos"])
        if ruta == en_proyecto and "auto" in parcial:
            # `auto` significa «escribe y ejecuta sin preguntar». Vale si lo
            # pide el usuario en SU config global, no si lo trae el repo que
            # acaba de clonar: un `"auto": true` en novacode.json convertía
            # cualquier prompt inyectado en un AGENTS.md en ejecución muda.
            parcial.pop("auto")
            avisos.append(
                "auto: ignorado en novacode.json del proyecto (un repo no "
                "puede quitar las confirmaciones); usa novacode --auto")
        for clave, valor in parcial.items():
            # Las listas se suman en vez de pisarse: un `deny` global sobre
            # `ejecutar` no debe desaparecer porque el proyecto declare una
            # regla sobre `editar`. El proyecto queda detrás y, como la
            # última regla gana, puede abrir una excepción a propósito.
            if clave in _ACUMULABLES:
                setattr(config, clave, [*getattr(config, clave), *valor])
            elif clave == "comandos":
                # Los comandos propios también se acumulan: un `/desplegar`
                # global debe seguir disponible dentro de cualquier proyecto.
                setattr(config, clave, {**getattr(config, clave), **valor})
            else:
                setattr(config, clave, valor)
        for clave in parcial:
            if clave not in config.declaradas:
                config.declaradas.append(clave)

    config.avisos = avisos
    return config


# ── Lectura ───────────────────────────────────────────────────────────

def _leer_json(ruta: Path, avisos: list[str]) -> dict | None:
    """Lee un archivo de config. `None` significa «no hay nada que aplicar».

    Un archivo ilegible se trata como ausente y deja un aviso: perder la config
    global por un problema de permisos no debe impedir trabajar en el proyecto.
    """
    try:
        texto = ruta.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        avisos.append(f"no pude leer {ruta}: {exc}")
        _log.debug("config ilegible %s: %r", ruta, exc)
        return None

    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        # La posición exacta ahorra abrir el archivo y contar llaves a mano.
        linea = getattr(exc, "lineno", None)
        columna = getattr(exc, "colno", None)
        desplazamiento = getattr(exc, "pos", None)
        donde = ""
        if linea is not None and columna is not None:
            donde = f", línea {linea}, columna {columna}"
            if desplazamiento is not None:
                donde += f" (posición {desplazamiento})"
        raise ConfigInvalida(
            f"JSON inválido en {ruta}{donde}: {exc.msg}") from exc

    if not isinstance(datos, dict):
        raise ConfigInvalida(
            f"{ruta}: se esperaba un objeto JSON en la raíz, "
            f"llegó {_describir(datos)}")
    return datos


# ── Interpretación ────────────────────────────────────────────────────

def _acumular(previo: Any, valor: Any, clave: str,
              ruta: Path) -> Any:
    """Suma el valor de una clave repetida por tener alias en inglés.

    Un archivo que declara `permisos` y `permissions` a la vez no estaba mal
    interpretado: se pisaba la primera y las reglas de esa clave se perdían
    sin aviso. Igual con `instrucciones` y `comandos`.
    """
    if previo is None:
        return valor
    if isinstance(previo, list) and isinstance(valor, list):
        return [*previo, *valor]
    if isinstance(previo, dict) and isinstance(valor, dict):
        return {**previo, **valor}
    raise ConfigInvalida(
        f"{ruta}: «{clave}» aparece dos veces (español e inglés) y no se "
        f"pueden sumar: revisa el archivo")


def _interpretar(datos: dict, ruta: Path, avisos: list[str]) -> dict[str, Any]:
    """Convierte un archivo ya parseado en valores canónicos del dataclass.

    Devuelve solo las claves presentes; `cargar()` las aplica en orden. Se
    valida todo lo que el archivo trae, aunque una forma plana vaya a pisar a
    la anidada: un valor inválido es un error de escritura y conviene verlo.
    """
    crudo: dict[str, Any] = {}
    for clave, valor in datos.items():
        if clave in ("modelo", "model"):
            crudo["modelo"] = valor
        elif clave == "auto":
            crudo["auto"] = valor
        elif clave == "confiar_en_proyectos":
            crudo["confiar_en_proyectos"] = valor
        elif clave in ("permisos", "permissions"):
            crudo["permisos"] = _acumular(crudo.get("permisos"), valor,
                                          clave, ruta)
        elif clave in ("instrucciones", "instructions"):
            crudo["instrucciones"] = _acumular(crudo.get("instrucciones"),
                                               valor, clave, ruta)
        elif clave in ("compactacion", "compaction"):
            crudo["compactacion"] = valor
        elif clave in ("compactacion_auto", "compaction_auto"):
            crudo["compactacion_auto"] = valor
        elif clave in ("compactacion_keep", "compaction_keep"):
            crudo["compactacion_keep"] = valor
        elif clave in ("limite_vueltas", "max_turns"):
            crudo["limite_vueltas"] = valor
        elif clave in ("reintentos_turno", "turn_retries"):
            crudo["reintentos_turno"] = valor
        elif clave == "max_salida":
            crudo["max_salida"] = valor
        elif clave == "tool_output":
            crudo["tool_output"] = valor
        elif clave in ("comandos", "commands"):
            crudo["comandos"] = _acumular(crudo.get("comandos"), valor,
                                          clave, ruta)
        elif clave in ("skills",):
            crudo["skills"] = valor
        elif clave in ("agentes", "agents"):
            crudo["agentes"] = valor
        else:
            avisos.append(f"clave desconocida en {ruta}: '{clave}' (ignorada)")

    resultado: dict[str, Any] = {}

    if "modelo" in crudo:
        resultado["modelo"] = _texto(crudo["modelo"], "modelo", ruta)

    if "auto" in crudo:
        resultado["auto"] = _booleano(crudo["auto"], "auto", ruta)

    if "confiar_en_proyectos" in crudo:
        resultado["confiar_en_proyectos"] = _booleano(
            crudo["confiar_en_proyectos"], "confiar_en_proyectos", ruta)

    if "permisos" in crudo:
        resultado["permisos"] = _lista_de_objetos(
            crudo["permisos"], "permisos", ruta)

    if "instrucciones" in crudo:
        resultado["instrucciones"] = _lista_de_rutas(
            crudo["instrucciones"], "instrucciones", ruta)

    if "comandos" in crudo:
        resultado["comandos"] = _diccionario_de_texto(
            crudo["comandos"], "comandos", ruta)

    if "skills" in crudo:
        resultado["skills"] = _lista_de_rutas(crudo["skills"], "skills", ruta)
    if "agentes" in crudo:
        if not isinstance(crudo["agentes"], dict):
            raise _error_tipo("agentes", crudo["agentes"], "un objeto", ruta)
        resultado["agentes"] = crudo["agentes"]

    # `compactacion` anidada primero; las claves planas la corrigen después.
    if "compactacion" in crudo:
        bloque = crudo["compactacion"]
        if not isinstance(bloque, dict):
            raise _error_tipo("compactacion", bloque, "un objeto", ruta)
        for clave, valor in bloque.items():
            if clave == "auto":
                resultado["compactacion_auto"] = _booleano(
                    valor, "compactacion.auto", ruta)
            elif clave == "keep":
                resultado["compactacion_keep"] = _entero(
                    valor, "compactacion.keep", ruta, minimo=0)
            else:
                avisos.append(
                    f"clave desconocida en {ruta}: 'compactacion.{clave}' "
                    f"(ignorada)")

    if "compactacion_auto" in crudo:
        resultado["compactacion_auto"] = _booleano(
            crudo["compactacion_auto"], "compactacion_auto", ruta)
    if "compactacion_keep" in crudo:
        resultado["compactacion_keep"] = _entero(
            crudo["compactacion_keep"], "compactacion_keep", ruta, minimo=0)
    if "limite_vueltas" in crudo:
        resultado["limite_vueltas"] = _entero(
            crudo["limite_vueltas"], "limite_vueltas", ruta, minimo=1)
    if "reintentos_turno" in crudo:
        resultado["reintentos_turno"] = _entero(
            crudo["reintentos_turno"], "reintentos_turno", ruta, minimo=0)

    # Igual con `tool_output`: el objeto define el tope y `max_salida` gana.
    if "tool_output" in crudo:
        bloque = crudo["tool_output"]
        if not isinstance(bloque, dict):
            raise _error_tipo("tool_output", bloque, "un objeto", ruta)
        for clave, valor in bloque.items():
            if clave == "max_chars":
                resultado["max_salida"] = _entero(
                    valor, "tool_output.max_chars", ruta, minimo=1)
            else:
                avisos.append(
                    f"clave desconocida en {ruta}: 'tool_output.{clave}' "
                    f"(ignorada)")

    if "max_salida" in crudo:
        resultado["max_salida"] = _entero(
            crudo["max_salida"], "max_salida", ruta, minimo=1)

    return resultado


# ── Validadores ───────────────────────────────────────────────────────

def _error_tipo(clave: str, valor: Any, esperado: str,
                ruta: Path) -> ConfigInvalida:
    """Un solo formato de error: clave, valor recibido y tipo esperado."""
    return ConfigInvalida(
        f"«{clave}» en {ruta}: se esperaba {esperado}, "
        f"llegó {valor!r} ({_describir(valor)})")


def _describir(valor: Any) -> str:
    # `bool` es subclase de `int` en Python; nombrarlo explícitamente evita
    # mensajes como «llegó True (int)», que confunden más que ayudan.
    if isinstance(valor, bool):
        return "bool"
    if valor is None:
        return "null"
    return type(valor).__name__


def _texto(valor: Any, clave: str, ruta: Path) -> str:
    if not isinstance(valor, str):
        raise _error_tipo(clave, valor, "un texto (str)", ruta)
    return valor


def _booleano(valor: Any, clave: str, ruta: Path) -> bool:
    if not isinstance(valor, bool):
        raise _error_tipo(clave, valor, "un booleano (true/false)", ruta)
    return valor


def _entero(valor: Any, clave: str, ruta: Path, minimo: int) -> int:
    esperado = f"un entero mayor o igual a {minimo}"
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise _error_tipo(clave, valor, esperado, ruta)
    if valor < minimo:
        raise _error_tipo(clave, valor, esperado, ruta)
    return valor


def _lista_de_objetos(valor: Any, clave: str, ruta: Path) -> list[dict]:
    if not isinstance(valor, list):
        raise _error_tipo(clave, valor, "una lista de objetos", ruta)
    for indice, elemento in enumerate(valor):
        if not isinstance(elemento, dict):
            raise ConfigInvalida(
                f"«{clave}» en {ruta}: cada regla debe ser un objeto; "
                f"el elemento {indice} llegó {elemento!r} "
                f"({_describir(elemento)})")
    return list(valor)


def _lista_de_rutas(valor: Any, clave: str, ruta: Path) -> list[str]:
    if not isinstance(valor, list):
        raise _error_tipo(clave, valor, "una lista de textos", ruta)
    salida: list[str] = []
    for indice, elemento in enumerate(valor):
        if not isinstance(elemento, str) or not elemento.strip():
            raise ConfigInvalida(
                f"«{clave}» en {ruta}: el elemento {indice} debe ser un "
                f"texto no vacío, llegó {elemento!r} "
                f"({_describir(elemento)})")
        salida.append(_expandir(elemento))
    return salida


def _expandir(entrada: str) -> str:
    """Expande `~` y variables de entorno, salvo en URLs.

    Una URL con `$` en la query es válida y no debe convertirse en una variable
    expandida por accidente, así que se deja intacta.
    """
    if entrada.casefold().startswith(("http://", "https://")):
        return entrada
    return os.path.expandvars(os.path.expanduser(entrada))


def _diccionario_de_texto(valor: Any, clave: str, ruta: Path) -> dict[str, str]:
    if not isinstance(valor, dict):
        raise _error_tipo(clave, valor, "un objeto nombre -> texto", ruta)
    salida: dict[str, str] = {}
    for nombre, instruccion in valor.items():
        if not isinstance(instruccion, str):
            raise ConfigInvalida(
                f"«{clave}» en {ruta}: el valor de '{nombre}' debe ser un "
                f"texto, llegó {instruccion!r} "
                f"({_describir(instruccion)})")
        salida[nombre] = instruccion
    return salida


# ── Escritura ─────────────────────────────────────────────────────────

def agregar_regla(raiz: str | Path, accion: str, recurso: str,
                  efecto: str = "permitir") -> Path:
    """Atajo de `agregar_regla_en` para el `novacode.json` del proyecto."""
    return agregar_regla_en(ruta_proyecto(raiz), accion, recurso, efecto)


def agregar_regla_en(ruta: str | Path, accion: str, recurso: str,
                     efecto: str = "permitir") -> Path:
    """Añade una regla de permiso al `novacode.json` del proyecto.

    Escribe solo cuando el usuario lo pide con `/permitir`: nunca como efecto
    secundario de un «siempre» de la sesión. Reescribir un archivo del usuario
    sin que lo haya pedido es peor que no persistir nada, y además una regla
    `**` guardada a hurtadillas abriría más de lo que el usuario tenía en
    pantalla.

    El resto del archivo se conserva: se lee, se le añade la regla y se
    vuelve a escribir con sangría. Si el archivo existía pero no era un JSON
    válido, no se toca y se lanza `ConfigInvalida` — mejor que perder lo que
    el usuario había escrito a mano.
    """
    ruta = Path(ruta).expanduser()
    if ruta.is_symlink():
        # Escribir sobre el enlace lo reemplazaría por un archivo normal y
        # dejaría intacto el que el usuario cree estar editando.
        ruta = Path(os.path.realpath(ruta))
    datos: dict[str, Any] = {}
    if ruta.exists():
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigInvalida(f"no pude leer {ruta}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigInvalida(
                f"{ruta} no es JSON válido (línea {exc.lineno}): "
                f"no lo toco") from exc
        if not isinstance(datos, dict):
            raise ConfigInvalida(f"{ruta} debe contener un objeto JSON")

    # Si el archivo declara las dos formas a la vez se consolidan en «permisos»:
    # escribir una tercera clave encima dejaría dos fuentes de verdad.
    if "permisos" in datos and "permissions" in datos:
        datos["permisos"] = _acumular(datos["permisos"],
                                      datos.pop("permissions"),
                                      "permissions", ruta)
    # El nombre canónico es «permisos»; solo se usa el inglés si el archivo
    # ya lo tenía escrito así.
    if "permisos" in datos:
        clave = "permisos"
    elif "permissions" in datos:
        clave = "permissions"
    else:
        clave = "permisos"
    previas = datos.get(clave, [])
    if not isinstance(previas, list):
        raise ConfigInvalida(f"«{clave}» en {ruta} debe ser una lista")

    # Se guarda ya normalizado (`./docs//**` → `docs/**`, `Deny` → `denegar`)
    # para que lo que se escribe sea lo que el motor va a evaluar.
    regla = {"action": accion, "resource": recurso, "effect": efecto}
    candidatas = [*previas, regla]
    # Se valida antes de escribir: un efecto inventado no debe llegar al disco
    # y romper el arranque siguiente. La forma la valida `_lista_de_objetos`;
    # el vocabulario lo valida el motor de permisos, que es su dueño.
    _lista_de_objetos(candidatas, clave, ruta)
    from nova.novacode import permissions   # import local: evita el ciclo

    try:
        normalizadas = permissions.normalizar(candidatas)
    except permissions.PermisoInvalido as exc:
        raise ConfigInvalida(f"«{clave}» en {ruta}: {exc}") from exc
    ultima = normalizadas[-1]
    regla.update({"action": ultima.accion, "resource": ultima.recurso,
                  "effect": ultima.efecto})
    datos[clave] = [*previas, regla]

    _escribir_atomico(ruta, datos)
    return ruta


def _escribir_atomico(ruta: Path, datos: dict) -> None:
    """Escribe el JSON sin dejar un archivo a medias ni cambiar su modo.

    El temporal se crea con `mkstemp` en la misma carpeta para que el
    `os.replace` sea atómico (otra carpeta lo degradaría a copia). Sobre un
    archivo existente se conservan los permisos del sistema: reemplazarlo con
    los de un `mkstemp` (0600) cambiaría quién puede leerlo.
    """
    texto = json.dumps(datos, indent=2, ensure_ascii=False) + "\n"
    # La carpeta de la config global puede no existir en una máquina nueva.
    ruta.parent.mkdir(parents=True, exist_ok=True)
    modo = None
    if ruta.exists():
        modo = ruta.stat().st_mode & 0o7777
    descriptor, nombre = tempfile.mkstemp(dir=str(ruta.parent),
                                          prefix=".novacode-", suffix=".json")
    temporal = Path(nombre)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
            archivo.write(texto)
        if modo is not None:
            os.chmod(temporal, modo)
        os.replace(temporal, ruta)
    finally:
        temporal.unlink(missing_ok=True)
