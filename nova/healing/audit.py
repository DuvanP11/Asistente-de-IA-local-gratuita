"""Auditoría del self-healing: qué se detectó, qué se hizo y cómo acabó.

Un JSONL por día en `logs/self_healing/`. JSONL y no un log de texto porque
esto se lee con `jq` y con `ledger.py`, no con los ojos — y porque una línea
corrupta no se lleva por delante el archivo entero.

Se escribe SIEMPRE, incluso cuando la reparación se rechaza por riesgo o la
corta el circuit breaker. Un registro que solo guarda lo que se ejecutó no
sirve para entender por qué el sistema no hizo nada.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")
_lock = threading.Lock()

# Campos del §17 del pliego. Se escriben todos, aunque vayan vacíos: un
# esquema estable es lo que hace que el archivo se pueda consultar.
_CAMPOS = [
    "timestamp", "event_id", "kind", "detected_problem", "diagnosis",
    "confidence", "risk", "proposed_action", "executed_action",
    "files_changed", "commands_executed", "tests", "result", "rollback",
    "health_before", "health_after", "notes",
]


def _carpeta() -> Path:
    try:
        from nova.settings import get_settings
        base = Path(get_settings().logs_dir)
    except Exception:
        base = Path(__file__).resolve().parent.parent.parent / "logs"
    carpeta = base / "self_healing"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def _redactar(valor: Any) -> Any:
    """Quita secretos antes de escribir. Recursivo por listas y dicts."""
    if isinstance(valor, str):
        try:
            from nova.security import redact
            return redact(valor)
        except Exception:
            return valor
    if isinstance(valor, dict):
        return {k: _redactar(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_redactar(v) for v in valor]
    return valor


def nuevo_id() -> str:
    """Identificador de incidente, legible y ordenable."""
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def registrar(kind: str, **campos: Any) -> str:
    """Escribe un evento y devuelve su event_id.

    `kind` es el tipo: health, diagnosis, repair, rollback, breaker, skip.
    """
    evento: dict[str, Any] = {c: None for c in _CAMPOS}
    evento["timestamp"] = datetime.now().isoformat(timespec="seconds")
    evento["event_id"] = campos.pop("event_id", None) or nuevo_id()
    evento["kind"] = kind
    for k, v in campos.items():
        evento[k] = _redactar(v)

    linea = json.dumps(evento, ensure_ascii=False, default=str)
    ruta = _carpeta() / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
    try:
        with _lock:
            # 'a' con una sola llamada write: en POSIX una escritura menor
            # que PIPE_BUF en modo append es atómica, así que dos procesos
            # de Flux no se entrelazan las líneas.
            with ruta.open("a", encoding="utf-8") as fh:
                fh.write(linea + "\n")
    except Exception as exc:
        _log.error("no pude escribir la auditoría: %r", exc)
    return evento["event_id"]


def leer(dias: int = 7, kind: str | None = None,
         limite: int = 500) -> list[dict]:
    """Eventos recientes, del más nuevo al más viejo."""
    carpeta = _carpeta()
    archivos = sorted(carpeta.glob("*.jsonl"), reverse=True)[:max(1, dias)]
    eventos: list[dict] = []
    for archivo in archivos:
        try:
            for linea in reversed(archivo.read_text(encoding="utf-8").splitlines()):
                if not linea.strip():
                    continue
                try:
                    ev = json.loads(linea)
                except json.JSONDecodeError:
                    continue        # una línea rota no invalida el resto
                if kind and ev.get("kind") != kind:
                    continue
                eventos.append(ev)
                if len(eventos) >= limite:
                    return eventos
        except Exception as exc:
            _log.debug("auditoría ilegible en %s: %r", archivo.name, exc)
    return eventos


def resumen(dias: int = 7) -> dict:
    """Cuentas rápidas para el dashboard y para /repair_status."""
    eventos = leer(dias=dias, limite=5000)
    reparaciones = [e for e in eventos if e.get("kind") == "repair"]
    exitosas = [e for e in reparaciones if e.get("result") == "ok"]
    return {
        "eventos": len(eventos),
        "reparaciones": len(reparaciones),
        "exitosas": len(exitosas),
        "fallidas": len(reparaciones) - len(exitosas),
        "rollbacks": len([e for e in eventos if e.get("rollback")]),
        "ultimo_diagnostico": next(
            (e for e in eventos if e.get("kind") == "diagnosis"), None),
        "ultima_reparacion": reparaciones[0] if reparaciones else None,
    }
