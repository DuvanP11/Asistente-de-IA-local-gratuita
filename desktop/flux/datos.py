"""Datos locales: conversaciones, mensajes, memoria, ajustes y uso (SQLite)."""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path


def carpeta_datos() -> Path:
    base = os.environ.get("FLUX_DATOS") or os.path.join(
        os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share"), "Flux")
    ruta = Path(base)
    ruta.mkdir(parents=True, exist_ok=True)
    return ruta


ESQUEMA = """
CREATE TABLE IF NOT EXISTS conversaciones(
  id INTEGER PRIMARY KEY, titulo TEXT NOT NULL, proyecto TEXT, creada REAL, tocada REAL);
CREATE TABLE IF NOT EXISTS mensajes(
  id INTEGER PRIMARY KEY, conv INTEGER NOT NULL REFERENCES conversaciones(id) ON DELETE CASCADE,
  cuerpo TEXT NOT NULL, creado REAL);
CREATE INDEX IF NOT EXISTS i_mensajes ON mensajes(conv, id);
CREATE TABLE IF NOT EXISTS memoria(id INTEGER PRIMARY KEY, texto TEXT NOT NULL UNIQUE, creada REAL);
CREATE TABLE IF NOT EXISTS ajustes(clave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS uso(dia TEXT, proveedor TEXT, peticiones INTEGER, PRIMARY KEY(dia, proveedor));
"""


class Datos:
    def __init__(self, archivo=None):
        self._db = sqlite3.connect(archivo or carpeta_datos() / "flux.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._cierre = threading.RLock()
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(ESQUEMA)

    def _q(self, sql, *args):
        with self._cierre, self._db:
            cur = self._db.execute(sql, args)
            return cur.fetchall() if cur.description else cur.lastrowid

    # conversaciones
    def crear(self, titulo, proyecto=None):
        t = time.time()
        return self._q("INSERT INTO conversaciones(titulo,proyecto,creada,tocada) VALUES(?,?,?,?)",
                       titulo, proyecto, t, t)

    def lista(self, busca=""):
        patron = "%" + busca.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return [dict(f) for f in self._q(
            "SELECT id,titulo,proyecto,tocada FROM conversaciones WHERE titulo LIKE ? ESCAPE '\\' "
            "ORDER BY tocada DESC LIMIT 200", patron)]

    def conversacion(self, cid):
        f = self._q("SELECT id,titulo,proyecto FROM conversaciones WHERE id=?", cid)
        return dict(f[0]) if f else None

    def renombrar(self, cid, titulo):
        self._q("UPDATE conversaciones SET titulo=? WHERE id=?", titulo, cid)

    def borrar(self, cid):
        self._q("DELETE FROM conversaciones WHERE id=?", cid)

    def mensajes(self, cid):
        return [json.loads(f["cuerpo"]) for f in
                self._q("SELECT cuerpo FROM mensajes WHERE conv=? ORDER BY id", cid)]

    def agregar(self, cid, *mensajes):
        """Guarda el grupo completo o nada: el historial nunca queda a medias."""
        t = time.time()
        with self._cierre, self._db:
            for m in mensajes:
                self._db.execute("INSERT INTO mensajes(conv,cuerpo,creado) VALUES(?,?,?)",
                                 (cid, json.dumps(m, ensure_ascii=False), t))
            self._db.execute("UPDATE conversaciones SET tocada=? WHERE id=?", (t, cid))

    # memoria
    def recuerdos(self):
        return [dict(f) for f in self._q("SELECT id,texto FROM memoria ORDER BY id")]

    def recordar(self, texto):
        self._q("INSERT OR IGNORE INTO memoria(texto,creada) VALUES(?,?)", texto, time.time())

    def olvidar(self, mid):
        self._q("DELETE FROM memoria WHERE id=?", mid)

    # ajustes y uso
    def ajuste(self, clave, defecto=None):
        f = self._q("SELECT valor FROM ajustes WHERE clave=?", clave)
        return json.loads(f[0]["valor"]) if f else defecto

    def fijar(self, clave, valor):
        self._q("INSERT OR REPLACE INTO ajustes VALUES(?,?)", clave, json.dumps(valor))

    def contar(self, proveedor):
        self._q("INSERT INTO uso VALUES(?,?,1) ON CONFLICT(dia,proveedor) "
                "DO UPDATE SET peticiones=peticiones+1", time.strftime("%Y-%m-%d"), proveedor)

    def uso_hoy(self):
        return {f["proveedor"]: f["peticiones"] for f in
                self._q("SELECT * FROM uso WHERE dia=?", time.strftime("%Y-%m-%d"))}
