"""
Self-healing: que Nova sepa cómo está y por qué está así.

Tres capas, cada una inútil sin la anterior:

* **Health Monitor** (`health.py` + `probes.py`) — mide. Diecisiete sondas de
  solo lectura que responden a una pregunta que no es "¿el proceso vive?"
  sino "¿puede Nova hacer su trabajo?". Un `main.py` colgado en estado
  uninterruptible aparece vivo en `pgrep` y no responde a nada.
* **Diagnóstico** (`diagnosis.py`) — explica. Correlaciona sondas caídas con
  los logs y propone una causa con su confianza y su riesgo.
* **Reparación** — arregla, y solo con acciones tipadas de un catálogo. Nunca
  ejecuta un comando que haya escrito el modelo.

Todo el paquete es opcional: si falla al importarse, Nova arranca igual y lo
único que se pierde es saber cómo está. Ese aislamiento es deliberado — un
sistema de autorreparación que impide arrancar es peor que no tenerlo.

Referencias de arquitectura (ideas adaptadas, no código copiado):
`psyduckler/self-healing-agents` (MIT) para el motor de riesgo y la base de
fixes conocidos; `EXboys/agent-doctor` (MIT) para "backup primero, sin shell
libre, secretos redactados"; `jalpatel11/Self-Healing-SRE-Agent` (Apache-2.0)
para el tope de iteraciones y las puertas de validación.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["get_healing", "is_available"]


def get_healing():
    """La fachada del self-healing. Import perezoso: psutil y las sondas
    cuestan, y no todo el mundo que importa `nova` quiere pagarlo."""
    from nova.healing.facade import get_healing as _get
    return _get()


def is_available() -> bool:
    try:
        from nova.settings import get_settings
        return bool(get_settings().enable_self_healing)
    except Exception:
        return False
