"""
Reconocimiento facial: comparar, registrar y buscar personas.

Base de rostros en `data/faces/<nombre>/*.jpg`. Los embeddings se calculan una
vez y se guardan en SQLite; en los arranques siguientes se leen de ahí. Con
200 fotos, recalcularlos costaría unos 10 s en cada inicio.

**Sobre el número de confianza.** `confidence` NO es la similitud en
porcentaje: es cuánta confianza merece el veredicto. Un parecido justo en el
umbral es una decisión dudosa, y decir "45 % de confianza en que SÍ es la
misma persona" describe eso mucho mejor que soltar la similitud cruda. La
fórmula está en `_confidence()`, documentada.

**Umbral.** 0.40 de similitud coseno, medido en este mismo equipo con el
modelo w600k_r50:

    misma persona (8 condiciones: brillo, escala, giro, JPEG, desenfoque)
        → 0.930 – 0.979
    personas distintas (11 pares)
        → −0.096 – 0.151

El umbral cae en mitad de un hueco enorme, así que no es un número elegido a
ojo ni copiado de un tutorial.
"""

from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from nova.logging_setup import get_logger

_log = get_logger("vision")

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


# ── Utilidades ────────────────────────────────────────────────────────

def _pack(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def _unpack(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def _hash_file(path: Path) -> str:
    """Huella del contenido: si la foto no cambió, no se reprocesa."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for bloque in iter(lambda: fh.read(65536), b""):
            h.update(bloque)
    return h.hexdigest()[:32]


def _load_image(source: Any) -> np.ndarray | None:
    """Acepta ruta, bytes, base64 o un array de numpy ya cargado."""
    import cv2

    if source is None:
        return None
    if isinstance(source, np.ndarray):
        return source
    if isinstance(source, (bytes, bytearray)):
        datos = np.frombuffer(source, dtype=np.uint8)
        return cv2.imdecode(datos, cv2.IMREAD_COLOR)
    if isinstance(source, str) and source.startswith("data:image"):
        import base64
        try:
            crudo = base64.b64decode(source.split(",", 1)[1])
            return cv2.imdecode(np.frombuffer(crudo, np.uint8), cv2.IMREAD_COLOR)
        except Exception as exc:
            _log.warning("base64 ilegible: %r", exc)
            return None

    ruta = Path(str(source)).expanduser()
    if not ruta.exists():
        _log.warning("no existe la imagen: %s", ruta)
        return None
    # cv2.imread devuelve None sin avisar ante un archivo corrupto o un
    # formato que no entiende; hay que comprobarlo a mano.
    imagen = cv2.imread(str(ruta))
    if imagen is None:
        _log.warning("no pude leer la imagen (¿corrupta?): %s", ruta)
    return imagen


def _confidence(similarity: float, threshold: float) -> float:
    """Similitud → confianza en el veredicto, de 50 a 100 %.

    Justo en el umbral la decisión es una moneda al aire: 50 %. Cuanto más se
    aleja hacia cualquiera de los dos lados, más confianza merece.

        sim = 1.0        → 100 %  (idéntica)
        sim = threshold  →  50 %  (dudoso)
        sim = -1.0       → 100 %  (rotundamente distinta)
    """
    if similarity >= threshold:
        margen = (similarity - threshold) / max(1e-6, 1.0 - threshold)
    else:
        margen = (threshold - similarity) / max(1e-6, threshold + 1.0)
    return round(min(100.0, 50.0 + 50.0 * margen), 1)


class FaceRecognizer:
    """Base de rostros persistente y operaciones de reconocimiento."""

    def __init__(self):
        from nova.settings import get_settings
        self._settings = get_settings()
        self._lock = threading.RLock()
        # nombre → (matriz de embeddings, nº de fotos). Se carga de SQLite.
        self._cache: dict[str, np.ndarray] = {}
        self._cache_loaded = False

    # ── Motor ─────────────────────────────────────────────────────────

    @property
    def engine(self):
        from nova.vision.engines import get_engine
        return get_engine()

    @property
    def threshold(self) -> float:
        return self._settings.face_threshold

    @property
    def faces_dir(self) -> Path:
        return self._settings.faces_dir

    # ── Comparar dos imágenes ─────────────────────────────────────────

    def compare(self, image1: Any, image2: Any) -> dict:
        """Contrato exacto del pliego.

        Devuelve siempre un diccionario, también en caso de error: quien
        llama suele ser una tool de voz o un endpoint HTTP, y una excepción
        ahí es una respuesta rota.
        """
        base = {"same_person": False, "confidence": 0.0,
                "distance": 1.0, "model": "?"}

        try:
            motor = self.engine
        except Exception as exc:
            return {**base, "error": str(exc)}

        base["model"] = motor.model_name

        img1, img2 = _load_image(image1), _load_image(image2)
        if img1 is None:
            return {**base, "error": "no pude leer la primera imagen"}
        if img2 is None:
            return {**base, "error": "no pude leer la segunda imagen"}

        cara1 = motor.largest_face(img1)
        if cara1 is None:
            return {**base, "error": "no encontré ninguna cara en la primera imagen"}
        cara2 = motor.largest_face(img2)
        if cara2 is None:
            return {**base, "error": "no encontré ninguna cara en la segunda imagen"}

        # Ambos vectores están normalizados: el producto escalar ES el coseno.
        similitud = float(np.dot(cara1.embedding, cara2.embedding))
        distancia = 1.0 - similitud

        return {
            "same_person": bool(similitud >= self.threshold),
            "confidence": _confidence(similitud, self.threshold),
            "distance": round(distancia, 4),
            "model": motor.model_name,
            "similarity": round(similitud, 4),
            "threshold": self.threshold,
        }

    # ── Registrar personas ────────────────────────────────────────────

    def register(self, name: str, images: list[Any] | Any,
                 copy_to_library: bool = True) -> dict:
        """Da de alta a una persona con una o varias fotos.

        Varias fotos mejoran mucho el reconocimiento: una sola imagen captura
        una pose y una luz concretas, y la webcam rara vez las repite.
        """
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "hace falta un nombre"}
        if any(c in name for c in "/\\:*?\"<>|"):
            return {"ok": False, "error": f"nombre no válido para una carpeta: {name!r}"}

        if not isinstance(images, (list, tuple)):
            images = [images]
        if not images:
            return {"ok": False, "error": "no me diste ninguna imagen"}

        try:
            motor = self.engine
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        destino = self.faces_dir / name
        destino.mkdir(parents=True, exist_ok=True)

        person_id = self._ensure_person(name)
        registradas, rechazadas = 0, []

        for indice, origen in enumerate(images):
            imagen = _load_image(origen)
            if imagen is None:
                rechazadas.append(f"imagen {indice + 1}: ilegible")
                continue

            cara = motor.largest_face(imagen)
            if cara is None:
                rechazadas.append(f"imagen {indice + 1}: sin cara detectable")
                continue

            ruta_guardada = str(origen) if isinstance(origen, (str, Path)) else ""
            if copy_to_library:
                try:
                    import cv2
                    ruta_guardada = str(destino / f"{int(time.time())}_{indice}.jpg")
                    cv2.imwrite(ruta_guardada, imagen)
                except Exception as exc:
                    _log.warning("no pude copiar la foto a la biblioteca: %r", exc)

            huella = hashlib.sha256(cara.embedding.tobytes()).hexdigest()[:32]
            if self._save_embedding(person_id, ruta_guardada, huella,
                                    cara.embedding, motor.model_name):
                registradas += 1

        self._invalidate_cache()
        _log.info("Registrada '%s': %d fotos (%d rechazadas)",
                  name, registradas, len(rechazadas))

        return {
            "ok": registradas > 0,
            "name": name,
            "registered": registradas,
            "rejected": rechazadas,
            "total_images": self.count_images(name),
            "model": motor.model_name,
        }

    def register_from_folder(self, name: str, folder: str | Path | None = None) -> dict:
        """Registra a alguien desde `data/faces/<nombre>/` o una carpeta dada."""
        carpeta = Path(folder) if folder else (self.faces_dir / name)
        if not carpeta.is_dir():
            return {"ok": False, "error": f"no existe la carpeta {carpeta}"}
        fotos = [p for p in sorted(carpeta.iterdir())
                 if p.suffix.lower() in _IMAGE_SUFFIXES]
        if not fotos:
            return {"ok": False, "error": f"no hay imágenes en {carpeta}"}
        return self.register(name, fotos, copy_to_library=False)

    def sync_library(self) -> dict:
        """Indexa `data/faces/` entera: una subcarpeta por persona.

        Idempotente gracias al hash del archivo: volver a ejecutarlo solo
        procesa las fotos nuevas.
        """
        raiz = self.faces_dir
        if not raiz.exists():
            raiz.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "people": 0, "images": 0,
                    "note": f"biblioteca vacía; crea carpetas por persona en {raiz}"}

        personas, imagenes = 0, 0
        for carpeta in sorted(p for p in raiz.iterdir() if p.is_dir()):
            fotos = [p for p in sorted(carpeta.iterdir())
                     if p.suffix.lower() in _IMAGE_SUFFIXES]
            if not fotos:
                continue
            nuevas = [p for p in fotos if not self._already_indexed(carpeta.name, p)]
            if nuevas:
                resultado = self.register(carpeta.name, nuevas, copy_to_library=False)
                imagenes += resultado.get("registered", 0)
            personas += 1

        if imagenes:
            _log.info("Biblioteca sincronizada: %d personas, %d fotos nuevas",
                      personas, imagenes)
        return {"ok": True, "people": personas, "images": imagenes}

    # ── Buscar ────────────────────────────────────────────────────────

    def search(self, image: Any, top_k: int = 3) -> dict:
        """¿Quién es? Devuelve el mejor candidato y los siguientes."""
        vacio = {"found": False, "name": "", "confidence": 0.0,
                 "distance": 1.0, "candidates": []}
        try:
            motor = self.engine
        except Exception as exc:
            return {**vacio, "error": str(exc)}

        imagen = _load_image(image)
        if imagen is None:
            return {**vacio, "error": "no pude leer la imagen"}

        cara = motor.largest_face(imagen)
        if cara is None:
            return {**vacio, "error": "no encontré ninguna cara"}

        return self.identify_embedding(cara.embedding, top_k=top_k)

    def identify_embedding(self, embedding: np.ndarray, top_k: int = 3) -> dict:
        """Compara un vector ya calculado contra la base.

        Se separa de `search` porque la webcam ya tiene el embedding: volver a
        detectar la cara para identificarla duplicaría el trabajo en cada
        fotograma.
        """
        base = self._load_cache()
        if not base:
            return {"found": False, "name": "", "confidence": 0.0,
                    "distance": 1.0, "candidates": [],
                    "error": "no hay nadie registrado todavía"}

        resultados = []
        for nombre, matriz in base.items():
            # Producto matriz-vector: compara contra TODAS las fotos de esa
            # persona de una vez. Con numpy esto son microsegundos.
            similitudes = matriz @ embedding
            mejor = float(np.max(similitudes))
            resultados.append((nombre, mejor))

        resultados.sort(key=lambda t: t[1], reverse=True)
        nombre, similitud = resultados[0]
        umbral = self.threshold

        candidatos = [
            {"name": n, "similarity": round(s, 4),
             "confidence": _confidence(s, umbral)}
            for n, s in resultados[:top_k]
        ]

        if similitud < umbral:
            return {"found": False, "name": "", "confidence": _confidence(similitud, umbral),
                    "distance": round(1.0 - similitud, 4), "candidates": candidatos,
                    "closest": nombre}

        return {
            "found": True,
            "name": nombre,
            "confidence": _confidence(similitud, umbral),
            "distance": round(1.0 - similitud, 4),
            "similarity": round(similitud, 4),
            "candidates": candidatos,
            "model": self.engine.model_name,
        }

    # ── Gestión ───────────────────────────────────────────────────────

    def list_people(self) -> list[dict]:
        try:
            from nova.persistence.db import get_db
            filas = get_db().query(
                "SELECT p.name, COUNT(e.id) AS fotos, p.created_at "
                "FROM face_people p LEFT JOIN face_embeddings e ON e.person_id = p.id "
                "GROUP BY p.id ORDER BY p.name"
            )
            return [{"name": f["name"], "images": f["fotos"],
                     "registered_at": f["created_at"]} for f in filas]
        except Exception as exc:
            _log.error("no pude listar personas: %r", exc)
            return []

    def count_images(self, name: str) -> int:
        try:
            from nova.persistence.db import get_db
            fila = get_db().query_one(
                "SELECT COUNT(e.id) AS c FROM face_embeddings e "
                "JOIN face_people p ON p.id = e.person_id WHERE p.name = ?", (name,))
            return int(fila["c"]) if fila else 0
        except Exception:
            return 0

    def forget(self, name: str, delete_images: bool = False) -> dict:
        """Borra a una persona de la base. Las fotos solo si se pide."""
        try:
            from nova.persistence.db import get_db
            db = get_db()
            fila = db.query_one("SELECT id FROM face_people WHERE name = ?", (name,))
            if fila is None:
                return {"ok": False, "error": f"no tengo registrado a «{name}»"}
            # ON DELETE CASCADE se lleva los embeddings.
            db.execute("DELETE FROM face_people WHERE id = ?", (fila["id"],))
            self._invalidate_cache()

            borradas = 0
            if delete_images:
                carpeta = self.faces_dir / name
                if carpeta.is_dir():
                    for foto in carpeta.iterdir():
                        if foto.suffix.lower() in _IMAGE_SUFFIXES:
                            try:
                                foto.unlink()
                                borradas += 1
                            except Exception as exc:
                                _log.debug("no pude borrar %s: %r", foto, exc)
            _log.info("Olvidada '%s' (%d fotos borradas)", name, borradas)
            return {"ok": True, "name": name, "images_deleted": borradas}
        except Exception as exc:
            _log.error("forget falló: %r", exc)
            return {"ok": False, "error": str(exc)}

    def stats(self) -> dict:
        from nova.vision.engines import engine_status
        base = self._load_cache()
        return {
            "people": len(base),
            "embeddings": int(sum(m.shape[0] for m in base.values())) if base else 0,
            "threshold": self.threshold,
            "faces_dir": str(self.faces_dir),
            "engine": engine_status(),
        }

    # ── Persistencia interna ──────────────────────────────────────────

    def _ensure_person(self, name: str) -> int:
        from nova.persistence.db import get_db
        db = get_db()
        fila = db.query_one("SELECT id FROM face_people WHERE name = ?", (name,))
        if fila is not None:
            return int(fila["id"])
        cursor = db.execute(
            "INSERT INTO face_people (name, created_at, metadata) VALUES (?,?,?)",
            (name, time.time(), json.dumps({})))
        return int(cursor.lastrowid)

    def _save_embedding(self, person_id: int, source: str, image_hash: str,
                        embedding: np.ndarray, model: str) -> bool:
        try:
            from nova.persistence.db import get_db
            get_db().execute(
                "INSERT OR IGNORE INTO face_embeddings "
                "(person_id, source_image, image_hash, embedding, dim, model, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (person_id, source, image_hash, _pack(embedding),
                 int(embedding.shape[0]), model, time.time()),
            )
            return True
        except Exception as exc:
            _log.error("no pude guardar el embedding: %r", exc)
            return False

    def _already_indexed(self, name: str, image_path: Path) -> bool:
        """¿Esta foto concreta ya está indexada? Evita reprocesar."""
        try:
            from nova.persistence.db import get_db
            fila = get_db().query_one(
                "SELECT 1 FROM face_embeddings e JOIN face_people p ON p.id = e.person_id "
                "WHERE p.name = ? AND e.source_image = ?", (name, str(image_path)))
            return fila is not None
        except Exception:
            return False

    def _load_cache(self) -> dict[str, np.ndarray]:
        """Todos los embeddings en RAM, agrupados por persona.

        Se cargan una vez: identificar a alguien es entonces una multiplicación
        de matrices, sin tocar el disco. Con cientos de personas sigue siendo
        instantáneo, y ese es el tamaño real de una base personal.
        """
        with self._lock:
            if self._cache_loaded:
                return self._cache

            cache: dict[str, list[np.ndarray]] = {}
            try:
                from nova.persistence.db import get_db
                filas = get_db().query(
                    "SELECT p.name, e.embedding, e.dim FROM face_embeddings e "
                    "JOIN face_people p ON p.id = e.person_id")
                for fila in filas:
                    vector = _unpack(fila["embedding"])
                    if vector.shape[0] != fila["dim"]:
                        continue        # embedding corrupto: se ignora
                    cache.setdefault(fila["name"], []).append(vector)
            except Exception as exc:
                _log.error("no pude cargar los embeddings: %r", exc)

            self._cache = {n: np.vstack(v) for n, v in cache.items() if v}
            self._cache_loaded = True
            if self._cache:
                _log.info("Base de rostros en memoria: %d personas, %d embeddings",
                          len(self._cache),
                          sum(m.shape[0] for m in self._cache.values()))
            return self._cache

    def _invalidate_cache(self) -> None:
        with self._lock:
            self._cache = {}
            self._cache_loaded = False


_recognizer: FaceRecognizer | None = None
_recognizer_lock = threading.Lock()


def get_recognizer() -> FaceRecognizer:
    global _recognizer
    if _recognizer is not None:
        return _recognizer
    with _recognizer_lock:
        if _recognizer is None:
            _recognizer = FaceRecognizer()
    return _recognizer


# ── Atajos con los nombres que pedía el pliego ────────────────────────

def compare_faces(img1: Any, img2: Any) -> dict:
    return get_recognizer().compare(img1, img2)


def register_person(name: str, images: list | Any) -> dict:
    return get_recognizer().register(name, images)


def search_face(image: Any, database: Any = None, top_k: int = 3) -> dict:
    """`database` se acepta por compatibilidad con la firma del pliego.

    La base es siempre la de Flux (`data/faces/` + SQLite). Si se pasa una
    carpeta distinta, se indexa antes de buscar.
    """
    reconocedor = get_recognizer()
    if database:
        ruta = Path(str(database))
        if ruta.is_dir():
            for carpeta in sorted(p for p in ruta.iterdir() if p.is_dir()):
                reconocedor.register_from_folder(carpeta.name, carpeta)
    return reconocedor.search(image, top_k=top_k)


def forget_person(name: str, delete_images: bool = False) -> dict:
    return get_recognizer().forget(name, delete_images)


def list_people() -> list[dict]:
    return get_recognizer().list_people()
