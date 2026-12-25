"""Las tools de self-healing que ve el modelo.

Una sola tool con acciones, igual que `nova_design` y `nova_vision`: el
modelo elige la acción, nunca el comando. Esa es la forma concreta que toma
aquí el §16 del pliego — el modelo no puede pedir "ejecuta esto", solo
"mira cómo estás" o "dime qué falla".
"""

from __future__ import annotations

from nova.logging_setup import get_logger

_log = get_logger("app")

__all__ = ["HEALING_TOOL_DECLARATIONS", "HEALING_TOOL_NAMES",
           "execute_healing_tool"]


HEALING_TOOL_DECLARATIONS = [
    {
        "name": "nova_health",
        "description": (
            "Estado de salud de la propia Flux y diagnóstico de sus fallos. "
            "Acciones: 'check' (mide todo y da el Health Score), 'diagnose' "
            "(qué está fallando, por qué, con qué confianza y qué lo "
            "arreglaría), 'report' (informe completo para revisar), "
            "'history' (incidentes y reparaciones anteriores). "
            "Úsala cuando Duvan pregunte cómo estás, si algo va mal contigo, "
            "por qué fallaste, o te pida un diagnóstico. También cuando "
            "notes tú misma que algo no funciona: antes de decir «no sé qué "
            "pasó», mira."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "firma": {"type": "STRING",
                          "description": "Incidente concreto (repair)"},
                "snapshot": {"type": "STRING",
                             "description": "Backup a deshacer (rollback)"},
                "action": {
                    "type": "STRING",
                    "description": ("check | diagnose | report | history "
                                    "| repair | status | rollback"),
                },
            },
            "required": ["action"],
        },
    },
]

HEALING_TOOL_NAMES = {t["name"] for t in HEALING_TOOL_DECLARATIONS}


def execute_healing_tool(name: str, args: dict) -> str:
    """Atiende una tool de self-healing. Nunca lanza excepción."""
    try:
        return _ejecutar(name, args or {})
    except Exception as exc:
        _log.error("tool de salud %s falló: %r", name, exc, exc_info=True)
        return f"No pude revisar mi estado: {exc}"


def _ejecutar(name: str, args: dict) -> str:
    if name != "nova_health":
        return f"Herramienta de salud desconocida: {name}"

    from nova.healing import get_healing
    healing = get_healing()
    accion = (args.get("action") or "check").lower().strip()

    if accion in ("check", "health", "salud", "estado"):
        return healing.health_texto()

    if accion in ("diagnose", "diagnostico", "diagnóstico", "diagnosticar"):
        return healing.diagnostico_texto()

    if accion in ("report", "informe", "system_report"):
        return informe_completo()

    if accion in ("history", "historial", "incidentes"):
        return historial()

    if accion in ("repair", "reparar", "arreglar"):
        # confirmado=False siempre: Flux no puede autoconcederse permiso
        # llamando a su propia tool. Lo que autoriza es el .env, y para lo
        # que no, hace falta una persona en la terminal.
        return healing.reparar_texto(str(args.get("firma") or ""),
                                     confirmado=False)

    if accion in ("status", "estado_reparaciones", "breaker"):
        return healing.breaker_texto()

    if accion in ("rollback", "revertir", "deshacer"):
        return healing.rollback(str(args.get("snapshot") or ""))

    return ("Puedo: check (cómo estoy), diagnose (qué falla), "
            "repair (intentar arreglarlo), status (si sigo activa), "
            "rollback (deshacer), report (informe), history (incidentes).")


def informe_completo() -> str:
    """El texto de `/system_report`: todo lo que hay que saber de una vez."""
    from nova.healing import audit, get_healing
    from nova.healing.health import get_monitor

    healing = get_healing()
    informe = healing.health()
    monitor = get_monitor()

    lineas = ["═" * 58, "  FLUX — INFORME DE SISTEMA", "═" * 58, ""]
    lineas.append(f"HEALTH SCORE: {informe.score}%   ({informe.estado})")
    lineas.append(f"Tendencia: {monitor.tendencia()} · "
                  f"{len(informe.checks)} sondas en {informe.duracion_ms:.0f} ms")
    lineas.append("")

    for area, checks in sorted(informe.por_area().items()):
        lineas.append(f"[{area.upper()}]")
        for c in sorted(checks, key=lambda x: x.name):
            marca = {"OK": "✓", "WARNING": "!", "CRITICAL": "✗",
                     "UNKNOWN": "·"}[c.estado]
            lineas.append(f"  {marca} {c.name:<24} {c.detalle}")
        lineas.append("")

    diagnosticos = healing.diagnosticar(informe, auditar=False)
    reales = [d for d in diagnosticos if not d.benigno]
    lineas.append("[DIAGNÓSTICO]")
    if not reales:
        lineas.append("  Sin problemas confirmados.")
    for d in reales:
        lineas.append(f"  · {d.problema}")
        lineas.append(f"      causa: {d.causa}")
        lineas.append(f"      reparación: {d.reparacion or '(manual)'} · "
                      f"riesgo {d.riesgo} · confianza {d.confianza_pct}%")
    lineas.append("")

    resumen = audit.resumen()
    lineas.append("[REPARACIONES]")
    lineas.append(f"  exitosas: {resumen['exitosas']} · "
                  f"fallidas: {resumen['fallidas']} · "
                  f"rollbacks: {resumen['rollbacks']}")
    ultima = resumen.get("ultima_reparacion")
    lineas.append(f"  última: {ultima['timestamp'] + ' ' + str(ultima.get('executed_action'))}"
                  if ultima else "  última: ninguna todavía")

    modo = ("automática hasta riesgo "
            f"{healing.settings.self_healing_auto_repair_max_risk}"
            if healing.settings.self_healing_auto_repair else "solo manual")
    lineas.append(f"  modo: {modo}")
    lineas.append("")
    lineas.append("═" * 58)
    return "\n".join(lineas)


def historial(limite: int = 10) -> str:
    """El texto de `/repair_history`."""
    from nova.healing import ledger

    incidentes = ledger.incidentes(limite=limite)
    if not incidentes:
        return "Sin incidentes registrados todavía."

    import time
    lineas = [f"{len(incidentes)} incidente(s) registrados:", ""]
    for inc in incidentes:
        edad_h = (time.time() - inc.ultima_vez) / 3600
        cuando = (f"hace {int(edad_h * 60)} min" if edad_h < 1
                  else f"hace {int(edad_h)} h" if edad_h < 48
                  else f"hace {int(edad_h / 24)} días")
        estado = "resuelto" if inc.resuelto else "abierto"
        lineas.append(f"· {inc.titulo}")
        lineas.append(f"    {inc.veces} vez/veces · última {cuando} · {estado}")
        if inc.causa_raiz:
            lineas.append(f"    causa: {inc.causa_raiz[:110]}")
        exito = ledger.exito_de(inc.firma)
        if exito["intentos"]:
            lineas.append(f"    reparaciones: {exito['exitos']}/{exito['intentos']} "
                          f"con éxito · mejor: {exito['mejor_accion'] or 'ninguna'}")
    return "\n".join(lineas)
