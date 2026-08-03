"""
Cliente de Ollama: reutilizable, con reintentos, timeouts y streaming.

Por qué no se usa el paquete `ollama` de PyPI: la API HTTP de Ollama son
cuatro endpoints JSON y `requests` ya está en el proyecto. Una dependencia
menos que fijar, y control total sobre timeouts y reintentos — que es
justamente lo que se necesita cuando el modelo tarda 40 s en responder.

Detalles que evitan problemas reales:

* **Sesión HTTP reutilizada** (`requests.Session`): sin ella, cada llamada
  abre un socket nuevo. Con qwen3:14b respondiendo en streaming eso se nota.
* **Timeout doble**: conectar es rápido o no es; generar puede tardar mucho.
  Un timeout único obliga a elegir entre colgarse o cortar respuestas largas.
* **Reintento solo en fallos de red**, nunca tras un 4xx: reintentar un
  "modelo no encontrado" solo hace esperar tres veces al usuario.
* **Disponibilidad cacheada 30 s**: `is_available()` se llama en cada
  decisión de enrutado; sin caché serían cientos de peticiones por minuto.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Iterator

from nova.logging_setup import get_logger

_log = get_logger("app")


class OllamaError(RuntimeError):
    """Fallo hablando con Ollama."""


class OllamaClient:
    """Cliente HTTP para un servidor Ollama local."""

    def __init__(self, host: str | None = None, model: str | None = None,
                 timeout: int | None = None, connect_timeout: int | None = None,
                 retries: int | None = None):
        from nova.settings import get_settings
        s = get_settings()

        self.host = (host or s.ollama_host).rstrip("/")
        self.model = model or s.ollama_model
        self.timeout = timeout if timeout is not None else s.ollama_timeout
        self.connect_timeout = (connect_timeout if connect_timeout is not None
                                else s.ollama_connect_timeout)
        self.retries = retries if retries is not None else s.ollama_retries
        self.keep_alive = s.ollama_keep_alive
        self.num_ctx = s.ollama_num_ctx
        self.embed_model = s.ollama_embed_model

        self._session = None
        self._session_lock = threading.Lock()
        self._available: bool | None = None
        self._available_at = 0.0
        self._availability_ttl = 30.0

    # ── HTTP ──────────────────────────────────────────────────────────

    @property
    def session(self):
        """Sesión HTTP compartida, creada al primer uso."""
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is None:
                import requests
                from requests.adapters import HTTPAdapter
                sess = requests.Session()
                # pool grande: la UI, la cola de tareas y el dashboard pueden
                # pedir a la vez y no queremos que se serialicen por el pool.
                adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=0)
                sess.mount("http://", adapter)
                sess.mount("https://", adapter)
                self._session = sess
        return self._session

    def _post(self, path: str, payload: dict, stream: bool = False):
        import requests

        url = f"{self.host}{path}"
        last_error: Exception | None = None

        for attempt in range(self.retries + 1):
            try:
                response = self.session.post(
                    url, json=payload, stream=stream,
                    timeout=(self.connect_timeout, self.timeout),
                )
                if response.status_code >= 400:
                    detail = ""
                    try:
                        detail = response.text[:300]
                    except Exception:
                        pass
                    # 4xx = error nuestro (modelo inexistente, payload malo).
                    # Reintentarlo solo hace perder tiempo.
                    if response.status_code < 500:
                        raise OllamaError(
                            f"Ollama {response.status_code}: {detail}")
                    last_error = OllamaError(f"Ollama {response.status_code}: {detail}")
                else:
                    return response
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = exc
                self._available = False
            except OllamaError:
                raise
            except Exception as exc:
                last_error = exc

            if attempt < self.retries:
                backoff = 0.5 * (2 ** attempt)     # 0.5s, 1s, 2s…
                _log.warning("Ollama reintento %d/%d tras %r",
                             attempt + 1, self.retries, last_error)
                time.sleep(backoff)

        raise OllamaError(
            f"Ollama no responde en {self.host} tras {self.retries + 1} intentos: "
            f"{last_error!r}"
        )

    # ── Disponibilidad ────────────────────────────────────────────────

    def is_available(self, force: bool = False) -> bool:
        """¿Hay un Ollama vivo? Cacheado 30 s para no martillear."""
        now = time.time()
        if (not force and self._available is not None
                and now - self._available_at < self._availability_ttl):
            return self._available

        try:
            import requests
            response = self.session.get(
                f"{self.host}/api/version",
                timeout=(self.connect_timeout, self.connect_timeout),
            )
            self._available = response.status_code == 200
        except Exception:
            self._available = False

        self._available_at = now
        return self._available

    def list_models(self) -> list[str]:
        try:
            response = self.session.get(
                f"{self.host}/api/tags",
                timeout=(self.connect_timeout, 10),
            )
            data = response.json()
            return [m.get("name", "") for m in data.get("models", [])]
        except Exception as exc:
            _log.debug("list_models falló: %r", exc)
            return []

    def has_model(self, name: str | None = None) -> bool:
        target = name or self.model
        models = self.list_models()
        # Ollama devuelve "qwen3:14b"; el usuario puede escribir "qwen3".
        return any(m == target or m.split(":")[0] == target.split(":")[0]
                   for m in models)

    # ── Generación ────────────────────────────────────────────────────

    def _options(self, temperature: float, extra: dict | None = None) -> dict:
        options = {"temperature": temperature, "num_ctx": self.num_ctx}
        if extra:
            options.update(extra)
        return options

    def chat(self, messages: list[dict], *, model: str | None = None,
             temperature: float = 0.7, system: str | None = None,
             fmt: str | None = None, options: dict | None = None) -> str:
        """Chat completo (bloqueante). Devuelve solo el texto."""
        msgs = list(messages)
        if system:
            msgs = [{"role": "system", "content": system}] + msgs

        payload = {
            "model": model or self.model,
            "messages": msgs,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": self._options(temperature, options),
        }
        if fmt:
            payload["format"] = fmt

        response = self._post("/api/chat", payload)
        data = response.json()
        return (data.get("message") or {}).get("content", "")

    def chat_stream(self, messages: list[dict], *, model: str | None = None,
                    temperature: float = 0.7, system: str | None = None,
                    options: dict | None = None) -> Iterator[str]:
        """Chat en streaming: va soltando trozos según llegan.

        Importante para la UI: con un modelo de 14B la primera palabra puede
        tardar 2 s y la respuesta completa 30 s. Sin streaming, la ventana se
        queda muda todo ese rato y parece colgada.
        """
        msgs = list(messages)
        if system:
            msgs = [{"role": "system", "content": system}] + msgs

        payload = {
            "model": model or self.model,
            "messages": msgs,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": self._options(temperature, options),
        }

        response = self._post("/api/chat", payload, stream=True)
        try:
            for raw in response.iter_lines(decode_unicode=False):
                if not raw:
                    continue
                try:
                    chunk = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:
                    continue
                piece = (chunk.get("message") or {}).get("content", "")
                if piece:
                    yield piece
                if chunk.get("done"):
                    break
        finally:
            # Sin esto la conexión queda ocupada en el pool y la siguiente
            # llamada se bloquea esperando un socket libre.
            try:
                response.close()
            except Exception:
                pass

    def generate(self, prompt: str, *, model: str | None = None,
                 temperature: float = 0.7, system: str | None = None) -> str:
        """Completado simple sin historial de chat."""
        payload = {
            "model": model or self.model,
            "prompt": prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": self._options(temperature),
        }
        if system:
            payload["system"] = system
        response = self._post("/api/generate", payload)
        return response.json().get("response", "")

    def json_mode(self, prompt: str, *, schema_hint: str = "",
                  model: str | None = None, temperature: float = 0.2) -> Any:
        """Pide JSON y lo devuelve parseado.

        Ollama con `format=json` casi siempre devuelve JSON limpio, pero
        "casi" no basta: el rescate por llaves cubre el caso en que el modelo
        añade una frase antes del objeto.
        """
        system = ("Respondes ÚNICAMENTE con JSON válido, sin explicaciones ni "
                  "bloques de código." + (f" Esquema esperado: {schema_hint}"
                                          if schema_hint else ""))
        raw = self.chat(
            [{"role": "user", "content": prompt}],
            model=model, temperature=temperature, system=system, fmt="json",
        )
        try:
            return json.loads(raw)
        except Exception:
            start, end = raw.find("{"), raw.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(raw[start:end + 1])
                except Exception:
                    pass
            raise OllamaError(f"El modelo no devolvió JSON válido: {raw[:200]}")

    # ── Embeddings ────────────────────────────────────────────────────

    def embed(self, text: str | list[str],
              model: str | None = None) -> list[list[float]]:
        """Vectores para la memoria semántica."""
        inputs = [text] if isinstance(text, str) else list(text)
        payload = {
            "model": model or self.embed_model,
            "input": inputs,
            "keep_alive": self.keep_alive,
        }
        response = self._post("/api/embed", payload)
        data = response.json()
        vectors = data.get("embeddings") or []
        if not vectors and "embedding" in data:      # API antigua
            vectors = [data["embedding"]]
        return vectors

    def warmup(self, model: str | None = None) -> bool:
        """Carga el modelo en RAM sin generar nada.

        La primera petición a un modelo de 9 GB tarda ~10 s solo en cargarlo.
        Hacerlo al arrancar significa que la primera pregunta real ya es rápida.
        """
        try:
            self._post("/api/generate", {
                "model": model or self.model,
                "prompt": "",
                "stream": False,
                "keep_alive": self.keep_alive,
            })
            _log.info("Modelo %s precargado", model or self.model)
            return True
        except Exception as exc:
            _log.warning("Precarga de %s falló: %r", model or self.model, exc)
            return False

    def close(self) -> None:
        session = self._session
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
            self._session = None


_client: OllamaClient | None = None
_client_lock = threading.Lock()


def get_ollama() -> OllamaClient:
    """Cliente único del proceso. Reutilizarlo evita recrear el pool HTTP."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            _client = OllamaClient()
    return _client
