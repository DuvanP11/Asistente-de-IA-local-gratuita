"""
Configuración común de los tests.

Lo importante aquí es el aislamiento: los tests NO pueden tocar la base de
datos real de Flux, ni su memoria, ni sus logs. Cada test corre contra un
directorio temporal que se destruye al terminar.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# El proyecto se importa desde la raíz, no desde tests/.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def vault_aislado(tmp_path, monkeypatch):
    """Ningún test puede escribir en el vault de Obsidian real.

    Va con `autouse` a propósito, y no dentro de `temp_home`. El vault no
    cuelga de `base_dir` sino de una ruta absoluta del .env, así que un test
    que no pidiera `temp_home` escribiría en las notas del usuario sin que
    nada lo impidiera — que es exactamente lo que pasó al migrar la memoria a
    Obsidian: un test de regresión dejó una nota «nova: asistente local»
    dentro del vault de verdad.

    Se parchea `get_vault_dir` y no la variable de entorno porque `Settings`
    es un singleton: un test que no lo recargue seguiría leyendo la ruta real.
    """
    import nova.memory.obsidian as obsidian_module

    vault = tmp_path / "vault-test" / "Nova"
    for folder in obsidian_module.CATEGORIES.values():
        (vault / folder).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(obsidian_module, "get_vault_dir", lambda: vault)
    monkeypatch.setenv("OBSIDIAN_VAULT", str(tmp_path / "vault-test"))

    # Y que ningún test dispare un respaldo de verdad: `update_memory` programa
    # uno en cada guardado, y eso lanzaría git y push contra el repo real.
    monkeypatch.setattr(obsidian_module, "_schedule_sync", lambda: None)
    monkeypatch.setenv("OBSIDIAN_AUTOSYNC", "false")

    yield vault


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    """Un Flux entero en un directorio desechable.

    Se recargan los singletons a mano porque son globales de módulo: sin
    esto, el primer test fijaría la configuración para todos los demás.
    """
    monkeypatch.setenv("NOVA_TEST_MODE", "1")
    monkeypatch.setenv("ENABLE_BITWARDEN", "false")
    monkeypatch.setenv("ENABLE_BROWSER", "false")
    monkeypatch.setenv("AUTOSAVE_INTERVAL", "0.5")

    import nova.settings as settings_module

    settings = settings_module.load_settings(base_dir=tmp_path)
    settings.ensure_dirs()
    monkeypatch.setattr(settings_module, "_settings", settings)

    # TODOS los singletons del paquete, no solo los de persistencia: cada uno
    # captura `get_settings()` en su __init__, así que uno que sobreviva entre
    # tests seguiría apuntando al tmp_path del test anterior — que ya no
    # existe. Es el mismo motivo por el que un Flux reiniciado en caliente
    # necesitaría reconstruirlos.
    singletons = [
        ("nova.persistence.db", "_db"),
        ("nova.persistence.state_store", "_state"),
        ("nova.persistence.session", "_manager"),
        ("nova.memory.semantic", "_memory"),
        ("nova.computer.executor", "_controller"),
        ("nova.credentials.vault", "_vault"),
        ("nova.brain.router", "_router"),
        ("nova.brain.ollama_client", "_client"),
        ("nova.workflows.code_loop", "_loop"),
        ("nova.workflows.reports", "_reports"),
        ("nova.api.facade", "_nova"),
    ]
    import importlib
    for nombre, atributo in singletons:
        modulo = importlib.import_module(nombre)
        monkeypatch.setattr(modulo, atributo, None)

    # Los loggers también. `get_logger` cachea sus handlers la primera vez,
    # así que un logger creado antes del fixture sigue escribiendo en el
    # logs/app.log de verdad — y ahí un ERROR de prueba es indistinguible de
    # uno real. La sonda `errores_recientes` del self-healing los cuenta:
    # sin esto, correr la suite deja a Flux "enferma" durante una hora.
    import logging
    import nova.logging_setup as logging_setup

    for logger in list(logging_setup._configured.values()):
        for handler in list(logger.handlers):
            if isinstance(handler, logging.FileHandler):
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
    monkeypatch.setattr(logging_setup, "_configured", {})

    yield settings

    try:
        state = state_module._state
        if state is not None:
            state.stop(final_flush=False)
    except Exception:
        pass


@pytest.fixture
def db(temp_home):
    from nova.persistence.db import get_db
    return get_db()


@pytest.fixture
def offline(monkeypatch):
    """Simula que Ollama no responde, para probar la degradación."""
    from nova.brain.ollama_client import OllamaClient
    monkeypatch.setattr(OllamaClient, "is_available", lambda self, force=False: False)
