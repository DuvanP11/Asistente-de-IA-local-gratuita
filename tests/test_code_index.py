"""
Pruebas del índice de código y de su enganche con Git.

Lo que más importa aquí no es que encuentre resultados —eso depende de si
Ollama está levantado— sino dos cosas que sí son deterministas: que el
troceado respete los límites de las funciones, y que el informe de indexado
diga la verdad. Esto último tiene motivo: la primera versión reportaba 1537
trozos indexados cuando la tabla ni existía y no se había escrito una sola
fila, porque contaba los trozos generados en vez de los guardados.
"""

from __future__ import annotations

import subprocess

import pytest

from nova.code.index import CodeIndex, trocear


FUENTE = '''\
"""Módulo de ejemplo para las pruebas del índice."""

def suma(a, b):
    """Suma dos números."""
    return a + b


class Calculadora:
    """Una calculadora con estado."""

    def __init__(self):
        self.total = 0

    def acumular(self, valor):
        self.total += valor
        return self.total
'''


class TestTroceado:
    def test_python_trocea_por_simbolo(self):
        trozos = trocear("ejemplo.py", FUENTE)
        simbolos = {t.simbolo for t in trozos}
        assert "suma" in simbolos
        assert "Calculadora" in simbolos
        # Los métodos van también por separado: una clase grande como un solo
        # trozo no ayuda a localizar el método concreto.
        assert "Calculadora.acumular" in simbolos

    def test_incluye_el_docstring_del_modulo(self):
        trozos = trocear("ejemplo.py", FUENTE)
        assert any(t.simbolo == "(módulo)" for t in trozos)

    def test_las_lineas_apuntan_al_sitio_correcto(self):
        trozos = trocear("ejemplo.py", FUENTE)
        suma = next(t for t in trozos if t.simbolo == "suma")
        lineas = FUENTE.splitlines()
        # La línea declarada debe contener de verdad la definición.
        assert lineas[suma.linea_inicio - 1].startswith("def suma")
        assert "return a + b" in suma.texto

    def test_python_roto_no_revienta(self):
        # Un archivo a medio escribir es normal mientras se programa: el
        # índice debe degradar a troceado genérico, no fallar.
        trozos = trocear("roto.py", "def incompleta(:\n    pasa algo raro\n" * 6)
        assert isinstance(trozos, list)

    def test_lenguaje_sin_parser_propio(self):
        js = "function saludar(nombre) {\n  return 'hola ' + nombre;\n}\n" * 3
        trozos = trocear("app.js", js)
        assert any(t.simbolo == "saludar" for t in trozos)


@pytest.fixture
def proyecto(tmp_path, monkeypatch, temp_home):
    import nova.security as security
    raiz = tmp_path / "proy"
    (raiz / "src").mkdir(parents=True)
    (raiz / "src" / "ejemplo.py").write_text(FUENTE, encoding="utf-8")
    (raiz / "src" / "otro.py").write_text("def resta(a, b):\n    return a - b\n" * 3,
                                          encoding="utf-8")
    # Debe ignorarse por carpeta excluida.
    (raiz / "node_modules").mkdir()
    (raiz / "node_modules" / "lib.js").write_text("function x(){}\n", encoding="utf-8")
    monkeypatch.setattr(security, "_allowed_roots", lambda: [tmp_path.resolve()])
    return raiz


class TestIndexado:
    def test_informe_coincide_con_lo_realmente_guardado(self, proyecto):
        """El informe no puede decir más de lo que hay en la tabla."""
        idx = CodeIndex(proyecto, proyecto="p")
        r = idx.indexar()
        assert r["ok"] and r["fallidos"] == 0
        stats = idx.stats()
        assert stats["trozos"] == r["trozos"], "el informe miente sobre lo guardado"
        assert stats["archivos"] == r["indexados"]

    def test_ignora_carpetas_excluidas(self, proyecto):
        idx = CodeIndex(proyecto, proyecto="p")
        idx.indexar()
        from nova.persistence.db import get_db
        filas = get_db().query(
            "SELECT DISTINCT archivo FROM code_chunks WHERE proyecto='p'")
        archivos = {f["archivo"] for f in filas}
        assert not any("node_modules" in a for a in archivos)

    def test_reindexar_sin_cambios_no_reprocesa(self, proyecto):
        idx = CodeIndex(proyecto, proyecto="p")
        primera = idx.indexar()
        segunda = idx.indexar()
        assert segunda["indexados"] == 0
        assert segunda["sin_cambios"] == primera["indexados"]

    def test_archivo_modificado_se_reindexa(self, proyecto):
        idx = CodeIndex(proyecto, proyecto="p")
        idx.indexar()
        (proyecto / "src" / "ejemplo.py").write_text(
            FUENTE + "\n\ndef nueva_funcion():\n    return 42\n", encoding="utf-8")
        r = idx.indexar()
        assert r["indexados"] == 1
        from nova.persistence.db import get_db
        filas = get_db().query(
            "SELECT simbolo FROM code_chunks WHERE proyecto='p'")
        assert "nueva_funcion" in {f["simbolo"] for f in filas}

    def test_archivo_borrado_sale_del_indice(self, proyecto):
        idx = CodeIndex(proyecto, proyecto="p")
        idx.indexar()
        (proyecto / "src" / "otro.py").unlink()
        r = idx.indexar()
        assert r["eliminados"] == 1
        from nova.persistence.db import get_db
        filas = get_db().query(
            "SELECT DISTINCT archivo FROM code_chunks WHERE proyecto='p'")
        assert "src/otro.py" not in {f["archivo"] for f in filas}

    def test_busqueda_lexica_encuentra_sin_ollama(self, proyecto, offline):
        """Sin embeddings debe caer a FTS5 y seguir sirviendo."""
        idx = CodeIndex(proyecto, proyecto="p")
        idx.indexar()
        hits = idx.buscar("Calculadora acumular")
        assert hits
        assert any("ejemplo.py" in h.archivo for h in hits)

    def test_no_toca_la_memoria_personal(self, proyecto):
        """El código va a su tabla; los recuerdos del usuario a la suya."""
        from nova.persistence.db import get_db
        db = get_db()
        antes = db.query_one("SELECT COUNT(*) AS c FROM semantic_memory")["c"]
        CodeIndex(proyecto, proyecto="p").indexar()
        despues = db.query_one("SELECT COUNT(*) AS c FROM semantic_memory")["c"]
        assert antes == despues


class TestEngancheGit:
    """Etapa 3: el ciclo de código deja rama y commit."""

    @pytest.fixture
    def repo_git(self, tmp_path, monkeypatch, temp_home):
        import nova.security as security
        raiz = tmp_path / "conrepo"
        raiz.mkdir()
        for args in (("init", "-q"), ("symbolic-ref", "HEAD", "refs/heads/main"),
                     ("config", "user.email", "t@t.local"), ("config", "user.name", "T")):
            subprocess.run(["git", *args], cwd=raiz, capture_output=True)
        (raiz / "s.py").write_text("print('v1')\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=raiz, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "inicial"], cwd=raiz, capture_output=True)
        monkeypatch.setattr(security, "_allowed_roots", lambda: [tmp_path.resolve()])
        return raiz

    def _rama(self, raiz) -> str:
        r = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                           cwd=raiz, capture_output=True, text=True)
        return r.stdout.strip()

    def test_saca_de_main_antes_de_escribir(self, repo_git):
        from nova.workflows.code_loop import CodeLoop
        objetivo = repo_git / "s.py"
        repo = CodeLoop()._preparar_rama(objetivo, "arreglar el saludo", lambda *a: None)
        assert repo is not None
        assert self._rama(repo_git) != "main"
        assert self._rama(repo_git).startswith("nova/arreglar-el-saludo")

    def test_commit_queda_registrado(self, repo_git):
        from nova.workflows.code_loop import CodeLoop
        cl = CodeLoop()
        objetivo = repo_git / "s.py"
        repo = cl._preparar_rama(objetivo, "cambiar salida", lambda *a: None)
        objetivo.write_text("print('v2')\n", encoding="utf-8")
        cl._commit(repo, objetivo, "cambiar salida", lambda *a: None)

        log = subprocess.run(["git", "log", "--oneline"], cwd=repo_git,
                             capture_output=True, text=True).stdout
        assert "nova: cambiar salida" in log

    def test_carpeta_sin_git_no_estorba(self, tmp_path, monkeypatch, temp_home):
        """Sin repo, el ciclo sigue como siempre: versionar es opcional."""
        import nova.security as security
        raiz = tmp_path / "singit"
        raiz.mkdir()
        (raiz / "s.py").write_text("print(1)\n", encoding="utf-8")
        monkeypatch.setattr(security, "_allowed_roots", lambda: [tmp_path.resolve()])

        from nova.workflows.code_loop import CodeLoop
        assert CodeLoop()._preparar_rama(raiz / "s.py", "algo", lambda *a: None) is None

    def test_se_puede_apagar(self, repo_git, monkeypatch):
        from nova.workflows.code_loop import CodeLoop
        cl = CodeLoop()
        monkeypatch.setattr(cl._settings, "code_git_integration", False)
        assert cl._preparar_rama(repo_git / "s.py", "algo", lambda *a: None) is None
        assert self._rama(repo_git) == "main"      # ni siquiera creó rama
