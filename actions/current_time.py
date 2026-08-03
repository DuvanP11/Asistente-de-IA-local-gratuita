"""
Live current-time tool for JARVIS.

The date/time injected into the system prompt is frozen at connection time —
if the session lives for hours, the greeting goes stale. This tool returns the
REAL current time every time it is called, so the wake greeting is always right.
"""

from __future__ import annotations

import datetime as _dt

_DAYS = {
    0: "lunes", 1: "martes", 2: "miércoles", 3: "jueves",
    4: "viernes", 5: "sábado", 6: "domingo",
}
_MONTHS = {
    1: "enero", 2: "febrero", 3: "marzo", 4: "abril", 5: "mayo", 6: "junio",
    7: "julio", 8: "agosto", 9: "septiembre", 10: "octubre",
    11: "noviembre", 12: "diciembre",
}


def current_time(parameters: dict | None = None, **_) -> str:
    """Return the live local time + the exact greeting to use."""
    now = _dt.datetime.now()
    h = now.hour
    if 5 <= h < 12:
        period, greeting = "mañana", "Buenos días, señor."
    elif 12 <= h < 19:
        period, greeting = "tarde", "Buenas tardes, señor."
    else:
        period, greeting = "noche", "Buenas noches, señor."

    fecha = f"{_DAYS[now.weekday()]} {now.day} de {_MONTHS[now.month]} de {now.year}"
    return (
        f"Hora actual: {now.strftime('%H:%M')} — {fecha}.\n"
        f"Periodo del día: {period}.\n"
        f'SALUDO A USAR: "{greeting}"  (úsalo tal cual, es la hora real de ahora).'
    )


if __name__ == "__main__":
    print(current_time())
