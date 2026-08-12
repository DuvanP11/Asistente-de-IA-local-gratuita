"""
Enrutador de razonamiento en texto: Ollama local primero, Gemini de respaldo.

Esta es la pieza que cumple "Ollama como backend principal" **sin tocar la
voz**. La conversación hablada sigue yendo por Gemini Live en `main.py`; lo
que pasa por aquí es el trabajo de texto: planificar, escribir código,
resumir, clasificar, decidir.

Política de enrutado (`NOVA_LLM_BACKEND` en .env):

    auto    → Ollama si está vivo y tiene el modelo; si no, Gemini. (defecto)
    ollama  → solo Ollama. Si no está, falla con un mensaje claro.
    gemini  → solo Gemini. Deja el proyecto exactamente como estaba antes.

`auto` es lo que hace que esto sea seguro: si desinstalas Ollama o el servicio
se cae, Nova sigue funcionando igual que hoy sin que tengas que tocar nada.
"""

from __future__ import annotations

import json
import threading
from typing import Iterator

from nova.logging_setup import get_logger

_log = get_logger("app")


class LLMRouter:
    """Elige el backend de texto y expone una interfaz única."""

    def __init__(self):
        self._lock = threading.Lock()
        self._gemini_model_cache: dict = {}
        self._last_backend = ""

    # ── Selección ─────────────────────────────────────────────────────

    def choose(self, prefer: str | None = None) -> str:
        """Devuelve 'ollama' o 'gemini' según política y disponibilidad real."""
        from nova.settings import get_settings
        s = get_settings()
        mode = (prefer or s.llm_backend or "auto").lower()

        if mode == "gemini":
            return "gemini"

        if mode == "ollama":
            return "ollama"

        # auto
        if s.enable_ollama:
            try:
                from nova.brain.ollama_client import get_ollama
                client = get_ollama()
                if client.is_available():
                    return "ollama"
            except Exception as exc:
                _log.debug("comprobación de Ollama falló: %r", exc)
        return "gemini"

    @property
    def last_backend(self) -> str:
        return self._last_backend

    def status(self) -> dict:
        """Diagnóstico para `nova doctor` y para el dashboard."""
        from nova.settings import get_settings
        s = get_settings()
        info = {
            "policy": s.llm_backend,
            "ollama_enabled": s.enable_ollama,
            "ollama_host": s.ollama_host,
            "ollama_model": s.ollama_model,
            "ollama_available": False,
            "ollama_has_model": False,
            "gemini_configured": bool(s.gemini_api_key),
            "effective": "",
        }
        try:
            from nova.brain.ollama_client import get_ollama
            client = get_ollama()
            info["ollama_available"] = client.is_available()
            if info["ollama_available"]:
                info["ollama_has_model"] = client.has_model()
        except Exception:
            pass
        info["effective"] = self.choose()
        return info

    # ── Gemini (respaldo, mismo camino que usa el proyecto hoy) ───────

    def _gemini(self, model_name: str = "gemini-2.5-flash"):
        with self._lock:
            cached = self._gemini_model_cache.get(model_name)
            if cached is not None:
                return cached
            from nova.settings import get_settings
            key = get_settings().gemini_api_key
            if not key:
                raise RuntimeError(
                    "No hay clave de Gemini configurada (config/api_keys.json)"
                )
            import google.generativeai as genai
            genai.configure(api_key=key)
            model = genai.GenerativeModel(model_name)
            self._gemini_model_cache[model_name] = model
            return model

    # ── Interfaz pública ──────────────────────────────────────────────

    def think(self, prompt: str, *, system: str | None = None,
              temperature: float = 0.7, prefer: str | None = None,
              context: list[dict] | None = None,
              model: str | None = None) -> str:
        """Una pregunta, una respuesta de texto. Elige backend solo.

        `model` fuerza un modelo concreto de Ollama para esta llamada. Se usa
        para mandar las tareas de código al modelo especializado sin cambiar
        el modelo general de Nova. Se ignora si responde Gemini.
        """
        backend = self.choose(prefer)

        if backend == "ollama":
            try:
                from nova.brain.ollama_client import get_ollama
                messages = list(context or [])
                messages.append({"role": "user", "content": prompt})
                out = get_ollama().chat(
                    messages, system=system, temperature=temperature,
                    model=model or None)
                self._last_backend = "ollama"
                return _strip_thinking(out)
            except Exception as exc:
                _log.warning("Ollama falló (%r); intento con Gemini", exc)
                from nova.settings import get_settings
                if get_settings().llm_backend == "ollama":
                    raise      # el usuario pidió solo local: no lo sorprendas

        model = self._gemini()
        full = f"{system}\n\n{prompt}" if system else prompt
        response = model.generate_content(full)
        self._last_backend = "gemini"
        return (getattr(response, "text", "") or "").strip()

    def think_stream(self, prompt: str, *, system: str | None = None,
                     temperature: float = 0.7, prefer: str | None = None,
                     context: list[dict] | None = None) -> Iterator[str]:
        """Igual que think() pero soltando el texto según se genera."""
        backend = self.choose(prefer)

        if backend == "ollama":
            try:
                from nova.brain.ollama_client import get_ollama
                messages = list(context or [])
                messages.append({"role": "user", "content": prompt})
                self._last_backend = "ollama"
                yield from _strip_thinking_stream(
                    get_ollama().chat_stream(
                        messages, system=system, temperature=temperature)
                )
                return
            except Exception as exc:
                _log.warning("Streaming de Ollama falló (%r); paso a Gemini", exc)
                from nova.settings import get_settings
                if get_settings().llm_backend == "ollama":
                    raise

        model = self._gemini()
        full = f"{system}\n\n{prompt}" if system else prompt
        self._last_backend = "gemini"
        for chunk in model.generate_content(full, stream=True):
            piece = getattr(chunk, "text", "")
            if piece:
                yield piece

    def think_json(self, prompt: str, *, schema_hint: str = "",
                   prefer: str | None = None, temperature: float = 0.2):
        """Respuesta estructurada. Útil para planificadores y clasificadores."""
        backend = self.choose(prefer)

        if backend == "ollama":
            try:
                from nova.brain.ollama_client import get_ollama
                result = get_ollama().json_mode(
                    prompt, schema_hint=schema_hint, temperature=temperature)
                self._last_backend = "ollama"
                return result
            except Exception as exc:
                _log.warning("JSON por Ollama falló (%r); paso a Gemini", exc)
                from nova.settings import get_settings
                if get_settings().llm_backend == "ollama":
                    raise

        model = self._gemini()
        instruction = (
            "Responde ÚNICAMENTE con JSON válido, sin ```json ni explicaciones."
            + (f" Esquema: {schema_hint}" if schema_hint else "")
        )
        response = model.generate_content(f"{instruction}\n\n{prompt}")
        raw = (getattr(response, "text", "") or "").strip()
        self._last_backend = "gemini"
        try:
            return json.loads(raw)
        except Exception:
            start, end = raw.find("{"), raw.rfind("}")
            if start >= 0 and end > start:
                return json.loads(raw[start:end + 1])
            raise ValueError(f"Respuesta no era JSON: {raw[:200]}")


def _strip_thinking(text: str) -> str:
    """Quita los bloques <think>…</think> de los modelos razonadores.

    qwen3 emite su cadena de pensamiento entre esas etiquetas. Es útil para
    depurar pero horrible si Nova lo lee en voz alta o lo escribe en un archivo.
    """
    if not text or "<think>" not in text:
        return (text or "").strip()
    import re
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # Bloque sin cerrar (respuesta cortada): nos quedamos con lo de después.
    if "<think>" in cleaned:
        cleaned = cleaned.split("</think>")[-1] if "</think>" in cleaned else \
            cleaned.split("<think>")[0]
    return cleaned.strip()


def _strip_thinking_stream(chunks: Iterator[str]) -> Iterator[str]:
    """Versión en streaming del filtro anterior.

    No se puede aplicar una regex a un flujo, así que se lleva un pequeño
    autómata: mientras estemos dentro de <think> no se emite nada.
    """
    buffer = ""
    inside = False
    for chunk in chunks:
        buffer += chunk
        while True:
            if not inside:
                index = buffer.find("<think>")
                if index == -1:
                    # Retenemos una cola por si "<think>" llega partido.
                    if len(buffer) > 8:
                        emit, buffer = buffer[:-8], buffer[-8:]
                        if emit:
                            yield emit
                    break
                if index > 0:
                    yield buffer[:index]
                buffer = buffer[index + 7:]
                inside = True
            else:
                index = buffer.find("</think>")
                if index == -1:
                    buffer = buffer[-8:] if len(buffer) > 8 else buffer
                    break
                buffer = buffer[index + 8:]
                inside = False
    if buffer and not inside:
        yield buffer


_router: LLMRouter | None = None
_router_lock = threading.Lock()


def get_router() -> LLMRouter:
    global _router
    if _router is not None:
        return _router
    with _router_lock:
        if _router is None:
            _router = LLMRouter()
    return _router


def think(prompt: str, **kwargs) -> str:
    """Atajo: `from nova.brain import think`."""
    return get_router().think(prompt, **kwargs)


def think_stream(prompt: str, **kwargs) -> Iterator[str]:
    return get_router().think_stream(prompt, **kwargs)
