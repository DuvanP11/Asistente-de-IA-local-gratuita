"""Qué puede tocar el Repair Agent. Todo lo demás pide permiso.

El §16 del pliego se resume en una frase: Nova no ejecuta comandos que
escriba el modelo. La forma de cumplirlo no es filtrar la salida del modelo
—eso es una carrera que se pierde— sino no dejarle proponer comandos. El
modelo elige una acción de un catálogo cerrado; este módulo decide si esa
acción, con esos parámetros, cae dentro de lo autorizado.

Tres listas, y el orden importa:

1. **Prohibido** gana siempre. Se comprueba primero y no hay excepción.
2. **Permitido** es una lista blanca explícita, no "todo menos".
3. Lo que no está en ninguna necesita a una persona.

Sobre `config/`: Duvan autorizó esa carpeta, pero dentro viven el token de
LinkedIn, la clave de Gemini y los tokens del dashboard y del móvil.
"Autorizar config/" no puede significar "autorizar las credenciales", así
que la carpeta entra por la puerta de los permitidos y sus secretos salen
por la de los prohibidos, que se comprueba antes.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path

from nova.healing.types import CRITICAL_RISK, HIGH, LOW, MEDIUM
from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class Veredicto:
    permitido: bool
    motivo: str = ""
    riesgo: str = LOW
    # True si una persona puede autorizarlo; False si no se hace ni con
    # permiso (borrar credenciales, tocar el sistema operativo).
    autorizable: bool = True

    def __bool__(self) -> bool:
        return self.permitido


# ══════════════════════════════════════════════════════════════════════
#  1. PROHIBIDO — se comprueba primero y gana siempre
# ══════════════════════════════════════════════════════════════════════

# Nombres que delatan un secreto, vivan donde vivan.
_PATRONES_SECRETO = [
    "*api_key*", "*api_keys*", "*.key", "*.pem", "*.p12", "*secret*",
    "*token*", "*credential*", "*password*", "*.env", ".env*",
    "*bytenova_social*", "*dashboard_token*",
]

# Rutas relativas a base_dir que no se tocan ni con autorización.
_INTOCABLES = [
    "config/api_keys.json",
    "config/bytenova_social.json",
    "config/dashboard_token.json",
    "config/phone_token.txt",
    "config/memoria_vetada.txt",     # lo que Duvan pidió olvidar
    "data/api_token.txt",
    ".env",
    ".git",
]

# Carpetas enteras fuera de alcance: son la memoria y la identidad de Nova.
_CARPETAS_INTOCABLES = [
    "memory",           # long_term.json y el veto
    "data/chroma",      # memoria semántica
    "data/faces",       # biometría
    ".git",
    ".venv",
]

# Un archivo de base de datos abierto no se repara copiando encima.
_EXTENSIONES_INTOCABLES = {".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm"}


# ══════════════════════════════════════════════════════════════════════
#  2. PERMITIDO — lista blanca explícita
# ══════════════════════════════════════════════════════════════════════

@dataclass
class ReglaEscritura:
    patron: str          # glob relativo a base_dir
    riesgo: str
    motivo: str


_ESCRITURA_PERMITIDA = [
    # Logs: rotar, truncar y borrar es la reparación más barata que hay.
    ReglaEscritura("logs/*", LOW, "archivo de log"),
    ReglaEscritura("logs/*/*", LOW, "archivo de log"),
    ReglaEscritura("config/*.log", LOW, "log en config/"),

    # Estado efímero: se regenera solo si se borra.
    ReglaEscritura("config/proactive_state.json", LOW, "estado de iniciativa"),
    ReglaEscritura("config/last_wake.json", LOW, "marca del último despertar"),

    # Caché: por definición reconstruible.
    ReglaEscritura("**/__pycache__", LOW, "carpeta de caché de bytecode"),
    ReglaEscritura("**/__pycache__/*", LOW, "caché de bytecode"),
    ReglaEscritura(".pytest_cache", LOW, "carpeta de caché de pytest"),
    ReglaEscritura("**/*.pyc", LOW, "bytecode compilado"),
    ReglaEscritura(".pytest_cache/*", LOW, "caché de pytest"),
    ReglaEscritura("**/.DS_Store", LOW, "basura de Finder"),

    # Zona de trabajo temporal.
    ReglaEscritura("workspace/tmp/*", LOW, "temporal del workspace"),
    ReglaEscritura("data/tmp/*", LOW, "temporal de datos"),

    # Los backups del propio self-healing.
    ReglaEscritura("data/healing_backups/*", LOW, "backup de reparación"),
    ReglaEscritura("data/healing_backups/*/*", LOW, "backup de reparación"),
]


def _base() -> Path:
    from nova.settings import get_settings
    return Path(get_settings().base_dir).resolve()


def puede_escribir(ruta: str | Path) -> Veredicto:
    """¿Puede el Repair Agent escribir o borrar esta ruta?"""
    base = _base()
    try:
        # Se resuelve ANTES de comparar: sin esto,
        # `logs/../config/api_keys.json` pasaría el glob de logs.
        p = Path(ruta).expanduser()
        if not p.is_absolute():
            p = base / p
        p = p.resolve()
    except Exception as exc:
        return Veredicto(False, f"ruta inválida: {exc}", autorizable=False)

    # ── Fuera del proyecto: ni con permiso ────────────────────────────
    try:
        rel = p.relative_to(base)
    except ValueError:
        return Veredicto(
            False, f"fuera del proyecto de Nova ({p})",
            riesgo=CRITICAL_RISK, autorizable=False)

    rel_txt = rel.as_posix()

    # ── Prohibido: gana sobre cualquier permiso ───────────────────────
    for carpeta in _CARPETAS_INTOCABLES:
        if rel_txt == carpeta or rel_txt.startswith(carpeta + "/"):
            return Veredicto(
                False, f"{carpeta}/ está fuera de alcance del reparador",
                riesgo=CRITICAL_RISK, autorizable=False)

    if rel_txt in _INTOCABLES:
        return Veredicto(
            False, f"{rel_txt} contiene credenciales o memoria",
            riesgo=CRITICAL_RISK, autorizable=False)

    if p.suffix.lower() in _EXTENSIONES_INTOCABLES:
        return Veredicto(
            False, "las bases de datos no se reparan escribiendo encima",
            riesgo=HIGH, autorizable=False)

    nombre = p.name.lower()
    for patron in _PATRONES_SECRETO:
        if fnmatch.fnmatch(nombre, patron):
            return Veredicto(
                False, f"el nombre «{p.name}» parece un secreto",
                riesgo=CRITICAL_RISK, autorizable=False)

    # ── Permitido ─────────────────────────────────────────────────────
    for regla in _ESCRITURA_PERMITIDA:
        if _casa(rel_txt, regla.patron):
            return Veredicto(True, regla.motivo, riesgo=regla.riesgo)

    # ── Lo demás: existe, pero hace falta una persona ─────────────────
    riesgo = HIGH if p.suffix == ".py" else MEDIUM
    return Veredicto(
        False, f"{rel_txt} no está en la allowlist; hace falta autorización",
        riesgo=riesgo, autorizable=True)


def _casa(rel: str, patron: str) -> bool:
    """glob con `**` de verdad, que fnmatch no distingue de `*`."""
    if "**/" in patron:
        sufijo = patron.split("**/", 1)[1]
        return any(fnmatch.fnmatch(rel, p) for p in (patron, sufijo)) or \
            any(fnmatch.fnmatch(parte, sufijo)
                for parte in _sufijos(rel))
    return fnmatch.fnmatch(rel, patron)


def _sufijos(rel: str) -> list[str]:
    partes = rel.split("/")
    return ["/".join(partes[i:]) for i in range(len(partes))]


# ══════════════════════════════════════════════════════════════════════
#  3. COMANDOS — argv fijos, nunca una cadena de shell
# ══════════════════════════════════════════════════════════════════════

@dataclass
class ComandoPermitido:
    id: str
    argv: list[str]        # plantilla; {0}, {1}… se sustituyen validados
    riesgo: str
    descripcion: str
    # Validador de cada hueco. Sin esto, un parámetro con `;` o `&&` sería
    # inyección — aunque aquí nunca se pasa por shell, más vale las dos.
    patron_param: str = r"^[A-Za-z0-9._\-]+$"


_COMANDOS = {
    "pip_install": ComandoPermitido(
        id="pip_install",
        argv=["{python}", "-m", "pip", "install", "--no-input", "{0}"],
        riesgo=MEDIUM,
        descripcion="Instalar un paquete que ya esté en requirements.txt",
        patron_param=r"^[A-Za-z0-9][A-Za-z0-9._\-]*(\[[A-Za-z0-9,_\-]+\])?$"),
    "ollama_serve": ComandoPermitido(
        id="ollama_serve",
        argv=["open", "-ga", "Ollama"],
        riesgo=LOW,
        descripcion="Arrancar la app de Ollama en macOS"),
    "ollama_pull": ComandoPermitido(
        id="ollama_pull",
        argv=["ollama", "pull", "{0}"],
        riesgo=MEDIUM,
        descripcion="Descargar un modelo de Ollama",
        patron_param=r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$"),
    "ollama_stop": ComandoPermitido(
        id="ollama_stop",
        argv=["ollama", "stop", "{0}"],
        riesgo=LOW,
        descripcion="Descargar un modelo de la RAM",
        patron_param=r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$"),
    "launchctl_kickstart": ComandoPermitido(
        id="launchctl_kickstart",
        argv=["launchctl", "kickstart", "-k", "gui/{uid}/{0}"],
        riesgo=MEDIUM,
        descripcion="Reiniciar un LaunchAgent de Nova",
        patron_param=r"^com\.bytenova\.[A-Za-z0-9._\-]+$"),
}


def comando(id_comando: str, *params: str) -> tuple[list[str] | None, Veredicto]:
    """Construye el argv de un comando permitido, o explica por qué no.

    Devuelve `(argv, veredicto)`. `argv` es None si no se autoriza. Nunca
    devuelve una cadena: quien lo ejecute tiene que hacerlo sin shell.
    """
    plantilla = _COMANDOS.get(id_comando)
    if plantilla is None:
        return None, Veredicto(
            False, f"«{id_comando}» no es un comando permitido",
            riesgo=CRITICAL_RISK, autorizable=False)

    patron = re.compile(plantilla.patron_param)
    for p in params:
        if not patron.match(str(p)):
            return None, Veredicto(
                False, f"parámetro rechazado: {p!r}",
                riesgo=CRITICAL_RISK, autorizable=False)

    import os
    import sys
    sustituciones = {"python": sys.executable, "uid": str(os.getuid())}
    argv = []
    for parte in plantilla.argv:
        for clave, valor in sustituciones.items():
            parte = parte.replace("{" + clave + "}", valor)
        for i, p in enumerate(params):
            parte = parte.replace("{" + str(i) + "}", str(p))
        if re.search(r"\{\d+\}", parte):
            return None, Veredicto(
                False, f"faltan parámetros para {id_comando}",
                autorizable=True)
        argv.append(parte)

    return argv, Veredicto(True, plantilla.descripcion, riesgo=plantilla.riesgo)


def comandos_permitidos() -> dict[str, str]:
    return {c.id: c.descripcion for c in _COMANDOS.values()}


# ══════════════════════════════════════════════════════════════════════
#  4. DEPENDENCIAS — solo las que Nova ya declara
# ══════════════════════════════════════════════════════════════════════

def dependencias_instalables() -> set[str]:
    """Paquetes de requirements.txt, normalizados.

    Que la lista salga del archivo y no de una constante es la protección
    de verdad: Nova no puede instalar un paquete que ella misma no declare
    necesitar, aunque el modelo se invente el nombre más convincente.
    """
    base = _base()
    nombres: set[str] = set()
    for archivo in ("requirements.txt", "requirements-dev.txt"):
        ruta = base / archivo
        if not ruta.exists():
            continue
        for linea in ruta.read_text(encoding="utf-8", errors="replace").splitlines():
            linea = linea.split("#")[0].strip()
            if not linea or linea.startswith("-"):
                continue
            nombre = re.split(r"[<>=!~\[; ]", linea)[0].strip()
            if nombre:
                nombres.add(nombre.lower().replace("_", "-"))
    return nombres


def puede_instalar(paquete: str) -> Veredicto:
    permitidas = dependencias_instalables()
    limpio = re.split(r"[<>=!~\[]", str(paquete))[0].strip().lower().replace("_", "-")
    if not limpio:
        return Veredicto(False, "paquete vacío", autorizable=False)
    if limpio not in permitidas:
        return Veredicto(
            False,
            f"«{paquete}» no está en requirements.txt: Nova no instala "
            f"paquetes que no declare necesitar",
            riesgo=HIGH, autorizable=True)
    return Veredicto(True, f"{limpio} está en requirements.txt", riesgo=MEDIUM)


# ══════════════════════════════════════════════════════════════════════
#  5. SERVICIOS reiniciables
# ══════════════════════════════════════════════════════════════════════

# `nova` no está aquí a propósito: reiniciar a Nova es reiniciarse a sí
# misma, y un main.py que muere mal deja el proceso fantasma que bloquea el
# listener de aplausos. Siempre lo confirma una persona.
_SERVICIOS = {
    "ollama": (LOW, "Ollama, el cerebro local"),
    "com.bytenova.claplistener": (MEDIUM, "listener de aplausos"),
    "sd_server": (LOW, "servidor de imágenes del Designer"),
}


def puede_reiniciar(servicio: str) -> Veredicto:
    if servicio in ("nova", "main.py", "Nova"):
        return Veredicto(
            False,
            "reiniciar a Nova siempre lo confirma una persona: un cierre "
            "mal hecho deja el proceso fantasma que bloquea el aplauso",
            riesgo=HIGH, autorizable=True)
    entrada = _SERVICIOS.get(servicio)
    if entrada is None:
        return Veredicto(False, f"«{servicio}» no es un servicio reiniciable",
                         riesgo=HIGH, autorizable=True)
    riesgo, descripcion = entrada
    return Veredicto(True, descripcion, riesgo=riesgo)


def resumen() -> str:
    """Lo que Nova puede tocar, en una pantalla."""
    lineas = ["ALLOWLIST DEL REPARADOR", ""]
    lineas.append("Escritura permitida:")
    for r in _ESCRITURA_PERMITIDA:
        lineas.append(f"  {r.patron:<32} {r.motivo} [{r.riesgo}]")
    lineas.append("")
    lineas.append("Nunca, ni con autorización:")
    for c in _CARPETAS_INTOCABLES:
        lineas.append(f"  {c}/")
    for f in _INTOCABLES:
        lineas.append(f"  {f}")
    lineas.append("")
    lineas.append("Comandos:")
    for cid, desc in comandos_permitidos().items():
        lineas.append(f"  {cid:<22} {desc}")
    lineas.append("")
    lineas.append(f"Instalables: {len(dependencias_instalables())} paquetes "
                  f"de requirements.txt")
    lineas.append("Servicios: " + ", ".join(_SERVICIOS))
    return "\n".join(lineas)
