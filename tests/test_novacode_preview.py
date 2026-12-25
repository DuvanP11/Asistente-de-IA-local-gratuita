"""Pruebas del preview web: local, acotado al proyecto y reversible."""

from __future__ import annotations

import http.client
from pathlib import Path

import pytest


@pytest.fixture
def proyecto_preview(tmp_path: Path):
    from nova.novacode import tools

    (tmp_path / "index.html").write_text("<h1>Flux local</h1>", encoding="utf-8")
    (tmp_path / "privado.txt").write_text("no debe salir", encoding="utf-8")
    tools.usar_proyecto(tmp_path)
    yield tmp_path
    tools._detener_preview()


def _respuesta(resultado, ruta="/"):
    puerto = int(resultado.detalle.rsplit(":", 1)[1].rstrip("/"))
    conexion = http.client.HTTPConnection("localhost", puerto, timeout=2)
    conexion.request("GET", ruta)
    respuesta = conexion.getresponse()
    cuerpo = respuesta.read()
    conexion.close()
    return respuesta.status, cuerpo


def test_preview_rechaza_traversal(proyecto_preview):
    from nova.novacode import tools

    resultado = tools._preview_web("../fuera")
    assert not resultado.ok
    assert "fuera del proyecto" in resultado.salida


def test_preview_se_registra_como_mutante(proyecto_preview):
    from nova.novacode import tools

    herramienta = tools.get("preview")
    assert herramienta is not None and herramienta.muta is True
    assert "preview" in tools.prompt_de_herramientas()


def test_preview_arranca_en_loopback_y_responde(proyecto_preview):
    from nova.novacode import tools

    resultado = tools._preview_web(".", puerto=0)
    assert resultado.ok
    assert resultado.detalle.startswith("http://localhost:")
    assert tools._PREVIEW_SERVER.server_address[0] == "127.0.0.1"
    estado, cuerpo = _respuesta(resultado, "/index.html")
    assert estado == 200
    assert b"Flux local" in cuerpo


def test_preview_de_directorio_no_escapa_por_traversal(proyecto_preview):
    from nova.novacode import tools

    resultado = tools._preview_web(".", puerto=0)
    puerto = int(resultado.detalle.rsplit(":", 1)[1].rstrip("/"))
    conexion = http.client.HTTPConnection("localhost", puerto, timeout=2)
    conexion.request("GET", "/../privado.txt")
    respuesta = conexion.getresponse()
    cuerpo = respuesta.read()
    conexion.close()
    assert respuesta.status == 404
    assert b"no debe salir" not in cuerpo


@pytest.mark.parametrize("nombre", ["interno", "externo"])
def test_preview_rechaza_symlink_en_la_ruta_original(proyecto_preview, nombre):
    from nova.novacode import tools

    externo = proyecto_preview.parent / "secreto.txt"
    externo.write_text("fuera", encoding="utf-8")
    (proyecto_preview / "interno").mkdir()
    enlace = (proyecto_preview / "interno" / "index.html"
              if nombre == "interno" else proyecto_preview / nombre)
    enlace.symlink_to(
        proyecto_preview / "index.html" if nombre == "interno" else externo,
        target_is_directory=False)
    ruta = f"{nombre}/index.html" if nombre == "interno" else nombre
    resultado = tools._preview_web(ruta)
    assert not resultado.ok
    assert "enlaces simbólicos" in resultado.salida


def test_preview_limpia_si_falla_thread_start(proyecto_preview, monkeypatch):
    from nova.novacode import tools

    class ThreadQueFalla:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("inicio simulado")

    monkeypatch.setattr(tools.threading, "Thread", ThreadQueFalla)
    resultado = tools._preview_web(".", puerto=0)
    assert not resultado.ok
    assert "inicio simulado" in resultado.salida
    assert tools._PREVIEW_SERVER is None
    assert tools._PREVIEW_THREAD is None


def test_preview_se_detiene_y_cierra_el_puerto(proyecto_preview):
    from nova.novacode import tools

    iniciado = tools._preview_web("index.html", puerto=0)
    assert iniciado.ok
    detenido = tools._preview_web(accion="detener")
    assert detenido.ok and "detenido" in detenido.salida
    assert tools._PREVIEW_SERVER is None
    puerto = int(iniciado.detalle.rsplit(":", 1)[1].rstrip("/"))
    conexion = http.client.HTTPConnection("localhost", puerto, timeout=1)
    with pytest.raises((ConnectionRefusedError, OSError, TimeoutError)):
        conexion.request("GET", "/")
    conexion.close()
