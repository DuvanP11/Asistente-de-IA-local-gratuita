"""Diagnóstico: de "algo va mal" a "esto es, y esto lo arregla".

Tres fuentes, en este orden, y el orden es la parte importante:

1. **El ledger.** Si este mismo síntoma ya se arregló antes, esa reparación
   entra primero y con la confianza que le dé su historial. Diagnosticar
   desde cero un fallo que ya se resolvió catorce veces es tirar el trabajo.
2. **Las reglas.** Una tabla de patrones conocidos → causa → reparación
   tipada. Determinista, auditable y sin sorpresas.
3. **El modelo, solo para explicar.** Cuando nada encaja, el modelo local
   puede describir qué ve, pero su salida es *texto*, nunca una acción: el
   §16 del pliego prohíbe ejecutar comandos que genere el modelo, y la forma
   de cumplirlo no es filtrar su salida, es no dejarle proponer acciones.

Sobre los falsos positivos: hay errores que son funcionamiento normal. Flux
registra ERROR cuando Gemini corta la sesión de voz por límite de duración,
y acto seguido reconecta sola. Un diagnosticador que no sepa distinguir eso
pasaría el día "reparando" algo que ya funciona. Por eso hay reglas benignas.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from nova.healing import ledger
from nova.healing.types import (CRIT, Check, HealthReport, HIGH, LOW, MEDIUM,
                                WARN)
from nova.logging_setup import get_logger

_log = get_logger("app")


@dataclass
class Diagnosis:
    """Una hipótesis con nombre, apellidos y responsabilidad."""

    problema: str
    causa: str
    reparacion: str = ""              # id del catálogo, "" = no hay
    parametros: dict = field(default_factory=dict)
    riesgo: str = LOW
    confianza: float = 0.5            # 0..1
    evidencia: list[str] = field(default_factory=list)
    firma: str = ""
    benigno: bool = False             # es ruido, no avería
    veces: int = 1
    historial: dict = field(default_factory=dict)
    fuente: str = "regla"             # regla | ledger | heuristica

    @property
    def confianza_pct(self) -> int:
        return int(round(self.confianza * 100))

    @property
    def accionable(self) -> bool:
        return bool(self.reparacion) and not self.benigno

    def to_dict(self) -> dict:
        return {
            "problema": self.problema, "causa": self.causa,
            "reparacion": self.reparacion, "parametros": self.parametros,
            "riesgo": self.riesgo, "confianza": round(self.confianza, 3),
            "evidencia": self.evidencia[:5], "firma": self.firma,
            "benigno": self.benigno, "veces": self.veces,
            "fuente": self.fuente, "historial": self.historial,
        }

    def __str__(self) -> str:
        cabeza = f"{self.problema}\n  causa: {self.causa}"
        if self.benigno:
            return cabeza + "\n  → es ruido conocido, no hay nada que reparar."
        if not self.reparacion:
            return cabeza + f"\n  → sin reparación automática (confianza {self.confianza_pct}%)"
        return (cabeza + f"\n  reparación: {self.reparacion}"
                         f"\n  riesgo: {self.riesgo} · confianza: {self.confianza_pct}%")


# ══════════════════════════════════════════════════════════════════════
#  Reglas sobre mensajes de log
# ══════════════════════════════════════════════════════════════════════

@dataclass
class ReglaLog:
    patron: re.Pattern
    titulo: str
    causa: str
    reparacion: str = ""
    riesgo: str = LOW
    confianza: float = 0.8
    benigno: bool = False
    # Extrae parámetros del propio mensaje (p. ej. el módulo que falta).
    extraer: str = ""


_REGLAS_LOG: list[ReglaLog] = [
    ReglaLog(
        patron=re.compile(r"ModuleNotFoundError: No module named ['\"]([\w.]+)['\"]"),
        titulo="Falta una dependencia de Python",
        causa="El paquete «{0}» no está instalado en el entorno virtual.",
        reparacion="instalar_dependencia", riesgo=MEDIUM, confianza=0.95,
        extraer="paquete"),
    ReglaLog(
        patron=re.compile(r"deadlock detected by _ModuleLock\(['\"]([\w.]+)['\"]"),
        titulo="Deadlock al importar un módulo",
        causa=("Dos hilos importan «{0}» a la vez y se bloquean. Es un fallo "
               "de código: el import ocurre dentro de un hilo en vez de al "
               "arrancar. No se arregla reiniciando."),
        reparacion="", riesgo=HIGH, confianza=0.9),
    ReglaLog(
        patron=re.compile(r"(Connection refused|ConnectionError|Max retries)"
                          r".{0,80}(11434|ollama)", re.I),
        titulo="Ollama no responde",
        causa="El servicio de Ollama no está escuchando en su puerto.",
        reparacion="arrancar_ollama", riesgo=LOW, confianza=0.9),
    ReglaLog(
        patron=re.compile(r"database is locked", re.I),
        titulo="Base de datos bloqueada",
        causa=("Otro proceso tiene nova.db abierta en escritura. Suele ser "
               "una segunda instancia de Flux."),
        reparacion="", riesgo=MEDIUM, confianza=0.75),
    ReglaLog(
        patron=re.compile(r"(No space left on device|disk full)", re.I),
        titulo="Disco lleno",
        causa="No queda espacio para escribir logs ni base de datos.",
        reparacion="limpiar_temporales", riesgo=LOW, confianza=0.95),
    ReglaLog(
        patron=re.compile(r"(PermissionError|Permission denied)", re.I),
        titulo="Permisos insuficientes",
        causa="Flux no puede escribir en una ruta que necesita.",
        reparacion="corregir_permisos", riesgo=MEDIUM, confianza=0.7),
    ReglaLog(
        patron=re.compile(r"(401|403|invalid.{0,10}api.?key|API key not valid)", re.I),
        titulo="Credencial rechazada",
        causa="La API devuelve no autorizado: la clave es inválida o caducó.",
        reparacion="", riesgo=HIGH, confianza=0.8),
    ReglaLog(
        patron=re.compile(r"JSONDecodeError|Expecting value: line", re.I),
        titulo="Archivo JSON corrupto",
        causa="Un archivo de configuración o de memoria no es JSON válido.",
        reparacion="restaurar_config_desde_backup", riesgo=MEDIUM, confianza=0.8),

    # ── Ruido conocido: esto NO es una avería ─────────────────────────
    ReglaLog(
        patron=re.compile(r"session duration limit was reached", re.I),
        titulo="Sesión de voz reiniciada por límite de duración",
        causa=("Gemini Live corta la sesión al llegar a su tope y Flux "
               "reconecta sola. Es el comportamiento esperado."),
        benigno=True, confianza=0.95),
    ReglaLog(
        patron=re.compile(r"reconexi[oó]n \d+", re.I),
        titulo="Reconexión de la sesión de voz",
        causa="Flux recuperó la conexión por su cuenta.",
        benigno=True, confianza=0.9),
]


# ══════════════════════════════════════════════════════════════════════
#  Reglas sobre sondas
# ══════════════════════════════════════════════════════════════════════

# name de la sonda → (causa, reparación, riesgo, confianza)
_REGLAS_SONDA: dict[str, tuple[str, str, str, float]] = {
    "proceso_nova": (
        "Hay un proceso de Flux colgado en estado uninterruptible. No muere "
        "ni con kill -9 y bloquea el listener de aplausos.",
        "avisar_reinicio_mac", HIGH, 0.9),
    "modelo_local": (
        "Ollama no está disponible o le falta el modelo configurado.",
        "arrancar_ollama", LOW, 0.85),
    "api_gemini": (
        "La clave de Gemini falta o está mal en config/api_keys.json.",
        "", HIGH, 0.9),
    "disco": (
        "Queda poco espacio en disco.",
        "limpiar_temporales", LOW, 0.9),
    "ram": (
        "La memoria RAM está casi agotada.",
        "descargar_modelo_ollama", LOW, 0.8),
    "cpu": (
        "La CPU está saturada de forma sostenida.",
        "", MEDIUM, 0.6),
    "base_de_datos": (
        "nova.db no pasa el chequeo de integridad o no se puede abrir.",
        "restaurar_db_desde_backup", HIGH, 0.85),
    "memoria_larga": (
        "long_term.json está corrupto o no es un objeto JSON.",
        "restaurar_memoria_desde_backup", MEDIUM, 0.85),
    "archivos_criticos": (
        "Falta un archivo sin el cual Flux no arranca.",
        "restaurar_archivo_desde_backup", HIGH, 0.9),
    "configuracion": (
        "La configuración no carga o apunta a rutas que no existen.",
        "crear_directorios", LOW, 0.8),
    "integridad_modulos": (
        "Un módulo de Flux no se puede localizar: falta el archivo o el "
        "paquete que lo contiene.",
        "reparar_dependencias", HIGH, 0.8),
    "dependencias": (
        "Falta al menos un paquete de Python que Flux necesita.",
        "instalar_dependencia", MEDIUM, 0.9),
    "conectividad": (
        "No hay salida a internet: sin voz, sin búsquedas y sin calendario.",
        "", MEDIUM, 0.85),
    "dns": (
        "El DNS no resuelve los dominios que Flux usa.",
        "", MEDIUM, 0.7),
    "permisos_escritura": (
        "Flux no tiene permiso de escritura en una carpeta suya.",
        "corregir_permisos", MEDIUM, 0.85),
    "memoria_semantica": (
        "La memoria semántica no responde o los embeddings fallan.",
        "arrancar_ollama", LOW, 0.7),
}


class DiagnosticAgent:
    """Convierte un HealthReport en hipótesis con reparación y riesgo."""

    def __init__(self, monitor=None):
        self._monitor = monitor

    # ── Entrada principal ─────────────────────────────────────────────

    def diagnosticar(self, informe: HealthReport | None = None,
                     *, solo_confirmados: bool = True) -> list[Diagnosis]:
        from nova.healing.health import get_monitor
        monitor = self._monitor or get_monitor()
        informe = informe or monitor.ultimo or monitor.check()

        problemas = (monitor.problemas_confirmados(informe)
                     if solo_confirmados else informe.problemas())

        diagnosticos: list[Diagnosis] = []
        vistas: set[str] = set()

        for check in problemas:
            d = self._de_sonda(check, monitor)
            if d and d.firma not in vistas:
                vistas.add(d.firma)
                diagnosticos.append(d)

        for d in self._de_logs():
            if d.firma not in vistas:
                vistas.add(d.firma)
                diagnosticos.append(d)

        # Lo accionable y seguro primero; el ruido benigno al final.
        diagnosticos.sort(key=lambda x: (x.benigno, not x.accionable,
                                         -x.confianza))
        return diagnosticos

    # ── Desde una sonda caída ─────────────────────────────────────────

    def _de_sonda(self, check: Check, monitor) -> Diagnosis | None:
        regla = _REGLAS_SONDA.get(check.name)
        if regla is None:
            return None
        causa, reparacion, riesgo, confianza = regla

        # La sonda propone reparaciones concretas según lo que midió; si lo
        # hace, mandan sobre la regla genérica.
        if check.sugerencias:
            reparacion = check.sugerencias[0]

        f = ledger.firma(f"{check.name}:{check.detalle}", prefijo="sonda")
        d = Diagnosis(
            problema=f"[{check.estado}] {check.name}: {check.detalle}",
            causa=causa, reparacion=reparacion, riesgo=riesgo,
            confianza=confianza, firma=f,
            evidencia=[f"sonda {check.name} = {check.estado}",
                       f"racha de {monitor.racha(check.name)} lecturas malas",
                       f"área {check.area}, peso {check.peso}"],
        )
        # Una sonda CRITICAL con racha larga merece más crédito que una que
        # acaba de empezar a fallar.
        if check.estado == CRIT:
            d.confianza = min(0.98, d.confianza + 0.05)
        return self._enriquecer(d)

    # ── Desde los logs ────────────────────────────────────────────────

    def _de_logs(self, minutos: int = 60) -> list[Diagnosis]:
        from nova.healing.probes import _lineas_recientes
        try:
            lineas = _lineas_recientes(minutos)
        except Exception as exc:
            _log.debug("logs no legibles para el diagnóstico: %r", exc)
            return []

        interesantes = [l for l in lineas
                        if l["nivel"] in ("ERROR", "CRITICAL", "WARNING")]
        por_firma: dict[str, Diagnosis] = {}

        for linea in interesantes:
            msg = linea["msg"]
            for regla in _REGLAS_LOG:
                m = regla.patron.search(msg)
                if not m:
                    continue
                grupos = [g for g in m.groups() if g] if m.groups() else []
                causa = regla.causa
                params: dict[str, Any] = {}
                try:
                    causa = regla.causa.format(*grupos)
                except (IndexError, KeyError):
                    pass
                if regla.extraer and grupos:
                    params[regla.extraer] = grupos[0]

                f = ledger.firma(msg, prefijo="log")
                existente = por_firma.get(f)
                if existente is not None:
                    existente.veces += 1
                    if len(existente.evidencia) < 5:
                        existente.evidencia.append(msg[:160])
                    break

                por_firma[f] = Diagnosis(
                    problema=regla.titulo, causa=causa,
                    reparacion=regla.reparacion, parametros=params,
                    riesgo=regla.riesgo, confianza=regla.confianza,
                    benigno=regla.benigno, firma=f, evidencia=[msg[:160]],
                    fuente="regla")
                break

        salida = []
        for d in por_firma.values():
            # Repetirse es evidencia. Un fallo que sale doce veces en una
            # hora no es casualidad; uno que sale una vez, puede serlo.
            if d.veces >= 3 and not d.benigno:
                d.confianza = min(0.98, d.confianza + 0.05)
            salida.append(self._enriquecer(d))
        return salida

    # ── Memoria de incidentes ─────────────────────────────────────────

    def _enriquecer(self, d: Diagnosis) -> Diagnosis:
        """Cruza la hipótesis con lo que ya se sabe de este síntoma."""
        try:
            historial = ledger.exito_de(d.firma)
        except Exception as exc:
            _log.debug("ledger no consultable: %r", exc)
            return d

        d.historial = historial
        if not historial.get("intentos"):
            return d

        mejor = historial.get("mejor_accion")
        ratio = historial.get("ratio_mejor")
        if mejor and ratio and ratio >= 0.6:
            # Ya hay una reparación con historial: manda sobre la regla.
            d.reparacion = mejor
            d.fuente = "ledger"
            d.confianza = min(0.99, max(d.confianza, 0.5 + 0.45 * ratio))
            d.evidencia.append(
                f"«{mejor}» funcionó {historial['exitos']} de "
                f"{historial['intentos']} vez/veces")
        elif historial.get("ratio") == 0:
            # Todo lo intentado falló: bajar la confianza es lo honesto.
            d.confianza = min(d.confianza, 0.4)
            d.evidencia.append(
                f"ninguna de las {historial['intentos']} reparaciones "
                f"anteriores funcionó")
        return d

    # ── Salida legible ────────────────────────────────────────────────

    def resumen(self, diagnosticos: list[Diagnosis] | None = None) -> str:
        diagnosticos = (diagnosticos if diagnosticos is not None
                        else self.diagnosticar())
        if not diagnosticos:
            return "Sin diagnósticos: no hay problemas confirmados."

        reales = [d for d in diagnosticos if not d.benigno]
        ruido = [d for d in diagnosticos if d.benigno]

        lineas = []
        if reales:
            lineas.append(f"{len(reales)} problema(s) diagnosticado(s):\n")
            for i, d in enumerate(reales, 1):
                lineas.append(f"{i}. {d.problema}")
                lineas.append(f"   CAUSA: {d.causa}")
                if d.reparacion:
                    lineas.append(f"   REPARACIÓN: {d.reparacion}"
                                  + (f" {d.parametros}" if d.parametros else ""))
                    lineas.append(f"   RIESGO: {d.riesgo}   CONFIANZA: {d.confianza_pct}%")
                else:
                    lineas.append(f"   REPARACIÓN: ninguna automática — "
                                  f"riesgo {d.riesgo}, hace falta una persona")
                if d.veces > 1:
                    lineas.append(f"   (visto {d.veces} veces en la última hora)")
                if d.fuente == "ledger":
                    lineas.append("   (propuesta sacada de reparaciones anteriores)")
                lineas.append("")
        else:
            lineas.append("Sin problemas reales.\n")

        if ruido:
            lineas.append(f"Descartado como ruido conocido ({len(ruido)}):")
            for d in ruido:
                lineas.append(f"  · {d.problema} — {d.causa}")
        return "\n".join(lineas).rstrip()


_agente: DiagnosticAgent | None = None


def get_diagnostic_agent() -> DiagnosticAgent:
    global _agente
    if _agente is None:
        _agente = DiagnosticAgent()
    return _agente
