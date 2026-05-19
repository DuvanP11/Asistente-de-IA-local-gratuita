"""
ByteNova — filtros configurables de la bandeja.

Clasifica cada correo en 3 niveles de prioridad:
  oportunidad → reservas de Calendly + correos con palabras de oportunidad
  normal      → correos directos sin señales especiales
  ruido       → alertas, marketing, digests (se ocultan en el portal)

Las listas de palabras/remitentes viven en config/inbox_filters.json y el
usuario las edita desde el portal. Si el archivo no existe, se usan DEFAULTS.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

_BASE = Path(__file__).resolve().parent.parent
_PATH = _BASE / "config" / "inbox_filters.json"
_LOCK = threading.Lock()

DEFAULTS: dict[str, list[str]] = {
    # Si el ASUNTO contiene alguna de estas → oportunidad (señal alta).
    "opportunity_keywords": [
        "reunión", "reunion", "agendar", "agenda", "cita",
        "cotización", "cotizacion", "presupuesto", "propuesta",
        "automatización", "automatizacion", "automatizar",
        "me interesa", "interesado", "interesa", "proyecto",
        "ayuda", "consultoría", "consultoria", "diagnóstico", "diagnostico",
    ],
    # Si el REMITENTE contiene alguno de estos → ruido (se oculta).
    "noise_senders": [
        "accounts.google.com",
        "marketing.base44.com",
        "base44.com",
    ],
    # Si el ASUNTO contiene alguno de estos → ruido (se oculta).
    "noise_keywords": [
        "alerta de seguridad", "newsletter", "credits", "competition",
        "partida de hoy", "perfil ha sido visitado", "añade a", "anade a",
    ],
}

_KEYS = list(DEFAULTS.keys())


def load_filters() -> dict[str, list[str]]:
    """Return the filter config, falling back to DEFAULTS for missing keys."""
    if not _PATH.exists():
        return {k: list(v) for k, v in DEFAULTS.items()}
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        out: dict[str, list[str]] = {}
        for k in _KEYS:
            v = data.get(k)
            if isinstance(v, list):
                out[k] = [str(x).strip() for x in v if str(x).strip()]
            else:
                out[k] = list(DEFAULTS[k])
        return out
    except Exception:
        return {k: list(v) for k, v in DEFAULTS.items()}


def save_filters(data: dict[str, Any]) -> dict[str, list[str]]:
    """Persist the filter config. Accepts lists or comma-separated strings."""
    clean: dict[str, list[str]] = {}
    for k in _KEYS:
        v = data.get(k, DEFAULTS[k])
        if isinstance(v, str):
            v = v.split(",")
        items = sorted({str(x).strip().lower() for x in v if str(x).strip()})
        clean[k] = items
    with _LOCK:
        _PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean


def classify(from_email: str, subject: str,
             filters: dict[str, list[str]] | None = None) -> dict[str, str]:
    """Classify one message.

    Returns {"priority": "oportunidad|normal|ruido", "tag": "RESERVA|SEÑAL|"}.
    Opportunity is checked FIRST so a real lead is never hidden as noise.
    """
    filters = filters or load_filters()
    fe   = (from_email or "").lower()
    subj = (subject or "").lower()

    # 1 — Oportunidad (gana siempre).
    if "calendly" in fe:
        return {"priority": "oportunidad", "tag": "RESERVA"}
    for kw in filters.get("opportunity_keywords", []):
        if kw and kw.lower() in subj:
            return {"priority": "oportunidad", "tag": "SEÑAL"}

    # 2 — Ruido.
    for s in filters.get("noise_senders", []):
        if s and s.lower() in fe:
            return {"priority": "ruido", "tag": ""}
    for kw in filters.get("noise_keywords", []):
        if kw and kw.lower() in subj:
            return {"priority": "ruido", "tag": ""}

    # 3 — Normal.
    return {"priority": "normal", "tag": ""}


if __name__ == "__main__":
    f = load_filters()
    print("Filtros activos:", json.dumps(f, ensure_ascii=False, indent=2))
    for fe, subj in [
        ("notifications@calendly.com", "Nueva reserva: Diagnóstico"),
        ("ceo@fintechx.com", "Me interesa una cotización"),
        ("no-reply@accounts.google.com", "Alerta de seguridad"),
        ("juan@empresa.com", "Hola, una consulta"),
    ]:
        print(f"  {fe[:30]:32} → {classify(fe, subj)}")
