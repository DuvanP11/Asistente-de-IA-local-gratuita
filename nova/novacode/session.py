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
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("interpreter")

# Aproximación cruda pero suficiente: ~3,6 caracteres por token en español y
# código mezclados. Contar tokens de verdad exigiría el tokenizador del
# modelo, que cambia con el modelo; el margen de seguridad sale más barato.
CHARS_POR_TOKEN = 3.6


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
        """Los mensajes que van al modelo, ya podados."""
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

    def contexto_proyecto(self, refrescar: bool = False) -> str:
        """Cuatro datos del repo para que el modelo no empiece a ciegas."""
        if self._contexto_proyecto and not refrescar:
            return self._contexto_proyecto

        partes = []
        try:
            import subprocess
            r = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                               cwd=str(self.raiz), capture_output=True,
                               text=True, timeout=5)
            if r.returncode == 0:
                partes.append(f"Rama de git: {r.stdout.strip()}")
                s = subprocess.run(["git", "status", "--short"],
                                   cwd=str(self.raiz), capture_output=True,
                                   text=True, timeout=5)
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
                ("node_modules", "__pycache__", "venv"))[:25]
            partes.append("En la raíz: " + ", ".join(raiz_items))
        except OSError:
            pass

        for nombre in ("README.md", "readme.md", "CLAUDE.md", "AGENTS.md"):
            p = self.raiz / nombre
            if p.exists():
                try:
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
        carpeta = _carpeta_sesiones()
        ruta = carpeta / f"{self.id}.json"
        datos = {
            "id": self.id, "raiz": str(self.raiz), "modelo": self.modelo,
            "creada": self.creada, "actualizada": time.time(),
            "turnos": [{"rol": t.rol, "contenido": t.contenido, "ts": t.ts,
                        "herramienta": t.herramienta} for t in self.turnos],
        }
        try:
            ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError as exc:
            _log.debug("no pude guardar la sesión: %r", exc)
        return ruta

    @classmethod
    def cargar(cls, id_sesion: str) -> "Sesion | None":
        ruta = _carpeta_sesiones() / f"{id_sesion}.json"
        if not ruta.exists():
            return None
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:
            return None
        s = cls(datos.get("raiz", "."), modelo=datos.get("modelo", ""))
        s.id = datos.get("id", s.id)
        s.creada = datos.get("creada", s.creada)
        for t in datos.get("turnos", []):
            s.turnos.append(Turno(t.get("rol", "user"), t.get("contenido", ""),
                                  ts=t.get("ts", 0.0),
                                  herramienta=t.get("herramienta", "")))
        s._marcar_podables()
        return s

    def limpiar(self) -> None:
        self.turnos.clear()
        self.podados = 0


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
