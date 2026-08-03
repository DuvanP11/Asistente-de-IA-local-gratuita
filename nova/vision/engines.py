"""
Motores de reconocimiento facial, intercambiables tras una interfaz común.

**Por qué no DeepFace directamente, como pedía el pliego.** DeepFace necesita
TensorFlow para ejecutar ArcFace, y TensorFlow **no publica ruedas para
Python 3.14** (`pip install tensorflow` responde "from versions: none"). En
este entorno DeepFace se instalaría pero reventaría al primer reconocimiento.

La solución no es bajar de versión de Python — rompería el resto del proyecto —
sino separar *qué* modelo se usa de *quién* lo ejecuta:

    InsightFace  → ArcFace (w600k_r50) sobre onnxruntime.  Motor por defecto.
    DeepFace     → ArcFace sobre TensorFlow. Se usa si el entorno lo permite.
    (hueco)      → un tercer motor solo tendría que implementar FaceEngine.

Ambos ejecutan **el mismo modelo, ArcFace**, que es lo que el pliego pedía de
verdad; lo que cambia es el runtime. Con `VISION_ENGINE=auto` (defecto) se
elige el que esté disponible, y `.model_name` siempre informa cuál se usó.

**Sobre el hardware.** Este equipo es un Apple M1 Pro (arm64), no un Mac Intel:
no hay CUDA que evitar, pero sí un CoreMLExecutionProvider que aprovecha el
Neural Engine. Se usa si está y se cae a CPU si no, sin configuración.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from typing import Any

import numpy as np

from nova.logging_setup import get_logger

_log = get_logger("vision")


class EngineNotAvailable(RuntimeError):
    """No hay ningún motor de reconocimiento facial utilizable."""


class DetectedFace:
    """Una cara encontrada en una imagen, con su vector de identidad."""

    __slots__ = ("bbox", "embedding", "score", "landmarks")

    def __init__(self, bbox, embedding, score: float = 1.0, landmarks=None):
        self.bbox = tuple(int(v) for v in bbox)      # (x1, y1, x2, y2)
        # Se normaliza aquí y no en cada comparación: así el producto
        # escalar entre dos embeddings ya es directamente el coseno.
        self.embedding = _normalize(np.asarray(embedding, dtype=np.float32))
        self.score = float(score)
        self.landmarks = landmarks

    @property
    def area(self) -> int:
        x1, y1, x2, y2 = self.bbox
        return max(0, x2 - x1) * max(0, y2 - y1)

    def __repr__(self) -> str:
        return f"<DetectedFace bbox={self.bbox} score={self.score:.2f}>"


def _normalize(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


class FaceEngine(ABC):
    """Interfaz que cualquier motor debe cumplir."""

    name: str = "?"
    model_name: str = "?"
    dim: int = 512

    @abstractmethod
    def detect(self, image: np.ndarray) -> list[DetectedFace]:
        """Encuentra todas las caras de una imagen BGR."""

    def largest_face(self, image: np.ndarray) -> DetectedFace | None:
        """La cara más grande: casi siempre la persona que interesa.

        Con varias personas en cuadro, la más cercana a la cámara es la que
        está interactuando. Elegir "la primera" daría un resultado que cambia
        según el orden interno del detector, que no es estable.

        Los motores que puedan hacerlo deben sobrescribir esto para calcular
        el embedding de UNA sola cara: con seis personas en cuadro, sacar los
        seis vectores cuesta 600 ms y solo se usa uno.
        """
        faces = self.detect(image)
        if not faces:
            return None
        return max(faces, key=lambda f: f.area)


# ──────────────────────────────────────────────────────────────────────
#  InsightFace — motor por defecto
# ──────────────────────────────────────────────────────────────────────

class InsightFaceEngine(FaceEngine):
    """ArcFace (w600k_r50) + RetinaFace, ejecutados con onnxruntime."""

    name = "insightface"
    model_name = "ArcFace"
    dim = 512

    def __init__(self, model_pack: str = "buffalo_l"):
        # InsightFace emite un FutureWarning de scikit-image en CADA
        # alineación de cara. Con la webcam analizando varias veces por
        # segundo, eso inunda la consola y tapa los mensajes que sí importan
        # (como el error que hace reconectar la sesión de voz).
        import warnings
        warnings.filterwarnings(
            "ignore", category=FutureWarning, module="insightface.*")
        warnings.filterwarnings(
            "ignore", message=r".*`estimate` is deprecated.*")

        from insightface.app import FaceAnalysis

        providers = self._providers()

        # allowed_modules es importante: sin él carga también landmark_3d_68
        # (143 MB) y genderage, que no se usan para nada aquí. Con el filtro,
        # la carga baja de ~4 s a 0,3 s y ahorra unos 150 MB de RAM.
        self._app = FaceAnalysis(
            name=model_pack,
            allowed_modules=["detection", "recognition"],
            providers=providers,
        )
        # ctx_id=-1 fuerza CPU/CoreML; un valor >=0 pediría una GPU CUDA que
        # en un Mac no existe y haría fallar la preparación.
        self._app.prepare(ctx_id=-1, det_size=(640, 640))
        self._lock = threading.Lock()
        self._det_size = (640, 640)
        _log.info("InsightFace listo (%s, proveedores=%s)", model_pack, providers)

    @staticmethod
    def _providers() -> list[str]:
        """CoreML si está (Neural Engine del M1); si no, CPU."""
        try:
            import onnxruntime as ort
            disponibles = ort.get_available_providers()
        except Exception:
            return ["CPUExecutionProvider"]

        preferidos = []
        if "CoreMLExecutionProvider" in disponibles:
            preferidos.append("CoreMLExecutionProvider")
        if "CUDAExecutionProvider" in disponibles:
            preferidos.append("CUDAExecutionProvider")
        preferidos.append("CPUExecutionProvider")
        return preferidos

    def detect(self, image: np.ndarray) -> list[DetectedFace]:
        if image is None or image.size == 0:
            return []

        # El detector no es reentrante: dos hilos (webcam + una comparación
        # pedida por voz) llamándolo a la vez corrompen su estado interno.
        with self._lock:
            faces = self._app.get(image)

            # Una foto ya recortada a la cara (tipo carnet, 112x112) no se
            # detecta con det_size 640: RetinaFace la escala tanto que la
            # cara queda por debajo de su umbral. Comprobado con la imagen de
            # prueba de InsightFace: 0 caras a 640, 1 cara a 320.
            if not faces and min(image.shape[:2]) <= 320:
                faces = self._retry_smaller(image)

        return [
            DetectedFace(
                bbox=f.bbox,
                embedding=f.normed_embedding,
                score=float(getattr(f, "det_score", 1.0)),
                landmarks=getattr(f, "kps", None),
            )
            for f in faces
        ]

    def largest_face(self, image: np.ndarray) -> DetectedFace | None:
        """Detecta todas las caras pero saca el vector de UNA sola.

        `app.get()` calcula el embedding de cada cara que encuentra. Con seis
        personas en cuadro son 600 ms por fotograma; con una, 153 ms. Como
        aquí solo interesa la más grande, se separan los dos pasos: detectar
        (26 ms) y luego reconocer únicamente a esa.

        En la webcam esto se ejecuta varias veces por segundo, así que la
        diferencia no es teórica: es la CPU que necesita el audio en tiempo
        real para no cortarse.
        """
        if image is None or image.size == 0:
            return None

        try:
            from insightface.app.common import Face

            with self._lock:
                cajas, puntos = self._app.det_model.detect(
                    image, max_num=0, metric="default")

                if cajas is None or len(cajas) == 0:
                    if min(image.shape[:2]) <= 320:
                        caras = self._retry_smaller(image)
                        if caras:
                            mayor = max(caras, key=lambda f: (f.bbox[2] - f.bbox[0])
                                        * (f.bbox[3] - f.bbox[1]))
                            return DetectedFace(
                                bbox=mayor.bbox, embedding=mayor.normed_embedding,
                                score=float(getattr(mayor, "det_score", 1.0)))
                    return None

                # Índice de la caja con mayor área.
                areas = [(c[2] - c[0]) * (c[3] - c[1]) for c in cajas]
                indice = int(max(range(len(areas)), key=lambda i: areas[i]))

                caja = cajas[indice]
                cara = Face(bbox=caja[0:4], det_score=caja[4],
                            kps=(puntos[indice] if puntos is not None else None))
                self._app.models["recognition"].get(image, cara)

            return DetectedFace(
                bbox=cara.bbox, embedding=cara.normed_embedding,
                score=float(cara.det_score), landmarks=cara.kps,
            )
        except Exception as exc:
            # Ante cualquier cambio de la API de InsightFace, se cae al camino
            # genérico en vez de dejar la visión inservible.
            _log.debug("ruta rápida de largest_face falló (%r); uso detect()", exc)
            return super().largest_face(image)

    def _retry_smaller(self, image: np.ndarray) -> list:
        """Segundo intento con la ventana de detección reducida."""
        for size in ((320, 320), (160, 160)):
            try:
                self._app.prepare(ctx_id=-1, det_size=size, det_thresh=0.3)
                faces = self._app.get(image)
                if faces:
                    _log.debug("cara detectada al reintentar con det_size=%s", size)
                    return faces
            except Exception as exc:
                _log.debug("reintento con det_size=%s falló: %r", size, exc)
            finally:
                # Restaurar siempre: si no, la siguiente imagen grande se
                # analizaría con una ventana pequeña y perdería caras.
                try:
                    self._app.prepare(ctx_id=-1, det_size=self._det_size)
                except Exception:
                    pass
        return []


# ──────────────────────────────────────────────────────────────────────
#  DeepFace — motor alternativo
# ──────────────────────────────────────────────────────────────────────

class DeepFaceEngine(FaceEngine):
    """ArcFace sobre TensorFlow, vía DeepFace.

    Requiere un entorno con TensorFlow (Python ≤ 3.13 a día de hoy). Se deja
    implementado y probado para que funcione en cuanto el entorno lo permita,
    o si Nova se despliega en otra máquina.
    """

    name = "deepface"
    model_name = "ArcFace"
    dim = 512

    def __init__(self, detector: str = "opencv"):
        from deepface import DeepFace           # exige tensorflow

        self._deepface = DeepFace
        self._detector = detector
        self._lock = threading.Lock()
        # Construir el modelo aquí (y no en la primera llamada) hace que un
        # entorno sin TensorFlow falle durante la selección de motor, que es
        # donde se puede caer al siguiente, y no a mitad de un reconocimiento.
        self._model = DeepFace.build_model("ArcFace")
        _log.info("DeepFace listo (ArcFace, detector=%s)", detector)

    def detect(self, image: np.ndarray) -> list[DetectedFace]:
        if image is None or image.size == 0:
            return []
        try:
            with self._lock:
                representaciones = self._deepface.represent(
                    img_path=image,
                    model_name="ArcFace",
                    detector_backend=self._detector,
                    enforce_detection=False,     # devolver [] en vez de lanzar
                    align=True,
                )
        except Exception as exc:
            _log.warning("DeepFace.represent falló: %r", exc)
            return []

        salida = []
        for rep in representaciones or []:
            area = rep.get("facial_area", {}) or {}
            x, y = int(area.get("x", 0)), int(area.get("y", 0))
            w, h = int(area.get("w", 0)), int(area.get("h", 0))
            # DeepFace con enforce_detection=False devuelve la imagen entera
            # como "cara" cuando no encuentra ninguna. Ese resultado es basura
            # y hay que descartarlo, no tratarlo como una detección válida.
            if w <= 0 or h <= 0:
                continue
            salida.append(DetectedFace(
                bbox=(x, y, x + w, y + h),
                embedding=rep.get("embedding", []),
                score=float(rep.get("face_confidence", 1.0)),
            ))
        return salida


# ──────────────────────────────────────────────────────────────────────
#  Selección
# ──────────────────────────────────────────────────────────────────────

_ENGINES = {
    "insightface": InsightFaceEngine,
    "deepface": DeepFaceEngine,
}

_engine: FaceEngine | None = None
_engine_lock = threading.Lock()
_engine_error: str = ""


def available_engines() -> dict[str, bool]:
    """Qué motores se pueden importar aquí. No los construye."""
    estado = {}
    for nombre in _ENGINES:
        try:
            if nombre == "insightface":
                import insightface  # noqa: F401
            elif nombre == "deepface":
                import tensorflow   # noqa: F401  — el requisito real
                import deepface     # noqa: F401
            estado[nombre] = True
        except Exception:
            estado[nombre] = False
    return estado


def get_engine(force: str | None = None) -> FaceEngine:
    """Motor único del proceso, construido al primer uso.

    Cargar el modelo cuesta cientos de MB de RAM: se hace una sola vez y solo
    cuando de verdad se va a reconocer algo. Un Nova que nunca usa la cámara
    no paga nada por que este módulo exista.
    """
    global _engine, _engine_error

    if _engine is not None and force is None:
        return _engine

    with _engine_lock:
        if _engine is not None and force is None:
            return _engine

        from nova.settings import get_settings
        preferencia = (force or get_settings().vision_engine or "auto").lower()

        if preferencia == "auto":
            orden = ["insightface", "deepface"]
        elif preferencia in _ENGINES:
            orden = [preferencia]
        else:
            _log.warning("VISION_ENGINE=%r no existe; uso auto", preferencia)
            orden = ["insightface", "deepface"]

        errores = []
        for nombre in orden:
            try:
                _log.info("Cargando motor de visión: %s…", nombre)
                motor = _ENGINES[nombre]()
                _engine = motor
                _engine_error = ""
                return motor
            except ImportError as exc:
                errores.append(f"{nombre}: no instalado ({exc})")
                _log.info("motor %s no disponible: %r", nombre, exc)
            except Exception as exc:
                errores.append(f"{nombre}: {exc}")
                _log.warning("motor %s falló al cargar: %r", nombre, exc)

        _engine_error = " · ".join(errores)
        raise EngineNotAvailable(
            "No hay motor de reconocimiento facial disponible. "
            + _engine_error
            + ". Instala InsightFace con: pip install insightface onnxruntime"
        )


def engine_status() -> dict:
    """Diagnóstico sin construir nada."""
    from nova.settings import get_settings
    s = get_settings()
    info = {
        "policy": s.vision_engine,
        "loaded": _engine is not None,
        "engine": _engine.name if _engine else "",
        "model": _engine.model_name if _engine else "",
        "available": available_engines(),
        "last_error": _engine_error,
    }
    try:
        import onnxruntime as ort
        info["providers"] = ort.get_available_providers()
    except Exception:
        info["providers"] = []
    return info


def unload_engine() -> None:
    """Suelta el modelo y su memoria. Para pruebas y para liberar RAM."""
    global _engine
    with _engine_lock:
        _engine = None
