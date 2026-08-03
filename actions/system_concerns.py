"""JARVIS — chequeo de preocupaciones / estado de situación.

Revisa, bajo demanda, qué cosas no andan bien y deberían inquietar al señor:
  · ByteNova   — token de LinkedIn, cola de posts, publicaciones fallidas
  · Plan       — días sin actividad en el plan de 90 días
  · Sistema    — tarea programada, espacio en disco, errores recientes
  · Correo     — correos de oportunidad sin leer
  · Calendario — reuniones inminentes

Devuelve un informe que JARVIS lee con su tono: atento y sereno, preocupado
sin alarmar. Se invoca SOLO cuando el señor pregunta ("¿todo bien?", "¿alguna
novedad?", "¿algo que le preocupe?"). JARVIS no interrumpe por su cuenta.

Cada chequeo es defensivo: si un área falla, se omite y el resto sigue.
"""
from __future__ import annotations

import datetime as _dt
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

_BASE = Path(__file__).resolve().parent.parent
if str(_BASE) not in sys.path:
    sys.path.insert(0, str(_BASE))

# severidad: "alta" (urge), "media" (conviene mirarlo), "info" (menor)
_RANK = {"alta": 0, "media": 1, "info": 2}


def _add(items: list[dict], area: str, severity: str, title: str, detail: str) -> None:
    items.append({"area": area, "severity": severity, "title": title, "detail": detail})


# ---------------------------------------------------------------------------
# ByteNova — LinkedIn, cola de posts, publicaciones fallidas
# ---------------------------------------------------------------------------
def _check_bytenova(items: list[dict]) -> None:
    try:
        from web.bytenova_publisher import linkedin_status
        st = linkedin_status()
        if not st.get("connected"):
            _add(items, "ByteNova", "alta", "LinkedIn no está conectado",
                 "La publicación automática no funcionará hasta reconectarlo.")
        elif st.get("expired"):
            _add(items, "ByteNova", "alta", "El token de LinkedIn caducó",
                 "Hay que volver a correr setup_linkedin.py para renovarlo.")
        elif st.get("expires_in_days", 999) <= 7:
            _add(items, "ByteNova", "media",
                 f"El token de LinkedIn vence en {st['expires_in_days']} días",
                 "Conviene renovarlo pronto para no cortar la publicación.")
    except Exception:
        pass

    try:
        from web.bytenova_posts import queue_status
        q = queue_status()
        if q.get("total") and q.get("pending") == 0:
            _add(items, "ByteNova", "media", "La cola de posts está vacía",
                 "No quedan publicaciones programadas; conviene generar más tarjetas.")
        elif 0 < q.get("pending", 0) <= 2:
            _add(items, "ByteNova", "info",
                 f"Quedan {q['pending']} posts en la cola",
                 "Conviene preparar más antes de que se agoten.")
    except Exception:
        pass

    try:
        log = _BASE / "config" / "bytenova_publish.log"
        if log.exists():
            lineas = log.read_text(encoding="utf-8", errors="replace").splitlines()
            fallos = [l for l in lineas[-40:] if "FALLÓ" in l or "FALLO" in l]
            if fallos:
                _add(items, "ByteNova", "alta", "Una publicación falló",
                     "El registro muestra un intento de publicación fallido — "
                     "conviene revisarlo.")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Plan de 90 días — inactividad y pendientes urgentes
# ---------------------------------------------------------------------------
def _check_plan(items: list[dict]) -> None:
    try:
        from web.portal_store import compute_actions
        for a in compute_actions().get("actions", []):
            tipo = a.get("type")
            if tipo == "inactivity" and a.get("severity") == "alta":
                _add(items, "Plan", "alta",
                     a.get("title", "Días sin actividad registrada"),
                     a.get("detail", "El plan se rompe si se saltan días."))
            elif tipo in ("followup", "pitch") and a.get("severity") == "alta":
                _add(items, "Plan", "media", a.get("title", ""), a.get("detail", ""))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sistema — tarea programada, disco, errores recientes
# ---------------------------------------------------------------------------
def _check_system(items: list[dict]) -> None:
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "ByteNovaPublisher"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            _add(items, "Sistema", "media",
                 "La tarea de publicación no está instalada",
                 "El publicador automático no se disparará; conviene reinstalarla.")
    except Exception:
        pass

    try:
        total, _used, free = shutil.disk_usage(str(_BASE))
        free_gb = free / (1024 ** 3)
        if free_gb < 3:
            _add(items, "Sistema", "alta",
                 f"Queda muy poco espacio en disco: {free_gb:.1f} GB",
                 "Conviene liberar espacio cuanto antes.")
        elif free_gb < 8:
            _add(items, "Sistema", "media",
                 f"El disco va quedando justo: {free_gb:.1f} GB libres",
                 "Conviene vigilarlo.")
    except Exception:
        pass

    try:
        err = _BASE / "err.log"
        if err.exists() and err.stat().st_size > 0:
            edad_h = (_dt.datetime.now().timestamp() - err.stat().st_mtime) / 3600
            if edad_h < 24:
                _add(items, "Sistema", "media", "Hay errores recientes registrados",
                     "El archivo err.log se actualizó en las últimas 24 horas.")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Correo y calendario
# ---------------------------------------------------------------------------
def _check_mail_calendar(items: list[dict]) -> None:
    try:
        from actions.gmail_inbox import get_inbox
        inbox = get_inbox(max_results=30, days=14)
        if inbox.get("ok"):
            sin_leer = [m for m in inbox.get("messages", [])
                        if m.get("priority") == "oportunidad" and m.get("unread")]
            if sin_leer:
                quien = sin_leer[0].get("from_name", "alguien")
                _add(items, "Correo", "media",
                     f"{len(sin_leer)} correo(s) de oportunidad sin leer",
                     f"El más reciente es de {quien}; conviene no dejarlo enfriar.")
    except Exception:
        pass

    try:
        from actions.calendar_tool import _list_events, _today_range, _fmt_local_time
        ahora = _dt.datetime.now().astimezone()
        proximas = []
        for ev in _list_events(*_today_range()):
            iso = (ev.get("start") or {}).get("dateTime")
            if not iso:
                continue
            try:
                inicio = _dt.datetime.fromisoformat(iso)
            except Exception:
                continue
            minutos = (inicio - ahora).total_seconds() / 60
            if 0 <= minutos <= 90:
                proximas.append((ev.get("summary") or "(sin título)",
                                 _fmt_local_time(iso)))
        if proximas:
            titulo, hora = proximas[0]
            _add(items, "Calendario", "media",
                 f"Reunión pronto: {titulo} a las {hora}",
                 "Comienza en menos de hora y media.")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Informe
# ---------------------------------------------------------------------------
def _gather() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    _check_bytenova(items)
    _check_plan(items)
    _check_system(items)
    _check_mail_calendar(items)
    items.sort(key=lambda c: _RANK.get(c["severity"], 9))
    return items


def system_concerns(parameters: dict | None = None, **_) -> str:
    """Informe de preocupaciones para que JARVIS lo lea con su tono de mayordomo."""
    try:
        items = _gather()
    except Exception as exc:
        return f"No logré completar el chequeo de situación, señor. Detalle: {exc!r}"

    if not items:
        return ("Todo en orden, señor. He revisado la publicación de ByteNova, "
                "su plan, el sistema y su correo, y no encuentro nada que le deba "
                "inquietar.")

    alta  = [c for c in items if c["severity"] == "alta"]
    resto = [c for c in items if c["severity"] != "alta"]

    lines: list[str] = []
    if alta:
        lines.append("Señor, hay algo que de verdad me inquieta:")
        for c in alta:
            lines.append(f"- [{c['area']}] {c['title']}. {c['detail']}")
    if resto:
        lines.append("Y un par de cosas menores que prefiero comentarle:"
                      if alta else
                      "Señor, nada crítico, pero prefiero que lo sepa:")
        for c in resto:
            lines.append(f"- [{c['area']}] {c['title']}. {c['detail']}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(system_concerns())
