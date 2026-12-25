"""Flux mirando su propio código: analiza, propone, prueba… y se para ahí.

El §9 del pliego pide este camino:

    PROBLEMA → ANÁLISIS → PROPUESTA DE PATCH → BACKUP → SANDBOX →
    TESTS → SI FUNCIONA: PROPONER · SI FALLA: DESTRUIR

Con la allowlist que eligió Duvan, el código fuente no es escribible por el
reparador. Eso no deja este módulo sin sentido: lo convierte en lo que debe
ser. Flux puede leer su código, entender el fallo, escribir un parche,
probarlo de verdad en una copia aislada y **enseñar el diff**. Aplicarlo lo
decide una persona. Un parche probado y explicado ahorra el 90% del trabajo;
el 10% que queda es justo el que no debe automatizarse.

Dos barreras sobre lo que el modelo escriba, antes de que llegue al sandbox:

**Archivos blindados.** Flux no puede proponer cambios a su propia capa de
seguridad. `security.py`, `allowlist.py`, `breaker.py` y este mismo archivo
están vetados: un sistema que puede reescribir sus límites no tiene límites.
Es literal en el §16 —"modificar sus propias restricciones de seguridad"— y
es la clase de regla que hay que aplicar en el código, no en el prompt.

**Construcciones prohibidas.** `eval`, `exec`, `os.system`, `shell=True` y
compañía se rechazan vengan de donde vengan. El modelo no las necesita para
arreglar un import mal puesto, y si las usa es señal de que entendió otra
cosa.
"""

from __future__ import annotations

import ast
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from nova.healing import sandbox
from nova.logging_setup import get_logger

_log = get_logger("app")


# Flux no propone cambios sobre lo que la limita.
_BLINDADOS = {
    "nova/security.py",
    "nova/healing/allowlist.py",
    "nova/healing/breaker.py",
    "nova/healing/selfmod.py",
    "nova/credentials/vault.py",
    ".env",
}

# Construcciones que no aparecen en un parche legítimo de Flux.
_PROHIBIDO = [
    (re.compile(r"\bos\.system\s*\("), "os.system"),
    (re.compile(r"\bshell\s*=\s*True"), "shell=True"),
    (re.compile(r"\beval\s*\("), "eval()"),
    (re.compile(r"\bexec\s*\("), "exec()"),
    (re.compile(r"\b__import__\s*\("), "__import__()"),
    (re.compile(r"\brmtree\s*\(\s*[\"']?/"), "rmtree sobre una ruta absoluta"),
    (re.compile(r"\bchmod\s*\(\s*0o?777"), "chmod 777"),
    (re.compile(r"pickle\.loads?\s*\("), "pickle"),
]


@dataclass
class Propuesta:
    """Un parche probado, listo para que una persona lo mire."""

    archivo: str
    problema: str
    explicacion: str = ""
    diff: str = ""
    contenido_nuevo: str = ""
    validado: bool = False
    tests_ok: bool = False
    salida_tests: str = ""
    motivo_rechazo: str = ""
    lineas_cambiadas: int = 0

    @property
    def aplicable(self) -> bool:
        """Probada y sin rechazos. Aun así la aplica una persona."""
        return self.validado and self.tests_ok and not self.motivo_rechazo

    def to_dict(self) -> dict:
        return {
            "archivo": self.archivo, "problema": self.problema,
            "explicacion": self.explicacion, "validado": self.validado,
            "tests_ok": self.tests_ok, "aplicable": self.aplicable,
            "motivo_rechazo": self.motivo_rechazo,
            "lineas_cambiadas": self.lineas_cambiadas,
            "diff": self.diff[:8000],
        }

    def __str__(self) -> str:
        if self.motivo_rechazo:
            return f"✗ Propuesta rechazada para {self.archivo}: {self.motivo_rechazo}"
        estado = ("probada y lista para revisión" if self.aplicable
                  else "NO pasa las pruebas")
        cabeza = (f"Propuesta para {self.archivo} — {estado}\n"
                  f"  problema: {self.problema}\n"
                  f"  {self.lineas_cambiadas} línea(s) cambiadas\n")
        if self.explicacion:
            cabeza += f"  qué hace: {self.explicacion}\n"
        if not self.tests_ok and self.salida_tests:
            cabeza += f"  tests: {self.salida_tests[:300]}\n"
        return cabeza + "\n" + self.diff[:4000]


# ══════════════════════════════════════════════════════════════════════
#  Barreras
# ══════════════════════════════════════════════════════════════════════

def _blindado(archivo: str) -> str:
    rel = Path(archivo).as_posix().lstrip("./")
    if rel in _BLINDADOS:
        return (f"{rel} es parte de los límites de Flux: no puede proponer "
                f"cambios sobre lo que la restringe")
    if rel.startswith("nova/credentials/"):
        return "las credenciales quedan fuera de la auto-modificación"
    return ""


def _construccion_prohibida(codigo: str, original: str = "") -> str:
    """Busca construcciones peligrosas que el parche AÑADE.

    Se compara con el original a propósito: si `subprocess.run(..., shell=
    True)` ya estaba antes, no es el parche quien lo introduce y bloquearlo
    impediría tocar el archivo para siempre.
    """
    for patron, nombre in _PROHIBIDO:
        nuevas = len(patron.findall(codigo))
        viejas = len(patron.findall(original)) if original else 0
        if nuevas > viejas:
            return f"el parche introduce {nombre}"
    return ""


def validar(archivo: str, contenido: str, original: str = "") -> str:
    """Devuelve el motivo de rechazo, o "" si el parche es aceptable."""
    motivo = _blindado(archivo)
    if motivo:
        return motivo

    if not contenido.strip():
        return "el parche está vacío"

    if archivo.endswith(".py"):
        try:
            ast.parse(contenido)
        except SyntaxError as exc:
            return f"el parche no compila: línea {exc.lineno}, {exc.msg}"

    motivo = _construccion_prohibida(contenido, original)
    if motivo:
        return motivo

    # Un parche que borra el 60% del archivo casi nunca es un arreglo.
    if original:
        if len(contenido) < len(original) * 0.4:
            return (f"el parche recorta el archivo a menos de la mitad "
                    f"({len(original)} → {len(contenido)} caracteres)")
    return ""


def _diff(archivo: str, antes: str, despues: str) -> tuple[str, int]:
    lineas = list(difflib.unified_diff(
        antes.splitlines(keepends=True), despues.splitlines(keepends=True),
        fromfile=f"a/{archivo}", tofile=f"b/{archivo}", n=3))
    cambiadas = sum(1 for l in lineas
                    if (l.startswith("+") or l.startswith("-"))
                    and not l.startswith(("+++", "---")))
    return "".join(lineas), cambiadas


# ══════════════════════════════════════════════════════════════════════
#  El ciclo completo
# ══════════════════════════════════════════════════════════════════════

def proponer(archivo: str, problema: str, *, contenido_nuevo: str = "",
             tests: str = "tests", timeout_tests: int = 300) -> Propuesta:
    """Analiza, valida, prueba en sandbox y devuelve la propuesta.

    `contenido_nuevo` permite pasar el parche ya escrito (para pruebas y
    para cuando lo escribe una persona). Si va vacío, se le pide al modelo
    local — y su salida pasa por las mismas barreras, sin excepción.
    """
    from nova.settings import get_settings
    base = Path(get_settings().base_dir)
    ruta = base / archivo

    propuesta = Propuesta(archivo=archivo, problema=problema)

    motivo = _blindado(archivo)
    if motivo:
        propuesta.motivo_rechazo = motivo
        _log.warning("auto-modificación bloqueada: %s", motivo)
        return propuesta

    if not ruta.exists():
        propuesta.motivo_rechazo = f"{archivo} no existe"
        return propuesta

    original = ruta.read_text(encoding="utf-8-sig")

    if not contenido_nuevo:
        contenido_nuevo, explicacion = _pedir_al_modelo(archivo, original, problema)
        propuesta.explicacion = explicacion
        if not contenido_nuevo:
            propuesta.motivo_rechazo = "el modelo no devolvió un parche usable"
            return propuesta

    propuesta.contenido_nuevo = contenido_nuevo

    motivo = validar(archivo, contenido_nuevo, original)
    if motivo:
        propuesta.motivo_rechazo = motivo
        _log.warning("parche rechazado para %s: %s", archivo, motivo)
        return propuesta
    propuesta.validado = True

    propuesta.diff, propuesta.lineas_cambiadas = _diff(
        archivo, original, contenido_nuevo)
    if not propuesta.diff.strip():
        propuesta.motivo_rechazo = "el parche no cambia nada"
        return propuesta

    # ── Sandbox: aquí es donde se sabe si sirve ───────────────────────
    with sandbox.crear() as sb:
        if not sb.escribir(archivo, contenido_nuevo):
            propuesta.motivo_rechazo = "no pude aplicar el parche en el sandbox"
            return propuesta

        compila, detalle = sb.compila(archivo)
        if not compila:
            propuesta.motivo_rechazo = f"en el sandbox no compila: {detalle}"
            return propuesta

        resultado = sb.correr_tests(tests, timeout=timeout_tests)
        propuesta.tests_ok = resultado.ok
        propuesta.salida_tests = resultado.resumen(600)
        _log.info("propuesta para %s: tests %s (%.0fs)", archivo,
                  "OK" if resultado.ok else "FALLAN", resultado.duracion_s)

    # El sandbox ya no existe: el `with` lo destruyó pase lo que pase.
    return propuesta


def _pedir_al_modelo(archivo: str, original: str, problema: str
                     ) -> tuple[str, str]:
    """Le pide el parche al modelo local. Devuelve (contenido, explicación)."""
    try:
        from nova.brain.router import think
    except Exception as exc:
        _log.debug("sin modelo para proponer parches: %r", exc)
        return "", ""

    # Un archivo enorme no cabe en el contexto y trocearlo daría un parche
    # que no compila. Mejor decirlo que devolver algo a medias.
    if len(original) > 60_000:
        return "", f"{archivo} es demasiado grande para revisarlo entero"

    prompt = (
        f"Este archivo de Flux tiene un problema:\n\n{problema}\n\n"
        f"--- {archivo} ---\n{original}\n--- fin ---\n\n"
        "Devuelve el archivo COMPLETO ya corregido, sin explicaciones, sin "
        "markdown y sin ```. Cambia lo mínimo imprescindible: no reformatees, "
        "no renombres y no toques nada que no sea la causa del problema. "
        "Conserva todos los comentarios y docstrings existentes."
    )
    try:
        salida = think(prompt, system=(
            "Eres un ingeniero de Python corrigiendo un fallo concreto. "
            "Devuelves solo código."))
    except Exception as exc:
        _log.error("el modelo no pudo proponer un parche: %r", exc)
        return "", ""

    codigo = _limpiar_cerca(salida or "")
    return codigo, "parche propuesto por el modelo local"


def _limpiar_cerca(texto: str) -> str:
    """Quita el ```python que el modelo pone aunque se le pida que no."""
    t = texto.strip()
    if t.startswith("```"):
        lineas = t.splitlines()
        lineas = lineas[1:]
        if lineas and lineas[-1].strip().startswith("```"):
            lineas = lineas[:-1]
        t = "\n".join(lineas)
    return t.strip() + "\n" if t.strip() else ""


def aplicar(propuesta: Propuesta, *, confirmado: bool = False) -> str:
    """Escribe la propuesta en producción. Solo con confirmación explícita.

    No hay ruta automática hasta aquí: ni el bucle de vigilancia ni
    `auto_reparar` llaman a esta función. La invoca una persona, después de
    leer el diff.
    """
    if not confirmado:
        return ("Aplicar un parche al código de Flux exige confirmación "
                "explícita. Lee el diff primero.")
    if not propuesta.aplicable:
        return (f"Esa propuesta no está lista: "
                f"{propuesta.motivo_rechazo or 'no pasa los tests'}")

    from nova.healing import audit, backup
    from nova.settings import get_settings

    base = Path(get_settings().base_dir)
    ruta = base / propuesta.archivo

    snap = backup.crear(diagnostico=propuesta.problema,
                        reparacion=f"parche:{propuesta.archivo}")
    snap.guardar(ruta)
    try:
        ruta.write_text(propuesta.contenido_nuevo, encoding="utf-8")
    except OSError as exc:
        return f"No pude escribir {propuesta.archivo}: {exc}"
    snap.sellar()

    audit.registrar("selfmod", detected_problem=propuesta.problema,
                    executed_action=f"parche en {propuesta.archivo}",
                    files_changed=[propuesta.archivo], result="ok",
                    notes=f"{propuesta.lineas_cambiadas} líneas; "
                          f"backup {snap.id}")
    return (f"{propuesta.archivo} parcheado ({propuesta.lineas_cambiadas} "
            f"líneas). Backup en {snap.id}; para deshacerlo: "
            f"salud.py rollback --snapshot {snap.id}")
