"""
Webcam en tiempo real: captura en su propio hilo, reconexión y eventos.

Estructura: **dos hilos**, no uno.

    captura   → lee fotogramas lo más rápido que da la cámara y se queda solo
                con el último. No analiza nada.
    análisis  → coge el último fotograma N veces por segundo y lo pasa por el
                reconocedor.

Separarlos importa. El reconocimiento tarda ~150 ms; si se hiciera en el hilo
de captura, el búfer del driver se llenaría de fotogramas viejos y Nova
acabaría reconociendo a quien estaba delante hace diez segundos. Con dos
hilos, la captura siempre va al día y el análisis simplemente se salta los
fotogramas que no le da tiempo a mirar.

`camera_fps` es la frecuencia de **análisis**, no de captura. Con 2 por
segundo sobra para saber quién está delante y el consumo de CPU es bajo.

**Privacidad:** no se graba vídeo. En RAM vive un único fotograma, el último.
Las capturas a disco solo se guardan con `SAVE_SNAPSHOTS=true`, y solo del
evento concreto.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from nova.logging_setup import get_logger

_log = get_logger("vision")

# Eventos que emite la cámara.
EVENT_PERSON_RECOGNIZED = "person_recognized"
EVENT_PERSON_UNKNOWN = "person_unknown"
EVENT_PERSON_LEFT = "person_left"
EVENT_CAMERA_DISCONNECTED = "camera_disconnected"
EVENT_CAMERA_RECOVERED = "camera_recovered"
EVENT_CAMERA_FAILED = "camera_failed"


@dataclass
class VisionEvent:
    """Algo que pasó delante de la cámara."""
    kind: str
    person: str = ""
    confidence: float = 0.0
    snapshot: str = ""
    detail: str = ""
    timestamp: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind, "person": self.person,
            "confidence": self.confidence, "snapshot": self.snapshot,
            "detail": self.detail, "timestamp": self.timestamp,
        }

    def describe(self) -> str:
        if self.kind == EVENT_PERSON_RECOGNIZED:
            return f"Reconocí a {self.person} ({self.confidence:.0f}% de confianza)"
        if self.kind == EVENT_PERSON_UNKNOWN:
            return "Hay alguien delante que no reconozco"
        if self.kind == EVENT_PERSON_LEFT:
            return f"{self.person or 'La persona'} ya no está delante de la cámara"
        if self.kind == EVENT_CAMERA_DISCONNECTED:
            return "Perdí la cámara"
        if self.kind == EVENT_CAMERA_RECOVERED:
            return "Recuperé la cámara"
        if self.kind == EVENT_CAMERA_FAILED:
            return f"No pude usar la cámara: {self.detail}"
        return self.kind


class CameraStream:
    """Cámara con reconocimiento continuo, sin bloquear a nadie."""

    def __init__(self, index: int | None = None):
        from nova.settings import get_settings
        self._settings = get_settings()

        self._index = index if index is not None else self._settings.camera_index
        self._capture = None

        self._frame: np.ndarray | None = None
        self._frame_at = 0.0
        self._frame_lock = threading.Lock()

        self._capture_thread: threading.Thread | None = None
        self._analyze_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._engine_ready = threading.Event()
        self._engine_error = ""

        self._current_person = ""
        self._current_confidence = 0.0
        self._current_since = 0.0
        self._last_seen_face = 0.0
        self._state_lock = threading.RLock()

        self._listeners: list[Callable[[VisionEvent], None]] = []
        self._listeners_lock = threading.Lock()
        self._events: deque[VisionEvent] = deque(maxlen=200)

        self._last_unknown_event = 0.0
        self._consecutive_failures = 0
        self._reconnects = 0
        self._frames_analyzed = 0
        self._last_error = ""
        # Momento del último uso "con intención": arrancarla, preguntar quién
        # está, registrar a alguien. Sirve para apagarla sola si nadie la usa.
        self._last_use = 0.0
        self._keep_alive = False
        # El doble del ritmo de análisis, con un suelo de 10/s por si alguien
        # configura un análisis muy rápido.
        self._capture_interval = max(
            1.0 / 10.0, 1.0 / max(0.2, self._settings.camera_fps * 2))

    # ── Estado ────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return bool(self._capture_thread and self._capture_thread.is_alive())

    @property
    def connected(self) -> bool:
        return self._capture is not None and self._consecutive_failures == 0

    # ── Arranque y parada ─────────────────────────────────────────────

    def touch(self) -> None:
        """Marca que alguien acaba de usar la cámara.

        Reinicia la cuenta atrás del apagado automático. Lo llaman las
        consultas y los registros, no el bucle de análisis: si lo llamara el
        propio bucle, la cámara se mantendría viva a sí misma para siempre.
        """
        self._last_use = time.time()

    def start(self, keep_alive: bool = False) -> dict:
        """Abre la cámara y lanza los dos hilos. Idempotente.

        `keep_alive=True` desactiva el apagado automático: es para la
        vigilancia continua, que sí quiere la cámara encendida indefinidamente.
        """
        if not self._settings.enable_vision:
            return {"ok": False, "error": "la visión está desactivada (.env)"}

        self.touch()
        self._keep_alive = keep_alive or self._keep_alive

        if self.running:
            return {"ok": True, "already_running": True,
                    "person": self._current_person}

        self._stop.clear()

        if not self._open_camera():
            return {"ok": False, "error": self._last_error or "no pude abrir la cámara"}

        # El motor tarda varios segundos en cargar la primera vez. Si esa
        # carga ocurriera dentro del bucle de análisis, los primeros segundos
        # de cámara no analizarían nada y `current_person()` diría "no hay
        # nadie" cuando en realidad aún no había mirado. Se precarga aquí, en
        # paralelo, y el bucle espera a que esté listo.
        self._engine_ready.clear()
        threading.Thread(target=self._preload_engine,
                         name="nova-camera-engine", daemon=True).start()

        self._capture_thread = threading.Thread(
            target=self._capture_loop, name="nova-camera-capture", daemon=True)
        self._capture_thread.start()

        self._analyze_thread = threading.Thread(
            target=self._analyze_loop, name="nova-camera-analyze", daemon=True)
        self._analyze_thread.start()

        # Vigilante del apagado por inactividad, en su propio hilo: si viviera
        # dentro del bucle de análisis, no contaría el tiempo mientras el
        # modelo carga (unos segundos), ni si ese bucle muriera por lo que
        # fuese — y la cámara se quedaría encendida sin nadie vigilándola.
        if not keep_alive and self._settings.camera_idle_timeout > 0:
            threading.Thread(target=self._idle_watchdog,
                             name="nova-camera-idle", daemon=True).start()

        _log.info("Cámara %d en marcha (análisis a %.1f/s)",
                  self._index, self._settings.camera_fps)
        return {"ok": True, "camera": self._index,
                "fps": self._settings.camera_fps}

    def stop(self) -> dict:
        """Para los hilos y suelta la cámara.

        Soltarla importa de verdad: en macOS, una cámara que no se libera deja
        el indicador verde encendido y ninguna otra aplicación puede usarla
        hasta que muere el proceso.
        """
        self._stop.set()

        for hilo in (self._analyze_thread, self._capture_thread):
            if hilo is not None and hilo.is_alive():
                hilo.join(timeout=3.0)
        self._analyze_thread = None
        self._capture_thread = None

        self._release_camera()

        with self._state_lock:
            self._current_person = ""
            self._current_confidence = 0.0

        _log.info("Cámara detenida")
        return {"ok": True}

    def _open_camera(self) -> bool:
        import cv2
        try:
            self._release_camera()
            # En macOS hay que pedir AVFoundation explícitamente; con el
            # backend por defecto, VideoCapture a veces "abre" un dispositivo
            # que luego no entrega ni un fotograma.
            import platform
            if platform.system() == "Darwin":
                captura = cv2.VideoCapture(self._index, cv2.CAP_AVFOUNDATION)
            else:
                captura = cv2.VideoCapture(self._index)

            if not captura.isOpened():
                self._last_error = (
                    f"la cámara {self._index} no se abre. En macOS, revisa "
                    f"Ajustes → Privacidad y seguridad → Cámara y autoriza la "
                    f"aplicación desde la que lanzas Nova (Terminal, iTerm…)."
                )
                _log.warning(self._last_error)
                return False

            captura.set(cv2.CAP_PROP_FRAME_WIDTH, self._settings.camera_width)
            captura.set(cv2.CAP_PROP_FRAME_HEIGHT, self._settings.camera_height)
            # Búfer de 1: si el driver acumula fotogramas, se leen viejos.
            captura.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            ok, _ = captura.read()      # comprobar que entrega de verdad
            if not ok:
                captura.release()
                self._last_error = (
                    f"la cámara {self._index} abre pero no entrega imagen "
                    f"(¿la está usando otra aplicación?)")
                _log.warning(self._last_error)
                return False

            self._capture = captura
            self._consecutive_failures = 0
            self._last_error = ""
            return True
        except Exception as exc:
            self._last_error = str(exc)
            _log.error("apertura de cámara falló: %r", exc)
            return False

    def _release_camera(self) -> None:
        captura, self._capture = self._capture, None
        if captura is not None:
            try:
                captura.release()
            except Exception as exc:
                _log.debug("release de cámara: %r", exc)

    # ── Hilo de captura ───────────────────────────────────────────────

    def _capture_loop(self) -> None:
        """Lee sin parar y guarda solo el último fotograma."""
        while not self._stop.is_set():
            captura = self._capture
            if captura is None:
                if not self._try_reconnect():
                    return
                continue

            try:
                ok, frame = captura.read()
            except Exception as exc:
                _log.debug("read de cámara falló: %r", exc)
                ok, frame = False, None

            if not ok or frame is None:
                self._consecutive_failures += 1
                if self._consecutive_failures == 3:
                    # Tres seguidos: no es un fotograma perdido, es que la
                    # cámara se ha ido (cable, tapa, otra app se la llevó).
                    self._emit(VisionEvent(EVENT_CAMERA_DISCONNECTED))
                if self._consecutive_failures >= 3:
                    self._release_camera()
                    if not self._try_reconnect():
                        return
                else:
                    self._stop.wait(0.1)
                continue

            if self._consecutive_failures:
                self._consecutive_failures = 0

            with self._frame_lock:
                self._frame = frame
                self._frame_at = time.time()

            # Ritmo de captura: solo hace falta que haya un fotograma reciente
            # cuando el análisis lo pida. Leer 60 veces por segundo obliga a
            # decodificar 60 imágenes de 720p cada segundo — CPU tirada a la
            # basura que además compite con el audio de la conversación.
            # Con el doble del ritmo de análisis, el fotograma nunca tiene más
            # de media pasada de antigüedad.
            self._stop.wait(self._capture_interval)

    def _try_reconnect(self) -> bool:
        """Reintenta abrir la cámara con espera entre intentos."""
        for intento in range(1, self._settings.camera_max_retries + 1):
            if self._stop.is_set():
                return False
            _log.info("Reconectando la cámara (intento %d/%d)…",
                      intento, self._settings.camera_max_retries)
            if self._stop.wait(self._settings.camera_reconnect_delay):
                return False
            if self._open_camera():
                self._reconnects += 1
                self._emit(VisionEvent(EVENT_CAMERA_RECOVERED))
                _log.info("Cámara recuperada")
                return True

        self._emit(VisionEvent(
            EVENT_CAMERA_FAILED,
            detail=f"sin éxito tras {self._settings.camera_max_retries} intentos"))
        _log.error("No pude recuperar la cámara; el hilo se detiene")
        return False

    # ── Hilo de análisis ──────────────────────────────────────────────

    def _idle_watchdog(self) -> None:
        """Apaga la cámara cuando nadie la usa.

        Reconocer cuesta CPU varias veces por segundo, y esa CPU es la misma
        que necesita el audio en tiempo real de la conversación. Dejar la
        cámara encendida tras un simple "¿quién está delante?" hacía que la
        sesión de voz se cortara y Nova se reconectara una y otra vez.
        """
        limite = self._settings.camera_idle_timeout
        while not self._stop.wait(2.0):
            if self._keep_alive:
                return
            inactiva = time.time() - self._last_use
            if inactiva > limite:
                _log.info("Cámara apagada tras %.0fs sin usarse", inactiva)
                # stop() hace join de los hilos; llamarlo desde aquí es seguro
                # porque este hilo no es ninguno de los que espera.
                threading.Thread(target=self.stop, name="nova-camera-off",
                                 daemon=True).start()
                return

    def _preload_engine(self) -> None:
        """Carga el modelo antes de que haga falta."""
        try:
            from nova.vision.faces import get_recognizer
            motor = get_recognizer().engine
            # Cargar el índice de rostros aquí también: leerlo dentro del
            # primer análisis añadiría otra pausa al primer reconocimiento.
            get_recognizer()._load_cache()
            self._engine_error = ""
            _log.info("Motor de visión listo para la cámara (%s)", motor.model_name)
        except Exception as exc:
            self._engine_error = str(exc)
            _log.error("no pude precargar el motor de visión: %r", exc)
        finally:
            self._engine_ready.set()

    def _analyze_loop(self) -> None:
        intervalo = 1.0 / max(0.2, self._settings.camera_fps)

        # Esperar al modelo sin bloquear la captura, que sigue en su hilo.
        if not self._engine_ready.wait(timeout=120):
            _log.error("el motor de visión no cargó en 120 s; no habrá análisis")
            return
        if self._engine_error:
            self._emit(VisionEvent(EVENT_CAMERA_FAILED,
                                   detail=f"sin motor: {self._engine_error}"))
            return

        while not self._stop.wait(intervalo):
            with self._frame_lock:
                frame = None if self._frame is None else self._frame.copy()
                edad = time.time() - self._frame_at

            if frame is None or edad > 5.0:
                continue        # sin imagen fresca no hay nada que mirar

            try:
                self._analyze_frame(frame)
                self._frames_analyzed += 1
            except Exception as exc:
                # Un fallo analizando un fotograma no puede matar el hilo:
                # sería perder el reconocimiento entero por una imagen rara.
                _log.error("análisis de fotograma falló: %r", exc)

    def _analyze_frame(self, frame: np.ndarray) -> None:
        from nova.vision.faces import get_recognizer

        reconocedor = get_recognizer()
        try:
            motor = reconocedor.engine
        except Exception as exc:
            _log.warning("sin motor de reconocimiento: %r", exc)
            self._stop.set()
            return

        cara = motor.largest_face(frame)
        ahora = time.time()

        if cara is None:
            with self._state_lock:
                habia_alguien = bool(self._current_person)
                fuera_hace = ahora - self._last_seen_face
            # 3 segundos sin cara antes de dar a alguien por ido: parpadear o
            # girar la cabeza no debe disparar un "se ha marchado".
            if habia_alguien and fuera_hace > 3.0:
                with self._state_lock:
                    quien = self._current_person
                    self._current_person = ""
                    self._current_confidence = 0.0
                self._emit(VisionEvent(EVENT_PERSON_LEFT, person=quien))
            return

        self._last_seen_face = ahora
        resultado = reconocedor.identify_embedding(cara.embedding)

        if resultado.get("found"):
            nombre = resultado["name"]
            confianza = resultado["confidence"]
            with self._state_lock:
                cambio = nombre != self._current_person
                self._current_person = nombre
                self._current_confidence = confianza
                if cambio:
                    self._current_since = ahora
            if cambio:
                captura = self._save_snapshot(frame, nombre)
                self._emit(VisionEvent(EVENT_PERSON_RECOGNIZED, person=nombre,
                                       confidence=confianza, snapshot=captura))
        else:
            with self._state_lock:
                era_conocido = bool(self._current_person)
                self._current_person = ""
                self._current_confidence = 0.0
            # Con enfriamiento: sin él, una persona desconocida sentada
            # delante genera un evento cada medio segundo para siempre.
            if (era_conocido
                    or ahora - self._last_unknown_event
                    > self._settings.unknown_person_cooldown):
                self._last_unknown_event = ahora
                captura = self._save_snapshot(frame, "desconocido")
                self._emit(VisionEvent(
                    EVENT_PERSON_UNKNOWN, snapshot=captura,
                    detail=f"el más parecido era {resultado.get('closest','?')}"))

    def _save_snapshot(self, frame: np.ndarray, etiqueta: str) -> str:
        """Guarda una captura solo si SAVE_SNAPSHOTS está activo."""
        if not self._settings.save_snapshots:
            return ""
        try:
            import cv2
            carpeta = self._settings.snapshots_dir
            carpeta.mkdir(parents=True, exist_ok=True)
            seguro = "".join(c for c in etiqueta if c.isalnum() or c in "-_") or "x"
            destino = carpeta / f"{int(time.time())}_{seguro}.jpg"
            cv2.imwrite(str(destino), frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            try:
                from nova.persistence.session import get_session_manager
                get_session_manager().track_temp_file(
                    str(destino), purpose="snapshot", ttl_seconds=7 * 86400)
            except Exception:
                pass
            return str(destino)
        except Exception as exc:
            _log.warning("no pude guardar la captura: %r", exc)
            return ""

    # ── Eventos ───────────────────────────────────────────────────────

    def on_event(self, callback: Callable[[VisionEvent], None]) -> None:
        """Registra un observador. Se llama fuera de los locks."""
        with self._listeners_lock:
            self._listeners.append(callback)

    def _emit(self, evento: VisionEvent) -> None:
        self._events.append(evento)
        _log.info("evento: %s", evento.describe())

        try:
            from nova.persistence.db import get_db
            from nova.persistence.session import get_session_manager
            get_db().execute(
                "INSERT INTO face_events (kind, person, confidence, snapshot, "
                "session_id, created_at) VALUES (?,?,?,?,?,?)",
                (evento.kind, evento.person, evento.confidence, evento.snapshot,
                 get_session_manager().current_id or "", evento.timestamp),
            )
        except Exception as exc:
            _log.debug("no pude registrar el evento: %r", exc)

        with self._listeners_lock:
            observadores = list(self._listeners)
        for callback in observadores:
            try:
                callback(evento)
            except Exception as exc:
                # Un observador que falla (por ejemplo, la UI cerrándose) no
                # puede impedir que el resto se entere.
                _log.debug("observador de eventos falló: %r", exc)

    def recent_events(self, limit: int = 20) -> list[dict]:
        return [e.as_dict() for e in list(self._events)[-limit:]]

    # ── Consulta ──────────────────────────────────────────────────────

    def current_person(self) -> dict:
        """Quién está delante ahora mismo."""
        self.touch()        # consultar cuenta como uso: retrasa el apagado
        with self._state_lock:
            nombre = self._current_person
            confianza = self._current_confidence
            desde = self._current_since
        return {
            "person": nombre or None,
            "recognized": bool(nombre),
            "confidence": confianza,
            "since": desde,
            "seconds_present": round(time.time() - desde, 1) if desde else 0.0,
            "camera_running": self.running,
            "camera_connected": self.connected,
        }

    def capture_frame(self) -> np.ndarray | None:
        """Copia del último fotograma. Para registrar a alguien en vivo."""
        self.touch()
        with self._frame_lock:
            return None if self._frame is None else self._frame.copy()

    def snapshot_to_file(self, path: str | Path | None = None) -> str:
        frame = self.capture_frame()
        if frame is None:
            return ""
        import cv2
        destino = Path(path) if path else (
            self._settings.workspace_dir / f"camara_{int(time.time())}.jpg")
        destino.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(destino), frame)
        return str(destino)

    def stats(self) -> dict:
        return {
            "running": self.running,
            "connected": self.connected,
            "camera_index": self._index,
            "fps_target": self._settings.camera_fps,
            "frames_analyzed": self._frames_analyzed,
            "reconnects": self._reconnects,
            "failures": self._consecutive_failures,
            "current_person": self._current_person or None,
            "events": len(self._events),
            "snapshots_enabled": self._settings.save_snapshots,
            "last_error": self._last_error,
        }


_camera: CameraStream | None = None
_camera_lock = threading.Lock()


def get_camera() -> CameraStream:
    global _camera
    if _camera is not None:
        return _camera
    with _camera_lock:
        if _camera is None:
            _camera = CameraStream()
    return _camera


# ── Atajos con los nombres del pliego ─────────────────────────────────

def start_camera() -> dict:
    return get_camera().start()


def stop_camera() -> dict:
    return get_camera().stop()


def identify_current_person() -> dict:
    """Quién está delante. Si la cámara está parada, mira un solo fotograma.

    Así la función responde algo útil aunque nadie haya arrancado la cámara,
    en vez de un "no hay cámara" que obliga a saber el orden de las llamadas.
    """
    camara = get_camera()
    if camara.running:
        return camara.current_person()

    from nova.settings import get_settings
    if not get_settings().enable_vision:
        return {"person": None, "recognized": False,
                "error": "la visión está desactivada (.env)"}

    resultado = camara.start()
    if not resultado.get("ok"):
        return {"person": None, "recognized": False,
                "error": resultado.get("error", "no pude abrir la cámara")}

    # Dar tiempo a un par de ciclos de análisis antes de contestar.
    from nova.settings import get_settings as _gs
    espera = min(4.0, 2.5 / max(0.2, _gs().camera_fps) + 1.0)
    time.sleep(espera)
    return camara.current_person()
