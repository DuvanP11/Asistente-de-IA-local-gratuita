"""
Tests del módulo Designer.

Prioridad, y es deliberada: lo primero que se prueba es que **Flux sigue
siendo Flux** con el módulo dentro. Después, lo que se puede verificar sin
Blender ni Stable Diffusion — parser, rutas, proyectos, cola. Lo que necesita
Blender se salta solo si no está instalado, para que la suite siga siendo
ejecutable en cualquier equipo.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest


# ══════════════════════════════════════════════════════════════════════
#  Regresión: el Designer no puede haber cambiado lo que ya existía
# ══════════════════════════════════════════════════════════════════════

class TestNoRompeNada:

    def test_las_tools_originales_siguen_ahi(self, temp_home):
        """Las 9 tools modulares previas no pueden haber desaparecido."""
        from nova.api.tools import NOVA_TOOL_NAMES

        de_siempre = {"nova_recall", "nova_note", "nova_shell", "nova_code",
                      "nova_browser", "nova_report", "nova_credential",
                      "nova_status", "nova_vision"}
        assert de_siempre <= NOVA_TOOL_NAMES

    def test_las_tools_de_diseno_no_chocan(self, temp_home):
        from nova.api.tools import NOVA_TOOL_DECLARATIONS

        nombres = [d["name"] for d in NOVA_TOOL_DECLARATIONS]
        assert len(nombres) == len(set(nombres)), "hay tools duplicadas"

    def test_toda_tool_tiene_esquema_valido(self, temp_home):
        """Un esquema mal formado tumba la conexión Live entera."""
        from nova.api.tools import NOVA_TOOL_DECLARATIONS

        for declaracion in NOVA_TOOL_DECLARATIONS:
            assert declaracion["name"].startswith("nova_")
            assert declaracion["description"]
            parametros = declaracion["parameters"]
            assert parametros["type"] == "OBJECT"
            for requerido in parametros.get("required", []):
                assert requerido in parametros["properties"], (
                    f"{declaracion['name']}: '{requerido}' es obligatorio "
                    f"pero no está declarado")

    def test_la_fachada_de_nova_sigue_teniendo_lo_de_antes(self, temp_home):
        from nova.api.facade import get_nova

        nova = get_nova()
        for atributo in ("brain", "state", "session", "db", "semantic",
                         "computer", "credentials", "code", "reports",
                         "vision", "camera", "designer"):
            assert hasattr(nova, atributo)

    def test_migracion_v5_no_toca_las_tablas_previas(self, db):
        """Las tablas de las versiones 1-4 siguen existiendo y vacías."""
        assert db.current_version() >= 5
        for tabla in ("kv_state", "sessions", "messages", "checkpoints",
                      "tasks", "temp_files", "semantic_memory", "face_people"):
            db.query(f"SELECT COUNT(*) AS c FROM {tabla}")

    def test_designer_desactivado_no_estorba(self, temp_home, monkeypatch):
        """Con ENABLE_DESIGNER=false, las tools responden sin reventar."""
        monkeypatch.setattr(temp_home, "enable_designer", False)
        from nova.designer.tools import execute_designer_tool

        respuesta = execute_designer_tool("nova_design", {"action": "concept",
                                                          "brief": "una silla"})
        assert "desactivado" in respuesta.lower()


# ══════════════════════════════════════════════════════════════════════
#  Etapa 7 — rutas y seguridad
# ══════════════════════════════════════════════════════════════════════

class TestRutas:

    def test_slugify_quita_acentos_y_barras(self, temp_home):
        from nova.designer.paths import slugify

        assert slugify("Lámpara Minimalista") == "lampara-minimalista"
        assert "/" not in slugify("../../etc/passwd")
        assert slugify("") == "sin-nombre"

    def test_output_path_no_se_escapa_del_workspace(self, temp_home):
        from nova.designer import paths

        destino = paths.output_path("concepts", "../../.ssh/id_rsa", ".png")
        assert paths.is_inside_workspace(destino)
        assert ".ssh" not in str(destino.parent)

    def test_output_path_no_sobrescribe_en_silencio(self, temp_home):
        from nova.designer import paths

        primero = paths.output_path("concepts", "silla", ".png")
        primero.write_bytes(b"uno")
        segundo = paths.output_path("concepts", "silla", ".png")

        assert primero != segundo
        assert primero.read_bytes() == b"uno", "se sobrescribió el original"

    def test_sobrescribir_sin_canal_de_confirmacion_se_niega(self, temp_home):
        """Sin quien confirme, la respuesta segura es numerar, no pisar."""
        from nova.designer import paths

        paths.set_confirm_callback(None)
        primero = paths.output_path("concepts", "mesa", ".png")
        primero.write_bytes(b"original")
        segundo = paths.output_path("concepts", "mesa", ".png", overwrite=True)
        assert segundo != primero
        assert primero.read_bytes() == b"original"

    def test_export_path_rechaza_zonas_del_sistema(self, temp_home):
        from nova.designer import paths
        from nova.security import SecurityError

        with pytest.raises(SecurityError):
            paths.export_path("/System/Library/pieza.stl")

    def test_input_path_exige_que_exista(self, temp_home):
        from nova.designer import paths
        from nova.security import SecurityError

        with pytest.raises(SecurityError):
            paths.input_path(temp_home.base_dir / "no-existe.png")


# ══════════════════════════════════════════════════════════════════════
#  Etapa 3 y 10 — el parser de órdenes habladas
# ══════════════════════════════════════════════════════════════════════

class TestComandos:

    # Cada orden del pliego, con la acción que debe producir.
    ORDENES = [
        ("gira 30 grados", "camera_orbit"),
        ("gira hacia la derecha", "camera_orbit"),
        ("gira hacia arriba", "camera_orbit"),
        ("zoom x2", "camera_zoom"),
        ("acércame la parte inferior", "camera_focus"),
        ("aléjate", "camera_zoom"),
        ("vista frontal", "camera_view"),
        ("vista lateral", "camera_view"),
        ("vista superior", "camera_view"),
        ("centrar objeto", "camera_frame"),
        ("escala 10%", "object_scale"),
        ("aumenta el grosor a 3 mm", "object_thickness"),
        ("redondea los bordes", "object_bevel"),
        ("duplica la pieza", "object_duplicate"),
        ("oculta esta pieza", "object_hide"),
        ("muestra todas las piezas", "object_show_all"),
        ("separa las piezas", "object_separate"),
        ("crea vista explotada", "explode_view"),
        ("aluminio negro", "material_set"),
        ("plástico mate", "material_set"),
        ("madera oscura", "material_set"),
        ("vidrio", "material_set"),
        ("cambia el color a rojo", "material_set"),
        ("render rápido", "render"),
        ("render realista", "render"),
        ("iluminación cálida", "lighting_set"),
        ("fondo transparente", "render"),
        ("exporta PNG 4K", "render"),
        ("exporta STL", "export"),
        ("exporta OBJ", "export"),
        ("exporta GLB", "export"),
    ]

    @pytest.mark.parametrize("frase,accion", ORDENES)
    def test_ordenes_del_pliego(self, frase, accion):
        from nova.designer.blender_bridge.commands import parse

        orden = parse(frase)
        assert orden is not None, f"no se reconoció: {frase!r}"
        assert orden.action == accion, f"{frase!r} → {orden.action}, esperaba {accion}"

    def test_los_numeros_se_respetan(self):
        from nova.designer.blender_bridge.commands import parse

        assert parse("gira 45 grados").params["yaw"] == -45.0
        assert parse("zoom x3").params["factor"] == 3.0
        assert parse("grosor a 2,5 mm").params["mm"] == 2.5
        assert parse("escala al 50%").params["factor"] == 0.5

    def test_los_acentos_dan_igual(self):
        from nova.designer.blender_bridge.commands import parse

        assert parse("gíralo 90 grados").action == "camera_orbit"
        assert parse("giralo 90 grados").action == "camera_orbit"

    def test_lo_que_no_se_entiende_no_se_inventa(self):
        """Preferimos «no te entiendo» a ejecutar algo que nadie pidió."""
        from nova.designer.blender_bridge.commands import parse

        for frase in ("hazme un sándwich", "qué hora es", "", "   ",
                      "cuéntame un chiste"):
            assert parse(frase) is None, f"inventó una orden para {frase!r}"

    def test_arriba_y_abajo_no_se_confunden(self):
        from nova.designer.blender_bridge.commands import parse

        assert parse("gira hacia arriba").params["pitch"] > 0
        assert parse("gira hacia abajo").params["pitch"] < 0

    def test_el_catalogo_esta_sincronizado(self):
        """Todo material que el parser reconoce, Blender lo sabe aplicar."""
        from nova.designer.blender_bridge.catalog import (
            MATERIAL_NAMES, COLOR_NAMES, resolve_material)

        for nombre in MATERIAL_NAMES + COLOR_NAMES:
            clave, ajustes = resolve_material(nombre)
            assert ajustes is not None, f"«{nombre}» no resuelve a un material"
            assert "base_color" in ajustes

    def test_las_ordenes_de_material_resuelven(self):
        from nova.designer.blender_bridge.commands import parse
        from nova.designer.blender_bridge.catalog import resolve_material

        for frase in ("aluminio negro", "plástico mate", "madera oscura",
                      "vidrio", "cambia el color a rojo"):
            orden = parse(frase)
            _, ajustes = resolve_material(orden.params["material"])
            assert ajustes is not None, f"{frase!r} pide un material inexistente"


# ══════════════════════════════════════════════════════════════════════
#  Etapa 5 — proyectos que sobreviven
# ══════════════════════════════════════════════════════════════════════

class TestProyectos:

    def test_crear_y_recuperar(self, temp_home):
        from nova.designer.history import get_store

        store = get_store()
        proyecto = store.create("soporte persianas", brief="un soporte")
        assert store.get(proyecto.id).name == "soporte persianas"
        assert store.current().id == proyecto.id

    def test_los_conceptos_se_numeran_como_los_dice_el_usuario(self, temp_home):
        from nova.designer.history import get_store

        proyecto = get_store().create("lámpara")
        for indice in range(1, 5):
            proyecto.add_asset("concept", f"/tmp/c{indice}.png",
                               label=f"concepto {indice}", position=indice)

        elegido = proyecto.select_concept(3)
        assert elegido is not None
        assert elegido.label == "concepto 3"
        assert proyecto.selected_concept.endswith("c3.png")

    def test_elegir_un_concepto_que_no_existe_devuelve_none(self, temp_home):
        from nova.designer.history import get_store

        proyecto = get_store().create("lámpara")
        proyecto.add_asset("concept", "/tmp/c1.png", label="concepto 1",
                           position=1)
        assert proyecto.select_concept(9) is None

    def test_el_estado_de_escena_se_funde_no_se_reemplaza(self, temp_home):
        """Girar la cámara no puede borrar el material que se puso antes."""
        from nova.designer.history import get_store

        store = get_store()
        proyecto = store.create("pieza")
        proyecto.update_scene(material="aluminio negro")
        proyecto.update_scene(camera={"azimuth": 45})

        recargado = store.get(proyecto.id)
        assert recargado.scene_state["material"] == "aluminio negro"
        assert recargado.scene_state["camera"]["azimuth"] == 45

    def test_las_operaciones_quedan_registradas(self, temp_home):
        from nova.designer.history import get_store

        proyecto = get_store().create("pieza")
        proyecto.record("gíralo 45 grados", "camera_orbit", {"yaw": -45}, True,
                        "girado")
        operaciones = proyecto.operations()
        assert operaciones[-1]["utterance"] == "gíralo 45 grados"
        assert operaciones[-1]["params"]["yaw"] == -45

    def test_un_proyecto_vacio_no_se_ofrece_recuperar(self, temp_home):
        from nova.designer.history import get_store

        store = get_store()
        store.create("proyecto sin nada")
        assert store.recoverable() is None

    def test_un_proyecto_con_trabajo_si_se_ofrece(self, temp_home):
        from nova.designer.history import get_store

        store = get_store()
        proyecto = store.create("con conceptos")
        proyecto.add_asset("concept", "/tmp/c1.png", label="concepto 1",
                           position=1)
        recuperable = store.recoverable()
        assert recuperable is not None and recuperable.id == proyecto.id

    def test_update_solo_acepta_columnas_conocidas(self, temp_home):
        """Los nombres de columna se interpolan en el SQL: lista blanca."""
        from nova.designer.history import get_store

        store = get_store()
        proyecto = store.create("pieza")
        store.update(proyecto.id, **{"name = 'x'; DROP TABLE designer_projects; --": "y"})
        assert store.get(proyecto.id) is not None


# ══════════════════════════════════════════════════════════════════════
#  Etapa 6 — la cola
# ══════════════════════════════════════════════════════════════════════

class TestCola:

    def test_una_tarea_corre_y_devuelve_resultado(self, temp_home):
        from nova.designer.tasks import TaskQueue, DONE

        cola = TaskQueue(workers=1)
        try:
            tarea = cola.submit("test", "sumar", lambda: 2 + 2)
            cola.wait(tarea.id, timeout=10)
            assert tarea.status == DONE
            assert tarea.result == 4
        finally:
            cola.stop(timeout=2)

    def test_un_fallo_no_mata_al_worker(self, temp_home):
        from nova.designer.tasks import TaskQueue, DONE, ERROR

        cola = TaskQueue(workers=1)
        try:
            def _explota():
                raise ValueError("fallo a propósito")

            mala = cola.submit("test", "la que falla", _explota)
            cola.wait(mala.id, timeout=10)
            assert mala.status == ERROR
            assert "fallo a propósito" in mala.error

            buena = cola.submit("test", "la siguiente", lambda: "ok")
            cola.wait(buena.id, timeout=10)
            assert buena.status == DONE, "el worker murió con la tarea anterior"
        finally:
            cola.stop(timeout=2)

    def test_el_progreso_llega_a_quien_lo_acepta(self, temp_home):
        from nova.designer.tasks import TaskQueue

        cola = TaskQueue(workers=1)
        try:
            def _con_progreso(progress=None):
                progress(0.5, "por la mitad")
                return "hecho"

            tarea = cola.submit("test", "con progreso", _con_progreso)
            cola.wait(tarea.id, timeout=10)
            assert tarea.result == "hecho"
        finally:
            cola.stop(timeout=2)

    def test_las_tareas_se_persisten(self, temp_home):
        from nova.designer.tasks import TaskQueue

        cola = TaskQueue(workers=1)
        try:
            tarea = cola.submit("test", "persistida", lambda: "listo")
            cola.wait(tarea.id, timeout=10)

            from nova.persistence.session import get_session_manager
            guardada = get_session_manager().get_task(tarea.id)
            assert guardada is not None
            assert guardada["status"] == "done"
        finally:
            cola.stop(timeout=2)

    def test_se_persiste_antes_de_despertar_a_quien_espera(self, temp_home):
        """`wait()` no puede retornar antes de que la tarea esté guardada.

        Al revés era una carrera: quien esperaba una tarea y consultaba su
        estado guardado podía leer el anterior. Se manifestaba como un test
        intermitente, y era un fallo de verdad.
        """
        from nova.designer.tasks import TaskQueue
        from nova.persistence.session import get_session_manager

        cola = TaskQueue(workers=1)
        try:
            for i in range(15):
                tarea = cola.submit("test", f"carrera {i}", lambda: "listo")
                assert cola.wait(tarea.id, timeout=10) is not None
                guardada = get_session_manager().get_task(tarea.id)
                assert guardada is not None, \
                    f"la vuelta {i} despertó antes de persistir"
                assert guardada["status"] == "done"
        finally:
            cola.stop(timeout=2)

    def test_cancelar_solo_afecta_a_lo_que_no_empezo(self, temp_home):
        from nova.designer.tasks import TaskQueue, CANCELED

        cola = TaskQueue(workers=1)
        try:
            lenta = cola.submit("test", "lenta", lambda: time.sleep(0.6))
            siguiente = cola.submit("test", "en cola", lambda: "no debería")
            assert cola.cancel(siguiente.id) is True
            assert siguiente.status == CANCELED
            cola.wait(lenta.id, timeout=10)
        finally:
            cola.stop(timeout=3)


# ══════════════════════════════════════════════════════════════════════
#  Fachada y tools, sin depender de backends externos
# ══════════════════════════════════════════════════════════════════════

class TestFachada:

    def test_status_no_lanza_aunque_no_haya_nada_instalado(self, temp_home):
        from nova.designer import get_designer

        estado = get_designer().status()
        assert "enabled" in estado and "queue" in estado

    def test_doctor_devuelve_texto_legible(self, temp_home):
        from nova.designer import get_designer

        texto = get_designer().doctor()
        assert "DESIGNER" in texto
        assert "etapa 1" in texto

    def test_una_orden_sin_proyecto_no_revienta(self, temp_home):
        from nova.designer import get_designer

        respuesta = get_designer().command("gira 30 grados")
        assert respuesta["ok"] is False
        assert "say" in respuesta

    def test_una_orden_incomprensible_ofrece_el_vocabulario(self, temp_home):
        from nova.designer import get_designer

        respuesta = get_designer().command("hazme un sándwich")
        assert respuesta.get("unparsed") is True
        assert "gira" in respuesta["say"]

    def test_las_tools_devuelven_texto_siempre(self, temp_home):
        from nova.designer.tools import execute_designer_tool

        for nombre, argumentos in (
            ("nova_design", {"action": "status"}),
            ("nova_design", {"action": "tasks"}),
            ("nova_design", {"action": "concept"}),          # sin brief
            ("nova_design", {"action": "inventada"}),
            ("nova_model3d", {"action": "export"}),          # sin proyecto
            ("nova_blender", {}),                            # sin comando
            ("nova_blender", {"command": "hazme un sándwich"}),
        ):
            respuesta = execute_designer_tool(nombre, argumentos)
            assert isinstance(respuesta, str) and respuesta


# ══════════════════════════════════════════════════════════════════════
#  Con Blender de verdad. Se salta si no está instalado.
# ══════════════════════════════════════════════════════════════════════

class TestServidorDeConceptos:
    """El servidor vive en otro proceso: hay que poder pararlo desde fuera."""

    def test_sin_servidor_no_hay_pid_huerfano(self, temp_home):
        from nova.designer.concept import service
        assert service._orphan_pid() is None

    def test_parar_sin_haber_arrancado_no_falla(self, temp_home):
        from nova.designer.concept import service
        assert service.stop_server()["ok"] is True

    def test_un_pid_muerto_no_se_confunde_con_uno_vivo(self, temp_home):
        """Si el proceso ya no existe, el archivo de pid no debe engañar."""
        import json
        from nova.designer.concept import service

        archivo = service._pid_file()
        archivo.parent.mkdir(parents=True, exist_ok=True)
        # PID imposible: por encima del máximo del sistema.
        archivo.write_text(json.dumps(
            {"pid": 999999, "port": temp_home.designer_sd_port,
             "started_at": 0}), encoding="utf-8")
        assert service._orphan_pid() is None

    def test_un_pid_de_otro_puerto_se_ignora(self, temp_home):
        import json
        import os
        from nova.designer.concept import service

        archivo = service._pid_file()
        archivo.parent.mkdir(parents=True, exist_ok=True)
        archivo.write_text(json.dumps(
            {"pid": os.getpid(), "port": temp_home.designer_sd_port + 99,
             "started_at": 0}), encoding="utf-8")
        assert service._orphan_pid() is None


def _hay_blender() -> bool:
    from shutil import which
    return (Path("/Applications/Blender.app/Contents/MacOS/Blender").exists()
            or which("blender") is not None)


@pytest.mark.skipif(not _hay_blender(), reason="Blender no está instalado")
class TestBlenderReal:

    @pytest.fixture
    def bridge(self, temp_home):
        from nova.designer.blender_bridge import get_bridge
        import nova.designer.blender_bridge.client as modulo

        modulo._bridge = None          # puente nuevo para este test
        puente = get_bridge()
        # Puerto propio: no pisar un Blender que el usuario tenga abierto.
        object.__setattr__(temp_home, "blender_port", 8791)
        puente.start(headless=True, wait=120)
        yield puente
        puente.stop(force=True)

    def test_arranca_y_responde(self, bridge):
        respuesta = bridge.send("ping", {})
        assert respuesta["ok"] and "blender" in respuesta

    def test_rechaza_una_accion_desconocida(self, bridge):
        import requests
        respuesta = requests.post(
            bridge.base_url,
            json={"action": "borra_todo_el_disco", "params": {}},
            headers={"X-Nova-Token": bridge._token}, timeout=30)
        assert respuesta.status_code == 400
        assert "desconocida" in respuesta.json()["error"]

    def test_sin_token_no_se_entra(self, bridge):
        import requests
        respuesta = requests.post(bridge.base_url,
                                  json={"action": "ping", "params": {}},
                                  timeout=30)
        assert respuesta.status_code == 401

    def test_no_escribe_fuera_de_las_carpetas_permitidas(self, bridge):
        respuesta = bridge.send("export",
                                {"format": "stl", "path": "/System/pieza.stl"},
                                timeout=60)
        assert respuesta["ok"] is False
        assert "protegida" in respuesta["error"] or "permitidas" in respuesta["error"]

    def test_la_camara_gira_de_forma_acumulativa(self, bridge):
        bridge.send("camera_view", {"view": "frontal"})
        inicial = bridge.send("camera_orbit", {"yaw": 0})["camera"]["azimuth"]
        bridge.send("camera_orbit", {"yaw": 30})
        final = bridge.send("camera_orbit", {"yaw": 30})["camera"]["azimuth"]
        assert round((final - inicial) % 360) == 60

    def test_el_zoom_acerca_de_verdad(self, bridge):
        antes = bridge.send("camera_frame", {})["camera"]["distance"]
        despues = bridge.send("camera_zoom", {"factor": 2})["camera"]["distance"]
        assert despues == pytest.approx(antes / 2, rel=0.01)
