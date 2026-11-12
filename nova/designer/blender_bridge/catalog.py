"""
Catálogo compartido: materiales, colores, iluminación y vistas.

Este archivo lo importan **los dos lados** del puente: `addon_server.py`, que
corre dentro de Blender, y `commands.py`, que corre dentro de Nova. Por eso no
importa `bpy` ni nada de `nova.*`: es Python pelado a propósito.

Tenerlo separado evita el fallo silencioso más probable de todo el módulo: que
el parser reconozca «madera clara» y Blender no sepa qué es, o al revés. Si el
nombre está aquí, funciona en ambos lados.

Los valores de los materiales están pensados para el Principled BSDF y salen
de mirar referencias reales, no de números redondos: un aluminio anodizado
negro es metálico con rugosidad media, no un negro mate puro.
"""

MATERIALES = {
    "aluminio negro":     dict(base_color=(0.05, 0.05, 0.055, 1), metallic=1.0, roughness=0.35),
    "aluminio":           dict(base_color=(0.62, 0.63, 0.65, 1), metallic=1.0, roughness=0.25),
    "acero":              dict(base_color=(0.55, 0.56, 0.58, 1), metallic=1.0, roughness=0.18),
    "plastico mate":      dict(base_color=(0.82, 0.82, 0.84, 1), metallic=0.0, roughness=0.75),
    "plastico negro":     dict(base_color=(0.04, 0.04, 0.04, 1), metallic=0.0, roughness=0.55),
    "plastico brillante": dict(base_color=(0.85, 0.85, 0.87, 1), metallic=0.0, roughness=0.15),
    "madera oscura":      dict(base_color=(0.10, 0.055, 0.03, 1), metallic=0.0, roughness=0.55),
    "madera clara":       dict(base_color=(0.55, 0.38, 0.20, 1), metallic=0.0, roughness=0.50),
    "vidrio":             dict(base_color=(0.95, 0.97, 1.00, 1), metallic=0.0, roughness=0.03,
                               transmission=1.0, ior=1.45),
    "goma":               dict(base_color=(0.06, 0.06, 0.06, 1), metallic=0.0, roughness=0.92),
    "laton":              dict(base_color=(0.72, 0.55, 0.22, 1), metallic=1.0, roughness=0.30),
    "cobre":              dict(base_color=(0.72, 0.35, 0.22, 1), metallic=1.0, roughness=0.28),
}

# Alias hablados → clave del catálogo. Se escriben sin acentos porque el
# parser normaliza antes de buscar.
MATERIAL_ALIASES = {
    "plastico": "plastico mate",
    "plástico mate": "plastico mate",
    "plástico negro": "plastico negro",
    "plástico brillante": "plastico brillante",
    "madera": "madera oscura",
    "metal": "aluminio",
    "cristal": "vidrio",
    "latón": "laton",
    "negro mate": "aluminio negro",
    "aluminio anodizado": "aluminio negro",
    "caucho": "goma",
    "inoxidable": "acero",
}

COLORES = {
    "rojo": (0.65, 0.05, 0.05, 1),
    "verde": (0.08, 0.50, 0.12, 1),
    "azul": (0.05, 0.15, 0.65, 1),
    "amarillo": (0.85, 0.70, 0.05, 1),
    "naranja": (0.85, 0.35, 0.03, 1),
    "blanco": (0.90, 0.90, 0.90, 1),
    "negro": (0.03, 0.03, 0.03, 1),
    "gris": (0.35, 0.35, 0.35, 1),
    "morado": (0.35, 0.08, 0.55, 1),
    "rosa": (0.85, 0.35, 0.55, 1),
    "marron": (0.18, 0.09, 0.04, 1),
    "beige": (0.75, 0.68, 0.55, 1),
}

ILUMINACION = {
    "estudio":   dict(key=(1.00, 1.00, 1.00), energia=400, fondo=0.35),
    "calida":    dict(key=(1.00, 0.82, 0.62), energia=380, fondo=0.25),
    "fria":      dict(key=(0.75, 0.85, 1.00), energia=380, fondo=0.25),
    "suave":     dict(key=(1.00, 0.97, 0.94), energia=220, fondo=0.55),
    "dramatica": dict(key=(1.00, 0.95, 0.90), energia=700, fondo=0.05),
}

ILUMINACION_ALIASES = {
    "cálida": "calida", "caliente": "calida", "warm": "calida",
    "fría": "fria", "cold": "fria", "cool": "fria",
    "studio": "estudio", "neutra": "estudio", "soft": "suave",
    "dramática": "dramatica", "dramatic": "dramatica",
}

# Vistas con nombre → (azimut, elevación) en grados.
VISTAS = {
    "frontal": (270.0, 0.0), "front": (270.0, 0.0),
    "trasera": (90.0, 0.0), "back": (90.0, 0.0),
    "lateral": (0.0, 0.0), "derecha": (0.0, 0.0), "side": (0.0, 0.0),
    "izquierda": (180.0, 0.0), "left": (180.0, 0.0),
    "superior": (270.0, 89.0), "top": (270.0, 89.0), "cenital": (270.0, 89.0),
    "inferior": (270.0, -89.0), "bottom": (270.0, -89.0),
    # 35.264° es el ángulo isométrico real: atan(1/√2).
    "isometrica": (45.0, 35.264), "isométrica": (45.0, 35.264),
    "iso": (45.0, 35.264),
    "perspectiva": (45.0, 25.0),
}

MATERIAL_NAMES = sorted(set(MATERIALES) | set(MATERIAL_ALIASES))
COLOR_NAMES = sorted(COLORES)

# Las claves van sin acentos porque el parser normaliza antes de buscar, pero
# lo que Nova DICE en voz alta sí los lleva: «plastico mate» suena a error de
# transcripción, y el usuario lo nota.
DISPLAY = {
    "plastico mate": "plástico mate",
    "plastico negro": "plástico negro",
    "plastico brillante": "plástico brillante",
    "laton": "latón",
    "marron": "marrón",
    "calida": "cálida",
    "fria": "fría",
    "dramatica": "dramática",
    "isometrica": "isométrica",
}


def display_name(clave):
    """Nombre para decir en voz alta."""
    return DISPLAY.get(str(clave or "").strip().lower(), clave)


def resolve_material(nombre):
    """Nombre hablado → (clave, ajustes). Devuelve (None, None) si no existe."""
    clave = str(nombre or "").strip().lower()
    clave = MATERIAL_ALIASES.get(clave, clave)
    if clave in MATERIALES:
        return clave, dict(MATERIALES[clave])
    if clave in COLORES:
        return clave, dict(base_color=COLORES[clave], metallic=0.0, roughness=0.5)
    return None, None


def resolve_lighting(nombre):
    """Nombre hablado → clave de iluminación, o None."""
    clave = str(nombre or "").strip().lower()
    clave = ILUMINACION_ALIASES.get(clave, clave)
    return clave if clave in ILUMINACION else None
