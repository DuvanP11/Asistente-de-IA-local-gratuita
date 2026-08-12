"""
Pruebas de la capa Git.

El foco está en las guardas, no en que `git commit` funcione: eso lo garantiza
git. Lo que hay que demostrar es que Nova NO puede saltarse las cuatro reglas,
porque el riesgo de esta capa no es que un comando falle sino que se ejecute
perfectamente sobre el repositorio equivocado.
"""

from __future__ import annotations

import subprocess

import pytest

from nova.vcs import ConfirmacionRequerida, GitRepo


def _git(ruta, *args):
    subprocess.run(["git", *args], cwd=str(ruta), capture_output=True, check=False)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Repo de usar y tirar, dentro de una zona que Nova tiene permitida."""
    import nova.security as security

    ruta = tmp_path / "proyecto"
    ruta.mkdir()
    _git(ruta, "init", "-q")
    _git(ruta, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(ruta, "config", "user.email", "test@test.local")
    _git(ruta, "config", "user.name", "Test")
    (ruta / "hola.py").write_text("print('hola')\n", encoding="utf-8")
    _git(ruta, "add", "-A")
    _git(ruta, "commit", "-qm", "inicial")

    # tmp_path no está entre las zonas permitidas; se añade solo para el test.
    monkeypatch.setattr(security, "_allowed_roots", lambda: [tmp_path.resolve()])
    return ruta


class TestGuardas:
    def test_no_deja_commit_en_rama_protegida(self, repo):
        g = GitRepo(repo)
        assert g.rama_actual() == "main"
        (repo / "nuevo.py").write_text("x = 1\n", encoding="utf-8")

        r = g.commit("no debería entrar")
        assert not r.ok
        assert "protegida" in r.error
        # Y el commit realmente no ocurrió.
        assert "no debería entrar" not in g.log().salida

    def test_asegurar_rama_saca_de_main(self, repo):
        g = GitRepo(repo)
        r = g.asegurar_rama_de_trabajo("nova/arreglo")
        assert r.ok and r.datos["creada"]
        assert g.rama_actual().startswith("nova/arreglo-")

        # Ya fuera de main, no crea otra: sería una rama por llamada.
        r2 = g.asegurar_rama_de_trabajo("nova/arreglo")
        assert r2.ok and not r2.datos["creada"]

    def test_commit_funciona_en_rama_de_trabajo(self, repo):
        g = GitRepo(repo)
        g.asegurar_rama_de_trabajo()
        (repo / "nuevo.py").write_text("x = 1\n", encoding="utf-8")

        r = g.commit("añadir nuevo.py")
        assert r.ok, r.error
        assert r.datos["sha"]
        assert "añadir nuevo.py" in g.log().salida

    def test_descartar_cambios_exige_confirmacion(self, repo):
        g = GitRepo(repo)                      # sin callback de confirmación
        (repo / "hola.py").write_text("ROTO\n", encoding="utf-8")

        with pytest.raises(ConfirmacionRequerida):
            g.descartar_cambios()
        # El archivo sigue como lo dejamos: no se descartó nada.
        assert (repo / "hola.py").read_text() == "ROTO\n"

    def test_descartar_cambios_con_confirmacion_si_procede(self, repo):
        g = GitRepo(repo, confirmar=lambda motivo, detalle: True)
        (repo / "hola.py").write_text("ROTO\n", encoding="utf-8")

        assert g.descartar_cambios().ok
        assert (repo / "hola.py").read_text() == "print('hola')\n"

    def test_push_force_prohibido_siempre(self, repo):
        # Ni con callback que dice que sí a todo.
        g = GitRepo(repo, confirmar=lambda *a: True)
        r = g._git("push", "--force", "origin", "main")
        assert not r.ok
        assert "prohibido" in r.error

    def test_reset_hard_exige_confirmacion(self, repo):
        g = GitRepo(repo)
        with pytest.raises(ConfirmacionRequerida):
            g.deshacer_ultimo_commit(mantener_cambios=False)

    def test_deshacer_soft_no_pierde_trabajo(self, repo):
        g = GitRepo(repo)
        g.asegurar_rama_de_trabajo()
        (repo / "nuevo.py").write_text("x = 1\n", encoding="utf-8")
        g.commit("temporal")

        assert g.deshacer_ultimo_commit().ok       # soft por defecto
        assert "temporal" not in g.log().salida
        assert (repo / "nuevo.py").exists()        # el trabajo sigue ahí


class TestRutas:
    def test_rechaza_repos_fuera_de_zona_permitida(self, repo, tmp_path, monkeypatch):
        import nova.security as security
        fuera = tmp_path.parent / "fuera-de-zona"
        fuera.mkdir(exist_ok=True)
        # Solo se permite tmp_path; `fuera` es su hermano.
        monkeypatch.setattr(security, "_allowed_roots", lambda: [tmp_path.resolve()])

        with pytest.raises(Exception):
            GitRepo(fuera)

    def test_no_escapa_por_puntos_suspensivos(self, repo, tmp_path, monkeypatch):
        import nova.security as security
        monkeypatch.setattr(security, "_allowed_roots",
                            lambda: [(tmp_path / "proyecto").resolve()])
        with pytest.raises(Exception):
            GitRepo(str(repo / ".." / ".."))


class TestNombresDeRama:
    @pytest.mark.parametrize("entrada,esperado", [
        ("nova/arreglo bonito", "nova/arreglo-bonito"),
        ("../../escape", "escape"),
        ("rama~con^raros:", "ramaconraros"),
        ("  /barras/  ", "barras"),
    ])
    def test_sanea(self, entrada, esperado):
        from nova.vcs.git import _sanear_rama
        assert _sanear_rama(entrada) == esperado

    def test_rama_vacia_se_rechaza(self, repo):
        g = GitRepo(repo)
        assert not g.crear_rama("~^:").ok


class TestLectura:
    def test_estado_detecta_rama_protegida(self, repo):
        g = GitRepo(repo)
        r = g.estado()
        assert r.ok and r.datos["protegida"] and r.datos["limpio"]

    def test_estado_lista_archivos_cambiados(self, repo):
        g = GitRepo(repo)
        (repo / "otro.py").write_text("y = 2\n", encoding="utf-8")
        r = g.estado()
        assert not r.datos["limpio"]
        assert any(a["archivo"] == "otro.py" for a in r.datos["archivos"])

    def test_diff_muestra_el_cambio(self, repo):
        g = GitRepo(repo)
        (repo / "hola.py").write_text("print('adios')\n", encoding="utf-8")
        assert "adios" in g.diff().salida

    def test_commit_vacio_se_rechaza(self, repo):
        g = GitRepo(repo)
        g.asegurar_rama_de_trabajo()
        r = g.commit("sin cambios")
        assert not r.ok and "nada que guardar" in r.error
