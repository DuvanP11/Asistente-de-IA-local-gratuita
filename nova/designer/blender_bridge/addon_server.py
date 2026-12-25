#!/usr/bin/env python3
"""
Servidor que corre DENTRO de Blender. Flux le habla por HTTP local.

Se arranca así (lo hace `client.py`, no el usuario):

    Blender --python addon_server.py -- --port 8765 --token XXX --workspace DIR

Tres decisiones que explican todo el archivo:

1. **bpy no es seguro entre hilos.** Tocar `bpy.data` desde el hilo del
   servidor HTTP cuelga Blender o lo revienta, y no siempre en el acto — que
   es peor. Así que el hilo HTTP solo *encola*; un `bpy.app.timers` ejecuta
   las órdenes en el hilo principal y deja el resultado. El handler espera con
   un `Event` y un timeout.

2. **No se ejecuta código arbitrario.** Flux nunca manda Python a Blender:
   manda `{"action": "camera_orbit", "params": {...}}` y aquí hay un
   diccionario de funciones. Un LLM que alucine `import os; os.system(...)` no
   tiene por dónde entrar. Es la etapa 7 del pliego, y es también la razón de
   no depender de BlenderGPT, que sí genera y ejecuta scripts.

3. **La cámara es un objeto de escena, no la vista del viewport.** Girar la
   vista del usuario no es reproducible ni sale en los renders. Aquí hay una
   cámara en coordenadas esféricas (azimut, elevación, distancia) alrededor de
   un objetivo, y «gira 30 grados» es azimut += 30. El viewport se pone en
   vista de cámara para que el usuario vea exactamente lo que se va a
   renderizar.
"""

import json
import math
import os
import queue
import sys
import threading
import time
import traceback

import bpy
import mathutils

# El catálogo vive en un archivo aparte que también lee el parser de Flux, para
# que ambos lados entiendan exactamente los mismos nombres. Blender no pone el
# directorio del script en sys.path, así que se añade a mano.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from catalog import (MATERIALES, COLORES, ILUMINACION, VISTAS,  # noqa: E402
                     resolve_material, resolve_lighting)

# ── Estado del proceso ────────────────────────────────────────────────

_commands: "queue.Queue" = queue.Queue()
_token = ""
_workspace = ""
_server = None
_server_thread = None
_running = True

# Cámara orbital. Se guarda aquí y no se lee de la escena porque leer ángulos
# de una matriz de transformación introduce deriva: tras veinte «gira 30
# grados» acumularías error de coma flotante visible.
_orbit = {"azimuth": 45.0, "elevation": 25.0, "distance": 4.0,
          "target": [0.0, 0.0, 0.0]}

# Nombres reservados. Prefijo NOVA_ para no pisar nada del usuario.
CAM_NAME = "NOVA_Camera"
TARGET_NAME = "NOVA_Target"
KEY_LIGHT = "NOVA_Key"
FILL_LIGHT = "NOVA_Fill"
RIM_LIGHT = "NOVA_Rim"

RESERVED = {CAM_NAME, TARGET_NAME, KEY_LIGHT, FILL_LIGHT, RIM_LIGHT}


def log(message):
    print(f"[nova-bridge] {message}", flush=True)


# ══════════════════════════════════════════════════════════════════════
#  Utilidades de escena
# ══════════════════════════════════════════════════════════════════════

def design_objects():
    """Los objetos del diseño: malla, y nada de la infraestructura de Flux."""
    return [o for o in bpy.context.scene.objects
            if o.type == "MESH" and o.name not in RESERVED]


def visible_design_objects():
    return [o for o in design_objects() if not o.hide_viewport]


def scene_bounds():
    """Caja envolvente de todo el diseño, en coordenadas de mundo."""
    objetos = visible_design_objects() or design_objects()
    if not objetos:
        return mathutils.Vector((0, 0, 0)), mathutils.Vector((0, 0, 0))

    minimo = mathutils.Vector((float("inf"),) * 3)
    maximo = mathutils.Vector((float("-inf"),) * 3)
    for objeto in objetos:
        for esquina in objeto.bound_box:
            punto = objeto.matrix_world @ mathutils.Vector(esquina)
            for eje in range(3):
                minimo[eje] = min(minimo[eje], punto[eje])
                maximo[eje] = max(maximo[eje], punto[eje])
    return minimo, maximo


def ensure_target():
    objeto = bpy.data.objects.get(TARGET_NAME)
    if objeto is None:
        objeto = bpy.data.objects.new(TARGET_NAME, None)
        objeto.empty_display_size = 0.1
        objeto.empty_display_type = "PLAIN_AXES"
        bpy.context.scene.collection.objects.link(objeto)
        objeto.hide_render = True
    return objeto


def ensure_camera():
    """Cámara de Flux con seguimiento al objetivo. Idempotente."""
    objetivo = ensure_target()
    camara = bpy.data.objects.get(CAM_NAME)
    if camara is None:
        datos = bpy.data.cameras.new(CAM_NAME)
        datos.lens = 50           # 50 mm: perspectiva neutra para producto
        camara = bpy.data.objects.new(CAM_NAME, datos)
        bpy.context.scene.collection.objects.link(camara)

    if not any(c.type == "TRACK_TO" for c in camara.constraints):
        seguimiento = camara.constraints.new(type="TRACK_TO")
        seguimiento.target = objetivo
        seguimiento.track_axis = "TRACK_NEGATIVE_Z"
        seguimiento.up_axis = "UP_Y"

    bpy.context.scene.camera = camara
    return camara


def apply_orbit():
    """Coloca la cámara según los ángulos guardados."""
    camara = ensure_camera()
    objetivo = ensure_target()
    objetivo.location = mathutils.Vector(_orbit["target"])

    azimut = math.radians(_orbit["azimuth"])
    elevacion = math.radians(max(-89.0, min(89.0, _orbit["elevation"])))
    distancia = max(0.05, _orbit["distance"])

    camara.location = mathutils.Vector((
        objetivo.location.x + distancia * math.cos(elevacion) * math.cos(azimut),
        objetivo.location.y + distancia * math.cos(elevacion) * math.sin(azimut),
        objetivo.location.z + distancia * math.sin(elevacion),
    ))
    bpy.context.view_layer.update()
    return camara


def frame_all(margin=1.6):
    """Encuadra todo el diseño: mueve el objetivo al centro y ajusta distancia."""
    minimo, maximo = scene_bounds()
    centro = (minimo + maximo) / 2.0
    tamano = max((maximo - minimo).length, 0.1)
    _orbit["target"] = [centro.x, centro.y, centro.z]
    _orbit["distance"] = tamano * margin
    apply_orbit()
    return {"center": list(centro), "size": round(tamano, 4)}


def set_viewport_to_camera():
    """Pone las vistas 3D en vista de cámara.

    Sin esto el usuario ve una cosa y el render sale otra, que es la queja
    número uno de cualquier puente con Blender.
    """
    for area in bpy.context.screen.areas if bpy.context.screen else []:
        if area.type != "VIEW_3D":
            continue
        for space in area.spaces:
            if space.type == "VIEW_3D":
                space.region_3d.view_perspective = "CAMERA"


def deselect_all():
    for objeto in bpy.context.scene.objects:
        objeto.select_set(False)


def select_only(objetos):
    deselect_all()
    for objeto in objetos:
        objeto.select_set(True)
    if objetos:
        bpy.context.view_layer.objects.active = objetos[0]


def safe_path(raw, must_exist=False):
    """Valida una ruta antes de leer o escribir.

    Flux ya valida con su propio `check_path` antes de mandar nada; esto es la
    segunda cerradura, por si algún día alguien habla con este puerto sin
    pasar por Flux. Se rechaza lo obvio: rutas del sistema y saltos fuera de
    las zonas conocidas.
    """
    ruta = os.path.abspath(os.path.expanduser(str(raw)))

    prohibidos = ("/System", "/usr/bin", "/usr/sbin", "/bin", "/sbin",
                  "/Library/LaunchDaemons", "/private/var/db")
    for prefijo in prohibidos:
        if ruta.startswith(prefijo):
            raise ValueError(f"ruta protegida del sistema: {ruta}")

    permitidos = [p for p in (_workspace, os.path.expanduser("~/Desktop"),
                              os.path.expanduser("~/Documents"),
                              os.path.expanduser("~/Downloads")) if p]
    if not any(ruta == raiz or ruta.startswith(raiz.rstrip("/") + "/")
               for raiz in permitidos):
        raise ValueError(f"ruta fuera de las carpetas permitidas: {ruta}")

    if must_exist and not os.path.exists(ruta):
        raise ValueError(f"no existe: {ruta}")
    return ruta


# ══════════════════════════════════════════════════════════════════════
#  Materiales
# ══════════════════════════════════════════════════════════════════════

def find_node(node_tree, tipo):
    """Busca un nodo POR TIPO, nunca por nombre.

    Con la interfaz de Blender en español, el Principled BSDF se llama «BSDF
    Principista» y `nodes.get("Principled BSDF")` devuelve None. El síntoma es
    de los malos: se creaba un segundo nodo, desconectado del Material Output,
    y el objeto se renderizaba blanco pase lo que pase — sin ningún error.
    El tipo (`BSDF_PRINCIPLED`) no se traduce.
    """
    return next((n for n in node_tree.nodes if n.type == tipo), None)


def build_material(nombre, ajustes):
    material = bpy.data.materials.get(f"NOVA_{nombre}")
    if material is None:
        material = bpy.data.materials.new(f"NOVA_{nombre}")
    material.use_nodes = True
    arbol = material.node_tree

    bsdf = find_node(arbol, "BSDF_PRINCIPLED")
    if bsdf is None:
        bsdf = arbol.nodes.new("ShaderNodeBsdfPrincipled")
        salida = find_node(arbol, "OUTPUT_MATERIAL")
        if salida is None:
            salida = arbol.nodes.new("ShaderNodeOutputMaterial")
        # Conectar explícitamente: un BSDF suelto no pinta nada.
        arbol.links.new(bsdf.outputs[0], salida.inputs[0])

    def poner(entrada, valor):
        # Se busca por `identifier`, que es estable y en inglés, y no por
        # `name`, que se traduce con la interfaz. Se prueba también el sufijo
        # « Weight» porque en Blender 4.x «Transmission» pasó a llamarse
        # «Transmission Weight».
        for clave in (entrada, f"{entrada} Weight"):
            for socket in bsdf.inputs:
                if socket.identifier == clave:
                    socket.default_value = valor
                    return

    poner("Base Color", ajustes.get("base_color", (0.8, 0.8, 0.8, 1)))
    poner("Metallic", ajustes.get("metallic", 0.0))
    poner("Roughness", ajustes.get("roughness", 0.5))
    if "transmission" in ajustes:
        poner("Transmission", ajustes["transmission"])
        material.blend_method = "BLEND"
    if "ior" in ajustes:
        poner("IOR", ajustes["ior"])
    return material


# ══════════════════════════════════════════════════════════════════════
#  Iluminación
# ══════════════════════════════════════════════════════════════════════

def setup_lighting(preset="estudio"):
    """Tres puntos de luz clásicos, dimensionados según el tamaño del objeto."""
    ajustes = ILUMINACION.get(resolve_lighting(preset) or "estudio",
                              ILUMINACION["estudio"])
    minimo, maximo = scene_bounds()
    tamano = max((maximo - minimo).length, 0.5)
    centro = (minimo + maximo) / 2.0
    radio = tamano * 2.0

    definicion = [
        (KEY_LIGHT, (1.0, -1.0, 0.8), ajustes["energia"], ajustes["key"]),
        (FILL_LIGHT, (-1.2, -0.6, 0.3), ajustes["energia"] * 0.35, (1, 1, 1)),
        (RIM_LIGHT, (0.2, 1.3, 1.0), ajustes["energia"] * 0.5, (1, 1, 1)),
    ]

    for nombre, direccion, energia, color in definicion:
        objeto = bpy.data.objects.get(nombre)
        if objeto is None:
            datos = bpy.data.lights.new(nombre, type="AREA")
            objeto = bpy.data.objects.new(nombre, datos)
            bpy.context.scene.collection.objects.link(objeto)
        objeto.data.type = "AREA"
        # La potencia escala con el cuadrado de la distancia: sin esto, la
        # misma luz deja un objeto de 2 cm quemado y uno de 2 m a oscuras.
        objeto.data.energy = energia * (radio ** 2) / 4.0
        objeto.data.size = tamano * 1.5
        objeto.data.color = color
        vector = mathutils.Vector(direccion).normalized() * radio
        objeto.location = centro + vector
        seguimiento = next((c for c in objeto.constraints if c.type == "TRACK_TO"), None)
        if seguimiento is None:
            seguimiento = objeto.constraints.new(type="TRACK_TO")
            seguimiento.track_axis = "TRACK_NEGATIVE_Z"
            seguimiento.up_axis = "UP_Y"
        seguimiento.target = ensure_target()

    mundo = bpy.context.scene.world
    if mundo is None:
        mundo = bpy.data.worlds.new("NOVA_World")
        bpy.context.scene.world = mundo
    mundo.use_nodes = True
    # Por tipo, no por nombre: con la interfaz en español este nodo se llama
    # «Fondo». Mismo motivo que en `build_material`.
    fondo = find_node(mundo.node_tree, "BACKGROUND")
    if fondo is not None:
        fondo.inputs[1].default_value = ajustes["fondo"]
    return preset


# ══════════════════════════════════════════════════════════════════════
#  Acciones — el catálogo cerrado que Flux puede pedir
# ══════════════════════════════════════════════════════════════════════

def act_ping(params):
    return {"ok": True, "blender": bpy.app.version_string,
            "objects": len(design_objects()),
            "file": bpy.data.filepath or ""}


def act_scene_info(params):
    minimo, maximo = scene_bounds()
    dimensiones = maximo - minimo
    piezas = []
    for objeto in design_objects():
        piezas.append({
            "name": objeto.name,
            "visible": not objeto.hide_viewport,
            "dimensions": [round(d, 4) for d in objeto.dimensions],
            "material": (objeto.active_material.name
                         if objeto.active_material else ""),
        })
    return {
        "ok": True,
        "objects": piezas,
        "count": len(piezas),
        "bounds": {"min": [round(v, 4) for v in minimo],
                   "max": [round(v, 4) for v in maximo],
                   "size": [round(v, 4) for v in dimensiones]},
        "camera": dict(_orbit),
        "file": bpy.data.filepath or "",
    }


def act_clear_scene(params):
    """Vacía el diseño sin tocar cámara ni luces de Flux."""
    borrados = 0
    for objeto in design_objects():
        bpy.data.objects.remove(objeto, do_unlink=True)
        borrados += 1
    return {"ok": True, "removed": borrados}


def act_import_mesh(params):
    ruta = safe_path(params.get("path", ""), must_exist=True)
    extension = os.path.splitext(ruta)[1].lower()

    if params.get("replace", True):
        act_clear_scene({})

    antes = set(o.name for o in bpy.context.scene.objects)

    if extension == ".glb" or extension == ".gltf":
        bpy.ops.import_scene.gltf(filepath=ruta)
    elif extension == ".obj":
        bpy.ops.wm.obj_import(filepath=ruta)
    elif extension == ".stl":
        bpy.ops.wm.stl_import(filepath=ruta)
    elif extension == ".fbx":
        bpy.ops.import_scene.fbx(filepath=ruta)
    else:
        raise ValueError(f"formato no soportado: {extension}")

    nuevos = [o for o in bpy.context.scene.objects if o.name not in antes]

    # TripoSR entrega mallas en una escala arbitraria y a veces tumbadas.
    # Normalizar aquí (1 m de lado mayor, apoyado en Z=0, centrado) hace que
    # «escala 10 %» o «grosor 3 mm» signifiquen lo mismo siempre.
    if nuevos and params.get("normalize", True):
        normalize_objects(nuevos)

    frame_all()
    setup_lighting(params.get("lighting", "estudio"))
    set_viewport_to_camera()
    return {"ok": True, "imported": [o.name for o in nuevos],
            "count": len(nuevos)}


def normalize_objects(objetos, tamano_objetivo=1.0):
    mallas = [o for o in objetos if o.type == "MESH"]
    if not mallas:
        return
    select_only(mallas)
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    minimo = mathutils.Vector((float("inf"),) * 3)
    maximo = mathutils.Vector((float("-inf"),) * 3)
    for objeto in mallas:
        for esquina in objeto.bound_box:
            punto = objeto.matrix_world @ mathutils.Vector(esquina)
            for eje in range(3):
                minimo[eje] = min(minimo[eje], punto[eje])
                maximo[eje] = max(maximo[eje], punto[eje])

    dimensiones = maximo - minimo
    mayor = max(dimensiones.x, dimensiones.y, dimensiones.z, 1e-6)
    factor = tamano_objetivo / mayor
    centro = (minimo + maximo) / 2.0

    for objeto in mallas:
        objeto.location = (objeto.location - centro) * factor
        objeto.scale = objeto.scale * factor
    bpy.context.view_layer.update()

    # Apoyar en Z = 0: un objeto flotando sobre el suelo se ve mal en todos
    # los renders y descoloca la vista explotada.
    minimo, _ = scene_bounds()
    for objeto in mallas:
        objeto.location.z -= minimo.z


# ── Cámara ────────────────────────────────────────────────────────────

def act_camera_orbit(params):
    _orbit["azimuth"] = (_orbit["azimuth"] + float(params.get("yaw", 0.0))) % 360.0
    _orbit["elevation"] = max(-89.0, min(89.0,
                              _orbit["elevation"] + float(params.get("pitch", 0.0))))
    apply_orbit()
    set_viewport_to_camera()
    return {"ok": True, "camera": dict(_orbit)}


def act_camera_zoom(params):
    factor = float(params.get("factor", 2.0))
    if factor <= 0:
        raise ValueError("el factor de zoom debe ser positivo")
    # Zoom x2 = acercarse a la mitad de distancia.
    _orbit["distance"] = max(0.05, _orbit["distance"] / factor)
    apply_orbit()
    set_viewport_to_camera()
    return {"ok": True, "camera": dict(_orbit)}


def act_camera_view(params):
    nombre = str(params.get("view", "frontal")).lower().strip()
    if nombre not in VISTAS:
        raise ValueError(f"vista desconocida: {nombre}")
    azimut, elevacion = VISTAS[nombre]
    _orbit["azimuth"], _orbit["elevation"] = azimut, elevacion
    frame_all()
    set_viewport_to_camera()
    return {"ok": True, "view": nombre, "camera": dict(_orbit)}


def act_camera_frame(params):
    """Centrar y encuadrar: todo el diseño o una pieza concreta."""
    objetivo = params.get("target", "")
    if objetivo:
        objeto = bpy.data.objects.get(objetivo)
        if objeto is None:
            raise ValueError(f"no hay ninguna pieza llamada {objetivo!r}")
        centro = objeto.matrix_world.translation
        _orbit["target"] = [centro.x, centro.y, centro.z]
        _orbit["distance"] = max(objeto.dimensions.length * 1.8, 0.1)
        apply_orbit()
    else:
        frame_all()
    set_viewport_to_camera()
    return {"ok": True, "camera": dict(_orbit)}


def act_camera_focus(params):
    """«Acércame la parte inferior»: mira una zona de la caja envolvente."""
    zona = str(params.get("zone", "centro")).lower()
    factor_zoom = float(params.get("zoom", 2.0))
    minimo, maximo = scene_bounds()
    centro = (minimo + maximo) / 2.0
    altura = maximo.z - minimo.z

    destino = mathutils.Vector(centro)
    if zona in ("inferior", "abajo", "bottom", "base"):
        destino.z = minimo.z + altura * 0.15
    elif zona in ("superior", "arriba", "top"):
        destino.z = maximo.z - altura * 0.15
    elif zona in ("izquierda", "left"):
        destino.x = minimo.x + (maximo.x - minimo.x) * 0.2
    elif zona in ("derecha", "right"):
        destino.x = maximo.x - (maximo.x - minimo.x) * 0.2

    _orbit["target"] = [destino.x, destino.y, destino.z]
    _orbit["distance"] = max(0.05, _orbit["distance"] / max(0.1, factor_zoom))
    apply_orbit()
    set_viewport_to_camera()
    return {"ok": True, "zone": zona, "camera": dict(_orbit)}


def act_camera_set(params):
    """Fija ángulos absolutos. Lo usa la recuperación de sesión."""
    for clave in ("azimuth", "elevation", "distance"):
        if clave in params:
            _orbit[clave] = float(params[clave])
    if "target" in params:
        _orbit["target"] = [float(v) for v in params["target"]]
    apply_orbit()
    set_viewport_to_camera()
    return {"ok": True, "camera": dict(_orbit)}


# ── Geometría ─────────────────────────────────────────────────────────

def target_objects(params):
    """Sobre qué piezas actúa el comando: la nombrada, o todas las visibles."""
    nombre = params.get("object", "")
    if nombre:
        objeto = bpy.data.objects.get(nombre)
        if objeto is None:
            raise ValueError(f"no hay ninguna pieza llamada {nombre!r}")
        return [objeto]
    objetos = visible_design_objects()
    if not objetos:
        raise ValueError("no hay ninguna pieza en la escena")
    return objetos


def act_object_scale(params):
    factor = float(params.get("factor", 1.0))
    if factor <= 0:
        raise ValueError("la escala debe ser positiva")
    objetos = target_objects(params)
    for objeto in objetos:
        objeto.scale = objeto.scale * factor
    bpy.context.view_layer.update()
    frame_all()
    return {"ok": True, "factor": factor,
            "objects": [o.name for o in objetos]}


def act_object_thickness(params):
    """Grosor con un modificador Solidify, en milímetros.

    Se usa un modificador y no una operación destructiva porque «aumenta el
    grosor a 3 mm» se dice varias veces seguidas mientras se decide; con
    modificador, el segundo comando ajusta el mismo valor en vez de acumular
    grosor sobre grosor.
    """
    milimetros = float(params.get("mm", 2.0))
    if milimetros <= 0:
        raise ValueError("el grosor debe ser positivo")
    objetos = target_objects(params)
    for objeto in objetos:
        modificador = next((m for m in objeto.modifiers
                            if m.type == "SOLIDIFY" and m.name == "NOVA_Grosor"),
                           None)
        if modificador is None:
            modificador = objeto.modifiers.new("NOVA_Grosor", "SOLIDIFY")
        modificador.thickness = milimetros / 1000.0   # Blender trabaja en metros
        modificador.offset = 0.0
    return {"ok": True, "mm": milimetros, "objects": [o.name for o in objetos]}


def act_object_bevel(params):
    """Redondea los bordes. En milímetros, con segmentos configurables."""
    milimetros = float(params.get("mm", 1.0))
    segmentos = int(params.get("segments", 3))
    objetos = target_objects(params)
    for objeto in objetos:
        modificador = next((m for m in objeto.modifiers
                            if m.type == "BEVEL" and m.name == "NOVA_Bordes"), None)
        if modificador is None:
            modificador = objeto.modifiers.new("NOVA_Bordes", "BEVEL")
        modificador.width = milimetros / 1000.0
        modificador.segments = max(1, min(12, segmentos))
        modificador.limit_method = "ANGLE"
        modificador.angle_limit = math.radians(30)
        try:
            bpy.context.view_layer.objects.active = objeto
            bpy.ops.object.shade_smooth()
        except Exception:
            pass
    return {"ok": True, "mm": milimetros, "segments": segmentos,
            "objects": [o.name for o in objetos]}


def act_object_duplicate(params):
    objetos = target_objects(params)
    desplazamiento = float(params.get("offset", 1.2))
    minimo, maximo = scene_bounds()
    ancho = max(maximo.x - minimo.x, 0.1)
    creados = []
    for objeto in objetos:
        copia = objeto.copy()
        copia.data = objeto.data.copy()
        copia.location.x += ancho * desplazamiento
        bpy.context.scene.collection.objects.link(copia)
        creados.append(copia.name)
    frame_all()
    return {"ok": True, "created": creados}


def act_object_hide(params):
    objetos = target_objects(params)
    for objeto in objetos:
        objeto.hide_viewport = True
        objeto.hide_render = True
    return {"ok": True, "hidden": [o.name for o in objetos]}


def act_object_show_all(params):
    mostrados = []
    for objeto in design_objects():
        if objeto.hide_viewport or objeto.hide_render:
            mostrados.append(objeto.name)
        objeto.hide_viewport = False
        objeto.hide_render = False
    frame_all()
    return {"ok": True, "shown": mostrados}


def act_object_separate(params):
    """Separa una malla en sus partes sueltas (por geometría conectada)."""
    objetos = target_objects(params)
    creados = []
    for objeto in objetos:
        select_only([objeto])
        bpy.context.view_layer.objects.active = objeto
        antes = set(o.name for o in bpy.context.scene.objects)
        try:
            bpy.ops.mesh.separate(type="LOOSE")
        except RuntimeError:
            # separate() necesita modo objeto y una malla con varias islas;
            # si no hay nada que separar no es un error del usuario.
            continue
        creados.extend([o.name for o in bpy.context.scene.objects
                        if o.name not in antes])
    return {"ok": True, "parts": creados, "count": len(creados)}


def act_explode_view(params):
    """Vista explotada: aparta cada pieza del centro, en proporción a la escena."""
    factor = float(params.get("factor", 0.6))
    objetos = design_objects()
    if len(objetos) < 2:
        raise ValueError("hace falta más de una pieza para una vista explotada. "
                         "Prueba a separar las piezas primero.")
    minimo, maximo = scene_bounds()
    centro = (minimo + maximo) / 2.0
    tamano = max((maximo - minimo).length, 0.1)

    for objeto in objetos:
        posicion = objeto.matrix_world.translation
        direccion = posicion - centro
        if direccion.length < 1e-5:
            # Una pieza justo en el centro no tiene dirección propia; se
            # empuja hacia arriba para que no se quede escondida dentro.
            direccion = mathutils.Vector((0, 0, 1))
        objeto.location = objeto.location + direccion.normalized() * tamano * factor
    bpy.context.view_layer.update()
    frame_all()
    return {"ok": True, "factor": factor, "parts": len(objetos)}


def act_material_set(params):
    nombre = str(params.get("material", "")).lower().strip()
    color = params.get("color")
    objetos = target_objects(params)

    etiqueta, ajustes = resolve_material(nombre)
    if ajustes is None and color:
        rgba = tuple(list(color)[:3]) + (1.0,)
        ajustes = dict(base_color=rgba, metallic=0.0, roughness=0.5)
        etiqueta = "color personalizado"
    if ajustes is None:
        raise ValueError(
            f"no conozco el material {nombre!r}. Tengo: "
            f"{', '.join(sorted(MATERIALES))}, y colores: "
            f"{', '.join(sorted(COLORES))}")

    material = build_material(etiqueta, ajustes)
    for objeto in objetos:
        objeto.data.materials.clear()
        objeto.data.materials.append(material)
    return {"ok": True, "material": etiqueta,
            "objects": [o.name for o in objetos]}


def act_lighting_set(params):
    preset = resolve_lighting(params.get("preset", "estudio"))
    if preset is None:
        raise ValueError(f"iluminación desconocida: {params.get('preset')!r}. "
                         f"Tengo: {', '.join(ILUMINACION)}")
    setup_lighting(preset)
    return {"ok": True, "lighting": preset}


# ── Render y captura ──────────────────────────────────────────────────

def configure_render(engine="fast", width=1280, height=720, samples=None,
                     transparent=False):
    escena = bpy.context.scene

    if engine in ("realista", "realistic", "cycles"):
        try:
            if "cycles" not in bpy.context.preferences.addons:
                bpy.ops.preferences.addon_enable(module="cycles")
            escena.render.engine = "CYCLES"
            escena.cycles.samples = int(samples or 64)
            # Denoise: con 64 muestras en CPU la imagen sale con ruido; el
            # denoiser lo arregla y cuesta menos que subir muestras.
            escena.cycles.use_denoising = True
            escena.cycles.device = "CPU"
        except Exception as exc:
            log(f"Cycles no disponible ({exc}); uso EEVEE")
            escena.render.engine = "BLENDER_EEVEE_NEXT"
    else:
        escena.render.engine = "BLENDER_EEVEE_NEXT"
        try:
            escena.eevee.taa_render_samples = int(samples or 32)
        except Exception:
            pass

    escena.render.resolution_x = int(width)
    escena.render.resolution_y = int(height)
    escena.render.resolution_percentage = 100
    escena.render.image_settings.file_format = "PNG"
    escena.render.image_settings.color_mode = "RGBA" if transparent else "RGB"
    escena.render.film_transparent = bool(transparent)
    return escena.render.engine


def act_render(params):
    destino = safe_path(params.get("path", ""))
    engine = configure_render(
        engine=str(params.get("engine", "fast")).lower(),
        width=int(params.get("width", 1280)),
        height=int(params.get("height", 720)),
        samples=params.get("samples"),
        transparent=bool(params.get("transparent", False)),
    )
    ensure_camera()
    apply_orbit()
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    bpy.context.scene.render.filepath = destino
    inicio = time.time()
    bpy.ops.render.render(write_still=True)
    return {"ok": True, "path": destino, "engine": engine,
            "seconds": round(time.time() - inicio, 1)}


def act_viewport_capture(params):
    """Captura rápida de lo que se ve, para enseñárselo al usuario.

    Es `render.opengl`, no un render de verdad: tarda décimas de segundo en
    vez de minutos. Es lo que se dispara tras cada comando (etapa 4).
    """
    destino = safe_path(params.get("path", ""))
    escena = bpy.context.scene
    engine_anterior = escena.render.engine
    ancho_anterior = escena.render.resolution_x
    alto_anterior = escena.render.resolution_y
    ruta_anterior = escena.render.filepath

    try:
        escena.render.engine = "BLENDER_EEVEE_NEXT"
        escena.render.resolution_x = int(params.get("width", 800))
        escena.render.resolution_y = int(params.get("height", 600))
        escena.render.image_settings.file_format = "PNG"
        ensure_camera()
        apply_orbit()
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        escena.render.filepath = destino

        if bpy.app.background:
            # Sin ventana no hay contexto OpenGL y `render.opengl` falla con
            # «no existe contexto opengl». Se cae a un render EEVEE con muy
            # pocas muestras: tarda un par de segundos en vez de décimas,
            # pero da una imagen. Este camino lo usan los tests; la sesión
            # real corre con ventana y va por el rápido.
            try:
                escena.eevee.taa_render_samples = 8
            except Exception:
                pass
            bpy.ops.render.render(write_still=True)
        else:
            # view_context=False fuerza el punto de vista de la cámara de
            # escena; con True usaría la vista del usuario, que puede estar
            # en otro sitio.
            bpy.ops.render.opengl(write_still=True, view_context=False)
    finally:
        escena.render.engine = engine_anterior
        escena.render.resolution_x = ancho_anterior
        escena.render.resolution_y = alto_anterior
        escena.render.filepath = ruta_anterior

    return {"ok": True, "path": destino}


# ── Exportación y archivo ─────────────────────────────────────────────

def act_export(params):
    formato = str(params.get("format", "stl")).lower().strip()
    destino = safe_path(params.get("path", ""))
    os.makedirs(os.path.dirname(destino), exist_ok=True)

    objetos = visible_design_objects()
    if not objetos:
        raise ValueError("no hay nada que exportar")
    select_only(objetos)

    if formato == "stl":
        bpy.ops.wm.stl_export(filepath=destino, export_selected_objects=True,
                              apply_modifiers=True)
    elif formato == "obj":
        bpy.ops.wm.obj_export(filepath=destino, export_selected_objects=True,
                              apply_modifiers=True)
    elif formato in ("glb", "gltf"):
        bpy.ops.export_scene.gltf(
            filepath=destino, use_selection=True,
            export_format="GLB" if formato == "glb" else "GLTF_SEPARATE")
    else:
        raise ValueError(f"formato no soportado: {formato}")

    tamano = os.path.getsize(destino) if os.path.exists(destino) else 0
    return {"ok": True, "path": destino, "format": formato, "bytes": tamano}


def act_save_blend(params):
    destino = safe_path(params.get("path", ""))
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=destino)
    return {"ok": True, "path": destino}


def act_open_blend(params):
    ruta = safe_path(params.get("path", ""), must_exist=True)
    bpy.ops.wm.open_mainfile(filepath=ruta)
    ensure_camera()
    apply_orbit()
    return {"ok": True, "path": ruta}


def act_shutdown(params):
    """Cierre ordenado pedido por Flux."""
    global _running
    _running = False
    if not bpy.app.background:
        def _quit():
            bpy.ops.wm.quit_blender()
            return None
        bpy.app.timers.register(_quit, first_interval=0.3)
    return {"ok": True, "closing": True}




ACTIONS = {
    "ping": act_ping,
    "scene_info": act_scene_info,
    "clear_scene": act_clear_scene,
    "import_mesh": act_import_mesh,
    "camera_orbit": act_camera_orbit,
    "camera_zoom": act_camera_zoom,
    "camera_view": act_camera_view,
    "camera_frame": act_camera_frame,
    "camera_focus": act_camera_focus,
    "camera_set": act_camera_set,
    "object_scale": act_object_scale,
    "object_thickness": act_object_thickness,
    "object_bevel": act_object_bevel,
    "object_duplicate": act_object_duplicate,
    "object_hide": act_object_hide,
    "object_show_all": act_object_show_all,
    "object_separate": act_object_separate,
    "explode_view": act_explode_view,
    "material_set": act_material_set,
    "lighting_set": act_lighting_set,
    "render": act_render,
    "viewport_capture": act_viewport_capture,
    "export": act_export,
    "save_blend": act_save_blend,
    "open_blend": act_open_blend,
    "shutdown": act_shutdown,
}


# ══════════════════════════════════════════════════════════════════════
#  Puente entre el hilo HTTP y el hilo principal de Blender
# ══════════════════════════════════════════════════════════════════════

def process_commands():
    """Timer de Blender: ejecuta lo encolado en el hilo principal.

    Devuelve el intervalo hasta la próxima llamada. 0.05 s es un compromiso:
    lo bastante rápido para que un comando por voz se sienta inmediato y lo
    bastante lento para no gastar CPU con Blender inactivo.
    """
    procesados = 0
    while procesados < 8:      # tope por tic: no bloquear la interfaz
        try:
            orden = _commands.get_nowait()
        except queue.Empty:
            break
        procesados += 1
        accion, params, resultado, evento = orden
        try:
            funcion = ACTIONS.get(accion)
            if funcion is None:
                resultado.update({"ok": False,
                                  "error": f"acción desconocida: {accion}"})
            else:
                resultado.update(funcion(params or {}))
        except Exception as exc:
            log(f"acción {accion} falló: {exc}\n{traceback.format_exc()}")
            resultado.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            evento.set()
    return 0.05


def run_action(accion, params, timeout=300.0):
    """Encola y espera. La llama el hilo HTTP."""
    resultado = {}
    evento = threading.Event()
    _commands.put((accion, params, resultado, evento))
    if not evento.wait(timeout):
        return {"ok": False,
                "error": f"la acción {accion} no terminó en {int(timeout)}s"}
    return resultado


def make_handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, formato, *args):
            pass        # el log de http.server ensucia la consola de Blender

        def _responder(self, codigo, payload):
            cuerpo = json.dumps(payload).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def do_GET(self):
            if self.path.startswith("/health"):
                # Sin token: es la sonda de vida que usa el cliente al
                # arrancar Blender, antes de tener nada más.
                return self._responder(200, {"ok": True, "service": "nova-blender-bridge"})
            return self._responder(404, {"ok": False, "error": "no existe"})

        def do_POST(self):
            import hmac
            recibido = self.headers.get("X-Nova-Token", "")
            if not hmac.compare_digest(str(recibido), _token):
                return self._responder(401, {"ok": False, "error": "token inválido"})

            try:
                longitud = int(self.headers.get("Content-Length", 0))
                cuerpo = self.rfile.read(longitud) if longitud else b"{}"
                datos = json.loads(cuerpo.decode("utf-8"))
            except Exception as exc:
                return self._responder(400, {"ok": False, "error": f"JSON inválido: {exc}"})

            accion = datos.get("action", "")
            params = datos.get("params") or {}
            timeout = float(datos.get("timeout", 300.0))

            if accion not in ACTIONS:
                return self._responder(
                    400, {"ok": False, "error": f"acción desconocida: {accion}",
                          "available": sorted(ACTIONS)})

            resultado = run_action(accion, params, timeout)
            return self._responder(200 if resultado.get("ok") else 500, resultado)

    return Handler


def start_server(host, port):
    global _server, _server_thread
    from http.server import ThreadingHTTPServer

    _server = ThreadingHTTPServer((host, port), make_handler())
    _server.daemon_threads = True

    def _serve():
        log(f"escuchando en http://{host}:{port}")
        try:
            _server.serve_forever(poll_interval=0.3)
        except Exception as exc:
            log(f"el servidor se cayó: {exc}")

    _server_thread = threading.Thread(target=_serve, name="nova-bridge-http",
                                      daemon=True)
    _server_thread.start()


def main():
    global _token, _workspace

    argumentos = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    opciones = {}
    for indice in range(0, len(argumentos) - 1, 2):
        opciones[argumentos[indice].lstrip("-")] = argumentos[indice + 1]

    # El token llega por variable de entorno, no por argumento: los argumentos
    # de un proceso los ve cualquiera con `ps aux`, y ese token da control
    # sobre la escena y sobre qué archivos se escriben.
    _token = os.environ.get("NOVA_BRIDGE_TOKEN", "") or opciones.get("token", "")
    _workspace = os.path.abspath(os.path.expanduser(opciones.get("workspace", "")))
    host = opciones.get("host", "127.0.0.1")
    port = int(opciones.get("port", 8765))

    if not _token:
        log("ERROR: hace falta --token; no arranco sin autenticación")
        return

    ensure_camera()
    apply_orbit()
    setup_lighting("estudio")

    start_server(host, port)
    log(f"puente listo — workspace {_workspace}")

    if bpy.app.background:
        # Sin ventana no hay bucle de eventos, así que `bpy.app.timers` no se
        # dispara nunca y Blender terminaría el script y saldría. El bucle
        # propio mantiene el proceso vivo y ejecuta las órdenes en este mismo
        # hilo, que sigue siendo el principal — que es lo único que le importa
        # a bpy. Este modo lo usan los tests; la sesión real va con ventana.
        log("modo sin ventana: bucle propio")
        while _running:
            process_commands()
            time.sleep(0.05)
        log("bucle terminado, cierro")
    else:
        bpy.app.timers.register(process_commands, persistent=True)


main()
