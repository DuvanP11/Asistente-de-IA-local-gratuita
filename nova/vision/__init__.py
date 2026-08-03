"""
Visión de Nova: reconocimiento facial local, sin enviar nada fuera.

Nada de este paquete hace una petición de red salvo la primera descarga del
modelo. Las imágenes no salen del equipo, no se guarda vídeo continuo y solo
se registran eventos (y capturas si se piden explícitamente).

Uso típico:

    from nova.vision import compare_faces, register_person, identify_current_person

    compare_faces("a.jpg", "b.jpg")
    # {'same_person': True, 'confidence': 97.4, 'distance': 0.23, 'model': 'ArcFace'}
"""

from nova.vision.engines import get_engine, FaceEngine, EngineNotAvailable
from nova.vision.faces import (
    FaceRecognizer, get_recognizer,
    compare_faces, register_person, search_face, forget_person, list_people,
)
from nova.vision.camera import (
    CameraStream, get_camera,
    start_camera, stop_camera, identify_current_person,
)

__all__ = [
    "get_engine", "FaceEngine", "EngineNotAvailable",
    "FaceRecognizer", "get_recognizer",
    "compare_faces", "register_person", "search_face",
    "forget_person", "list_people",
    "CameraStream", "get_camera",
    "start_camera", "stop_camera", "identify_current_person",
]
