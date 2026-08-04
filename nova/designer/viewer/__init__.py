"""
Etapa 4 — que el usuario vea lo que acaba de pedir.

Dos niveles, y el orden es el del pliego:

1. **Captura del viewport tras cada acción.** Es lo obligatorio y lo que
   convierte el módulo en conversacional de verdad: si Nova dice «hecho» sin
   enseñar nada, el usuario tiene que ir a mirar a Blender. Cuesta unas
   décimas de segundo (`render.opengl`) y se hace en el mismo hilo del
   comando, porque encolarla haría que la imagen llegara después de la frase.

2. **Visor WebGL con Three.js.** Opcional (`ENABLE_WEBGL_VIEWER`), apagado por
   defecto. Genera un HTML autocontenido que carga el GLB del modelo. Three.js
   se sirve desde una copia local — nunca desde un CDN — porque todo el módulo
   tiene que funcionar sin red.

La captura **nunca** hace fallar el comando que la disparó. Si el render falla,
el giro de cámara ya ocurrió: se registra el fallo y se sigue.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

from nova.logging_setup import get_logger
from nova.designer import paths

_log = get_logger("designer")

__all__ = ["capture", "build_webgl_viewer", "viewer_status"]


def capture(project, bridge, *, label: str = "", width: int = 800,
            height: int = 600, register: bool = True) -> str:
    """Captura el viewport y la registra como vista previa del proyecto.

    Devuelve la ruta del PNG, o "" si no se pudo. No lanza nunca.
    """
    try:
        from nova.settings import get_settings
        if not get_settings().designer_autocapture:
            return ""

        nombre = f"{project.name}-vista-{label}" if label else f"{project.name}-vista"
        destino = paths.output_path("previews", nombre, ".png")

        respuesta = bridge.send("viewport_capture",
                                {"path": str(destino), "width": width,
                                 "height": height},
                                timeout=120)
        if not respuesta.get("ok"):
            _log.debug("captura no disponible: %s", respuesta.get("error"))
            return ""

        if register:
            project.add_asset("preview", str(destino), label=label or "vista")
        return str(destino)
    except Exception as exc:
        # Aquí se traga a propósito: la captura es un extra, y romper «gira 30
        # grados» porque no se pudo hacer la foto sería absurdo.
        _log.debug("captura falló: %r", exc)
        return ""


def viewer_status() -> dict:
    from nova.settings import get_settings
    s = get_settings()
    three = _three_js_path()
    return {
        "autocapture": s.designer_autocapture,
        "webgl_enabled": s.enable_webgl_viewer,
        "three_js": str(three) if three else "",
        "three_js_ok": bool(three),
    }


def _three_js_path() -> Path | None:
    """Copia local de Three.js, si el instalador la descargó."""
    candidatos = [
        Path.home() / ".nova-designer" / "web" / "three.min.js",
        paths.designer_root() / "web" / "three.min.js",
    ]
    for candidato in candidatos:
        if candidato.exists():
            return candidato
    return None


def build_webgl_viewer(project, model_path: str | Path | None = None) -> str:
    """Genera un HTML autocontenido para ver el modelo en el navegador.

    Devuelve la ruta del HTML. Lanza si falta Three.js o el modelo: aquí sí
    conviene fallar, porque el usuario ha pedido explícitamente el visor y un
    HTML en blanco no le dice qué salió mal.
    """
    from nova.settings import get_settings
    if not get_settings().enable_webgl_viewer:
        raise RuntimeError("el visor WebGL está desactivado "
                           "(ENABLE_WEBGL_VIEWER=false)")

    three = _three_js_path()
    if three is None:
        raise RuntimeError(
            "falta Three.js en local. Ejecuta scripts/install_designer.sh "
            "para descargarlo (el visor no usa CDN a propósito).")

    modelo = Path(model_path or project.current_model or "")
    if not modelo.exists():
        raise RuntimeError("no hay ningún modelo 3D que enseñar todavía")
    if modelo.suffix.lower() != ".glb":
        raise RuntimeError(f"el visor solo abre .glb, y esto es {modelo.suffix}")

    # El GLB va incrustado en base64. Un <script type="module"> con import
    # relativo fallaría al abrir el HTML con file://, y pedirle al usuario que
    # levante un servidor para ver su lámpara es pedirle demasiado.
    import base64
    glb64 = base64.b64encode(modelo.read_bytes()).decode("ascii")
    destino = paths.output_path("previews", f"{project.name}-visor", ".html")

    documento = _VIEWER_TEMPLATE.format(
        titulo=html.escape(project.name),
        three=three.read_text(encoding="utf-8", errors="ignore"),
        glb=glb64,
        info=html.escape(json.dumps(project.as_dict().get("scene_state", {}),
                                    ensure_ascii=False)),
    )
    destino.write_text(documento, encoding="utf-8")
    project.add_asset("preview", str(destino), label="visor WebGL")
    _log.info("Visor WebGL generado: %s", destino)
    return str(destino)


# El visor es deliberadamente mínimo: cargar, orbitar y poco más. Competir con
# Blender en la interfaz no tiene sentido — Blender está ahí al lado.
_VIEWER_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Nova — {titulo}</title>
<style>
  body {{ margin:0; background:#111; color:#eee;
          font-family:-apple-system,system-ui,sans-serif; overflow:hidden; }}
  #barra {{ position:fixed; top:0; left:0; right:0; padding:10px 16px;
            background:rgba(0,0,0,.55); font-size:14px; z-index:10; }}
  #pista {{ position:fixed; bottom:12px; left:16px; font-size:12px;
            opacity:.6; z-index:10; }}
</style>
</head>
<body>
<div id="barra">{titulo} — visor local de Nova</div>
<div id="pista">Arrastra para girar · rueda para acercar</div>
<script>{three}</script>
<script>
const GLB_BASE64 = "{glb}";

function base64ToArrayBuffer(base64) {{
  const bin = atob(base64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes.buffer;
}}

const escena = new THREE.Scene();
escena.background = new THREE.Color(0x111111);

const camara = new THREE.PerspectiveCamera(50, innerWidth / innerHeight, 0.01, 100);
camara.position.set(2, 1.4, 2);

const render = new THREE.WebGLRenderer({{ antialias: true }});
render.setSize(innerWidth, innerHeight);
render.setPixelRatio(Math.min(devicePixelRatio, 2));
document.body.appendChild(render.domElement);

escena.add(new THREE.HemisphereLight(0xffffff, 0x333333, 2.2));
const clave = new THREE.DirectionalLight(0xffffff, 2.5);
clave.position.set(3, 4, 2);
escena.add(clave);

// Órbita a mano: usar OrbitControls obligaría a otro archivo suelto, y esto
// son treinta líneas.
let arrastrando = false, ultimoX = 0, ultimoY = 0;
let azimut = Math.PI / 4, elevacion = 0.5, distancia = 3;
const objetivo = new THREE.Vector3(0, 0, 0);

function colocarCamara() {{
  camara.position.set(
    objetivo.x + distancia * Math.cos(elevacion) * Math.cos(azimut),
    objetivo.y + distancia * Math.sin(elevacion),
    objetivo.z + distancia * Math.cos(elevacion) * Math.sin(azimut));
  camara.lookAt(objetivo);
}}

addEventListener('mousedown', e => {{ arrastrando = true; ultimoX = e.clientX; ultimoY = e.clientY; }});
addEventListener('mouseup', () => {{ arrastrando = false; }});
addEventListener('mousemove', e => {{
  if (!arrastrando) return;
  azimut -= (e.clientX - ultimoX) * 0.01;
  elevacion = Math.max(-1.5, Math.min(1.5, elevacion + (e.clientY - ultimoY) * 0.01));
  ultimoX = e.clientX; ultimoY = e.clientY;
  colocarCamara();
}});
addEventListener('wheel', e => {{
  distancia = Math.max(0.2, Math.min(30, distancia * (1 + e.deltaY * 0.001)));
  colocarCamara();
}}, {{ passive: true }});
addEventListener('resize', () => {{
  camara.aspect = innerWidth / innerHeight;
  camara.updateProjectionMatrix();
  render.setSize(innerWidth, innerHeight);
}});

const cargador = new THREE.GLTFLoader();
cargador.parse(base64ToArrayBuffer(GLB_BASE64), '', gltf => {{
  const modelo = gltf.scene;
  const caja = new THREE.Box3().setFromObject(modelo);
  const centro = caja.getCenter(new THREE.Vector3());
  const tamano = caja.getSize(new THREE.Vector3()).length();
  modelo.position.sub(centro);
  distancia = tamano * 1.6;
  colocarCamara();
  escena.add(modelo);
}}, err => {{
  document.getElementById('barra').textContent = 'No pude cargar el modelo: ' + err;
}});

colocarCamara();
(function animar() {{
  requestAnimationFrame(animar);
  render.render(escena, camara);
}})();
</script>
</body>
</html>
"""
