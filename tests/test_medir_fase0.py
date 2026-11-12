import importlib.util
from pathlib import Path


RUTA = Path(__file__).parents[1] / "scripts" / "medir_fase0.py"
SPEC = importlib.util.spec_from_file_location("medir_fase0", RUTA)
medir = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(medir)


def test_resolver_modelo_acepta_alias_latest():
    assert medir.resolver_modelo(["llama3.1:latest"], "llama3.1") == "llama3.1:latest"


def test_parser_modelo_rechaza_respuesta_sin_llamada():
    assert medir.parser_correcto("No puedo ayudar con eso.") is False


def test_parser_modelos_marca_embedding_no_aplicable():
    class Nunca:
        def post(self, *args, **kwargs):
            raise AssertionError("un embedding no debe generar")

    resultado = medir.medir_parser_modelos(Nunca(), ["nomic-embed-text:latest"], 1)
    assert resultado["modelos"]["nomic-embed-text"]["estado"] == "no_aplicable"


def test_consultar_tags_conserva_error_verificable():
    class Fallo:
        def get(self, *args, **kwargs):
            raise ConnectionError("servidor apagado")

    resultado = medir.consultar_tags(Fallo(), 1)
    assert resultado["disponible"] is False
    assert "servidor apagado" in resultado["error"]
