"""
Las tools de diseño 3D que ve el modelo.

Mismo patrón que `nova/api/tools.py`: formato Gemini, prefijo propio
(`nova_design*`) para no chocar con nada, y **siempre devuelven texto** —
quien las llama es el bucle de la sesión de voz y una excepción ahí corta la
conversación.

Son tres y no quince a propósito. El modelo elige mal cuando tiene veinte
tools parecidas; aquí decide entre «imágenes», «3D» y «mover cosas en
Blender», que es una distinción que cualquiera hace bien. El detalle fino
(«gira 30 grados» vs «zoom x2») lo resuelve el parser, que es determinista y
no cuesta una llamada al modelo.
"""

from __future__ import annotations

from nova.logging_setup import get_logger

_log = get_logger("designer")

__all__ = ["DESIGNER_TOOL_DECLARATIONS", "DESIGNER_TOOL_NAMES",
           "execute_designer_tool"]


DESIGNER_TOOL_DECLARATIONS = [
    {
        "name": "nova_design",
        "description": (
            "Diseño visual 2D: genera conceptos de producto a partir de una "
            "descripción, hace variantes de un concepto y recuerda cuál eligió "
            "el usuario. Acciones: 'concept' (generar N conceptos de lo que "
            "describa el usuario — pon la descripción en 'brief'), 'variant' "
            "(otra versión del concepto elegido, con la instrucción en "
            "'brief': «más elegante», «estilo industrial negro mate»), "
            "'select' (el usuario elige un concepto — su número en 'which'), "
            "'sketch' (convertir un boceto en concepto — ruta en 'image'), "
            "'resume' (retomar el diseño anterior), 'status' (cómo va todo), "
            "'tasks' (qué se está generando ahora mismo). "
            "Úsala cuando el usuario pida diseñar, imaginar o dibujar un "
            "objeto, o pida variantes de uno."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING",
                           "description": "concept | variant | select | sketch | resume | status | tasks"},
                "brief": {"type": "STRING",
                          "description": "Qué diseñar, o la instrucción para la variante"},
                "count": {"type": "INTEGER",
                          "description": "Cuántos conceptos (defecto 4)"},
                "style": {"type": "STRING",
                          "description": "Estilo: minimalista, industrial negro mate, elegante, madera…"},
                "which": {"type": "STRING",
                          "description": "Número del concepto a elegir (1, 2, 3…)"},
                "image": {"type": "STRING", "description": "Ruta de un boceto o imagen"},
                "name": {"type": "STRING", "description": "Nombre del proyecto"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "nova_model3d",
        "description": (
            "Convierte imágenes en modelos 3D y exporta archivos. Acciones: "
            "'convert' (el concepto elegido, o la imagen de 'image', pasa a "
            "malla 3D y se abre en Blender), 'export' (guardar el diseño como "
            "STL para impresión 3D, OBJ o GLB — formato en 'format', destino "
            "opcional en 'path'), 'print' (versión lista para imprimir, "
            "exporta STL). "
            "Úsala cuando el usuario diga «conviértelo en 3D», «genera el "
            "modelo», «exporta el STL» o «quiero imprimirlo»."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "convert | export | print"},
                "image": {"type": "STRING",
                          "description": "Ruta de la imagen a convertir (opcional)"},
                "format": {"type": "STRING", "description": "stl | obj | glb"},
                "path": {"type": "STRING",
                         "description": "Dónde guardar el archivo exportado (opcional)"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "nova_blender",
        "description": (
            "Controla la escena 3D en Blender hablando normal. Pásale la "
            "orden del usuario TAL CUAL en 'command' y ella la interpreta: "
            "«gíralo 45 grados», «zoom x2», «acércame la parte inferior», "
            "«vista frontal», «escala al 50%», «grosor a 3 mm», «redondea los "
            "bordes», «duplica la pieza», «separa las piezas», «vista "
            "explotada», «aluminio negro», «cambia el color a rojo», "
            "«iluminación cálida», «render realista», «fondo transparente». "
            "Acciones especiales en 'action': 'open' (abrir Blender), 'close' "
            "(cerrarlo), 'info' (qué hay en la escena), 'view' (generar el "
            "visor 3D en el navegador). "
            "Úsala para CUALQUIER orden sobre el objeto que ya está en 3D."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {"type": "STRING",
                            "description": "La orden del usuario, literal"},
                "action": {"type": "STRING",
                           "description": "open | close | info | view (opcional)"},
            },
            "required": [],
        },
    },
]

DESIGNER_TOOL_NAMES = {tool["name"] for tool in DESIGNER_TOOL_DECLARATIONS}


def execute_designer_tool(name: str, args: dict) -> str:
    """Ejecuta una tool del Designer. SIEMPRE devuelve texto."""
    try:
        return _dispatch(name, args or {})
    except Exception as exc:
        _log.error("tool %s falló: %r", name, exc, exc_info=True)
        return f"El diseñador falló: {exc}"


def _dispatch(name: str, args: dict) -> str:
    from nova.designer import get_designer
    designer = get_designer()

    if not designer.settings.enable_designer:
        return "El módulo de diseño 3D está desactivado en mi configuración."

    if name == "nova_design":
        return _design_tool(designer, args)
    if name == "nova_model3d":
        return _model3d_tool(designer, args)
    if name == "nova_blender":
        return _blender_tool(designer, args)
    return f"Herramienta de diseño desconocida: {name}"


def _design_tool(designer, args: dict) -> str:
    accion = (args.get("action") or "").lower().strip()
    brief = (args.get("brief") or "").strip()

    if accion in ("concept", "conceptos", "generate", "design"):
        if not brief:
            return "Dime qué quieres que diseñe."
        cantidad = int(args.get("count") or 4)
        nombre = (args.get("name") or "").strip()
        if nombre:
            designer.new_project(nombre, brief=brief,
                                 style=args.get("style") or "")
        resultado = designer.concepts(brief, count=cantidad,
                                      style=args.get("style") or "")
        if not resultado.get("ok"):
            return f"No pude generar los conceptos: {resultado.get('error')}"
        return (f"Estoy generando {cantidad} concepto(s) de «{brief}». "
                f"Tardo aproximadamente {cantidad * 40} segundos; te aviso "
                f"cuando estén.")

    if accion in ("variant", "variante", "refine", "refinar"):
        if not brief:
            return "Dime cómo quieres la variante: más elegante, más simple…"
        resultado = designer.refine(brief, count=int(args.get("count") or 1))
        if not resultado.get("ok"):
            return f"No pude hacer la variante: {resultado.get('error')}"
        return f"Voy con una versión «{brief}». Te aviso en cuanto esté."

    if accion in ("select", "elegir", "usar"):
        cual = args.get("which") or brief
        if not cual:
            return "Dime qué concepto quieres usar: el 1, el 2…"
        resultado = designer.select_concept(cual)
        if not resultado.get("ok"):
            return resultado.get("error", "no pude elegir ese concepto")
        return (f"{resultado['label'].capitalize()} seleccionado. "
                f"¿Lo convierto en 3D?")

    if accion in ("sketch", "boceto"):
        imagen = args.get("image") or ""
        if not imagen:
            return "Pásame la ruta del boceto."
        proyecto = designer.project(name=brief[:40] or "boceto")
        from nova.designer import concept
        try:
            creados = concept.sketch_to_concept(proyecto, imagen, brief,
                                                style=args.get("style") or "")
            return f"Del boceto salieron {len(creados)} concepto(s)."
        except Exception as exc:
            return f"No pude interpretar el boceto: {exc}"

    if accion in ("resume", "retomar", "continuar"):
        return designer.resume()

    if accion in ("status", "estado", "doctor"):
        return designer.doctor()

    if accion in ("tasks", "tareas", "cola"):
        return designer.say_tasks()

    return ("No conozco esa acción de diseño. Puedo: concept, variant, "
            "select, sketch, resume, status, tasks.")


def _model3d_tool(designer, args: dict) -> str:
    accion = (args.get("action") or "").lower().strip()

    if accion in ("convert", "convertir", "3d", "model"):
        resultado = designer.to_3d(source=args.get("image") or "")
        if not resultado.get("ok"):
            return f"No pude convertirlo en 3D: {resultado.get('error')}"
        return ("Estoy generando el modelo 3D. Tarda cerca de un minuto y "
                "cuando esté lo abro en Blender.")

    if accion in ("export", "exportar", "print", "imprimir"):
        formato = (args.get("format") or
                   ("stl" if accion in ("print", "imprimir") else "stl")).lower()
        proyecto = designer.project(create_if_missing=False)
        if proyecto is None:
            return "Todavía no hay ningún diseño que exportar."
        from nova.designer import exports
        try:
            ruta = exports.export(proyecto, formato,
                                  destino=args.get("path") or None,
                                  bridge=designer.bridge)
        except Exception as exc:
            return f"No pude exportarlo: {exc}"
        from nova.designer.paths import relative
        extra = (" Está listo para el laminador."
                 if formato == "stl" else "")
        return f"Exportado a {formato.upper()}: {relative(ruta)}.{extra}"

    return "No conozco esa acción. Puedo: convert, export, print."


def _blender_tool(designer, args: dict) -> str:
    accion = (args.get("action") or "").lower().strip()
    orden = (args.get("command") or "").strip()

    if accion == "open":
        resultado = designer.open_blender()
        if not resultado.get("ok"):
            return f"No pude abrir Blender: {resultado.get('error')}"
        return "Blender abierto con tu diseño."

    if accion == "close":
        designer.bridge.stop(force=True)
        return "He cerrado Blender."

    if accion in ("info", "escena", "scene"):
        try:
            datos = designer.bridge.send("scene_info", {}, timeout=60)
        except Exception as exc:
            return f"No pude mirar la escena: {exc}"
        if not datos.get("ok"):
            return f"No pude mirar la escena: {datos.get('error')}"
        piezas = datos.get("objects", [])
        if not piezas:
            return "La escena está vacía."
        detalle = ", ".join(
            f"{p['name']}{'' if p['visible'] else ' (oculta)'}" for p in piezas[:8])
        tamano = datos.get("bounds", {}).get("size", [])
        medidas = (f" Mide {tamano[0]*100:.1f} × {tamano[1]*100:.1f} × "
                   f"{tamano[2]*100:.1f} cm." if len(tamano) == 3 else "")
        return f"Hay {len(piezas)} pieza(s): {detalle}.{medidas}"

    if accion in ("view", "visor", "webgl"):
        proyecto = designer.project(create_if_missing=False)
        if proyecto is None:
            return "No hay ningún diseño abierto."
        from nova.designer import viewer
        try:
            ruta = viewer.build_webgl_viewer(proyecto)
        except Exception as exc:
            return f"No pude generar el visor: {exc}"
        return f"Visor listo: ábrelo en el navegador — {ruta}"

    if not orden:
        return ("Dime qué quieres hacer con el modelo. Por ejemplo: gíralo 45 "
                "grados, zoom x2, aluminio negro, exporta STL.")

    resultado = designer.command(orden)
    return resultado.get("say", "Hecho.")
