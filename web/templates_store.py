"""
ByteNova — almacén de plantillas de mensajes.

Guarda plantillas reutilizables por categoría: solicitudes y seguimientos de
LinkedIn, publicaciones, correos, respuestas a clientes. El usuario las edita
desde el Módulo de Plantillas del portal.

Persistencia en config/bytenova_templates.json. En el primer arranque se
siembra con las plantillas del plan de 90 días.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

_BASE = Path(__file__).resolve().parent.parent
_PATH = _BASE / "config" / "bytenova_templates.json"
_LOCK = threading.Lock()

_CALENDLY = "https://calendly.com/bytenova38/30min"

# Categorías → etiqueta legible.
CATEGORIES: dict[str, str] = {
    "linkedin_conexion":    "Solicitud de conexión (LinkedIn)",
    "linkedin_seguimiento": "Seguimiento (LinkedIn)",
    "linkedin_cierre":      "Cierre / agendar (LinkedIn)",
    "linkedin_post":        "Publicación de LinkedIn",
    "correo":               "Correo electrónico",
    "respuesta_cliente":    "Respuesta a cliente",
    "otro":                 "Otro",
}

# Plantillas iniciales. [Nombre] / [empresa] / [proceso] son marcadores a reemplazar.
# Tono: consultivo, curioso, valor primero, cero presión de venta.
_SEED: list[dict[str, str]] = [
    # --- Solicitudes de conexión (máx. 300 caracteres) ---
    {
        "category": "linkedin_conexion",
        "name": "Conexión · observación operativa",
        "body": ("Hola [Nombre]. Vi tu rol en [empresa] y quise conectar: trabajo "
                 "automatizando procesos operativos y detección de fraude en el sector "
                 "movilidad. Me gusta cruzar notas con gente de operaciones sobre qué "
                 "funciona y qué no. Sin agenda — un gusto sumarte a mi red."),
    },
    {
        "category": "linkedin_conexion",
        "name": "Conexión · mismo terreno",
        "body": ("Hola [Nombre], conecto contigo porque seguramente conoces bien un dolor "
                 "que trabajo a diario: procesos manuales que se comen las horas del "
                 "equipo. Me dedico a automatizarlos. Me encantaría tenerte en mi red e "
                 "intercambiar ideas en algún momento."),
    },
    # --- Seguimientos (tras aceptar la conexión) ---
    {
        "category": "linkedin_seguimiento",
        "name": "Seguimiento · la pregunta honesta",
        "body": ("Gracias por conectar, [Nombre]. Una pregunta honesta, sin venderte nada: "
                 "si pudieras quitarle a tu equipo UNA tarea manual mañana mismo, ¿cuál "
                 "sería? Lo pregunto porque me dedico justo a eso — y casi siempre esa "
                 "respuesta revela algo automatizable en un par de semanas."),
    },
    {
        "category": "linkedin_seguimiento",
        "name": "Seguimiento · el insight",
        "body": ("Gracias por aceptar, [Nombre]. Algo que veo seguido en operaciones: el "
                 "\"siempre lo hemos hecho así\" suele esconder 10 o más horas semanales "
                 "recuperables. ¿En [empresa] hay algún proceso que todos saben que es "
                 "lento, pero nadie ha tenido el tiempo de arreglar?"),
    },
    # --- Cierre (cuando el prospecto revela un dolor) ---
    {
        "category": "linkedin_cierre",
        "name": "Cierre · diagnóstico cómodo",
        "body": ("Eso que cuentas lo he resuelto varias veces, [Nombre]. Te propongo algo "
                 "sin compromiso: 30 minutos para mapear ese proceso. Si veo que se puede "
                 "automatizar, te digo cómo y qué costo tendría; si no, te lo digo igual y "
                 f"te ahorro la vuelta. Mi agenda: {_CALENDLY}"),
    },
    # --- Publicaciones de LinkedIn ---
    {
        "category": "linkedin_post",
        "name": "Post · tiempo recuperado",
        "body": ("Una hora de un analista vale. Diez horas a la semana en tareas "
                 "repetitivas, no.\n\nEn un proceso de revisión de documentos que "
                 "automaticé, el equipo recuperó cerca del 60% de su tiempo — el mismo "
                 "equipo, ahora enfocado en lo que sí importa.\n\nLa pregunta incómoda: "
                 "¿cuántas horas a la semana pierde tu equipo en algo que un script "
                 "haría en segundos?"),
    },
    {
        "category": "linkedin_post",
        "name": "Post · detección de fraude",
        "body": ("El fraude que más duele no es el grande. Es el pequeño, repetido, que "
                 "nadie alcanza a revisar a tiempo.\n\nCuando la detección pasa de 48 "
                 "horas a 10 minutos, el cálculo del estafador cambia por completo.\n\n"
                 "¿Tu operación detecta los patrones, o los descubre cuando ya pasaron?"),
    },
    # --- Correos ---
    {
        "category": "correo",
        "name": "Correo · primer contacto suave",
        "body": ("Hola [Nombre],\n\nTe escribo corto y al grano. Ayudo a equipos de "
                 "operaciones a automatizar procesos manuales: validaciones, "
                 "conciliaciones, reportes, alertas de fraude.\n\nNo te escribo para "
                 "venderte nada hoy. Si en [empresa] hay un proceso que sospechas que se "
                 "podría automatizar, te ofrezco 30 minutos para revisarlo, sin costo ni "
                 f"compromiso.\n\n¿Te sirve? Mi agenda: {_CALENDLY}\n\nDuvan · ByteNova"),
    },
    {
        "category": "correo",
        "name": "Correo · seguimiento post-reunión",
        "body": ("Hola [Nombre],\n\nGracias por los 30 minutos de hoy. Te resumo lo que "
                 "vimos: el proceso de [proceso] hoy depende de trabajo manual y es "
                 "automatizable en un Sprint de 2 semanas.\n\nTe adjunto una propuesta "
                 "corta de 1 página. Sin afán — revísala y me dices qué dudas te surgen.\n\n"
                 "Un saludo,\nDuvan · ByteNova"),
    },
    # --- Respuestas a cliente ---
    {
        "category": "respuesta_cliente",
        "name": "Respuesta · muestra interés",
        "body": ("Me alegra que te haga sentido, [Nombre]. El siguiente paso es cómodo: "
                 "una llamada de 30 minutos para mapear el proceso a fondo y darte una "
                 "propuesta concreta — alcance, tiempo y costo. Sin compromiso de avanzar. "
                 f"Elige el horario que te quede mejor: {_CALENDLY}"),
    },
    {
        "category": "respuesta_cliente",
        "name": "Respuesta · \"lo voy a pensar\"",
        "body": ("Claro, [Nombre], tómate el tiempo que necesites — una buena decisión no "
                 "se apura. Te dejo una sola idea para pensarlo mejor: el costo de no "
                 "automatizar no es cero, son las horas que el equipo sigue gastando cada "
                 "semana. Si quieres, te paso un cálculo rápido de cuánto sería en tu "
                 "caso, sin compromiso."),
    },
]


def _seed_store() -> dict[str, Any]:
    items = []
    for t in _SEED:
        items.append({
            "id":       "t_" + uuid.uuid4().hex[:10],
            "category": t["category"],
            "name":     t["name"],
            "body":     t["body"],
        })
    return {"templates": items}


def _load() -> dict[str, Any]:
    if not _PATH.exists():
        data = _seed_store()
        try:
            _PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return data
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        data.setdefault("templates", [])
        return data
    except Exception:
        return {"templates": []}


def _save(data: dict[str, Any]) -> None:
    tmp = _PATH.with_name(_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_PATH)


def list_templates() -> dict[str, Any]:
    with _LOCK:
        data = _load()
    return {"templates": data["templates"], "categories": CATEGORIES}


def add_template(category: str, name: str, body: str) -> dict[str, Any]:
    category = (category or "otro").strip()
    if category not in CATEGORIES:
        category = "otro"
    name = (name or "").strip()
    body = (body or "").strip()
    if not name or not body:
        raise ValueError("La plantilla necesita nombre y contenido.")
    t = {"id": "t_" + uuid.uuid4().hex[:10], "category": category, "name": name, "body": body}
    with _LOCK:
        data = _load()
        data["templates"].append(t)
        _save(data)
    return t


def update_template(template_id: str, category: Optional[str] = None,
                     name: Optional[str] = None, body: Optional[str] = None) -> Optional[dict[str, Any]]:
    with _LOCK:
        data = _load()
        for t in data["templates"]:
            if t["id"] == template_id:
                if category is not None and category in CATEGORIES:
                    t["category"] = category
                if name is not None:
                    t["name"] = name.strip()
                if body is not None:
                    t["body"] = body.strip()
                _save(data)
                return t
    return None


def delete_template(template_id: str) -> bool:
    with _LOCK:
        data = _load()
        before = len(data["templates"])
        data["templates"] = [t for t in data["templates"] if t["id"] != template_id]
        if len(data["templates"]) != before:
            _save(data)
            return True
    return False


if __name__ == "__main__":
    print(json.dumps(list_templates(), ensure_ascii=False, indent=2))
