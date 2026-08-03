"""
90-day plan progress tracker for Duvan.

Reads the structured plan extracted from `config/plan_90d.pdf` and answers:
- What day / week are we on?
- What is this week's focus and measurable goal?
- What does the non-negotiable daily ritual look like?
- Are there specific tasks for "today" / "tomorrow"?

Designed to be brutally short. JARVIS should read it like a butler reading the
day's agenda, not a coach reciting affirmations.
"""

from __future__ import annotations

import datetime as _dt

# Plan kickoff date (per page 12: "Plan construido a partir de la sesión de coaching del 12 de mayo de 2026").
PLAN_START = _dt.date(2026, 5, 12)
PLAN_DAYS  = 90

# Weekly focus extracted from the 12-week calendar (page 6 of the PDF).
WEEKLY_FOCUS: dict[int, tuple[str, str, str]] = {
    1:  ("Posicionamiento",     "Perfil + página + primeras 5 solicitudes",        "Fase 1 · Construir el arma"),
    2:  ("Contenido + lista",   "3 posts + 300 prospectos identificados",          "Fase 1 · Construir el arma"),
    3:  ("Outreach intensivo",  "180 solicitudes, 50+ aceptadas",                  "Fase 2 · Prospección masiva"),
    4:  ("Conversaciones",      "360 acumuladas, 8+ conversaciones reales",        "Fase 2 · Prospección masiva"),
    5:  ("Primeras reuniones",  "3 a 5 reuniones agendadas",                       "Fase 2 · Prospección masiva"),
    6:  ("PRIMER CIERRE",       "1 cliente firmado, 1.8M COP en cuenta",           "Fase 2 · Prospección masiva"),
    7:  ("Ejecución + venta",   "Proyecto al 50%, 2 a 3 reuniones nuevas",         "Fase 2 · Prospección masiva"),
    8:  ("Entrega + segundo cierre", "Primer proyecto entregado, segundo cliente firmado", "Fase 2 · Prospección masiva"),
    9:  ("Cobro + testimonio",  "1.2M COP cobrados, video grabado",                "Fase 3 · Validar y subir precios"),
    10: ("Caso público + subir","Post viral, oferta a 5M COP",                     "Fase 3 · Validar y subir precios"),
    11: ("Tercer cliente",      "Cliente número 3 firmado a 5M COP",               "Fase 3 · Validar y subir precios"),
    12: ("Cliente 4 + mantenimiento", "Cliente 4 firmado + primer contrato recurrente", "Fase 3 · Validar y subir precios"),
}

DAILY_RITUAL = [
    "30 solicitudes de conexión personalizadas en LinkedIn",
    "10 seguimientos a personas que aceptaron",
    "1 comentario sustancioso en un post de un prospecto",
    "Tracking en Google Sheets",
]

WEEKLY_POSTS = "2 posts en LinkedIn esta semana (martes y jueves, 7 a 9 am). Cada post termina con pregunta abierta."

# Specific day-1 / day-2 tasks from page 12.
SPECIFIC_TASKS: dict[int, list[str]] = {
    1: [
        "Cambiar el título de LinkedIn al de la plantilla",
        "Subir foto profesional si no la tiene",
        "Enviar las primeras 5 solicitudes de conexión",
    ],
    2: [
        "Reescribir el 'Acerca de' de LinkedIn con la estructura del plan",
        "Configurar Calendly gratuito",
        "30 solicitudes más + 10 seguimientos",
    ],
}


def _today_local() -> _dt.date:
    return _dt.datetime.now().astimezone().date()


def _short_summary(day: int, week: int) -> str:
    """One-liner version used when the user just asks 'qué día va'."""
    if week > 12:
        return f"El plan terminó hace {day - PLAN_DAYS} días, señor."
    focus, _, _ = WEEKLY_FOCUS[week]
    return f"Día {day} de 90, señor. Semana {week}: {focus.lower()}."


def plan_progress(parameters: dict | None = None, **_) -> str:
    """Main entry.

    Parameters:
      mode: 'full' (default) | 'short'
        - 'short' → one-line summary (for quick context).
        - 'full'  → day, week, focus, weekly goal, daily ritual, today's specifics.
    """
    parameters = parameters or {}
    mode = (parameters.get("mode") or "full").lower().strip()

    today = _today_local()
    delta = (today - PLAN_START).days
    day   = delta + 1

    if day < 1:
        return f"El plan arranca el {PLAN_START.strftime('%d/%m/%Y')}, señor. Faltan {-delta} días."
    if day > PLAN_DAYS:
        return f"El plan de 90 días terminó hace {day - PLAN_DAYS} días, señor. Conviene revisar y rearmar."

    week = (delta // 7) + 1
    focus, goal, fase = WEEKLY_FOCUS[week]

    if mode == "short":
        return _short_summary(day, week)

    lines: list[str] = []
    lines.append(f"Día {day} de 90, señor — semana {week} ({fase}).")
    lines.append(f"Enfoque: {focus}.")
    lines.append(f"Meta medible de la semana: {goal}.")

    if day in SPECIFIC_TASKS:
        lines.append("")
        lines.append("Tareas específicas para hoy:")
        for t in SPECIFIC_TASKS[day]:
            lines.append(f"- {t}")

    lines.append("")
    lines.append("Ritual diario no negociable (90 min, lunes a sábado):")
    for r in DAILY_RITUAL:
        lines.append(f"- {r}")

    # Remind of weekly posting cadence on Sun/Mon/Tue/Thu (planning days).
    if today.weekday() in (6, 0, 1, 3):
        lines.append("")
        lines.append(WEEKLY_POSTS)

    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "full"
    print(plan_progress({"mode": mode}))
