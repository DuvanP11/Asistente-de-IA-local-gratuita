"""
ByteNova portal — data store.

Single-file JSON persistence for the 90-day plan tracker:
- Prospects moving through the sales funnel
- Daily ritual log (30 solicitudes / 10 seguimientos / 1 comentario)

Thread-safe via a module-level lock. Atomic writes via temp-file + replace so
a crash mid-write never corrupts the store.
"""

from __future__ import annotations

import datetime as _dt
import json
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

_BASE       = Path(__file__).resolve().parent.parent
_STORE_PATH = _BASE / "config" / "bytenova_portal.json"
_LOCK       = threading.Lock()

# ---------------------------------------------------------------------------
# Funnel definition
# ---------------------------------------------------------------------------
FUNNEL_STAGES: list[str] = [
    "identified",     # prospecto identificado
    "request_sent",   # solicitud de conexión enviada
    "accepted",       # aceptó la conexión
    "conversation",   # conversación real iniciada
    "meeting",        # reunión agendada
    "client",         # cliente cerrado
]

STAGE_LABELS: dict[str, str] = {
    "identified":   "Identificados",
    "request_sent": "Solicitudes enviadas",
    "accepted":     "Aceptadas",
    "conversation": "Conversaciones",
    "meeting":      "Reuniones",
    "client":       "Clientes",
}

# A prospect can also be marked lost; it's tracked but not part of the funnel bars.
EXTRA_STATUSES = ["lost"]
ALL_STATUSES   = FUNNEL_STAGES + EXTRA_STATUSES

# Daily ritual targets — straight from the 90-day plan PDF.
RITUAL_TARGETS: dict[str, int] = {
    "solicitudes":  30,
    "seguimientos": 10,
    "comentarios":  1,
}

# Plan kickoff (mirror of actions/plan_progress.PLAN_START).
PLAN_START = _dt.date(2026, 5, 12)
PLAN_DAYS  = 90


# ---------------------------------------------------------------------------
# Low-level persistence
# ---------------------------------------------------------------------------
def _empty_store() -> dict[str, Any]:
    return {"prospects": [], "ritual_log": {}}


def _load() -> dict[str, Any]:
    if not _STORE_PATH.exists():
        return _empty_store()
    try:
        data = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_store()
        data.setdefault("prospects", [])
        data.setdefault("ritual_log", {})
        return data
    except Exception:
        return _empty_store()


def _save(data: dict[str, Any]) -> None:
    tmp = _STORE_PATH.with_name(_STORE_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_STORE_PATH)


def _today_iso() -> str:
    return _dt.date.today().isoformat()


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Prospects
# ---------------------------------------------------------------------------
def _coerce_value(v: Any) -> int:
    """Parse a COP amount from anything the UI sends. Returns 0 on garbage."""
    if v is None or v == "":
        return 0
    try:
        # Allow "3.000.000", "3000000", "$3,000,000", 3000000
        s = str(v).replace("$", "").replace(".", "").replace(",", "").strip()
        return max(0, int(float(s)))
    except Exception:
        return 0


def add_prospect(name: str, company: str = "", role: str = "",
                  notes: str = "", value: Any = 0) -> dict[str, Any]:
    name = (name or "").strip()
    if not name:
        raise ValueError("El nombre del prospecto es obligatorio.")
    prospect = {
        "id":         "p_" + uuid.uuid4().hex[:10],
        "name":       name,
        "company":    (company or "").strip(),
        "role":       (role or "").strip(),
        "status":     "identified",
        "notes":      (notes or "").strip(),
        "value":      _coerce_value(value),
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    with _LOCK:
        data = _load()
        data["prospects"].append(prospect)
        _save(data)
    return prospect


def update_prospect(prospect_id: str,
                     status: Optional[str] = None,
                     notes: Optional[str] = None,
                     value: Any = None) -> Optional[dict[str, Any]]:
    if status is not None and status not in ALL_STATUSES:
        raise ValueError(f"Estado inválido: {status}")
    with _LOCK:
        data = _load()
        for p in data["prospects"]:
            if p["id"] == prospect_id:
                if status is not None:
                    p["status"] = status
                if notes is not None:
                    p["notes"] = notes.strip()
                if value is not None:
                    p["value"] = _coerce_value(value)
                p["updated_at"] = _now_iso()
                _save(data)
                return p
    return None


def delete_prospect(prospect_id: str) -> bool:
    with _LOCK:
        data = _load()
        before = len(data["prospects"])
        data["prospects"] = [p for p in data["prospects"] if p["id"] != prospect_id]
        if len(data["prospects"]) != before:
            _save(data)
            return True
    return False


def list_prospects() -> list[dict[str, Any]]:
    with _LOCK:
        return list(_load()["prospects"])


def get_prospect(prospect_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        for p in _load()["prospects"]:
            if p["id"] == prospect_id:
                return dict(p)
    return None


def set_prospect_messages(prospect_id: str, messages: dict[str, str]) -> Optional[dict[str, Any]]:
    """Store the generated outreach messages on the prospect record so they can
    be viewed again later without re-calling Gemini."""
    with _LOCK:
        data = _load()
        for p in data["prospects"]:
            if p["id"] == prospect_id:
                p["messages"] = {
                    "connection": str(messages.get("connection", "")),
                    "followup":   str(messages.get("followup", "")),
                    "pitch":      str(messages.get("pitch", "")),
                }
                p["messages_generated_at"] = _now_iso()
                p["updated_at"] = _now_iso()
                _save(data)
                return dict(p)
    return None


# ---------------------------------------------------------------------------
# Daily ritual
# ---------------------------------------------------------------------------
def set_ritual(date_iso: Optional[str] = None, **counts: int) -> dict[str, int]:
    """Set ritual counts for a day. Unknown keys are ignored. Negative clamped to 0."""
    date_iso = date_iso or _today_iso()
    with _LOCK:
        data = _load()
        day = data["ritual_log"].get(date_iso, {})
        for key in RITUAL_TARGETS:
            if key in counts and counts[key] is not None:
                day[key] = max(0, int(counts[key]))
        # ensure all keys present
        for key in RITUAL_TARGETS:
            day.setdefault(key, 0)
        data["ritual_log"][date_iso] = day
        _save(data)
        return dict(day)


def bump_ritual(key: str, delta: int = 1, date_iso: Optional[str] = None) -> dict[str, int]:
    """Increment (or decrement) a single ritual counter for a day."""
    if key not in RITUAL_TARGETS:
        raise ValueError(f"Contador inválido: {key}")
    date_iso = date_iso or _today_iso()
    with _LOCK:
        data = _load()
        day = data["ritual_log"].get(date_iso, {k: 0 for k in RITUAL_TARGETS})
        for k in RITUAL_TARGETS:
            day.setdefault(k, 0)
        day[key] = max(0, day[key] + delta)
        data["ritual_log"][date_iso] = day
        _save(data)
        return dict(day)


def get_ritual(date_iso: Optional[str] = None) -> dict[str, int]:
    date_iso = date_iso or _today_iso()
    with _LOCK:
        data = _load()
    day = data["ritual_log"].get(date_iso, {})
    return {k: int(day.get(k, 0)) for k in RITUAL_TARGETS}


# ---------------------------------------------------------------------------
# Aggregated portal payload
# ---------------------------------------------------------------------------
def _plan_position() -> dict[str, Any]:
    today = _dt.date.today()
    delta = (today - PLAN_START).days
    day   = delta + 1
    week  = (delta // 7) + 1 if delta >= 0 else 0
    return {
        "day":   day,
        "week":  week,
        "total": PLAN_DAYS,
        "in_range": 1 <= day <= PLAN_DAYS,
    }


def get_portal_data() -> dict[str, Any]:
    """Everything the portal UI needs in one payload."""
    with _LOCK:
        data = _load()
    prospects = list(data["prospects"])

    # Funnel counts.
    funnel: list[dict[str, Any]] = []
    for stage in FUNNEL_STAGES:
        funnel.append({
            "stage": stage,
            "label": STAGE_LABELS[stage],
            "count": sum(1 for p in prospects if p.get("status") == stage),
        })
    lost_count = sum(1 for p in prospects if p.get("status") == "lost")

    # Cumulative funnel: a prospect at "client" also passed through every prior
    # stage. The "reached" number is what the plan cares about.
    order_index = {s: i for i, s in enumerate(FUNNEL_STAGES)}
    for entry in funnel:
        idx = order_index[entry["stage"]]
        entry["reached"] = sum(
            1 for p in prospects
            if p.get("status") in FUNNEL_STAGES
            and order_index.get(p["status"], -1) >= idx
        )

    ritual_today = get_ritual()
    ritual = {
        k: {"done": ritual_today[k], "target": RITUAL_TARGETS[k]}
        for k in RITUAL_TARGETS
    }

    return {
        "plan":      _plan_position(),
        "funnel":    funnel,
        "lost":      lost_count,
        "ritual":    ritual,
        "prospects": prospects,
        "generated_at": _now_iso(),
    }


# ---------------------------------------------------------------------------
# "Acciones de hoy" — proactive daily action list computed from portal data
# ---------------------------------------------------------------------------
def _parse_iso(s: str) -> Optional[_dt.datetime]:
    try:
        return _dt.datetime.fromisoformat(s)
    except Exception:
        return None


# How many days in a status before it becomes an action item.
_FOLLOWUP_AFTER_DAYS = 3   # accepted → needs message 2
_PITCH_AFTER_DAYS    = 2   # conversation → needs the closing pitch
_INACTIVITY_DAYS     = 2   # no ritual logged → alert


def compute_actions() -> dict[str, Any]:
    """Compute today's recommended actions from the portal state.

    Each action: {type, severity (alta|media|info), title, detail, names[]}.
    """
    with _LOCK:
        data = _load()
    prospects  = data["prospects"]
    ritual_log = data["ritual_log"]
    now   = _dt.datetime.now().astimezone()
    today = now.date()

    actions: list[dict[str, Any]] = []

    # A — Seguimientos pendientes: aceptaron hace 3+ días.
    fu = []
    for p in prospects:
        if p.get("status") == "accepted":
            u = _parse_iso(p.get("updated_at", ""))
            if u and (now - u).days >= _FOLLOWUP_AFTER_DAYS:
                fu.append(p["name"])
    if fu:
        actions.append({
            "type": "followup", "severity": "alta",
            "title": f"{len(fu)} seguimiento(s) por enviar",
            "detail": "Aceptaron tu conexión hace 3+ días. Envíales el mensaje de seguimiento (mensaje 2).",
            "names": fu,
        })

    # B — Cierres pendientes: en conversación hace 2+ días.
    pc = []
    for p in prospects:
        if p.get("status") == "conversation":
            u = _parse_iso(p.get("updated_at", ""))
            if u and (now - u).days >= _PITCH_AFTER_DAYS:
                pc.append(p["name"])
    if pc:
        actions.append({
            "type": "pitch", "severity": "alta",
            "title": f"{len(pc)} conversación(es) para cerrar",
            "detail": "Llevan días en conversación. Envía el mensaje de cierre con tu Calendly.",
            "names": pc,
        })

    # C — Ritual del día.
    _singular = {"solicitudes": "solicitud", "seguimientos": "seguimiento", "comentarios": "comentario"}
    rt = ritual_log.get(today.isoformat(), {})
    pend_parts = []
    for k, target in RITUAL_TARGETS.items():
        done = int(rt.get(k, 0))
        rem = target - done
        if rem > 0:
            word = _singular.get(k, k) if rem == 1 else k
            pend_parts.append(f"{rem} {word}")
    if pend_parts:
        actions.append({
            "type": "ritual", "severity": "media",
            "title": "Ritual de hoy incompleto",
            "detail": "Te faltan: " + ", ".join(pend_parts) + ".",
            "names": [],
        })
    elif rt:
        actions.append({
            "type": "ritual", "severity": "info",
            "title": "Ritual de hoy completo ✓",
            "detail": "Cumpliste las metas del día. Bien hecho.",
            "names": [],
        })

    # D — Prospectos identificados sin mensajes generados.
    nomsg = [p["name"] for p in prospects
             if p.get("status") == "identified" and not p.get("messages")]
    if nomsg:
        actions.append({
            "type": "no_messages", "severity": "media",
            "title": f"{len(nomsg)} prospecto(s) sin mensajes",
            "detail": "Genera sus mensajes con el botón ✍️ antes de contactarlos.",
            "names": nomsg,
        })

    # E — Alerta de inactividad.
    if ritual_log:
        try:
            last = _dt.date.fromisoformat(max(ritual_log.keys()))
            gap = (today - last).days
            if gap >= _INACTIVITY_DAYS:
                actions.append({
                    "type": "inactivity", "severity": "alta",
                    "title": f"{gap} días sin actividad registrada",
                    "detail": "El plan se rompe si saltas días. Retoma el ritual hoy.",
                    "names": [],
                })
        except Exception:
            pass

    # Sort: alta → media → info.
    _rank = {"alta": 0, "media": 1, "info": 2}
    actions.sort(key=lambda a: _rank.get(a["severity"], 9))

    return {
        "actions":      actions,
        "plan":         _plan_position(),
        "generated_at": _now_iso(),
    }


# ---------------------------------------------------------------------------
# Módulo de ventas — cantidades, porcentajes y valores
# ---------------------------------------------------------------------------
PLAN_META_MES6 = 12_000_000  # COP — meta de mes 6 del plan de 90 días


def compute_sales() -> dict[str, Any]:
    """Sales module data: closed value, pipeline value, conversion rates."""
    with _LOCK:
        data = _load()
    prospects = data["prospects"]

    order_index = {s: i for i, s in enumerate(FUNNEL_STAGES)}

    def reached(stage: str) -> int:
        idx = order_index[stage]
        return sum(
            1 for p in prospects
            if p.get("status") in FUNNEL_STAGES
            and order_index.get(p.get("status"), -1) >= idx
        )

    def pct(a: float, b: float) -> float:
        return round(100.0 * a / b, 1) if b else 0.0

    clients      = [p for p in prospects if p.get("status") == "client"]
    closed_value = sum(int(p.get("value", 0) or 0) for p in clients)
    pipeline     = [p for p in prospects
                    if p.get("status") in FUNNEL_STAGES and p.get("status") != "client"]
    pipeline_value = sum(int(p.get("value", 0) or 0) for p in pipeline)

    r = {s: reached(s) for s in FUNNEL_STAGES}

    return {
        "clients_count":  len(clients),
        "closed_value":   closed_value,
        "avg_value":      round(closed_value / len(clients)) if clients else 0,
        "pipeline_count": len(pipeline),
        "pipeline_value": pipeline_value,
        "meta_mes6":      PLAN_META_MES6,
        "meta_pct":       pct(closed_value, PLAN_META_MES6),
        "conversion": {
            "solicitud_a_aceptada": pct(r["accepted"], r["request_sent"]),
            "aceptada_a_reunion":   pct(r["meeting"],   r["accepted"]),
            "reunion_a_cliente":    pct(r["client"],    r["meeting"]),
            "global":               pct(r["client"],    r["identified"]),
        },
        "reached":     r,
        "generated_at": _now_iso(),
    }


if __name__ == "__main__":
    # Quick smoke test.
    print("Funnel stages:", FUNNEL_STAGES)
    print("Portal data:", json.dumps(get_portal_data(), ensure_ascii=False, indent=2))
    print("Acciones:", json.dumps(compute_actions(), ensure_ascii=False, indent=2))
