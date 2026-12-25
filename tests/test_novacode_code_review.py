"""Regresiones del code review de seguridad de FluxCode."""

from __future__ import annotations

import base64
import json
import subprocess

import pytest


def test_skill_command_rechaza_traversal_y_symlink_externo(tmp_path):
    from nova.novacode import commands
    from nova.novacode.agent import Agente

    externo = tmp_path.parent / "skill-externa"
    externo.mkdir()
    (externo / "SKILL.md").write_text("SECRETO", encoding="utf-8")
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "fuera").symlink_to(externo, target_is_directory=True)
    agente = Agente(tmp_path, modelo="prueba")
    agente.config.skills = ["skills/fuera", "../skill-externa"]

    assert not agente.activar_skill("../skill-externa")
    assert not agente.activar_skill("fuera")
    assert "SECRETO" not in agente._skills_prompt()


def test_skill_command_aplica_denegar_antes_de_leer(tmp_path):
    from nova.novacode import commands
    from nova.novacode.agent import Agente

    ruta = tmp_path / "skills" / "privada"
    ruta.mkdir(parents=True)
    (ruta / "SKILL.md").write_text("NO DEBE ENTRAR", encoding="utf-8")
    (tmp_path / "novacode.json").write_text(json.dumps({"permisos": [
        {"accion": "leer", "recurso": "skills/privada/**",
         "efecto": "denegar"}]}), encoding="utf-8")
    agente = Agente(tmp_path, modelo="prueba")
    commands.ejecutar(agente, "/skill privada")
    assert not agente.skills_activas
    assert "NO DEBE ENTRAR" not in agente._skills_prompt()


def test_agente_command_activa_definicion_declarativa(tmp_path):
    from nova.novacode import commands
    from nova.novacode.agent import Agente

    (tmp_path / "novacode.json").write_text(json.dumps({"agentes": {
        "revisor": {"prompt": "REVISA ESTO"}}}), encoding="utf-8")
    agente = Agente(tmp_path, modelo="prueba")
    commands.ejecutar(agente, "/agente revisor")
    assert agente.agente_activo == "revisor"
    assert "REVISA ESTO" in agente._skills_prompt()


def test_git_blame_respeta_filtro_y_returncode(tmp_path, monkeypatch):
    from nova.novacode import tools

    tools.usar_proyecto(tmp_path)
    archivo = tmp_path / "privado.txt"
    archivo.write_text("secreto\n", encoding="utf-8")
    tools.configurar(filtro_lectura=lambda rel: rel != "privado.txt")
    assert not tools._git("blame", ruta="privado.txt").ok

    tools.configurar()
    class Fallo:
        returncode = 128
        stdout = ""
        stderr = "falló"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Fallo())
    assert not tools._git("log").ok


def test_agotar_clientes_activa_reintentos(tmp_path, monkeypatch):
    from nova.novacode.agent import Agente

    agente = Agente(tmp_path, modelo="prueba")
    agente.config.reintentos_turno = 2
    intentos = []

    def stream(*args, **kwargs):
        intentos.append(1)
        raise ConnectionError("ambos proveedores caídos")
        yield  # conserva la función como generador

    monkeypatch.setattr(agente, "_stream", stream)
    with pytest.raises(ConnectionError):
        agente._pensar_con_reintento("sistema")
    assert len(intentos) == 3


def test_patch_rechaza_conteos_rangos_y_solapamientos(tmp_path):
    from nova.novacode import tools

    tools.usar_proyecto(tmp_path)
    ruta = tmp_path / "a.txt"
    ruta.write_text("uno\ndos\ntres\n", encoding="utf-8")
    casos = [
        "@@ -1,9 +1,1 @@\n uno\n",
        "@@ -0,1 +1,1 @@\n uno\n",
        "@@ -2,1 +2,1 @@\n dos\n@@ -2,1 +2,1 @@\n dos\n",
    ]
    for parche in casos:
        antes = ruta.read_bytes()
        assert not tools._patch("a.txt", parche).ok
        assert ruta.read_bytes() == antes


def test_cargar_rechaza_snapshots_peligrosos_y_conserva_validos(tmp_path, monkeypatch):
    from nova.novacode import session

    monkeypatch.setattr(session, "_carpeta_sesiones", lambda: tmp_path)
    raiz = tmp_path / "proyecto"
    raiz.mkdir()
    datos = {"id": "valida", "raiz": str(raiz), "modelo": "m",
             "turnos": [{"rol": "user", "contenido": "hola", "ts": 1.0}],
             "previos": {"archivo.txt": base64.b64encode(b"x").decode()}}
    (tmp_path / "valida.json").write_text(json.dumps(datos), encoding="utf-8")
    assert session.Sesion.cargar("valida").previos == {"archivo.txt": b"x"}

    datos["id"] = "mala"
    datos["previos"] = {"../fuera": None}
    (tmp_path / "mala.json").write_text(json.dumps(datos), encoding="utf-8")
    assert session.Sesion.cargar("mala") is None
