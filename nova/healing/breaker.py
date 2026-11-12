"""Circuit breaker: el freno que impide que Nova se repare hasta romperse.

Un sistema que repara y verifica sin límite tiene un modo de fallo propio:
el bucle. Repara, empeora, revierte, vuelve a diagnosticar lo mismo, repara
otra vez. Cada vuelta parece razonable por separado y el conjunto es una
máquina de destruir un sábado por la noche.

Cuatro contadores, cualquiera de ellos abre el circuito:

* intentos por incidente (MAX_REPAIR_ATTEMPTS)
* rollbacks acumulados (MAX_ROLLBACKS)
* veces que vuelve el mismo error tras darlo por resuelto (MAX_SAME_ERROR)
* fallos consecutivos de cualquier reparación

**El estado va a kv_state, no a memoria.** Si Nova se reinicia —o la reinicia
una reparación— los contadores en RAM volverían a cero justo cuando más
falta hacen, y el bucle empezaría de nuevo con la cuenta limpia. Reiniciar
no cura el problema; un contador que se olvida hace creer que sí.

Una vez abierto, **no se cierra solo**. No hay temporizador de recuperación a
propósito: si el sistema llegó al límite es que hay algo que una persona
tiene que mirar, y un breaker que se rearma solo a los diez minutos
convierte el freno en una pausa.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")

_CLAVE = "healing_breaker"


@dataclass
class Estado:
    abierto: bool = False
    motivo: str = ""
    desde: float = 0.0
    intentos: dict[str, int] = field(default_factory=dict)
    rollbacks: int = 0
    fallos_consecutivos: int = 0
    reincidencias: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "abierto": self.abierto, "motivo": self.motivo,
            "desde": self.desde, "intentos": dict(self.intentos),
            "rollbacks": self.rollbacks,
            "fallos_consecutivos": self.fallos_consecutivos,
            "reincidencias": dict(self.reincidencias),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Estado":
        return cls(
            abierto=bool(d.get("abierto")), motivo=str(d.get("motivo", "")),
            desde=float(d.get("desde") or 0.0),
            intentos={k: int(v) for k, v in (d.get("intentos") or {}).items()},
            rollbacks=int(d.get("rollbacks") or 0),
            fallos_consecutivos=int(d.get("fallos_consecutivos") or 0),
            reincidencias={k: int(v)
                           for k, v in (d.get("reincidencias") or {}).items()})


class CircuitBreaker:
    def __init__(self):
        self._lock = threading.RLock()
        self._estado = self._cargar()

    # ── Persistencia ──────────────────────────────────────────────────

    def _cargar(self) -> Estado:
        try:
            from nova.api.facade import get_nova
            guardado = get_nova().state.get(_CLAVE)
            if isinstance(guardado, dict):
                return Estado.from_dict(guardado)
        except Exception as exc:
            _log.debug("estado del breaker no recuperado: %r", exc)
        return Estado()

    def _guardar(self) -> None:
        try:
            from nova.api.facade import get_nova
            get_nova().state.set(_CLAVE, self._estado.to_dict(), important=True)
        except Exception as exc:
            _log.debug("estado del breaker no guardado: %r", exc)

    # ── Límites ───────────────────────────────────────────────────────

    @property
    def _limites(self) -> dict[str, int]:
        try:
            from nova.settings import get_settings
            s = get_settings()
            return {
                "intentos": int(s.self_healing_max_repair_attempts),
                "rollbacks": int(s.self_healing_max_rollbacks),
                "mismo_error": int(s.self_healing_max_same_error),
            }
        except Exception:
            return {"intentos": 3, "rollbacks": 2, "mismo_error": 3}

    # ── Consulta ──────────────────────────────────────────────────────

    @property
    def abierto(self) -> bool:
        with self._lock:
            return self._estado.abierto

    @property
    def estado(self) -> Estado:
        with self._lock:
            return self._estado

    def puede_reparar(self, firma: str) -> tuple[bool, str]:
        """¿Se autoriza intentar una reparación de este incidente?"""
        with self._lock:
            e = self._estado
            if e.abierto:
                return False, f"SELF_HEALING_DISABLED — {e.motivo}"

            limites = self._limites
            intentos = e.intentos.get(firma, 0)
            if intentos >= limites["intentos"]:
                self._abrir(f"{intentos} intentos sobre el mismo incidente "
                            f"({firma[:8]}) sin resolverlo")
                return False, f"SELF_HEALING_STOPPED — {self._estado.motivo}"

            return True, f"intento {intentos + 1} de {limites['intentos']}"

    # ── Registro de sucesos ───────────────────────────────────────────

    def registrar_intento(self, firma: str) -> int:
        with self._lock:
            self._estado.intentos[firma] = self._estado.intentos.get(firma, 0) + 1
            self._guardar()
            return self._estado.intentos[firma]

    def registrar_exito(self, firma: str) -> None:
        """Una reparación que funcionó limpia la cuenta de ese incidente."""
        with self._lock:
            self._estado.intentos.pop(firma, None)
            self._estado.fallos_consecutivos = 0
            self._guardar()

    def registrar_fallo(self, firma: str) -> None:
        with self._lock:
            self._estado.fallos_consecutivos += 1
            limite = self._limites["intentos"]
            if self._estado.fallos_consecutivos >= limite * 2:
                self._abrir(f"{self._estado.fallos_consecutivos} reparaciones "
                            f"seguidas fallaron")
            self._guardar()

    def registrar_rollback(self, firma: str) -> None:
        with self._lock:
            self._estado.rollbacks += 1
            if self._estado.rollbacks >= self._limites["rollbacks"]:
                self._abrir(f"{self._estado.rollbacks} rollbacks acumulados: "
                            f"las reparaciones están empeorando el sistema")
            self._guardar()

    def registrar_reincidencia(self, firma: str) -> None:
        """El mismo error volvió después de darlo por resuelto."""
        with self._lock:
            n = self._estado.reincidencias.get(firma, 0) + 1
            self._estado.reincidencias[firma] = n
            if n >= self._limites["mismo_error"]:
                self._abrir(f"el incidente {firma[:8]} ha vuelto {n} veces "
                            f"tras darlo por reparado")
            self._guardar()

    # ── Apertura y rearme ─────────────────────────────────────────────

    def _abrir(self, motivo: str) -> None:
        if self._estado.abierto:
            return
        self._estado.abierto = True
        self._estado.motivo = motivo
        self._estado.desde = time.time()
        _log.error("SELF_HEALING_DISABLED: %s", motivo)
        try:
            from nova.healing import audit
            audit.registrar("breaker", detected_problem=motivo,
                            result="SELF_HEALING_DISABLED",
                            notes=self._estado.to_dict())
        except Exception:
            pass

    def abrir(self, motivo: str = "parada manual") -> None:
        with self._lock:
            self._abrir(motivo)
            self._guardar()

    def rearmar(self, quien: str = "manual") -> str:
        """Vuelve a cerrar el circuito. Solo lo hace una persona."""
        with self._lock:
            estaba = self._estado.abierto
            motivo = self._estado.motivo
            self._estado = Estado()
            self._guardar()
        _log.info("circuit breaker rearmado por %s", quien)
        try:
            from nova.healing import audit
            audit.registrar("breaker", executed_action="rearmar",
                            result="ok", notes=f"por {quien}; venía de: {motivo}")
        except Exception:
            pass
        return (f"Circuit breaker rearmado. Venía abierto por: {motivo}"
                if estaba else "El circuit breaker ya estaba cerrado.")

    # ── Informe ───────────────────────────────────────────────────────

    def informe(self) -> str:
        with self._lock:
            e = self._estado
            limites = self._limites
        if not e.abierto:
            lineas = ["SELF-HEALING: activo"]
        else:
            edad = (time.time() - e.desde) / 60
            lineas = [
                "╔" + "═" * 52 + "╗",
                "║  SELF_HEALING_DISABLED" + " " * 29 + "║",
                "╚" + "═" * 52 + "╝",
                "",
                f"Motivo: {e.motivo}",
                f"Desde: hace {int(edad)} minutos",
                "",
                "Nova no volverá a intentar reparaciones automáticas hasta",
                "que una persona revise qué está pasando y lo rearme.",
                "",
            ]
        lineas.append(f"Intentos por incidente (tope {limites['intentos']}):")
        if e.intentos:
            for firma, n in sorted(e.intentos.items(), key=lambda x: -x[1]):
                lineas.append(f"  {firma[:12]} … {n}")
        else:
            lineas.append("  ninguno")
        lineas.append(f"Rollbacks: {e.rollbacks} de {limites['rollbacks']}")
        lineas.append(f"Fallos seguidos: {e.fallos_consecutivos}")
        if e.reincidencias:
            lineas.append(f"Reincidencias (tope {limites['mismo_error']}):")
            for firma, n in e.reincidencias.items():
                lineas.append(f"  {firma[:12]} … {n}")
        return "\n".join(lineas)


_breaker: CircuitBreaker | None = None
_breaker_lock = threading.Lock()


def get_breaker() -> CircuitBreaker:
    global _breaker
    if _breaker is not None:
        return _breaker
    with _breaker_lock:
        if _breaker is None:
            _breaker = CircuitBreaker()
    return _breaker
