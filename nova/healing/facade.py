"""La puerta única del self-healing.

Todo lo que Nova, el dashboard o `main.py` necesitan pasa por aquí. El resto
del paquete es privado: si mañana el diagnóstico deja de ser una tabla de
reglas y pasa a ser otra cosa, esta clase no cambia.

Fase 1 y 2: mide y diagnostica. Las reparaciones se declaran en el catálogo
pero todavía no se ejecutan — `reparar()` existe para que la forma de la API
no cambie cuando lleguen, y hoy devuelve por qué no hace nada.
"""

from __future__ import annotations

import threading
from typing import Any

from nova.healing import audit
from nova.healing.diagnosis import Diagnosis, get_diagnostic_agent
from nova.healing.health import get_monitor
from nova.healing.types import HealthReport
from nova.logging_setup import get_logger

_log = get_logger("app")


class SelfHealing:
    """Monitoriza, diagnostica y (más adelante) repara."""

    def __init__(self):
        self._lock = threading.RLock()
        self._ultimo_diagnostico: list[Diagnosis] = []

    # ── Configuración ─────────────────────────────────────────────────

    @property
    def settings(self):
        from nova.settings import get_settings
        return get_settings()

    @property
    def activo(self) -> bool:
        return bool(self.settings.enable_self_healing)

    # ── Salud ─────────────────────────────────────────────────────────

    def health(self, *, rapido: bool = False, auditar: bool = True
               ) -> HealthReport:
        monitor = get_monitor()
        informe = monitor.check(rapido=rapido)
        if auditar:
            # Solo se audita lo que merece leerse después. Un HEALTHY cada
            # cinco minutos llenaría el archivo de nada.
            confirmados = monitor.problemas_confirmados(informe)
            if confirmados or informe.estado != "HEALTHY":
                audit.registrar(
                    "health",
                    detected_problem=[c.name for c in confirmados] or None,
                    health_before=informe.score,
                    result=informe.estado,
                    notes=f"{len(informe.checks)} sondas, "
                          f"{len(informe.problemas())} con avisos")
        return informe

    def health_texto(self) -> str:
        """Lo que responde `/health`."""
        if not self.activo:
            return "El self-healing está desactivado (SELF_HEALING_ENABLED=false)."
        informe = self.health()
        texto = get_monitor().resumen(informe)

        diagnosticos = self.diagnosticar(informe, auditar=False)
        accionables = [d for d in diagnosticos if not d.benigno]
        if accionables:
            d = accionables[0]
            texto += "\n\nDetected issue:\n  " + d.problema
            texto += "\n\nSuggested repair:\n  " + (
                d.reparacion or "ninguna automática, hace falta una persona")
            texto += f"\n\nRisk:\n  {d.riesgo}   (confianza {d.confianza_pct}%)"
        return texto

    # ── Diagnóstico ───────────────────────────────────────────────────

    def diagnosticar(self, informe: HealthReport | None = None,
                     *, solo_confirmados: bool = True,
                     auditar: bool = True) -> list[Diagnosis]:
        if not self.activo:
            return []
        diagnosticos = get_diagnostic_agent().diagnosticar(
            informe, solo_confirmados=solo_confirmados)
        with self._lock:
            self._ultimo_diagnostico = diagnosticos

        if auditar and diagnosticos:
            from nova.healing import ledger
            for d in diagnosticos:
                if d.benigno:
                    continue
                try:
                    inc = ledger.registrar_incidente(
                        d.firma, d.problema, sintomas="\n".join(d.evidencia[:5]),
                        causa_raiz=d.causa)
                    d.veces = max(d.veces, inc.veces)
                except Exception as exc:
                    _log.debug("no pude anotar el incidente: %r", exc)
            principal = diagnosticos[0]
            audit.registrar(
                "diagnosis",
                detected_problem=principal.problema,
                diagnosis=principal.causa,
                confidence=principal.confianza,
                risk=principal.riesgo,
                proposed_action=principal.reparacion or None,
                health_before=(informe or get_monitor().ultimo).score
                if (informe or get_monitor().ultimo) else None,
                notes=f"{len(diagnosticos)} hipótesis")
        return diagnosticos

    def diagnostico_texto(self) -> str:
        """Lo que responde `/diagnose`."""
        if not self.activo:
            return "El self-healing está desactivado."
        return get_diagnostic_agent().resumen(self.diagnosticar())

    # ── Reparación (fases posteriores) ────────────────────────────────

    def reparar(self, firma: str = "", *, confirmado: bool = False) -> str:
        """Todavía no. Existe para no cambiar la API cuando llegue."""
        return ("Las reparaciones automáticas aún no están activadas en esta "
                "versión: por ahora Nova mide y diagnostica. Usa /diagnose "
                "para ver qué propone y aplícalo tú.")

    # ── Estado agregado ───────────────────────────────────────────────

    def estado(self) -> dict[str, Any]:
        """Lo que consume el dashboard."""
        from nova.healing import ledger
        monitor = get_monitor()
        informe = monitor.ultimo
        with self._lock:
            diagnosticos = list(self._ultimo_diagnostico)
        try:
            stats_ledger = ledger.stats()
        except Exception:
            stats_ledger = {}
        return {
            "activo": self.activo,
            "auto_repair": bool(self.settings.self_healing_auto_repair),
            "max_riesgo": self.settings.self_healing_auto_repair_max_risk,
            "score": informe.score if informe else None,
            "estado": informe.estado if informe else None,
            "monitor": monitor.to_dict(),
            "diagnosticos": [d.to_dict() for d in diagnosticos],
            "ledger": stats_ledger,
            "auditoria": audit.resumen(),
        }


_healing: SelfHealing | None = None
_healing_lock = threading.Lock()


def get_healing() -> SelfHealing:
    global _healing
    if _healing is not None:
        return _healing
    with _healing_lock:
        if _healing is None:
            _healing = SelfHealing()
    return _healing
