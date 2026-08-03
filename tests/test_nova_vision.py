"""
Tests de visión y de la API local.

Los de reconocimiento **no necesitan cámara ni red**: usan las imágenes de
ejemplo que trae InsightFace y generan variantes (brillo, giro, espejo,
desenfoque) para simular "la misma persona en otra foto". Si InsightFace no
está instalado, se saltan en lugar de fallar.

Los de la API arrancan un servidor de verdad en un puerto libre y le hablan
por HTTP: probar los handlers llamándolos a mano no comprobaría ni la
autenticación ni el enrutado, que es justo donde estaba el bug de las
anotaciones.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

# ── Utilidades compartidas ────────────────────────────────────────────

def _tiene_insightface() -> bool:
    try:
        import insightface  # noqa: F401
        return True
    except Exception:
        return False


requiere_motor = pytest.mark.skipif(
    not _tiene_insightface(),
    reason="InsightFace no está instalado",
)


@pytest.fixture(scope="module")
def caras_de_prueba(tmp_path_factory):
    """Tres 'personas' recortadas de la foto de grupo de InsightFace.

    Ámbito de módulo: recortar y detectar cuesta unos segundos y el resultado
    es el mismo para todos los tests.
    """
    pytest.importorskip("insightface")
    pytest.importorskip("cv2")
    import cv2
    import insightface
    from nova.vision.engines import get_engine

    origen = Path(insightface.__file__).parent / "data" / "images" / "t1.jpg"
    if not origen.exists():
        pytest.skip("faltan las imágenes de ejemplo de InsightFace")

    imagen = cv2.imread(str(origen))
    motor = get_engine()
    detectadas = motor.detect(imagen)
    if len(detectadas) < 3:
        pytest.skip("la foto de ejemplo no tiene caras suficientes")

    detectadas = sorted(detectadas, key=lambda c: c.bbox[0])
    destino = tmp_path_factory.mktemp("caras")
    salida = {}

    for indice, nombre in enumerate(["uno", "dos", "tres"]):
        x1, y1, x2, y2 = detectadas[indice].bbox
        alto, ancho = imagen.shape[:2]
        margen = 45
        recorte = imagen[max(0, y1 - margen):min(alto, y2 + margen),
                         max(0, x1 - margen):min(ancho, x2 + margen)]
        principal = destino / f"{nombre}_a.jpg"
        variante = destino / f"{nombre}_b.jpg"
        cv2.imwrite(str(principal), recorte)
        # Variante: brillo + espejo. Es "otra foto de la misma persona".
        cv2.imwrite(str(variante),
                    cv2.flip(cv2.convertScaleAbs(recorte, beta=40), 1))
        salida[nombre] = (str(principal), str(variante))

    return salida


# ── Motor ─────────────────────────────────────────────────────────────

class TestMotor:
    def test_estado_sin_cargar_nada(self):
        from nova.vision.engines import engine_status
        estado = engine_status()
        assert "available" in estado and isinstance(estado["available"], dict)
        assert "insightface" in estado["available"]

    @requiere_motor
    def test_el_modelo_es_arcface(self):
        from nova.vision.engines import get_engine
        motor = get_engine()
        assert motor.model_name == "ArcFace", "el pliego pide ArcFace"
        assert motor.dim == 512

    @requiere_motor
    def test_embeddings_normalizados(self, caras_de_prueba):
        """Deben venir normalizados: el producto escalar ES el coseno."""
        import cv2
        import numpy as np
        from nova.vision.engines import get_engine

        ruta = caras_de_prueba["uno"][0]
        cara = get_engine().largest_face(cv2.imread(ruta))
        assert cara is not None
        assert abs(float(np.linalg.norm(cara.embedding)) - 1.0) < 1e-4

    @requiere_motor
    def test_imagen_vacia_no_revienta(self):
        import numpy as np
        from nova.vision.engines import get_engine
        assert get_engine().detect(np.zeros((0, 0, 3), dtype=np.uint8)) == []
        assert get_engine().detect(None) == []

    @requiere_motor
    def test_detecta_en_foto_recortada(self):
        """Regresión: una foto tipo carnet daba 0 caras con det_size=640."""
        import cv2
        import insightface
        from nova.vision.engines import get_engine

        recortada = (Path(insightface.__file__).parent / "data" / "images"
                     / "Tom_Hanks_54745.png")
        if not recortada.exists():
            pytest.skip("no está la imagen recortada de ejemplo")
        imagen = cv2.imread(str(recortada))
        assert imagen.shape[0] <= 200, "se esperaba una imagen pequeña"
        assert get_engine().largest_face(imagen) is not None, (
            "el reintento con det_size menor no funcionó")


# ── Comparación ───────────────────────────────────────────────────────

class TestComparar:
    @requiere_motor
    def test_contrato_del_pliego(self, temp_home, caras_de_prueba):
        from nova.vision import compare_faces
        a, b = caras_de_prueba["uno"]
        resultado = compare_faces(a, b)

        for clave in ("same_person", "confidence", "distance", "model"):
            assert clave in resultado, f"falta {clave} en la respuesta"
        assert isinstance(resultado["same_person"], bool)
        assert 0.0 <= resultado["confidence"] <= 100.0
        assert resultado["model"] == "ArcFace"

    @requiere_motor
    def test_misma_persona(self, temp_home, caras_de_prueba):
        from nova.vision import compare_faces
        a, b = caras_de_prueba["uno"]
        resultado = compare_faces(a, b)
        assert resultado["same_person"] is True
        assert resultado["confidence"] > 80
        assert resultado["distance"] < 0.3

    @requiere_motor
    def test_personas_distintas(self, temp_home, caras_de_prueba):
        from nova.vision import compare_faces
        resultado = compare_faces(caras_de_prueba["uno"][0],
                                  caras_de_prueba["dos"][0])
        assert resultado["same_person"] is False
        assert resultado["distance"] > 0.5

    @requiere_motor
    def test_imagen_inexistente_da_error_no_excepcion(self, temp_home, caras_de_prueba):
        from nova.vision import compare_faces
        resultado = compare_faces(caras_de_prueba["uno"][0], "/no/existe.jpg")
        assert resultado["same_person"] is False
        assert "error" in resultado

    def test_confianza_50_en_el_umbral(self):
        """Justo en el umbral la decisión es dudosa: 50 %."""
        from nova.vision.faces import _confidence
        assert _confidence(0.40, 0.40) == 50.0
        assert _confidence(1.00, 0.40) == 100.0
        assert _confidence(-1.0, 0.40) == 100.0     # rotundamente distintas
        assert 50 < _confidence(0.70, 0.40) < 100


# ── Base de rostros ───────────────────────────────────────────────────

class TestBaseDeRostros:
    @requiere_motor
    def test_registrar_y_buscar(self, temp_home, caras_de_prueba):
        from nova.vision.faces import FaceRecognizer

        reconocedor = FaceRecognizer()
        for nombre in ("uno", "dos", "tres"):
            principal, variante = caras_de_prueba[nombre]
            resultado = reconocedor.register(nombre, [principal, variante])
            assert resultado["ok"], resultado
            assert resultado["registered"] == 2

        assert len(reconocedor.list_people()) == 3

        # Buscar con la foto original: debe encontrar a la persona correcta.
        for nombre in ("uno", "dos", "tres"):
            encontrado = reconocedor.search(caras_de_prueba[nombre][0])
            assert encontrado["found"], f"no encontró a {nombre}: {encontrado}"
            assert encontrado["name"] == nombre

    @requiere_motor
    def test_desconocido_no_se_confunde(self, temp_home, caras_de_prueba):
        from nova.vision.faces import FaceRecognizer
        reconocedor = FaceRecognizer()
        reconocedor.register("uno", [caras_de_prueba["uno"][0]])

        # 'tres' no está registrada: no debe salir como 'uno'.
        resultado = reconocedor.search(caras_de_prueba["tres"][0])
        assert resultado["found"] is False

    @requiere_motor
    def test_registro_sin_cara_se_rechaza(self, temp_home, tmp_path):
        import cv2
        import numpy as np
        from nova.vision.faces import FaceRecognizer

        plano = tmp_path / "pared.jpg"
        cv2.imwrite(str(plano), np.full((300, 300, 3), 128, dtype=np.uint8))

        resultado = FaceRecognizer().register("fantasma", [str(plano)])
        assert resultado["ok"] is False
        assert resultado["rejected"]

    @requiere_motor
    def test_olvidar(self, temp_home, caras_de_prueba):
        from nova.vision.faces import FaceRecognizer
        reconocedor = FaceRecognizer()
        reconocedor.register("temporal", [caras_de_prueba["uno"][0]])
        assert any(p["name"] == "temporal" for p in reconocedor.list_people())

        assert reconocedor.forget("temporal")["ok"]
        assert not any(p["name"] == "temporal" for p in reconocedor.list_people())

    @requiere_motor
    def test_embeddings_persisten_entre_instancias(self, temp_home, caras_de_prueba):
        """El coste de calcular embeddings se paga una vez, no en cada arranque."""
        from nova.vision.faces import FaceRecognizer
        FaceRecognizer().register("persistente", [caras_de_prueba["dos"][0]])

        otra = FaceRecognizer()      # instancia nueva, caché vacía
        assert otra.count_images("persistente") == 1
        assert otra.search(caras_de_prueba["dos"][0])["name"] == "persistente"

    def test_nombre_con_barras_se_rechaza(self, temp_home):
        """Un nombre con '/' saldría de data/faces/ al crear la carpeta."""
        from nova.vision.faces import FaceRecognizer
        resultado = FaceRecognizer().register("../../etc/passwd", ["x.jpg"])
        assert resultado["ok"] is False
        assert "no válido" in resultado["error"]


# ── Cámara ────────────────────────────────────────────────────────────

class TestCamara:
    def test_estado_sin_arrancar(self, temp_home):
        from nova.vision.camera import CameraStream
        camara = CameraStream()
        assert camara.running is False
        assert camara.current_person()["person"] is None

    def test_desactivada_no_arranca(self, temp_home, monkeypatch):
        temp_home.enable_vision = False
        from nova.vision.camera import CameraStream
        resultado = CameraStream().start()
        assert resultado["ok"] is False
        assert "desactivada" in resultado["error"]

    def test_stop_sin_start_no_falla(self, temp_home):
        from nova.vision.camera import CameraStream
        assert CameraStream().stop()["ok"] is True

    def test_los_eventos_se_describen(self):
        from nova.vision.camera import (
            VisionEvent, EVENT_PERSON_RECOGNIZED, EVENT_CAMERA_DISCONNECTED)
        evento = VisionEvent(EVENT_PERSON_RECOGNIZED, person="ana", confidence=95.0)
        assert "ana" in evento.describe()
        assert "kind" in evento.as_dict()
        assert VisionEvent(EVENT_CAMERA_DISCONNECTED).describe()

    def test_se_apaga_sola_por_inactividad(self, temp_home):
        """Regresión: la cámara se quedaba encendida para siempre.

        Un simple '¿quién está delante?' la encendía y nadie la apagaba. El
        análisis continuo competía por la CPU con el audio en tiempo real de
        la conversación y la sesión de voz se caía una y otra vez.
        """
        temp_home.camera_idle_timeout = 3.0
        temp_home.camera_fps = 1.0

        from nova.vision.camera import CameraStream
        camara = CameraStream()
        if not camara.start().get("ok"):
            pytest.skip("no hay cámara disponible en este equipo")

        try:
            assert camara.running
            time.sleep(6)
            assert not camara.running, "la cámara no se apagó sola"
        finally:
            camara.stop()

    def test_consultar_renueva_el_plazo(self, temp_home):
        temp_home.camera_idle_timeout = 4.0
        from nova.vision.camera import CameraStream
        camara = CameraStream()
        if not camara.start().get("ok"):
            pytest.skip("no hay cámara disponible en este equipo")

        try:
            time.sleep(3)
            camara.current_person()      # cuenta como uso
            time.sleep(3)
            assert camara.running, "la consulta debería haber renovado el plazo"
        finally:
            camara.stop()

    def test_keep_alive_no_se_apaga(self, temp_home):
        temp_home.camera_idle_timeout = 2.0
        from nova.vision.camera import CameraStream
        camara = CameraStream()
        if not camara.start(keep_alive=True).get("ok"):
            pytest.skip("no hay cámara disponible en este equipo")

        try:
            time.sleep(5)
            assert camara.running, "con keep_alive no debe apagarse"
        finally:
            camara.stop()

    def test_capturas_apagadas_por_defecto(self, temp_home):
        """Privacidad: no se guardan imágenes salvo que se pida."""
        assert temp_home.save_snapshots is False

        import numpy as np
        from nova.vision.camera import CameraStream
        marco = np.zeros((100, 100, 3), dtype=np.uint8)
        assert CameraStream()._save_snapshot(marco, "prueba") == ""


# ── API local ─────────────────────────────────────────────────────────

def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def api(temp_home, monkeypatch):
    """Servidor real en un puerto libre, apagado al terminar."""
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")

    import nova.api.server as server
    monkeypatch.setattr(server, "_token", "", raising=False)
    monkeypatch.setattr(server, "_server_thread", None, raising=False)
    monkeypatch.setattr(server, "_server", None, raising=False)

    temp_home.enable_api = True
    temp_home.api_port = _puerto_libre()
    temp_home.api_token = "token-de-prueba"

    resultado = server.start_api()
    assert resultado.get("ok"), resultado
    time.sleep(0.4)
    yield resultado
    server.stop_api()


def _peticion(base: str, ruta: str, datos=None, token: str | None = None):
    peticion = urllib.request.Request(
        base + ruta, method="POST" if datos is not None else "GET")
    if token:
        peticion.add_header("X-Nova-Token", token)
    if datos is not None:
        peticion.add_header("Content-Type", "application/json")
        peticion.data = json.dumps(datos).encode()
    try:
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            return respuesta.status, json.loads(respuesta.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


class TestAPI:
    def test_health_no_pide_token(self, api):
        estado, cuerpo = _peticion(api["url"], "/health")
        assert estado == 200
        assert cuerpo["status"] in ("ok", "degraded")

    def test_sin_token_401(self, api):
        estado, _ = _peticion(api["url"], "/status")
        assert estado == 401

    def test_token_incorrecto_401(self, api):
        estado, _ = _peticion(api["url"], "/status", token="token-equivocado")
        assert estado == 401

    def test_token_correcto_200(self, api):
        estado, _ = _peticion(api["url"], "/status", token=api["token"])
        assert estado == 200

    def test_execute_respeta_las_guardas(self, api):
        estado, cuerpo = _peticion(api["url"], "/execute",
                                   {"command": "rm -rf /"}, token=api["token"])
        assert estado == 200
        assert cuerpo["ok"] is False
        assert "bloqueado" in cuerpo["blocked"].lower()

    def test_execute_comando_normal(self, api):
        estado, cuerpo = _peticion(api["url"], "/execute",
                                   {"command": "echo prueba-api"}, token=api["token"])
        assert estado == 200 and cuerpo["ok"]
        assert "prueba-api" in cuerpo["stdout"]

    def test_execute_python(self, api):
        estado, cuerpo = _peticion(api["url"], "/execute",
                                   {"code": "print(6*7)"}, token=api["token"])
        assert estado == 200 and "42" in cuerpo["stdout"]

    def test_execute_sin_nada_da_400(self, api):
        estado, _ = _peticion(api["url"], "/execute", {}, token=api["token"])
        assert estado == 400

    def test_no_escucha_fuera_de_localhost(self, api, temp_home):
        """API_HOST se fuerza a 127.0.0.1 aunque se configure otra cosa."""
        import nova.api.server as server
        server.stop_api()
        server._server_thread = None
        server._server = None
        temp_home.api_host = "0.0.0.0"
        temp_home.api_port = _puerto_libre()
        resultado = server.start_api()
        try:
            assert "127.0.0.1" in resultado["url"]
        finally:
            server.stop_api()

    @requiere_motor
    def test_vision_compare_por_http(self, api, caras_de_prueba):
        a, b = caras_de_prueba["uno"]
        estado, cuerpo = _peticion(api["url"], "/vision/compare",
                                   {"image1": a, "image2": b}, token=api["token"])
        assert estado == 200
        assert cuerpo["same_person"] is True
        assert cuerpo["model"] == "ArcFace"

    @requiere_motor
    def test_vision_compare_imagen_mala_da_422(self, api, caras_de_prueba):
        estado, cuerpo = _peticion(
            api["url"], "/vision/compare",
            {"image1": "/no/existe.jpg", "image2": caras_de_prueba["uno"][0]},
            token=api["token"])
        assert estado == 422
        assert "error" in cuerpo

    def test_vision_people_vacio(self, api):
        estado, cuerpo = _peticion(api["url"], "/vision/people", token=api["token"])
        assert estado == 200 and "people" in cuerpo


# ── Tool de voz ───────────────────────────────────────────────────────

class TestToolDeVision:
    def test_declarada_con_prefijo(self):
        from nova.api.tools import NOVA_TOOL_DECLARATIONS
        nombres = {t["name"] for t in NOVA_TOOL_DECLARATIONS}
        assert "nova_vision" in nombres
        assert all(n.startswith("nova_") for n in nombres)

    def test_accion_invalida_no_lanza(self, temp_home):
        from nova.api.tools import execute_nova_tool
        respuesta = execute_nova_tool("nova_vision", {"action": "volar"})
        assert isinstance(respuesta, str) and "no conozco" in respuesta.lower()

    def test_desactivada_lo_dice(self, temp_home):
        temp_home.enable_vision = False
        from nova.api.tools import execute_nova_tool
        assert "desactivada" in execute_nova_tool("nova_vision", {"action": "who"})

    @requiere_motor
    def test_compare_devuelve_frase(self, temp_home, caras_de_prueba):
        from nova.api.tools import execute_nova_tool
        a, b = caras_de_prueba["uno"]
        respuesta = execute_nova_tool(
            "nova_vision", {"action": "compare", "image1": a, "image2": b})
        assert "misma persona" in respuesta.lower()
