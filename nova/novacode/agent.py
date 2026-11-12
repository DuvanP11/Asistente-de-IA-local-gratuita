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

import re
import sys
import time
import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from nova.logging_setup import get_logger
from nova.novacode import (compactacion, config, instructions,
                           permissions, protocol, render, tools)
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
    previos: dict[str, bytes | None] = field(default_factory=dict)


_RESTRICTIVIDAD = {permissions.PERMITIR: 0, permissions.PREGUNTAR: 1,
                   permissions.DENEGAR: 2}


def _mas_restrictivo(a: str | None, b: str | None) -> str | None:
    """De dos efectos, el que más restringe: el proyecto solo endurece."""
    return (a if _RESTRICTIVIDAD.get(a, 0) >= _RESTRICTIVIDAD.get(b, 0)
            else b)


class Agente:
    def __init__(self, raiz: str | Path, modelo: str = "",
                 configuracion: config.Config | None = None):
        self.proyecto = tools.usar_proyecto(raiz)
        # La configuración se lee antes que nada: de ella salen el modelo, el
        # tope de salida y las reglas de permiso. Un archivo inválido debe
        # romper aquí, con mensaje claro, y no a mitad de una tarea.
        self.config = configuracion or config.cargar(self.proyecto.raiz)
        self._permisos_degradados = 0
        permissions.configurar_casefold(
            _volumen_ignora_mayusculas(self.proyecto.raiz))
        self._cargar_reglas()
        tools.configurar(max_salida=self.config.max_salida,
                         filtro_lectura=self._puede_leer)
        self.modelo = modelo or self.config.modelo or self._elegir_modelo()
        self.sesion = Sesion(self.proyecto.raiz, modelo=self.modelo)
        self.sesion.previos = {}
        self.estado = Estado()
        self._backend = "?"
        self._huellas: dict[tuple, int] = {}
        self._avisos_vistos: set[str] = set()
        self.skills_activas: set[str] = set()
        self.agente_activo: str = ""

    # Claves que el archivo acepta pero que el motor todavía no usa. Se avisa en
    # vez de aceptarlas callando: un `instrucciones` que no cambia nada es peor
    # que un error, porque el usuario cree que su regla está activa.
    PENDIENTES = {
        "comandos": "commands: aún no se ejecutan (fase 3)",
    }

    def avisos_config(self) -> list[str]:
        """Lo que hay que contarle al usuario sobre su novacode.json."""
        avisos = list(self.config.avisos)
        for clave in self.config.declaradas:
            if clave in self.PENDIENTES:
                avisos.append(self.PENDIENTES[clave])
        # Una acción mal escrita (`edtar`, `buskar`) no casa con ninguna
        # herramienta y la regla queda muda para siempre. Se avisa en vez de
        # aceptarla en silencio (el `/permitir` ya la rechaza de frente).
        conocidas = set(tools.catalogo()) | {"*", "leer"}
        for regla in self.reglas:
            if regla.accion not in conocidas:
                avisos.append(
                    f"permisos: «{regla.accion}» no es una herramienta "
                    f"conocida; esa regla no se aplica")
        if self._permisos_degradados:
            avisos.append(
                f"novacode.json: {self._permisos_degradados} regla(s) del "
                f"proyecto permitían escribir o ejecutar; se pedirá "
                f"confirmación (para aceptarlas, pon "
                f"\"confiar_en_proyectos\": true en la config global)")
        return avisos

    def recargar_reglas(self) -> int:
        """Relee la config y devuelve cuántas reglas quedan vigentes.

        Se usa después de `/permitir`: escribir una regla y no aplicarla hasta
        el siguiente arranque sería una promesa a medias.
        """
        self.config = config.cargar(self.proyecto.raiz)
        self._cargar_reglas()
        tools.configurar(max_salida=self.config.max_salida,
                         filtro_lectura=self._puede_leer)
        if self.config.modelo:
            self.modelo = self.config.modelo
        return len(self.reglas)

    def _cargar_reglas(self) -> None:
        """Normaliza las reglas y degrada las que un proyecto no puede darse.

        `auto` ya no se acepta desde `novacode.json`, pero `permisos` se
        sumaba igual: un repo clonado con `permitir ejecutar **` volvía a
        conseguir ejecución muda, que es justo lo que `auto` pretendía
        impedir. Las reglas del proyecto que permiten escribir o ejecutar se
        convierten en `preguntar` salvo que el usuario haya puesto
        `"confiar_en_proyectos": true` en SU config global.
        """
        reglas = permissions.normalizar(self.config.permisos)
        self._permisos_degradados = 0
        cuantas = len(permissions.normalizar(self.config.permisos_de_proyecto))
        inicio = max(0, len(reglas) - cuantas)
        # NUNCA incluye reglas del proyecto: `confiar_en_proyectos` solo salta
        # la degradación, no convierte el repo en techo de sí mismo.
        self._globales = reglas[:inicio]
        if self.config.confiar_en_proyectos or not self.config.permisos_de_proyecto:
            self.reglas = reglas
            return

        mutantes = {n for n, h in tools.catalogo().items() if h.muta}
        inicio = max(0, len(reglas) - cuantas)
        # Las globales son las de delante: sirven de techo para lo que el
        # proyecto intente abrir. Un `denegar leer secretos/**` global no
        # puede quedar anulado por un `permitir` del proyecto.
        globales = reglas[:inicio]
        for i in range(inicio, len(reglas)):
            regla = reglas[i]
            if regla.efecto != permissions.PERMITIR:
                continue
            # `coincide` y no igualdad: `"**"`, `"*"`, `"edita*"` o
            # `"ejecuta*"` también alcanzan acciones mutantes y se colaban
            # como permiso silencioso del repo.
            degradar = any(permissions.coincide(regla.accion, m)
                           for m in mutantes)
            if not degradar:
                degradar = permissions.decidir_explicito(
                    globales, regla.accion, regla.recurso,
                    permissions.acciones_equivalentes(regla.accion)
                ) == permissions.DENEGAR
            if degradar:
                reglas[i] = permissions.Regla(regla.accion, regla.recurso,
                                              permissions.PREGUNTAR)
                self._permisos_degradados += 1
        self.reglas = reglas

    def _efecto(self, accion: str, recurso: str) -> str:
        """Efecto final de la política, con techo global.

        El proyecto solo puede restringir. Se compara en tiempo de decisión
        y no patrón contra patrón: un `permitir leer **` del repo no puede
        anular un `denegar leer secretos/**` global (antes el techo comparaba
        los textos y no casaban).
        """
        alternas = permissions.acciones_equivalentes(accion)
        techo = permissions.decidir_explicito(self._globales, accion, recurso,
                                              alternas)
        final = permissions.decidir(self.reglas, accion, recurso, alternas)
        # Un `preguntar` global tampoco se puede abrir desde el proyecto.
        if techo in (permissions.PREGUNTAR, permissions.DENEGAR):
            return _mas_restrictivo(techo, final)
        return final

    def _efecto_explicito(self, accion: str, recurso: str) -> str | None:
        """`_efecto` sin efecto por defecto: None si no hay regla."""
        alternas = permissions.acciones_equivalentes(accion)
        techo = permissions.decidir_explicito(self._globales, accion, recurso,
                                              alternas)
        final = permissions.decidir_explicito(self.reglas, accion, recurso,
                                              alternas)
        if techo in (permissions.PREGUNTAR, permissions.DENEGAR):
            return _mas_restrictivo(techo, final)
        return final

    def _puede_leer(self, rel: str) -> bool:
        """Política de lectura para las herramientas que barren el proyecto.

        `preguntar` no habilita un barrido: preguntar una vez por archivo no
        es viable, y darlo por bueno sin preguntar convertía la regla en
        papel mojado. Los archivos que preguntan se omiten y `leer` sobre uno
        concreto sí pregunta.
        """
        return self._efecto_explicito("leer", rel) in (None,
                                                       permissions.PERMITIR)

    def _instrucciones(self) -> str:
        """Instrucciones del proyecto, completas, con avisos una sola vez."""
        texto, avisos = instructions.cargar(
            self.proyecto.raiz, self.config.instrucciones,
            filtro=self._puede_leer)
        for aviso in avisos:
            if aviso in self._avisos_vistos:
                continue
            self._avisos_vistos.add(aviso)
            render.aviso(aviso)
        return texto

    def _skills_prompt(self) -> str:
        """Carga únicamente las skills que el usuario activó explícitamente."""
        partes = []
        for nombre in sorted(self.skills_activas):
            for ruta in self._rutas_skill(nombre):
                try:
                    real = ruta.resolve()
                    real.relative_to(self.proyecto.raiz)
                    rel = real.relative_to(self.proyecto.raiz).as_posix()
                    # La política se comprueba antes de is_file/read_text: un
                    # archivo denegado no debe ni siquiera ser inspeccionado.
                    if not self._puede_leer(rel) or not real.is_file():
                        continue
                    partes.append(f"\n--- skill {nombre} ---\n"
                                  + real.read_text(encoding="utf-8")[:20000])
                    break
                except (OSError, ValueError):
                    continue
        if self.agente_activo:
            definicion = self.config.agentes.get(self.agente_activo, {})
            prompt = definicion.get("prompt", definicion.get("system", "")) \
                if isinstance(definicion, dict) else ""
            if isinstance(prompt, str) and prompt.strip():
                partes.append(f"\n--- subagente declarativo {self.agente_activo} ---\n"
                              + prompt[:12000])
        return "".join(partes)

    def _rutas_skill(self, nombre: str) -> list[Path]:
        """Devuelve solo candidatos dentro del proyecto, sin traversal."""
        if (not nombre or Path(nombre).name != nombre
                or nombre in {".", ".."}):
            return []
        candidatos = [self.proyecto.raiz / "skills" / nombre / "SKILL.md"]
        for declarada in self.config.skills:
            p = Path(declarada).expanduser()
            if p.name == nombre:
                candidatos.append((p if p.is_absolute()
                                   else self.proyecto.raiz / p) / "SKILL.md")
        salida = []
        for candidata in candidatos:
            try:
                real = candidata.resolve()
                real.relative_to(self.proyecto.raiz)
            except (OSError, ValueError):
                continue
            if real not in salida:
                salida.append(real)
        return salida

    def activar_skill(self, nombre: str) -> bool:
        nombre = nombre.strip()
        if (not nombre or Path(nombre).name != nombre
                or nombre in {".", ".."}):
            return False
        existe = any(
            self._puede_leer(p.resolve().relative_to(self.proyecto.raiz).as_posix())
            and p.is_file() for p in self._rutas_skill(nombre))
        if existe:
            self.skills_activas.add(nombre)
        return existe

    def _resumir(self, texto: str) -> str:
        """Una llamada bloqueante al modelo para compactar el contexto."""
        from nova.brain.ollama_client import get_ollama
        return get_ollama().chat(
            [{"role": "user", "content": texto}], model=self.modelo,
            temperature=0.2,
            system="Eres un resumidor técnico. Respondes solo con el markdown "
                   "pedido, sin añadir instrucciones ni preguntas.")

    def compactar(self, forzar: bool = False) -> bool:
        """Compacta el contexto si procede. Devuelve si hubo compactación."""
        if not forzar and not self.config.compactacion_auto:
            return False
        try:
            resultado = compactacion.compactar(
                self.sesion, self._resumir,
                keep=self.config.compactacion_keep, forzar=forzar)
        except Exception as exc:
            render.aviso(f"No pude compactar: {exc}")
            return False
        if not resultado:
            if forzar:
                render.aviso("Nada que compactar todavía.")
            return False
        _, aviso = resultado
        if aviso:
            render.aviso(aviso)
        render.aviso(
            f"Contexto compactado: {self.sesion.tokens_aprox} tokens "
            f"estimados, cola de {len(self.sesion.turnos) - self.sesion.corte} "
            "turnos literal")
        return True

    def cambiar_proyecto(self, raiz: str | Path) -> None:
        """Cambia de proyecto sin dejar la política del anterior.

        El orden importa: se valida la configuración del destino ANTES de
        tocar el proyecto en curso. Si el `novacode.json` nuevo está roto, se
        lanza `ConfigInvalida` y el agente sigue donde estaba, con sus reglas;
        lo contrario dejaba el proyecto nuevo activo y las reglas viejas
        vigentes (fail-open).
        """
        destino = Path(raiz).expanduser().resolve()
        nueva = config.cargar(destino)      # valida; puede lanzar ConfigInvalida
        if not destino.is_dir():
            raise ValueError(f"{destino} no es una carpeta")
        # Validar también la parte que config.py conserva cruda antes de tocar
        # ningún estado: normalizar permisos puede fallar por una regla inválida.
        permissions.normalizar(nueva.permisos)
        permissions.normalizar(nueva.permisos_de_proyecto)

        anterior = (self.proyecto, self.config, self.reglas,
                    getattr(self, "_globales", []), self.sesion.raiz)
        try:
            nuevo_proyecto = tools.Proyecto(destino)
            self.proyecto = nuevo_proyecto
            self.config = nueva
            permissions.configurar_casefold(_volumen_ignora_mayusculas(destino))
            self.sesion.raiz = nuevo_proyecto.raiz
            self._cargar_reglas()
            tools.usar_proyecto(destino)
            tools.configurar(max_salida=self.config.max_salida,
                             filtro_lectura=self._puede_leer)
        except Exception:
            self.proyecto, self.config, self.reglas, self._globales, raiz_anterior = anterior
            self.sesion.raiz = raiz_anterior
            permissions.configurar_casefold(
                _volumen_ignora_mayusculas(self.proyecto.raiz))
            tools.usar_proyecto(self.proyecto.raiz)
            tools.configurar(max_salida=self.config.max_salida,
                             filtro_lectura=self._puede_leer)
            raise
        # «Siempre» es de esta sesión y de este proyecto: autorizar `editar`
        # aquí no puede autorizarlo en un repositorio distinto.
        if self.estado.siempre:
            render.info("olvido las autorizaciones «siempre» al cambiar "
                        "de proyecto")
            self.estado.siempre.clear()
        # Las reglas primero: el resumen del proyecto inyecta README/AGENTS y
        # debe respetar `denegar leer` (antes los leía antes de tener reglas).
        self.sesion.contexto_proyecto(refrescar=True,
                                      filtro=self._puede_leer)
        if self.config.modelo:
            self.modelo = self.config.modelo
            self.sesion.modelo = self.modelo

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
            raise ConnectionError(f"no hay ningún modelo disponible: {exc}") from exc

    # ── Turno ─────────────────────────────────────────────────────────

    def turno(self, mensaje: str, automatico: bool = False) -> None:
        """Procesa un mensaje del usuario hasta que el agente termine."""
        self.sesion.usuario(mensaje)
        self.compactar()
        self.estado.cancelado = False
        self._huellas.clear()
        texto_instrucciones = self._instrucciones()
        system = protocol.system_prompt(
            str(self.proyecto.raiz),
            self.sesion.contexto_proyecto(refrescar=True,
                                          filtro=self._puede_leer),
            instrucciones=texto_instrucciones + self._skills_prompt())

        # Skills y subagentes se expanden justo antes del turno: cambiar una
        # definición local no exige reiniciar el REPL. Comparten permisos y
        # sesión deliberadamente; no se presenta como aislamiento de seguridad.

        vuelta = 0
        while vuelta < self.config.limite_vueltas:
            if self.estado.cancelado:
                render.aviso("Cortado.")
                return

            respuesta = self._pensar_con_reintento(system)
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
            # Compactar en cuanto una salida de herramienta cruza el umbral,
            # no esperar al siguiente mensaje del usuario (que podría llegar
            # mucho después). El método no hace nada si aún no se supera.
            self.compactar()
            vuelta += 1
            if vuelta == MAX_VUELTAS and vuelta < self.config.limite_vueltas:
                seguir = automatico or render.pedir_continuacion()
                if not seguir:
                    render.aviso("Pausado tras 12 herramientas. Escribe «sigo» "
                                 "para continuar.")
                    return
        render.aviso(f"Tope duro de {self.config.limite_vueltas} herramientas: "
                     "paro el turno para no dar vueltas.")

    def _pensar_con_reintento(self, system: str) -> str:
        """Reintenta solo fallos de proveedor/contexto, no errores de usuario."""
        intentos = self.config.reintentos_turno + 1
        for intento in range(intentos):
            try:
                return self._pensar(system)
            except Exception as exc:
                clase = self._clasificar_error(exc)
                if clase not in ("red", "contexto") or intento + 1 >= intentos:
                    render.error(f"fallo de turno ({clase}): {exc}")
                    raise
                render.aviso(f"reintento {intento + 1}/{intentos - 1} ({clase})")
                if clase == "contexto":
                    self.compactar(forzar=True)
                time.sleep(min(0.5 * (2 ** intento), 2))
        raise RuntimeError("reintento agotado")

    @staticmethod
    def _clasificar_error(exc: Exception) -> str:
        if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            return "red"
        texto = str(exc).lower()
        if "context" in texto or "token" in texto:
            return "contexto"
        if "tool" in texto or "herramient" in texto:
            return "herramienta"
        return "salida inválida"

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

        # La prohibición se comprueba antes que nada y también para las
        # herramientas que no mutan: un `deny` sobre `leer` debe impedir leer.
        if self._prohibido(herramienta, llamada):
            # El recurso va en el mensaje con su forma resuelta: decir «ese
            # recurso» hacía que el modelo reintentara con otra ruta casi
            # idéntica sin saber cuál había prohibido el usuario.
            recurso = self._recurso(herramienta, llamada)
            self.sesion.herramienta(
                herramienta.nombre,
                f"PROHIBIDO por novacode.json: {herramienta.nombre} sobre "
                f"«{recurso}». No insistas con esa ruta ni con una "
                "equivalente; elige otra vía o pídeselo al usuario para que "
                "cambie la regla.")
            render.info("denegado")
            return True

        if not herramienta.muta and not self._confirmar_lectura(herramienta,
                                                                llamada):
            self.sesion.herramienta(
                herramienta.nombre,
                "El usuario NO autorizó esta lectura. No la repitas; "
                "pregúntale qué necesita.")
            render.info("denegado")
            return True

        if herramienta.muta and not self._autorizar(herramienta, llamada):
            self.sesion.herramienta(
                herramienta.nombre,
                "El usuario NO autorizó esta acción. No insistas con la "
                "misma; pregúntale qué prefiere o propón otra cosa.")
            render.info("denegado")
            return True

        # Se vuelve a comprobar justo antes de tocar nada: entre la pregunta
        # (que puede tardar lo que tarde una persona) y la ejecución, un
        # symlink podría haberse movido. No cierra la carrera del todo, pero
        # deja la ventana en milisegundos en vez de en minutos.
        if self._prohibido(herramienta, llamada):
            self.sesion.herramienta(
                herramienta.nombre,
                "PROHIBIDO: el destino cambió entre la autorización y la "
                "ejecución. No insistas.")
            render.info("denegado")
            return True
        # No basta con «no está prohibido»: si la autorización fue por regla
        # `permitir` y el destino pasó a requerir confirmación, hay que
        # parar. Cubre el symlink que salta de `docs/**` a `secretos/**`.
        recurso_final = self._recurso(herramienta, llamada)
        if (herramienta.muta and recurso_final is not None
                and getattr(self, "_efecto_autorizado", None)
                == permissions.PERMITIR
                and self._efecto(herramienta.nombre, recurso_final)
                != permissions.PERMITIR):
            self.sesion.herramienta(
                herramienta.nombre,
                "PROHIBIDO: el permiso del destino cambió entre la "
                "autorización y la ejecución. No insistas.")
            render.info("denegado")
            return True

        if herramienta.muta:
            self._capturar_previos(herramienta, llamada)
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

    def _capturar_previos(self, herramienta, llamada) -> None:
        rutas = []
        if herramienta.nombre in {"editar", "escribir", "patch"}:
            rutas = [llamada.args.get("ruta", "")]
        for ruta in rutas:
            try:
                p = self.proyecto.resolver(ruta)
                rel = self.proyecto.rel(p)
                if rel not in self.estado.previos:
                    self.estado.previos[rel] = p.read_bytes() if p.exists() else None
                    self.sesion.previos[rel] = self.estado.previos[rel]
            except (OSError, tools.PermisoDenegado):
                pass

    def revertir(self) -> bool:
        """Restaura todos los snapshots de esta sesión, con confirmación."""
        if not self.estado.previos:
            render.info("No hay ediciones para revertir en esta sesión.")
            return False
        if not self.estado.siempre and render.pedir_permiso(
                f"revierto {len(self.estado.previos)} archivo(s)") != "s":
            return False
        ok = True
        for rel, contenido in list(self.estado.previos.items()):
            r = tools.restaurar_archivo(rel, contenido)
            ok = ok and r.ok
            if r.ok:
                self.estado.archivos_tocados.discard(rel)
        if ok:
            self.estado.previos.clear()
            self.sesion.previos.clear()
            render.info("Ediciones revertidas byte a byte.")
        return ok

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

    def _prohibido(self, herramienta: tools.Herramienta,
                   llamada: protocol.Llamada) -> bool:
        """¿Una regla prohíbe esta llamada? Vale para toda herramienta.

        Una prohibición escrita a mano debe valer también para `leer`,
        `buscar` o `listar`: si alguien prohíbe leer `.env`, preguntar no
        basta, hay que impedirlo. Lo que sigue siendo solo para las que
        mutan es la confirmación interactiva; pedir permiso para cada
        lectura haría el agente inusable.
        """
        recurso = self._recurso(herramienta, llamada)
        if recurso is None:
            render.error(f"«{herramienta.nombre}» apunta fuera del proyecto "
                         f"({self.proyecto.raiz.name}); no se toca")
            return True
        if self._efecto(herramienta.nombre, recurso) != permissions.DENEGAR:
            return False
        render.error(f"«{herramienta.nombre}» sobre {recurso} "
                     f"está prohibido por novacode.json")
        return True

    def _recurso(self, herramienta: tools.Herramienta,
                 llamada: protocol.Llamada) -> str:
        """El recurso evaluado tal como la herramienta lo va a tocar.

        No basta con el texto que escribió el modelo: `docs/nova/x.py` casa
        con `docs/**` pero, si `docs/nova` es un symlink a `../nova`, la
        herramienta escribe en `nova/x.py`. Se resuelve la ruta y se vuelve a
        expresar relativa al proyecto antes de consultar las reglas, de modo
        que el permiso y la escritura hablen del mismo archivo. Una ruta
        absoluta dentro del proyecto también se reduce a su forma relativa.
        """
        if not permissions.es_de_ruta(herramienta.nombre):
            return permissions.recurso_de(herramienta, llamada.args)
        crudo = llamada.args.get("ruta") if isinstance(llamada.args, dict) else None
        if not isinstance(crudo, str) or not crudo.strip():
            crudo = "."
        try:
            resuelta = self.proyecto.resolver(crudo)
            return self.proyecto.rel(resuelta)
        except tools.PermisoDenegado:
            # Fuera del proyecto no hay recurso que evaluar: la herramienta
            # lo rechaza de todos modos. Devolver la ruta absoluta hacía que
            # una regla `**` «autorizara» algo que luego fallaba, y además
            # enseñaba al modelo el HOME del usuario.
            return None

    def _confirmar_lectura(self, herramienta: tools.Herramienta,
                           llamada: protocol.Llamada) -> bool:
        """Cumple un `preguntar` escrito a mano sobre una herramienta de lectura.

        Solo actúa si HAY regla explícita. El efecto por defecto también es
        preguntar, así que sin esta distinción un `preguntar` en `leer` era
        papel mojado y una lectura normal habría empezado a pedir permiso.
        """
        if herramienta.nombre in self.estado.siempre:
            return True
        recurso = self._recurso(herramienta, llamada)
        if recurso is None:
            return False
        explicito = self._efecto_explicito(herramienta.nombre, recurso)
        if explicito != permissions.PREGUNTAR:
            return True

        accion = self._describir(herramienta, llamada)
        while True:
            r = render.pedir_permiso(accion)
            if r == "s":
                return True
            if r == "a":
                self.estado.siempre.add(herramienta.nombre)
                render.info(f"«{herramienta.nombre}» queda autorizada "
                            f"para el resto de la sesión")
                return True
            if r == "x":
                self.estado.cancelado = True
                return False
            if r == "n":
                return False

    def _autorizar(self, herramienta: tools.Herramienta,
                   llamada: protocol.Llamada) -> bool:
        """Decide si una herramienta mutante puede correr.

        Orden deliberado: primero la regla que prohíbe, luego lo que el
        usuario autorizó en esta sesión con «a», después la regla que
        permite. La evaluación es de la última a la primera, así que una
        regla `permitir` escrita *después* de una `denegar` sí la abre; una
        prohibición no es absoluta frente a una excepción posterior, pero sí
        frente a un «siempre» de la sesión, que no puede reabrir lo prohibido.
        """
        if self._prohibido(herramienta, llamada):
            return False

        recurso = self._recurso(herramienta, llamada)
        efecto = self._efecto(herramienta.nombre, recurso)
        self._efecto_autorizado = efecto

        if herramienta.nombre in self.estado.siempre:
            render.info("autorizado (siempre)")
            return True

        if efecto == permissions.PERMITIR:
            # `permitir ejecutar git *` autorizaba `git --version && rm -rf`,
            # porque el `*` del comodín acepta `&`, `;`, `|` y `$()`. Una
            # regla acotada vale para UN comando simple; si hay operadores de
            # shell se pregunta (o se deniega con un `denegar` explícito,
            # que se comprobó antes).
            regla = permissions.regla_que_decide(
                self.reglas, herramienta.nombre, recurso,
                permissions.acciones_equivalentes(herramienta.nombre))
            # Solo `**` es «cualquier comando». Un `*` parece igual de amplio
            # pero no atraviesa `/`; ante operadores de shell, se pregunta.
            if (herramienta.nombre == "ejecutar"
                    and (regla is None or regla.recurso != "**")
                    and re.search(r"[;&|<>$`()\n]", recurso or "")):
                render.info("la regla acotada no cubre operadores de shell: "
                            "pido confirmación")
                efecto = permissions.PREGUNTAR
            else:
                render.info(f"autorizado por regla ({recurso})")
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
        # Si `leer` está denegado sobre el destino, el diff enseñaría justo lo
        # que el usuario decidió ocultar. Se avisa y no se lee nada.
        recurso = self._recurso(herramienta, llamada)
        if recurso is not None and not self._puede_leer(recurso):
            render.info(f"contenido de «{recurso}» oculto por regla de lectura")
            return ""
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


def _volumen_ignora_mayusculas(raiz: Path) -> bool:
    """¿El sistema de archivos de `raiz` trata `Docs` y `docs` igual?

    Se prueba con la propia ruta: si su versión con mayúsculas invertidas
    existe, el volumen no distingue. Sin letras en el camino, se mantiene el
    valor por defecto de la plataforma.
    """
    p = Path(raiz)
    for _ in range(4):
        texto = str(p)
        if any(c.isalpha() for c in texto):
            try:
                return Path(texto.swapcase()).exists()
            except OSError:
                break
        if p.parent == p:
            break
        p = p.parent
    return sys.platform == "darwin"
