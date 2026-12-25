"""
De «gíralo 45 grados» a `{"action": "camera_orbit", "params": {"yaw": 45}}`.

Por qué un parser y no dejárselo al LLM. El modelo ya elige la *tool*; lo que
hace este módulo es convertir la frase en una acción exacta. Dos razones:

* **Determinismo.** «Zoom x2» tiene que acercar exactamente al doble siempre.
  Un modelo que interpreta el número cada vez acaba mandando 1.8 o 3, y el
  usuario nota que las órdenes no se repiten igual.
* **Velocidad.** Girar la cámara no debería costar una llamada al modelo. Aquí
  se resuelve en microsegundos y la respuesta es inmediata.

Cuando una frase no encaja con nada, `parse()` devuelve None y quien llama
puede pedirle al modelo que lo reformule o responder con la lista de lo que sí
se entiende. Nunca se adivina: girar 90 grados cuando el usuario dijo otra
cosa es peor que decir «no te he entendido».
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# Giro por defecto cuando el usuario no da número («gira a la derecha»).
GIRO_POR_DEFECTO = 30.0
ZOOM_POR_DEFECTO = 2.0


@dataclass
class Command:
    """Una orden ya traducida a algo que Blender entiende."""

    action: str
    params: dict = field(default_factory=dict)
    description: str = ""       # cómo lo contará Flux: «girado 30 grados»
    heavy: bool = False         # ¿va a la cola de tareas? (renders)


def _normalize(text: str) -> str:
    """Minúsculas y sin acentos, para que «gíralo» y «giralo» sean lo mismo."""
    limpio = unicodedata.normalize("NFKD", str(text).strip().lower())
    return "".join(c for c in limpio if not unicodedata.combining(c))


def _number(text: str, default: float | None = None) -> float | None:
    """Primer número de la frase. Acepta coma decimal («1,5 mm»)."""
    match = re.search(r"(-?\d+(?:[.,]\d+)?)", text)
    if match:
        return float(match.group(1).replace(",", "."))

    palabras = {
        "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4,
        "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
        "quince": 15, "veinte": 20, "treinta": 30, "cuarenta": 40,
        "cuarenta y cinco": 45, "sesenta": 60, "noventa": 90,
        "ciento ochenta": 180, "doble": 2, "mitad": 0.5, "triple": 3,
    }
    for palabra, valor in sorted(palabras.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{palabra}\b", text):
            return float(valor)
    return default


# ══════════════════════════════════════════════════════════════════════
#  Reglas. El orden importa: la primera que encaja gana.
# ══════════════════════════════════════════════════════════════════════

def _camera_rules(texto: str) -> Command | None:
    # ── Vistas con nombre ─────────────────────────────────────────────
    vistas = {
        r"\bvista\s+(frontal|de\s+frente)|\bde\s+frente\b": "frontal",
        r"\bvista\s+(trasera|de\s+atras)|\bpor\s+detras\b": "trasera",
        r"\bvista\s+lateral|\bde\s+lado\b|\bperfil\b": "lateral",
        r"\bvista\s+(superior|cenital|de\s+arriba)|\bdesde\s+arriba\b": "superior",
        r"\bvista\s+(inferior|de\s+abajo)|\bdesde\s+abajo\b": "inferior",
        r"\bvista\s+isometrica|\bisometrica\b": "isométrica",
        r"\bvista\s+en\s+perspectiva|\bperspectiva\b": "perspectiva",
    }
    for patron, vista in vistas.items():
        if re.search(patron, texto):
            return Command("camera_view", {"view": vista},
                           f"puesto en vista {vista}")

    # ── Centrar / encuadrar ───────────────────────────────────────────
    if re.search(r"\bcentra|\bencuadra|\bajusta la vista|\bven?\s+todo\b", texto):
        return Command("camera_frame", {}, "centrado el objeto")

    # ── Zoom ──────────────────────────────────────────────────────────
    # «aléjate» va antes que «zoom» porque «aléjate el zoom» existe y el
    # sentido lo marca el alejarse.
    if re.search(r"\balejate|\bale?jal[oa]|\bmas\s+lejos|\bretrocede|\bzoom\s+out", texto):
        factor = _number(texto, 2.0) or 2.0
        return Command("camera_zoom", {"factor": 1.0 / max(1.01, factor)},
                       "alejado")
    if re.search(r"\bzoom|\bacerca|\bmas\s+cerca|\bamplia", texto):
        zona = _zone(texto)
        factor = _number(texto, ZOOM_POR_DEFECTO) or ZOOM_POR_DEFECTO
        if zona:
            return Command("camera_focus", {"zone": zona, "zoom": factor},
                           f"acercado a la parte {zona}")
        return Command("camera_zoom", {"factor": factor},
                       f"zoom x{factor:g}")

    # ── Órbita ────────────────────────────────────────────────────────
    if re.search(r"\bgira|\brota|\bdal?e?\s+la\s+vuelta|\bvoltea", texto):
        grados = _number(texto, GIRO_POR_DEFECTO) or GIRO_POR_DEFECTO
        if re.search(r"\bvuelta\s+completa|\b360\b", texto):
            grados = 360.0

        if re.search(r"\barriba|\bsuperior|\bencima", texto):
            return Command("camera_orbit", {"pitch": grados},
                           f"girado {grados:g}° hacia arriba")
        if re.search(r"\babajo|\binferior|\bdebajo", texto):
            return Command("camera_orbit", {"pitch": -grados},
                           f"girado {grados:g}° hacia abajo")
        if re.search(r"\bizquierda", texto):
            return Command("camera_orbit", {"yaw": grados},
                           f"girado {grados:g}° a la izquierda")
        # Derecha es el caso por defecto: es como se mira una pieza girándola
        # con la mano, y «gíralo 30 grados» a secas significa eso.
        return Command("camera_orbit", {"yaw": -grados},
                       f"girado {grados:g}° a la derecha")
    return None


def _zone(texto: str) -> str:
    # «inferior» y «superior» sueltos cuentan: el usuario dice «zoom al
    # tornillo inferior», no «zoom a la parte inferior». Solo se consulta
    # dentro de una orden de zoom, así que no pisa a «vista inferior».
    if re.search(r"\bparte\s+(de\s+)?(abajo|inferior)|\binferior\b|\bbase\b"
                 r"|\babajo\b|\bfondo\b", texto):
        return "inferior"
    if re.search(r"\bparte\s+(de\s+)?(arriba|superior)|\bsuperior\b"
                 r"|\barriba\b|\bcima\b", texto):
        return "superior"
    if re.search(r"\bizquierda\b", texto):
        return "izquierda"
    if re.search(r"\bderecha\b", texto):
        return "derecha"
    return ""


def _geometry_rules(texto: str) -> Command | None:
    # ── Escala ────────────────────────────────────────────────────────
    if re.search(r"\bescala|\bredimensiona|\btamano|\bagranda|\bachica|\bhazl[oa]\s+(mas\s+)?(grande|pequen)", texto):
        porcentaje = re.search(r"(\d+(?:[.,]\d+)?)\s*%", texto)
        if porcentaje:
            valor = float(porcentaje.group(1).replace(",", "."))
            # «escala 10 %» es ambiguo. Se interpreta como «déjalo al 10 % del
            # tamaño», que es lo que dice literalmente. Para «un 10 % más» hay
            # una regla propia justo debajo.
            if re.search(r"\b(mas|aumenta|sube|agranda|incrementa)\b", texto):
                factor = 1.0 + valor / 100.0
                detalle = f"aumentado un {valor:g}%"
            elif re.search(r"\b(menos|reduce|baja|achica|disminuye)\b", texto):
                factor = max(0.01, 1.0 - valor / 100.0)
                detalle = f"reducido un {valor:g}%"
            else:
                factor = valor / 100.0
                detalle = f"escalado al {valor:g}%"
            return Command("object_scale", {"factor": factor}, detalle)

        numero = _number(texto)
        if numero and numero > 0:
            return Command("object_scale", {"factor": numero},
                           f"escalado x{numero:g}")
        if re.search(r"\b(grande|agranda|aumenta)\b", texto):
            return Command("object_scale", {"factor": 1.25}, "agrandado un 25%")
        if re.search(r"\b(pequen|achica|reduce)\w*", texto):
            return Command("object_scale", {"factor": 0.8}, "reducido un 20%")

    # ── Grosor ────────────────────────────────────────────────────────
    if re.search(r"\bgrosor|\bgrueso|\bespesor|\bpared\b", texto):
        milimetros = _number(texto, 2.0) or 2.0
        if re.search(r"\bcm\b|\bcentimetro", texto):
            milimetros *= 10
        return Command("object_thickness", {"mm": milimetros},
                       f"grosor puesto a {milimetros:g} mm")

    # ── Bordes ────────────────────────────────────────────────────────
    if re.search(r"\bredondea|\bbisel|\bchaflan|\bbordes?\s+(redondead|suaves)|\bsuaviza\s+(los\s+)?bordes", texto):
        milimetros = _number(texto, 1.0) or 1.0
        return Command("object_bevel", {"mm": milimetros},
                       f"bordes redondeados {milimetros:g} mm")

    # ── Duplicar ──────────────────────────────────────────────────────
    if re.search(r"\bduplica|\bcopia\b|\bclona", texto):
        return Command("object_duplicate", {}, "pieza duplicada")

    # ── Visibilidad ───────────────────────────────────────────────────
    if re.search(r"\bmuestra\s+tod|\bensena\s+tod|\bhaz\s+visible\s+tod|\bvuelve\s+a\s+mostrar", texto):
        return Command("object_show_all", {}, "todas las piezas visibles")
    if re.search(r"\boculta|\besconde|\bquita\s+(esta|esa)\s+pieza", texto):
        return Command("object_hide", {}, "pieza oculta")

    # ── Separar y explotar ────────────────────────────────────────────
    if re.search(r"\bvista\s+explotada|\bexplosion|\bexplota|\bdespieza", texto):
        factor = _number(texto, 0.6) or 0.6
        if factor > 3:                      # dijeron un porcentaje
            factor = factor / 100.0
        return Command("explode_view", {"factor": factor}, "vista explotada")
    if re.search(r"\bsepara", texto):
        return Command("object_separate", {}, "piezas separadas")
    return None


def _material_rules(texto: str) -> Command | None:
    from nova.designer.blender_bridge.catalog import (
        MATERIAL_NAMES, COLOR_NAMES, display_name)

    # Material con nombre: se prueban primero los compuestos («aluminio
    # negro») para que no gane «aluminio» a secas.
    for nombre in sorted(MATERIAL_NAMES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(_normalize(nombre))}\b", texto):
            return Command("material_set", {"material": nombre},
                           f"material cambiado a {display_name(nombre)}")

    if re.search(r"\bcolor|\bpinta|\bpon\w*\s+de\b", texto):
        for color in sorted(COLOR_NAMES, key=len, reverse=True):
            if re.search(rf"\b{re.escape(_normalize(color))}\b", texto):
                return Command("material_set", {"material": color},
                               f"color cambiado a {display_name(color)}")
    return None


def _light_rules(texto: str) -> Command | None:
    if not re.search(r"\bilumina|\bluz\b|\bluces\b|\blighting\b", texto):
        return None
    presets = {
        r"\bcalid|\bcalient|\bcalor": "cálida",
        r"\bfri[ao]|\bfresc": "fría",
        r"\bsuave|\bdifus": "suave",
        r"\bdramatic|\bcontrast|\bfuerte": "dramática",
        r"\bestudio|\bneutra|\bnormal": "estudio",
    }
    for patron, preset in presets.items():
        if re.search(patron, texto):
            return Command("lighting_set", {"preset": preset},
                           f"iluminación {preset}")
    return Command("lighting_set", {"preset": "estudio"},
                   "iluminación de estudio")


def _render_rules(texto: str) -> Command | None:
    # «exporta PNG 4K» y «fondo transparente» son renders, aunque no lleven la
    # palabra: lo que se pide es una imagen, no un archivo de malla. Por eso
    # `_export_rules` corre antes y devuelve None cuando no ve stl/obj/glb.
    if not re.search(r"\brender|\brenderiza|\bfoto\b|\bimagen\s+final|"
                     r"\bpng\b|\bjpe?g\b|\btransparente|\bsin\s+fondo", texto):
        return None

    transparente = bool(re.search(r"\btransparente|\bsin\s+fondo|\bfondo\s+alfa", texto))
    realista = bool(re.search(r"\brealista|\bcalidad|\bfinal\b|\bbueno\b|\bcycles", texto))

    ancho, alto = 1280, 720
    if re.search(r"\b4k\b", texto):
        ancho, alto = 3840, 2160
    elif re.search(r"\b2k\b|\bqhd\b", texto):
        ancho, alto = 2560, 1440
    elif re.search(r"\b1080|\bfull\s*hd\b", texto):
        ancho, alto = 1920, 1080

    return Command(
        "render",
        {"engine": "realista" if realista else "fast",
         "width": ancho, "height": alto, "transparent": transparente},
        f"render {'realista' if realista else 'rápido'} a {ancho}×{alto}"
        + (" con fondo transparente" if transparente else ""),
        heavy=True,
    )


def _export_rules(texto: str) -> Command | None:
    if not re.search(r"\bexporta|\bguarda\s+(como|en)\b|\bdescarga|\bgenera\s+el?\s+archivo", texto):
        return None
    formatos = {r"\bstl\b": "stl", r"\bobj\b": "obj",
                r"\bglb\b|\bgltf\b": "glb"}
    for patron, formato in formatos.items():
        if re.search(patron, texto):
            return Command("export", {"format": formato},
                           f"exportado a {formato.upper()}")
    if re.search(r"\bimprimir|\bimpresion\s+3d", texto):
        # Para imprimir, STL: es lo que aceptan todos los laminadores.
        return Command("export", {"format": "stl"},
                       "exportado a STL para impresión")
    return None


def _scene_rules(texto: str) -> Command | None:
    if re.search(r"\bque\s+hay\b|\bestado\s+de\s+la\s+escena|\bcuantas\s+piezas|\binfo", texto):
        return Command("scene_info", {}, "estado de la escena")
    if re.search(r"\bguarda\s+la\s+escena|\bguarda\s+el\s+proyecto|\bguarda\s+el\s+blend", texto):
        return Command("save_blend", {}, "escena guardada")
    if re.search(r"\bcaptura|\bmuestrame|\bensename|\bcomo\s+(va|queda|se\s+ve)", texto):
        return Command("viewport_capture", {}, "captura hecha")
    return None


RULE_GROUPS = (
    _scene_rules,       # antes que nada: «muéstrame» no es un render
    _export_rules,
    _render_rules,
    _light_rules,
    _material_rules,
    _geometry_rules,
    _camera_rules,
)


def parse(utterance: str) -> Command | None:
    """Traduce una frase en una orden para Blender, o None si no encaja."""
    if not utterance or not str(utterance).strip():
        return None
    texto = _normalize(utterance)
    for grupo in RULE_GROUPS:
        try:
            comando = grupo(texto)
        except Exception:
            # Una regla rota no puede tumbar el resto del vocabulario.
            continue
        if comando is not None:
            return comando
    return None


def vocabulary() -> str:
    """Lo que Flux puede decir cuando no entiende una orden."""
    return (
        "Cámara: gira 30 grados · gira a la derecha · gira hacia arriba · "
        "zoom x2 · aléjate · acércame la parte inferior · vista frontal, "
        "lateral o superior · centra el objeto.\n"
        "Modelo: escala al 50% · grosor a 3 mm · redondea los bordes · "
        "duplica la pieza · oculta esta pieza · muestra todas · "
        "separa las piezas · vista explotada.\n"
        "Materiales: aluminio negro · plástico mate · madera oscura · "
        "vidrio · cambia el color a rojo.\n"
        "Luz y render: iluminación cálida · render rápido · render realista · "
        "fondo transparente · render 4K.\n"
        "Exportar: exporta STL, OBJ o GLB."
    )
