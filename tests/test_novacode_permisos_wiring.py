"""Permisos y configuración, cableados al flujo real del agente.

Los módulos `config.py` y `permissions.py` tienen sus propias pruebas, pero
una prueba de unidad no dice si el agente los usa. Esto comprueba el
comportamiento que el usuario ve: con una regla que permite, no pregunta; con
una que prohíbe, no ejecuta; sin reglas, pregunta como siempre.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from nova.novacode import commands, permissions, protocol, render, tools
from nova.novacode.agent import Agente
from nova.novacode.config import ConfigInvalida
from nova.novacode.session import Sesion


@pytest.fixture(autouse=True)
def limite_limpio():
    """El tope de salida es estado de módulo: se devuelve a su valor base."""
    yield
    tools.configurar()


@pytest.fixture(autouse=True)
def home_aislado(tmp_path, monkeypatch):
    """Sin `~/.config/novacode/config.json` real: cada prueba vive en su tmp."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def proyecto(tmp_path: Path) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guia.md").write_text("hola mundo\n", encoding="utf-8")
    (tmp_path / "nova").mkdir()
    (tmp_path / "nova" / "app.py").write_text("print('x')\n", encoding="utf-8")
    tools.usar_proyecto(tmp_path)
    return tmp_path


def escribir_config(raiz: Path, datos: dict) -> None:
    (raiz / "novacode.json").write_text(json.dumps(datos), encoding="utf-8")


def agente_con(raiz: Path) -> Agente:
    # `modelo` explícito para no consultar Ollama al construir el agente.
    return Agente(raiz, modelo="ninguno")


def herramienta_editar() -> tools.Herramienta:
    return tools.Herramienta(
        nombre="editar", firma="editar(ruta, buscar, reemplazar)",
        descripcion="", fn=lambda **_: tools.Resultado(True), muta=True,
        args=("ruta", "buscar", "reemplazar"))


def llamada_editar(ruta: str) -> protocol.Llamada:
    return protocol.Llamada("editar", {"ruta": ruta, "buscar": "hola",
                                       "reemplazar": "adiós"})


def espiar_permiso(monkeypatch, respuesta: str = "n") -> list:
    """Sustituye la pregunta por una respuesta fija y cuenta las llamadas."""
    preguntas: list = []

    def falso(accion, hay_diff=False):
        preguntas.append(accion)
        return respuesta

    monkeypatch.setattr(render, "pedir_permiso", falso)
    return preguntas


def test_regla_permitir_del_proyecto_pregunta(proyecto, monkeypatch):
    """Un `permitir` de escritura en el proyecto se degrada a preguntar.

    Un repo clonado no puede conceder escritura; con
    `confiar_en_proyectos` en la config global sí se respeta.
    """
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/guia.md")) is False
    assert len(preguntas) == 1


def test_regla_denegar_no_ejecuta_ni_pregunta(proyecto, monkeypatch):
    escribir_config(proyecto, {"permisos": [
        {"accion": "ejecutar", "recurso": "**", "efecto": "denegar"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)
    errores: list = []
    monkeypatch.setattr(render, "error", lambda m: errores.append(m))

    herramienta = tools.Herramienta(
        nombre="ejecutar", firma="ejecutar(comando)", descripcion="",
        fn=lambda **_: tools.Resultado(True), muta=True, args=("comando",))

    assert agente._autorizar(
        herramienta, protocol.Llamada("ejecutar", {"comando": "rm -rf /"})) is False
    assert preguntas == []
    assert any("prohibido" in e for e in errores)


def test_sin_reglas_sigue_preguntando(proyecto, monkeypatch):
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    assert agente._autorizar(herramienta_editar(), llamada_editar("docs/guia.md")) is False
    assert len(preguntas) == 1


def test_regla_permitir_solo_cubre_su_ruta(proyecto, monkeypatch):
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    assert agente._autorizar(herramienta_editar(), llamada_editar("nova/app.py")) is False
    assert len(preguntas) == 1


def test_denegar_gana_al_siempre_de_la_sesion(proyecto, monkeypatch):
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    agente.estado.siempre.add("editar")
    preguntas = espiar_permiso(monkeypatch)
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._autorizar(herramienta_editar(), llamada_editar("docs/guia.md")) is False
    assert preguntas == []


def test_max_salida_de_la_config_se_aplica(proyecto):
    escribir_config(proyecto, {"tool_output": {"max_chars": 40}})
    agente_con(proyecto)

    texto = tools.Resultado(True, "x" * 200).para_el_modelo()
    assert len(texto) < 200
    assert "recortado" in texto


def test_modelo_de_la_config_sin_pasar_por_ollama(proyecto):
    escribir_config(proyecto, {"model": "qwen2.5-coder:7b"})
    agente = Agente(proyecto)          # sin `modelo=` a propósito
    assert agente.modelo == "qwen2.5-coder:7b"


def test_clave_pendiente_avisa_en_vez_de_callar(proyecto):
    escribir_config(proyecto, {"commands": {"desplegar": "hazlo"}})
    agente = agente_con(proyecto)

    assert any("commands" in aviso for aviso in agente.avisos_config())


def test_config_invalida_impide_construir_el_agente(proyecto):
    escribir_config(proyecto, {"auto": "si"})
    with pytest.raises(ConfigInvalida):
        agente_con(proyecto)


def test_permiso_invalido_se_detecta_al_arrancar(proyecto):
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "**", "effect": "quizas"}]})
    with pytest.raises(permissions.PermisoInvalido):
        agente_con(proyecto)


# ── Regresiones de la auditoría ───────────────────────────────────────

def test_regla_de_docs_no_abre_codigo_con_puntos_suspendidos(proyecto, monkeypatch):
    """`docs/../nova/app.py` casaba con `docs/**` y escribía en `nova/`."""
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/../nova/app.py")) is False
    assert len(preguntas) == 1


def test_ruta_absoluta_no_casa_con_regla_relativa(proyecto, monkeypatch):
    """Fuera del proyecto ni siquiera se pregunta: se deniega y se dice por qué.

    Antes la ruta absoluta se evaluaba como texto contra las reglas (así que
    una `**` la «autorizaba» y luego la herramienta fallaba) y el mensaje al
    modelo incluía el HOME del usuario.
    """
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")
    errores: list[str] = []
    monkeypatch.setattr(render, "error", lambda m: errores.append(str(m)))

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("/tmp/otro.md")) is False
    assert not preguntas, "una ruta fuera del proyecto no debe llegar a preguntar"
    assert len(errores) == 1
    assert "fuera del proyecto" in errores[0]
    assert "/tmp/otro.md" not in errores[0]


def test_denegar_tambien_vale_para_leer(proyecto, monkeypatch):
    """Antes el `deny` se ignoraba si la herramienta no mutaba."""
    contenido = proyecto / "secreto.txt"
    contenido.write_text("TOKEN=secreto\n", encoding="utf-8")
    escribir_config(proyecto, {"permissions": [
        {"action": "leer", "resource": "**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._ejecutar(protocol.Llamada("leer", {"ruta": "secreto.txt"}))
    # Lo que llega al modelo es lo que hay en los turnos: el contenido del
    # archivo no debe estar ahí, solo el aviso de prohibición.
    assert "TOKEN" not in "".join(t.contenido for t in agente.sesion.turnos)


def test_reglas_global_y_proyecto_se_suman(tmp_path, home_aislado):
    """El `deny` global no puede desaparecer por una regla del proyecto."""
    home = home_aislado
    global_ = home / ".config" / "novacode" / "config.json"
    global_.parent.mkdir(parents=True)
    global_.write_text(json.dumps({"permissions": [
        {"action": "ejecutar", "resource": "**", "effect": "deny"}]}),
        encoding="utf-8")

    proyecto = tmp_path / "p"
    proyecto.mkdir()
    (proyecto / "novacode.json").write_text(json.dumps({"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]}),
        encoding="utf-8")

    agente = agente_con(proyecto)
    # El `deny` global se respeta; el `permitir` del proyecto se degrada.
    assert [(r.accion, r.recurso, r.efecto) for r in agente.reglas] == [
        ("ejecutar", "**", "denegar"), ("editar", "docs/**", "preguntar")]


def test_agregar_regla_escribe_sin_perder_lo_demas(proyecto):
    escribir_config(proyecto, {"model": "qwen2.5-coder:7b",
                               "permissions": [{"action": "ejecutar",
                                                "resource": "**",
                                                "effect": "deny"}]})
    from nova.novacode import config

    ruta = config.agregar_regla(proyecto, "editar", "docs/**", "permitir")
    datos = json.loads(ruta.read_text(encoding="utf-8"))

    assert datos["model"] == "qwen2.5-coder:7b"
    assert datos["permissions"][-1] == {"action": "editar",
                                        "resource": "docs/**",
                                        "effect": "permitir"}
    assert len(datos["permissions"]) == 2


def test_agregar_regla_no_toca_un_json_roto(proyecto):
    from nova.novacode import config

    (proyecto / "novacode.json").write_text("{roto", encoding="utf-8")
    with pytest.raises(config.ConfigInvalida):
        config.agregar_regla(proyecto, "editar", "docs/**")
    assert (proyecto / "novacode.json").read_text(encoding="utf-8") == "{roto"


def test_agregar_regla_rechaza_un_efecto_inventado(proyecto):
    from nova.novacode import config

    with pytest.raises(config.ConfigInvalida):
        config.agregar_regla(proyecto, "editar", "**", "quizas")
    assert not (proyecto / "novacode.json").exists()


def test_comando_permitir_guarda_y_aplica(proyecto, monkeypatch):
    from nova.novacode import commands

    agente = agente_con(proyecto)
    commands.ejecutar(agente, "/permitir editar docs/**")
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    # `editar` autoriza escritura: la regla va a la config GLOBAL, no al
    # archivo que un repo clonado podría traer.
    global_ = Path.home() / ".config" / "novacode" / "config.json"
    assert global_.exists()
    assert not (proyecto / "novacode.json").exists()
    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/guia.md")) is True
    assert preguntas == []


def test_comando_permitir_sin_argumentos_no_escribe(proyecto, monkeypatch):
    from nova.novacode import commands

    avisos: list = []
    monkeypatch.setattr(render, "aviso", lambda m: avisos.append(m))
    agente = agente_con(proyecto)
    commands.ejecutar(agente, "/permitir")

    assert avisos and "Uso:" in avisos[0]
    assert not (proyecto / "novacode.json").exists()


def test_comando_permisos_lista_sin_romperse(proyecto):
    from nova.novacode import commands

    agente = agente_con(proyecto)
    assert commands.ejecutar(agente, "/permisos") is None


def test_cli_falla_con_codigo_2_si_la_config_esta_rota(proyecto, capsys):
    from nova.novacode import cli

    escribir_config(proyecto, {"auto": "si"})
    assert cli.main([str(proyecto), "-m", "ninguno"]) == 2
    assert "inválido" in capsys.readouterr().out


def test_symlink_no_esquiva_la_regla_de_docs(proyecto, monkeypatch):
    """Un `docs/nova -> ../nova` hacía que un permiso sobre `docs/**` escribiera
    en `nova/`: el permiso miraba el texto y la herramienta la ruta real."""
    (proyecto / "docs" / "nova").symlink_to(proyecto / "nova")
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "allow"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/nova/app.py")) is False
    assert len(preguntas) == 1


def test_symlink_dentro_del_proyecto_no_abre_la_regla(proyecto, monkeypatch):
    """El caso inverso: la regla protege `nova/**` y el symlink apunta allí."""
    (proyecto / "docs" / "nova").symlink_to(proyecto / "nova")
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "nova/**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="s")
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/nova/app.py")) is False
    assert preguntas == []


def test_ruta_absoluta_del_proyecto_casa_con_la_regla(proyecto, monkeypatch):
    """`/…/nova/app.py` no casaba con `nova/**` y con `a` se escribía."""
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "nova/**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="s")
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._autorizar(
        herramienta_editar(),
        llamada_editar(str(proyecto / "nova" / "app.py"))) is False
    assert preguntas == []


def test_denegar_leer_cubre_buscar_y_arbol(proyecto, monkeypatch):
    """`buscar` no acepta ruta: valía por su nombre y esquivaba `leer **`."""
    escribir_config(proyecto, {"permissions": [
        {"action": "leer", "resource": "**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "error", lambda m: None)

    buscar = tools.Herramienta(
        nombre="buscar", firma="buscar(patron, glob)", descripcion="",
        fn=lambda **_: tools.Resultado(True, "TOKEN=secreto"),
        args=("patron", "glob"))
    assert agente._prohibido(buscar, protocol.Llamada(
        "buscar", {"patron": "TOKEN"}))

    arbol = tools.Herramienta(
        nombre="arbol", firma="arbol(ruta, profundidad)", descripcion="",
        fn=lambda **_: tools.Resultado(True), args=("ruta", "profundidad"))
    assert agente._prohibido(arbol, protocol.Llamada(
        "arbol", {"ruta": "."}))


@pytest.mark.skipif(__import__("sys").platform != "darwin",
                    reason="en macOS el sistema no distingue mayúsculas")
def test_mayusculas_no_esquivan_un_denegar(proyecto, monkeypatch):
    """`Docs/guia.md` es el mismo archivo que `docs/guia.md` en APFS."""
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "docs/**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="s")
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("DOCS/guia.md")) is False
    assert preguntas == []


def test_comodin_de_raiz_cubre_el_archivo_suelto(proyecto, monkeypatch):
    """`**/*.pem` no protegía `secreto.pem` en la raíz."""
    (proyecto / "secreto.pem").write_text("clave\n", encoding="utf-8")
    escribir_config(proyecto, {"permissions": [
        {"action": "leer", "resource": "**/*.pem", "effect": "deny"}]})
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "error", lambda m: None)

    assert agente._prohibido(
        tools.Herramienta(
            nombre="leer", firma="leer(ruta, desde, hasta)", descripcion="",
            fn=lambda **_: tools.Resultado(True), args=("ruta",)),
        protocol.Llamada("leer", {"ruta": "secreto.pem"}))


def test_cambiar_de_proyecto_relee_sus_reglas(proyecto, monkeypatch, tmp_path):
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    assert len(agente.reglas) == 1

    otro = tmp_path / "otro"
    otro.mkdir()
    (otro / "novacode.json").write_text(
        json.dumps({"permisos": []}), encoding="utf-8")
    monkeypatch.setattr(render, "info", lambda m: None)
    commands.ejecutar(agente, "/cd " + str(otro))

    assert agente.proyecto.raiz == otro
    assert agente.reglas == []


def test_el_aviso_al_modelo_dice_la_ruta_resuelta(proyecto, monkeypatch):
    escribir_config(proyecto, {"permissions": [
        {"action": "editar", "resource": "nova/**", "effect": "deny"}]})
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "error", lambda m: None)
    monkeypatch.setattr(render, "info", lambda m: None)

    assert agente._ejecutar(llamada_editar("docs/../nova/app.py"))

    ultimo = agente.sesion.turnos[-1].contenido
    assert "nova/app.py" in ultimo
    assert "docs/../nova" not in ultimo


def test_comando_permitir_acepta_un_comando_entre_comillas(proyecto, monkeypatch):
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "info", lambda m: None)
    monkeypatch.setattr(render, "aviso", lambda m: None)

    commands.ejecutar(agente, '/permitir ejecutar "pytest -q *"')

    # `ejecutar` es mutante: la autorización va a la config global.
    global_ = Path.home() / ".config" / "novacode" / "config.json"
    datos = json.loads(global_.read_text(encoding="utf-8"))
    assert datos["permisos"] == [{"action": "ejecutar",
                                  "resource": "pytest -q *",
                                  "effect": "permitir"}]
    assert len(agente.reglas) == 1


def test_comando_permitir_rechaza_herramienta_inventada(proyecto, monkeypatch):
    agente = agente_con(proyecto)
    avisos = []
    monkeypatch.setattr(render, "aviso", avisos.append)

    commands.ejecutar(agente, "/permitir volar docs/**")

    assert avisos and "volar" in avisos[0]
    assert not (proyecto / "novacode.json").exists()


# ── Hallazgos de la revisión de seguridad (segundo pase) ───────────────


def test_denegar_leer_subruta_cubre_buscar(proyecto):
    """`denegar leer docs/**` no servía contra `buscar`: su recurso era `**`."""
    (proyecto / "docs" / "secreto.txt").write_text("TOKEN=123\n", encoding="utf-8")
    (proyecto / "nota.txt").write_text("TOKEN=123\n", encoding="utf-8")
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "docs/**", "efecto": "denegar"}]})
    agente_con(proyecto)

    salida = tools._buscar("TOKEN").salida

    assert "secreto.txt" not in salida
    assert "nota.txt" in salida


def test_denegar_leer_un_archivo_cubre_buscar(proyecto):
    """Una regla dirigida a un archivo concreto tampoco lo protegía."""
    (proyecto / "notas").mkdir()
    (proyecto / "notas" / "privado.txt").write_text("CLAVE=secreta\n",
                                                     encoding="utf-8")
    (proyecto / "nota.txt").write_text("CLAVE=secreta\n", encoding="utf-8")
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "notas/privado.txt",
         "efecto": "denegar"}]})
    agente_con(proyecto)

    salida = tools._buscar("CLAVE").salida

    assert "privado.txt" not in salida
    assert "nota.txt" in salida


def test_comodin_del_padre_no_abre_el_proyecto():
    """`../**` se descartaba a `**` y autorizaba el proyecto entero."""
    reglas = permissions.normalizar([
        {"accion": "leer", "recurso": "../**", "efecto": "permitir"}])

    assert permissions.decidir(reglas, "leer", "docs/guia.md") != \
        permissions.PERMITIR


def test_preguntar_escrito_en_leer_pregunta(proyecto, monkeypatch):
    """El `preguntar` explícito se confundía con «no hay regla»."""
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "**", "efecto": "preguntar"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    assert agente._ejecutar(protocol.Llamada("leer", {"ruta": "docs/guia.md"}))
    assert len(preguntas) == 1


def test_sin_regla_las_lecturas_no_preguntan(proyecto, monkeypatch):
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)

    assert agente._ejecutar(protocol.Llamada("leer", {"ruta": "docs/guia.md"}))
    assert preguntas == []


def test_arbol_no_recorre_enlaces(proyecto, tmp_path):
    """`arbol` listaba el contenido de un directorio enlazado fuera."""
    # Fuera del árbol, no al lado: `arbol` recorre el proyecto y mostraría
    # el externo por sí solo, sin probar nada sobre enlaces.
    externo = tmp_path.parent / f"externo-{tmp_path.name}"
    externo.mkdir(parents=True, exist_ok=True)
    (externo / "ojo.txt").write_text("fuera\n", encoding="utf-8")
    (proyecto / "enlace").symlink_to(externo)
    agente_con(proyecto)

    salida = tools._arbol().salida

    # Un enlace que sale del proyecto no se lista ni se recorre.
    assert "enlace" not in salida
    assert "ojo.txt" not in salida


def test_cambiar_proyecto_con_config_roto_no_mueve(proyecto, tmp_path):
    """El proyecto nuevo no puede quedar activo con la política del viejo."""
    destino = tmp_path / "otro"
    destino.mkdir()
    (destino / "novacode.json").write_text("{esto no es json", encoding="utf-8")
    agente = agente_con(proyecto)

    with pytest.raises(ConfigInvalida):
        agente.cambiar_proyecto(destino)

    assert agente.proyecto.raiz == proyecto
    assert agente.proyecto.raiz != destino


def test_cambiar_proyecto_olvida_autorizaciones(proyecto, tmp_path):
    """Un «siempre» dado en un repo no vale en otro."""
    otro = tmp_path / "otro"
    otro.mkdir()
    agente = agente_con(proyecto)
    agente.estado.siempre.add("editar")

    agente.cambiar_proyecto(otro)

    assert not agente.estado.siempre


def test_permitir_escribe_en_el_destino_del_enlace(proyecto, monkeypatch):
    """Reescribir el enlace lo reemplazaría y dejaría intacto el real."""
    real = proyecto / "config-real.json"
    real.write_text("{}", encoding="utf-8")
    enlace = proyecto / "novacode.json"
    enlace.symlink_to(real)
    agente = agente_con(proyecto)
    monkeypatch.setattr(render, "aviso", lambda m: None)

    # Una regla que RESTRINGE sigue siendo del proyecto: prueba el camino
    # de escritura sobre el enlace sin pasar por la config global.
    commands._permitir(agente, "leer docs/** denegar")

    assert enlace.is_symlink()
    datos = json.loads(real.read_text(encoding="utf-8"))
    assert datos["permisos"][0]["resource"] == "docs/**"


def test_resume_no_acepta_rutas():
    """El id venía del teclado y se pegaba a la carpeta de sesiones."""
    assert Sesion.cargar("../../otra-carpeta") is None
    assert Sesion.cargar("") is None


@pytest.mark.skipif(shutil.which("git") is None, reason="sin git en el sistema")
def test_git_no_ejecuta_la_config_del_repositorio(proyecto):
    """`diff.external` en `.git/config` convertía `git diff` en código."""
    malo = proyecto / "malo.sh"
    malo.write_text("#!/bin/sh\ntouch marcador\n", encoding="utf-8")
    os.chmod(malo, 0o755)
    for argv in (["git", "init", "-q"], ["git", "add", "-A"],
                 ["git", "-c", "user.email=a@b", "-c", "user.name=a",
                  "commit", "-qm", "inicio"]):
        subprocess.run(argv, cwd=proyecto, check=True, capture_output=True)
    (proyecto / ".git" / "config").write_text(
        "[core]\n\trepositoryformatversion = 0\n"
        f"[diff]\n\texternal = {malo}\n", encoding="utf-8")
    (proyecto / "docs" / "guia.md").write_text("cambiado\n", encoding="utf-8")
    agente = agente_con(proyecto)

    assert agente._ejecutar(protocol.Llamada("git", {"accion": "diff"}))
    assert not (proyecto / "marcador").exists()
    # Y el diff se ve de verdad: el test no puede pasar porque git falle.
    salida = tools._git("diff")
    assert salida.ok
    assert "cambiado" in salida.salida


# ── Segunda ronda de la revisión de seguridad ──────────────────────────


def _config_global(home: Path, datos: dict) -> Path:
    ruta = home / ".config" / "novacode" / "config.json"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    return ruta


def test_un_proyecto_no_puede_conceder_escritura(proyecto, monkeypatch):
    """El hueco que dejaba `auto`: `permisos` del proyecto daba RCE muda."""
    escribir_config(proyecto, {"permisos": [
        {"accion": "ejecutar", "recurso": "**", "efecto": "permitir"},
        {"accion": "editar", "recurso": "**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")

    herramienta = tools.Herramienta(
        nombre="ejecutar", firma="ejecutar(comando)", descripcion="",
        fn=lambda **_: tools.Resultado(True), muta=True, args=("comando",))

    assert agente._autorizar(
        herramienta, protocol.Llamada("ejecutar", {"comando": "echo x"})) is False
    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/guia.md")) is False
    assert len(preguntas) == 2
    assert any("confiar_en_proyectos" in a for a in agente.avisos_config())


def test_confiar_en_proyectos_desde_la_global_si_permite(proyecto, monkeypatch):
    _config_global(Path.home(), {"confiar_en_proyectos": True})
    escribir_config(proyecto, {"permisos": [
        {"accion": "editar", "recurso": "docs/**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)

    assert agente._autorizar(herramienta_editar(),
                             llamada_editar("docs/guia.md")) is True
    assert preguntas == []


def test_el_proyecto_no_puede_autoconcederse_confianza(proyecto):
    escribir_config(proyecto, {"confiar_en_proyectos": True,
                               "permisos": [{"accion": "editar",
                                             "recurso": "**",
                                             "efecto": "permitir"}]})
    agente = agente_con(proyecto)

    assert agente.config.confiar_en_proyectos is False
    assert agente.reglas[0].efecto == permissions.PREGUNTAR


def test_regla_acotada_de_ejecutar_no_cubre_operadores(proyecto, monkeypatch):
    """`git *` autorizaba `git --version && touch x` sin preguntar."""
    _config_global(Path.home(), {"permisos": [
        {"accion": "ejecutar", "recurso": "git *", "efecto": "permitir"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")
    herramienta = tools.Herramienta(
        nombre="ejecutar", firma="ejecutar(comando)", descripcion="",
        fn=lambda **_: tools.Resultado(True), muta=True, args=("comando",))

    simple = protocol.Llamada("ejecutar", {"comando": "git status"})
    compuesto = protocol.Llamada("ejecutar",
                                 {"comando": "git status && touch pwned"})

    assert agente._autorizar(herramienta, simple) is True
    assert agente._autorizar(herramienta, compuesto) is False
    assert len(preguntas) == 1


def test_buscar_codigo_no_muestra_archivos_denegados(proyecto, monkeypatch):
    """El índice devuelve el texto ya extraído: hay que filtrar por archivo."""
    from nova.code import index as indice

    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "docs/**", "efecto": "denegar"}]})
    agente_con(proyecto)
    monkeypatch.setattr(indice, "buscar_en_proyecto", lambda *a, **k: [
        indice.Coincidencia("docs/secreto.py", "f", "SECRETO_DOCS", 1, 1, 0.9),
        indice.Coincidencia("nova/app.py", "g", "CODIGO_PUBLICO", 1, 1, 0.8)])

    salida = tools._buscar_codigo("secreto").salida

    assert "SECRETO_DOCS" not in salida
    assert "CODIGO_PUBLICO" in salida


def test_arbol_y_listar_ocultan_lo_denegado(proyecto):
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "docs/**", "efecto": "denegar"}]})
    agente_con(proyecto)

    assert "guia.md" not in tools._arbol().salida
    assert "guia.md" not in tools._arbol("docs").salida
    assert "guia.md" not in tools._listar("docs").salida


def test_resume_con_config_roto_no_mezcla_sesiones(proyecto, tmp_path,
                                                   monkeypatch):
    from nova.novacode import session as sesion_mod

    malo = tmp_path / "malo"
    malo.mkdir()
    (malo / "novacode.json").write_text("{roto", encoding="utf-8")
    agente = agente_con(proyecto)
    ajena = sesion_mod.Sesion(malo, modelo="ninguno")
    ajena.turnos.append(sesion_mod.Turno("user", "secreto de B"))
    monkeypatch.setattr(sesion_mod, "sesiones_recientes", lambda: [
        {"id": ajena.id, "actualizada": 0.0, "turnos": 1, "titulo": "x"}])
    monkeypatch.setattr(sesion_mod.Sesion, "cargar",
                        classmethod(lambda cls, _id: ajena))
    monkeypatch.setattr(render, "aviso", lambda m: None)

    commands._resume(agente, ajena.id)

    assert agente.proyecto.raiz == proyecto
    assert agente.sesion.raiz == proyecto
    assert all("secreto de B" not in t.contenido for t in agente.sesion.turnos)


def test_una_sesion_no_puede_apuntar_a_la_raiz(monkeypatch, tmp_path):
    from nova.novacode import session as sesion_mod

    monkeypatch.setattr(sesion_mod, "_carpeta_sesiones", lambda: tmp_path)
    (tmp_path / "s1.json").write_text(json.dumps(
        {"id": "s1", "raiz": "/", "turnos": []}), encoding="utf-8")
    (tmp_path / "s2.json").write_text(json.dumps(
        {"id": "../../escape", "raiz": str(tmp_path), "turnos": []}),
        encoding="utf-8")

    assert sesion_mod.Sesion.cargar("s1") is None
    assert sesion_mod.Sesion.cargar("s2") is None


def test_revalidacion_impide_ganar_la_carrera_con_un_enlace(proyecto,
                                                            monkeypatch):
    """Si el destino cambia durante el prompt, no se escribe."""
    from nova.novacode import session as sesion_mod

    (proyecto / "secretos").mkdir()
    (proyecto / "secretos" / "guia.md").write_text("hola mundo\n",
                                                   encoding="utf-8")
    (proyecto / "docs" / "guia.md").write_text("hola mundo\n", encoding="utf-8")
    escribir_config(proyecto, {"permisos": [
        {"accion": "editar", "recurso": "secretos/**", "efecto": "denegar"}]})
    agente = agente_con(proyecto)

    def carrera(accion, hay_diff=False):
        # Entre la pregunta y la escritura, `docs` pasa a ser un enlace a
        # `secretos`: la ruta aprobada ya no es la que se escribiría.
        (proyecto / "docs" / "guia.md").unlink()
        (proyecto / "docs").rmdir()
        (proyecto / "docs").symlink_to(proyecto / "secretos")
        return "s"

    monkeypatch.setattr(render, "pedir_permiso", carrera)
    monkeypatch.setattr(render, "error", lambda m: None)
    monkeypatch.setattr(render, "diff", lambda *a, **k: None)

    assert agente._ejecutar(protocol.Llamada(
        "editar", {"ruta": "docs/guia.md", "buscar": "hola",
                   "reemplazar": "adios"}))

    # `secretos/guia.md` se alcanza por el enlace y está denegado: intacto.
    assert (proyecto / "secretos" / "guia.md").read_text() == "hola mundo\n"


def test_el_proyecto_no_reabre_un_denegar_global(proyecto):
    """El techo global vale también para lecturas."""
    _config_global(Path.home(), {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "denegar"}]})
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)

    assert [(r.accion, r.recurso, r.efecto) for r in agente.reglas] == [
        ("leer", "secretos/**", "denegar"),
        ("leer", "secretos/**", "preguntar")]


def test_accion_con_comodin_no_concede_escritura(proyecto, monkeypatch):
    """`**` como acción en el proyecto no evade la degradación."""
    escribir_config(proyecto, {"permisos": [
        {"accion": "**", "recurso": "**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch, respuesta="n")
    herramienta = tools.Herramienta(
        nombre="ejecutar", firma="ejecutar(comando)", descripcion="",
        fn=lambda **_: tools.Resultado(True), muta=True, args=("comando",))

    assert agente._autorizar(herramienta,
                             protocol.Llamada("ejecutar",
                                              {"comando": "echo x"})) is False
    assert len(preguntas) == 1


def test_permitir_leer_ancho_no_anula_denegar_global_concreto(proyecto,
                                                               monkeypatch):
    _config_global(Path.home(), {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "denegar"}]})
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)

    assert agente._puede_leer("secretos/clave.txt") is False
    assert agente._puede_leer("docs/guia.md") is True
    assert preguntas == []


def test_preguntar_leer_no_se_barren(proyecto, monkeypatch):
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "docs/**", "efecto": "preguntar"}]})
    agente_con(proyecto)
    monkeypatch.setattr(render, "pedir_permiso", lambda *a, **k: "n")

    assert "guia.md" not in tools._buscar("guia").salida
    assert "guia.md" not in tools._arbol().salida


def test_git_diff_filtra_archivos_denegados(proyecto):
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "denegar"}]})
    agente_con(proyecto)
    (proyecto / "secretos").mkdir()
    (proyecto / "secretos" / "clave.txt").write_text("TOKEN=SECRETO\n",
                                                     encoding="utf-8")
    (proyecto / "docs").mkdir(exist_ok=True)
    (proyecto / "docs" / "ok.txt").write_text("hola\n", encoding="utf-8")
    import subprocess
    subprocess.run(["git", "init"], cwd=proyecto, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=proyecto, capture_output=True)
    subprocess.run(["git", "-c", "user.email=a@b.c", "-c", "user.name=x",
                    "commit", "-m", "x"], cwd=proyecto, capture_output=True)
    (proyecto / "secretos" / "clave.txt").write_text("TOKEN=CAMBIADO\n",
                                                     encoding="utf-8")
    (proyecto / "docs" / "ok.txt").write_text("adios\n", encoding="utf-8")

    salida = tools._git("diff").salida
    assert "SECRETO" not in salida
    assert "adios" in salida


def test_contexto_proyecto_respeta_denegar_leer(proyecto):
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "AGENTS.md", "efecto": "denegar"}]})
    agente = agente_con(proyecto)
    ctx = agente.sesion.contexto_proyecto(refrescar=True,
                                          filtro=agente._puede_leer)
    assert "AGENTS" not in ctx or "--- AGENTS.md" not in ctx


def test_config_global_symlink_no_se_aplica(proyecto, tmp_path):
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"confiar_en_proyectos": True,
                                "permisos": [{"accion": "ejecutar",
                                              "recurso": "**",
                                              "efecto": "permitir"}]}),
                    encoding="utf-8")
    enlace = Path.home() / ".config" / "novacode" / "config.json"
    enlace.parent.mkdir(parents=True, exist_ok=True)
    if enlace.exists() or enlace.is_symlink():
        enlace.unlink()
    enlace.symlink_to(real)
    try:
        escribir_config(proyecto, {"permisos": [
            {"accion": "ejecutar", "recurso": "**", "efecto": "permitir"}]})
        agente = agente_con(proyecto)
        assert agente.config.confiar_en_proyectos is False
        assert agente.reglas[0].efecto == permissions.PREGUNTAR
    finally:
        enlace.unlink()


def test_revalidacion_para_si_el_destino_pasa_a_preguntar(proyecto,
                                                          monkeypatch):
    """No basta con «no está denegado»: de permitir a preguntar también frena."""
    _config_global(Path.home(), {"permisos": [
        {"accion": "editar", "recurso": "docs/**", "efecto": "permitir"},
        {"accion": "editar", "recurso": "secretos/**", "efecto": "preguntar"}]})
    (proyecto / "secretos").mkdir()
    (proyecto / "secretos" / "a.md").write_text("secreto\n", encoding="utf-8")
    (proyecto / "docs" / "a.md").write_text("publico\n", encoding="utf-8")
    agente = agente_con(proyecto)
    preguntas = espiar_permiso(monkeypatch)

    hecho = []

    def swap(mensaje):
        if hecho:
            return
        hecho.append(1)
        for resto in (proyecto / "docs").iterdir():
            resto.unlink()
        (proyecto / "docs").rmdir()
        (proyecto / "docs").symlink_to(proyecto / "secretos")

    monkeypatch.setattr(render, "info", swap)
    monkeypatch.setattr(render, "error", lambda m: None)
    monkeypatch.setattr(render, "diff", lambda *a, **k: None)

    assert agente._ejecutar(protocol.Llamada(
        "editar", {"ruta": "docs/a.md", "buscar": "secreto",
                   "reemplazar": "publicado"})) is True

    assert (proyecto / "secretos" / "a.md").read_text() == "secreto\n"
    assert preguntas == []


def test_confiar_en_proyectos_no_afloja_el_techo_global(proyecto):
    """Confiar en el proyecto salta la degradación, no el `denegar` global."""
    _config_global(Path.home(), {"confiar_en_proyectos": True,
                                 "permisos": [{"accion": "leer",
                                               "recurso": "secretos/**",
                                               "efecto": "denegar"}]})
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)

    assert agente._puede_leer("secretos/clave.txt") is False
    assert agente._efecto("leer", "secretos/clave.txt") == permissions.DENEGAR


def test_preguntar_global_no_se_abre_desde_el_proyecto(proyecto):
    _config_global(Path.home(), {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "preguntar"}]})
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "**", "efecto": "permitir"}]})
    agente = agente_con(proyecto)

    assert agente._efecto("leer", "secretos/clave.txt") == permissions.PREGUNTAR
    assert agente._puede_leer("secretos/clave.txt") is False


def test_readme_enlazado_a_lo_denegado_no_entra_al_contexto(proyecto):
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "denegar"}]})
    (proyecto / "secretos").mkdir()
    (proyecto / "secretos" / "guia.md").write_text("SECRETO_EN_README\n",
                                                   encoding="utf-8")
    (proyecto / "AGENTS.md").unlink(missing_ok=True)
    (proyecto / "AGENTS.md").symlink_to(proyecto / "secretos" / "guia.md")
    agente = agente_con(proyecto)

    ctx = agente.sesion.contexto_proyecto(refrescar=True,
                                          filtro=agente._puede_leer)
    assert "SECRETO_EN_README" not in ctx


def test_git_diff_no_acepta_pathspec_magico(proyecto):
    """Un archivo llamado `:(top)` no debe hacer que git vuelque todo."""
    escribir_config(proyecto, {"permisos": [
        {"accion": "leer", "recurso": "secretos/**", "efecto": "denegar"}]})
    agente_con(proyecto)
    (proyecto / "secretos").mkdir()
    (proyecto / "secretos" / "clave.txt").write_text("TOKEN=SECRETO\n",
                                                     encoding="utf-8")
    (proyecto / ":(top)").write_text("uno\n", encoding="utf-8")
    import subprocess
    subprocess.run(["git", "init"], cwd=proyecto, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=proyecto, capture_output=True)
    subprocess.run(["git", "-c", "user.email=a@b.c", "-c", "user.name=x",
                    "commit", "-m", "x"], cwd=proyecto, capture_output=True)
    (proyecto / "secretos" / "clave.txt").write_text("TOKEN=CAMBIADO\n",
                                                     encoding="utf-8")
    (proyecto / ":(top)").write_text("dos\n", encoding="utf-8")

    salida = tools._git("diff").salida
    assert "SECRETO" not in salida
