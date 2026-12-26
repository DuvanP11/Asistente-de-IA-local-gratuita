"""Memoria de Flux en Obsidian: una nota Markdown que la persona puede leer y editar.

Flux solo escribe en `Flux/Memoria.md` dentro de la bóveda. El resto de las notas se busca
únicamente cuando la persona lo autoriza.
"""
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .herramientas import Error

DESCARGA = "https://obsidian.md/download"
CABECERA = "# Memoria de Flux\n\nCada línea con guion es un recuerdo. Puedes editarlos o borrarlos aquí.\n\n"


class Sistema:
    """Lo que se consulta de Windows; las pruebas lo reemplazan."""
    config = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "obsidian" / "obsidian.json"
    documentos = Path.home() / "Documents"

    def instalado(self):
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        fijas = [local / "Programs/Obsidian/Obsidian.exe", local / "Obsidian/Obsidian.exe",
                 Path(os.environ.get("ProgramFiles", "")) / "Obsidian/Obsidian.exe"]
        if any(r.is_file() for r in fijas):
            return True
        try:
            import winreg
            orden = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r"obsidian\shell\open\command")
            return Path(orden.split('"')[1]).is_file()
        except (ImportError, OSError, IndexError):
            return False

    def abierto(self):
        if os.name != "nt":
            return False
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Obsidian.exe", "/NH"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        return b"obsidian.exe" in r.stdout.lower()


class Memoria:
    def __init__(self, datos, sistema=None):
        self.datos, self.so = datos, sistema or Sistema()
        self._cierre = threading.RLock()

    def _config(self):
        try:
            c = json.loads(self.so.config.read_text(encoding="utf-8"))
            return c if isinstance(c, dict) else {}
        except (OSError, ValueError):
            return {}

    def bovedas(self):
        """Las que Obsidian conoce y existen; primero la abierta y luego la más reciente."""
        vs = [v for v in (self._config().get("vaults") or {}).values() if isinstance(v, dict) and v.get("path")]
        vs.sort(key=lambda v: (not v.get("open"), -(v.get("ts") or 0)))
        return [v["path"] for v in vs if Path(v["path"]).is_dir()]

    def boveda(self):
        """Bóveda en uso o None. Se elige sola; la persona puede cambiarla en Ajustes."""
        if not self.so.instalado():
            return None
        elegida = self.datos.ajuste("boveda")
        if elegida and Path(elegida).is_dir():
            return Path(elegida)
        vs = self.bovedas()
        ruta = vs[0] if vs else str(self._crear())
        self.datos.fijar("boveda", ruta)
        return Path(ruta)

    def elegir(self, ruta):
        if ruta not in self.bovedas():
            raise Error("Obsidian no tiene esa bóveda.")
        self.datos.fijar("boveda", ruta)

    def _crear(self):
        """Obsidian está instalado pero sin bóvedas: se crea una y se registra si Obsidian está cerrado."""
        ruta = self.so.documentos / "Flux Memoria"
        (ruta / ".obsidian").mkdir(parents=True, exist_ok=True)
        config = self.so.config
        if not self.so.abierto() and (self._config() or not config.exists()):
            c = self._config()
            c.setdefault("vaults", {})[uuid.uuid4().hex[:16]] = {
                "path": str(ruta), "ts": int(time.time() * 1000), "open": True}
            config.parent.mkdir(parents=True, exist_ok=True)
            self._escribir(config, json.dumps(c))
        return ruta

    @staticmethod
    def _escribir(ruta, texto):
        tmp = ruta.with_name(ruta.name + ".flux-tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(texto)
        os.replace(tmp, ruta)

    def _nota(self):
        b = self.boveda()
        if not b:
            raise Error("La memoria necesita Obsidian y no está instalado. Dile a la persona que lo descargue en "
                        f"{DESCARGA}; Flux se conecta solo al detectarlo.")
        nota = (b / "Flux" / "Memoria.md").resolve()
        if not nota.is_relative_to(b.resolve()):
            raise Error("La nota de memoria apunta fuera de la bóveda.")
        return nota

    @staticmethod
    def _leer(nota):
        if not nota.exists():
            return CABECERA
        with open(nota, encoding="utf-8", newline="") as f:
            return f.read()

    def recuerdos(self):
        with self._cierre:
            try:
                nota = self._nota()
                viejos = self.datos.recuerdos()  # de la versión anterior, guardados en SQLite
                for r in viejos:
                    self.recordar(r["texto"])
                    self.datos.olvidar(r["id"])
                return [x[2:].strip() for x in self._leer(nota).splitlines() if x.startswith("- ") and x[2:].strip()]
            except (Error, OSError, UnicodeDecodeError):
                return []

    def recordar(self, texto):
        texto = " ".join(texto.split())
        with self._cierre:
            nota = self._nota()
            actual = self._leer(nota)
            if f"- {texto}" in actual.splitlines():
                return
            nota.parent.mkdir(exist_ok=True)
            self._escribir(nota, actual + ("" if actual.endswith("\n") else "\n") + f"- {texto}\n")

    def olvidar(self, texto):
        with self._cierre:
            nota = self._nota()
            lineas = self._leer(nota).splitlines(keepends=True)
            self._escribir(nota, "".join(x for x in lineas if not (x.startswith("- ") and x[2:].strip() == texto)))

    def buscar(self, texto):
        """Notas que contienen todas las palabras: [(ruta relativa, fragmento)]. No sale nada del equipo."""
        base, salida = self.boveda(), []
        palabras = [p for p in texto.lower().split() if len(p) > 2] or texto.lower().split()
        if not base or not palabras:
            return []
        for ruta in sorted(base.rglob("*.md"), key=lambda r: -r.stat().st_mtime):
            rel = ruta.relative_to(base)
            if any(p.startswith(".") for p in rel.parts) or not ruta.resolve().is_relative_to(base.resolve()):
                continue
            try:
                t = ruta.read_text(encoding="utf-8")[:200_000]
            except (OSError, UnicodeDecodeError):
                continue
            bajo = (rel.as_posix() + "\n" + t).lower()
            if all(p in bajo for p in palabras):
                i = max(0, min((t.lower().find(p) for p in palabras if p in t.lower()), default=0) - 200)
                salida.append((rel.as_posix(), t[i:i + 1500].strip()))
                if len(salida) == 5:
                    break
        return salida

    def estado(self):
        b = self.boveda()
        return {"instalado": self.so.instalado(), "descarga": DESCARGA, "boveda": str(b) if b else None,
                "bovedas": self.bovedas(), "registrada": bool(b) and str(b) in self.bovedas(),
                "recuerdos": self.recuerdos()}
