"""Pruebas aisladas de las herramientas locales de hora y clima."""

from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest


class _Respuesta:
    def __init__(self, cuerpo: bytes, status: int = 200):
        self.cuerpo = cuerpo
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limite=-1):
        return self.cuerpo[:limite] if limite >= 0 else self.cuerpo


def _clima():
    return {
        "current_condition": [{
            "temp_C": "18",
            "FeelsLikeC": "17",
            "weatherDesc": [{"value": "Parcialmente nublado"}],
            "humidity": "72",
            "windspeedKmph": "11",
        }],
        "nearest_area": [{
            "areaName": [{"value": "Bogotá"}],
            "country": [{"value": "Colombia"}],
        }],
    }


def test_hora_y_clima_se_exponen_automaticamente_sin_permiso():
    from nova.novacode import tools

    catalogo = tools.catalogo()
    assert catalogo["hora"].muta is False
    assert catalogo["clima"].muta is False
    prompt = tools.prompt_de_herramientas()
    assert "hora()" in prompt
    assert "clima(ubicacion)" in prompt
    assert "[pide permiso]" not in prompt.split("hora()", 1)[1].split("\n", 1)[0]


def test_hora_devuelve_fecha_hora_y_zona_horaria(monkeypatch):
    from nova.novacode import tools

    class RelojFijo:
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return datetime(2026, 11, 2, 14, 5, 6, tzinfo=timezone(timedelta(hours=-5)))

    monkeypatch.setattr(tools, "datetime", RelojFijo)
    resultado = tools._hora()
    assert resultado.ok
    assert "2026-11-02 14:05:06" in resultado.salida
    assert "UTC-05:00" in resultado.salida
    assert "Zona horaria:" in resultado.salida


def test_clima_solicita_ubicacion_explicita(monkeypatch):
    from nova.novacode import tools

    llamada = False

    def no_deberia_llamarse(*args, **kwargs):
        nonlocal llamada
        llamada = True

    monkeypatch.setattr(tools.urllib.request, "urlopen", no_deberia_llamarse)
    resultado = tools._clima("")
    assert not resultado.ok
    assert "ciudad y país" in resultado.salida
    assert not llamada


def test_clima_consulta_url_fija_y_formatea_respuesta(monkeypatch):
    from nova.novacode import tools

    urls = []

    def abrir(url, timeout):
        urls.append((url, timeout))
        return _Respuesta(json.dumps(_clima()).encode())

    monkeypatch.setattr(tools, "_clima_urlopen", abrir)
    resultado = tools._clima("Bogotá, Colombia")
    assert resultado.ok
    assert "18 °C" in resultado.salida
    assert "Parcialmente nublado" in resultado.salida
    assert "Bogotá, Colombia" in resultado.salida
    assert urls[0][0].startswith("https://wttr.in/Bogot%C3%A1%2C%20Colombia?")
    assert urls[0][1] <= 5


@pytest.mark.parametrize("excepcion, texto", [
    (URLError("no se pudo resolver el host"), "DNS o red"),
    (TimeoutError("tardó demasiado"), "tiempo de espera"),
])
def test_clima_maneja_fallos_de_red(monkeypatch, excepcion, texto):
    from nova.novacode import tools

    def fallar(*args, **kwargs):
        raise excepcion

    monkeypatch.setattr(tools, "_clima_urlopen", fallar)
    resultado = tools._clima("Cali, Colombia")
    assert not resultado.ok
    assert texto in resultado.salida


def test_clima_maneja_http_y_json_invalido(monkeypatch):
    from nova.novacode import tools

    http = HTTPError("https://wttr.in", 503, "no disponible", {}, None)
    monkeypatch.setattr(tools, "_clima_urlopen", lambda *a, **k: (_ for _ in ()).throw(http))
    resultado = tools._clima("Medellín, Colombia")
    assert not resultado.ok and "HTTP 503" in resultado.salida

    monkeypatch.setattr(tools, "_clima_urlopen",
                        lambda *a, **k: _Respuesta(b"no es json"))
    resultado = tools._clima("Medellín, Colombia")
    assert not resultado.ok and "JSON" in resultado.salida


def test_clima_rechaza_respuesta_incompleta_y_ubicacion_insegura(monkeypatch):
    from nova.novacode import tools

    monkeypatch.setattr(tools, "_clima_urlopen",
                        lambda *a, **k: _Respuesta(b'{"current_condition": []}'))
    resultado = tools._clima("Pasto, Colombia")
    assert not resultado.ok and "estructura" in resultado.salida

    resultado = tools._clima("Bogotá\nHost: evil.example")
    assert not resultado.ok and "ubicación" in resultado.salida


def test_clima_limita_el_tamano_de_la_respuesta(monkeypatch):
    from nova.novacode import tools

    cuerpo = b"x" * (tools._CLIMA_MAX_BYTES + 1)
    monkeypatch.setattr(tools, "_clima_urlopen",
                        lambda *a, **k: _Respuesta(cuerpo))
    resultado = tools._clima("Armenia, Colombia")
    assert not resultado.ok and "demasiado grande" in resultado.salida


def test_clima_bloquea_redireccion_fuera_de_wttr_in():
    from nova.novacode import tools

    handler = tools._WttrRedirectHandler()
    request = Request("https://wttr.in/Bogota?format=j1")
    assert handler.redirect_request(
        request, None, 302, "redir", {}, "https://evil.example/robar",
    ) is None
    assert handler.redirect_request(
        request, None, 302, "redir", {}, "https://wttr.in/Bogota?format=j1",
    ) is not None


def test_clima_aplica_deadline_total_a_lectura(monkeypatch):
    from nova.novacode import tools
    monkeypatch.setattr(tools, "_CLIMA_DEADLINE", 0.01)

    class RespuestaLenta(_Respuesta):
        def read(self, limite=-1):
            import time
            time.sleep(tools._CLIMA_DEADLINE * 2)
            return super().read(limite)

    monkeypatch.setattr(tools, "_clima_urlopen", lambda *a, **k: RespuestaLenta(b"{}"))
    resultado = tools._clima("Cali, Colombia")
    assert not resultado.ok and "tiempo de espera" in resultado.salida


@pytest.mark.parametrize("ubicacion", [
    "4.7110, -74.0721",
    "https://evil.example/",
    "10.0.0.1, Colombia",
    "ruta/privada",
    "Calle 123 # 45-67, Bogotá",
])
def test_clima_rechaza_ubicaciones_no_legibles(monkeypatch, ubicacion):
    from nova.novacode import tools

    llamada = False

    def no_deberia_llamarse(*args, **kwargs):
        nonlocal llamada
        llamada = True

    monkeypatch.setattr(tools, "_clima_urlopen", no_deberia_llamarse)
    resultado = tools._clima(ubicacion)
    assert not resultado.ok and "ubicación" in resultado.salida
    assert not llamada


def test_clima_captura_json_anidado_y_no_propaga_recursion(monkeypatch):
    from nova.novacode import tools

    anidado = "[" * 10000 + "0" + "]" * 10000
    monkeypatch.setattr(tools, "_clima_urlopen", lambda *a, **k: _Respuesta(anidado.encode()))
    resultado = tools._clima("Pasto, Colombia")
    assert not resultado.ok and "JSON" in resultado.salida


def test_clima_avisa_que_la_ubicacion_se_envia_a_wttr(monkeypatch):
    from nova.novacode import tools

    monkeypatch.setattr(
        tools, "_clima_urlopen",
        lambda *a, **k: _Respuesta(json.dumps(_clima()).encode()),
    )
    resultado = tools._clima("Bogotá, Colombia")
    assert resultado.ok
    assert "se envía a wttr.in" in resultado.salida
