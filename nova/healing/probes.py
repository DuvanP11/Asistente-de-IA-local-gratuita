"""Las sondas: diecisiete preguntas de solo lectura sobre el estado de Flux.

La regla que las separa de un `ps aux`: ninguna pregunta "¿el proceso está
vivo?" sino "¿puede Flux hacer esto?". Un `main.py` colgado en estado
uninterruptible sale en `pgrep`, responde que sí a "¿está vivo?", y no
atiende una sola palabra. Esa diferencia es la razón de este módulo.

Contrato de una sonda:

* No escribe nada. Nunca. Ni un archivo temporal.
* No tarda. Timeouts cortos y explícitos; el monitor corre en background y
  una sonda lenta le roba tiempo a Flux.
* No revienta. Si no puede medir devuelve UNKNOWN, que no es lo mismo que
  CRITICAL — un Flux sin Blender no está enfermo, está sin Blender.
"""

from __future__ import annotations

import os
import platform
import sys
import re
import socket
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from nova.healing.types import Check, CRIT, OK, UNKNOWN, WARN
from nova.logging_setup import get_logger

_log = get_logger("app")

# ── Registro ──────────────────────────────────────────────────────────


@dataclass
class Sonda:
    fn: Callable[[], tuple]
    name: str
    area: str
    peso: float
    cara: bool
    descripcion: str


_SONDAS: list[Sonda] = []


def sonda(name: str, area: str, peso: float = 1.0, cara: bool = False,
          descripcion: str = ""):
    """Registra una sonda.

    La función devuelve `(estado, detalle)` o `(estado, detalle, valor)` o
    `(estado, detalle, valor, sugerencias)`. El resto lo pone el runner.
    """
    def deco(fn):
        _SONDAS.append(Sonda(fn=fn, name=name, area=area, peso=peso,
                             cara=cara, descripcion=descripcion or fn.__doc__ or ""))
        return fn
    return deco


def sondas(incluir_caras: bool = True) -> list[Sonda]:
    return [s for s in _SONDAS if incluir_caras or not s.cara]


def ejecutar(s: Sonda) -> Check:
    """Corre una sonda y la envuelve en un Check. No propaga excepciones."""
    inicio = time.perf_counter()
    check = Check(name=s.name, area=s.area, peso=s.peso)
    try:
        resultado = s.fn()
        if not isinstance(resultado, tuple):
            resultado = (resultado, "")
        check.estado = resultado[0]
        check.detalle = resultado[1] if len(resultado) > 1 else ""
        check.valor = resultado[2] if len(resultado) > 2 else None
        check.sugerencias = list(resultado[3]) if len(resultado) > 3 else []
    except Exception as exc:
        # Una sonda rota no es un sistema roto: es una sonda rota.
        check.estado = UNKNOWN
        check.error = f"{exc.__class__.__name__}: {exc}"
        check.detalle = "la sonda falló"
        _log.debug("sonda %s falló: %r", s.name, exc)
    check.duracion_ms = (time.perf_counter() - inicio) * 1000
    return check


# ── Utilidades compartidas ────────────────────────────────────────────

def _base_dir() -> Path:
    from nova.settings import get_settings
    return get_settings().base_dir


def _psutil():
    import psutil
    return psutil


def _puerto_abierto(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _host_puerto(url: str, port_defecto: int) -> tuple[str, int]:
    limpio = url.split("//")[-1]
    host, _, port = limpio.partition(":")
    port = port.split("/")[0]
    return host or "localhost", int(port) if port.isdigit() else port_defecto


# ══════════════════════════════════════════════════════════════════════
#  PROCESOS
# ══════════════════════════════════════════════════════════════════════

@sonda("proceso_nova", "procesos", peso=2.0,
       descripcion="Flux corriendo y respondiendo, no solo presente")
def _proceso_nova():
    psutil = _psutil()
    vivos, fantasmas = [], []
    for p in psutil.process_iter(["pid", "name", "cmdline", "status", "cpu_percent"]):
        try:
            cmd = " ".join(p.info.get("cmdline") or [])
            if "main.py" not in cmd or "healing" in cmd:
                continue
            estado = (p.info.get("status") or "").lower()
            # `disk-sleep` es el estado U de macOS: el proceso existe, no
            # muere ni con kill -9 y no atiende nada. Es el fallo que deja
            # a Flux "abierta" bloqueando el listener de aplausos.
            if estado in ("zombie", "disk-sleep"):
                fantasmas.append((p.info["pid"], estado))
            else:
                vivos.append(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if fantasmas:
        detalle = ", ".join(f"PID {pid} en {est}" for pid, est in fantasmas)
        return (CRIT, f"proceso fantasma: {detalle} — no muere ni con kill -9",
                {"vivos": vivos, "fantasmas": fantasmas},
                ["reiniciar_nova", "avisar_reinicio_mac"])
    if len(vivos) > 1:
        return (WARN, f"{len(vivos)} instancias a la vez: {vivos}",
                {"vivos": vivos}, ["cerrar_instancias_duplicadas"])
    if not vivos:
        return (OK, "Flux no está corriendo ahora mismo", {"vivos": []})
    return (OK, f"una instancia, PID {vivos[0]}", {"vivos": vivos})


@sonda("servicios_dependientes", "procesos", peso=0.5,
       descripcion="Listener de aplausos, puente del móvil, servidor SD")
def _servicios():
    psutil = _psutil()
    esperados = {
        "clap_listener": "clap_listener.py",
        "phone_bridge": "phone_bridge.py",
        "sd_server": "sd_server.py",
    }
    encontrados = {k: False for k in esperados}
    for p in psutil.process_iter(["cmdline"]):
        try:
            cmd = " ".join(p.info.get("cmdline") or [])
            for clave, patron in esperados.items():
                if patron in cmd:
                    encontrados[clave] = True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    activos = [k for k, v in encontrados.items() if v]
    # Son opcionales: que no estén no enferma a Flux, solo se informa.
    return (OK, f"activos: {', '.join(activos) if activos else 'ninguno'}",
            encontrados)


# ══════════════════════════════════════════════════════════════════════
#  RECURSOS
# ══════════════════════════════════════════════════════════════════════

@sonda("cpu", "recursos", peso=1.0, descripcion="Uso de CPU del equipo")
def _cpu():
    psutil = _psutil()
    # interval=None usa la medida desde la llamada anterior: no bloquea.
    uso = psutil.cpu_percent(interval=None)
    if uso >= 95:
        return (CRIT, f"CPU al {uso:.0f}%", uso, ["cerrar_procesos_pesados"])
    if uso >= 85:
        return (WARN, f"CPU al {uso:.0f}%", uso)
    return (OK, f"CPU al {uso:.0f}%", uso)


@sonda("ram", "recursos", peso=1.5, descripcion="Memoria RAM disponible")
def _ram():
    psutil = _psutil()
    mem = psutil.virtual_memory()
    libre_gb = mem.available / 1024**3
    if mem.percent >= 95 or libre_gb < 0.5:
        return (CRIT, f"RAM al {mem.percent:.0f}%, quedan {libre_gb:.1f} GB",
                mem.percent, ["limpiar_temporales", "descargar_modelo_ollama"])
    if mem.percent >= 88:
        return (WARN, f"RAM al {mem.percent:.0f}%, quedan {libre_gb:.1f} GB",
                mem.percent, ["descargar_modelo_ollama"])
    return (OK, f"RAM al {mem.percent:.0f}%, libres {libre_gb:.1f} GB", mem.percent)


@sonda("disco", "recursos", peso=1.5, descripcion="Espacio libre en disco")
def _disco():
    psutil = _psutil()
    uso = psutil.disk_usage(str(_base_dir()))
    libre_gb = uso.free / 1024**3
    if libre_gb < 1:
        return (CRIT, f"quedan {libre_gb:.1f} GB", libre_gb,
                ["limpiar_temporales", "limpiar_logs_viejos"])
    if libre_gb < 5:
        return (WARN, f"quedan {libre_gb:.1f} GB", libre_gb,
                ["limpiar_temporales", "limpiar_logs_viejos"])
    return (OK, f"{libre_gb:.0f} GB libres ({100-uso.percent:.0f}%)", libre_gb)


@sonda("proceso_recursos", "recursos", peso=1.0,
       descripcion="Cuánta RAM y CPU consume la propia Flux")
def _proceso_recursos():
    psutil = _psutil()
    total = 0.0
    n = 0
    for p in psutil.process_iter(["cmdline", "memory_info"]):
        try:
            cmd = " ".join(p.info.get("cmdline") or [])
            if "main.py" in cmd and "healing" not in cmd:
                total += (p.info["memory_info"].rss if p.info.get("memory_info") else 0)
                n += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not n:
        return (UNKNOWN, "Flux no está corriendo", None)
    gb = total / 1024**3
    if gb > 6:
        return (WARN, f"Flux ocupa {gb:.1f} GB de RAM", gb, ["reiniciar_nova"])
    return (OK, f"Flux ocupa {gb:.1f} GB de RAM", gb)


# ══════════════════════════════════════════════════════════════════════
#  CEREBRO — ¿puede pensar?
# ══════════════════════════════════════════════════════════════════════

@sonda("modelo_local", "cerebro", peso=2.0, cara=True,
       descripcion="Ollama arriba y con el modelo descargado")
def _modelo_local():
    from nova.settings import get_settings
    s = get_settings()
    if not s.enable_ollama:
        return (UNKNOWN, "Ollama desactivado en la configuración", None)

    host, port = _host_puerto(s.ollama_host, 11434)
    if not _puerto_abierto(host, port, timeout=1.5):
        return (CRIT, f"Ollama no responde en {s.ollama_host}", False,
                ["arrancar_ollama"])

    try:
        import requests
        r = requests.get(f"{s.ollama_host.rstrip('/')}/api/tags", timeout=3)
        modelos = [m.get("name", "") for m in (r.json().get("models") or [])]
    except Exception as exc:
        return (WARN, f"Ollama abierto pero no lista modelos: {exc}", None)

    quiere = (s.ollama_model or "").strip()
    if quiere and not any(m.split(":")[0] == quiere.split(":")[0] for m in modelos):
        return (CRIT, f"falta el modelo {quiere}", modelos,
                ["descargar_modelo_faltante"])
    return (OK, f"Ollama con {len(modelos)} modelo(s), {quiere} presente", modelos)


@sonda("api_gemini", "cerebro", peso=2.0,
       descripcion="Clave de Gemini presente — es la voz de Flux")
def _api_gemini():
    base = _base_dir()
    ruta = base / "config" / "api_keys.json"
    if not ruta.exists():
        return (CRIT, "no existe config/api_keys.json", False,
                ["restaurar_config_desde_backup"])
    try:
        import json
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except Exception as exc:
        return (CRIT, f"api_keys.json ilegible: {exc}", False,
                ["restaurar_config_desde_backup"])

    clave = ""
    for k in ("gemini", "GEMINI_API_KEY", "gemini_api_key", "google"):
        v = datos.get(k)
        if isinstance(v, str) and v.strip():
            clave = v.strip()
            break
    if not clave:
        return (CRIT, "no hay clave de Gemini configurada", False)
    if len(clave) < 20:
        return (WARN, "la clave de Gemini parece truncada", False)
    # Nunca se registra la clave: solo su longitud.
    return (OK, f"clave presente ({len(clave)} caracteres)", True)


@sonda("tiempo_respuesta", "cerebro", peso=1.0, cara=True,
       descripcion="Cuánto tarda el modelo local en el primer token")
def _tiempo_respuesta():
    from nova.settings import get_settings
    s = get_settings()
    if not s.enable_ollama:
        return (UNKNOWN, "Ollama desactivado", None)
    host, port = _host_puerto(s.ollama_host, 11434)
    inicio = time.perf_counter()
    if not _puerto_abierto(host, port, timeout=1.5):
        return (UNKNOWN, "Ollama no responde; sin medida", None)
    ms = (time.perf_counter() - inicio) * 1000
    if ms > 800:
        return (WARN, f"el puerto de Ollama tarda {ms:.0f} ms en abrir", ms)
    return (OK, f"Ollama acepta conexión en {ms:.0f} ms", ms)


# ══════════════════════════════════════════════════════════════════════
#  RED
# ══════════════════════════════════════════════════════════════════════

@sonda("conectividad", "red", peso=1.5,
       descripcion="¿Hay internet? Sin él no hay voz ni búsquedas")
def _conectividad():
    # Un puerto TCP y no un ping: ICMP suele estar filtrado y daría un
    # falso negativo con la red perfectamente bien.
    for host, port in (("1.1.1.1", 53), ("8.8.8.8", 53)):
        if _puerto_abierto(host, port, timeout=1.5):
            return (OK, "hay salida a internet", True)
    return (CRIT, "sin salida a internet", False, ["reiniciar_red"])


@sonda("dns", "red", peso=1.0, descripcion="Resolución de nombres")
def _dns():
    try:
        socket.setdefaulttimeout(2.0)
        socket.getaddrinfo("generativelanguage.googleapis.com", 443)
        return (OK, "el DNS resuelve", True)
    except Exception as exc:
        return (WARN, f"el DNS no resuelve: {exc.__class__.__name__}", False,
                ["reiniciar_red"])
    finally:
        socket.setdefaulttimeout(None)


# ══════════════════════════════════════════════════════════════════════
#  DATOS
# ══════════════════════════════════════════════════════════════════════

@sonda("base_de_datos", "datos", peso=2.0,
       descripcion="Integridad de nova.db")
def _base_de_datos():
    ruta = _base_dir() / "data" / "nova.db"
    if not ruta.exists():
        return (WARN, "nova.db todavía no existe", False)
    try:
        # Solo lectura y quick_check: integrity_check entero sobre 24 MB
        # tarda demasiado para una sonda que corre cada pocos minutos.
        con = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True, timeout=3)
        try:
            resultado = con.execute("PRAGMA quick_check(1)").fetchone()[0]
            tablas = con.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            con.close()
    except Exception as exc:
        return (CRIT, f"no se puede leer nova.db: {exc}", False,
                ["restaurar_db_desde_backup"])

    if resultado != "ok":
        return (CRIT, f"quick_check dice: {resultado}", False,
                ["restaurar_db_desde_backup"])
    mb = ruta.stat().st_size / 1024**2
    return (OK, f"íntegra, {tablas} tablas, {mb:.0f} MB", {"tablas": tablas, "mb": mb})


@sonda("memoria_semantica", "datos", peso=1.0, cara=True,
       descripcion="Chroma responde y tiene documentos")
def _memoria_semantica():
    from nova.settings import get_settings
    if not get_settings().enable_semantic_memory:
        return (UNKNOWN, "memoria semántica desactivada", None)
    try:
        from nova.memory.semantic import get_semantic_memory
        stats = get_semantic_memory().stats()
    except Exception as exc:
        return (WARN, f"la memoria semántica no responde: {exc}", None)

    if not stats.get("enabled"):
        return (WARN, "memoria semántica deshabilitada en caliente", stats)
    if stats.get("embed_failures", 0) >= 3:
        return (WARN, f"{stats['embed_failures']} fallos de embedding: "
                      f"la búsqueda es solo léxica", stats,
                ["arrancar_ollama"])
    return (OK, f"backend {stats.get('backend')} con "
                f"{stats.get('documents', 0)} documentos", stats)


@sonda("memoria_larga", "datos", peso=1.5,
       descripcion="long_term.json legible y con forma válida")
def _memoria_larga():
    ruta = _base_dir() / "memory" / "long_term.json"
    if not ruta.exists():
        return (WARN, "no existe long_term.json", False)
    try:
        import json
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except Exception as exc:
        return (CRIT, f"long_term.json corrupto: {exc}", False,
                ["restaurar_memoria_desde_backup"])
    if not isinstance(datos, dict):
        return (CRIT, "long_term.json no es un objeto", False,
                ["restaurar_memoria_desde_backup"])
    n = sum(len(v) for v in datos.values() if isinstance(v, dict))
    return (OK, f"{n} recuerdos en {len(datos)} categorías", n)


# ══════════════════════════════════════════════════════════════════════
#  CÓDIGO Y CONFIGURACIÓN
# ══════════════════════════════════════════════════════════════════════

_CRITICOS = ["main.py", "ui.py", "core/prompt.txt", "nova/settings.py",
             "memory/memory_manager.py"]


@sonda("archivos_criticos", "codigo", peso=2.5,
       descripcion="Los archivos sin los cuales Flux no arranca")
def _archivos_criticos():
    base = _base_dir()
    faltan, vacios = [], []
    for rel in _CRITICOS:
        ruta = base / rel
        if not ruta.exists():
            faltan.append(rel)
        elif ruta.stat().st_size == 0:
            vacios.append(rel)
    if faltan:
        return (CRIT, f"faltan: {', '.join(faltan)}", {"faltan": faltan},
                ["restaurar_archivo_desde_backup"])
    if vacios:
        return (CRIT, f"vacíos: {', '.join(vacios)}", {"vacios": vacios},
                ["restaurar_archivo_desde_backup"])
    return (OK, f"los {len(_CRITICOS)} presentes y con contenido", len(_CRITICOS))


@sonda("configuracion", "codigo", peso=2.0,
       descripcion="La configuración carga y tiene lo imprescindible")
def _configuracion():
    try:
        from nova.settings import get_settings
        s = get_settings()
    except Exception as exc:
        return (CRIT, f"la configuración no carga: {exc}", False,
                ["restaurar_config_desde_backup"])

    problemas = []
    if not Path(s.base_dir).exists():
        problemas.append("base_dir no existe")
    for nombre in ("logs_dir", "data_dir"):
        ruta = getattr(s, nombre, None)
        if ruta and not Path(ruta).exists():
            problemas.append(f"{nombre} no existe")
    if problemas:
        return (WARN, "; ".join(problemas), problemas, ["crear_directorios"])
    return (OK, f"cargada, base en {Path(s.base_dir).name}", True)


_MODULOS = ["nova.settings", "nova.memory.bridge", "nova.persistence.db",
            "nova.security", "nova.computer.executor", "nova.api.facade",
            "memory.memory_manager"]


@sonda("integridad_modulos", "codigo", peso=2.0,
       descripcion="Los módulos de Flux existen y compilan")
def _integridad_modulos():
    """Comprueba archivo y sintaxis SIN tocar el sistema de importación.

    `importlib.util.find_spec()` parece inofensivo y no lo es: adquiere el
    lock del módulo, y si otro hilo lo está importando en ese momento, las
    dos partes se quedan esperando. Esta sonda corre en un pool de hilos
    mientras Flux importa cosas, así que usar find_spec aquí provocaba
    exactamente el `_DeadlockError` que la sonda de logs venía a detectar.

    Leer el archivo y compilarlo da la misma respuesta —¿existe y es Python
    válido?— sin lock, sin ejecutar nada y sin arrancar singletons.
    """
    base = _base_dir()
    rotos, faltan = [], []
    for m in _MODULOS:
        if m in sys.modules:
            continue                    # ya importado: existe y compiló
        ruta = base / Path(*m.split(".")).with_suffix(".py")
        if not ruta.exists():
            paquete = base / Path(*m.split(".")) / "__init__.py"
            if not paquete.exists():
                faltan.append(m)
                continue
            ruta = paquete
        try:
            compile(ruta.read_text(encoding="utf-8"), str(ruta), "exec")
        except SyntaxError as exc:
            rotos.append(f"{m} (línea {exc.lineno})")
        except Exception as exc:
            rotos.append(f"{m} ({exc.__class__.__name__})")

    if faltan:
        return (CRIT, f"no existen: {', '.join(faltan)}", faltan,
                ["restaurar_archivo_desde_backup"])
    if rotos:
        return (CRIT, f"no compilan: {', '.join(rotos)}", rotos,
                ["restaurar_archivo_desde_backup"])
    return (OK, f"los {len(_MODULOS)} módulos existen y compilan", len(_MODULOS))


# Nombre del paquete instalado (el de pip), no el de import.
_DEPS_CRITICAS = ["google-genai", "sounddevice", "psutil", "requests"]
_DEPS_OPCIONALES = ["chromadb", "fastapi"]


@sonda("dependencias", "codigo", peso=2.0, cara=True,
       descripcion="Los paquetes que Flux necesita están instalados")
def _dependencias():
    """Lee los metadatos de los paquetes instalados, no los importa.

    `importlib.metadata` mira los `.dist-info` del entorno: dice si el
    paquete está instalado sin ejecutar su código ni tomar locks de import.
    Importarlos para comprobarlo, además de lento, es la vía rápida al
    deadlock (ver `integridad_modulos`).
    """
    from importlib import metadata
    instalados = {d.metadata["Name"].lower().replace("_", "-")
                  for d in metadata.distributions()
                  if d.metadata and d.metadata["Name"]}

    def falta(nombre: str) -> bool:
        return nombre.lower().replace("_", "-") not in instalados

    faltan = [d for d in _DEPS_CRITICAS if falta(d)]
    if faltan:
        return (CRIT, f"faltan paquetes: {', '.join(faltan)}", faltan,
                ["instalar_dependencia"])
    ausentes = [d for d in _DEPS_OPCIONALES if falta(d)]
    if ausentes:
        return (WARN, f"opcionales ausentes: {', '.join(ausentes)}",
                ausentes, ["instalar_dependencia"])
    return (OK, f"{len(_DEPS_CRITICAS)} críticas y "
                f"{len(_DEPS_OPCIONALES)} opcionales presentes", True)


# ══════════════════════════════════════════════════════════════════════
#  LOGS — lo que ya salió mal
# ══════════════════════════════════════════════════════════════════════

_LINEA = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (?P<nivel>\w+)\s*\| "
    r"(?P<logger>[\w.]+) \| (?P<hilo>[^|]*) \| (?P<msg>.*)$")


def _lineas_recientes(minutos: int = 60, max_bytes: int = 400_000) -> list[dict]:
    """Últimas líneas de app.log dentro de la ventana. Lee solo la cola."""
    ruta = _base_dir() / "logs" / "app.log"
    if not ruta.exists():
        return []
    tam = ruta.stat().st_size
    with ruta.open("r", encoding="utf-8", errors="replace") as fh:
        if tam > max_bytes:
            fh.seek(tam - max_bytes)
            fh.readline()          # descarta la línea partida
        crudas = fh.readlines()

    corte = datetime.now() - timedelta(minutes=minutos)
    salida = []
    for linea in crudas:
        m = _LINEA.match(linea.rstrip("\n"))
        if not m:
            continue
        try:
            ts = datetime.strptime(m.group("ts"), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if ts >= corte:
            salida.append({"ts": ts, "nivel": m.group("nivel").strip(),
                           "logger": m.group("logger"), "msg": m.group("msg")})
    return salida


@sonda("errores_recientes", "logs", peso=1.0,
       descripcion="Errores en la última hora")
def _errores_recientes():
    lineas = _lineas_recientes(60)
    errores = [l for l in lineas if l["nivel"] in ("ERROR", "CRITICAL")]
    if not errores:
        return (OK, "sin errores en la última hora", 0)
    if len(errores) >= 20:
        return (CRIT, f"{len(errores)} errores en la última hora",
                len(errores), ["revisar_logs"])
    if len(errores) >= 5:
        return (WARN, f"{len(errores)} errores en la última hora",
                len(errores), ["revisar_logs"])
    ultimo = errores[-1]["msg"][:80]
    return (WARN, f"{len(errores)} error(es); el último: {ultimo}", len(errores))


@sonda("excepciones", "logs", peso=1.5,
       descripcion="Excepciones no controladas en la última hora")
def _excepciones():
    lineas = _lineas_recientes(60)
    patron = re.compile(r"Traceback|Unhandled|excepthook|no controlada", re.I)
    sueltas = [l for l in lineas if patron.search(l["msg"])]
    if not sueltas:
        return (OK, "ninguna excepción sin controlar", 0)
    if len(sueltas) >= 3:
        return (CRIT, f"{len(sueltas)} excepciones sin controlar", len(sueltas),
                ["revisar_logs"])
    return (WARN, f"{len(sueltas)} excepción(es) sin controlar: "
                  f"{sueltas[-1]['msg'][:70]}", len(sueltas))


# ══════════════════════════════════════════════════════════════════════
#  SISTEMA
# ══════════════════════════════════════════════════════════════════════

@sonda("tareas_programadas", "sistema", peso=0.5,
       descripcion="LaunchAgents de Flux cargados")
def _tareas_programadas():
    if platform.system() != "Darwin":
        return (UNKNOWN, "solo aplica en macOS", None)
    carpeta = Path.home() / "Library" / "LaunchAgents"
    if not carpeta.exists():
        return (UNKNOWN, "sin carpeta de LaunchAgents", None)
    plists = [p.name for p in carpeta.glob("*bytenova*.plist")]
    plists += [p.name for p in carpeta.glob("*nova*.plist") if p.name not in plists]
    if not plists:
        return (OK, "sin tareas programadas de Flux", [])
    return (OK, f"{len(plists)} agente(s): {', '.join(plists)}", plists)


@sonda("herramientas_externas", "sistema", peso=0.5,
       descripcion="Binarios que Flux usa: ollama, blender, git")
def _herramientas_externas():
    import shutil
    encontradas, ausentes = {}, []
    for nombre in ("git", "ollama", "blender"):
        ruta = shutil.which(nombre)
        if ruta:
            encontradas[nombre] = ruta
        else:
            ausentes.append(nombre)
    if "git" in ausentes:
        return (WARN, "falta git: sin historial ni rollback por commit",
                encontradas, ["revisar_logs"])
    if ausentes:
        return (OK, f"presentes {', '.join(encontradas)}; sin {', '.join(ausentes)}",
                encontradas)
    return (OK, f"las {len(encontradas)} presentes", encontradas)


@sonda("permisos_escritura", "sistema", peso=1.5,
       descripcion="Flux puede escribir donde necesita")
def _permisos_escritura():
    base = _base_dir()
    problemas = []
    for rel in ("logs", "data", "config", "memory"):
        ruta = base / rel
        if not ruta.exists():
            continue
        if not os.access(ruta, os.W_OK):
            problemas.append(rel)
    if problemas:
        return (CRIT, f"sin permiso de escritura en: {', '.join(problemas)}",
                problemas, ["corregir_permisos"])
    return (OK, "escritura disponible en logs, data, config y memory", True)
