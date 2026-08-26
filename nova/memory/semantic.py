"""
Memoria semántica: recuperar por significado, no por palabra exacta.

Tres backends, elegidos por `VECTOR_BACKEND` y por lo que haya instalado:

  chroma  → ChromaDB persistente. Lo mejor si está instalado.
  sqlite  → tabla `semantic_memory` + FTS5, con embeddings de Ollama si hay.
            Sin dependencias extra: SQLite y FTS5 vienen con Python.
  off     → desactivada. `search()` devuelve [] y nadie se entera.

El modo `auto` (defecto) intenta chroma, cae a sqlite, y si todo falla se
apaga sola. Nunca lanza hacia arriba: una memoria caída no puede tumbar a Nova.

Sobre la búsqueda en el modo sqlite: si Ollama está disponible se usan
embeddings reales (coseno sobre vectores de `nomic-embed-text`); si no, se
usa FTS5, que es búsqueda léxica. Peor, pero infinitamente mejor que nada, y
la transición es transparente para quien llama.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("memory")


@dataclass
class MemoryHit:
    """Un resultado de búsqueda."""
    id: str
    text: str
    score: float
    metadata: dict

    def __repr__(self) -> str:
        return f"<MemoryHit {self.score:.3f} {self.text[:60]!r}>"


def _filtrar_vetados(hits: list["MemoryHit"]) -> list["MemoryHit"]:
    """Quita de los resultados los temas que Duvan pidió no volver a oír.

    Se filtra al buscar y no al indexar: lo indexado es histórico de
    conversación, y borrarlo entero rompería la recuperación de sesiones
    que solo lo mencionan de pasada. Lo que importa es que `nova_recall`
    nunca lo devuelva como algo vigente.
    """
    try:
        from memory.veto import esta_vetado
    except Exception:
        return hits
    return [h for h in hits if not esta_vetado(h.text)]


def _pack(vector: list[float]) -> bytes:
    """Vector → BLOB. float32 basta y ocupa la mitad que float64."""
    return struct.pack(f"{len(vector)}f", *vector)


def _unpack(blob: bytes) -> list[float]:
    if not blob:
        return []
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _make_id(text: str, metadata: dict | None = None) -> str:
    """ID determinista: reindexar el mismo texto actualiza, no duplica."""
    key = text.strip() + "|" + json.dumps(metadata or {}, sort_keys=True, default=str)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


class SemanticMemory:
    """Índice semántico con degradación en cascada."""

    def __init__(self):
        from nova.settings import get_settings
        self._settings = get_settings()
        self._lock = threading.RLock()
        self._backend = "off"
        self._collection = None
        self._embed_cache: dict[str, list[float]] = {}
        self._embed_cache_max = 512
        self._embed_failures = 0
        self._init_backend()

    # ── Arranque del backend ──────────────────────────────────────────

    def _init_backend(self) -> None:
        s = self._settings
        if not s.enable_memory or not s.enable_semantic_memory or s.vector_backend == "off":
            self._backend = "off"
            _log.info("Memoria semántica desactivada por configuración")
            return

        if s.vector_backend in ("auto", "chroma"):
            if self._try_chroma():
                return
            if s.vector_backend == "chroma":
                _log.warning("ChromaDB pedido pero no disponible; uso SQLite")

        if self._try_sqlite():
            return

        self._backend = "off"
        _log.warning("Sin backend semántico disponible; la memoria semántica queda apagada")

    def _try_chroma(self) -> bool:
        try:
            import chromadb                       # import perezoso: es pesado
            from chromadb.config import Settings as ChromaSettings

            self._settings.vector_dir.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(
                path=str(self._settings.vector_dir),
                settings=ChromaSettings(anonymized_telemetry=False, allow_reset=False),
            )
            self._collection = client.get_or_create_collection(
                name="nova_memory",
                metadata={"hnsw:space": "cosine"},
            )
            self._backend = "chroma"
            _log.info("Memoria semántica: ChromaDB en %s", self._settings.vector_dir)
            return True
        except ImportError:
            _log.info("ChromaDB no instalado (pip install chromadb para activarlo)")
            return False
        except Exception as exc:
            _log.warning("ChromaDB no arrancó: %r", exc)
            return False

    def _try_sqlite(self) -> bool:
        try:
            from nova.persistence.db import get_db
            get_db().query_one("SELECT COUNT(*) AS c FROM semantic_memory")
            self._backend = "sqlite"
            _log.info("Memoria semántica: SQLite + FTS5")
            return True
        except Exception as exc:
            _log.warning("Backend SQLite semántico no disponible: %r", exc)
            return False

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def enabled(self) -> bool:
        return self._backend != "off"

    # ── Embeddings ────────────────────────────────────────────────────

    def _embed(self, text: str) -> list[float]:
        """Vector para un texto, con caché en RAM.

        La caché evita recalcular el vector del mismo texto una y otra vez —
        pasa constantemente al reindexar la memoria estructurada, que casi
        siempre está igual que la vez anterior.

        Tras 3 fallos seguidos deja de intentarlo: si Ollama no está, insistir
        en cada guardado añadiría 5 s de timeout a cada operación.
        """
        if not text:
            return []
        if self._embed_failures >= 3:
            return []

        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._lock:
            cached = self._embed_cache.get(key)
            if cached is not None:
                return cached

        try:
            from nova.brain.ollama_client import get_ollama
            client = get_ollama()
            if not client.is_available():
                self._embed_failures += 1
                return []
            vectors = client.embed(text[:8000])
            vector = vectors[0] if vectors else []
            self._embed_failures = 0
        except Exception as exc:
            self._embed_failures += 1
            _log.debug("embedding falló (%d): %r", self._embed_failures, exc)
            return []

        if vector:
            with self._lock:
                if len(self._embed_cache) >= self._embed_cache_max:
                    # FIFO simple: más que suficiente y sin dependencias.
                    self._embed_cache.pop(next(iter(self._embed_cache)), None)
                self._embed_cache[key] = vector
        return vector

    # ── Escritura ─────────────────────────────────────────────────────

    def add(self, text: str, metadata: dict | None = None,
            doc_id: str | None = None) -> str | None:
        """Indexa un texto. Devuelve su id, o None si no se pudo."""
        if not self.enabled or not text or not text.strip():
            return None

        text = text.strip()[:8000]
        meta = dict(metadata or {})
        meta.setdefault("created_at", time.time())
        meta.setdefault("source", "nova")
        doc_id = doc_id or _make_id(text, {"source": meta.get("source")})

        try:
            if self._backend == "chroma":
                embedding = self._embed(text)
                kwargs: dict[str, Any] = {
                    "ids": [doc_id],
                    "documents": [text],
                    # Chroma no admite valores None ni anidados en metadata.
                    "metadatas": [{k: v for k, v in meta.items()
                                   if isinstance(v, (str, int, float, bool))}],
                }
                if embedding:
                    kwargs["embeddings"] = [embedding]
                self._collection.upsert(**kwargs)
                return doc_id

            if self._backend == "sqlite":
                from nova.persistence.db import get_db
                db = get_db()
                embedding = self._embed(text)
                db.execute(
                    "INSERT INTO semantic_memory (id, text, metadata, embedding, created_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "text=excluded.text, metadata=excluded.metadata, "
                    "embedding=excluded.embedding",
                    (doc_id, text, json.dumps(meta, ensure_ascii=False, default=str),
                     _pack(embedding) if embedding else None, time.time()),
                )
                # El índice FTS no tiene ON CONFLICT: se borra y se reinserta.
                db.execute("DELETE FROM semantic_fts WHERE id=?", (doc_id,))
                db.execute("INSERT INTO semantic_fts (id, text) VALUES (?,?)",
                           (doc_id, text))
                return doc_id
        except Exception as exc:
            _log.error("No pude indexar en memoria semántica: %r", exc)
        return None

    def add_many(self, items: list[tuple[str, dict]]) -> int:
        count = 0
        for text, meta in items:
            if self.add(text, meta):
                count += 1
        return count

    # ── Lectura ───────────────────────────────────────────────────────

    def search(self, query: str, top_k: int | None = None,
               where: dict | None = None,
               aplicar_veto: bool = True) -> list[MemoryHit]:
        """Busca por significado. Devuelve [] ante cualquier problema.

        `aplicar_veto=False` solo para purgar: el borrado necesita ver lo
        que el filtro esconde, o dejaría el rastro dentro para siempre.
        """
        if not self.enabled or not query or not query.strip():
            return []

        top_k = top_k or self._settings.semantic_top_k

        try:
            if self._backend == "chroma":
                hits = self._search_chroma(query, top_k, where)
            elif self._backend == "sqlite":
                hits = self._search_sqlite(query, top_k)
            else:
                return []
            return _filtrar_vetados(hits) if aplicar_veto else hits
        except Exception as exc:
            _log.error("Búsqueda semántica falló: %r", exc)
        return []

    def _search_chroma(self, query: str, top_k: int,
                       where: dict | None) -> list[MemoryHit]:
        embedding = self._embed(query)
        kwargs: dict[str, Any] = {"n_results": top_k}
        if where:
            kwargs["where"] = where
        if embedding:
            kwargs["query_embeddings"] = [embedding]
        else:
            kwargs["query_texts"] = [query]

        result = self._collection.query(**kwargs)
        hits: list[MemoryHit] = []
        ids = (result.get("ids") or [[]])[0]
        docs = (result.get("documents") or [[]])[0]
        metas = (result.get("metadatas") or [[]])[0]
        dists = (result.get("distances") or [[]])[0]
        for i, doc_id in enumerate(ids):
            distance = dists[i] if i < len(dists) else 1.0
            hits.append(MemoryHit(
                id=doc_id,
                text=docs[i] if i < len(docs) else "",
                score=max(0.0, 1.0 - float(distance)),   # coseno → similitud
                metadata=metas[i] if i < len(metas) else {},
            ))
        return hits

    def _search_sqlite(self, query: str, top_k: int) -> list[MemoryHit]:
        from nova.persistence.db import get_db
        db = get_db()
        query_vector = self._embed(query)

        if query_vector:
            # Con embeddings: se recorre todo y se ordena por coseno.
            # Es O(n), pero para memoria personal (miles de filas, no millones)
            # tarda milisegundos y evita meter un índice vectorial entero.
            rows = db.query(
                "SELECT id, text, metadata, embedding FROM semantic_memory "
                "WHERE embedding IS NOT NULL ORDER BY created_at DESC LIMIT 5000"
            )
            scored = []
            for row in rows:
                vector = _unpack(row["embedding"])
                score = _cosine(query_vector, vector)
                if score > 0.15:      # por debajo de esto es ruido
                    scored.append((score, row))
            scored.sort(key=lambda t: t[0], reverse=True)
            if scored:
                return [
                    MemoryHit(
                        id=row["id"], text=row["text"], score=score,
                        metadata=_safe_json(row["metadata"]),
                    )
                    for score, row in scored[:top_k]
                ]

        # Sin embeddings (o sin resultados): búsqueda léxica con FTS5.
        safe = _fts_escape(query)
        if not safe:
            return []
        rows = db.query(
            "SELECT m.id, m.text, m.metadata, bm25(semantic_fts) AS rank "
            "FROM semantic_fts f JOIN semantic_memory m ON m.id = f.id "
            "WHERE semantic_fts MATCH ? ORDER BY rank LIMIT ?",
            (safe, top_k),
        )
        return [
            MemoryHit(
                id=row["id"], text=row["text"],
                # bm25 devuelve negativo y menor = mejor; se normaliza a 0-1.
                score=min(1.0, 1.0 / (1.0 + abs(float(row["rank"] or 0)))),
                metadata=_safe_json(row["metadata"]),
            )
            for row in rows
        ]

    def context_for(self, query: str, max_chars: int = 1200,
                    top_k: int | None = None) -> str:
        """Bloque de texto listo para inyectar en un prompt.

        Corta por `max_chars` porque el prompt del sistema de Gemini Live ya
        va cargado: pasarse aquí es empujar fuera cosas más importantes.
        """
        hits = self.search(query, top_k=top_k)
        if not hits:
            return ""
        lines = ["[MEMORIA RELEVANTE — contexto recuperado, úsalo con naturalidad]"]
        total = len(lines[0])
        for hit in hits:
            source = hit.metadata.get("source", "")
            entry = f"- {hit.text}" + (f"  ({source})" if source else "")
            if total + len(entry) > max_chars:
                break
            lines.append(entry)
            total += len(entry)
        return "\n".join(lines) + "\n" if len(lines) > 1 else ""

    # ── Mantenimiento ─────────────────────────────────────────────────

    def delete(self, doc_id: str) -> bool:
        if not self.enabled:
            return False
        try:
            if self._backend == "chroma":
                self._collection.delete(ids=[doc_id])
                return True
            if self._backend == "sqlite":
                from nova.persistence.db import get_db
                db = get_db()
                db.execute("DELETE FROM semantic_memory WHERE id=?", (doc_id,))
                db.execute("DELETE FROM semantic_fts WHERE id=?", (doc_id,))
                return True
        except Exception as exc:
            _log.error("Borrado semántico falló: %r", exc)
        return False

    def count(self) -> int:
        if not self.enabled:
            return 0
        try:
            if self._backend == "chroma":
                return int(self._collection.count())
            if self._backend == "sqlite":
                from nova.persistence.db import get_db
                row = get_db().query_one("SELECT COUNT(*) AS c FROM semantic_memory")
                return int(row["c"]) if row else 0
        except Exception:
            pass
        return 0

    def stats(self) -> dict:
        return {
            "backend": self._backend,
            "enabled": self.enabled,
            "documents": self.count(),
            "embed_cache": len(self._embed_cache),
            "embed_failures": self._embed_failures,
        }


def _safe_json(raw: str | None) -> dict:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _fts_escape(query: str) -> str:
    """Convierte texto libre en una consulta FTS5 válida.

    Sin esto, una pregunta normal como «¿qué dijo del proyecto?» revienta el
    parser de FTS5 por los signos. Se extraen palabras y se unen con OR.
    """
    import re
    words = re.findall(r"\w{2,}", query, flags=re.UNICODE)
    if not words:
        return ""
    return " OR ".join(f'"{w}"' for w in words[:12])


_memory: SemanticMemory | None = None
_memory_lock = threading.Lock()


def get_semantic_memory() -> SemanticMemory:
    global _memory
    if _memory is not None:
        return _memory
    with _memory_lock:
        if _memory is None:
            _memory = SemanticMemory()
    return _memory
