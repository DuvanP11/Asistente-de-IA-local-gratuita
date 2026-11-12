"""Memoria de incidentes: qué le pasó a Nova y qué funcionó aquella vez.

La idea, tomada de la base de fixes conocidos de `self-healing-agents`: la
segunda vez que ocurre un fallo no hay que diagnosticarlo desde cero. Si
"Connection refused en el puerto de Ollama" se arregló catorce veces
arrancando Ollama y ninguna falló, esa es la primera opción, no una
hipótesis.

La pieza que lo hace posible es la **firma**: un hash del síntoma, no del
mensaje. Los mensajes traen PIDs, rutas y direcciones de memoria que cambian
en cada ocurrencia — `_ModuleLock('nova.brain.ollama_client') at 5434113104`
y `... at 5188156624` son el mismo fallo. Si la firma no los normaliza, cada
aparición parece un incidente nuevo y la memoria no sirve para nada.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")

# Ruido que cambia entre ocurrencias del MISMO fallo.
_RUIDO = [
    (re.compile(r"0x[0-9a-fA-F]+"), "<addr>"),
    (re.compile(r"\bat \d{6,}\b"), "at <addr>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\b"), "<ts>"),
    (re.compile(r"\bPID \d+\b", re.I), "PID <n>"),
    (re.compile(r"\b\d{4,}\b"), "<n>"),
    (re.compile(r"(/[\w.\-]+){2,}"), "<path>"),
    (re.compile(r"\s+"), " "),
]


def firma(texto: str, prefijo: str = "") -> str:
    """Hash estable del síntoma, con el ruido variable normalizado."""
    limpio = str(texto or "").strip()
    for patron, reemplazo in _RUIDO:
        limpio = patron.sub(reemplazo, limpio)
    limpio = limpio.lower()[:400]
    h = hashlib.sha1(f"{prefijo}|{limpio}".encode("utf-8")).hexdigest()[:16]
    return h


@dataclass
class Incidente:
    firma: str
    titulo: str
    sintomas: str = ""
    causa_raiz: str = ""
    veces: int = 1
    primera_vez: float = field(default_factory=time.time)
    ultima_vez: float = field(default_factory=time.time)
    resuelto: bool = False

    def to_dict(self) -> dict:
        return {
            "firma": self.firma, "titulo": self.titulo,
            "sintomas": self.sintomas, "causa_raiz": self.causa_raiz,
            "veces": self.veces, "primera_vez": self.primera_vez,
            "ultima_vez": self.ultima_vez, "resuelto": self.resuelto,
        }


def _db():
    from nova.persistence.db import get_db
    db = get_db()
    db.migrate()
    return db


# ── Incidentes ────────────────────────────────────────────────────────

def registrar_incidente(f: str, titulo: str, sintomas: str = "",
                        causa_raiz: str = "") -> Incidente:
    """Anota una ocurrencia. Si ya existía, suma una vez."""
    db = _db()
    ahora = time.time()
    fila = db.query_one("SELECT * FROM healing_incidents WHERE firma=?", (f,))
    if fila is None:
        db.execute(
            "INSERT INTO healing_incidents (firma, titulo, sintomas, causa_raiz,"
            " veces, primera_vez, ultima_vez, resuelto) VALUES (?,?,?,?,1,?,?,0)",
            (f, titulo[:200], sintomas[:2000], causa_raiz[:500], ahora, ahora))
        return Incidente(firma=f, titulo=titulo, sintomas=sintomas,
                         causa_raiz=causa_raiz, primera_vez=ahora,
                         ultima_vez=ahora)

    db.execute(
        "UPDATE healing_incidents SET veces=veces+1, ultima_vez=?, "
        " causa_raiz=CASE WHEN ?<>'' THEN ? ELSE causa_raiz END WHERE firma=?",
        (ahora, causa_raiz, causa_raiz[:500], f))
    return Incidente(
        firma=f, titulo=fila["titulo"], sintomas=fila["sintomas"],
        causa_raiz=causa_raiz or fila["causa_raiz"], veces=fila["veces"] + 1,
        primera_vez=fila["primera_vez"], ultima_vez=ahora,
        resuelto=bool(fila["resuelto"]))


def incidente(f: str) -> Incidente | None:
    fila = _db().query_one("SELECT * FROM healing_incidents WHERE firma=?", (f,))
    if fila is None:
        return None
    return Incidente(
        firma=fila["firma"], titulo=fila["titulo"], sintomas=fila["sintomas"],
        causa_raiz=fila["causa_raiz"], veces=fila["veces"],
        primera_vez=fila["primera_vez"], ultima_vez=fila["ultima_vez"],
        resuelto=bool(fila["resuelto"]))


def marcar_resuelto(f: str, resuelto: bool = True) -> None:
    _db().execute("UPDATE healing_incidents SET resuelto=? WHERE firma=?",
                  (1 if resuelto else 0, f))


def incidentes(limite: int = 50, solo_abiertos: bool = False) -> list[Incidente]:
    sql = "SELECT * FROM healing_incidents"
    if solo_abiertos:
        sql += " WHERE resuelto=0"
    sql += " ORDER BY ultima_vez DESC LIMIT ?"
    return [Incidente(
        firma=r["firma"], titulo=r["titulo"], sintomas=r["sintomas"],
        causa_raiz=r["causa_raiz"], veces=r["veces"],
        primera_vez=r["primera_vez"], ultima_vez=r["ultima_vez"],
        resuelto=bool(r["resuelto"])) for r in _db().query(sql, (limite,))]


# ── Reparaciones ──────────────────────────────────────────────────────

def registrar_reparacion(f: str, accion: str, *, event_id: str = "",
                         parametros: dict | None = None, riesgo: str = "LOW",
                         confianza: float = 0.0, diagnostico: str = "",
                         archivos: list | None = None,
                         comandos: list | None = None,
                         pruebas: list | None = None,
                         resultado: str = "", rollback: bool = False,
                         health_before: int | None = None,
                         health_after: int | None = None,
                         backup_dir: str = "") -> int:
    """Guarda el intento entero, haya salido bien o mal.

    Los fallos importan tanto como los aciertos: `exito_de()` necesita el
    denominador o daría 100% de éxito a una reparación que funcionó una vez
    de cinco.
    """
    cur = _db().execute(
        "INSERT INTO healing_repairs (firma, event_id, accion, parametros,"
        " riesgo, confianza, diagnostico, archivos, comandos, pruebas,"
        " resultado, rollback, health_before, health_after, backup_dir,"
        " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f, event_id, accion,
         json.dumps(parametros or {}, ensure_ascii=False, default=str),
         riesgo, float(confianza), diagnostico[:2000],
         json.dumps(archivos or [], ensure_ascii=False, default=str),
         json.dumps(comandos or [], ensure_ascii=False, default=str),
         json.dumps(pruebas or [], ensure_ascii=False, default=str),
         resultado, 1 if rollback else 0, health_before, health_after,
         backup_dir, time.time()))
    return int(cur.lastrowid or 0)


def reparaciones(f: str, limite: int = 20) -> list[dict]:
    filas = _db().query(
        "SELECT * FROM healing_repairs WHERE firma=? ORDER BY created_at DESC"
        " LIMIT ?", (f, limite))
    return [dict(r) for r in filas]


def exito_de(f: str, accion: str | None = None) -> dict[str, Any]:
    """Historial de éxito de las reparaciones de este incidente.

    Devuelve `{intentos, exitos, ratio, mejor_accion}`. Sin intentos previos
    el ratio es None, no 0: "nunca se ha probado" y "nunca ha funcionado"
    llevan a decisiones opuestas.
    """
    sql = "SELECT accion, resultado FROM healing_repairs WHERE firma=?"
    params: tuple = (f,)
    if accion:
        sql += " AND accion=?"
        params = (f, accion)
    filas = _db().query(sql, params)
    if not filas:
        return {"intentos": 0, "exitos": 0, "ratio": None, "mejor_accion": None}

    por_accion: dict[str, list[int]] = {}
    for r in filas:
        por_accion.setdefault(r["accion"], []).append(
            1 if r["resultado"] == "ok" else 0)

    intentos = len(filas)
    exitos = sum(sum(v) for v in por_accion.values())
    mejor, mejor_ratio = None, -1.0
    for acc, votos in por_accion.items():
        ratio = sum(votos) / len(votos)
        # A igualdad de ratio gana la más probada: 1 de 1 no vale lo que 9 de 9.
        if ratio > mejor_ratio or (ratio == mejor_ratio and mejor and
                                   len(votos) > len(por_accion[mejor])):
            mejor, mejor_ratio = acc, ratio
    return {
        "intentos": intentos,
        "exitos": exitos,
        "ratio": exitos / intentos,
        "mejor_accion": mejor if mejor_ratio > 0 else None,
        "ratio_mejor": mejor_ratio if mejor_ratio >= 0 else None,
        "por_accion": {k: {"intentos": len(v), "exitos": sum(v)}
                       for k, v in por_accion.items()},
    }


def stats() -> dict:
    db = _db()
    inc = db.query_one("SELECT COUNT(*) AS n, SUM(resuelto) AS r "
                       "FROM healing_incidents") or {}
    rep = db.query_one("SELECT COUNT(*) AS n, "
                       " SUM(CASE WHEN resultado='ok' THEN 1 ELSE 0 END) AS ok,"
                       " SUM(rollback) AS rb FROM healing_repairs") or {}
    return {
        "incidentes": inc["n"] or 0,
        "resueltos": inc["r"] or 0,
        "reparaciones": rep["n"] or 0,
        "exitosas": rep["ok"] or 0,
        "rollbacks": rep["rb"] or 0,
    }
