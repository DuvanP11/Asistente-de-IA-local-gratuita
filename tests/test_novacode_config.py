"""Configuración declarativa de FluxCode: mezcla por capas y validación.

Ninguna prueba toca el `~/.config` real: `Path.home()` se redirige a un
directorio temporal y cada archivo se escribe dentro de `tmp_path`. Tampoco
hay red ni modelo de por medio; esto es solo lectura de JSON y reglas de
tipos.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from nova.novacode import config


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Un HOME y un proyecto desechables, con las rutas ya calculadas."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    # `expanduser` usa HOME en POSIX, no Path.home(); las dos cosas deben
    # apuntar al mismo sitio para que las pruebas de `~` sean honestas.
    monkeypatch.setenv("HOME", str(home))

    proyecto = tmp_path / "proyecto"
    proyecto.mkdir()
    return SimpleNamespace(
        home=home,
        proyecto=proyecto,
        global_=home / ".config" / "novacode" / "config.json",
        proyecto_json=proyecto / "novacode.json",
    )


def escribir(ruta: Path, datos) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def test_sin_archivos_devuelve_defaults(entorno):
    cfg = config.cargar(entorno.proyecto)

    assert cfg == config.Config()
    assert cfg.modelo == ""
    assert cfg.auto is False
    assert cfg.permisos == []
    assert cfg.instrucciones == []
    assert cfg.compactacion_auto is True
    assert cfg.compactacion_keep == 4
    assert cfg.max_salida == 12000
    assert cfg.comandos == {}
    assert cfg.avisos == []


def test_solo_global_se_hereda(entorno):
    escribir(entorno.global_, {"modelo": "llama3.1", "auto": True})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.modelo == "llama3.1"
    assert cfg.auto is True
    assert cfg.avisos == []


def test_un_proyecto_sobrescribe_la_global(entorno):
    escribir(entorno.global_, {"modelo": "llama3.1"})
    escribir(entorno.proyecto_json, {"modelo": "qwen2.5-coder:7b"})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.modelo == "qwen2.5-coder:7b"


def test_solo_proyecto(entorno):
    escribir(entorno.proyecto_json, {"max_salida": 800})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.max_salida == 800
    assert cfg.modelo == ""          # el resto sigue en default


def test_auto_del_proyecto_no_quita_confirmaciones(entorno):
    """Un repo clonado no puede apagar las confirmaciones: `auto` solo vale
    desde la config global (o desde `--auto` en la línea de comandos)."""
    escribir(entorno.proyecto_json, {"auto": True})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.auto is False
    assert any("auto" in a and "ignorado" in a for a in cfg.avisos)


def test_merge_de_tres_niveles_clave_por_clave(entorno):
    escribir(entorno.global_, {
        "modelo": "global",
        "auto": True,
        "compactacion": {"auto": False, "keep": 7},
    })
    escribir(entorno.proyecto_json, {
        "modelo": "proyecto",
        "compactacion": {"keep": 2},
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.modelo == "proyecto"          # proyecto gana
    assert cfg.auto is True                  # global gana sobre el default
    assert cfg.compactacion_auto is False    # global gana sobre el default
    assert cfg.compactacion_keep == 2        # proyecto gana dentro del anidado
    assert cfg.max_salida == 12000           # nadie lo tocó: default


@pytest.mark.parametrize("cual", ["global", "proyecto"])
def test_json_roto_menciona_la_ruta(entorno, cual):
    ruta = entorno.global_ if cual == "global" else entorno.proyecto_json
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text('{"auto": tru', encoding="utf-8")

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert str(ruta) in mensaje
    assert "JSON inválido" in mensaje
    assert "línea" in mensaje and "columna" in mensaje


def test_una_lista_en_la_raiz_es_invalida(entorno):
    escribir(entorno.proyecto_json, [{"auto": True}])

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    assert "objeto JSON" in str(excinfo.value)
    assert str(entorno.proyecto_json) in str(excinfo.value)


def test_clave_desconocida_avisa_pero_no_falla(entorno):
    escribir(entorno.global_, {"auto": True, "foo": 1})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.auto is True
    assert cfg.avisos == [
        f"clave desconocida en {entorno.global_}: 'foo' (ignorada)"]


def test_clave_desconocida_dentro_de_un_bloque_anidado(entorno):
    escribir(entorno.proyecto_json, {"compactacion": {"keep": 3, "raro": 1}})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.compactacion_keep == 3
    assert cfg.avisos == [
        f"clave desconocida en {entorno.proyecto_json}: "
        f"'compactacion.raro' (ignorada)"]


def test_archivo_ilegible_avisa_y_sigue(entorno):
    # Un directorio con el nombre del archivo provoca un OSError al leerlo sin
    # depender de permisos, que en macOS cambian según el usuario que corre.
    entorno.global_.mkdir(parents=True)
    escribir(entorno.proyecto_json, {"max_salida": 800})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.max_salida == 800
    assert len(cfg.avisos) == 1
    assert cfg.avisos[0].startswith(f"no pude leer {entorno.global_}:")


@pytest.mark.parametrize(
    ("datos", "clave", "valor", "tipo"),
    [
        ({"auto": "si"}, "auto", "'si'", "booleano"),
        ({"compactacion_keep": -3}, "compactacion_keep", "-3", "entero"),
        ({"modelo": 42}, "modelo", "42", "str"),
    ],
)
def test_tipo_invalido_falla_con_clave_valor_y_tipo(
        entorno, datos, clave, valor, tipo):
    escribir(entorno.proyecto_json, datos)

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert f"«{clave}»" in mensaje
    assert valor in mensaje
    assert tipo in mensaje
    assert str(entorno.proyecto_json) in mensaje


def test_tipo_invalido_dentro_de_un_bloque_anidado(entorno):
    escribir(entorno.proyecto_json, {"compactacion": {"keep": -1}})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert "«compactacion.keep»" in mensaje
    assert "-1" in mensaje


def test_formato_anidado_de_compactacion_y_tool_output(entorno):
    escribir(entorno.proyecto_json, {
        "compaction": {"auto": False, "keep": 2},
        "tool_output": {"max_chars": 500},
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.compactacion_auto is False
    assert cfg.compactacion_keep == 2
    assert cfg.max_salida == 500
    assert cfg.avisos == []


def test_formato_plano_de_compactacion_y_max_salida(entorno):
    escribir(entorno.proyecto_json, {
        "compactacion_auto": False,
        "compactacion_keep": 0,
        "max_salida": 1,
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.compactacion_auto is False
    assert cfg.compactacion_keep == 0
    assert cfg.max_salida == 1


def test_la_clave_plana_gana_sobre_la_anidada(entorno):
    escribir(entorno.proyecto_json, {
        "compactacion": {"auto": False, "keep": 9},
        "compactacion_keep": 1,
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.compactacion_auto is False
    assert cfg.compactacion_keep == 1


def test_instrucciones_expanden_home_pero_no_urls(entorno, monkeypatch):
    monkeypatch.setenv("SUB", "proyectos")
    escribir(entorno.global_, {
        "instructions": [
            "~/AGENTS.md",
            "https://ejemplo.com/AGENTS.md",
            "~/$SUB/AGENTS.md",
        ],
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.instrucciones == [
        str(entorno.home / "AGENTS.md"),
        "https://ejemplo.com/AGENTS.md",
        str(entorno.home / "proyectos" / "AGENTS.md"),
    ]


def test_instruccion_vacia_es_invalida(entorno):
    escribir(entorno.proyecto_json, {"instrucciones": ["~/AGENTS.md", "  "]})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert "«instrucciones»" in mensaje
    assert "elemento 1" in mensaje


def test_alias_en_ingles_model_y_permissions(entorno):
    reglas = [{"action": "edit", "resource": "docs/**", "effect": "allow"}]
    escribir(entorno.proyecto_json, {
        "model": "qwen2.5-coder:7b",
        "permissions": reglas,
    })

    cfg = config.cargar(entorno.proyecto)

    assert cfg.modelo == "qwen2.5-coder:7b"
    assert cfg.permisos == reglas


def test_permisos_se_guardan_tal_cual(entorno):
    reglas = [
        {"action": "read", "resource": "**", "effect": "allow"},
        {"action": "run", "resource": "pytest *", "effect": "ask"},
    ]
    escribir(entorno.global_, {"permisos": reglas})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.permisos == reglas
    assert cfg.avisos == []


def test_permisos_que_no_son_lista_son_invalidos(entorno):
    escribir(entorno.proyecto_json, {"permisos": {"action": "read"}})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    assert "«permisos»" in str(excinfo.value)
    assert "lista de objetos" in str(excinfo.value)


def test_permisos_con_elemento_que_no_es_objeto_son_invalidos(entorno):
    escribir(entorno.proyecto_json, {"permisos": [{"action": "read"}, 5]})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert "«permisos»" in mensaje
    assert "elemento 1" in mensaje


def test_comandos_deben_ser_objeto_de_texto(entorno):
    escribir(entorno.proyecto_json, {"commands": {"probar": "corre pytest"}})

    cfg = config.cargar(entorno.proyecto)

    assert cfg.comandos == {"probar": "corre pytest"}


def test_comando_con_instruccion_que_no_es_texto_es_invalido(entorno):
    escribir(entorno.proyecto_json, {"comandos": {"probar": 42}})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    mensaje = str(excinfo.value)
    assert "«comandos»" in mensaje
    assert "probar" in mensaje
    assert "42" in mensaje


def test_tool_output_que_no_es_objeto_es_invalido(entorno):
    escribir(entorno.proyecto_json, {"tool_output": 500})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    assert "«tool_output»" in str(excinfo.value)
    assert "objeto" in str(excinfo.value)


def test_max_salida_cero_es_invalido(entorno):
    escribir(entorno.proyecto_json, {"max_salida": 0})

    with pytest.raises(config.ConfigInvalida) as excinfo:
        config.cargar(entorno.proyecto)

    assert "«max_salida»" in str(excinfo.value)
    assert "0" in str(excinfo.value)


def test_las_dos_formas_de_permisos_se_suman(entorno):
    """`permisos` y `permissions` en el mismo archivo: antes se pisaban."""
    escribir(entorno.proyecto_json, {
        "permisos": [{"accion": "editar", "recurso": "docs/**",
                      "efecto": "denegar"}],
        "permissions": [{"action": "leer", "resource": "**", "effect": "deny"}],
    })

    cargada = config.cargar(entorno.proyecto)

    assert len(cargada.permisos) == 2


def test_comandos_se_suman_entre_capas(entorno):
    escribir(entorno.global_, {"comandos": {"desplegar": "publica en prod"}})
    escribir(entorno.proyecto_json, {"commands": {"probar": "corre pytest"}})

    cargada = config.cargar(entorno.proyecto)

    assert cargada.comandos == {"desplegar": "publica en prod",
                                "probar": "corre pytest"}


def test_agregar_regla_guarda_la_forma_normalizada(entorno):
    entorno.proyecto_json.write_text(
        json.dumps({"modelo": "llama3.1"}), encoding="utf-8")

    config.agregar_regla(entorno.proyecto, " Editar ", "./docs//**", "Deny")

    datos = json.loads(entorno.proyecto_json.read_text(encoding="utf-8"))
    assert datos["modelo"] == "llama3.1"
    assert datos["permisos"] == [{"action": "editar", "resource": "docs/**",
                                  "effect": "denegar"}]


def test_agregar_regla_consolida_las_dos_claves(entorno):
    escribir(entorno.proyecto_json, {
        "permisos": [{"accion": "editar", "recurso": "a.md",
                      "efecto": "permitir"}],
        "permissions": [{"action": "leer", "resource": "**", "effect": "deny"}],
    })

    config.agregar_regla(entorno.proyecto, "ejecutar", "pytest *")

    datos = json.loads(entorno.proyecto_json.read_text(encoding="utf-8"))
    assert "permissions" not in datos
    assert len(datos["permisos"]) == 3


def test_agregar_regla_conserva_los_permisos_del_archivo(entorno):
    entorno.proyecto_json.write_text(json.dumps({"permisos": []}),
                                     encoding="utf-8")
    entorno.proyecto_json.chmod(0o640)

    config.agregar_regla(entorno.proyecto, "editar", "docs/**")

    assert entorno.proyecto_json.stat().st_mode & 0o777 == 0o640
    assert not list(entorno.proyecto.glob(".novacode-*.json"))
