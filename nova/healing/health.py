"""Health Monitor: la foto del estado de Nova, y la memoria de las fotos.

Dos decisiones que no se ven leyendo la lista de sondas:

**Las sondas corren en paralelo con fecha límite.** Veintitrés sondas en
serie, con las de red esperando su timeout, pasan de diez segundos. El
monitor vive dentro del proceso de Nova; diez segundos de sondas son diez
segundos que Nova no dedica a escuchar. Se lanzan en un pool y lo que no
llega a tiempo se marca UNKNOWN, que es exactamente lo que es: no medido.

**Un problema no existe hasta que se repite.** Un pico de CPU, un DNS que
tarda, un `ollama` recién arrancado: si el monitor tratara cada lectura mala
como una avería, el sistema de reparación pasaría el día reparando ruido.
Una sonda tiene que fallar `histeresis` veces seguidas para contar como
problema confirmado. Es la diferencia entre un monitor y una alarma rota.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

from nova.healing import probes
from nova.healing.types import (CRIT, Check, HealthReport, UNKNOWN, WARN)
from nova.logging_setup import get_logger

_log = get_logger("app")

_CLAVE_ESTADO = "healing_rachas"


class HealthMonitor:
    """Mide el estado de Nova y recuerda cómo venía."""

    def __init__(self, histeresis: int = 2, historial: int = 20):
        self.histeresis = max(1, int(histeresis))
        self._historial: deque[HealthReport] = deque(maxlen=max(2, historial))
        self._rachas: dict[str, int] = {}
        self._lock = threading.RLock()
        self._ultimo: HealthReport | None = None
        self._cargar_rachas()

    # ── Persistencia de las rachas ────────────────────────────────────
    #
    # Van a kv_state y no a memoria del proceso: si Nova se reinicia por un
    # fallo, la cuenta de fallos consecutivos es justo lo que no se puede
    # perder. Reiniciar no cura el problema, y un contador a cero haría
    # creer que sí.

    def _cargar_rachas(self) -> None:
        try:
            from nova.api.facade import get_nova
            guardado = get_nova().state.get(_CLAVE_ESTADO)
            if isinstance(guardado, dict):
                self._rachas = {k: int(v) for k, v in guardado.items()}
        except Exception as exc:
            _log.debug("rachas no recuperadas: %r", exc)

    def _guardar_rachas(self) -> None:
        try:
            from nova.api.facade import get_nova
            get_nova().state.set(_CLAVE_ESTADO, dict(self._rachas))
        except Exception as exc:
            _log.debug("rachas no guardadas: %r", exc)

    # ── Medición ──────────────────────────────────────────────────────

    def check(self, *, rapido: bool = False, deadline: float = 12.0,
              paralelo: bool = True) -> HealthReport:
        """Corre las sondas y devuelve el informe.

        `rapido` salta las sondas caras (red y modelo). Sirve para el
        chequeo que precede a una reparación, donde importa la latencia.
        """
        inicio = time.perf_counter()
        lista = probes.sondas(incluir_caras=not rapido)
        checks: list[Check] = []

        if paralelo and len(lista) > 1:
            checks = self._en_paralelo(lista, deadline)
        else:
            for s in lista:
                checks.append(probes.ejecutar(s))

        informe = HealthReport(
            checks=checks,
            duracion_ms=(time.perf_counter() - inicio) * 1000,
            parcial=rapido,
        )
        self._registrar(informe)
        return informe

    def _en_paralelo(self, lista: list, deadline: float) -> list[Check]:
        checks: list[Check] = []
        with ThreadPoolExecutor(max_workers=8,
                                thread_name_prefix="nova-health") as pool:
            futuros = {pool.submit(probes.ejecutar, s): s for s in lista}
            hechos, pendientes = wait(futuros, timeout=deadline)
            for fut in hechos:
                try:
                    checks.append(fut.result())
                except Exception as exc:
                    s = futuros[fut]
                    checks.append(Check(name=s.name, area=s.area, peso=s.peso,
                                        estado=UNKNOWN, error=repr(exc)))
            for fut in pendientes:
                # No se cancelan: son de solo lectura y terminarán solas.
                # Lo que no se hace es esperarlas.
                s = futuros[fut]
                checks.append(Check(name=s.name, area=s.area, peso=s.peso,
                                    estado=UNKNOWN,
                                    detalle=f"no respondió en {deadline:.0f}s",
                                    error="timeout"))
        checks.sort(key=lambda c: c.name)
        return checks

    # ── Historial e histéresis ────────────────────────────────────────

    def _registrar(self, informe: HealthReport) -> None:
        with self._lock:
            self._historial.append(informe)
            self._ultimo = informe
            for c in informe.checks:
                if c.estado in (WARN, CRIT):
                    self._rachas[c.name] = self._rachas.get(c.name, 0) + 1
                elif c.name in self._rachas:
                    # Una sola lectura buena limpia la racha: para dar un
                    # problema por resuelto no hace falta insistir, y así
                    # una reparación que funciona se nota de inmediato.
                    del self._rachas[c.name]
            self._guardar_rachas()

    def racha(self, name: str) -> int:
        """Cuántas veces seguidas lleva mal esta sonda."""
        with self._lock:
            return self._rachas.get(name, 0)

    def problemas_confirmados(self, informe: HealthReport | None = None
                              ) -> list[Check]:
        """Problemas que se han repetido lo bastante como para creerlos."""
        informe = informe or self._ultimo
        if informe is None:
            return []
        return [c for c in informe.problemas()
                if self.racha(c.name) >= self.histeresis]

    @property
    def ultimo(self) -> HealthReport | None:
        return self._ultimo

    @property
    def historial(self) -> list[HealthReport]:
        with self._lock:
            return list(self._historial)

    def tendencia(self) -> str:
        """`mejor`, `peor` o `igual` respecto al informe anterior."""
        with self._lock:
            if len(self._historial) < 2:
                return "igual"
            antes, ahora = self._historial[-2].score, self._historial[-1].score
        if ahora > antes + 2:
            return "mejor"
        if ahora < antes - 2:
            return "peor"
        return "igual"

    # ── Salida legible ────────────────────────────────────────────────

    def resumen(self, informe: HealthReport | None = None) -> str:
        """El texto de `/health`. Pensado para leerse en voz alta."""
        informe = informe or self._ultimo or self.check()
        lineas = [
            f"SYSTEM HEALTH: {informe.score}%  ({informe.estado})",
            "",
        ]
        iconos = {"OK": "✓", WARN: "!", CRIT: "✗", UNKNOWN: "·"}
        for area, checks in informe.por_area().items():
            peor = min(checks, key=lambda c: {"OK": 3, UNKNOWN: 2,
                                              WARN: 1, CRIT: 0}[c.estado])
            lineas.append(f"{iconos[peor.estado]} {area.upper():<10} "
                          f"{peor.detalle if peor.estado != 'OK' else 'sin novedad'}")

        problemas = self.problemas_confirmados(informe)
        if problemas:
            lineas.append("")
            lineas.append("Problemas confirmados:")
            for c in problemas:
                lineas.append(f"  [{c.estado}] {c.name}: {c.detalle} "
                              f"(x{self.racha(c.name)})")
        else:
            sospechas = informe.problemas()
            if sospechas:
                lineas.append("")
                lineas.append(f"{len(sospechas)} aviso(s) sin confirmar "
                              f"(hacen falta {self.histeresis} lecturas malas "
                              f"seguidas).")

        lineas.append("")
        lineas.append(f"{len(informe.checks)} sondas en "
                      f"{informe.duracion_ms:.0f} ms · tendencia: {self.tendencia()}")
        return "\n".join(lineas)

    def to_dict(self) -> dict[str, Any]:
        informe = self._ultimo
        return {
            "informe": informe.to_dict() if informe else None,
            "rachas": dict(self._rachas),
            "histeresis": self.histeresis,
            "tendencia": self.tendencia(),
            "confirmados": [c.name for c in self.problemas_confirmados()],
        }


# ── Singleton ─────────────────────────────────────────────────────────

_monitor: HealthMonitor | None = None
_monitor_lock = threading.Lock()


def get_monitor() -> HealthMonitor:
    global _monitor
    if _monitor is not None:
        return _monitor
    with _monitor_lock:
        if _monitor is None:
            try:
                from nova.settings import get_settings
                h = get_settings().self_healing_histeresis
            except Exception:
                h = 2
            _monitor = HealthMonitor(histeresis=h)
    return _monitor
