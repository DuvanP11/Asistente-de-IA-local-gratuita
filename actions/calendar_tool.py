"""
Google Calendar tool for JARVIS.

Exposes a single entry point `calendar_query(parameters)` that the Gemini Live
tool dispatcher can call. Returns a compact string the model will read back to
the user. Designed for personal-account use (a Workspace personal calendar).
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from actions.google_auth import GoogleAuthError, get_credentials


def _service():
    creds = get_credentials(interactive=False)
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _fmt_local_time(iso: str) -> str:
    """Best-effort local-time formatter. Accepts 'YYYY-MM-DDTHH:MM:SS±ZZ:ZZ' or
    all-day 'YYYY-MM-DD'. Falls back to the raw string on parse error."""
    if not iso:
        return ""
    try:
        # All-day events come as YYYY-MM-DD.
        if "T" not in iso:
            return "todo el día"
        dt = _dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        # Convert to local tz.
        dt_local = dt.astimezone()
        return dt_local.strftime("%H:%M")
    except Exception:
        return iso


def _format_event_line(ev: dict[str, Any]) -> str:
    title = ev.get("summary") or "(sin título)"
    start = (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""
    end   = (ev.get("end")   or {}).get("dateTime") or (ev.get("end")   or {}).get("date") or ""
    location = ev.get("location")
    hangout = ev.get("hangoutLink") or (ev.get("conferenceData") or {}).get("entryPoints", [{}])[0].get("uri") if ev.get("conferenceData") else None

    parts = []
    s = _fmt_local_time(start)
    e = _fmt_local_time(end)
    if s == "todo el día":
        parts.append("(todo el día)")
    elif s and e:
        parts.append(f"{s}–{e}")
    elif s:
        parts.append(s)
    parts.append(title)
    if location:
        parts.append(f"en {location}")
    if hangout:
        parts.append("(con enlace de videollamada)")
    return " · ".join(parts)


def _list_events(time_min: _dt.datetime, time_max: _dt.datetime, max_results: int = 25) -> list[dict[str, Any]]:
    svc = _service()
    res = svc.events().list(
        calendarId="primary",
        timeMin=time_min.isoformat(),
        timeMax=time_max.isoformat(),
        singleEvents=True,
        orderBy="startTime",
        maxResults=max_results,
    ).execute()
    return res.get("items", []) or []


def _today_range() -> tuple[_dt.datetime, _dt.datetime]:
    now = _dt.datetime.now().astimezone()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end   = start + _dt.timedelta(days=1)
    return start, end


def _tomorrow_range() -> tuple[_dt.datetime, _dt.datetime]:
    start, _ = _today_range()
    start = start + _dt.timedelta(days=1)
    end   = start + _dt.timedelta(days=1)
    return start, end


def _week_range() -> tuple[_dt.datetime, _dt.datetime]:
    """Legacy 'week': next 7 days from now."""
    start, _ = _today_range()
    end = start + _dt.timedelta(days=7)
    return start, end


def _this_week_range() -> tuple[_dt.datetime, _dt.datetime]:
    """Calendar week: Monday 00:00 of THIS week → next Monday 00:00."""
    today_start, _ = _today_range()
    monday = today_start - _dt.timedelta(days=today_start.weekday())
    return monday, monday + _dt.timedelta(days=7)


def _next_week_range() -> tuple[_dt.datetime, _dt.datetime]:
    """Calendar week: next Monday 00:00 → the Monday after, 00:00."""
    today_start, _ = _today_range()
    # weekday(): Mon=0, ..., Sun=6
    days_until_next_monday = 7 - today_start.weekday()
    next_monday = today_start + _dt.timedelta(days=days_until_next_monday)
    return next_monday, next_monday + _dt.timedelta(days=7)


def _two_weeks_range() -> tuple[_dt.datetime, _dt.datetime]:
    """Next 14 days from now."""
    start, _ = _today_range()
    return start, start + _dt.timedelta(days=14)


def _month_range() -> tuple[_dt.datetime, _dt.datetime]:
    """Next 30 days from now."""
    start, _ = _today_range()
    return start, start + _dt.timedelta(days=30)


def _from_now_range(hours: int = 4) -> tuple[_dt.datetime, _dt.datetime]:
    now = _dt.datetime.now().astimezone()
    return now, now + _dt.timedelta(hours=hours)


def _custom_range(start_date: str, end_date: str) -> tuple[_dt.datetime, _dt.datetime]:
    """Parse YYYY-MM-DD strings into local-tz datetimes covering inclusive day range."""
    s = _dt.datetime.strptime(start_date, "%Y-%m-%d")
    e = _dt.datetime.strptime(end_date,   "%Y-%m-%d")
    tz = _dt.datetime.now().astimezone().tzinfo
    start = s.replace(tzinfo=tz, hour=0, minute=0, second=0, microsecond=0)
    # end_date inclusive → add 1 day so events ON end_date are included
    end   = e.replace(tzinfo=tz, hour=0, minute=0, second=0, microsecond=0) + _dt.timedelta(days=1)
    return start, end


def _fmt_day(dt: _dt.datetime) -> str:
    """Format a date as 'lunes 13' in Spanish."""
    _DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"{_DAYS[dt.weekday()]} {dt.day}"


def _format_event_line_with_day(ev: dict[str, Any]) -> str:
    """Same as _format_event_line but prefixes the day of week, useful for
    multi-day ranges where the user needs to know which day each event is on."""
    start_raw = (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""
    day_label = ""
    if start_raw:
        try:
            if "T" in start_raw:
                d = _dt.datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone()
            else:
                d = _dt.datetime.strptime(start_raw, "%Y-%m-%d")
            day_label = _fmt_day(d) + " · "
        except Exception:
            pass
    return day_label + _format_event_line(ev)


def calendar_query(parameters: dict | None = None, **_) -> str:
    """Main entry point. `parameters` is the dict Gemini passes in the tool call.

    Supported parameters:
      scope: "today" (default) | "tomorrow" | "this_week" | "next_week" |
             "two_weeks" | "month" | "week" (legacy: next 7 days) |
             "next" (next `hours` hours) | "range" (use start_date/end_date)
      hours: int — only used when scope == "next"; default 4
      start_date / end_date: YYYY-MM-DD — only used when scope == "range" (inclusive)
    """
    parameters = parameters or {}
    scope = (parameters.get("scope") or "today").lower().strip()
    hours = int(parameters.get("hours") or 4)
    start_date = parameters.get("start_date")
    end_date   = parameters.get("end_date")

    multi_day = False  # whether to show day-of-week per event

    try:
        if scope == "tomorrow":
            time_min, time_max = _tomorrow_range()
            label = "mañana"
        elif scope == "this_week":
            time_min, time_max = _this_week_range()
            label = "esta semana"
            multi_day = True
        elif scope == "next_week":
            time_min, time_max = _next_week_range()
            label = "la semana próxima"
            multi_day = True
        elif scope == "two_weeks":
            time_min, time_max = _two_weeks_range()
            label = "las próximas dos semanas"
            multi_day = True
        elif scope == "month":
            time_min, time_max = _month_range()
            label = "los próximos 30 días"
            multi_day = True
        elif scope == "week":
            time_min, time_max = _week_range()
            label = "los próximos 7 días"
            multi_day = True
        elif scope == "next":
            time_min, time_max = _from_now_range(hours)
            label = f"las próximas {hours} horas"
        elif scope == "range":
            if not start_date or not end_date:
                return "Para un rango personalizado necesito start_date y end_date en formato YYYY-MM-DD, señor."
            time_min, time_max = _custom_range(start_date, end_date)
            label = f"el rango del {start_date} al {end_date}"
            multi_day = True
        else:  # today
            time_min, time_max = _today_range()
            label = "hoy"

        events = _list_events(time_min, time_max, max_results=100)
    except GoogleAuthError as exc:
        return f"No tengo autorización de Google en este momento. Detalle: {exc}"
    except HttpError as exc:
        return f"La API de Calendar respondió con un error: {exc.reason if hasattr(exc, 'reason') else exc}"
    except ValueError as exc:
        return f"Fecha inválida, señor: {exc}"
    except Exception as exc:
        return f"Error consultando el calendario: {exc!r}"

    if not events:
        return f"No tiene eventos para {label}, señor."

    formatter = _format_event_line_with_day if multi_day else _format_event_line
    lines = [formatter(ev) for ev in events]
    count = len(lines)
    word = "evento" if count == 1 else "eventos"
    body = "\n".join(f"- {ln}" for ln in lines)
    return f"Para {label} tiene {count} {word}, señor:\n{body}"


if __name__ == "__main__":
    # Quick CLI test.
    import sys
    scope = sys.argv[1] if len(sys.argv) > 1 else "today"
    print(calendar_query({"scope": scope}))
