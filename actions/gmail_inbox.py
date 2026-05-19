"""
ByteNova — lector de bandeja de Gmail (bytenova38@gmail.com).

Lee los correos recientes de la bandeja de entrada y los clasifica para el
portal. La señal más valiosa son las reservas de Calendly (alguien agendó un
diagnóstico = posible cliente).

Solo lectura — JARVIS nunca envía ni borra nada desde aquí.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from actions.google_auth import GoogleAuthError, get_gmail_credentials
from actions.inbox_filters import classify, load_filters

_FROM_RE = re.compile(r'^\s*"?([^"<]*?)"?\s*<?([^<>]*@[^<>]*)>?\s*$')

# Zero-width / invisible characters that email marketers pad snippets with.
_NOISE_CHARS = re.compile(r'[​-‏‪-‮⁠﻿­͏]')


def _clean(text: str) -> str:
    return _NOISE_CHARS.sub("", text or "").strip()


def _service():
    creds = get_gmail_credentials(interactive=False)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _parse_from(raw: str) -> tuple[str, str]:
    """'Nombre <correo@x.com>' → ('Nombre', 'correo@x.com')."""
    m = _FROM_RE.match(raw or "")
    if m:
        name  = (m.group(1) or "").strip()
        email = (m.group(2) or "").strip()
        return (name or email, email)
    return (raw or "(desconocido)", raw or "")


def get_inbox(max_results: int = 30, days: int = 21) -> dict[str, Any]:
    """Return recent inbox messages, newest first, classified by priority.

    Each message carries `priority` (oportunidad|normal|ruido) and `tag`.
    {"ok": True, "messages": [...], "counts": {...}}  or  {"ok": False, "error": "..."}
    """
    try:
        filters = load_filters()
        svc = _service()
        listing = svc.users().messages().list(
            userId="me",
            q=f"in:inbox newer_than:{days}d",
            maxResults=max_results,
        ).execute()
        ids = listing.get("messages", []) or []

        items: list[dict[str, Any]] = []
        for entry in ids:
            msg = svc.users().messages().get(
                userId="me",
                id=entry["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            ).execute()
            headers = {
                h["name"].lower(): h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }
            name, email = _parse_from(headers.get("from", ""))
            subject = _clean(headers.get("subject", "")) or "(sin asunto)"
            try:
                ts = int(msg.get("internalDate", "0")) / 1000
            except Exception:
                ts = 0.0
            dt = _dt.datetime.fromtimestamp(ts).astimezone() if ts else None
            cls = classify(email, subject, filters)
            items.append({
                "id":         entry["id"],
                "from_name":  name,
                "from_email": email,
                "subject":    subject,
                "snippet":    _clean(msg.get("snippet", "")),
                "date":       dt.strftime("%d/%m %H:%M") if dt else "",
                "ts":         ts,
                "priority":   cls["priority"],
                "tag":        cls["tag"],
                "unread":     "UNREAD" in (msg.get("labelIds") or []),
            })

        items.sort(key=lambda x: x["ts"], reverse=True)
        counts = {
            "oportunidad": sum(1 for i in items if i["priority"] == "oportunidad"),
            "normal":      sum(1 for i in items if i["priority"] == "normal"),
            "ruido":       sum(1 for i in items if i["priority"] == "ruido"),
        }
        return {"ok": True, "messages": items, "counts": counts}

    except GoogleAuthError as exc:
        return {"ok": False, "error": f"Autorización de Gmail pendiente: {exc}"}
    except HttpError as exc:
        return {"ok": False, "error": f"Error de la API de Gmail: {exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


if __name__ == "__main__":
    import json
    print(json.dumps(get_inbox(), ensure_ascii=False, indent=2))
