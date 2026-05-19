"""
ByteNova — resumen de acciones del día para la voz de JARVIS.

Envuelve web.portal_store.compute_actions() en un texto que JARVIS lee con su
tono de mayordomo durante la rutina matinal, para que el señor sepa qué hacer
sin abrir el portal.
"""

from __future__ import annotations


def daily_actions(parameters: dict | None = None, **_) -> str:
    try:
        from web.portal_store import compute_actions
        data = compute_actions()
    except Exception as exc:
        return f"No pude consultar las acciones de ByteNova, señor. Detalle: {exc!r}"

    actions = data.get("actions", [])

    # Aviso de la cola de posts de LinkedIn.
    cola_msg = ""
    try:
        from web.bytenova_posts import queue_status
        st = queue_status()
        if st["total"] and st["pending"] == 0:
            cola_msg = ("La cola de posts de LinkedIn quedó vacía, señor — conviene "
                        "generar más tarjetas para no romper la cadencia de publicación.")
        elif 0 < st["pending"] <= 2:
            cola_msg = f"Quedan {st['pending']} post(s) en la cola de LinkedIn, señor."
    except Exception:
        cola_msg = ""

    if not actions:
        base = ("Sin acciones pendientes en ByteNova por ahora, señor. "
                "En cuanto registre prospectos en el portal, le iré indicando los pasos del día.")
        return base + (f"\n- {cola_msg}" if cola_msg else "")

    alta  = [a for a in actions if a.get("severity") == "alta"]
    media = [a for a in actions if a.get("severity") == "media"]
    info  = [a for a in actions if a.get("severity") == "info"]

    lines: list[str] = []
    for a in alta:
        lines.append(f"PRIORITARIO — {a.get('title','')}: {a.get('detail','')}")
    for a in media:
        lines.append(f"{a.get('title','')}: {a.get('detail','')}")
    for a in info:
        lines.append(a.get("title", ""))
    if cola_msg:
        lines.append(cola_msg)

    return ("Acciones de ByteNova para hoy, señor:\n"
            + "\n".join(f"- {l}" for l in lines if l))


if __name__ == "__main__":
    print(daily_actions())
