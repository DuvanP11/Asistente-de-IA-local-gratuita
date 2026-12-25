"""La puerta única del self-healing.

Todo lo que Flux, el dashboard o `main.py` necesitan pasa por aquí. El resto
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

    # ── Reparación ────────────────────────────────────────────────────

    def reparar(self, firma: str = "", *, confirmado: bool = False,
                dry_run: bool = False, con_tests: bool = True):
        """Repara un incidente concreto, o el más grave si no se dice cuál."""
        if not self.activo:
            from nova.healing.repair import ResultadoReparacion
            return ResultadoReparacion(
                ok=False, fase="desactivada",
                mensaje="El self-healing está desactivado.")

        from nova.healing.repair import ResultadoReparacion, get_repair_agent

        diagnosticos = self.diagnosticar(auditar=False)
        candidatos = [d for d in diagnosticos if not d.benigno]
        if firma:
            candidatos = [d for d in candidatos if d.firma.startswith(firma)]

        if not candidatos:
            return ResultadoReparacion(
                ok=True, fase="nada que hacer",
                mensaje=("No hay nada que reparar." if not firma
                         else f"No encuentro ningún problema con firma {firma}."))

        # El más grave primero: el orden ya lo puso el diagnóstico.
        return get_repair_agent().reparar(
            candidatos[0], confirmado=confirmado, dry_run=dry_run,
            con_tests=con_tests)

    def reparar_texto(self, firma: str = "", *, confirmado: bool = False,
                      dry_run: bool = False) -> str:
        """Lo que responde `/repair`."""
        r = self.reparar(firma, confirmado=confirmado, dry_run=dry_run)
        lineas = [str(r)]
        if r.necesita_confirmacion and r.accion and not r.pruebas:
            from nova.healing import catalog
            entrada = catalog.get(r.accion)
            if entrada is not None and not entrada.siempre_confirmar:
                lineas.append("")
                lineas.append(f"Para autorizarla: salud.py repair --confirmar")
        if r.pruebas.get("pruebas"):
            lineas.append("")
            for pr in r.pruebas["pruebas"]:
                marca = "✓" if pr["ok"] else ("✗" if pr["critica"] else "!")
                lineas.append(f"  {marca} {pr['nombre']}: {pr['detalle']}")
        if r.commit:
            lineas.append(f"\ncommit: {r.commit}")
        if r.snapshot:
            lineas.append(f"backup: {r.snapshot}")
        return "\n".join(lineas)

    def auto_reparar(self) -> list:
        """El paso automático del §15: solo lo autorizado, y solo confirmado.

        Devuelve la lista de resultados. Si `SELF_HEALING_AUTO_REPAIR` está
        en false —que es como viene— no hace absolutamente nada y lo dice.
        """
        s = self.settings
        if not (self.activo and s.self_healing_auto_repair):
            return []

        from nova.healing.breaker import get_breaker
        if get_breaker().abierto:
            return []

        from nova.healing.repair import get_repair_agent
        agente = get_repair_agent()
        resultados = []
        for d in self.diagnosticar(auditar=False):
            if d.benigno or not d.accionable:
                continue
            # confirmado=False a propósito: que la puerta del riesgo la
            # abra el .env y no este bucle. Si el riesgo no está
            # autorizado, `reparar` lo rechaza y aquí solo se anota.
            r = agente.reparar(d, confirmado=False, con_tests=True)
            resultados.append(r)
            if r.ok or r.rollback:
                break        # una reparación por vuelta; ya habrá otra
        return resultados

    def rollback(self, id_snapshot: str = "", *, forzar: bool = False) -> str:
        """Lo que responde `/rollback`."""
        from nova.healing.repair import get_repair_agent
        return get_repair_agent().revertir(id_snapshot, forzar=forzar)

    def breaker_texto(self) -> str:
        """Lo que responde `/repair_status`."""
        from nova.healing.breaker import get_breaker
        return get_breaker().informe()

    def rearmar(self, quien: str = "manual") -> str:
        from nova.healing.breaker import get_breaker
        return get_breaker().rearmar(quien)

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
            "breaker": self._estado_breaker(),
            "backups": self._estado_backups(),
        }

    def _estado_breaker(self) -> dict:
        try:
            from nova.healing.breaker import get_breaker
            return get_breaker().estado.to_dict()
        except Exception:
            return {}

    def _estado_backups(self) -> dict:
        try:
            from nova.healing import backup
            snaps = backup.listar(limite=5)
            return {"total": len(backup.listar(limite=999)),
                    "ultimos": [s.to_dict() for s in snaps]}
        except Exception:
            return {}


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
