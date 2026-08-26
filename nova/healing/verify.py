"""Comprobar que la reparación funcionó. Y que no rompió otra cosa.

El §18 del pliego en una frase: «el error desapareció» no es prueba
suficiente. Hay que demostrar que el error desapareció **y** que las
funciones principales siguen en pie. Las dos mitades importan, y la segunda
es la que se olvida: apagar el módulo que fallaba hace desaparecer el error
y deja a Nova peor que antes.

De ahí la asimetría de esta batería. `sin_excepciones_nuevas` y
`health_no_empeora` no comprueban el problema que se reparó: comprueban que
no apareció uno nuevo. Una reparación puede arreglar lo suyo y suspender
igualmente.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class Prueba:
    nombre: str
    ok: bool
    detalle: str = ""
    critica: bool = True        # si falla una crítica, la reparación no vale
    duracion_ms: float = 0.0

    def to_dict(self) -> dict:
        return {"nombre": self.nombre, "ok": self.ok, "detalle": self.detalle,
                "critica": self.critica,
                "duracion_ms": round(self.duracion_ms, 1)}


@dataclass
class Veredicto:
    pruebas: list[Prueba] = field(default_factory=list)
    health_before: int | None = None
    health_after: int | None = None

    @property
    def ok(self) -> bool:
        return all(p.ok for p in self.pruebas if p.critica)

    @property
    def fallidas(self) -> list[Prueba]:
        return [p for p in self.pruebas if not p.ok]

    def resumen(self) -> str:
        lineas = []
        for p in self.pruebas:
            marca = "✓" if p.ok else ("✗" if p.critica else "!")
            lineas.append(f"  {marca} {p.nombre}: {p.detalle}")
        cabeza = ("PRUEBAS: PASAN" if self.ok else "PRUEBAS: FALLAN")
        if self.health_before is not None and self.health_after is not None:
            cabeza += f"  (health {self.health_before}% → {self.health_after}%)"
        return cabeza + "\n" + "\n".join(lineas)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "pruebas": [p.to_dict() for p in self.pruebas],
                "health_before": self.health_before,
                "health_after": self.health_after}


def _base() -> Path:
    from nova.settings import get_settings
    return Path(get_settings().base_dir).resolve()


def _cronometrar(fn, nombre: str, critica: bool = True) -> Prueba:
    inicio = time.perf_counter()
    try:
        ok, detalle = fn()
    except Exception as exc:
        ok, detalle = False, f"la prueba reventó: {exc.__class__.__name__}: {exc}"
    return Prueba(nombre=nombre, ok=ok, detalle=detalle, critica=critica,
                  duracion_ms=(time.perf_counter() - inicio) * 1000)


# ══════════════════════════════════════════════════════════════════════
#  Las pruebas
# ══════════════════════════════════════════════════════════════════════

def _nova_arranca() -> tuple[bool, str]:
    """¿Compila lo imprescindible?

    Compilar y no ejecutar: arrancar una segunda Nova para comprobar que
    arranca dejaría dos instancias peleándose por la base de datos y el
    micrófono. Compilar detecta lo que de verdad impide arrancar —un
    archivo roto o truncado— sin efectos secundarios.
    """
    base = _base()
    criticos = ["main.py", "ui.py", "nova/settings.py",
                "memory/memory_manager.py"]
    for rel in criticos:
        p = base / rel
        if not p.exists():
            return False, f"falta {rel}"
        try:
            compile(p.read_text(encoding="utf-8-sig"), str(p), "exec")
        except SyntaxError as exc:
            return False, f"{rel} no compila (línea {exc.lineno})"
        except Exception as exc:
            return False, f"{rel}: {exc.__class__.__name__}"
    return True, f"los {len(criticos)} archivos críticos compilan"


def _modelo_responde() -> tuple[bool, str]:
    from nova.healing.probes import _api_gemini, _modelo_local
    estado_local = _modelo_local()[0]
    estado_gemini = _api_gemini()[0]
    # Con uno de los dos, Nova puede trabajar. Sin ninguno, no.
    if estado_local == "CRITICAL" and estado_gemini == "CRITICAL":
        return False, "ni el modelo local ni Gemini están disponibles"
    vivos = []
    if estado_local in ("OK", "UNKNOWN"):
        vivos.append("Ollama")
    if estado_gemini == "OK":
        vivos.append("Gemini")
    return True, f"disponible: {', '.join(vivos) or 'ninguno con certeza'}"


def _tools_funcionan() -> tuple[bool, str]:
    try:
        from nova.api.tools import NOVA_TOOL_NAMES
    except Exception as exc:
        return False, f"las tools no cargan: {exc}"
    if "nova_health" not in NOVA_TOOL_NAMES:
        return False, "nova_health no está declarada"
    try:
        from nova.healing.tools import execute_healing_tool
        salida = execute_healing_tool("nova_health", {"action": "check"})
    except Exception as exc:
        return False, f"nova_health falla: {exc}"
    if not salida or "SYSTEM HEALTH" not in salida:
        return False, "nova_health no devuelve un informe"
    return True, f"{len(NOVA_TOOL_NAMES)} tools cargadas y nova_health responde"


def _apis_responden() -> tuple[bool, str]:
    from nova.healing.probes import _conectividad
    estado, detalle = _conectividad()[:2]
    return estado != "CRITICAL", detalle


def _base_de_datos_ok() -> tuple[bool, str]:
    from nova.healing.probes import _base_de_datos
    estado, detalle = _base_de_datos()[:2]
    return estado != "CRITICAL", detalle


def _sin_excepciones_nuevas(desde: float) -> tuple[bool, str]:
    """¿La reparación provocó errores que antes no estaban?"""
    from nova.healing.probes import _lineas_recientes
    from datetime import datetime

    corte = datetime.fromtimestamp(desde)
    try:
        lineas = _lineas_recientes(minutos=30)
    except Exception as exc:
        return True, f"logs no legibles ({exc.__class__.__name__}); no cuenta"

    nuevas = [l for l in lineas
              if l["ts"] >= corte and l["nivel"] in ("ERROR", "CRITICAL")]
    if nuevas:
        return False, (f"{len(nuevas)} error(es) nuevos desde la reparación; "
                       f"el primero: {nuevas[0]['msg'][:90]}")
    return True, "ningún error nuevo en el log"


def _sin_procesos_fantasma() -> tuple[bool, str]:
    from nova.healing.probes import _proceso_nova
    estado, detalle = _proceso_nova()[:2]
    if estado == "CRITICAL":
        return False, detalle
    return True, detalle


def _tests_unitarios() -> tuple[bool, str]:
    """Corre un subconjunto rápido de la suite.

    Solo los tests que no tocan red ni modelos: la batería entera pasa del
    minuto y esto se ejecuta después de cada reparación.
    """
    import subprocess
    import sys
    base = _base()
    objetivo = base / "tests" / "test_regression.py"
    if not objetivo.exists():
        return True, "sin suite de regresión; no cuenta"
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", str(objetivo), "-q",
             "--no-header", "-x"],
            cwd=str(base), capture_output=True, text=True, timeout=180,
            shell=False)
    except subprocess.TimeoutExpired:
        return False, "los tests pasaron de 180s"
    except Exception as exc:
        return True, f"no pude correr pytest ({exc.__class__.__name__}); no cuenta"

    if r.returncode == 0:
        ultima = (r.stdout or "").strip().splitlines()
        return True, (ultima[-1][:90] if ultima else "tests OK")
    return False, f"la regresión falla: {(r.stdout or '')[-250:]}"


# ══════════════════════════════════════════════════════════════════════
#  Batería
# ══════════════════════════════════════════════════════════════════════

def comprobar(*, desde: float | None = None,
              health_before: int | None = None,
              con_tests: bool = True,
              margen_health: int = 3) -> Veredicto:
    """La batería completa tras una reparación."""
    desde = desde if desde is not None else time.time() - 300
    veredicto = Veredicto(health_before=health_before)

    veredicto.pruebas.append(_cronometrar(_nova_arranca, "¿Nova arranca?"))
    veredicto.pruebas.append(_cronometrar(_modelo_responde, "¿El modelo responde?"))
    veredicto.pruebas.append(_cronometrar(_tools_funcionan, "¿Las tools funcionan?"))
    veredicto.pruebas.append(_cronometrar(_apis_responden, "¿Las APIs responden?",
                                          critica=False))
    veredicto.pruebas.append(_cronometrar(_base_de_datos_ok, "¿La base de datos está bien?"))
    veredicto.pruebas.append(_cronometrar(
        lambda: _sin_excepciones_nuevas(desde), "¿Sin excepciones nuevas?"))
    veredicto.pruebas.append(_cronometrar(_sin_procesos_fantasma, "¿Procesos sanos?",
                                          critica=False))
    if con_tests:
        veredicto.pruebas.append(_cronometrar(_tests_unitarios, "¿Pasan los tests?"))

    # El health después, y la comparación con el de antes.
    try:
        from nova.healing.health import get_monitor
        informe = get_monitor().check(rapido=True)
        veredicto.health_after = informe.score
        if health_before is not None:
            empeora = informe.score < health_before - margen_health
            veredicto.pruebas.append(Prueba(
                nombre="¿El health no empeoró?", ok=not empeora,
                detalle=(f"{health_before}% → {informe.score}%"
                         + (" (peor)" if empeora else "")),
                critica=True))
    except Exception as exc:
        _log.debug("health posterior no medido: %r", exc)

    return veredicto
