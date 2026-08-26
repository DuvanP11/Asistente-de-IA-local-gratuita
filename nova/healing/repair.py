"""El Repair Agent: el ciclo completo, con freno de mano en cada paso.

    MONITOREAR → DETECTAR → DIAGNOSTICAR → PLANIFICAR → RESPALDAR →
    REPARAR → PROBAR → VALIDAR → CONFIRMAR / ROLLBACK

Cada flecha puede negarse a avanzar, y esa es la parte útil. Antes de tocar
nada se pregunta, por este orden: ¿el circuit breaker lo permite? ¿existe la
reparación en el catálogo? ¿su riesgo está autorizado? ¿los archivos que
declara tocar están en la allowlist? Solo si las cuatro dicen que sí se
respalda y se ejecuta.

Después viene lo que separa esto de un script de mantenimiento: **la
reparación no se da por buena porque no dé error**. Se corre la batería de
`verify` y, si falla cualquier prueba crítica, se revierte. El §18 del
pliego pide demostrar que el error desapareció *y* que lo demás sigue
funcionando; aquí eso se traduce en que el camino de rollback es tan normal
como el de éxito, no un caso excepcional.
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nova.healing import allowlist, audit, backup, catalog, ledger, verify
from nova.healing.breaker import get_breaker
from nova.healing.diagnosis import Diagnosis
from nova.healing.types import riesgo_permitido
from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class ResultadoReparacion:
    ok: bool
    fase: str                       # dónde acabó: rechazada, reparada, revertida…
    mensaje: str = ""
    event_id: str = ""
    diagnostico: Diagnosis | None = None
    accion: str = ""
    snapshot: str = ""
    pruebas: dict = field(default_factory=dict)
    health_before: int | None = None
    health_after: int | None = None
    rollback: bool = False
    necesita_confirmacion: bool = False
    commit: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok, "fase": self.fase, "mensaje": self.mensaje,
            "event_id": self.event_id, "accion": self.accion,
            "snapshot": self.snapshot, "pruebas": self.pruebas,
            "health_before": self.health_before,
            "health_after": self.health_after, "rollback": self.rollback,
            "necesita_confirmacion": self.necesita_confirmacion,
            "commit": self.commit,
        }

    def __str__(self) -> str:
        marca = "✓" if self.ok else ("⟲" if self.rollback else "✗")
        return f"{marca} [{self.fase}] {self.mensaje}"


class RepairAgent:
    """Aplica una reparación del catálogo, o explica por qué no."""

    def __init__(self):
        self._lock = threading.RLock()

    @property
    def settings(self):
        from nova.settings import get_settings
        return get_settings()

    # ══════════════════════════════════════════════════════════════════
    #  Entrada principal
    # ══════════════════════════════════════════════════════════════════

    def reparar(self, diagnostico: Diagnosis, *, confirmado: bool = False,
                con_tests: bool = True, dry_run: bool = False
                ) -> ResultadoReparacion:
        with self._lock:
            return self._reparar(diagnostico, confirmado=confirmado,
                                 con_tests=con_tests, dry_run=dry_run)

    def _reparar(self, d: Diagnosis, *, confirmado: bool, con_tests: bool,
                 dry_run: bool) -> ResultadoReparacion:
        event_id = audit.nuevo_id()
        base = ResultadoReparacion(ok=False, fase="rechazada", event_id=event_id,
                                   diagnostico=d, accion=d.reparacion)

        # ── 1. ¿Hay algo que hacer? ───────────────────────────────────
        if d.benigno:
            base.mensaje = "es ruido conocido: no hay nada que reparar"
            return self._auditar(base, "skip")
        if not d.reparacion:
            base.mensaje = "el diagnóstico no propone reparación automática"
            base.necesita_confirmacion = True
            return self._auditar(base, "skip")

        reparacion = catalog.get(d.reparacion)
        if reparacion is None:
            base.mensaje = f"«{d.reparacion}» no existe en el catálogo"
            return self._auditar(base, "skip")

        # ── 2. Circuit breaker ────────────────────────────────────────
        breaker = get_breaker()
        permitido, motivo = breaker.puede_reparar(d.firma)
        if not permitido:
            base.fase = "frenada"
            base.mensaje = motivo
            return self._auditar(base, "breaker")

        # ── 3. Riesgo ─────────────────────────────────────────────────
        s = self.settings
        riesgo = reparacion.riesgo
        if not confirmado:
            if reparacion.siempre_confirmar:
                base.mensaje = (f"«{reparacion.id}» siempre necesita que lo "
                                f"autorice una persona")
                base.necesita_confirmacion = True
                return self._auditar(base, "skip")
            if not s.self_healing_auto_repair:
                base.mensaje = ("la reparación automática está desactivada "
                                "(SELF_HEALING_AUTO_REPAIR=false)")
                base.necesita_confirmacion = True
                return self._auditar(base, "skip")
            if not riesgo_permitido(riesgo, s.self_healing_auto_repair_max_risk):
                base.mensaje = (f"riesgo {riesgo} por encima del máximo "
                                f"autorizado ({s.self_healing_auto_repair_max_risk})")
                base.necesita_confirmacion = True
                return self._auditar(base, "skip")

        # ── 4. Planificar y comprobar la allowlist ────────────────────
        try:
            objetivo = list(reparacion.planificar(d.parametros or {}))
        except Exception as exc:
            base.mensaje = f"no pude planificar la reparación: {exc}"
            return self._auditar(base, "skip")

        for ruta in objetivo:
            veredicto = allowlist.puede_escribir(ruta)
            if not veredicto:
                base.mensaje = f"allowlist: {veredicto.motivo}"
                base.necesita_confirmacion = veredicto.autorizable
                return self._auditar(base, "skip")

        if dry_run:
            base.ok = True
            base.fase = "simulada"
            base.mensaje = (f"«{reparacion.id}» tocaría {len(objetivo)} "
                            f"archivo(s); riesgo {riesgo}. No se ha hecho nada.")
            return self._auditar(base, "skip")

        # ── 5. Health de partida y respaldo ───────────────────────────
        health_before = self._health()
        base.health_before = health_before
        t0 = time.time()

        snap = backup.crear(diagnostico=d.causa, reparacion=reparacion.id,
                            health_before=health_before)
        base.snapshot = snap.id
        if reparacion.respaldar:
            for ruta in objetivo:
                snap.guardar(ruta)
        else:
            _log.info("%s no se respalda: lo que toca se regenera solo",
                      reparacion.id)

        breaker.registrar_intento(d.firma)
        _log.info("reparando %s con %s (snapshot %s)",
                  d.firma[:8], reparacion.id, snap.id)

        # ── 6. Reparar ────────────────────────────────────────────────
        try:
            resultado = reparacion.ejecutar(d.parametros or {})
        except Exception as exc:
            _log.error("la reparación %s reventó: %r", reparacion.id, exc)
            resultado = catalog.Resultado(False, f"excepción: {exc!r}")

        snap.sellar()

        if not resultado.ok:
            breaker.registrar_fallo(d.firma)
            base.fase = "fallida"
            base.mensaje = resultado.detalle
            self._anotar_ledger(d, reparacion, resultado, None, snap,
                                event_id, "fallo", False, health_before, None)
            return self._auditar(base, "repair", resultado=resultado)

        # ── 7. Probar ─────────────────────────────────────────────────
        veredicto = verify.comprobar(desde=t0, health_before=health_before,
                                     con_tests=con_tests)
        base.pruebas = veredicto.to_dict()
        base.health_after = veredicto.health_after

        # ── 8. Confirmar o revertir ───────────────────────────────────
        if veredicto.ok:
            breaker.registrar_exito(d.firma)
            ledger.marcar_resuelto(d.firma, True)
            base.ok = True
            base.fase = "reparada"
            base.mensaje = resultado.detalle
            base.commit = self._commit(reparacion.id, resultado, snap)
            self._anotar_ledger(d, reparacion, resultado, veredicto, snap,
                                event_id, "ok", False, health_before,
                                veredicto.health_after)
            return self._auditar(base, "repair", resultado=resultado,
                                 veredicto=veredicto)

        # Falló la validación: atrás.
        fallidas = ", ".join(p.nombre for p in veredicto.fallidas if p.critica)
        vuelta = snap.restaurar()
        breaker.registrar_rollback(d.firma)
        breaker.registrar_fallo(d.firma)

        base.fase = "revertida"
        base.rollback = True
        base.mensaje = (f"la reparación no pasó las pruebas ({fallidas}); "
                        f"revertida desde {snap.id}")
        if not vuelta["ok"]:
            base.mensaje += f" — ATENCIÓN, el rollback dio errores: {vuelta['errores']}"
        if vuelta["saltados"]:
            base.mensaje += (f" — sin tocar (cambiados por fuera): "
                             f"{', '.join(vuelta['saltados'])}")

        self._anotar_ledger(d, reparacion, resultado, veredicto, snap,
                            event_id, "rollback", True, health_before,
                            veredicto.health_after)
        return self._auditar(base, "rollback", resultado=resultado,
                             veredicto=veredicto)

    # ══════════════════════════════════════════════════════════════════
    #  Piezas de apoyo
    # ══════════════════════════════════════════════════════════════════

    def _health(self) -> int | None:
        try:
            from nova.healing.health import get_monitor
            return get_monitor().check(rapido=True).score
        except Exception as exc:
            _log.debug("health previo no medido: %r", exc)
            return None

    def _commit(self, accion: str, resultado, snap) -> str:
        """Un commit por reparación (§11). Solo si tocó archivos versionados.

        Nunca hace `git add -A`: se añaden exactamente los archivos que la
        reparación declaró, o el commit se llevaría por delante lo que
        hubiera a medias en el árbol de trabajo.
        """
        archivos = [a for a in (resultado.archivos or []) if a]
        if not archivos:
            return ""
        base_dir = Path(self.settings.base_dir)
        if not (base_dir / ".git").exists():
            return ""
        try:
            add = subprocess.run(["git", "add", "--"] + archivos,
                                 cwd=str(base_dir), capture_output=True,
                                 text=True, timeout=30, shell=False)
            if add.returncode != 0:
                return ""
            hecho = subprocess.run(
                ["git", "commit", "-m", f"self-healing: fix {accion}",
                 "--only", "--"] + archivos,
                cwd=str(base_dir), capture_output=True, text=True,
                timeout=30, shell=False)
            if hecho.returncode != 0:
                return ""
            sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                                 cwd=str(base_dir), capture_output=True,
                                 text=True, timeout=10, shell=False)
            return sha.stdout.strip()
        except Exception as exc:
            _log.debug("commit de self-healing omitido: %r", exc)
            return ""

    def _anotar_ledger(self, d, reparacion, resultado, veredicto, snap,
                       event_id, estado, rollback, hb, ha) -> None:
        try:
            ledger.registrar_reparacion(
                d.firma, reparacion.id, event_id=event_id,
                parametros=d.parametros, riesgo=reparacion.riesgo,
                confianza=d.confianza, diagnostico=d.causa,
                archivos=(resultado.archivos if resultado else []),
                comandos=(resultado.comandos if resultado else []),
                pruebas=(veredicto.to_dict()["pruebas"] if veredicto else []),
                resultado=estado, rollback=rollback,
                health_before=hb, health_after=ha,
                backup_dir=snap.id if snap else "")
        except Exception as exc:
            _log.error("no pude anotar la reparación en el ledger: %r", exc)

    def _auditar(self, r: ResultadoReparacion, kind: str, *,
                 resultado=None, veredicto=None) -> ResultadoReparacion:
        d = r.diagnostico
        try:
            audit.registrar(
                kind, event_id=r.event_id,
                detected_problem=d.problema if d else None,
                diagnosis=d.causa if d else None,
                confidence=d.confianza if d else None,
                risk=(catalog.get(r.accion).riesgo
                      if catalog.get(r.accion) else None),
                proposed_action=r.accion or None,
                executed_action=(r.accion if r.fase in
                                 ("reparada", "revertida", "fallida") else None),
                files_changed=(resultado.archivos if resultado else None),
                commands_executed=(resultado.comandos if resultado else None),
                tests=(veredicto.to_dict()["pruebas"] if veredicto else None),
                result=("ok" if r.ok else r.fase),
                rollback=r.rollback,
                health_before=r.health_before, health_after=r.health_after,
                notes=r.mensaje)
        except Exception as exc:
            _log.debug("auditoría omitida: %r", exc)
        return r

    # ══════════════════════════════════════════════════════════════════
    #  Rollback manual
    # ══════════════════════════════════════════════════════════════════

    def revertir(self, id_snapshot: str = "", *, forzar: bool = False) -> str:
        """El `/rollback` del §14: deshacer la última reparación."""
        snap = (backup.cargar(id_snapshot) if id_snapshot else backup.ultimo())
        if snap is None:
            return "No hay ningún backup que restaurar."

        vuelta = snap.restaurar(forzar=forzar)
        audit.registrar("rollback", executed_action="rollback manual",
                        files_changed=vuelta["restaurados"],
                        result="ok" if vuelta["ok"] else "con errores",
                        rollback=True, notes=str(vuelta))

        lineas = [f"Rollback de {snap.id} ({snap.reparacion or 'sin acción'}):"]
        if vuelta["restaurados"]:
            lineas.append(f"  restaurados: {', '.join(vuelta['restaurados'])}")
        if vuelta["borrados"]:
            lineas.append(f"  borrados (no existían antes): "
                          f"{', '.join(vuelta['borrados'])}")
        if vuelta["saltados"]:
            lineas.append(f"  SIN TOCAR, cambiados por fuera desde la "
                          f"reparación: {', '.join(vuelta['saltados'])}")
            lineas.append("  (usa forzar=True si aun así quieres pisarlos)")
        if vuelta["errores"]:
            lineas.append(f"  ERRORES: {'; '.join(vuelta['errores'])}")
        if len(lineas) == 1:
            lineas.append("  no había nada que restaurar")
        return "\n".join(lineas)


_agente: RepairAgent | None = None


def get_repair_agent() -> RepairAgent:
    global _agente
    if _agente is None:
        _agente = RepairAgent()
    return _agente
