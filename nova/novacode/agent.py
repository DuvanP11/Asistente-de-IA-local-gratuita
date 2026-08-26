"""El bucle: pensar → usar una herramienta → mirar el resultado → seguir.

Tres cosas que no son obvias y que deciden si esto es usable o un juguete:

**El modelo de código, no el general.** `qwen2.5-coder:7b` programa mejor que
`qwen3:14b` y ocupa la mitad de RAM, que en un Mac de 16 GB con Nova abierta
es la diferencia entre funcionar y tragarse la memoria. Si no está
descargado se cae al general en vez de abortar.

**Tope de vueltas por turno.** Un modelo pequeño se atasca: lee el mismo
archivo tres veces, o busca en bucle. Sin tope, el agente se queda dando
vueltas gastando contexto. Con tope, para y lo dice — que es información
útil, no un fallo escondido.

**El permiso se pide sobre el efecto, no sobre la intención.** Antes de
`editar` se calcula el resultado y se enseña el diff de verdad; no un "voy a
editar auth.py". Aprobar a ciegas no es aprobar.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from nova.logging_setup import get_logger
from nova.novacode import protocol, render, tools
from nova.novacode.session import Sesion

_log = get_logger("interpreter")

MAX_VUELTAS = 12          # herramientas por turno antes de parar y preguntar


def _mismo_principio(a: str, b: str, n: int = 3) -> bool:
    a, b = a.lower(), b.lower()
    return a.startswith(b[:n]) or b.startswith(a[:n])


@dataclass
class Estado:
    """Lo que el agente recuerda entre turnos."""
    siempre: set[str] = field(default_factory=set)   # herramientas con «a»
    cancelado: bool = False
    vueltas_totales: int = 0
    archivos_tocados: set[str] = field(default_factory=set)


class Agente:
    def __init__(self, raiz: str | Path, modelo: str = ""):
        self.proyecto = tools.usar_proyecto(raiz)
        self.modelo = modelo or self._elegir_modelo()
        self.sesion = Sesion(self.proyecto.raiz, modelo=self.modelo)
        self.estado = Estado()
        self._backend = "?"
        self._huellas: dict[tuple, int] = {}

    # ── Modelo ────────────────────────────────────────────────────────

    def _elegir_modelo(self) -> str:
        """El de código si está; si no, el general; si no, Gemini."""
        try:
            from nova.settings import get_settings
            s = get_settings()
        except Exception:
            return ""
        candidato = (getattr(s, "ollama_code_model", "") or "").strip()
        general = (getattr(s, "ollama_model", "") or "").strip()
        try:
            from nova.brain.ollama_client import get_ollama
            disponibles = str(get_ollama().list_models())
        except Exception:
            return candidato or general
        if candidato and candidato.split(":")[0] in disponibles:
            return candidato
        return general

    def _stream(self, mensajes: list[dict], system: str) -> Iterator[str]:
        """Respuesta en streaming, con Gemini de red de seguridad."""
        try:
            from nova.brain.ollama_client import get_ollama
            self._backend = "ollama"
            yield from get_ollama().chat_stream(
                mensajes, model=self.modelo, system=system, temperature=0.2)
            return
        except Exception as exc:
            _log.warning("Ollama falló en NovaCode (%r); paso a Gemini", exc)

        try:
            from nova.brain.router import get_router
            self._backend = "gemini"
            ultimo = mensajes[-1]["content"] if mensajes else ""
            yield from get_router().think_stream(
                ultimo, system=system, temperature=0.2,
                context=mensajes[:-1], prefer="gemini")
        except Exception as exc:
            self._backend = "sin modelo"
            yield f"\n[no hay ningún modelo disponible: {exc}]"

    # ── Turno ─────────────────────────────────────────────────────────

    def turno(self, mensaje: str) -> None:
        """Procesa un mensaje del usuario hasta que el agente termine."""
        self.sesion.usuario(mensaje)
        self.estado.cancelado = False
        self._huellas.clear()
        system = protocol.system_prompt(
            str(self.proyecto.raiz), self.sesion.contexto_proyecto())

        for vuelta in range(MAX_VUELTAS):
            if self.estado.cancelado:
                render.aviso("Cortado.")
                return

            respuesta = self._pensar(system)
            if self.estado.cancelado:
                render.aviso("Cortado.")
                return

            llamadas = protocol.extraer(respuesta)
            self.sesion.asistente(respuesta)

            if not llamadas:
                return                      # el agente ha terminado

            # Una por vuelta: el protocolo lo pide y así el modelo ve el
            # resultado de cada paso antes de decidir el siguiente.
            llamada = llamadas[0]

            # Un modelo pequeño repite la misma llamada cuando el resultado
            # no le sirve, y sin freno se queda ahí gastando contexto hasta
            # el tope de vueltas. Repetirla no va a dar otra cosa: se le
            # dice y se le obliga a cambiar de estrategia.
            huella = (llamada.nombre, repr(sorted((llamada.args or {}).items())))
            repeticiones = self._huellas.get(huella, 0)
            self._huellas[huella] = repeticiones + 1
            if repeticiones >= 2:
                # Se cuenta, no se compara con la anterior: el modelo
                # alterna «lo pido / me disculpo / lo vuelvo a pedir», y una
                # comparación con la llamada inmediatamente anterior nunca
                # ve dos iguales seguidas. El contador sí.
                render.llamada_herramienta(str(llamada))
                render.aviso(f"pedida {repeticiones + 1} veces; paro el turno")
                self.sesion.asistente(
                    "[el agente se quedó repitiendo la misma llamada]")
                return
            if repeticiones == 1:
                render.llamada_herramienta(str(llamada))
                render.aviso("repetida; te devuelvo el mismo resultado")
                self.sesion.herramienta(
                    llamada.nombre,
                    "Ya pediste exactamente esto y salió lo mismo. No lo "
                    "repitas: prueba otra herramienta, otros argumentos, o "
                    "dile a Duvan qué necesitas.")
                continue

            if not self._ejecutar(llamada):
                return
            if self.estado.cancelado:
                return
            self.estado.vueltas_totales += 1

        render.aviso(
            f"Llevo {MAX_VUELTAS} herramientas en este turno y no he "
            f"terminado. Paro aquí para no dar vueltas. Dime cómo seguir.")

    def _pensar(self, system: str) -> str:
        """Pide al modelo y pinta la prosa, ocultando los bloques de tool."""
        filtro = protocol.FiltroProsa()
        stream = render.StreamProsa()
        try:
            for trozo in self._stream(self.sesion.contexto(), system):
                stream.escribir(filtro.alimentar(trozo))
        except KeyboardInterrupt:
            self.estado.cancelado = True
            stream.escribir(filtro.cerrar())
            stream.cerrar()
            return filtro.completo
        stream.escribir(filtro.cerrar())
        stream.cerrar()
        return filtro.completo

    # ── Herramientas ──────────────────────────────────────────────────

    def _ejecutar(self, llamada: protocol.Llamada) -> bool:
        """Ejecuta una llamada. False si hay que cortar el turno."""
        herramienta = tools.get(llamada.nombre)
        if herramienta is None:
            herramienta, llamada = self._rescatar(llamada)
        if herramienta is None:
            render.llamada_herramienta(str(llamada))
            render.error(f"no existe la herramienta «{llamada.nombre}»")
            # El mensaje lleva las firmas completas, no solo los nombres: un
            # modelo pequeño que se inventa un nombre suele estar también
            # confundido con los argumentos, y darle la lista pelada le deja
            # el mismo problema.
            firmas = "\n".join(f"  {h.firma}" for h in tools.catalogo().values())
            self.sesion.herramienta(
                llamada.nombre,
                f"ERROR: «{llamada.nombre}» no existe. Reintenta con una de "
                f"estas, respetando la firma:\n{firmas}")
            return True

        render.llamada_herramienta(str(llamada))

        if herramienta.muta and not self._autorizar(herramienta, llamada):
            self.sesion.herramienta(
                herramienta.nombre,
                "El usuario NO autorizó esta acción. No insistas con la "
                "misma; pregúntale qué prefiere o propón otra cosa.")
            render.info("denegado")
            return True

        try:
            resultado = herramienta.fn(**llamada.args)
        except TypeError as exc:
            # Argumentos mal: es recuperable, se le dice la firma correcta.
            render.error(f"argumentos inválidos: {exc}")
            self.sesion.herramienta(
                herramienta.nombre,
                f"ERROR de argumentos: {exc}. La firma es {herramienta.firma}")
            return True
        except Exception as exc:
            render.error(f"{exc.__class__.__name__}: {exc}")
            self.sesion.herramienta(herramienta.nombre, f"ERROR: {exc}")
            return True

        render.resultado_herramienta(
            resultado.ok, resultado.detalle or ("hecho" if resultado.ok else ""),
            resultado.salida,
            mostrar_salida=not resultado.ok or herramienta.nombre == "ejecutar")

        if resultado.diff and herramienta.muta:
            render.diff(resultado.diff)
        if resultado.archivos:
            self.estado.archivos_tocados.update(resultado.archivos)

        # Si algo cambió, las llamadas anteriores dejan de ser repeticiones:
        # volver a correr los tests DESPUÉS de arreglar el código es
        # exactamente lo que hay que hacer, y bloquearlo por "repetida"
        # dejaba al agente sin poder comprobar su propio arreglo.
        if herramienta.muta and resultado.ok:
            self._huellas.clear()

        self.sesion.herramienta(herramienta.nombre, resultado.para_el_modelo())
        return True

    def _rescatar(self, llamada: protocol.Llamada):
        """Intenta salvar una llamada mal formada antes de rechazarla.

        Dos fallos reales de `qwen2.5-coder:7b`, los dos recuperables:

        * Un nombre casi correcto (`ejecutar_comando` por `ejecutar`).
        * Nombre y argumento invertidos: `{"name": "test_carrito.py",
          "args": {"accion": "ejecutar"}}`. El nombre de la herramienta
          estaba dentro de los argumentos.

        Rescatar en vez de rechazar ahorra una vuelta entera de contexto, que
        en 8192 tokens no es un detalle. Si la corrección no es evidente no
        se adivina: se rechaza y se le enseñan las firmas.
        """
        import difflib

        nombres = list(tools.catalogo())

        # `leer_archivo` por `leer`: el modelo alarga el nombre con un
        # sufijo. La distancia de edición no lo pilla (0,55) y el prefijo sí.
        raiz_nombre = llamada.nombre.split("_")[0].lower()
        if raiz_nombre in nombres and raiz_nombre != llamada.nombre:
            render.info(f"interpreto «{llamada.nombre}» como {raiz_nombre}")
            return tools.get(raiz_nombre), protocol.Llamada(raiz_nombre,
                                                            llamada.args)

        # 0.6 y no más alto: por debajo empieza a confundir cosas que no se
        # parecen. Con 0.6 entra `ejecutar_comando` y se quedan fuera `rm`,
        # `borrar` y `desplegar`, que es exactamente lo que se busca.
        cercanos = difflib.get_close_matches(llamada.nombre, nombres, n=1,
                                             cutoff=0.6)
        # Compartir letras no basta: «instalar» y «listar» se parecen lo
        # suficiente para el ratio y no tienen nada que ver. Convertir un
        # intento de instalar en un listado en silencio es peor que
        # rechazarlo. Se exige además que empiecen igual.
        if cercanos and _mismo_principio(llamada.nombre, cercanos[0]):
            real = tools.get(cercanos[0])
            render.info(f"interpreto «{llamada.nombre}» como {cercanos[0]}")
            return real, protocol.Llamada(cercanos[0], llamada.args)

        for clave, valor in (llamada.args or {}).items():
            if isinstance(valor, str) and valor in nombres:
                argumentos = {k: v for k, v in llamada.args.items() if k != clave}
                # El nombre inventado suele ser el argumento que faltaba.
                real = tools.get(valor)
                if real and real.args and not argumentos:
                    argumentos = {real.args[0]: llamada.nombre}
                render.info(f"interpreto la llamada como {valor}")
                return real, protocol.Llamada(valor, argumentos)

        return None, llamada

    def _autorizar(self, herramienta: tools.Herramienta,
                   llamada: protocol.Llamada) -> bool:
        """Enseña el efecto real y pregunta. `a` recuerda para la sesión."""
        if herramienta.nombre in self.estado.siempre:
            render.info("autorizado (siempre)")
            return True

        previo = self._previsualizar(herramienta, llamada)
        if previo:
            render.diff(previo)

        accion = self._describir(herramienta, llamada)
        while True:
            r = render.pedir_permiso(accion, hay_diff=bool(previo))
            if r == "s":
                return True
            if r == "n":
                return False
            if r == "a":
                self.estado.siempre.add(herramienta.nombre)
                render.info(f"«{herramienta.nombre}» queda autorizada "
                            f"para el resto de la sesión")
                return True
            if r == "x":
                # Nadie puede contestar: seguir preguntando es un bucle.
                self.estado.cancelado = True
                render.aviso("sin nadie que autorice; corto el turno")
                return False
            if r == "d" and previo:
                render.diff(previo, compacto=False, maximo=400)

    def _previsualizar(self, herramienta: tools.Herramienta,
                       llamada: protocol.Llamada) -> str:
        """El diff de lo que va a pasar, calculado sin escribir nada."""
        try:
            if herramienta.nombre == "editar":
                preparado = tools._preparar_editar(**llamada.args)
                if isinstance(preparado, tools.Resultado):
                    render.error(preparado.salida)
                    return ""
                _, antes, despues, rel = preparado
                return tools._diff_texto(rel, antes, despues)

            if herramienta.nombre == "escribir":
                p = self.proyecto.resolver(llamada.args.get("ruta", ""))
                antes = (p.read_text(encoding="utf-8", errors="replace")
                         if p.exists() else "")
                return tools._diff_texto(self.proyecto.rel(p), antes,
                                         llamada.args.get("contenido", ""))
        except Exception as exc:
            _log.debug("previsualización fallida: %r", exc)
        return ""

    def _describir(self, herramienta: tools.Herramienta,
                   llamada: protocol.Llamada) -> str:
        if herramienta.nombre == "ejecutar":
            return f"ejecuto «{llamada.args.get('comando', '')[:60]}»"
        ruta = llamada.args.get("ruta", "")
        if herramienta.nombre == "editar":
            return f"aplico el cambio en {ruta}"
        if herramienta.nombre == "escribir":
            return f"escribo {ruta}"
        return f"ejecuto {herramienta.nombre}"
