"""
Tests de REGRESIÓN: que la integración no rompió lo que ya funcionaba.

Estos son los tests que importan. Si alguno falla, el trabajo modular está
rompiendo a Nova y hay que revertir, no "arreglar el test".

Lo que fijan:
  * main.py declara sus 29 tools originales, con sus nombres exactos.
  * La API pública de memory_manager conserva firmas y comportamiento.
  * Nova arranca aunque el paquete nova/ no exista.
  * ui.JarvisUI conserva todos sus métodos públicos.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Las 29 tools que Nova tenía antes de la integración modular.
# Esta lista NO se toca: es el contrato con el comportamiento anterior.
TOOLS_BASELINE = [
    "open_app", "web_search", "weather_report", "send_message", "reminder",
    "youtube_video", "screen_process", "computer_settings", "browser_control",
    "file_controller", "desktop_control", "code_helper", "dev_agent",
    "agent_task", "computer_control", "game_updater", "flight_finder",
    "shutdown_jarvis", "file_processor", "save_memory", "plan_progress",
    "mac_context", "mac_control", "current_time", "daily_actions",
    "system_concerns", "news_headlines", "play_music", "calendar_query",
]


def _main_source() -> str:
    # utf-8-sig: main.py tiene BOM y utf-8 a secas lo dejaría en el texto.
    return (ROOT / "main.py").read_text(encoding="utf-8-sig")


class TestToolsIntactas:
    def test_main_py_compila(self):
        compile(_main_source(), "main.py", "exec")

    def test_las_29_tools_siguen_declaradas(self):
        names = set(re.findall(r'"name":\s*"(\w+)"', _main_source()))
        faltan = [t for t in TOOLS_BASELINE if t not in names]
        assert not faltan, f"tools originales desaparecidas: {faltan}"

    def test_execute_tool_maneja_todas_las_originales(self):
        """Cada tool original sigue teniendo su rama en _execute_tool."""
        source = _main_source()
        cuerpo = source[source.find("async def _execute_tool"):]
        cuerpo = cuerpo[:cuerpo.find("async def _send_realtime")]
        # save_memory se atiende antes del bloque; shutdown_jarvis también está.
        faltan = [t for t in TOOLS_BASELINE if f'"{t}"' not in cuerpo]
        assert not faltan, f"tools sin rama de ejecución: {faltan}"

    def test_los_fragmentos_de_transcripcion_no_parten_palabras(self):
        """Regresión: Gemini Live manda trozos parciales de palabra.

        `_clean_transcript` hacía strip() a cada trozo y luego se unían con
        " ", así que "reconocimiento" acababa como "re cono cimien to". Se
        veía en el log y, con memoria semántica, se guardaba roto: buscar la
        palabra completa no encontraba nada.
        """
        import re as _re
        source = _main_source()

        # El montaje de la frase debe ser sin separador.
        assert '"".join(in_buf)' in source, (
            'los fragmentos de entrada se están uniendo con espacios')
        assert '"".join(out_buf)' in source, (
            'los fragmentos de salida se están uniendo con espacios')

        # Y la limpieza de cada fragmento no debe recortar sus espacios.
        cuerpo = source[source.find("def _clean_transcript"):]
        cuerpo = cuerpo[:cuerpo.find("TOOL_DECLARATIONS")]
        assert "return text.strip()" not in cuerpo, (
            "_clean_transcript vuelve a recortar cada fragmento")

    def test_tools_nuevas_no_pisan_ninguna_original(self):
        from nova.api.tools import NOVA_TOOL_DECLARATIONS
        nuevas = {t["name"] for t in NOVA_TOOL_DECLARATIONS}
        colisiones = nuevas & set(TOOLS_BASELINE)
        assert not colisiones, f"colisión de nombres: {colisiones}"
        assert all(n.startswith("nova_") for n in nuevas)


class TestMemoriaCompatible:
    def test_firmas_publicas_sin_cambios(self):
        from memory import memory_manager

        esperado = {
            "load_memory": [],
            "save_memory": ["memory"],
            "update_memory": ["memory_update"],
            "format_memory_for_prompt": ["memory"],
            "remember": ["key", "value", "category"],
            "forget": ["key", "category"],
        }
        for nombre, params in esperado.items():
            fn = getattr(memory_manager, nombre, None)
            assert fn is not None, f"{nombre} desapareció de memory_manager"
            actual = list(inspect.signature(fn).parameters)
            assert actual == params, f"{nombre}{actual} cambió de firma"

    def test_bridge_mantiene_las_firmas(self):
        """El puente ya no reexporta: despacha. Pero la API no puede moverse.

        Antes este test comprobaba identidad de objeto (`bridge.load_memory is
        memory_manager.load_memory`). Dejó de tener sentido cuando la fuente de
        verdad pasó a ser el vault de Obsidian: el puente elige almacén en cada
        llamada, así que ya no *puede* ser la misma función. Lo que sí hay que
        proteger, y es lo que se comprueba aquí, es que `main.py` pueda seguir
        llamando exactamente igual que siempre.
        """
        from nova.memory import bridge

        esperado = {
            "load_memory": [],
            "save_memory": ["memory"],
            "update_memory": ["memory_update"],
            "format_memory_for_prompt": ["memory"],
            "remember": ["key", "value", "category"],
            "forget": ["key", "category"],
        }
        for nombre, params in esperado.items():
            fn = getattr(bridge, nombre, None)
            assert fn is not None, f"{nombre} desapareció del puente"
            actual = list(inspect.signature(fn).parameters)
            assert actual == params, f"bridge.{nombre}{actual} cambió de firma"

    def test_bridge_cae_al_json_si_no_hay_vault(self, monkeypatch):
        """Sin vault accesible, el puente vuelve al almacén de siempre."""
        from nova.memory import bridge, obsidian

        monkeypatch.setattr(obsidian, "is_available", lambda: False)
        assert bridge.active_backend() == "json"
        assert bridge.load_memory is not None
        # Y con vault, manda el vault.
        monkeypatch.setattr(obsidian, "is_available", lambda: True)
        assert bridge.active_backend() == "obsidian"

    def test_update_memory_del_bridge_guarda_igual(self, temp_home, monkeypatch):
        """El puente añade indexado, pero el guardado se comporta idéntico."""
        from memory import memory_manager
        monkeypatch.setattr(
            memory_manager, "MEMORY_PATH", temp_home.base_dir / "long_term.json")

        from nova.memory.bridge import update_memory
        result = update_memory({"projects": {"nova": {"value": "asistente local"}}})

        assert result["projects"]["nova"]["value"] == "asistente local"
        assert "updated" in result["projects"]["nova"]

    def test_categorias_de_memoria_intactas(self):
        from memory.memory_manager import _empty_memory
        assert set(_empty_memory()) == {
            "identity", "preferences", "projects",
            "relationships", "wishes", "notes",
        }


class TestArranqueSinNova:
    def test_main_importa_sin_el_paquete_modular(self):
        """Nova tiene que arrancar aunque nova/ no exista.

        Se ejecuta en un subproceso con un meta-path hook que hace fallar el
        import de `nova`, para no tener que mover carpetas.
        """
        script = (
            "import sys\n"
            "class Bloqueo:\n"
            "    def find_module(self, name, path=None):\n"
            "        if name == 'nova' or name.startswith('nova.'):\n"
            "            raise ImportError('bloqueado por el test')\n"
            "        return None\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'nova' or name.startswith('nova.'):\n"
            "            raise ImportError('bloqueado por el test')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Bloqueo())\n"
            "import main\n"
            "assert main._nova is None, 'debería haber quedado a None'\n"
            # 31 = las 29 de siempre + forget_memory (Nova tiene que poder olvidar
            # aunque el paquete nova falle) + search_memory (parte de los recuerdos
            # ya no cabe en el prompt y sin ella serían inalcanzables).
            "assert len(main.TOOL_DECLARATIONS) == 31, len(main.TOOL_DECLARATIONS)\n"
            "print('OK_SIN_NOVA')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT), capture_output=True, text=True, timeout=180,
        )
        assert "OK_SIN_NOVA" in proc.stdout, (
            f"main.py no arranca sin el paquete nova:\n{proc.stdout}\n{proc.stderr[-2000:]}")

    def test_nova_brain_no_importa_sus_submodulos_al_cargarse(self):
        """El import ansioso de submódulos provocaba un deadlock real.

        `_find_and_load` toma el lock del módulo completo ANTES de importar
        su paquete padre. Con `nova/brain/__init__.py` importando sus
        submódulos, dos hilos formaban un ciclo:

            hilo:  lock(nova.brain.ollama_client) → espera lock(nova.brain)
            main:  lock(nova.brain)               → espera lock(ollama_client)

        Resultado: `_DeadlockError` en cada arranque y el cerebro local sin
        arrancar, en silencio, durante días.
        """
        import ast
        fuente = (ROOT / "nova" / "brain" / "__init__.py").read_text(
            encoding="utf-8")
        arbol = ast.parse(fuente)
        for nodo in arbol.body:
            if isinstance(nodo, ast.ImportFrom) and nodo.module:
                assert not nodo.module.startswith("nova.brain."), (
                    f"nova/brain/__init__.py importa {nodo.module} al "
                    f"cargarse: eso reabre el deadlock del arranque")
            if isinstance(nodo, ast.Import):
                for alias in nodo.names:
                    assert not alias.name.startswith("nova.brain."), alias.name

    def test_importar_el_cerebro_desde_dos_hilos_no_bloquea(self):
        """El mismo choque que hacía fallar el arranque, en un intérprete nuevo."""
        script = (
            "import sys, threading\n"
            "fallos = []\n"
            "listo = threading.Event()\n"
            "def hilo():\n"
            "    listo.wait()\n"
            "    try:\n"
            "        from nova.brain.ollama_client import get_ollama\n"
            "    except BaseException as e:\n"
            "        fallos.append(repr(e))\n"
            "t = threading.Thread(target=hilo); t.start(); listo.set()\n"
            "try:\n"
            "    from nova.brain.router import get_router\n"
            "except BaseException as e:\n"
            "    fallos.append(repr(e))\n"
            "t.join(timeout=30)\n"
            "assert not fallos, fallos\n"
            "print('OK_SIN_DEADLOCK')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        assert "OK_SIN_DEADLOCK" in proc.stdout, (
            f"el import concurrente del cerebro falla:\n"
            f"{proc.stdout}\n{proc.stderr[-1500:]}")

    def test_la_api_del_cerebro_sigue_siendo_la_misma(self):
        """Hacerlo perezoso no puede cambiar lo que exporta."""
        import nova.brain as brain
        for nombre in ("OllamaClient", "get_ollama", "OllamaError",
                       "LLMRouter", "get_router", "think", "think_stream"):
            assert hasattr(brain, nombre), nombre
        with pytest.raises(AttributeError):
            brain.atributo_que_no_existe

    def test_integracion_devuelve_las_tools_originales_si_falla(self):
        import nova.integration as integration
        originales = [{"name": "open_app"}, {"name": "web_search"}]
        # Sin instalar, extend_tools debe devolver la lista tal cual.
        integration._installed = False
        assert integration.extend_tools(originales) == originales

    def test_handle_tool_ignora_las_tools_viejas(self):
        import nova.integration as integration
        integration._installed = True
        try:
            assert integration.handle_tool("open_app", {"app_name": "Chrome"}) is None
            assert integration.handle_tool("send_message", {}) is None
        finally:
            integration._installed = False


class TestUIIntacta:
    def test_metodos_publicos_de_jarvisui(self):
        source = (ROOT / "ui.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        clase = next(
            (n for n in ast.walk(tree)
             if isinstance(n, ast.ClassDef) and n.name == "JarvisUI"), None)
        assert clase is not None

        miembros = {n.name for n in clase.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        esperados = {
            "set_state", "write_log", "wait_for_api_key",
            "start_speaking", "stop_speaking", "muted",
            "current_file", "on_text_command",
        }
        faltan = esperados - miembros
        assert not faltan, f"métodos de JarvisUI desaparecidos: {faltan}"

    def test_ui_compila(self):
        compile((ROOT / "ui.py").read_text(encoding="utf-8"), "ui.py", "exec")


class TestModulosExistentes:
    @pytest.mark.parametrize("modulo", [
        "memory.memory_manager", "memory.config_manager",
        "agent.executor", "agent.task_queue", "agent.planner",
        "agent.error_handler", "jarvis_logging",
    ])
    def test_siguen_importando(self, modulo):
        importlib.import_module(modulo)
