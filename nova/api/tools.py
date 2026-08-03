"""
Tools nuevas que se añaden a las 29 que Nova ya tenía.

Se declaran aparte a propósito: `main.py` las concatena a su
`TOOL_DECLARATIONS` en vez de mezclarlas dentro. Así, si algo falla al
importar este módulo, Nova arranca con sus 29 tools de siempre y lo único
que se pierde son las nuevas.

Los nombres llevan prefijo `nova_` para que no puedan chocar nunca con una
tool existente ni con una futura.

El formato es el de Gemini (`"type": "OBJECT"` en mayúsculas), que es el que
consume la sesión Live.
"""

from __future__ import annotations

from nova.logging_setup import get_logger

_log = get_logger("app")


NOVA_TOOL_DECLARATIONS = [
    {
        "name": "nova_recall",
        "description": (
            "Busca en la memoria semántica de Nova por significado, no por "
            "palabras exactas. Úsala cuando el usuario pregunte por algo que "
            "se habló antes, por un proyecto, una persona o una decisión "
            "pasada, y no lo tengas en el contexto actual."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Qué buscar, en lenguaje natural"},
                "top_k": {"type": "INTEGER", "description": "Cuántos resultados (defecto 5)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "nova_note",
        "description": (
            "Guarda una observación en la memoria semántica de Nova, sin "
            "límite de tamaño. Para lo que no cabe en save_memory: detalles "
            "de una conversación, resultados de una tarea, contexto de trabajo. "
            "save_memory sigue siendo para datos cortos y permanentes."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Lo que hay que recordar"},
                "source": {"type": "STRING", "description": "De dónde viene (conversación, tarea, web…)"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "nova_shell",
        "description": (
            "Ejecuta un comando de terminal en el equipo y devuelve su salida. "
            "Los comandos destructivos están bloqueados y los peligrosos piden "
            "confirmación al usuario. Úsala para consultar el sistema, mover "
            "archivos, ejecutar herramientas de línea de comandos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {"type": "STRING", "description": "El comando exacto a ejecutar"},
                "cwd": {"type": "STRING", "description": "Carpeta donde ejecutarlo (opcional)"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "nova_code",
        "description": (
            "Escribe un script de Python para resolver una tarea, lo ejecuta y "
            "corrige sus propios errores hasta 3 veces. Devuelve el resultado "
            "real de la ejecución. Úsala para cálculos, procesar archivos, "
            "automatizar cosas. Si se indica save_to, guarda el script (mostrando "
            "las diferencias antes si el archivo ya existía)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "task": {"type": "STRING", "description": "Qué debe hacer el script"},
                "save_to": {"type": "STRING", "description": "Ruta donde guardarlo (opcional)"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "nova_browser",
        "description": (
            "Automatiza el navegador de Nova, que mantiene las sesiones "
            "iniciadas entre reinicios. Acciones: 'goto' (abrir URL), 'read' "
            "(leer el texto de la página), 'click', 'type', 'screenshot', "
            "'whatsapp' (enviar mensaje), 'gmail' (buscar correos). "
            "Es un navegador aparte del que usa browser_control."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "goto | read | click | type | screenshot | whatsapp | gmail"},
                "target": {"type": "STRING", "description": "URL, selector CSS, contacto o consulta según la acción"},
                "value": {"type": "STRING", "description": "Texto a escribir o mensaje a enviar"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "nova_report",
        "description": (
            "Genera un informe en PDF o Word, con gráficos si hay datos. "
            "Úsala cuando el usuario pida un informe, un resumen en documento, "
            "o exportar algo a PDF."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING", "description": "Título del informe"},
                "content": {"type": "STRING", "description": "Contenido en texto"},
                "format": {"type": "STRING", "description": "pdf (defecto) o docx"},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "nova_credential",
        "description": (
            "Obtiene una credencial de forma segura: la busca en Bitwarden o "
            "en el llavero del sistema y, si no está, se la pide al usuario. "
            "NUNCA devuelve la contraseña en el resultado — solo confirma que "
            "la tiene disponible para usarla. Úsala antes de automatizar algo "
            "que requiera iniciar sesión."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Nombre del servicio (gmail, github, banco…)"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "nova_status",
        "description": (
            "Diagnóstico de los sistemas internos de Nova: qué modelo está "
            "usando, si Ollama responde, cuánta memoria tiene guardada, si la "
            "persistencia funciona. Úsala si el usuario pregunta cómo estás o "
            "si algo no va bien."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
]

NOVA_TOOL_NAMES = {tool["name"] for tool in NOVA_TOOL_DECLARATIONS}


def execute_nova_tool(name: str, args: dict) -> str:
    """Ejecuta una tool de Nova. SIEMPRE devuelve texto, nunca lanza.

    Esta garantía es importante: quien la llama es el bucle de la sesión Live,
    y una excepción ahí corta la conversación entera.
    """
    try:
        return _dispatch(name, args or {})
    except Exception as exc:
        _log.error("tool %s falló: %r", name, exc, exc_info=True)
        return f"La herramienta {name} falló: {exc}"


def _dispatch(name: str, args: dict) -> str:
    from nova.api.facade import get_nova
    nova = get_nova()

    if name == "nova_recall":
        query = args.get("query", "")
        hits = nova.recall(query, top_k=int(args.get("top_k") or 5))
        if not hits:
            return f"No encuentro nada sobre «{query}» en mi memoria."
        return "\n".join(f"- {hit.text}" for hit in hits)

    if name == "nova_note":
        text = args.get("text", "")
        if not text:
            return "No me diste nada que recordar."
        nova.note(text, source=args.get("source") or "conversation")
        return "Anotado."

    if name == "nova_shell":
        result = nova.computer.run_shell(
            args.get("command", ""), cwd=args.get("cwd") or None)
        return result.summary()

    if name == "nova_code":
        result = nova.code.run(
            args.get("task", ""), save_to=args.get("save_to") or None)
        return result.summary()

    if name == "nova_browser":
        return _browser_tool(nova, args)

    if name == "nova_report":
        fmt = (args.get("format") or "pdf").lower()
        title = args.get("title", "Informe")
        sections = [{"text": args.get("content", "")}]
        path = (nova.reports.docx(title, sections) if fmt == "docx"
                else nova.reports.pdf(title, sections))
        return f"Informe generado: {path}"

    if name == "nova_credential":
        credential_name = args.get("name", "")
        try:
            credential = nova.credentials.get(credential_name)
            # El secreto no sale de aquí: solo se confirma que está disponible.
            return (f"Tengo la credencial de {credential_name} "
                    f"(usuario {credential.username or 'sin usuario'}, "
                    f"origen {credential.source}). No la digo en voz alta.")
        except Exception as exc:
            return str(exc)

    if name == "nova_status":
        return nova.doctor()

    return f"Herramienta desconocida: {name}"


def _browser_tool(nova, args: dict) -> str:
    action = (args.get("action") or "").lower().strip()
    target = args.get("target") or ""
    value = args.get("value") or ""

    if not nova.settings.enable_browser:
        return "El navegador está desactivado en la configuración."

    if action == "whatsapp":
        from nova.browser.tasks import whatsapp_send
        return whatsapp_send(target, value)

    if action == "gmail":
        from nova.browser.tasks import gmail_search
        return gmail_search(target or "is:unread")

    browser = nova.browser()

    if action == "goto":
        return f"Abierto: {browser.goto(target)}"
    if action == "read":
        text = browser.text(target or "body")
        return text[:3000] if text else "La página no tiene texto legible."
    if action == "click":
        return browser.click(selector=target) if target.startswith(("#", ".", "[")) \
            else browser.click(text=target)
    if action == "type":
        return browser.type(target, value, enter=True)
    if action == "screenshot":
        return f"Captura guardada en {browser.screenshot()}"

    return f"Acción de navegador no reconocida: {action!r}"
