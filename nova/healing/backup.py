"""Backup antes de reparar, y vuelta atrás exacta cuando la reparación falla.

Un snapshot es una carpeta con los archivos originales tal cual estaban, más
un `manifest.json` que dice de dónde salió cada uno, con qué hash y por qué
se tocó. Esa última parte —el diagnóstico y la reparación propuesta— es lo
que convierte una carpeta de copias en algo que se puede auditar tres
semanas después.

El hash no es decoración. Al restaurar se compara el hash del archivo actual
con el que se guardó: si no coincide, alguien lo cambió por fuera entre el
backup y el rollback, y sobreescribirlo destruiría ese cambio. En ese caso
se avisa en vez de restaurar a ciegas.

Restaurar un archivo que no existía es borrarlo, no dejarlo: si la
reparación creó un archivo y hay que deshacerla, el estado anterior era "no
existe". El manifiesto marca esos con `existia: false`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from nova.logging_setup import get_logger

_log = get_logger("app")

MANIFIESTO = "manifest.json"


def _base() -> Path:
    from nova.settings import get_settings
    return Path(get_settings().base_dir).resolve()


def carpeta_backups() -> Path:
    carpeta = _base() / "data" / "healing_backups"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def hash_archivo(ruta: Path) -> str:
    """SHA-256 en trozos: un log de 300 MB no cabe en RAM."""
    h = hashlib.sha256()
    try:
        with Path(ruta).open("rb") as fh:
            for trozo in iter(lambda: fh.read(1024 * 256), b""):
                h.update(trozo)
    except OSError as exc:
        _log.debug("no pude hashear %s: %r", ruta, exc)
        return ""
    return h.hexdigest()


@dataclass
class Snapshot:
    """Un punto exacto al que volver."""

    id: str
    carpeta: Path
    creado: float = field(default_factory=time.time)
    diagnostico: str = ""
    reparacion: str = ""
    health_before: int | None = None
    archivos: list[dict] = field(default_factory=list)
    git_commit: str = ""

    # ── Captura ───────────────────────────────────────────────────────

    def guardar(self, ruta: str | Path) -> bool:
        """Mete un archivo en el snapshot. True si se pudo."""
        origen = Path(ruta)
        if not origen.is_absolute():
            origen = _base() / origen
        origen = origen.resolve()

        try:
            rel = origen.relative_to(_base()).as_posix()
        except ValueError:
            _log.error("no se respalda fuera del proyecto: %s", origen)
            return False

        if any(a["ruta"] == rel for a in self.archivos):
            return True                      # ya estaba

        entrada: dict[str, Any] = {
            "ruta": rel,
            "existia": origen.exists(),
            "hash": "",
            "bytes": 0,
            "modo": None,
        }

        if origen.exists():
            destino = self.carpeta / "archivos" / rel
            destino.parent.mkdir(parents=True, exist_ok=True)
            try:
                # copy2 conserva mtime y permisos: restaurar tiene que
                # devolver el archivo, no un parecido.
                shutil.copy2(origen, destino)
            except OSError as exc:
                _log.error("no pude respaldar %s: %r", rel, exc)
                return False
            entrada["hash"] = hash_archivo(origen)
            entrada["bytes"] = origen.stat().st_size
            entrada["modo"] = origen.stat().st_mode

        self.archivos.append(entrada)
        self._escribir_manifiesto()
        return True

    def _escribir_manifiesto(self) -> None:
        datos = {
            "id": self.id,
            "creado": self.creado,
            "creado_iso": datetime.fromtimestamp(self.creado).isoformat(
                timespec="seconds"),
            "diagnostico": self.diagnostico,
            "reparacion": self.reparacion,
            "health_before": self.health_before,
            "git_commit": self.git_commit,
            "archivos": self.archivos,
        }
        (self.carpeta / MANIFIESTO).write_text(
            json.dumps(datos, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8")

    def sellar(self) -> None:
        """Anota cómo quedó cada archivo TRAS la reparación.

        Lo llama el reparador cuando termina de escribir. A partir de aquí,
        si un archivo no coincide con lo sellado es que lo tocó alguien más,
        y el rollback lo respeta en vez de pisarlo.
        """
        for entrada in self.archivos:
            destino = _base() / entrada["ruta"]
            entrada["hash_post"] = hash_archivo(destino) if destino.exists() else ""
        self._escribir_manifiesto()

    # ── Restauración ──────────────────────────────────────────────────

    def restaurar(self, *, forzar: bool = False) -> dict:
        """Devuelve el sistema al estado del snapshot.

        Sin `forzar`, un archivo que cambió por fuera desde el backup NO se
        toca: restaurarlo destruiría ese cambio ajeno sin avisar.
        """
        restaurados, borrados, saltados, errores = [], [], [], []

        for entrada in self.archivos:
            rel = entrada["ruta"]
            destino = _base() / rel

            if not entrada["existia"]:
                # No existía antes: deshacer es borrarlo.
                try:
                    if destino.exists():
                        destino.unlink()
                        borrados.append(rel)
                except OSError as exc:
                    errores.append(f"{rel}: {exc}")
                continue

            copia = self.carpeta / "archivos" / rel
            if not copia.exists():
                errores.append(f"{rel}: falta la copia en el snapshot")
                continue

            # Detectar un cambio ajeno solo es posible si se selló el
            # estado que dejó la reparación: después de reparar, el archivo
            # difiere del original *por diseño*, así que comparar contra el
            # hash original marcaría toda reparación como interferencia.
            esperado = entrada.get("hash_post")
            if not forzar and esperado and destino.exists():
                actual = hash_archivo(destino)
                if actual and actual != esperado:
                    saltados.append(rel)
                    _log.warning("%s cambió por fuera desde la reparación; "
                                 "no se restaura", rel)
                    continue

            try:
                destino.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copia, destino)
                if entrada.get("modo"):
                    destino.chmod(entrada["modo"])
                restaurados.append(rel)
            except OSError as exc:
                errores.append(f"{rel}: {exc}")

        resultado = {
            "ok": not errores,
            "restaurados": restaurados,
            "borrados": borrados,
            "saltados": saltados,
            "errores": errores,
        }
        _log.info("rollback de %s: %s", self.id, resultado)
        return resultado

    # ── Utilidades ────────────────────────────────────────────────────

    @property
    def rutas(self) -> list[str]:
        return [a["ruta"] for a in self.archivos]

    def to_dict(self) -> dict:
        return {
            "id": self.id, "carpeta": str(self.carpeta), "creado": self.creado,
            "diagnostico": self.diagnostico, "reparacion": self.reparacion,
            "health_before": self.health_before, "archivos": self.rutas,
            "git_commit": self.git_commit,
        }


# ══════════════════════════════════════════════════════════════════════
#  API del módulo
# ══════════════════════════════════════════════════════════════════════

def crear(diagnostico: str = "", reparacion: str = "",
          health_before: int | None = None) -> Snapshot:
    """Abre un snapshot vacío. El nombre lleva la fecha, como pide el §4."""
    marca = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    carpeta = carpeta_backups() / f"repair_{marca}"
    sufijo = 1
    while carpeta.exists():
        sufijo += 1
        carpeta = carpeta_backups() / f"repair_{marca}_{sufijo}"
    carpeta.mkdir(parents=True)

    snap = Snapshot(id=carpeta.name, carpeta=carpeta,
                    diagnostico=diagnostico, reparacion=reparacion,
                    health_before=health_before)
    snap.git_commit = _commit_actual()
    snap._escribir_manifiesto()
    _log.info("snapshot %s abierto", snap.id)
    return snap


def cargar(id_snapshot: str) -> Snapshot | None:
    carpeta = carpeta_backups() / id_snapshot
    manifiesto = carpeta / MANIFIESTO
    if not manifiesto.exists():
        return None
    try:
        datos = json.loads(manifiesto.read_text(encoding="utf-8"))
    except Exception as exc:
        _log.error("manifiesto ilegible en %s: %r", id_snapshot, exc)
        return None
    return Snapshot(
        id=datos.get("id", id_snapshot), carpeta=carpeta,
        creado=datos.get("creado", 0.0),
        diagnostico=datos.get("diagnostico", ""),
        reparacion=datos.get("reparacion", ""),
        health_before=datos.get("health_before"),
        archivos=datos.get("archivos", []),
        git_commit=datos.get("git_commit", ""))


def listar(limite: int = 20) -> list[Snapshot]:
    carpetas = sorted(carpeta_backups().glob("repair_*"), reverse=True)
    salida = []
    for c in carpetas[:limite]:
        snap = cargar(c.name)
        if snap is not None:
            salida.append(snap)
    return salida


def ultimo() -> Snapshot | None:
    todos = listar(limite=1)
    return todos[0] if todos else None


def limpiar(dias: int | None = None) -> int:
    """Borra snapshots viejos. Devuelve cuántos se fueron."""
    if dias is None:
        try:
            from nova.settings import get_settings
            dias = int(get_settings().self_healing_backup_days)
        except Exception:
            dias = 30
    corte = time.time() - dias * 86400
    borrados = 0
    for carpeta in carpeta_backups().glob("repair_*"):
        try:
            snap = cargar(carpeta.name)
            creado = snap.creado if snap else carpeta.stat().st_mtime
            if creado < corte:
                shutil.rmtree(carpeta)
                borrados += 1
        except Exception as exc:
            _log.debug("no pude limpiar %s: %r", carpeta.name, exc)
    if borrados:
        _log.info("%d snapshot(s) viejos borrados", borrados)
    return borrados


def _commit_actual() -> str:
    """El commit en el que estaba el repo, para poder situar el snapshot."""
    try:
        import subprocess
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                           cwd=str(_base()), capture_output=True, text=True,
                           timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""
