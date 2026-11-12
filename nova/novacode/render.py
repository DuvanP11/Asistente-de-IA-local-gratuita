"""Lo que se ve. Rich, sin florituras.

La regla que guía todo este archivo: **el usuario tiene que poder leer la
sesión de arriba abajo y entender qué hizo el agente sin preguntar**. Por eso
cada herramienta deja una línea con su nombre y sus argumentos reales, cada
edición enseña el diff antes de aplicarse y los errores salen en rojo con el
motivo, no con un "algo falló".

Nada de barras de progreso animadas ni spinners decorativos: el trabajo real
lo hace un modelo local que tarda segundos, y lo honesto es enseñar el texto
según llega, que además deja ver enseguida si se está yendo por donde no es.
"""

from __future__ import annotations

import sys
from pathlib import Path

from rich.console import Console
from rich.padding import Padding
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

# Paleta corta a propósito. Cada color significa una cosa y solo una.
PRINCIPAL = "cyan"
APAGADO = "grey50"
OK = "green"
AVISO = "yellow"
ERROR = "red"
HERRAMIENTA = "bright_blue"

console = Console(highlight=False, soft_wrap=False)


def banner(raiz: Path, modelo: str, backend: str = "") -> None:
    """La mascota de Nova (mascota.py) a la izquierda y los datos a su lado."""
    from nova.novacode import mascota

    titulo = Text("NovaCode", style=f"bold {PRINCIPAL}")
    detalle = Text(modelo or "sin modelo", style=APAGADO)
    if backend:
        detalle.append(f"  ·  {backend}", style=APAGADO)
    texto = [titulo, detalle, Text(_ruta_corta(raiz), style=APAGADO),
             Text("/help", style=APAGADO)]

    def pintar(dibujo: list[Text]) -> Padding:
        # El texto va centrado en vertical contra la mascota.
        arriba = (len(dibujo) - len(texto)) // 2
        columna = [Text()] * arriba + texto
        rejilla = Table.grid(padding=(0, 3))
        rejilla.add_column()
        rejilla.add_column()
        for i, linea in enumerate(dibujo):
            rejilla.add_row(linea, columna[i] if i < len(columna) else "")
        return Padding(rejilla, (1, 0, 1, 2))

    mascota.animar(pintar)


def _ruta_corta(p: Path) -> str:
    try:
        relativa = Path(p).resolve().relative_to(Path.home())
        return "~" if relativa == Path(".") else f"~/{relativa}"
    except ValueError:
        return str(p)


def prompt_usuario() -> str | None:
    """Lee una línea del usuario.

    Devuelve **None** solo con Ctrl-D (EOF), y `""` si se pulsó Enter sin
    escribir nada. La diferencia importa: confundirlas hacía que un Enter de
    más cerrara la sesión entera, que es exactamente lo que nadie espera de
    un REPL. Ctrl-C tampoco sale: vuelve a preguntar.
    """
    try:
        console.print()
        return console.input(f"[bold {PRINCIPAL}]> [/]").strip()
    except EOFError:
        return None
    except KeyboardInterrupt:
        return ""


def texto_usuario(texto: str) -> None:
    console.print()
    console.print(f"[bold {PRINCIPAL}]> [/]{texto}")


class StreamProsa:
    """Pinta la respuesta del modelo según llega."""

    def __init__(self):
        self._algo = False

    def escribir(self, trozo: str) -> None:
        if not trozo:
            return
        if not self._algo:
            console.print()
            sys.stdout.write("  ")
            self._algo = True
        # Sin markup de Rich: el modelo escribe corchetes y no queremos que
        # `[algo]` se interprete como una etiqueta de color.
        sys.stdout.write(trozo.replace("\n", "\n  "))
        sys.stdout.flush()

    def cerrar(self) -> None:
        if self._algo:
            sys.stdout.write("\n")
            sys.stdout.flush()


def llamada_herramienta(descripcion: str) -> None:
    console.print(f"\n  [{HERRAMIENTA}]⏺[/] [bold]{descripcion}[/]")


def resultado_herramienta(ok: bool, detalle: str, salida: str = "",
                          mostrar_salida: bool = False) -> None:
    color = APAGADO if ok else ERROR
    if detalle:
        console.print(f"    [{color}]└ {detalle}[/]")
    if mostrar_salida and salida:
        for linea in salida.splitlines()[:14]:
            console.print(f"      [{APAGADO}]{_escapar(linea[:160])}[/]")
        sobran = len(salida.splitlines()) - 14
        if sobran > 0:
            console.print(f"      [{APAGADO}]… {sobran} líneas más[/]")


def error(mensaje: str) -> None:
    console.print(f"    [{ERROR}]└ {mensaje}[/]")


def aviso(mensaje: str) -> None:
    console.print(f"  [{AVISO}]{mensaje}[/]")


def info(mensaje: str) -> None:
    console.print(f"  [{APAGADO}]{mensaje}[/]")


def _escapar(texto: str) -> str:
    return texto.replace("[", "\\[")


# ══════════════════════════════════════════════════════════════════════
#  Diffs
# ══════════════════════════════════════════════════════════════════════

def diff(texto_diff: str, compacto: bool = True, maximo: int = 40) -> None:
    """Pinta un unified diff. Compacto = solo las líneas que cambian."""
    if not texto_diff.strip():
        console.print(f"    [{APAGADO}]sin cambios[/]")
        return

    lineas = texto_diff.splitlines()
    pintadas = 0
    for linea in lineas:
        if linea.startswith(("+++", "---")):
            continue
        if linea.startswith("@@"):
            if not compacto:
                console.print(f"    [{APAGADO}]{_escapar(linea)}[/]")
            continue
        if linea.startswith("+"):
            console.print(f"    [{OK}]+ {_escapar(linea[1:])}[/]")
            pintadas += 1
        elif linea.startswith("-"):
            console.print(f"    [{ERROR}]- {_escapar(linea[1:])}[/]")
            pintadas += 1
        elif not compacto:
            console.print(f"    [{APAGADO}]  {_escapar(linea[1:])}[/]")
        if pintadas >= maximo:
            console.print(f"    [{APAGADO}]… diff recortado; "
                          f"«d» lo enseña entero[/]")
            return


def codigo(texto: str, lenguaje: str = "python", titulo: str = "") -> None:
    if titulo:
        console.print(f"  [{APAGADO}]{titulo}[/]")
    console.print(Syntax(texto, lenguaje, theme="ansi_dark",
                         line_numbers=False, word_wrap=True))


# ══════════════════════════════════════════════════════════════════════
#  Permisos
# ══════════════════════════════════════════════════════════════════════

def pedir_permiso(accion: str, hay_diff: bool = False) -> str:
    """Devuelve 's' (sí), 'n' (no), 'd' (ver diff), 'a' (siempre) o 'x'.

    'x' es EOF: no hay nadie al otro lado del stdin. Es distinto de 'n' a
    propósito — un «no» es una respuesta y el agente puede proponer otra
    cosa, pero sin nadie que conteste, seguir preguntando es un bucle
    garantizado. El agente corta el turno.
    """
    opciones = "s/n/a=siempre" + ("/d=ver diff" if hay_diff else "")
    while True:
        try:
            console.print()
            r = console.input(
                f"    [bold {AVISO}]¿{accion}?[/] [{APAGADO}][{opciones}][/] "
            ).strip().lower()
            # Con stdin redirigido no hay eco del Enter, así que la
            # siguiente línea se pintaría pegada a la pregunta.
            if not sys.stdin.isatty():
                console.print()
        except EOFError:
            console.print()
            return "x"
        except KeyboardInterrupt:
            console.print()
            return "n"
        if r in ("", "s", "si", "sí", "y", "yes"):
            return "s"
        if r in ("n", "no"):
            return "n"
        if r in ("a", "always", "siempre"):
            return "a"
        if hay_diff and r in ("d", "diff", "ver"):
            return "d"
        console.print(f"    [{APAGADO}]responde {opciones}[/]")


def pedir_continuacion() -> bool:
    """Pregunta si se continúa después del bloque seguro de 12 pasos."""
    try:
        respuesta = console.input(
            f"  [{AVISO}]He llegado a 12 pasos. ¿Sigo? [s/n][/] "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return respuesta in ("", "s", "si", "sí", "y", "yes", "sigo")


def separador() -> None:
    console.print(f"[{APAGADO}]{'─' * min(console.width, 72)}[/]")
