"""
ByteNova — generador de mensajes de prospección para LinkedIn.

Dado un prospecto (nombre, empresa, cargo), produce los 3 mensajes del plan de
90 días, personalizados con Gemini:
  1. connection → nota de solicitud de conexión (límite 300 car. de LinkedIn)
  2. followup   → mensaje tras aceptar la conexión (3-5 días después)
  3. pitch      → mensaje cuando el prospecto responde con su dolor operativo

El usuario revisa y envía manualmente — JARVIS no toca LinkedIn directamente.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_BASE = Path(__file__).resolve().parent.parent
_API_CONFIG = _BASE / "config" / "api_keys.json"

_PERFIL_PATH = _BASE / "config" / "perfil.json"
GEMINI_MODEL = "gemini-2.5-flash"


def _cargar_perfil() -> dict[str, Any]:
    """Datos personales del usuario, desde `config/perfil.json`.

    Viven fuera del código a propósito: este repositorio es público y el cargo,
    la empresa actual y los logros de alguien no tienen por qué estar en él.
    `config/` entero está en .gitignore; la plantilla es `perfil.example.json`.

    Si el archivo falta, se devuelven valores neutros en vez de fallar: el
    módulo sigue generando mensajes, solo que genéricos, y el aviso dice qué
    hacer. Romper la funcionalidad por un archivo de configuración ausente
    sería peor que generar un mensaje soso.
    """
    try:
        datos = json.loads(_PERFIL_PATH.read_text(encoding="utf-8"))
        if isinstance(datos, dict):
            return datos
    except FileNotFoundError:
        print("[Mensajes] ⚠️ Falta config/perfil.json — mensajes genéricos.")
        print("           Créalo con: cp config/perfil.example.json config/perfil.json")
    except Exception as exc:
        print(f"[Mensajes] ⚠️ config/perfil.json ilegible ({exc!r}); mensajes genéricos.")
    return {}


def _perfil_como_texto(perfil: dict[str, Any]) -> str:
    lineas = perfil.get("perfil_profesional") or []
    if isinstance(lineas, str):
        lineas = [lineas]
    lineas = [f"- {l}" for l in lineas if isinstance(l, str) and l.strip()]
    return "\n".join(lineas) if lineas else "- (sin perfil configurado)"

# Plantillas base (plan de 90 días, sección 06). Gemini las personaliza.
_TEMPLATES = """\
PLANTILLA 1 — SOLICITUD DE CONEXIÓN:
"Hola [Nombre], te encontré por tu rol en [empresa]. Trabajo en el área de datos
y prevención de fraude en el sector movilidad, automatizando procesos operativos.
Me interesa conectar con personas que enfrentan retos similares."

PLANTILLA 2 — TRAS ACEPTAR (3-5 días después):
"Gracias por conectar [Nombre]. Una pregunta rápida, sin ánimo de venderte nada:
¿cuál es hoy el proceso manual que más horas le drena a tu equipo? Lo pregunto
porque automatizando revisión de documentos y alertas de fraude logré liberar
cerca del 60% del tiempo de un equipo. Tengo curiosidad si están en algo parecido."

PLANTILLA 3 — SI RESPONDEN CON EL DOLOR:
"Eso suena exactamente al tipo de problema que más he resuelto. ¿Te suena agendar
30 minutos esta semana para revisarlo? Sin venta: si veo que puedo ayudar te lo
digo, y si no, también. Aquí mi calendario: [link]"
"""

_PROMPT = """\
Eres un asistente que redacta mensajes de prospección B2B en LinkedIn para {autor}.

CONTEXTO DEL AUTOR:
{perfil}
- Su enlace para agendar: {calendly}

PROSPECTO AL QUE ESCRIBIRLE:
- Nombre: {name}
- Empresa: {company}
- Cargo: {role}
{extra}

PLANTILLAS BASE — personalízalas para ESTE prospecto:
{templates}

REGLAS ESTRICTAS:
- Mensaje 1 (connection): MÁXIMO 280 caracteres. Personalizado al cargo y empresa del prospecto. Es la nota de la solicitud de conexión.
- Mensaje 2 (followup): una pregunta genuina sobre el dolor operativo del área del prospecto. Natural, conversacional.
- Mensaje 3 (pitch): ofrece la reunión de 30 min e incluye textualmente este enlace: {calendly}
- Español neutro y profesional de Colombia. Cero venta agresiva. Cero superlativos vacíos. Cero emojis.
- Usa el nombre de pila del prospecto, no el nombre completo.
- Si no hay empresa o cargo, redacta de forma natural sin inventar datos.

Devuelve EXCLUSIVAMENTE un objeto JSON válido, sin texto adicional, sin markdown:
{{"connection": "...", "followup": "...", "pitch": "..."}}
"""


def _get_api_key() -> str:
    with open(_API_CONFIG, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _extract_json(text: str) -> dict[str, str]:
    """Pull a JSON object out of the model response, tolerating code fences."""
    text = text.strip()
    # Strip ```json ... ``` fences if present.
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)
    return json.loads(text)


def generate_messages(name: str,
                       company: str = "",
                       role: str = "",
                       extra_context: str = "") -> dict[str, Any]:
    """Generate the 3 outreach messages for a prospect.

    Returns {"ok": True, "messages": {connection, followup, pitch}}
    or       {"ok": False, "error": "..."} on failure.
    """
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "El prospecto necesita al menos un nombre."}

    perfil = _cargar_perfil()
    extra = f"- Contexto adicional: {extra_context.strip()}" if extra_context.strip() else ""
    prompt = _PROMPT.format(
        name=name,
        company=company.strip() or "(no especificada)",
        role=role.strip() or "(no especificado)",
        extra=extra,
        templates=_TEMPLATES,
        autor=perfil.get("nombre_completo") or "el usuario",
        perfil=_perfil_como_texto(perfil),
        calendly=perfil.get("calendly") or "(sin enlace configurado)",
    )

    try:
        from google import genai
        client = genai.Client(api_key=_get_api_key())
        resp = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        raw = (resp.text or "").strip()
    except Exception as exc:
        return {"ok": False, "error": f"Error llamando a Gemini: {exc!r}"}

    if not raw:
        return {"ok": False, "error": "Gemini devolvió una respuesta vacía."}

    try:
        data = _extract_json(raw)
    except Exception:
        return {"ok": False, "error": "No pude interpretar la respuesta del modelo.", "raw": raw[:500]}

    messages = {
        "connection": str(data.get("connection", "")).strip(),
        "followup":   str(data.get("followup", "")).strip(),
        "pitch":      str(data.get("pitch", "")).strip(),
    }
    if not all(messages.values()):
        return {"ok": False, "error": "El modelo no devolvió los 3 mensajes completos.", "raw": raw[:500]}

    # Safety net: ensure the connection note respects LinkedIn's 300-char limit.
    if len(messages["connection"]) > 300:
        messages["connection"] = messages["connection"][:297].rstrip() + "..."

    return {"ok": True, "messages": messages}


if __name__ == "__main__":
    import sys
    r = generate_messages(
        name=sys.argv[1] if len(sys.argv) > 1 else "María Gómez",
        company=sys.argv[2] if len(sys.argv) > 2 else "CrediYa",
        role=sys.argv[3] if len(sys.argv) > 3 else "Gerente de Riesgo",
    )
    print(json.dumps(r, ensure_ascii=False, indent=2))
