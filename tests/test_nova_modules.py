"""
Tests de los módulos de capacidad: ejecutor, credenciales, cerebro y workflows.

El modelo se sustituye por dobles: así se prueba la lógica del ciclo de
corrección (que es donde están los bugs) sin depender de que qwen3 acierte.
"""

from __future__ import annotations

import pytest


class TestEjecutor:
    def test_comando_normal(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().run_shell("echo hola")
        assert resultado.ok
        assert "hola" in resultado.stdout

    def test_comando_destructivo_bloqueado(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().run_shell("rm -rf /")
        assert not resultado.ok
        assert "bloqueado" in resultado.blocked_reason.lower()

    def test_peligroso_sin_canal_se_niega(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().run_shell("sudo whoami")
        assert not resultado.ok
        assert "confirmación" in resultado.blocked_reason.lower()

    def test_peligroso_con_confirmacion_pasa(self, temp_home):
        from nova.computer.executor import ComputerController
        # `kill -0` cae en la lista gris (pide confirmación) pero no mata
        # nada: solo comprueba que el proceso existe.
        controlador = ComputerController(confirm_callback=lambda r, d: True)
        resultado = controlador.run_shell("kill -0 $$ && echo autorizado")
        assert resultado.ok
        assert "autorizado" in resultado.stdout

    def test_confirmacion_denegada_no_ejecuta(self, temp_home, tmp_path):
        from nova.computer.executor import ComputerController
        testigo = tmp_path / "no_debe_existir.txt"
        controlador = ComputerController(confirm_callback=lambda r, d: False)
        controlador.run_shell(f"sudo touch {testigo}")
        assert not testigo.exists()

    def test_timeout_mata_el_proceso(self, temp_home):
        import time
        from nova.computer.executor import ComputerController
        inicio = time.time()
        resultado = ComputerController().run_shell("sleep 30", timeout=2)
        assert resultado.timed_out
        assert time.time() - inicio < 10, "el timeout no cortó de verdad"

    def test_python_en_subproceso(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().run_python("print(6*7)")
        assert resultado.ok and "42" in resultado.stdout

    def test_sys_exit_del_codigo_no_mata_a_nova(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().run_python("import sys; sys.exit(7)")
        assert not resultado.ok and resultado.exit_code == 7
        # Si se ejecutara con exec(), este test nunca llegaría aquí.

    def test_no_deja_temporales(self, temp_home):
        from nova.computer.executor import ComputerController
        antes = set(temp_home.workspace_dir.glob("nova_*.py"))
        ComputerController().run_python("print(1)")
        assert set(temp_home.workspace_dir.glob("nova_*.py")) == antes

    def test_escritura_muestra_diff_y_respalda(self, temp_home):
        from nova.computer.executor import ComputerController
        objetivo = temp_home.workspace_dir / "archivo.txt"
        objetivo.write_text("linea vieja\n", encoding="utf-8")

        vistos = {}

        def confirmar(razon, detalle):
            vistos["detalle"] = detalle
            return True

        controlador = ComputerController(confirm_callback=confirmar)
        resultado = controlador.write_file(objetivo, "linea nueva\n")

        assert resultado.ok
        assert objetivo.read_text(encoding="utf-8") == "linea nueva\n"
        assert objetivo.with_suffix(".txt.bak").exists(), "no se hizo respaldo"
        assert "-linea vieja" in vistos["detalle"], "no se mostró el diff"

    def test_sobrescritura_denegada_conserva_el_original(self, temp_home):
        from nova.computer.executor import ComputerController
        objetivo = temp_home.workspace_dir / "importante.txt"
        objetivo.write_text("no me borres", encoding="utf-8")

        controlador = ComputerController(confirm_callback=lambda r, d: False)
        resultado = controlador.write_file(objetivo, "sobrescrito")

        assert not resultado.ok
        assert objetivo.read_text(encoding="utf-8") == "no me borres"

    def test_no_hay_borrado_de_carpetas(self, temp_home):
        from nova.computer.executor import ComputerController
        carpeta = temp_home.workspace_dir / "carpeta"
        carpeta.mkdir()
        controlador = ComputerController(confirm_callback=lambda r, d: True)
        resultado = controlador.delete_file(carpeta)
        assert not resultado.ok
        assert carpeta.exists()

    def test_paquete_con_inyeccion_rechazado(self, temp_home):
        from nova.computer.executor import ComputerController
        resultado = ComputerController().install_package("requests; rm -rf /")
        assert not resultado.ok
        assert "inválido" in resultado.blocked_reason


class TestCredenciales:
    def test_el_secreto_no_aparece_en_repr(self):
        from nova.credentials.vault import Credential
        credencial = Credential(name="x", username="u", secret="SECRETO_LITERAL")
        for texto in (repr(credencial), str(credencial), f"{credencial}"):
            assert "SECRETO_LITERAL" not in texto

    def test_sin_fuentes_lanza(self, temp_home):
        from nova.credentials.vault import CredentialVault, CredentialNotFound
        with pytest.raises(CredentialNotFound):
            CredentialVault().get("nada", allow_prompt=False)

    def test_cache_y_caducidad(self, temp_home):
        from nova.credentials.vault import CredentialVault, Credential
        temp_home.credential_cache_ttl = 1
        boveda = CredentialVault()
        boveda._cache_it(Credential(name="x", secret="s", source="test"))
        assert boveda.get("x", allow_prompt=False).secret == "s"

        import time
        time.sleep(1.2)
        from nova.credentials.vault import CredentialNotFound
        with pytest.raises(CredentialNotFound):
            boveda.get("x", allow_prompt=False)

    def test_clear_borra_todo(self, temp_home):
        from nova.credentials.vault import CredentialVault, Credential
        boveda = CredentialVault()
        boveda._cache_it(Credential(name="a", secret="1"))
        boveda._cache_it(Credential(name="b", secret="2"))
        boveda.clear()
        assert boveda.stats()["cached"] == 0

    def test_stats_no_revela_secretos(self, temp_home):
        from nova.credentials.vault import CredentialVault, Credential
        boveda = CredentialVault()
        boveda._cache_it(Credential(name="gmail", secret="MICLAVE"))
        assert "MICLAVE" not in str(boveda.stats())

    def test_prompt_del_usuario(self, temp_home):
        from nova.credentials.vault import CredentialVault
        boveda = CredentialVault(prompt_callback=lambda n, m: ("duvan", "clave"))
        credencial = boveda.get("servicio")
        assert credencial.username == "duvan" and credencial.source == "prompt"


class TestCerebro:
    def test_elige_gemini_si_ollama_no_esta(self, temp_home, offline):
        from nova.brain.router import LLMRouter
        temp_home.llm_backend = "auto"
        assert LLMRouter().choose() == "gemini"

    def test_respeta_la_politica_explicita(self, temp_home):
        from nova.brain.router import LLMRouter
        enrutador = LLMRouter()
        temp_home.llm_backend = "gemini"
        assert enrutador.choose() == "gemini"
        temp_home.llm_backend = "ollama"
        assert enrutador.choose() == "ollama"

    @pytest.mark.parametrize("entrada,esperado", [
        ("<think>razonando…</think>Respuesta", "Respuesta"),
        ("Sin etiquetas", "Sin etiquetas"),
        ("<think>a</think>Uno<think>b</think>Dos", "UnoDos"),
        ("<think>sin cerrar y cortado", ""),
    ])
    def test_filtro_de_pensamiento(self, entrada, esperado):
        from nova.brain.router import _strip_thinking
        assert _strip_thinking(entrada) == esperado

    def test_filtro_de_pensamiento_en_streaming(self):
        """El bloque puede llegar partido en varios trozos."""
        from nova.brain.router import _strip_thinking_stream
        trozos = ["<th", "ink>razo", "nando</thi", "nk>Hola ", "mundo"]
        assert "".join(_strip_thinking_stream(iter(trozos))) == "Hola mundo"

    def test_reintentos_solo_ante_fallo_de_red(self, temp_home, monkeypatch):
        """Un 404 no se reintenta: solo haría esperar tres veces al usuario."""
        from nova.brain.ollama_client import OllamaClient, OllamaError

        cliente = OllamaClient()
        llamadas = {"n": 0}

        class RespuestaFalsa:
            status_code = 404
            text = "model not found"

        class SesionFalsa:
            def post(self, *a, **k):
                llamadas["n"] += 1
                return RespuestaFalsa()

        monkeypatch.setattr(type(cliente), "session",
                            property(lambda self: SesionFalsa()))
        with pytest.raises(OllamaError):
            cliente.chat([{"role": "user", "content": "x"}])
        assert llamadas["n"] == 1


class TestCicloDeCodigo:
    def test_corrige_hasta_que_funciona(self, temp_home, monkeypatch):
        """El modelo falla dos veces y acierta a la tercera."""
        from nova.workflows.code_loop import CodeLoop
        import nova.brain.router as router_module

        respuestas = iter([
            "print(1/0)",                    # generación: falla
            "print(undefined_name)",         # 1ª corrección: falla
            "print('por fin')",              # 2ª corrección: funciona
        ])

        class RouterFalso:
            def think(self, *a, **k):
                return next(respuestas)

        monkeypatch.setattr(router_module, "get_router", lambda: RouterFalso())

        resultado = CodeLoop().run("lo que sea")
        assert resultado.ok
        assert resultado.attempt_count == 3
        assert "por fin" in resultado.output

    def test_respeta_el_tope_de_intentos(self, temp_home, monkeypatch):
        from nova.workflows.code_loop import CodeLoop
        import nova.brain.router as router_module

        contador = {"n": 0}

        class RouterFalso:
            def think(self, *a, **k):
                contador["n"] += 1
                return f"raise ValueError('fallo {contador['n']}')"

        monkeypatch.setattr(router_module, "get_router", lambda: RouterFalso())

        resultado = CodeLoop().run("imposible", max_attempts=3)
        assert not resultado.ok
        assert resultado.attempt_count == 3

    def test_corta_si_el_modelo_se_estanca(self, temp_home, monkeypatch):
        """Devolver el mismo código otra vez daría exactamente el mismo error."""
        from nova.workflows.code_loop import CodeLoop
        import nova.brain.router as router_module

        class RouterFalso:
            def think(self, *a, **k):
                return "raise ValueError('siempre igual')"

        monkeypatch.setattr(router_module, "get_router", lambda: RouterFalso())

        resultado = CodeLoop().run("estancada", max_attempts=5)
        assert not resultado.ok
        assert resultado.attempt_count == 1, "debió cortar al ver el mismo código"

    def test_quita_las_comillas_de_bloque(self):
        from nova.workflows.code_loop import _strip_code_fences
        assert _strip_code_fences("```python\nprint(1)\n```") == "print(1)"
        assert _strip_code_fences("```\nx=1\n```") == "x=1"
        assert _strip_code_fences("sin comillas") == "sin comillas"


class TestInformes:
    def test_grafico_desde_dict(self, temp_home):
        from pathlib import Path
        from nova.workflows.reports import ReportBuilder
        ruta = ReportBuilder().chart({"a": 1, "b": 2}, title="prueba")
        assert Path(ruta).exists()

    def test_grafico_no_deja_figuras_abiertas(self, temp_home):
        """Regresión: matplotlib acumula figuras y eso es una fuga de memoria."""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from nova.workflows.reports import ReportBuilder

        constructor = ReportBuilder()
        for i in range(5):
            constructor.chart({"x": i, "y": i * 2}, title=f"g{i}")
        assert len(plt.get_fignums()) == 0

    def test_pdf_escapa_el_marcado(self, temp_home):
        from pathlib import Path
        from nova.workflows.reports import ReportBuilder
        ruta = ReportBuilder().pdf(
            "Título con <etiquetas> & símbolos",
            [{"text": "Texto con <b>marcado</b> y & ampersand"}])
        assert Path(ruta).exists() and Path(ruta).stat().st_size > 1000


class TestFachada:
    def test_arranque_y_estado(self, temp_home):
        from nova.api.facade import Nova
        nova = Nova()
        informe = nova.start(warmup=False)
        assert "db_version" in informe
        assert isinstance(nova.status(), dict)
        assert "FLUX" in nova.doctor()

    def test_los_metodos_no_lanzan(self, temp_home, offline):
        """Contrato: la fachada devuelve texto, nunca propaga excepciones."""
        from nova.api.facade import Nova
        nova = Nova()
        nova.start(warmup=False)
        assert isinstance(nova.recall("lo que sea"), list)
        assert isinstance(nova.run("echo hola"), str)
        assert isinstance(nova.python("print(1)"), str)
        nova.note("una nota")          # no debe lanzar

    def test_tools_desconocidas_no_lanzan(self, temp_home):
        from nova.api.tools import execute_nova_tool
        assert "desconocida" in execute_nova_tool("nova_inventada", {}).lower()

    def test_la_tool_de_credencial_no_revela_el_secreto(self, temp_home):
        from nova.api.facade import get_nova
        from nova.api.tools import execute_nova_tool
        from nova.credentials.vault import Credential

        get_nova().credentials._cache_it(
            Credential(name="banco", username="duvan", secret="CLAVE_DEL_BANCO"))
        respuesta = execute_nova_tool("nova_credential", {"name": "banco"})
        assert "CLAVE_DEL_BANCO" not in respuesta
        assert "duvan" in respuesta
