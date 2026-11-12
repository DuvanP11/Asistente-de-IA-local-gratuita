"""El catálogo de reparaciones. Funciones, no comandos.

Aquí está la diferencia entre este sistema y "dejar que el modelo ejecute
shell". El modelo elige un **id** de esta tabla y unos parámetros; no
escribe la acción. Cada entrada es una función Python revisada, con su
riesgo declarado, la lista de archivos que va a tocar (para respaldarlos
antes) y un veredicto de la allowlist por delante.

Si mañana hace falta una reparación nueva, se añade aquí y se revisa aquí.
No hay una vía por la que una reparación llegue al sistema sin pasar por
este archivo. Ese es todo el diseño.

Contrato de una reparación:

* `planificar(params)` → qué archivos tocará. Se llama ANTES, para el backup.
* `ejecutar(params)` → hace el trabajo y devuelve un Resultado.
* Nunca escribe fuera de lo que declaró en `planificar`.
* Nunca usa `shell=True` ni construye comandos con cadenas.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from nova.healing import allowlist
from nova.healing.types import HIGH, LOW, MEDIUM
from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class Resultado:
    ok: bool
    detalle: str = ""
    archivos: list[str] = field(default_factory=list)
    comandos: list[str] = field(default_factory=list)
    # True si la acción no cambió nada (no hacía falta). No es un fallo.
    sin_efecto: bool = False

    def to_dict(self) -> dict:
        return {"ok": self.ok, "detalle": self.detalle,
                "archivos": self.archivos, "comandos": self.comandos,
                "sin_efecto": self.sin_efecto}


@dataclass
class Reparacion:
    id: str
    descripcion: str
    riesgo: str
    ejecutar: Callable[[dict], Resultado]
    planificar: Callable[[dict], list[str]] = lambda p: []
    # Si es True, siempre pide confirmación aunque el riesgo esté permitido.
    siempre_confirmar: bool = False
    # False para lo que se regenera solo. Respaldar dos mil .pyc antes de
    # borrarlos es gastar disco en poder restaurar algo que Python vuelve a
    # escribir en cuanto lo necesita. `planificar` sigue devolviendo las
    # rutas: la allowlist se comprueba igual, que es lo que protege.
    respaldar: bool = True
    parametros: tuple[str, ...] = ()


_CATALOGO: dict[str, Reparacion] = {}


def registrar(r: Reparacion) -> Reparacion:
    _CATALOGO[r.id] = r
    return r


def get(id_reparacion: str) -> Reparacion | None:
    return _CATALOGO.get(id_reparacion)


def catalogo() -> dict[str, Reparacion]:
    return dict(_CATALOGO)


def _base() -> Path:
    from nova.settings import get_settings
    return Path(get_settings().base_dir).resolve()


# Carpetas que no se recorren nunca: .venv tiene ~16.000 .pyc que no son de
# Nova, y recorrerlos en cada limpieza cuesta segundos para rechazarlos todos.
_NO_RECORRER = {".venv", ".git", "node_modules", ".pytest_cache", "browser_profiles"}


def _glob_del_proyecto(patron: str):
    """Como Path.glob, pero sin entrar en las carpetas que no son de Nova."""
    base = _base()
    for p in base.glob(patron):
        try:
            partes = p.relative_to(base).parts
        except ValueError:
            continue
        if _NO_RECORRER.intersection(partes):
            continue
        yield p


def _correr(argv: list[str], timeout: int = 120) -> tuple[bool, str]:
    """Ejecuta un argv YA validado. Sin shell, nunca.

    `shell=False` no es un detalle: con shell, un parámetro con `;` sería
    ejecución arbitraria, y toda la allowlist no serviría de nada.
    """
    try:
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, shell=False)
        salida = (r.stdout or "") + (r.stderr or "")
        return r.returncode == 0, salida.strip()[:1500]
    except subprocess.TimeoutExpired:
        return False, f"el comando pasó de {timeout}s"
    except FileNotFoundError:
        return False, f"no existe el ejecutable: {argv[0]}"
    except Exception as exc:
        return False, f"{exc.__class__.__name__}: {exc}"


# ══════════════════════════════════════════════════════════════════════
#  LOW — reversibles, sin efectos fuera de Nova
# ══════════════════════════════════════════════════════════════════════

def _plan_temporales(params: dict) -> list[str]:
    """Solo las carpetas, no los miles de archivos que hay dentro.

    Basta para que la allowlist decida, y evita comprobar una por una tres
    mil rutas que dicen todas lo mismo. La comprobación fina se repite de
    todos modos dentro de `_limpiar_temporales`, archivo por archivo.
    """
    base = _base()
    rutas = []
    for patron in ("**/__pycache__", "**/.DS_Store"):
        for p in _glob_del_proyecto(patron):
            try:
                rel = p.relative_to(base).as_posix()
            except ValueError:
                continue
            # El plan solo propone lo que la allowlist ya permite. Si no
            # filtrara, un `memory/__pycache__` —prohibido por estar bajo
            # memory/— tumbaría la reparación entera en vez de quedarse
            # fuera de ella. La carpeta prohibida sigue prohibida; lo que
            # cambia es que no bloquea limpiar todas las demás.
            if allowlist.puede_escribir(p):
                rutas.append(rel)
    return rutas[:200]


def _limpiar_temporales(params: dict) -> Resultado:
    base = _base()
    borrados, bytes_libres, rechazados = 0, 0, 0
    for patron in ("**/__pycache__", "**/*.pyc", "**/.DS_Store"):
        for p in list(_glob_del_proyecto(patron)):
            # La allowlist se consulta por cada archivo, no una vez al
            # principio: un glob puede alcanzar sitios que no esperábamos.
            if not allowlist.puede_escribir(p):
                rechazados += 1
                continue
            try:
                if p.is_dir():
                    bytes_libres += sum(f.stat().st_size
                                        for f in p.rglob("*") if f.is_file())
                    shutil.rmtree(p)
                else:
                    bytes_libres += p.stat().st_size
                    p.unlink()
                borrados += 1
            except OSError:
                continue
    mb = bytes_libres / 1024**2
    return Resultado(
        ok=True, sin_efecto=(borrados == 0),
        detalle=(f"{borrados} temporales borrados, {mb:.1f} MB libres"
                 + (f"; {rechazados} fuera de la allowlist" if rechazados else "")))


registrar(Reparacion(
    id="limpiar_temporales",
    descripcion="Borrar __pycache__, .pyc y .DS_Store del proyecto",
    riesgo=LOW, ejecutar=_limpiar_temporales, planificar=_plan_temporales,
    respaldar=False))


def _plan_logs(params: dict) -> list[str]:
    base = _base()
    return [p.relative_to(base).as_posix()
            for p in (base / "logs").glob("*.log") if p.is_file()]


def _limpiar_logs_viejos(params: dict) -> Resultado:
    """Trunca los logs grandes conservando la cola.

    Truncar y no borrar: el final del log es justo lo que hace falta para
    diagnosticar, y borrarlo entero mientras Nova lo tiene abierto deja un
    descriptor apuntando a un archivo fantasma.
    """
    base = _base()
    tope_mb = float(params.get("tope_mb") or 20)
    conservar = int(params.get("conservar_lineas") or 2000)
    tocados, liberado = [], 0

    for p in (base / "logs").glob("*.log"):
        if not p.is_file():
            continue
        tam = p.stat().st_size
        if tam < tope_mb * 1024**2:
            continue
        if not allowlist.puede_escribir(p):
            continue
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(max(0, tam - 2 * 1024 * 1024))
                cola = fh.readlines()[-conservar:]
            p.write_text("".join(cola), encoding="utf-8")
            liberado += tam - p.stat().st_size
            tocados.append(p.relative_to(base).as_posix())
        except OSError as exc:
            _log.debug("no pude truncar %s: %r", p.name, exc)

    return Resultado(
        ok=True, sin_efecto=not tocados, archivos=tocados,
        detalle=(f"{len(tocados)} log(s) truncados, "
                 f"{liberado / 1024**2:.1f} MB libres" if tocados
                 else f"ningún log pasa de {tope_mb:.0f} MB"))


registrar(Reparacion(
    id="limpiar_logs_viejos",
    descripcion="Truncar los logs que pasen del tope, conservando la cola",
    riesgo=LOW, ejecutar=_limpiar_logs_viejos, planificar=_plan_logs,
    parametros=("tope_mb", "conservar_lineas")))


def _crear_directorios(params: dict) -> Resultado:
    from nova.settings import get_settings
    s = get_settings()
    creados = []
    for nombre in ("logs_dir", "data_dir", "workspace_dir"):
        ruta = getattr(s, nombre, None)
        if not ruta:
            continue
        p = Path(ruta)
        if p.exists():
            continue
        try:
            p.mkdir(parents=True, exist_ok=True)
            creados.append(str(p))
        except OSError as exc:
            return Resultado(False, f"no pude crear {p}: {exc}")
    return Resultado(ok=True, sin_efecto=not creados,
                     detalle=(f"creados: {', '.join(creados)}" if creados
                              else "todos los directorios ya existían"))


registrar(Reparacion(
    id="crear_directorios",
    descripcion="Crear los directorios de trabajo que falten",
    riesgo=LOW, ejecutar=_crear_directorios))


def _arrancar_ollama(params: dict) -> Resultado:
    from nova.healing.probes import _host_puerto, _puerto_abierto
    from nova.settings import get_settings
    s = get_settings()
    host, port = _host_puerto(s.ollama_host, 11434)

    if _puerto_abierto(host, port, timeout=1.0):
        return Resultado(True, "Ollama ya estaba escuchando", sin_efecto=True)

    argv, veredicto = allowlist.comando("ollama_serve")
    if argv is None:
        return Resultado(False, veredicto.motivo)

    ok, salida = _correr(argv, timeout=30)
    if not ok:
        return Resultado(False, f"no pude arrancar Ollama: {salida}",
                         comandos=[" ".join(argv)])

    # Arrancar la app no es lo mismo que estar listo para servir.
    for _ in range(20):
        time.sleep(1.0)
        if _puerto_abierto(host, port, timeout=1.0):
            return Resultado(True, "Ollama arrancado y escuchando",
                             comandos=[" ".join(argv)])
    return Resultado(False, "Ollama arrancó pero no abre el puerto en 20s",
                     comandos=[" ".join(argv)])


registrar(Reparacion(
    id="arrancar_ollama",
    descripcion="Arrancar Ollama si su puerto no responde",
    riesgo=LOW, ejecutar=_arrancar_ollama))


def _descargar_modelo_ollama(params: dict) -> Resultado:
    """Saca el modelo de la RAM. Para cuando la memoria aprieta."""
    from nova.settings import get_settings
    modelo = str(params.get("modelo") or get_settings().ollama_model or "").strip()
    if not modelo:
        return Resultado(False, "no sé qué modelo descargar")

    argv, veredicto = allowlist.comando("ollama_stop", modelo)
    if argv is None:
        return Resultado(False, veredicto.motivo)
    ok, salida = _correr(argv, timeout=60)
    return Resultado(ok=ok, comandos=[" ".join(argv)],
                     detalle=(f"{modelo} descargado de la RAM" if ok
                              else f"no pude descargarlo: {salida}"))


registrar(Reparacion(
    id="descargar_modelo_ollama",
    descripcion="Sacar el modelo de Ollama de la RAM para liberar memoria",
    riesgo=LOW, ejecutar=_descargar_modelo_ollama, parametros=("modelo",)))


def _avisar_reinicio_mac(params: dict) -> Resultado:
    """No repara: informa. Un proceso en disk-sleep no muere ni con kill -9.

    Está en el catálogo justo para que el sistema tenga una respuesta
    honesta —"esto lo tiene que hacer una persona"— en vez de intentar un
    kill que no va a funcionar y apuntarlo como reparación fallida.
    """
    return Resultado(
        ok=True, sin_efecto=True,
        detalle=("Hay un proceso de Nova en estado uninterruptible. No se "
                 "puede matar desde aquí: hay que reiniciar el Mac. Mientras "
                 "tanto el listener de aplausos seguirá bloqueado."))


registrar(Reparacion(
    id="avisar_reinicio_mac",
    descripcion="Avisar de que hay un proceso fantasma que exige reiniciar",
    riesgo=LOW, ejecutar=_avisar_reinicio_mac))


# ══════════════════════════════════════════════════════════════════════
#  MEDIUM — cambian el entorno, siguen siendo reversibles
# ══════════════════════════════════════════════════════════════════════

def _instalar_dependencia(params: dict) -> Resultado:
    paquete = str(params.get("paquete") or "").strip()
    if not paquete:
        return Resultado(False, "no me dijiste qué paquete instalar")

    veredicto = allowlist.puede_instalar(paquete)
    if not veredicto:
        return Resultado(False, veredicto.motivo)

    argv, v2 = allowlist.comando("pip_install", paquete)
    if argv is None:
        return Resultado(False, v2.motivo)

    ok, salida = _correr(argv, timeout=600)
    return Resultado(ok=ok, comandos=[" ".join(argv)],
                     detalle=(f"{paquete} instalado" if ok
                              else f"pip falló: {salida[-400:]}"))


registrar(Reparacion(
    id="instalar_dependencia",
    descripcion="Instalar un paquete que ya esté en requirements.txt",
    riesgo=MEDIUM, ejecutar=_instalar_dependencia, parametros=("paquete",)))


def _descargar_modelo_faltante(params: dict) -> Resultado:
    from nova.settings import get_settings
    modelo = str(params.get("modelo") or get_settings().ollama_model or "").strip()
    if not modelo:
        return Resultado(False, "no sé qué modelo bajar")
    argv, veredicto = allowlist.comando("ollama_pull", modelo)
    if argv is None:
        return Resultado(False, veredicto.motivo)
    ok, salida = _correr(argv, timeout=1800)
    return Resultado(ok=ok, comandos=[" ".join(argv)],
                     detalle=(f"{modelo} descargado" if ok
                              else f"no pude bajarlo: {salida[-400:]}"))


registrar(Reparacion(
    id="descargar_modelo_faltante",
    descripcion="Descargar el modelo de Ollama que falta",
    riesgo=MEDIUM, ejecutar=_descargar_modelo_faltante, parametros=("modelo",)))


def _corregir_permisos(params: dict) -> Resultado:
    base = _base()
    arreglados = []
    for rel in ("logs", "data", "config"):
        p = base / rel
        if not p.exists() or os.access(p, os.W_OK):
            continue
        if not allowlist.puede_escribir(p / "x.log"):
            continue
        try:
            p.chmod(p.stat().st_mode | 0o200)
            arreglados.append(rel)
        except OSError as exc:
            return Resultado(False, f"no pude cambiar permisos de {rel}: {exc}")
    return Resultado(ok=True, sin_efecto=not arreglados,
                     detalle=(f"permiso de escritura devuelto a: "
                              f"{', '.join(arreglados)}" if arreglados
                              else "los permisos ya estaban bien"))


registrar(Reparacion(
    id="corregir_permisos",
    descripcion="Devolver el permiso de escritura a las carpetas de Nova",
    riesgo=MEDIUM, ejecutar=_corregir_permisos))


def _plan_estado(params: dict) -> list[str]:
    archivo = str(params.get("archivo") or "config/proactive_state.json")
    return [archivo]


def _restaurar_config_desde_backup(params: dict) -> Resultado:
    """Recupera un archivo de estado desde el snapshot más reciente que lo tenga."""
    from nova.healing import backup
    archivo = str(params.get("archivo") or "config/proactive_state.json")

    veredicto = allowlist.puede_escribir(archivo)
    if not veredicto:
        return Resultado(False, veredicto.motivo)

    for snap in backup.listar(limite=30):
        entrada = next((a for a in snap.archivos if a["ruta"] == archivo), None)
        if entrada is None or not entrada.get("existia"):
            continue
        copia = snap.carpeta / "archivos" / archivo
        if not copia.exists():
            continue
        destino = _base() / archivo
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(copia, destino)
        except OSError as exc:
            return Resultado(False, f"no pude restaurar: {exc}")
        return Resultado(True, f"{archivo} restaurado desde {snap.id}",
                         archivos=[archivo])

    return Resultado(False, f"no hay ningún backup de {archivo}")


registrar(Reparacion(
    id="restaurar_config_desde_backup",
    descripcion="Restaurar un archivo de estado desde el backup más reciente",
    riesgo=MEDIUM, ejecutar=_restaurar_config_desde_backup,
    planificar=_plan_estado, parametros=("archivo",)))


def _reiniciar_servicio(params: dict) -> Resultado:
    servicio = str(params.get("servicio") or "").strip()
    veredicto = allowlist.puede_reiniciar(servicio)
    if not veredicto:
        return Resultado(False, veredicto.motivo)

    if servicio == "ollama":
        return _arrancar_ollama({})

    argv, v2 = allowlist.comando("launchctl_kickstart", servicio)
    if argv is None:
        return Resultado(False, v2.motivo)
    ok, salida = _correr(argv, timeout=30)
    return Resultado(ok=ok, comandos=[" ".join(argv)],
                     detalle=(f"{servicio} reiniciado" if ok
                              else f"no pude reiniciarlo: {salida}"))


registrar(Reparacion(
    id="reiniciar_servicio",
    descripcion="Reiniciar un LaunchAgent de Nova",
    riesgo=MEDIUM, ejecutar=_reiniciar_servicio, parametros=("servicio",)))


# ══════════════════════════════════════════════════════════════════════
#  Reparaciones declaradas pero SIN implementación automática
# ══════════════════════════════════════════════════════════════════════
#
# Existen para que el diagnóstico pueda nombrarlas y el sistema explique por
# qué no las hace, en vez de callarse. Una reparación que el sistema no debe
# ejecutar tiene que ser visible, no ausente.

def _no_automatico(mensaje: str):
    def _fn(params: dict) -> Resultado:
        return Resultado(False, mensaje)
    return _fn


for _id, _desc, _msg in [
    ("restaurar_db_desde_backup",
     "Restaurar nova.db desde un backup",
     "La base de datos no se repara automáticamente: hay que pararla, "
     "comprobar la copia y restaurarla a mano."),
    ("restaurar_memoria_desde_backup",
     "Restaurar long_term.json",
     "La memoria de Nova está fuera del alcance del reparador por decisión "
     "explícita. Hay backups en memory/*.bak.json."),
    ("restaurar_archivo_desde_backup",
     "Restaurar un archivo crítico de código",
     "El código fuente no está en la allowlist: restaurarlo lo hace una "
     "persona, con git delante."),
    ("reparar_dependencias",
     "Reinstalar el entorno entero",
     "Reinstalar dependencias en bloque puede dejar a Nova sin arrancar. "
     "Usa instalar_dependencia con el paquete concreto."),
    ("reiniciar_nova",
     "Reiniciar la propia Nova",
     "Reiniciar a Nova siempre lo confirma una persona."),
    ("reiniciar_red",
     "Reiniciar la conexión de red",
     "Tocar la red del Mac queda fuera del proyecto de Nova."),
    ("cerrar_procesos_pesados",
     "Cerrar procesos que consumen CPU",
     "Cerrar procesos ajenos a Nova exige autorización humana."),
    ("cerrar_instancias_duplicadas",
     "Cerrar instancias duplicadas de Nova",
     "Cerrar una instancia de Nova siempre lo confirma una persona."),
    ("revisar_logs",
     "Revisar los logs a fondo",
     "No es una reparación: mira el diagnóstico y los logs."),
]:
    registrar(Reparacion(id=_id, descripcion=_desc, riesgo=HIGH,
                         ejecutar=_no_automatico(_msg),
                         siempre_confirmar=True))


def resumen() -> str:
    lineas = ["CATÁLOGO DE REPARACIONES", ""]
    for riesgo in (LOW, MEDIUM, HIGH):
        entradas = [r for r in _CATALOGO.values() if r.riesgo == riesgo]
        if not entradas:
            continue
        lineas.append(f"[{riesgo}]")
        for r in sorted(entradas, key=lambda x: x.id):
            marca = " (siempre confirma)" if r.siempre_confirmar else ""
            lineas.append(f"  {r.id:<32} {r.descripcion}{marca}")
        lineas.append("")
    return "\n".join(lineas).rstrip()
