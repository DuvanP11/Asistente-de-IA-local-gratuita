"""Que Flux sepa olvidar, y que lo olvidado no vuelva.

El bug que motiva estos tests: Flux solo tenía `save_memory`. Cuando le
pedían olvidar un tema, guardaba «tema: olvidado» — y esa entrada salía en
el prompt de arranque bajo "Active Projects / Goals", así que el tema se
nombraba más, no menos. Veinte intentos, veinte recordatorios.

Aquí se fija el contrato contrario: guardar un tema vetado no hace nada,
leerlo no lo devuelve, y `forget_topic` lo borra de los tres sitios desde
los que puede reaparecer.
"""

from __future__ import annotations

import json

import pytest


@pytest.fixture
def veto_temporal(tmp_path, monkeypatch):
    """Lista de veto en un archivo desechable."""
    import memory.veto as veto

    archivo = tmp_path / "memoria_vetada.txt"
    archivo.write_text("# prueba\npersiana\n", encoding="utf-8")
    monkeypatch.setattr(veto, "VETO_PATH", archivo)
    monkeypatch.setattr(veto, "_cache", [])
    monkeypatch.setattr(veto, "_mtime", -1.0)
    return veto


@pytest.fixture
def memoria_temporal(tmp_path, monkeypatch):
    """long_term.json en un archivo desechable."""
    import memory.memory_manager as mm

    archivo = tmp_path / "long_term.json"
    monkeypatch.setattr(mm, "MEMORY_PATH", archivo)
    return mm


class TestVeto:
    def test_ignora_tildes_y_mayusculas(self, veto_temporal):
        assert veto_temporal.esta_vetado("Proyecto Persiana")
        assert veto_temporal.esta_vetado("PERSIANAS")
        assert veto_temporal.esta_vetado("soporte de pared para persianas")

    def test_no_veta_de_mas(self, veto_temporal):
        assert not veto_temporal.esta_vetado("portal de monitoreo")
        assert not veto_temporal.esta_vetado("")

    def test_vetar_es_idempotente(self, veto_temporal):
        assert veto_temporal.vetar("ajedrez") is True
        assert veto_temporal.vetar("Ajedrez") is False
        assert veto_temporal.esta_vetado("partida de ajedrez")

    def test_sin_archivo_no_veta_nada(self, veto_temporal, tmp_path, monkeypatch):
        monkeypatch.setattr(veto_temporal, "VETO_PATH", tmp_path / "no-existe.txt")
        monkeypatch.setattr(veto_temporal, "_mtime", -1.0)
        assert veto_temporal.esta_vetado("persiana") is False


class TestNoSeGuarda:
    def test_un_tema_vetado_no_entra(self, veto_temporal, memoria_temporal):
        memoria_temporal.update_memory(
            {"projects": {"soporte_persianas": {"value": "4 conceptos listos"}}})
        guardado = memoria_temporal.load_memory()
        assert guardado["projects"] == {}

    def test_ni_siquiera_para_decir_que_se_olvido(self, veto_temporal, memoria_temporal):
        """La entrada que causaba el bucle: 'persianas = olvidado_definitivo'."""
        memoria_temporal.update_memory(
            {"projects": {"proyecto_persianas": {"value": "olvidado_definitivo"}}})
        assert memoria_temporal.load_memory()["projects"] == {}

    def test_el_valor_tambien_cuenta_no_solo_la_clave(self, veto_temporal, memoria_temporal):
        memoria_temporal.update_memory(
            {"notes": {"pendiente": {"value": "terminar el soporte de persianas"}}})
        assert memoria_temporal.load_memory()["notes"] == {}

    def test_lo_no_vetado_se_sigue_guardando(self, veto_temporal, memoria_temporal):
        memoria_temporal.update_memory(
            {"projects": {"portal": {"value": "métricas de fraude"}}})
        assert memoria_temporal.load_memory()["projects"]["portal"]["value"] == \
            "métricas de fraude"


class TestNoEntraEnElPrompt:
    def test_se_filtra_aunque_siga_en_el_json(self, veto_temporal, memoria_temporal):
        """Lo guardado antes del veto tampoco puede llegar al prompt."""
        memoria_temporal.MEMORY_PATH.write_text(json.dumps({
            "identity": {"name": {"value": "Duvan"}},
            "projects": {
                "Proyecto Persianas": {"value": "olvidado_definitivo"},
                "portal": {"value": "métricas de fraude"},
            },
        }), encoding="utf-8")

        texto = memoria_temporal.format_memory_for_prompt(
            memoria_temporal.load_memory())

        assert "ersiana" not in texto
        assert "portal" in texto.lower()
        assert "Duvan" in texto

    def test_memoria_vacia_sigue_devolviendo_cadena_vacia(self, veto_temporal,
                                                          memoria_temporal):
        assert memoria_temporal.format_memory_for_prompt(None) == ""


@pytest.fixture
def bridge_aislado(temp_home, memoria_temporal, monkeypatch):
    """`forget_topic` contra un Flux entero desechable.

    `temp_home` reapunta los singletons a un tmp_path; falta el del Designer,
    que no está en su lista. Sin esto el test le cierra a Flux los proyectos
    de verdad y le borra entradas de su memoria semántica real.
    """
    import nova.memory.bridge as bridge
    import nova.designer.history as history

    monkeypatch.setattr(history, "_store", None)
    monkeypatch.setattr(bridge, "load_memory", memoria_temporal.load_memory)
    monkeypatch.setattr(bridge, "save_memory", memoria_temporal.save_memory)
    monkeypatch.setattr(bridge, "forget", memoria_temporal.forget)
    return bridge


class TestForgetTopic:
    def test_borra_todas_las_variantes_de_clave(self, veto_temporal, memoria_temporal,
                                                bridge_aislado):
        """El modelo inventaba una clave distinta cada vez; se barre por texto."""
        memoria_temporal.MEMORY_PATH.write_text(json.dumps({
            "projects": {
                "Soporte Persianas Status": {"value": "purgado de memoria"},
                "proyecto_persianas": {"value": "olvidado_definitivo"},
                "Proyecto Persianas": {"value": "olvidado"},
                "portal": {"value": "métricas de fraude"},
            },
            "notes": {},
        }), encoding="utf-8")

        bridge_aislado.forget_topic("persianas")

        proyectos = memoria_temporal.load_memory()["projects"]
        assert list(proyectos) == ["portal"]

    def test_deja_el_tema_vetado_para_que_no_vuelva(self, veto_temporal,
                                                    memoria_temporal, bridge_aislado):
        bridge_aislado.forget_topic("ajedrez")

        assert veto_temporal.esta_vetado("partida de ajedrez")
        # Y ahora ya no se puede reinstalar por accidente.
        memoria_temporal.update_memory(
            {"projects": {"ajedrez": {"value": "retomar"}}})
        assert memoria_temporal.load_memory()["projects"] == {}

    def test_sin_tema_no_hace_nada(self, veto_temporal):
        import nova.memory.bridge as bridge
        assert "Dime qué tema" in bridge.forget_topic("  ")


class TestOlvidoEnElVault:
    """Con el vault de Obsidian como almacén, olvidar tiene que seguir funcionando.

    `save_memory` del vault solo añade: nunca borra lo que falta en el dict.
    Un "del + save_memory" dejaba las notas en Obsidian y el tema seguía
    saliendo en el prompt. Estas pruebas corren contra el vault desechable que
    deja `conftest.vault_aislado`.
    """

    @pytest.fixture
    def nova_vault(self, temp_home, veto_temporal, monkeypatch):
        import nova.memory.bridge as bridge
        import nova.designer.history as history
        monkeypatch.setattr(history, "_store", None)
        assert bridge.active_backend() == "obsidian"
        return bridge

    def _notas(self, bridge, categoria="projects"):
        return {k for k in bridge.load_memory().get(categoria, {})}

    def test_olvidar_saca_el_tema_del_vault(self, nova_vault):
        nova_vault._vault.update_memory({"projects": {
            "proyecto_ajedrez": {"value": "torneo de club"},
            "portal": {"value": "métricas de fraude"},
        }})
        assert self._notas(nova_vault) == {"proyecto_ajedrez", "portal"}

        nova_vault.forget_topic("ajedrez")

        assert self._notas(nova_vault) == {"portal"}

    def test_lo_olvidado_va_a_la_papelera_y_no_se_pierde(self, nova_vault):
        nova_vault._vault.update_memory(
            {"projects": {"proyecto_ajedrez": {"value": "torneo"}}})
        nova_vault.forget_topic("ajedrez")

        papelera = nova_vault._vault.get_vault_dir() / nova_vault._vault.TRASH_DIR
        assert any("ajedrez" in f.name for f in papelera.iterdir())

    def test_un_tema_vetado_no_se_vuelve_a_guardar_en_el_vault(self, nova_vault):
        nova_vault.forget_topic("ajedrez")

        nova_vault._vault.update_memory(
            {"projects": {"proyecto_ajedrez": {"value": "retomar"}}})

        assert self._notas(nova_vault) == set()
