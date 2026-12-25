"""FluxCode: que el agente no se salga del proyecto, no se atasque y no
escriba sin permiso.

Ninguna prueba llama al modelo. Un 7B tarda segundos y no da dos veces la
misma respuesta, así que una suite que dependiera de él sería lenta y
además intermitente. Lo que se prueba aquí es el armazón: el parser, la
poda de contexto, los límites de rutas, la puerta de los permisos y las
recuperaciones. El modelo se sustituye por un guion fijo.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def proyecto(tmp_path, monkeypatch):
    """Un proyecto de mentira, y FluxCode apuntando a él."""
    from nova.novacode import tools

    (tmp_path / "app.py").write_text(
        "def cobrar(monto):\n    return monto * 1.19\n", encoding="utf-8")
    (tmp_path / "notas.txt").write_text("hola\nadios\n", encoding="utf-8")
    sub = tmp_path / "paquete"
    sub.mkdir()
    (sub / "util.py").write_text("VALOR = 1\n", encoding="utf-8")

    tools.usar_proyecto(tmp_path)
    return tmp_path


class TestProtocolo:
    def test_extrae_la_llamada(self):
        from nova.novacode import protocol
        ll = protocol.extraer(
            'Ya voy.\n<tool>\n{"name":"leer","args":{"ruta":"a.py"}}\n</tool>')
        assert len(ll) == 1
        assert ll[0].nombre == "leer" and ll[0].args["ruta"] == "a.py"

    def test_acepta_las_formas_torcidas_del_modelo(self):
        """Un 7B falla la forma mucho más que el fondo."""
        from nova.novacode import protocol
        variantes = [
            '<tool>{"name":"leer","arguments":{"ruta":"a.py"}}</tool>',
            '<tool>{"name":"leer","ruta":"a.py"}</tool>',
            '<tool>```json\n{"name":"leer","args":{"ruta":"a.py"}}\n```</tool>',
            '<TOOL>{"nombre":"leer","args":{"ruta":"a.py"}}</TOOL>',
        ]
        for v in variantes:
            ll = protocol.extraer(v)
            assert ll and ll[0].nombre == "leer", v
            assert ll[0].args.get("ruta") == "a.py", v

    def test_un_json_roto_no_revienta(self):
        from nova.novacode import protocol
        assert protocol.extraer('<tool>{"name": "leer",,,}</tool>') == []

    def test_sin_bloque_no_hay_llamada(self):
        from nova.novacode import protocol
        assert protocol.extraer("El resultado es 42.") == []

    def test_el_bloque_no_se_ve_aunque_llegue_partido(self):
        """Sin esto el usuario ve el JSON apareciendo letra a letra."""
        from nova.novacode import protocol
        f = protocol.FiltroProsa()
        visible = ""
        for trozo in ["Miro.", "\n<to", "ol>\n{\"na", "me\":\"leer\"}",
                      "\n</to", "ol>", " Listo."]:
            visible += f.alimentar(trozo)
        visible += f.cerrar()
        assert "leer" not in visible
        assert "<tool" not in visible
        assert "Miro." in visible and "Listo." in visible

    def test_el_filtro_conserva_el_texto_completo(self):
        from nova.novacode import protocol
        f = protocol.FiltroProsa()
        for t in ['<tool>{"name":', '"listar","args":{}}', "</tool>"]:
            f.alimentar(t)
        f.cerrar()
        assert protocol.extraer(f.completo)[0].nombre == "listar"

    def test_las_tool_calls_nativas_valen_igual(self):
        from nova.novacode import protocol
        ll = protocol.desde_nativas([
            {"function": {"name": "leer", "arguments": {"ruta": "a.py"}}}])
        assert ll[0].nombre == "leer"


class TestLimitesDeRuta:
    def test_no_se_sale_del_proyecto(self, proyecto):
        from nova.novacode import tools
        for fuga in ("../../../etc/passwd", "/etc/passwd", "../fuera.txt"):
            r = tools._leer(fuga)
            assert not r.ok and "fuera del proyecto" in r.salida

    def test_dentro_si(self, proyecto):
        from nova.novacode import tools
        assert tools._leer("app.py").ok
        assert tools._leer("paquete/util.py").ok

    def test_escribir_tampoco_se_sale(self, proyecto):
        from nova.novacode import tools
        r = tools._escribir("../fuera.py", "x = 1")
        assert not r.ok
        assert not (proyecto.parent / "fuera.py").exists()


class TestHerramientas:
    def test_leer_numera_las_lineas(self, proyecto):
        from nova.novacode import tools
        r = tools._leer("app.py")
        assert r.ok and "    1  def cobrar" in r.salida

    def test_buscar_encuentra(self, proyecto):
        from nova.novacode import tools
        r = tools._buscar("cobrar")
        assert r.ok and "app.py:1" in r.salida

    def test_editar_exige_que_sea_unico(self, proyecto):
        """Si el fragmento sale dos veces, no se puede saber cuál cambiar."""
        from nova.novacode import tools
        (proyecto / "dup.py").write_text("x = 1\ny = 2\nx = 1\n",
                                         encoding="utf-8")
        r = tools._editar("dup.py", "x = 1", "x = 9")
        assert not r.ok and "2 veces" in r.salida
        assert (proyecto / "dup.py").read_text().count("x = 1") == 2

    def test_editar_cambia_y_devuelve_diff(self, proyecto):
        from nova.novacode import tools
        r = tools._editar("app.py", "monto * 1.19", "monto * 1.21")
        assert r.ok and r.diff
        assert "1.21" in (proyecto / "app.py").read_text()

    def test_editar_avisa_si_no_encuentra(self, proyecto):
        from nova.novacode import tools
        r = tools._editar("app.py", "no existe esto", "x")
        assert not r.ok and "no encuentro" in r.salida

    def test_la_previsualizacion_no_escribe(self, proyecto):
        """El diff se calcula antes de aprobar; el archivo no se toca."""
        from nova.novacode import tools
        antes = (proyecto / "app.py").read_text()
        preparado = tools._preparar_editar("app.py", "1.19", "9.99")
        assert not isinstance(preparado, tools.Resultado)
        assert (proyecto / "app.py").read_text() == antes

    def test_listar_ignora_la_basura(self, proyecto):
        from nova.novacode import tools
        (proyecto / "__pycache__").mkdir()
        (proyecto / ".git").mkdir()
        salida = tools._listar(".").salida
        assert "__pycache__" not in salida and ".git" not in salida

    def test_git_solo_lee(self):
        """Nada de commit ni push desde una herramienta."""
        from nova.novacode import tools
        r = tools._git("commit")
        assert not r.ok
        r = tools._git("push")
        assert not r.ok


class TestPoda:
    def test_respeta_el_presupuesto(self):
        from nova.novacode.session import CHARS_POR_TOKEN, Sesion
        s = Sesion(".", modelo="x")
        s.usuario("arregla el bug")
        for i in range(8):
            s.herramienta("leer", "X" * 40000)
            s.usuario(f"sigue {i}")
        ctx = s.contexto()
        coste = sum(len(m["content"]) / CHARS_POR_TOKEN for m in ctx)
        assert coste <= s.presupuesto

    def test_sobreviven_la_primera_y_la_ultima(self):
        """Sin ellas el modelo trabaja sin saber para qué."""
        from nova.novacode.session import Sesion
        s = Sesion(".", modelo="x")
        s.usuario("PRIMERA: arregla el import circular")
        for i in range(8):
            s.herramienta("leer", "Y" * 40000)
            s.usuario(f"paso {i}")
        s.usuario("ULTIMA: y ahora corre los tests")
        todo = json.dumps(s.contexto(), ensure_ascii=False)
        assert "PRIMERA" in todo and "ULTIMA" in todo

    def test_los_resultados_de_herramienta_se_van_antes(self):
        from nova.novacode.session import Sesion
        s = Sesion(".", modelo="x")
        s.usuario("hola")
        s.asistente("respuesta corta que debe sobrevivir")
        for _ in range(6):
            s.herramienta("leer", "Z" * 30000)
        todo = json.dumps(s.contexto(), ensure_ascii=False)
        assert "respuesta corta que debe sobrevivir" in todo

    def test_ida_y_vuelta_a_disco(self, tmp_path, monkeypatch):
        from nova.novacode import session as mod
        monkeypatch.setattr(mod, "_carpeta_sesiones", lambda: tmp_path)
        s = mod.Sesion(".", modelo="qwen")
        s.usuario("una pregunta")
        s.asistente("una respuesta")
        s.guardar()
        vuelta = mod.Sesion.cargar(s.id)
        assert vuelta is not None
        assert [t.contenido for t in vuelta.turnos] == \
            ["una pregunta", "una respuesta"]


class TestAgente:
    def _agente(self, raiz):
        from nova.novacode.agent import Agente
        return Agente(raiz, modelo="ninguno")

    def test_rescata_los_nombres_casi_correctos(self, proyecto):
        from nova.novacode import protocol
        a = self._agente(proyecto)
        for inventado, esperado in [("leer_archivo", "leer"),
                                    ("ejecutar_comando", "ejecutar"),
                                    ("buscar_texto", "buscar"),
                                    ("listar_dir", "listar")]:
            h, nueva = a._rescatar(protocol.Llamada(inventado, {}))
            assert h is not None and nueva.nombre == esperado, inventado

    def test_no_adivina_lo_que_no_se_parece(self, proyecto):
        """«instalar» y «listar» comparten letras y no tienen que ver."""
        from nova.novacode import protocol
        a = self._agente(proyecto)
        for inventado in ("instalar", "borrar", "rm", "desplegar",
                          "send_email", "inventada_total"):
            h, _ = a._rescatar(protocol.Llamada(inventado, {}))
            assert h is None, f"{inventado} no debería rescatarse"

    def test_endereza_el_nombre_metido_en_los_argumentos(self, proyecto):
        from nova.novacode import protocol
        a = self._agente(proyecto)
        h, nueva = a._rescatar(
            protocol.Llamada("test_carrito.py", {"accion": "ejecutar"}))
        assert h is not None and nueva.nombre == "ejecutar"

    def test_sin_permiso_no_se_escribe(self, proyecto, monkeypatch):
        from nova.novacode import render
        a = self._agente(proyecto)
        monkeypatch.setattr(render, "pedir_permiso", lambda *a, **k: "n")
        antes = (proyecto / "app.py").read_text()

        a._ejecutar(_llamada("editar", {"ruta": "app.py",
                                        "buscar": "1.19", "reemplazar": "0"}))
        assert (proyecto / "app.py").read_text() == antes

    def test_con_permiso_si(self, proyecto, monkeypatch):
        from nova.novacode import render
        a = self._agente(proyecto)
        monkeypatch.setattr(render, "pedir_permiso", lambda *a, **k: "s")
        a._ejecutar(_llamada("editar", {"ruta": "app.py",
                                        "buscar": "1.19", "reemplazar": "1.21"}))
        assert "1.21" in (proyecto / "app.py").read_text()

    def test_siempre_deja_de_preguntar(self, proyecto, monkeypatch):
        from nova.novacode import render
        a = self._agente(proyecto)
        llamadas = []

        def falso(*args, **kwargs):
            llamadas.append(1)
            return "a"

        monkeypatch.setattr(render, "pedir_permiso", falso)
        a._ejecutar(_llamada("escribir", {"ruta": "uno.py", "contenido": "1"}))
        a._ejecutar(_llamada("escribir", {"ruta": "dos.py", "contenido": "2"}))
        assert len(llamadas) == 1, "la segunda no debía preguntar"
        assert (proyecto / "dos.py").exists()

    def test_leer_no_pide_permiso(self, proyecto, monkeypatch):
        from nova.novacode import render

        def no_deberia(*args, **kwargs):
            raise AssertionError("leer no puede pedir permiso")

        monkeypatch.setattr(render, "pedir_permiso", no_deberia)
        self._agente(proyecto)._ejecutar(_llamada("leer", {"ruta": "app.py"}))

    def test_el_eof_corta_el_turno(self, proyecto, monkeypatch):
        """Sin nadie que conteste, preguntar otra vez es un bucle seguro."""
        from nova.novacode import render
        a = self._agente(proyecto)
        monkeypatch.setattr(render, "pedir_permiso", lambda *a, **k: "x")
        a._ejecutar(_llamada("escribir", {"ruta": "x.py", "contenido": "1"}))
        assert a.estado.cancelado
        assert not (proyecto / "x.py").exists()

    def test_una_herramienta_inexistente_no_rompe_el_turno(self, proyecto):
        a = self._agente(proyecto)
        assert a._ejecutar(_llamada("no_existe_nada", {})) is True
        assert a.sesion.turnos[-1].contenido.startswith("ERROR")

    def test_argumentos_malos_se_explican(self, proyecto):
        a = self._agente(proyecto)
        a._ejecutar(_llamada("leer", {"argumento_inventado": 1}))
        assert "argumentos" in a.sesion.turnos[-1].contenido.lower()


class TestBucles:
    def test_repetir_para_el_turno(self, proyecto, monkeypatch):
        from nova.novacode.agent import Agente

        a = Agente(proyecto, modelo="ninguno")
        # El modelo pide siempre lo mismo, que es como se atasca un 7B.
        monkeypatch.setattr(
            a, "_stream",
            lambda *args, **kwargs: iter(
                ['<tool>{"name":"listar","args":{"ruta":"."}}</tool>']))
        a.turno("lista la carpeta una y otra vez")
        # Sin freno daría MAX_VUELTAS; con freno, tres como mucho.
        assert a.estado.vueltas_totales <= 3

    def test_tras_un_cambio_se_puede_repetir(self, proyecto, monkeypatch):
        """Correr los tests DESPUÉS de arreglar no es una repetición."""
        from nova.novacode import render
        from nova.novacode.agent import Agente

        a = Agente(proyecto, modelo="ninguno")
        monkeypatch.setattr(render, "pedir_permiso", lambda *args, **k: "s")

        # `turno()` es quien anota las huellas; aquí se simula esa parte.
        a._huellas[("listar", "[('ruta', '.')]")] = 1
        a._ejecutar(_llamada("listar", {"ruta": "."}))
        assert a._huellas
        a._ejecutar(_llamada("escribir", {"ruta": "nuevo.py",
                                          "contenido": "x = 1"}))
        assert not a._huellas, "un cambio invalida las huellas anteriores"


class TestComandos:
    def test_los_comandos_se_reconocen(self):
        from nova.novacode import commands
        assert commands.es_comando("/help")
        assert not commands.es_comando("arregla el bug")

    def test_uno_inventado_no_revienta(self, proyecto):
        from nova.novacode import commands
        from nova.novacode.agent import Agente
        assert commands.ejecutar(Agente(proyecto, modelo="x"),
                                 "/noexiste") is None

    def test_clear_vacia(self, proyecto):
        from nova.novacode import commands
        from nova.novacode.agent import Agente
        a = Agente(proyecto, modelo="x")
        a.sesion.usuario("hola")
        commands.ejecutar(a, "/clear")
        assert not a.sesion.turnos

    def test_auto_y_su_vuelta_atras(self, proyecto):
        from nova.novacode import commands
        from nova.novacode.agent import Agente
        a = Agente(proyecto, modelo="x")
        commands.ejecutar(a, "/auto")
        assert "editar" in a.estado.siempre
        commands.ejecutar(a, "/auto off")
        assert not a.estado.siempre


def _llamada(nombre, args):
    from nova.novacode.protocol import Llamada
    return Llamada(nombre, args)


class TestLanzador:
    """El script `novacode` de la raíz, que es como se usa de verdad."""

    def _script(self):
        return Path(__file__).resolve().parent.parent / "novacode"

    def test_existe_y_es_ejecutable(self):
        import os
        script = self._script()
        assert script.exists()
        assert os.access(script, os.X_OK)

    def test_arranca_desde_otra_carpeta(self, tmp_path):
        """`python -m` necesita el proyecto en el PYTHONPATH antes de arrancar.

        Sin eso funcionaba solo desde la raíz de Flux —donde el cwd ya está
        en sys.path— y daba ModuleNotFoundError desde cualquier otro sitio,
        que es justo desde donde se usa.
        """
        import subprocess
        r = subprocess.run([str(self._script()), "--help"], cwd=str(tmp_path),
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-500:]
        assert "fluxcode" in r.stdout

    def test_funciona_a_traves_de_un_symlink(self, tmp_path):
        """Se instala con un enlace en ~/.local/bin, y `dirname $0` a través
        de un enlace apunta al enlace, no al proyecto."""
        import subprocess
        enlace = tmp_path / "novacode"
        enlace.symlink_to(self._script())
        r = subprocess.run([str(enlace), "--help"], cwd=str(tmp_path),
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-500:]
        assert "fluxcode" in r.stdout

    def test_avisa_si_no_encuentra_el_venv(self, tmp_path):
        """Si mueven la carpeta del proyecto, el enlace apunta a la nada."""
        import subprocess
        falso = tmp_path / "novacode"
        falso.write_text(self._script().read_text(encoding="utf-8"),
                         encoding="utf-8")
        falso.chmod(0o755)
        r = subprocess.run([str(falso)], cwd=str(tmp_path),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 1
        assert "No encuentro el entorno" in r.stderr


class TestCalculadora:
    """El modelo no calcula de cabeza: se equivoca y suena convencido."""

    def _calc(self, expresion):
        from nova.novacode import tools
        return tools._calcular(expresion)

    def test_la_cuenta_que_el_modelo_falló(self):
        """240000 con 15% de descuento y 19% de impuesto son 242.760.

        El modelo dio 245.760, con el procedimiento explicado y bien. El
        razonamiento estaba bien; la multiplicación, no.
        """
        assert self._calc("240000 * 0.85").detalle == "204000"
        assert self._calc("204000 * 1.19").detalle == "242760"

    def test_separadores_de_miles(self):
        """Llegan a la colombiana y a la inglesa."""
        assert self._calc("240.000 * 0.85").detalle == "204000"
        assert self._calc("240,000 * 0.85").detalle == "204000"

    def test_decimales_sin_cola_de_coma_flotante(self):
        assert self._calc("0.1 + 0.2").detalle == "0.3"

    def test_operadores_y_funciones(self):
        assert self._calc("2**10").detalle == "1024"
        assert self._calc("round(3.14159, 2)").detalle == "3.14"
        assert self._calc("max(3, 9, 1)").detalle == "9"
        assert self._calc("sqrt(144)").detalle == "12"

    def test_division_por_cero(self):
        r = self._calc("10/0")
        assert not r.ok and "cero" in r.salida

    def test_no_es_un_eval_disfrazado(self):
        """`eval` sobre texto del modelo es ejecución arbitraria."""
        venenos = [
            '__import__("os").system("ls")',
            'open("/etc/passwd").read()',
            '(lambda: 1)()',
            '[].__class__.__bases__',
            'exec("x=1")',
        ]
        for v in venenos:
            r = self._calc(v)
            assert not r.ok, f"{v} no debería evaluarse"

    def test_vacio(self):
        assert not self._calc("").ok

    def test_no_pide_permiso(self):
        """Calcular no muta nada."""
        from nova.novacode import tools
        assert not tools.get("calcular").muta


class TestRepl:
    def test_enter_en_vacio_no_cierra_la_sesion(self, monkeypatch):
        """El fallo que reportó Duvan: un Enter de más y se salía."""
        from nova.novacode import render

        respuestas = iter(["", "   ", "algo"])
        monkeypatch.setattr(render.console, "input",
                            lambda *a, **k: next(respuestas))
        assert render.prompt_usuario() == ""      # Enter en vacío
        assert render.prompt_usuario() == ""      # solo espacios
        assert render.prompt_usuario() == "algo"

    def test_solo_ctrl_d_devuelve_none(self, monkeypatch):
        from nova.novacode import render

        def eof(*a, **k):
            raise EOFError

        monkeypatch.setattr(render.console, "input", eof)
        assert render.prompt_usuario() is None

    def test_ctrl_c_no_cierra(self, monkeypatch):
        from nova.novacode import render

        def interrumpe(*a, **k):
            raise KeyboardInterrupt

        monkeypatch.setattr(render.console, "input", interrumpe)
        # "" y no None: el bucle vuelve a preguntar en vez de salir.
        assert render.prompt_usuario() == ""

    def test_el_bucle_solo_sale_con_none(self):
        """El contrato del REPL, leído del propio código."""
        import ast
        fuente = (Path(__file__).resolve().parent.parent
                  / "nova" / "novacode" / "cli.py").read_text(encoding="utf-8")
        arbol = ast.parse(fuente)
        comparaciones = [n for n in ast.walk(arbol)
                         if isinstance(n, ast.Compare)
                         and isinstance(n.left, ast.Name)
                         and n.left.id == "linea"
                         and any(isinstance(c, ast.Is) for c in n.ops)]
        assert comparaciones, "el bucle debe distinguir None de cadena vacía"


class TestContinuar:
    def test_retoma_la_ultima_del_proyecto(self, tmp_path, monkeypatch):
        from nova.novacode import session as mod
        monkeypatch.setattr(mod, "_carpeta_sesiones", lambda: tmp_path)

        uno = mod.Sesion(tmp_path, modelo="x")
        uno.usuario("primera")
        uno.guardar()
        dos = mod.Sesion(tmp_path, modelo="x")
        dos.usuario("segunda")
        dos.guardar()

        assert mod.ultima_sesion(tmp_path) == dos.id

    def test_no_mezcla_proyectos(self, tmp_path, monkeypatch):
        """Retomar en un repo la conversación de otro es peor que empezar."""
        from nova.novacode import session as mod
        monkeypatch.setattr(mod, "_carpeta_sesiones", lambda: tmp_path)

        otro = tmp_path / "otro_proyecto"
        otro.mkdir()

        aqui = mod.Sesion(tmp_path, modelo="x")
        aqui.usuario("la de este proyecto")
        aqui.guardar()
        alla = mod.Sesion(otro, modelo="x")
        alla.usuario("la del otro")
        alla.guardar()

        assert mod.ultima_sesion(tmp_path) == aqui.id
        assert mod.ultima_sesion(otro) == alla.id

    def test_ignora_las_vacias(self, tmp_path, monkeypatch):
        """Una sesión sin turnos no es nada que retomar."""
        from nova.novacode import session as mod
        monkeypatch.setattr(mod, "_carpeta_sesiones", lambda: tmp_path)

        con_algo = mod.Sesion(tmp_path, modelo="x")
        con_algo.usuario("algo")
        con_algo.guardar()
        mod.Sesion(tmp_path, modelo="x").guardar()      # vacía, más reciente

        assert mod.ultima_sesion(tmp_path) == con_algo.id

    def test_sin_sesiones_devuelve_vacio(self, tmp_path, monkeypatch):
        from nova.novacode import session as mod
        monkeypatch.setattr(mod, "_carpeta_sesiones", lambda: tmp_path)
        assert mod.ultima_sesion(tmp_path) == ""
