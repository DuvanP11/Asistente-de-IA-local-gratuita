"""Pruebas del motor de permisos declarativos de FluxCode.

Son funciones puras: no tocan disco, red ni modelo. Solo reglas, patrones
y recursos simulados con `SimpleNamespace`.
"""

from types import SimpleNamespace

import pytest

from nova.novacode import permissions as motor
from nova.novacode.permissions import (
    DENEGAR,
    PERMITIR,
    PREGUNTAR,
    PermisoInvalido,
    Regla,
    agregar,
    coincide,
    decidir,
    normalizar,
    recurso_de,
)


def _herramienta(nombre: str, args: tuple[str, ...] = ()) -> SimpleNamespace:
    """Imita la forma de `nova.novacode.tools.Herramienta`."""
    return SimpleNamespace(
        nombre=nombre,
        firma=f"{nombre}(...)",
        muta=nombre in {"editar", "escribir", "ejecutar"},
        args=args,
    )


def test_normalizar_none_devuelve_lista_vacia():
    assert normalizar(None) == []


def test_normalizar_traduce_alias_en_ingles():
    reglas = normalizar([
        {"action": "editar", "resource": "docs/**", "effect": "allow"},
        {"accion": "ejecutar", "recurso": "**", "efecto": "deny"},
        {"accion": "leer", "recurso": "**", "efecto": "ask"},
    ])
    assert reglas == [
        Regla("editar", "docs/**", PERMITIR),
        Regla("ejecutar", "**", DENEGAR),
        Regla("leer", "**", PREGUNTAR),
    ]


def test_normalizar_falta_una_clave():
    with pytest.raises(PermisoInvalido) as exc:
        normalizar([{"accion": "editar"}])
    mensaje = str(exc.value)
    assert "regla 1" in mensaje
    assert "recurso" in mensaje


@pytest.mark.parametrize("efecto", ["quizas", 1])
def test_normalizar_efecto_invalido(efecto):
    with pytest.raises(PermisoInvalido) as exc:
        normalizar([{"accion": "editar", "recurso": "**", "efecto": efecto}])
    mensaje = str(exc.value)
    assert "regla 1" in mensaje
    assert "efecto" in mensaje


def test_normalizar_campo_no_string():
    with pytest.raises(PermisoInvalido) as exc:
        normalizar([{"accion": 7, "recurso": "**", "efecto": "permitir"}])
    mensaje = str(exc.value)
    assert "regla 1" in mensaje
    assert "texto" in mensaje


def test_normalizar_elemento_que_no_es_dict():
    with pytest.raises(PermisoInvalido) as exc:
        normalizar(["editar"])
    mensaje = str(exc.value)
    assert "regla 1" in mensaje
    assert "diccionario" in mensaje


def test_coincide_dos_niveles_de_comodines():
    # Exacto y sin comodines que no casa.
    assert coincide("editar", "editar")
    assert not coincide("editar", "editar_archivo")
    assert not coincide("docs/guia.md", "docs/otra.md")

    # `*` no cruza `/`.
    assert coincide("docs/*", "docs/guia.md")
    assert not coincide("docs/*", "docs/sub/guia.md")
    assert coincide("*.py", "main.py")
    assert not coincide("*.py", "src/main.py")

    # `**` sí cruza `/`, incluso varios niveles.
    assert coincide("docs/**", "docs/guia.md")
    assert coincide("docs/**", "docs/sub/guia.md")
    assert coincide("**", "docs/sub/guia.md")


def test_decidir_sin_reglas_pregunta():
    assert decidir([], "editar", "docs/guia.md") == PREGUNTAR


def test_decidir_ultima_regla_gana_denegar():
    reglas = normalizar([
        {"accion": "editar", "recurso": "**", "efecto": "permitir"},
        {"accion": "editar", "recurso": "docs/**", "efecto": "denegar"},
    ])
    assert decidir(reglas, "editar", "docs/guia.md") == DENEGAR


def test_decidir_ultima_regla_gana_permitir():
    reglas = normalizar([
        {"accion": "editar", "recurso": "**", "efecto": "denegar"},
        {"accion": "editar", "recurso": "docs/**", "efecto": "permitir"},
    ])
    assert decidir(reglas, "editar", "docs/guia.md") == PERMITIR
    assert decidir(reglas, "editar", "nova/agent.py") == DENEGAR


def test_decidir_accion_distinta_pregunta():
    reglas = normalizar([
        {"accion": "editar", "recurso": "**", "efecto": "denegar"},
    ])
    assert decidir(reglas, "ejecutar", "pytest -q") == PREGUNTAR


def test_recurso_de_elige_el_campo_y_normaliza_la_ruta():
    editar = _herramienta("editar", ("ruta", "buscar", "reemplazar"))
    ejecutar = _herramienta("ejecutar", ("comando",))
    git = _herramienta("git", ("accion",))

    assert recurso_de(editar, {"ruta": "./docs/a.md"}) == "docs/a.md"
    assert recurso_de(ejecutar, {"comando": "pytest -q"}) == "pytest -q"
    # `git` y `buscar` no aceptan ruta y leen todo el proyecto: su recurso es
    # `**` para que `denegar leer **` las alcance (git log -p filtra código).
    assert recurso_de(git, {"accion": "estado"}) == "**"

    # Casos de normalización que no deben escaparse.
    assert recurso_de(editar, {}) == "."
    assert recurso_de(editar, {"ruta": "docs//sub\\a.md"}) == "docs/sub/a.md"


def test_agregar_no_muta_y_pone_al_final():
    original = normalizar([
        {"accion": "editar", "recurso": "**", "efecto": "preguntar"},
    ])
    nueva = agregar(original, Regla("editar", "docs/**", PERMITIR))

    assert original == [Regla("editar", "**", PREGUNTAR)]
    assert nueva == [
        Regla("editar", "**", PREGUNTAR),
        Regla("editar", "docs/**", PERMITIR),
    ]
    assert nueva is not original


def test_integracion_el_orden_declarado_manda():
    editar = _herramienta("editar", ("ruta", "buscar", "reemplazar"))
    recurso = recurso_de(editar, {"ruta": "docs/guia.md"})
    assert recurso == "docs/guia.md"

    general_al_final = normalizar([
        {"accion": "editar", "recurso": "docs/**", "efecto": "permitir"},
        {"accion": "editar", "recurso": "**", "efecto": "preguntar"},
    ])
    assert decidir(general_al_final, "editar", recurso) == PREGUNTAR

    especifica_al_final = normalizar([
        {"accion": "editar", "recurso": "**", "efecto": "preguntar"},
        {"accion": "editar", "recurso": "docs/**", "efecto": "permitir"},
    ])
    assert decidir(especifica_al_final, "editar", recurso) == PERMITIR


@pytest.mark.parametrize("ruta, esperado", [
    ("docs/../nova/app.py", "nova/app.py"),
    ("docs/../docs/a.md", "docs/a.md"),
    ("../fuera.md", "../fuera.md"),
    ("./docs//sub/./a.md", "docs/sub/a.md"),
    ("docs\\sub\\a.md", "docs/sub/a.md"),
])
def test_recurso_de_colapsa_puntos_suspendidos(ruta, esperado):
    """Una regla `docs/**` no debe autorizar lo que vive en `nova/`."""
    assert recurso_de(_herramienta("editar"), {"ruta": ruta}) == esperado


def test_regla_de_docs_no_casa_con_ruta_que_sale_del_docs():
    reglas = normalizar([{"accion": "editar", "recurso": "docs/**",
                          "efecto": "permitir"}])
    ruta = recurso_de(_herramienta("editar"), {"ruta": "docs/../nova/app.py"})
    assert decidir(reglas, "editar", ruta) == PREGUNTAR


def test_el_plegado_de_mayusculas_se_puede_desactivar():
    """Un volumen sensible no debe tratar `Docs` y `docs` como lo mismo."""
    try:
        motor.configurar_casefold(False)
        assert not motor.coincide("Docs/**", "docs/a.md")
        motor.configurar_casefold(True)
        assert motor.coincide("Docs/**", "docs/a.md")
    finally:
        motor.configurar_casefold(True)
