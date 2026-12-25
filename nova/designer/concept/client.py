"""
Cliente de la API de Stable Diffusion WebUI.

Habla el contrato de AUTOMATIC1111 (`/sdapi/v1/txt2img`, `/img2img`,
`/options`, `/progress`), que implementan también Forge, reForge, SD.Next y el
servidor propio de Flux (`nova/designer/backends/sd_server.py`). El cliente no
sabe cuál hay al otro lado ni le importa: si responde ese contrato, sirve.

Nada aquí importa torch ni diffusers. Es HTTP y PNG, y ese es justamente el
motivo de que la generación viva en otro proceso.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("concept")


class ConceptError(Exception):
    """La generación no salió. El mensaje es apto para decirlo en voz alta."""


class ConceptClient:
    """Cliente HTTP fino contra una API compatible con SD WebUI."""

    def __init__(self, base_url: str, timeout: int = 600):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    # ── Bajo nivel ────────────────────────────────────────────────────

    def _post(self, path: str, payload: dict, timeout: int | None = None) -> dict:
        import requests
        url = f"{self.base_url}{path}"
        try:
            response = requests.post(url, json=payload,
                                     timeout=timeout or self.timeout)
        except requests.exceptions.Timeout:
            raise ConceptError(
                f"el generador de imágenes tardó más de "
                f"{timeout or self.timeout}s en responder")
        except requests.exceptions.ConnectionError:
            raise ConceptError(
                f"no hay ningún generador de imágenes escuchando en {self.base_url}")
        if response.status_code != 200:
            raise ConceptError(
                f"el generador respondió {response.status_code}: "
                f"{response.text[:300]}")
        try:
            return response.json()
        except json.JSONDecodeError:
            raise ConceptError("el generador devolvió algo que no es JSON")

    def ping(self, timeout: float = 3.0) -> dict | None:
        """¿Hay alguien ahí? Devuelve info del backend o None.

        Se prueban dos rutas: la propia de Flux y `/sdapi/v1/options`, que es
        la que existe en A1111. Así el mismo cliente detecta ambos sin
        configurar nada.
        """
        import requests
        for path, etiqueta in (("/internal/ping", "nova"),
                               ("/sdapi/v1/options", "a1111")):
            try:
                response = requests.get(f"{self.base_url}{path}", timeout=timeout)
                if response.status_code == 200:
                    datos = response.json()
                    return {
                        "backend": datos.get("server", etiqueta),
                        "model": (datos.get("model")
                                  or datos.get("sd_model_checkpoint", "?")),
                        "device": datos.get("device", "?"),
                        "url": self.base_url,
                    }
            except Exception:
                continue
        return None

    def progress(self) -> dict:
        import requests
        try:
            response = requests.get(f"{self.base_url}/sdapi/v1/progress", timeout=3)
            return response.json() if response.status_code == 200 else {}
        except Exception:
            return {}

    # ── Generación ────────────────────────────────────────────────────

    def txt2img(self, prompt: str, *, negative: str = "", count: int = 1,
                steps: int = 25, width: int = 512, height: int = 512,
                cfg_scale: float = 7.5, seed: int = -1,
                progress: Any = None) -> list[bytes]:
        """Genera imágenes. Devuelve los PNG en crudo, sin escribir en disco.

        Escribir es cosa de quien llama: así el mismo método sirve para un
        concepto que se guarda y para una vista previa que solo se enseña.
        """
        payload = {
            "prompt": prompt,
            "negative_prompt": negative,
            "steps": steps,
            "width": width,
            "height": height,
            "cfg_scale": cfg_scale,
            "batch_size": max(1, int(count)),
            "n_iter": 1,
            "seed": seed,
        }
        _log.info("txt2img: %d imagen(es), %d pasos — %s",
                  count, steps, prompt[:120])

        vigilante = _ProgressWatcher(self, progress, steps) if progress else None
        inicio = time.time()
        try:
            if vigilante:
                vigilante.start()
            datos = self._post("/sdapi/v1/txt2img", payload)
        finally:
            if vigilante:
                vigilante.stop()

        if datos.get("error"):
            raise ConceptError(datos["error"])
        imagenes = datos.get("images") or []
        if not imagenes:
            raise ConceptError("el generador no devolvió ninguna imagen")

        _log.info("txt2img: %d imagen(es) en %.1fs", len(imagenes),
                  time.time() - inicio)
        return [base64.b64decode(i.split(",", 1)[-1]) for i in imagenes]

    def img2img(self, image: str | Path | bytes, prompt: str, *,
                negative: str = "", strength: float = 0.6, count: int = 1,
                steps: int = 25, cfg_scale: float = 7.5, seed: int = -1,
                progress: Any = None) -> list[bytes]:
        """Reinterpreta una imagen: bocetos a limpio, variantes de un concepto.

        `strength` es cuánto se aleja del original: 0.3 retoca, 0.75 rehace.
        """
        if isinstance(image, (str, Path)):
            raw = Path(image).read_bytes()
        else:
            raw = image
        payload = {
            "init_images": [base64.b64encode(raw).decode("ascii")],
            "prompt": prompt,
            "negative_prompt": negative,
            "denoising_strength": max(0.0, min(1.0, float(strength))),
            "steps": steps,
            "cfg_scale": cfg_scale,
            "batch_size": max(1, int(count)),
            "seed": seed,
        }
        _log.info("img2img: fuerza %.2f — %s", strength, prompt[:120])

        vigilante = _ProgressWatcher(self, progress, steps) if progress else None
        try:
            if vigilante:
                vigilante.start()
            datos = self._post("/sdapi/v1/img2img", payload)
        finally:
            if vigilante:
                vigilante.stop()

        if datos.get("error"):
            raise ConceptError(datos["error"])
        imagenes = datos.get("images") or []
        if not imagenes:
            raise ConceptError("el generador no devolvió ninguna imagen")
        return [base64.b64decode(i.split(",", 1)[-1]) for i in imagenes]


class _ProgressWatcher:
    """Traduce `/sdapi/v1/progress` al callback de la cola de tareas.

    Va en un hilo porque la petición de generación es bloqueante: sin esto, el
    usuario no vería avanzar nada hasta que la imagen ya estuviera hecha, que
    es exactamente la sensación de cuelgue que la cola pretende evitar.
    """

    def __init__(self, client: ConceptClient, callback: Any, steps: int):
        import threading
        self._client = client
        self._callback = callback
        self._steps = max(1, steps)
        self._stop = threading.Event()
        self._thread: Any = None

    def start(self) -> None:
        import threading

        def _loop():
            while not self._stop.wait(1.5):
                try:
                    datos = self._client.progress()
                    fraccion = float(datos.get("progress") or 0.0)
                    paso = datos.get("state", {}).get("sampling_step", 0)
                    self._callback(min(0.95, fraccion),
                                   f"generando ({paso}/{self._steps})")
                except Exception:
                    continue

        self._thread = threading.Thread(target=_loop, name="concept-progress",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
