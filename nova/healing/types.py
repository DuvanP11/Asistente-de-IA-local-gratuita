"""Vocabulario común del self-healing.

Está aparte para que `probes.py`, `diagnosis.py` y el catálogo de
reparaciones puedan hablar entre ellos sin importarse en círculo.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

# ── Estado de una sonda ───────────────────────────────────────────────
OK       = "OK"
WARN     = "WARNING"
CRIT     = "CRITICAL"
UNKNOWN  = "UNKNOWN"

# ── Estado general del sistema (§1 del pliego) ────────────────────────
HEALTHY  = "HEALTHY"
DEGRADED = "DEGRADED"
WARNING  = "WARNING"
CRITICAL = "CRITICAL"

# Cuánto vale cada estado al calcular el score. UNKNOWN no es 0 a
# propósito: que una sonda no pueda medir no es lo mismo que medir mal, y
# tratarlo como fallo haría que un Flux sin Blender pareciera enfermo.
_VALOR = {OK: 1.0, WARN: 0.5, CRIT: 0.0, UNKNOWN: 0.75}

# ── Riesgo de una reparación (§8) ─────────────────────────────────────
LOW      = "LOW"
MEDIUM   = "MEDIUM"
HIGH     = "HIGH"
CRITICAL_RISK = "CRITICAL"

_ORDEN_RIESGO = [LOW, MEDIUM, HIGH, CRITICAL_RISK]


def riesgo_permitido(riesgo: str, maximo: str) -> bool:
    """True si `riesgo` no supera a `maximo`. Desconocido = no permitido."""
    try:
        return _ORDEN_RIESGO.index(riesgo) <= _ORDEN_RIESGO.index(maximo)
    except ValueError:
        return False


@dataclass
class Check:
    """El resultado de una sonda."""

    name: str
    area: str
    estado: str = UNKNOWN
    detalle: str = ""
    valor: Any = None
    peso: float = 1.0
    duracion_ms: float = 0.0
    error: str = ""
    # Pistas para el diagnóstico: qué reparaciones podrían aplicar.
    sugerencias: list[str] = field(default_factory=list)

    @property
    def sano(self) -> bool:
        return self.estado in (OK, UNKNOWN)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "area": self.area, "estado": self.estado,
            "detalle": self.detalle, "valor": self.valor, "peso": self.peso,
            "duracion_ms": round(self.duracion_ms, 1), "error": self.error,
            "sugerencias": list(self.sugerencias),
        }


@dataclass
class HealthReport:
    """Una foto completa del estado de Flux."""

    checks: list[Check] = field(default_factory=list)
    ts: float = field(default_factory=time.time)
    duracion_ms: float = 0.0
    parcial: bool = False        # True si se saltaron sondas caras

    # ── Score ─────────────────────────────────────────────────────────
    @property
    def score(self) -> int:
        """0–100, media ponderada. Sin sondas, 100: nada que reprochar."""
        considerados = [c for c in self.checks if c.peso > 0]
        if not considerados:
            return 100
        total = sum(c.peso for c in considerados)
        suma = sum(_VALOR.get(c.estado, 0.75) * c.peso for c in considerados)
        return int(round(100 * suma / total)) if total else 100

    @property
    def estado(self) -> str:
        """Estado general.

        Un CRITICAL en una sonda de peso alto manda sobre el score: Flux
        puede tener el 90% de las cosas bien y aun así no poder pensar
        porque el modelo no responde. La media escondería justo eso.
        """
        criticos = [c for c in self.checks if c.estado == CRIT]
        if any(c.peso >= 2.0 for c in criticos):
            return CRITICAL
        s = self.score
        if criticos and s >= 75:
            return WARNING          # algo roto, aunque el resto compense
        if s >= 90:
            return HEALTHY
        if s >= 75:
            return DEGRADED
        if s >= 50:
            return WARNING
        return CRITICAL

    # ── Consultas ─────────────────────────────────────────────────────
    def get(self, name: str) -> Check | None:
        for c in self.checks:
            if c.name == name:
                return c
        return None

    def problemas(self) -> list[Check]:
        """Sondas mal, las más graves y pesadas primero."""
        malas = [c for c in self.checks if c.estado in (WARN, CRIT)]
        return sorted(malas, key=lambda c: (c.estado != CRIT, -c.peso, c.name))

    def por_area(self) -> dict[str, list[Check]]:
        areas: dict[str, list[Check]] = {}
        for c in self.checks:
            areas.setdefault(c.area, []).append(c)
        return areas

    def to_dict(self) -> dict:
        return {
            "ts": self.ts, "score": self.score, "estado": self.estado,
            "duracion_ms": round(self.duracion_ms, 1), "parcial": self.parcial,
            "checks": [c.to_dict() for c in self.checks],
            "problemas": [c.name for c in self.problemas()],
        }
