"""Cómo el modelo pide una herramienta, y cómo se le entiende.

`qwen2.5-coder:7b` —el modelo de código de Nova, y el que mejor programa de
los que caben en este Mac— **no emite tool calls nativos de Ollama**.
`qwen3:14b` sí, pero ocupa el doble de RAM. Atarse a las tool calls nativas
significaría o renunciar al mejor modelo de código o renunciar a la mitad de
la memoria del equipo.

Así que el protocolo primario es de texto:

    <tool>
    {"name": "leer", "args": {"ruta": "auth.py"}}
    </tool>

Probado con el coder: acierta el bloque, acierta los argumentos y —lo que
suele fallar— sabe **no** usarlo cuando la respuesta no necesita herramienta.
Y funciona igual con Gemini de respaldo, que es lo que hace que NovaCode no
dependa de qué modelo haya arrancado hoy.

Las tool calls nativas se aceptan también, si el modelo las manda. No cuesta
nada y con qwen3:14b salen más limpias.

El parser es deliberadamente indulgente: acepta el bloque con o sin cercas de
markdown, con `arguments` en vez de `args`, y con los argumentos en la raíz
del objeto. Un 7B se equivoca en la forma mucho más que en el fondo, y
rechazar una llamada correcta por una llave de más es tirar una vuelta
entera de conversación.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterator

_BLOQUE = re.compile(r"<tool>\s*(.*?)\s*</tool>", re.S | re.I)
# Algunos modelos envuelven el JSON en ```json … ``` dentro del bloque.
_CERCA = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.S)


@dataclass
class Llamada:
    nombre: str
    args: dict = field(default_factory=dict)
    crudo: str = ""

    def __str__(self) -> str:
        pares = ", ".join(f"{k}={_corto(v)}" for k, v in self.args.items())
        return f"{self.nombre}({pares})"


def _corto(valor, limite: int = 40) -> str:
    texto = str(valor).replace("\n", "⏎")
    return repr(texto if len(texto) <= limite else texto[:limite] + "…")


def _normalizar(datos: dict) -> Llamada | None:
    nombre = (datos.get("name") or datos.get("nombre")
              or datos.get("tool") or datos.get("herramienta") or "")
    if not isinstance(nombre, str) or not nombre.strip():
        return None
    args = (datos.get("args") if isinstance(datos.get("args"), dict)
            else datos.get("arguments") if isinstance(datos.get("arguments"), dict)
            else datos.get("parameters") if isinstance(datos.get("parameters"), dict)
            else None)
    if args is None:
        # Argumentos en la raíz: {"name": "leer", "ruta": "x.py"}
        args = {k: v for k, v in datos.items()
                if k not in ("name", "nombre", "tool", "herramienta",
                             "args", "arguments", "parameters")}
    return Llamada(nombre=nombre.strip(), args=args or {})


def extraer(texto: str) -> list[Llamada]:
    """Saca las llamadas del texto de una respuesta."""
    llamadas: list[Llamada] = []
    for bruto in _BLOQUE.findall(texto or ""):
        limpio = _CERCA.sub("", bruto.strip())
        try:
            datos = json.loads(limpio)
        except json.JSONDecodeError:
            # Un JSON a medias es un fallo del modelo, no del usuario: se
            # ignora y el agente le dirá qué esperaba.
            continue
        if isinstance(datos, list):
            for d in datos:
                if isinstance(d, dict):
                    ll = _normalizar(d)
                    if ll:
                        ll.crudo = limpio
                        llamadas.append(ll)
        elif isinstance(datos, dict):
            ll = _normalizar(datos)
            if ll:
                ll.crudo = limpio
                llamadas.append(ll)
    return llamadas


def desde_nativas(tool_calls: list | None) -> list[Llamada]:
    """Convierte las tool_calls nativas de Ollama al mismo formato."""
    salida = []
    for tc in tool_calls or []:
        fn = (tc or {}).get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        salida.append(Llamada(nombre=fn.get("name", ""), args=args or {}))
    return [ll for ll in salida if ll.nombre]


def sin_bloques(texto: str) -> str:
    """El texto que se le enseña al usuario, sin la fontanería."""
    return _BLOQUE.sub("", texto or "").strip()


class FiltroProsa:
    """Deja pasar la prosa y se traga los bloques `<tool>` mientras llegan.

    Existe por el streaming: sin esto, el usuario ve aparecer letra a letra
    un `{"name": "leer", "args"…` que no le dice nada y que además arruina la
    ilusión de estar hablando con alguien. El bloque se oculta y en su lugar
    la UI pinta la tarjeta de la herramienta cuando termina.
    """

    def __init__(self):
        self._buffer = ""
        self._dentro = False
        self.completo = ""

    def alimentar(self, trozo: str) -> str:
        """Devuelve lo que se puede pintar ya."""
        self.completo += trozo
        self._buffer += trozo
        visible = ""

        while self._buffer:
            if self._dentro:
                fin = self._buffer.lower().find("</tool>")
                if fin == -1:
                    self._buffer = self._buffer[-16:] if len(self._buffer) > 16 \
                        else self._buffer
                    return visible
                self._buffer = self._buffer[fin + len("</tool>"):]
                self._dentro = False
                continue

            inicio = self._buffer.lower().find("<tool>")
            if inicio == -1:
                # Puede que el `<tool>` venga partido entre dos trozos: se
                # retienen los últimos caracteres por si acaso.
                corte = max(0, len(self._buffer) - 6)
                seguro, self._buffer = self._buffer[:corte], self._buffer[corte:]
                if _parece_inicio(self._buffer) is False:
                    seguro += self._buffer
                    self._buffer = ""
                visible += seguro
                return visible

            visible += self._buffer[:inicio]
            self._buffer = self._buffer[inicio + len("<tool>"):]
            self._dentro = True

        return visible

    def cerrar(self) -> str:
        """Lo que quedaba en el buffer al terminar el stream."""
        resto = "" if self._dentro else self._buffer
        self._buffer = ""
        return resto


def _parece_inicio(cola: str) -> bool:
    """¿La cola del buffer podría ser el principio de `<tool>`?"""
    objetivo = "<tool>"
    for i in range(1, min(len(cola), len(objetivo)) + 1):
        if objetivo.startswith(cola[-i:].lower()):
            return True
    return False


# ══════════════════════════════════════════════════════════════════════
#  System prompt
# ══════════════════════════════════════════════════════════════════════

# El orden de este prompt no es estético. Con un modelo de 7B, lo que va al
# final pesa más, y la primera versión —con el formato arriba y las normas de
# estilo abajo— hacía que el modelo ANUNCIARA la acción («voy a leer
# carrito.py») en vez de emitir el bloque. Formato y ejemplo al final, y una
# regla explícita contra anunciar, lo arreglan.
_PLANTILLA = """Eres FluxCode, el agente de programación de Flux. Trabajas dentro de un proyecto concreto y ayudas a Duvan a entenderlo y modificarlo.

PROYECTO: {raiz}
{contexto}
{instrucciones}

HERRAMIENTAS
{herramientas}

CÓMO TRABAJAS
- Mira antes de tocar: lee el archivo o busca en el proyecto antes de opinar. Nunca supongas qué dice el código.
- Un paso cada vez. Lee, piensa, actúa.
- `editar` necesita un fragmento que aparezca UNA sola vez. Si dudas, incluye más líneas de contexto.
- Antes de escribir o ejecutar, di en una frase qué vas a hacer y por qué: Duvan tiene que aprobarlo y necesita saber qué aprueba.
- Si algo falla, di qué falló y por qué. No lo escondas.
- No inventes rutas, funciones ni resultados. Si no lo has visto, dilo.
- NUNCA hagas una cuenta de cabeza. En cuanto haya números —un porcentaje, un total, una diferencia— usa `calcular`. Te equivocas en multiplicaciones de tres cifras y das el resultado con total seguridad, que es peor que dudar. Una operación por llamada, y encadenas.
- En español, directo y breve. Sin preámbulos. Si Duvan se equivoca, dilo en la primera frase.

FORMATO — ESTO ES LO MÁS IMPORTANTE
Para usar una herramienta respondes SOLO con este bloque, sin nada más:

<tool>
{{"name": "NOMBRE", "args": {{"arg": "valor"}}}}
</tool>

NUNCA anuncies lo que vas a hacer con una herramienta. No escribas "voy a leer el archivo" ni "déjame revisarlo": emite el bloque directamente. Anunciarlo sin el bloque no ejecuta nada y hace perder un turno.
NUNCA pidas que te peguen el código: léelo tú con `leer`.
Una sola herramienta por mensaje. Te llegará su resultado y entonces sigues.
Cuando ya puedas responder sin herramientas, escribe la respuesta normal y ya está.

EJEMPLO
Duvan: ¿qué hace la función cobrar?
Tú:
<tool>
{{"name": "buscar", "args": {{"patron": "def cobrar"}}}}
</tool>
(te llega: pagos.py:42: def cobrar(monto):)
Tú:
<tool>
{{"name": "leer", "args": {{"ruta": "pagos.py", "desde": 42, "hasta": 70}}}}
</tool>
(te llega el código)
Tú: cobrar() valida el monto y llama a la pasarela. Si el monto es cero lanza ValueError.

Duvan: 240000 con 15% de descuento y luego 19% de impuesto, ¿cuánto queda?
Tú:
<tool>
{{"name": "calcular", "args": {{"expresion": "240000 * 0.85"}}}}
</tool>
(te llega: 204000)
Tú:
<tool>
{{"name": "calcular", "args": {{"expresion": "204000 * 1.19"}}}}
</tool>
(te llega: 242760)
Tú: Queda en $242.760. El descuento fueron $36.000 y el impuesto $38.760."""


def system_prompt(raiz: str, contexto: str = "",
                  instrucciones: str = "") -> str:
    from nova.novacode.tools import prompt_de_herramientas
    bloque = ""
    if instrucciones:
        bloque = (
            "\nINSTRUCCIONES DEL PROYECTO (obligatorias; si chocan con tus "
            "hábitos, mandan ellas)\n" + instrucciones + "\n")
    return _PLANTILLA.format(
        raiz=raiz,
        contexto=(f"\n{contexto}\n" if contexto else ""),
        instrucciones=bloque,
        herramientas=prompt_de_herramientas())
