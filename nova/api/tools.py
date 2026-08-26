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
        "name": "nova_buscar_codigo",
        "description": (
            "Busca dentro de un PROYECTO DE CÓDIGO por significado, no por "
            "palabra exacta: 'dónde se valida el token', 'qué maneja los "
            "reintentos'. Devuelve archivo, línea y el fragmento. "
            "Úsala ANTES de responder sobre el código de un proyecto o de "
            "proponer un cambio: leer archivos al azar no escala y esta "
            "búsqueda ya sabe dónde está cada cosa. "
            "La primera vez sobre un proyecto tarda (lo indexa entero); "
            "después es instantánea porque solo reprocesa lo que cambió. "
            "No sirve para buscar recuerdos personales — para eso, nova_recall."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "consulta": {
                    "type": "STRING",
                    "description": "Qué buscar, en lenguaje natural",
                },
                "proyecto": {
                    "type": "STRING",
                    "description": (
                        "Ruta del proyecto. Si se omite, se usa el de Nova."
                    ),
                },
            },
            "required": ["consulta"],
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
    {
        "name": "nova_vision",
        "description": (
            "Reconocimiento facial por la cámara del equipo, todo en local. "
            "Acciones: 'who' (¿quién está delante?), 'start' y 'stop' (encender "
            "o apagar la cámara), 'register' (memorizar la cara de alguien "
            "usando la cámara — pide su nombre en 'name'), 'compare' (¿son la "
            "misma persona dos fotos? — rutas en 'image1' e 'image2'), "
            "'identify' (¿quién sale en esta foto? — ruta en 'image1'), "
            "'people' (a quién conoces), 'forget' (olvidar a alguien). "
            "Úsala cuando el usuario pregunte quién está, te pida que le "
            "reconozcas, o quiera comparar caras."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "who | start | stop | register | compare | identify | people | forget",
                },
                "name": {"type": "STRING", "description": "Nombre de la persona (register, forget)"},
                "image1": {"type": "STRING", "description": "Ruta de la primera imagen"},
                "image2": {"type": "STRING", "description": "Ruta de la segunda imagen (compare)"},
            },
            "required": ["action"],
        },
    },
]

def _designer_declarations() -> list:
    """Tools de diseño 3D, si el módulo está disponible y activo.

    Se cargan aparte y dentro de un try por la misma razón que estas se
    separaron de las 29 originales: si el paquete `designer` falla al
    importar, lo único que se pierde son sus tres tools.
    """
    try:
        from nova.settings import get_settings
        if not get_settings().enable_designer:
            return []
        from nova.designer.tools import DESIGNER_TOOL_DECLARATIONS
        return list(DESIGNER_TOOL_DECLARATIONS)
    except Exception as exc:
        _log.debug("tools del Designer no disponibles: %r", exc)
        return []


def _healing_declarations() -> list:
    """Tools de autodiagnóstico, si el módulo está disponible y activo."""
    try:
        from nova.settings import get_settings
        if not get_settings().enable_self_healing:
            return []
        from nova.healing.tools import HEALING_TOOL_DECLARATIONS
        return list(HEALING_TOOL_DECLARATIONS)
    except Exception as exc:
        _log.debug("tools de self-healing no disponibles: %r", exc)
        return []


NOVA_TOOL_DECLARATIONS += _designer_declarations()
NOVA_TOOL_DECLARATIONS += _healing_declarations()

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

    # Las de diseño se atienden en su propio módulo, que sabe de proyectos,
    # cola y Blender. Aquí solo se reenvía.
    if name.startswith(("nova_design", "nova_model3d", "nova_blender")):
        from nova.designer.tools import (DESIGNER_TOOL_NAMES,
                                         execute_designer_tool)
        if name in DESIGNER_TOOL_NAMES:
            return execute_designer_tool(name, args)

    # La salud se atiende en su propio módulo por el mismo motivo: si el
    # paquete `healing` falla, lo único que se pierde es saber cómo está.
    if name == "nova_health":
        from nova.healing.tools import execute_healing_tool
        return execute_healing_tool(name, args)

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

    if name == "nova_buscar_codigo":
        return _buscar_codigo(args)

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

    if name == "nova_vision":
        return _vision_tool(nova, args)

    return f"Herramienta desconocida: {name}"


def _vision_tool(nova, args: dict) -> str:
    """Traduce la tool de visión a frases que Nova pueda decir en voz alta.

    Devuelve texto natural, no JSON: lo que sale de aquí se lee en alto.
    """
    action = (args.get("action") or "").lower().strip()

    if not nova.settings.enable_vision:
        return "La visión está desactivada en mi configuración."

    try:
        from nova.vision import (
            get_camera, get_recognizer, compare_faces,
            start_camera, stop_camera, identify_current_person, list_people,
            forget_person,
        )
    except Exception as exc:
        return f"No tengo el módulo de visión disponible: {exc}"

    if action in ("who", "current", "current-person"):
        estado = identify_current_person()
        if estado.get("error"):
            return f"No pude mirar por la cámara: {estado['error']}"
        if estado.get("recognized"):
            return (f"Delante de la cámara está {estado['person']}, "
                    f"con un {estado['confidence']:.0f}% de confianza.")
        if estado.get("camera_running"):
            return "Hay cámara pero no reconozco a nadie ahora mismo."
        return "La cámara no está encendida."

    if action == "start":
        r = start_camera()
        return ("Cámara encendida, ya estoy mirando." if r.get("ok")
                else f"No pude encender la cámara: {r.get('error')}")

    if action == "stop":
        stop_camera()
        return "Cámara apagada."

    if action == "register":
        nombre = (args.get("name") or "").strip()
        if not nombre:
            return "Dime el nombre de la persona que quieres que memorice."

        imagenes = [p for p in (args.get("image1"), args.get("image2")) if p]
        if not imagenes:
            camara = get_camera()
            if not camara.running:
                arranque = camara.start()
                if not arranque.get("ok"):
                    return f"No pude usar la cámara: {arranque.get('error')}"
                import time as _t
                _t.sleep(1.5)
            frame = camara.capture_frame()
            if frame is None:
                return "La cámara no me dio ninguna imagen."
            imagenes = [frame]

        r = get_recognizer().register(nombre, imagenes)
        if not r.get("ok"):
            fallos = "; ".join(r.get("rejected", [])) or r.get("error", "")
            return f"No pude registrar a {nombre}: {fallos}"
        return (f"Listo, ya reconozco a {nombre}. "
                f"Tengo {r['total_images']} foto(s) suyas.")

    if action == "compare":
        img1, img2 = args.get("image1"), args.get("image2")
        if not img1 or not img2:
            return "Necesito las rutas de las dos imágenes que quieres comparar."
        r = compare_faces(img1, img2)
        if r.get("error"):
            return f"No pude compararlas: {r['error']}"
        if r["same_person"]:
            return (f"Sí, es la misma persona. Confianza del "
                    f"{r['confidence']:.0f}%, distancia {r['distance']}.")
        return (f"No, son personas distintas. Confianza del "
                f"{r['confidence']:.0f}%, distancia {r['distance']}.")

    if action in ("identify", "search"):
        imagen = args.get("image1")
        if not imagen:
            return "Dime qué imagen quieres que mire."
        r = get_recognizer().search(imagen)
        if r.get("error"):
            return f"No pude identificarla: {r['error']}"
        if r.get("found"):
            return (f"Es {r['name']}, con un {r['confidence']:.0f}% "
                    f"de confianza.")
        cercano = r.get("closest")
        return ("No reconozco a esa persona."
                + (f" A quien más se parece es a {cercano}, pero no lo suficiente."
                   if cercano else ""))

    if action == "people":
        gente = list_people()
        if not gente:
            return "Todavía no tengo a nadie registrado."
        detalle = ", ".join(f"{p['name']} ({p['images']} fotos)" for p in gente)
        return f"Conozco a {len(gente)} persona(s): {detalle}."

    if action == "forget":
        nombre = (args.get("name") or "").strip()
        if not nombre:
            return "Dime a quién quieres que olvide."
        r = forget_person(nombre)
        return (f"Ya no reconozco a {nombre}." if r.get("ok")
                else f"No pude olvidarlo: {r.get('error')}")

    return (f"No conozco esa acción de visión: {action!r}. "
            f"Puedo: who, start, stop, register, compare, identify, people, forget.")


def _buscar_codigo(args: dict) -> str:
    """Búsqueda semántica dentro de un proyecto.

    Indexa al vuelo si hace falta. La primera vez sobre un proyecto grande
    tarda un minuto largo; después el hash de cada archivo evita reprocesar
    lo que no cambió, así que la búsqueda es inmediata.

    Devuelve texto plano y no JSON porque quien lee esto es el modelo de voz:
    `archivo:línea` es lo que necesita para hablar del código y para pasárselo
    después a nova_code.
    """
    consulta = (args.get("consulta") or "").strip()
    if not consulta:
        return "Necesito qué buscar."

    try:
        from nova.code import CodeIndex
        from nova.settings import get_settings
        raiz = args.get("proyecto") or str(get_settings().base_dir)
        indice = CodeIndex(raiz)

        stats = indice.stats()
        if not stats.get("trozos"):
            informe = indice.indexar()
            if not informe.get("ok", True):
                return (f"Indexé {informe['proyecto']} pero {informe['fallidos']} "
                        f"fragmentos no se guardaron. Revisa el log.")

        hits = indice.buscar(consulta, top_k=6)
        if not hits:
            return f"No encontré nada sobre «{consulta}» en {indice.proyecto}."

        lineas = [f"En {indice.proyecto}, sobre «{consulta}»:"]
        for h in hits:
            simbolo = f" — {h.simbolo}" if h.simbolo else ""
            lineas.append(f"\n▸ {h.ubicacion()}{simbolo}")
            fragmento = h.texto.strip()
            if len(fragmento) > 500:
                fragmento = fragmento[:500] + "\n…"
            lineas.append(fragmento)
        return "\n".join(lineas)
    except Exception as exc:
        return f"No pude buscar en el código: {exc}"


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
