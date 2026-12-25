"""
Índice de código para búsqueda semántica sobre proyectos enteros.

Flux ya sabía buscar en su memoria (`nova/memory/semantic.py`), pero no en el
código de un proyecto. Sin esto, «¿dónde se valida el token?» solo se podía
responder leyendo archivos a mano, que es justo lo que no escala cuando el
repositorio tiene quince mil líneas.

Decisiones que importan
-----------------------
**Tabla propia, no `semantic_memory`.** Ahí viven los recuerdos personales, y
mezclarlos haría que preguntar «¿qué sabes de mí?» devolviera funciones.
Además el código se reindexa entero cuando cambia un archivo; ese borrado
masivo no puede compartir tabla con la memoria del usuario.

**Troceado por símbolo, no por líneas.** Cortar cada 50 líneas parte funciones
por la mitad y produce fragmentos que no significan nada por separado. Aquí
cada trozo es una función, una clase o un método completo, con su nombre. Para
Python se usa el AST; para el resto, expresiones regulares por lenguaje, que
aciertan menos pero no requieren un parser por cada uno.

**Embeddings opcionales.** Si Ollama responde, la búsqueda es semántica. Si no,
cae a FTS5 (léxica). Peor, pero disponible siempre, y la transición es
transparente para quien llama — el mismo criterio que ya sigue la memoria.

**Reindexado incremental.** Se guarda el hash de cada archivo: los que no han
cambiado no se vuelven a procesar. Reindexar un proyecto sin cambios cuesta
leer los archivos y comparar hashes, no calcular cientos de embeddings.
"""

from __future__ import annotations

import ast
import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("code")

# Extensiones que se indexan. Fuera queda todo lo binario y lo generado.
EXTENSIONES = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".rb", ".go", ".rs", ".java",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".php", ".swift", ".kt", ".scala",
    ".sh", ".bash", ".zsh", ".sql", ".html", ".css", ".scss", ".vue",
    ".yaml", ".yml", ".toml", ".json", ".md",
}

# Carpetas que nunca se indexan: dependencias, artefactos y datos.
CARPETAS_EXCLUIDAS = {
    ".git", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build",
    ".next", ".nuxt", "target", "vendor", "site-packages", ".tox",
    "browser_profiles", "data", "logs", ".obsidian",
}

MAX_BYTES_ARCHIVO = 400_000     # más que esto casi siempre es generado
MAX_CHARS_TROZO = 4_000
# Solo se aplica a bloques SIN nombre. Una función con nombre se indexa
# siempre, por corta que sea: el nombre es justo lo que se busca, y descartar
# `def nueva_funcion(): return 42` por tener 34 caracteres la hace invisible.
MIN_CHARS_TROZO = 40


@dataclass
class Trozo:
    """Un fragmento indexable: normalmente una función o una clase."""
    archivo: str
    simbolo: str
    texto: str
    linea_inicio: int
    linea_fin: int


@dataclass
class Coincidencia:
    archivo: str
    simbolo: str
    texto: str
    linea_inicio: int
    linea_fin: int
    score: float

    def ubicacion(self) -> str:
        """`ruta:linea` — pegable en un editor."""
        return f"{self.archivo}:{self.linea_inicio}"


# ── Troceado ──────────────────────────────────────────────────────────

def _trocear_python(ruta: str, fuente: str) -> list[Trozo]:
    """Usa el AST: para Python no hay excusa para adivinar con regex."""
    try:
        arbol = ast.parse(fuente)
    except SyntaxError:
        return _trocear_generico(ruta, fuente)

    lineas = fuente.splitlines()
    trozos: list[Trozo] = []

    def añadir(nodo, prefijo: str = "") -> None:
        inicio = getattr(nodo, "lineno", 1)
        fin = getattr(nodo, "end_lineno", inicio) or inicio
        nombre = f"{prefijo}{getattr(nodo, 'name', '?')}"
        texto = "\n".join(lineas[inicio - 1:fin])
        if len(texto) > MAX_CHARS_TROZO:
            texto = texto[:MAX_CHARS_TROZO] + "\n# … (recortado)"
        if nombre or len(texto) >= MIN_CHARS_TROZO:
            trozos.append(Trozo(ruta, nombre, texto, inicio, fin))

    for nodo in arbol.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            añadir(nodo)
        elif isinstance(nodo, ast.ClassDef):
            añadir(nodo)
            # Los métodos también por separado: una clase de 500 líneas como
            # un solo trozo no ayuda a encontrar el método concreto.
            for hijo in nodo.body:
                if isinstance(hijo, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    añadir(hijo, prefijo=f"{nodo.name}.")

    # El docstring del módulo suele decir para qué existe el archivo: es de lo
    # más útil que hay al buscar «dónde está la lógica de X».
    doc = ast.get_docstring(arbol)
    if doc and len(doc) >= MIN_CHARS_TROZO:
        trozos.append(Trozo(ruta, "(módulo)", doc[:MAX_CHARS_TROZO], 1, 1))

    return trozos or _trocear_generico(ruta, fuente)


_PATRONES = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?"
    r"(?:function\s+(?P<fn>\w+)"
    r"|(?:class|interface|struct|enum)\s+(?P<cls>\w+)"
    r"|(?:const|let|var)\s+(?P<cst>\w+)\s*=\s*(?:async\s*)?\("
    r"|(?:func|fn|def|sub)\s+(?P<f2>\w+)"
    r"|(?:public|private|protected)?\s*\w[\w<>\[\]]*\s+(?P<m>\w+)\s*\([^;]*\)\s*\{)",
    re.MULTILINE,
)


def _trocear_generico(ruta: str, fuente: str) -> list[Trozo]:
    """Corta por definiciones detectadas; si no hay, por bloques de líneas."""
    lineas = fuente.splitlines()
    marcas: list[tuple[int, str]] = []
    for m in _PATRONES.finditer(fuente):
        nombre = m.group("fn") or m.group("cls") or m.group("cst") or m.group("f2") or m.group("m")
        if nombre:
            marcas.append((fuente[:m.start()].count("\n") + 1, nombre))

    trozos: list[Trozo] = []
    if marcas:
        for i, (linea, nombre) in enumerate(marcas):
            fin = marcas[i + 1][0] - 1 if i + 1 < len(marcas) else len(lineas)
            texto = "\n".join(lineas[linea - 1:fin])[:MAX_CHARS_TROZO]
            if texto.strip():
                trozos.append(Trozo(ruta, nombre, texto, linea, fin))
        return trozos

    # Sin estructura reconocible (Markdown, SQL, configuración): bloques.
    paso = 60
    for i in range(0, len(lineas), paso):
        texto = "\n".join(lineas[i:i + paso])[:MAX_CHARS_TROZO]
        if len(texto.strip()) >= MIN_CHARS_TROZO:
            trozos.append(Trozo(ruta, "", texto, i + 1, min(i + paso, len(lineas))))
    return trozos


def trocear(ruta_relativa: str, fuente: str) -> list[Trozo]:
    if ruta_relativa.endswith(".py"):
        trozos = _trocear_python(ruta_relativa, fuente)
    else:
        trozos = _trocear_generico(ruta_relativa, fuente)

    # Red de seguridad: un archivo cuyas funciones son todas más cortas que
    # MIN_CHARS_TROZO se quedaba sin un solo trozo y desaparecía del índice
    # entero, en silencio. Un archivo pequeño es menos interesante, pero tiene
    # que seguir siendo encontrable.
    if not trozos and fuente.strip():
        trozos = [Trozo(ruta_relativa, "(archivo)", fuente[:MAX_CHARS_TROZO],
                        1, len(fuente.splitlines()) or 1)]
    return trozos


# ── Índice ────────────────────────────────────────────────────────────

class CodeIndex:
    """Índice de un proyecto. Reutiliza la BD y los embeddings de Flux."""

    def __init__(self, raiz: str | Path, proyecto: str | None = None):
        from nova import security
        self.raiz = security.resolve_path(raiz, must_exist=True)
        security.assert_path(self.raiz)
        self.proyecto = proyecto or self.raiz.name

    # ── Recorrido ─────────────────────────────────────────────────────

    def _archivos(self):
        for ruta in self.raiz.rglob("*"):
            if not ruta.is_file() or ruta.suffix.lower() not in EXTENSIONES:
                continue
            if any(p in CARPETAS_EXCLUIDAS for p in ruta.parts):
                continue
            try:
                if ruta.stat().st_size > MAX_BYTES_ARCHIVO:
                    continue
            except OSError:
                continue
            yield ruta

    # ── Escritura ─────────────────────────────────────────────────────

    def indexar(self, forzar: bool = False) -> dict:
        """Indexa el proyecto. Solo procesa lo que cambió."""
        from nova.persistence.db import get_db
        db = get_db()

        conocidos = {}
        try:
            for fila in db.query(
                    "SELECT archivo, hash_archivo FROM code_chunks WHERE proyecto=? "
                    "GROUP BY archivo", (self.proyecto,)):
                conocidos[fila["archivo"]] = fila["hash_archivo"]
        except Exception as exc:
            _log.warning("no pude leer el índice previo: %r", exc)

        indexados = omitidos = trozos_total = fallidos = 0
        vistos: set[str] = set()

        for ruta in self._archivos():
            rel = str(ruta.relative_to(self.raiz))
            vistos.add(rel)
            try:
                fuente = ruta.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue

            h = hashlib.sha256(fuente.encode("utf-8")).hexdigest()[:16]
            if not forzar and conocidos.get(rel) == h:
                omitidos += 1
                continue

            trozos = trocear(rel, fuente)
            if not trozos:
                continue

            # El archivo se reemplaza entero: es lo único que garantiza que no
            # queden trozos de una versión anterior mezclados con la nueva.
            self._borrar_archivo(db, rel)
            # Se cuentan las escrituras que DE VERDAD ocurrieron. Contar los
            # trozos generados en su lugar hacía que una tabla ausente
            # produjera un informe de éxito con miles de trozos y cero filas
            # escritas: el peor fallo posible, porque no parece un fallo.
            guardados = sum(1 for t in trozos if self._guardar(db, t, h))
            if guardados:
                indexados += 1
                trozos_total += guardados
            fallidos += len(trozos) - guardados

        # Archivos borrados del disco que seguían en el índice.
        huerfanos = set(conocidos) - vistos
        for rel in huerfanos:
            self._borrar_archivo(db, rel)

        if fallidos:
            # A nivel error, no debug: que no se escriba lo que se pidió
            # escribir no es un detalle de diagnóstico.
            _log.error("Índice de %s: %d trozos NO se pudieron guardar. "
                       "¿Falta la migración de code_chunks?", self.proyecto, fallidos)
        _log.info("Índice de %s: %d archivos nuevos/cambiados, %d sin cambios, "
                  "%d trozos, %d eliminados",
                  self.proyecto, indexados, omitidos, trozos_total, len(huerfanos))
        return {
            "proyecto": self.proyecto,
            "indexados": indexados,
            "sin_cambios": omitidos,
            "trozos": trozos_total,
            "fallidos": fallidos,
            "eliminados": len(huerfanos),
            "ok": fallidos == 0,
        }

    def _borrar_archivo(self, db, rel: str) -> None:
        try:
            filas = db.query(
                "SELECT id FROM code_chunks WHERE proyecto=? AND archivo=?",
                (self.proyecto, rel))
            for fila in filas:
                db.execute("DELETE FROM code_fts WHERE id=?", (fila["id"],))
            db.execute("DELETE FROM code_chunks WHERE proyecto=? AND archivo=?",
                       (self.proyecto, rel))
        except Exception as exc:
            _log.debug("no pude limpiar %s: %r", rel, exc)

    def _guardar(self, db, t: Trozo, hash_archivo: str) -> bool:
        doc_id = hashlib.sha256(
            f"{self.proyecto}|{t.archivo}|{t.simbolo}|{t.linea_inicio}".encode()
        ).hexdigest()[:24]
        vector = _embed(f"{t.archivo} {t.simbolo}\n{t.texto}")
        try:
            db.execute(
                "INSERT INTO code_chunks (id, proyecto, archivo, linea_inicio, "
                "linea_fin, simbolo, texto, embedding, hash_archivo, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "texto=excluded.texto, embedding=excluded.embedding, "
                "linea_fin=excluded.linea_fin, hash_archivo=excluded.hash_archivo",
                (doc_id, self.proyecto, t.archivo, t.linea_inicio, t.linea_fin,
                 t.simbolo, t.texto, _pack(vector) if vector else None,
                 hash_archivo, time.time()))
            db.execute("DELETE FROM code_fts WHERE id=?", (doc_id,))
            db.execute("INSERT INTO code_fts (id, texto, simbolo, archivo) "
                       "VALUES (?,?,?,?)", (doc_id, t.texto, t.simbolo, t.archivo))
            return True
        except Exception as exc:
            _log.debug("no pude indexar %s:%s — %r", t.archivo, t.simbolo, exc)
            return False

    # ── Lectura ───────────────────────────────────────────────────────

    def buscar(self, consulta: str, top_k: int = 8) -> list[Coincidencia]:
        """Busca por significado si hay embeddings; si no, por texto."""
        from nova.persistence.db import get_db
        db = get_db()
        if not consulta or not consulta.strip():
            return []

        vector = _embed(consulta)
        if vector:
            try:
                filas = db.query(
                    "SELECT archivo, simbolo, texto, linea_inicio, linea_fin, embedding "
                    "FROM code_chunks WHERE proyecto=? AND embedding IS NOT NULL",
                    (self.proyecto,))
                puntuados = []
                for fila in filas:
                    s = _coseno(vector, _unpack(fila["embedding"]))
                    if s > 0.15:
                        puntuados.append((s, fila))
                if puntuados:
                    puntuados.sort(key=lambda t: t[0], reverse=True)
                    return [_a_coincidencia(f, s) for s, f in puntuados[:top_k]]
            except Exception as exc:
                _log.debug("búsqueda vectorial falló: %r", exc)

        # FTS5: las preguntas en lenguaje natural rompen su parser por los
        # signos, así que se extraen palabras y se unen con OR.
        palabras = re.findall(r"\w{2,}", consulta, flags=re.UNICODE)[:12]
        if not palabras:
            return []
        try:
            filas = db.query(
                "SELECT c.archivo, c.simbolo, c.texto, c.linea_inicio, c.linea_fin, "
                "bm25(code_fts) AS rank FROM code_fts f "
                "JOIN code_chunks c ON c.id = f.id "
                "WHERE code_fts MATCH ? AND c.proyecto = ? ORDER BY rank LIMIT ?",
                (" OR ".join(f'"{p}"' for p in palabras), self.proyecto, top_k))
            return [_a_coincidencia(f, min(1.0, 1.0 / (1.0 + abs(float(f["rank"] or 0)))))
                    for f in filas]
        except Exception as exc:
            _log.debug("búsqueda léxica falló: %r", exc)
            return []

    def contexto_para(self, consulta: str, max_chars: int = 4000) -> str:
        """Bloque listo para inyectar en el prompt de un agente."""
        hits = self.buscar(consulta)
        if not hits:
            return ""
        partes = [f"[CÓDIGO RELEVANTE EN {self.proyecto}]"]
        total = len(partes[0])
        for h in hits:
            bloque = f"\n── {h.ubicacion()}  {h.simbolo}\n{h.texto}"
            if total + len(bloque) > max_chars:
                break
            partes.append(bloque)
            total += len(bloque)
        return "\n".join(partes) + "\n" if len(partes) > 1 else ""

    def stats(self) -> dict:
        from nova.persistence.db import get_db
        try:
            fila = get_db().query_one(
                "SELECT COUNT(*) AS trozos, COUNT(DISTINCT archivo) AS archivos, "
                "SUM(embedding IS NOT NULL) AS con_vector "
                "FROM code_chunks WHERE proyecto=?", (self.proyecto,))
            return {
                "proyecto": self.proyecto,
                "archivos": fila["archivos"] or 0,
                "trozos": fila["trozos"] or 0,
                "con_embedding": fila["con_vector"] or 0,
            }
        except Exception:
            return {"proyecto": self.proyecto, "archivos": 0, "trozos": 0}


# ── Utilidades ────────────────────────────────────────────────────────

def _a_coincidencia(fila, score: float) -> Coincidencia:
    return Coincidencia(
        archivo=fila["archivo"], simbolo=fila["simbolo"] or "",
        texto=fila["texto"], linea_inicio=fila["linea_inicio"],
        linea_fin=fila["linea_fin"], score=float(score))


def _embed(texto: str) -> list[float]:
    """Vector del texto, o [] si Ollama no está. Nunca lanza."""
    try:
        from nova.settings import get_settings
        if not get_settings().enable_semantic_memory:
            return []
        from nova.brain.ollama_client import get_ollama
        cliente = get_ollama()
        if not cliente.is_available():
            return []
        vectores = cliente.embed(texto[:8000])
        return vectores[0] if vectores else []
    except Exception:
        return []


def _pack(vector: list[float]) -> bytes:
    import struct
    return struct.pack(f"{len(vector)}f", *vector)


def _unpack(blob) -> list[float]:
    import struct
    if not blob:
        return []
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def _coseno(a: list[float], b: list[float]) -> float:
    import math
    if not a or not b or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def indexar_proyecto(raiz: str | Path, forzar: bool = False) -> dict:
    return CodeIndex(raiz).indexar(forzar=forzar)


def buscar_en_proyecto(raiz: str | Path, consulta: str, top_k: int = 8):
    return CodeIndex(raiz).buscar(consulta, top_k=top_k)


__all__ = ["CodeIndex", "Coincidencia", "Trozo", "trocear",
           "indexar_proyecto", "buscar_en_proyecto"]
