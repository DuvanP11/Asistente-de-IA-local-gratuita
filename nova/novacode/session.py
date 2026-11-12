"""La conversación: qué recuerda NovaCode y qué tira cuando no cabe.

El problema real de un agente de código sobre un modelo local no es el
razonamiento, es el **contexto**. `num_ctx` está en 8192 por defecto, y una
sola llamada a `leer()` sobre un archivo mediano se come la mitad. Sin poda,
a la tercera herramienta el modelo ya no ve la pregunta original.

La poda no es un `deque` de N mensajes. El orden de lo que sobra importa:

1. **Los resultados de herramientas viejos** son lo primero que se va. Son
   enormes y ya cumplieron: el modelo leyó el archivo y sacó su conclusión;
   volver a arrastrar 400 líneas de código no le aporta nada.
2. **Los turnos viejos** después. Se conservan siempre los últimos, que son
   los que dan continuidad a "y ahora cámbialo".
3. **El mensaje del usuario que abrió la tarea** no se tira nunca mientras la
   tarea siga viva. Es lo único que dice para qué se está haciendo todo esto.

Lo que se poda se sustituye por una marca (`[… recorté N resultados …]`) en
vez de desaparecer en silencio: si el modelo empieza a repetir una lectura,
al menos se ve por qué.
"""

from __future__ import annotations

import json
import base64
import binascii
import os
import re
import time
import uuid
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("interpreter")

# Aproximación cruda pero suficiente: ~3,6 caracteres por token en español y
# código mezclados. Contar tokens de verdad exigiría el tokenizador del
# modelo, que cambia con el modelo; el margen de seguridad sale más barato.
CHARS_POR_TOKEN = 3.6
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOTS = 256
MAX_TURNOS = 10_000
MAX_CONTENIDO_TURNO = 2 * 1024 * 1024
MAX_RESUMEN = 2 * 1024 * 1024


@dataclass
class Turno:
    rol: str                     # user | assistant | tool
    contenido: str
    ts: float = field(default_factory=time.time)
    herramienta: str = ""        # si rol == tool
    podable: bool = True

    @property
    def coste(self) -> int:
        return int(len(self.contenido) / CHARS_POR_TOKEN) + 4

    def para_el_modelo(self) -> dict:
        # Los resultados de herramienta van como 'user': ni Ollama ni Gemini
        # comparten un rol 'tool' con la misma semántica, y meterlo como
        # assistant haría que el modelo creyera que lo escribió él.
        if self.rol == "tool":
            return {"role": "user",
                    "content": f"[resultado de {self.herramienta}]\n{self.contenido}"}
        return {"role": self.rol, "content": self.contenido}


class Sesion:
    """Una conversación de NovaCode sobre un proyecto."""

    def __init__(self, raiz: str | Path, modelo: str = "",
                 max_tokens_contexto: int = 0):
        self.id = uuid.uuid4().hex[:12]
        self.raiz = Path(raiz).resolve()
        self.modelo = modelo
        self.turnos: list[Turno] = []
        self.creada = time.time()
        self.podados = 0
        # Compactación: el resumen sustituye a los turnos anteriores a
        # `corte` en el contexto, pero los originales siguen en `turnos`.
        self.resumen = ""
        self.corte = 0
        self.compactada = 0.0
        self._contexto_proyecto = ""

        if not max_tokens_contexto:
            try:
                from nova.settings import get_settings
                max_tokens_contexto = int(get_settings().ollama_num_ctx)
            except Exception:
                max_tokens_contexto = 8192
        # Se reserva un tercio para la respuesta y el system prompt. Apurar
        # el contexto hace que el modelo corte a mitad de frase, que parece
        # un fallo del agente y es falta de sitio.
        self.presupuesto = int(max_tokens_contexto * 0.62)

    # ── Añadir ────────────────────────────────────────────────────────

    def usuario(self, texto: str) -> None:
        # El mensaje que abre la tarea no se poda: es el único que dice para
        # qué se está haciendo todo lo demás.
        self.turnos.append(Turno("user", texto, podable=False))
        self._marcar_podables()

    def asistente(self, texto: str) -> None:
        if texto.strip():
            self.turnos.append(Turno("assistant", texto))

    def herramienta(self, nombre: str, salida: str) -> None:
        self.turnos.append(Turno("tool", salida, herramienta=nombre))

    def _marcar_podables(self) -> None:
        """Protege el primer mensaje del usuario y el último.

        El primero dice para qué se está haciendo todo esto; el último es la
        instrucción que se está ejecutando ahora. Perder cualquiera de los
        dos deja al modelo trabajando sin saber hacia dónde — y es fácil que
        pase, porque son los mensajes más cortos y la poda va por tamaño.
        """
        del_usuario = [t for t in self.turnos
                       if t.rol == "user" and not t.herramienta]
        for t in del_usuario:
            t.podable = True
        if del_usuario:
            del_usuario[0].podable = False
            del_usuario[-1].podable = False

    # ── Contexto para el modelo ───────────────────────────────────────

    def contexto(self) -> list[dict]:
        """Los mensajes que van al modelo, ya podados y compactados."""
        if self.resumen and 0 < self.corte <= len(self.turnos):
            # El primer mensaje se conserva literal: el resumen puede
            # perderlo, y es el único que dice para qué se trabaja.
            vivos = ([self.turnos[0]] if self.turnos else []) + [
                Turno("system", "[resumen de la conversación anterior]\n"
                       + self.resumen, podable=False),
            ] + list(self.turnos[self.corte:])
        else:
            vivos = list(self.turnos)
        podados_ahora = 0

        def coste_total(lista) -> int:
            return sum(t.coste for t in lista)

        # 1. Resultados de herramienta viejos, del más antiguo al más nuevo,
        #    conservando siempre los dos últimos.
        if coste_total(vivos) > self.presupuesto:
            indices_tool = [i for i, t in enumerate(vivos) if t.rol == "tool"]
            for i in indices_tool[:-2]:
                if coste_total(vivos) <= self.presupuesto:
                    break
                vivos[i] = Turno("tool",
                                 f"[recortado: {vivos[i].coste} tokens de "
                                 f"{vivos[i].herramienta}]",
                                 herramienta=vivos[i].herramienta)
                podados_ahora += 1

        # 2. Recortar por dentro lo más gordo que quede. Va ANTES de
        #    tirar turnos porque perder detalle es más barato que perder
        #    estructura: media salida de `leer` sigue sirviendo, y un
        #    «lo veo, es un import circular» borrado no vuelve. Se conserva
        #    cabeza y cola —el principio dice qué es y el final suele traer
        #    el error, que es lo que se buscaba.
        while coste_total(vivos) > self.presupuesto:
            candidatos = [(t.coste, i) for i, t in enumerate(vivos)
                          if t.rol != "user" or t.herramienta or t.podable]
            if not candidatos:
                break
            coste, i = max(candidatos)
            if coste < 200:
                break                      # ya no queda nada gordo que cortar
            t = vivos[i]
            objetivo = int(len(t.contenido) * 0.45)
            cabeza = t.contenido[: objetivo // 2]
            cola = t.contenido[-(objetivo // 2):]
            vivos[i] = Turno(
                t.rol,
                f"{cabeza}\n… [recorté {len(t.contenido) - objetivo} "
                f"caracteres del medio] …\n{cola}",
                herramienta=t.herramienta)
            podados_ahora += 1

        # 3. Último recurso: tirar turnos enteros, el más gordo primero.
        #    Solo se llega aquí si ni recortando cabe, que es cuando la
        #    conversación ya es demasiado larga para este contexto.
        while coste_total(vivos) > self.presupuesto and len(vivos) > 6:
            candidatos = [(t.coste, i) for i, t in enumerate(vivos[:-6])
                          if t.podable]
            if not candidatos:
                break
            _, i = max(candidatos)
            vivos.pop(i)
            podados_ahora += 1

        self.podados += podados_ahora
        return [t.para_el_modelo() for t in vivos]

    @property
    def tokens_aprox(self) -> int:
        return sum(t.coste for t in self.turnos)

    # ── Contexto del proyecto ─────────────────────────────────────────

    def contexto_proyecto(self, refrescar: bool = False,
                          filtro=None) -> str:
        """Cuatro datos del repo para que el modelo no empiece a ciegas.

        `filtro` recibe la ruta relativa y devuelve si puede leerse. Se aplica
        al listado de la raíz y a README/AGENTS: sin él, un `denegar leer`
        sobre esos archivos se saltaba por la puerta del system prompt.
        """
        if self._contexto_proyecto and not refrescar:
            return self._contexto_proyecto

        partes = []
        try:
            import subprocess
            # Igual que en `tools._git`: la config del repo no se ejecuta.
            entorno = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1"}
            r = subprocess.run(["git", "-c", "core.fsmonitor=false",
                                "rev-parse", "--abbrev-ref", "HEAD"],
                               cwd=str(self.raiz), capture_output=True,
                               text=True, timeout=5, env=entorno)
            if r.returncode == 0:
                partes.append(f"Rama de git: {r.stdout.strip()}")
                s = subprocess.run(["git", "-c", "core.fsmonitor=false",
                                    "status", "--short"],
                                   cwd=str(self.raiz), capture_output=True,
                                   text=True, timeout=5, env=entorno)
                sucio = [l for l in (s.stdout or "").splitlines() if l.strip()]
                if sucio:
                    partes.append(f"Archivos modificados sin commitear: {len(sucio)}")
        except Exception:
            pass

        # Los archivos de la raíz orientan más que un árbol entero: dicen si
        # esto es Python, Node o un repo de notas.
        try:
            raiz_items = sorted(
                p.name + ("/" if p.is_dir() else "")
                for p in self.raiz.iterdir()
                if not p.name.startswith(".") and p.name not in
                ("node_modules", "__pycache__", "venv")
                and (filtro is None or filtro(p.name)))[:25]
            partes.append("En la raíz: " + ", ".join(raiz_items))
        except OSError:
            pass

        for nombre in ("README.md", "readme.md", "CLAUDE.md", "AGENTS.md"):
            p = self.raiz / nombre
            if filtro is not None and not filtro(nombre):
                continue
            if p.exists():
                try:
                    # Un README que es enlace a una ruta denegada (o fuera del
                    # proyecto) inyectaba el contenido saltándose la regla.
                    real = p.resolve()
                    raiz = self.raiz.resolve()
                    if raiz != real and raiz not in real.parents:
                        continue
                    if filtro is not None and real != raiz and not filtro(
                            real.relative_to(raiz).as_posix()):
                        continue
                    cabeza = p.read_text(encoding="utf-8",
                                         errors="replace")[:700].strip()
                    partes.append(f"\n--- {nombre} (principio) ---\n{cabeza}")
                except OSError:
                    pass
                break

        self._contexto_proyecto = "\n".join(partes)
        return self._contexto_proyecto

    # ── Persistencia ──────────────────────────────────────────────────

    def guardar(self) -> Path:
        """Deja la conversación en disco para poder retomarla."""
        if not _ID_VALIDO(self.id):
            # Un id cargado de un JSON ajeno no debe decidir la ruta de
            # escritura (`../../escape.json`).
            _log.warning("id de sesión inválido, no guardo: %r", self.id)
            return _carpeta_sesiones() / "invalida.json"
        carpeta = _carpeta_sesiones()
        ruta = carpeta / f"{self.id}.json"
        datos = {
            "id": self.id, "raiz": str(self.raiz), "modelo": self.modelo,
            "creada": self.creada, "actualizada": time.time(),
            "turnos": [{"rol": t.rol, "contenido": t.contenido, "ts": t.ts,
                        "herramienta": t.herramienta} for t in self.turnos],
            "resumen": self.resumen, "corte": self.corte,
            "compactada": self.compactada,
            "previos": {ruta: (None if contenido is None else
                                base64.b64encode(contenido).decode("ascii"))
                        for ruta, contenido in getattr(self, "previos", {}).items()},
        }
        try:
            ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError as exc:
            _log.debug("no pude guardar la sesión: %r", exc)
        return ruta

    @classmethod
    def cargar(cls, id_sesion: str) -> "Sesion | None":
        # `/resume ../../loquesea` leía cualquier JSON del disco: el id venía
        # del teclado y se pegaba a la carpeta de sesiones sin comprobar.
        if not _ID_VALIDO(id_sesion):
            return None
        ruta = _carpeta_sesiones() / f"{id_sesion}.json"
        if not ruta.is_file() or ruta.is_symlink():
            return None
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(datos, dict):
            return None
        # El JSON también se valida: un archivo plantado en data/novacode/
        # con `"raiz": "/"` convertía `/resume` en acceso a todo el disco, y
        # un `id` con `../` escribía fuera de la carpeta de sesiones.
        if not _ID_VALIDO(datos.get("id")):
            return None
        raiz_raw = datos.get("raiz")
        if not isinstance(raiz_raw, str) or not raiz_raw.strip():
            return None
        raiz = Path(raiz_raw).expanduser()
        if not raiz.is_dir():
            return None
        raiz = raiz.resolve()
        if raiz in (Path(raiz.anchor), Path.home().resolve()):
            return None
        modelo = datos.get("modelo", "")
        if not isinstance(modelo, str) or len(modelo) > 256:
            return None
        s = cls(raiz, modelo=modelo)
        s.id = datos["id"]
        creada = datos.get("creada", s.creada)
        if not isinstance(creada, (int, float)) or isinstance(creada, bool) \
                or not math.isfinite(creada):
            return None
        turnos = datos.get("turnos", [])
        if not isinstance(turnos, list) or len(turnos) > MAX_TURNOS:
            return None
        for t in turnos:
            if not isinstance(t, dict):
                return None
            rol = t.get("rol", "user")
            contenido = t.get("contenido", "")
            ts = t.get("ts", 0.0)
            herramienta = t.get("herramienta", "")
            if (rol not in {"user", "assistant", "tool"}
                    or not isinstance(contenido, str)
                    or len(contenido) > MAX_CONTENIDO_TURNO
                    or not isinstance(herramienta, str)
                    or len(herramienta) > 256
                    or not isinstance(ts, (int, float)) or isinstance(ts, bool)
                    or not math.isfinite(ts)):
                return None
            s.turnos.append(Turno(rol, contenido, ts=ts,
                                  herramienta=herramienta))
        s.creada = creada
        resumen = datos.get("resumen", "")
        corte = datos.get("corte", 0)
        if (isinstance(resumen, str) and len(resumen) <= MAX_RESUMEN
                and isinstance(corte, int) and not isinstance(corte, bool)) \
                and 0 < corte <= len(s.turnos):
            s.resumen = resumen
            s.corte = corte
            compactada = datos.get("compactada", 0.0)
            if isinstance(compactada, (int, float)):
                s.compactada = float(compactada)
        s._marcar_podables()
        previos = datos.get("previos", {})
        if not isinstance(previos, dict) or len(previos) > MAX_SNAPSHOTS:
            return None
        try:
            snapshots = {}
            total = 0
            for rel, valor in previos.items():
                if (not isinstance(rel, str) or not rel or Path(rel).is_absolute()
                        or ".." in Path(rel).parts
                        or Path(rel) == Path(".") or "\x00" in rel
                        or (valor is not None and not isinstance(valor, str))):
                    return None
                if (isinstance(valor, str)
                        and len(valor) > ((MAX_SNAPSHOT_BYTES + 2) // 3) * 4):
                    return None
                contenido = None if valor is None else base64.b64decode(
                    valor, validate=True)
                total += len(contenido or b"")
                if total > MAX_SNAPSHOT_BYTES:
                    return None
                snapshots[rel] = contenido
            s.previos = snapshots
        except (ValueError, TypeError, binascii.Error):
            return None
        return s

    def limpiar(self) -> None:
        self.turnos.clear()
        self.podados = 0


def _ID_VALIDO(valor: object) -> bool:
    """Un id de sesión es nombre de archivo, no una ruta."""
    return isinstance(valor, str) and bool(
        re.fullmatch(r"[A-Za-z0-9_-]{1,64}", valor))


def _carpeta_sesiones() -> Path:
    try:
        from nova.settings import get_settings
        base = Path(get_settings().data_dir)
    except Exception:
        base = Path(__file__).resolve().parent.parent.parent / "data"
    carpeta = base / "novacode"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def ultima_sesion(raiz: str | Path | None = None) -> str:
    """Id de la última sesión, opcionalmente filtrando por proyecto.

    Filtrar por proyecto importa: retomar en `~/dev/handmouse` la
    conversación que iba sobre el portal de monitoreo sería peor que empezar
    de cero, porque el contexto viejo arrastra al modelo hacia el proyecto
    equivocado sin que se note.
    """
    objetivo = str(Path(raiz).resolve()) if raiz else ""
    for s in sesiones_recientes(limite=50):
        if not s.get("turnos"):
            continue                 # una sesión vacía no es nada que retomar
        if objetivo and s.get("raiz") != objetivo:
            continue
        return s["id"]
    return ""


def sesiones_recientes(limite: int = 10) -> list[dict]:
    carpeta = _carpeta_sesiones()
    salida = []
    for ruta in sorted(carpeta.glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:limite]:
        try:
            d = json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:
            continue
        primero = next((t["contenido"] for t in d.get("turnos", [])
                        if t.get("rol") == "user"), "")
        salida.append({
            "id": d.get("id", ruta.stem),
            "raiz": d.get("raiz", ""),
            "actualizada": d.get("actualizada", ruta.stat().st_mtime),
            "turnos": len(d.get("turnos", [])),
            "titulo": primero[:70],
        })
    return salida
