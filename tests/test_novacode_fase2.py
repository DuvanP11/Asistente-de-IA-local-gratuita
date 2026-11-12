"""Pruebas de las capacidades P1/P2 pequeñas de NovaCode."""

from __future__ import annotations

import json


def _llamada(nombre, args):
    from nova.novacode.protocol import Llamada
    return Llamada(nombre, args)


def test_configura_tope_duro_de_vueltas(tmp_path):
    from nova.novacode import config

    (tmp_path / "novacode.json").write_text(
        json.dumps({"limite_vueltas": 17}), encoding="utf-8")
    assert config.cargar(tmp_path).limite_vueltas == 17


def test_print_continua_hasta_el_tope_duro(tmp_path, monkeypatch):
    from nova.novacode.agent import Agente

    a = Agente(tmp_path, modelo="prueba")
    a.config.limite_vueltas = 15
    respuestas = iter(
        f'<tool>{{"name":"listar","args":{{"ruta":"r{i}"}}}}</tool>'
        for i in range(15))
    monkeypatch.setattr(a, "_stream", lambda *args, **kwargs: iter([next(respuestas)]))
    a.turno("continúa", automatico=True)
    assert a.estado.vueltas_totales == 15


def test_reintenta_fallo_de_red_por_turno(tmp_path, monkeypatch):
    from nova.novacode.agent import Agente

    a = Agente(tmp_path, modelo="prueba")
    llamadas = []

    def pensar(_):
        llamadas.append(1)
        if len(llamadas) < 3:
            raise ConnectionError("red caída")
        return "terminado"

    monkeypatch.setattr(a, "_pensar", pensar)
    a.turno("prueba")
    assert len(llamadas) == 3


def test_patch_multi_hunk_es_atomico(tmp_path):
    from nova.novacode import tools

    tools.usar_proyecto(tmp_path)
    ruta = tmp_path / "a.txt"
    ruta.write_text("uno\ndos\ntres\ncuatro\n", encoding="utf-8")
    parche = """--- a/a.txt
+++ b/a.txt
@@ -1,2 +1,2 @@
 uno
-dos
+DOS
@@ -3,2 +3,2 @@
 tres
-cuatro
+CUATRO
"""
    assert tools._patch("a.txt", parche).ok
    assert ruta.read_text() == "uno\nDOS\ntres\nCUATRO\n"

    antes = ruta.read_bytes()
    malo = parche.replace("-cuatro", "-inexistente")
    assert not tools._patch("a.txt", malo).ok
    assert ruta.read_bytes() == antes


def test_revertir_restaura_bytes_previos(tmp_path, monkeypatch):
    from nova.novacode import render
    from nova.novacode.agent import Agente

    a = Agente(tmp_path, modelo="prueba")
    archivo = tmp_path / "bytes.txt"
    original = b"uno\n\xff\ndos\n"
    archivo.write_bytes(original)
    monkeypatch.setattr(render, "pedir_permiso", lambda *args, **kwargs: "s")
    assert a._ejecutar(_llamada("escribir", {"ruta": "bytes.txt", "contenido": "cambio"}))
    assert a.revertir()
    assert archivo.read_bytes() == original


def test_git_log_show_blame_son_solo_lectura(tmp_path):
    from nova.novacode import tools
    import subprocess

    tools.usar_proyecto(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.txt").write_text("hola\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "-qm", "uno"],
                   cwd=tmp_path, check=True)
    assert tools._git("log").ok
    assert tools._git("show", objetivo="HEAD").ok
    assert tools._git("blame", ruta="a.txt").ok


def test_skill_se_carga_solo_si_se_activa(tmp_path):
    from nova.novacode.agent import Agente

    skills = tmp_path / "skills" / "prueba"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("REGLA DE SKILL", encoding="utf-8")
    a = Agente(tmp_path, modelo="prueba")
    a.config.skills = ["skills/prueba"]
    assert "REGLA DE SKILL" not in a._skills_prompt()
    a.activar_skill("prueba")
    assert "REGLA DE SKILL" in a._skills_prompt()


def test_subagente_declarativo_reutiliza_el_prompt(tmp_path):
    from nova.novacode.agent import Agente

    (tmp_path / "novacode.json").write_text(json.dumps({
        "agents": {"revisor": {"prompt": "REVISA SOLO"}}
    }), encoding="utf-8")
    a = Agente(tmp_path, modelo="prueba")
    a.agente_activo = "revisor"
    assert "REVISA SOLO" in a._skills_prompt()
