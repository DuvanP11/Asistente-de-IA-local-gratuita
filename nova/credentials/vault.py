"""
Bóveda de credenciales. Tres fuentes, ninguna escribe secretos en disco.

Orden de búsqueda:

  1. **Caché RAM** — solo si se pidió hace menos de CREDENTIAL_CACHE_TTL.
  2. **Bitwarden CLI** — si ENABLE_BITWARDEN=true y `bw` está desbloqueado.
  3. **Llavero del sistema** — Keychain en macOS, Credential Manager en
     Windows, libsecret en Linux (vía `keyring`, si está instalado).
  4. **Preguntar al usuario** — último recurso, por el canal que se haya
     registrado (la UI de Flux) o por consola.

Invariantes que este módulo no rompe nunca:

* Un secreto **jamás** se escribe en un log, ni siquiera a nivel DEBUG.
* Un secreto **jamás** se guarda en SQLite ni en JSON.
* La caché vive en un dict de proceso y se limpia con `atexit`.
* `__repr__` de Credential nunca muestra el valor: un `print(cred)` accidental
  en un traceback no puede filtrarlo.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from nova.logging_setup import get_logger

_log = get_logger("app")


class CredentialNotFound(Exception):
    """No se pudo obtener la credencial por ninguna vía."""


@dataclass
class Credential:
    """Una credencial en memoria. Su repr nunca revela el secreto."""

    name: str
    username: str = ""
    secret: str = field(default="", repr=False)
    source: str = "unknown"
    fetched_at: float = field(default_factory=time.time)
    extra: dict = field(default_factory=dict, repr=False)

    def __repr__(self) -> str:
        return (f"<Credential {self.name!r} user={self.username!r} "
                f"source={self.source} secret=***>")

    def __str__(self) -> str:
        return self.__repr__()

    @property
    def age(self) -> float:
        return time.time() - self.fetched_at

    def expired(self, ttl: float) -> bool:
        return self.age > ttl


class CredentialVault:
    """Acceso unificado a credenciales, con caché efímera en RAM."""

    def __init__(self, prompt_callback: Callable[[str, str], tuple] | None = None):
        from nova.settings import get_settings
        self._settings = get_settings()
        self._cache: dict[str, Credential] = {}
        self._lock = threading.RLock()
        self._prompt = prompt_callback
        self._bw_path: str | None = None
        self._bw_checked = False
        atexit.register(self.clear)

    def set_prompt_callback(self, callback: Callable[[str, str], tuple]) -> None:
        """Registra quién pide credenciales al usuario.

        Firma esperada: `callback(name, message) -> (username, secret)`.
        La UI de Flux la implementa con un diálogo de contraseña.
        """
        self._prompt = callback

    # ── Caché ─────────────────────────────────────────────────────────

    def _from_cache(self, name: str) -> Credential | None:
        with self._lock:
            cred = self._cache.get(name)
            if cred is None:
                return None
            if cred.expired(self._settings.credential_cache_ttl):
                # Caducada: fuera de RAM, no se queda "por si acaso".
                del self._cache[name]
                return None
            return cred

    def _cache_it(self, cred: Credential) -> None:
        with self._lock:
            self._cache[cred.name] = cred

    def clear(self, name: str | None = None) -> None:
        """Borra la caché. Se llama solo al salir del proceso."""
        with self._lock:
            if name:
                self._cache.pop(name, None)
            else:
                # Sobrescribir antes de borrar reduce la ventana en que el
                # secreto sigue legible en el heap.
                for cred in self._cache.values():
                    cred.secret = ""
                self._cache.clear()

    # ── Bitwarden ─────────────────────────────────────────────────────

    def _bw(self) -> str | None:
        """Ruta al CLI `bw`, buscada una sola vez."""
        if self._bw_checked:
            return self._bw_path
        self._bw_checked = True
        if not self._settings.enable_bitwarden:
            return None
        path = shutil.which("bw")
        if path is None:
            _log.info("Bitwarden CLI no encontrado (npm i -g @bitwarden/cli)")
        self._bw_path = path
        return path

    def bitwarden_status(self) -> dict:
        """Estado de la bóveda: unauthenticated | locked | unlocked."""
        bw = self._bw()
        if not bw:
            return {"available": False, "status": "not_installed"}
        try:
            proc = subprocess.run(
                [bw, "status"], capture_output=True, text=True, timeout=15,
                env=self._bw_env(),
            )
            data = json.loads(proc.stdout or "{}")
            return {"available": True, "status": data.get("status", "unknown")}
        except Exception as exc:
            _log.debug("bw status falló: %r", exc)
            return {"available": True, "status": "error"}

    def _bw_env(self) -> dict:
        """Entorno con BW_SESSION si el usuario lo exportó.

        La sesión de Bitwarden se pasa por variable de entorno a propósito:
        guardarla en disco anularía el sentido de usar una bóveda.
        """
        env = dict(os.environ)
        session = os.environ.get(self._settings.bitwarden_session_env, "")
        if session:
            env["BW_SESSION"] = session
        return env

    def _from_bitwarden(self, name: str) -> Credential | None:
        bw = self._bw()
        if not bw:
            return None

        status = self.bitwarden_status()
        if status.get("status") != "unlocked":
            _log.info("Bitwarden está '%s'; ejecuta: export BW_SESSION=$(bw unlock --raw)",
                      status.get("status"))
            return None

        try:
            proc = subprocess.run(
                [bw, "get", "item", name],
                capture_output=True, text=True, timeout=30, env=self._bw_env(),
            )
            if proc.returncode != 0:
                # stderr de bw puede traer el nombre del ítem; nunca el secreto.
                _log.info("Bitwarden no tiene '%s'", name)
                return None
            item = json.loads(proc.stdout)
            login = item.get("login") or {}
            return Credential(
                name=name,
                username=login.get("username") or "",
                secret=login.get("password") or "",
                source="bitwarden",
                extra={"totp": bool(login.get("totp")), "id": item.get("id", "")},
            )
        except subprocess.TimeoutExpired:
            _log.warning("Bitwarden tardó demasiado en responder")
        except Exception as exc:
            _log.warning("Bitwarden falló: %r", exc)
        return None

    def bitwarden_totp(self, name: str) -> str | None:
        """Código TOTP actual de un ítem. No se cachea: caduca en 30 s."""
        bw = self._bw()
        if not bw or self.bitwarden_status().get("status") != "unlocked":
            return None
        try:
            proc = subprocess.run(
                [bw, "get", "totp", name],
                capture_output=True, text=True, timeout=20, env=self._bw_env(),
            )
            code = (proc.stdout or "").strip()
            return code if proc.returncode == 0 and code else None
        except Exception as exc:
            _log.debug("bw totp falló: %r", exc)
            return None

    # ── Llavero del sistema ───────────────────────────────────────────

    def _from_keyring(self, name: str, username: str = "") -> Credential | None:
        try:
            import keyring          # opcional; no está en requirements
        except ImportError:
            return None
        try:
            user = username or "nova"
            secret = keyring.get_password("nova", f"{name}:{user}")
            if secret:
                return Credential(name=name, username=user, secret=secret,
                                  source="keyring")
        except Exception as exc:
            _log.debug("keyring falló: %r", exc)
        return None

    def save_to_keyring(self, name: str, username: str, secret: str) -> bool:
        """Guarda en el llavero del SO (cifrado por el sistema, no por nosotros)."""
        try:
            import keyring
        except ImportError:
            _log.info("keyring no instalado; no puedo guardar de forma persistente")
            return False
        try:
            keyring.set_password("nova", f"{name}:{username}", secret)
            _log.info("Credencial '%s' guardada en el llavero del sistema", name)
            return True
        except Exception as exc:
            _log.warning("no pude guardar en el llavero: %r", exc)
            return False

    # ── Preguntar al usuario ──────────────────────────────────────────

    def _from_prompt(self, name: str, message: str = "") -> Credential | None:
        text = message or f"Flux necesita la credencial de «{name}»"

        if self._prompt is not None:
            try:
                username, secret = self._prompt(name, text)
                if secret:
                    return Credential(name=name, username=username or "",
                                      secret=secret, source="prompt")
            except Exception as exc:
                _log.warning("el diálogo de credencial falló: %r", exc)

        # Consola: solo si hay una de verdad. En modo ventana (pythonw)
        # input() lanzaría y dejaría a Flux colgada esperando un stdin muerto.
        try:
            import sys
            if sys.stdin is None or not sys.stdin.isatty():
                return None
            import getpass
            print(f"\n🔐 {text}")
            username = input("   Usuario (enter si no aplica): ").strip()
            secret = getpass.getpass("   Secreto: ").strip()
            if secret:
                return Credential(name=name, username=username, secret=secret,
                                  source="console")
        except Exception as exc:
            _log.debug("prompt por consola no disponible: %r", exc)
        return None

    # ── API principal ─────────────────────────────────────────────────

    def get(self, name: str, *, username: str = "", message: str = "",
            allow_prompt: bool = True, use_cache: bool = True) -> Credential:
        """Obtiene una credencial recorriendo las fuentes en orden.

        Lanza CredentialNotFound si ninguna vía la consigue — nunca devuelve
        una credencial vacía que luego falle en un sitio más confuso.
        """
        if use_cache:
            cached = self._from_cache(name)
            if cached is not None:
                return cached

        for source in (
            lambda: self._from_bitwarden(name),
            lambda: self._from_keyring(name, username),
        ):
            try:
                cred = source()
            except Exception as exc:
                _log.debug("fuente de credenciales falló: %r", exc)
                cred = None
            if cred and cred.secret:
                self._cache_it(cred)
                _log.info("Credencial '%s' obtenida de %s", name, cred.source)
                return cred

        if allow_prompt:
            cred = self._from_prompt(name, message)
            if cred and cred.secret:
                self._cache_it(cred)
                _log.info("Credencial '%s' proporcionada por el usuario", name)
                return cred

        raise CredentialNotFound(
            f"No pude obtener la credencial «{name}». "
            f"Opciones: activar Bitwarden (ENABLE_BITWARDEN=true + "
            f"export BW_SESSION=$(bw unlock --raw)), guardarla en el llavero, "
            f"o introducirla cuando Flux la pida."
        )

    def has(self, name: str) -> bool:
        """¿Se puede conseguir sin molestar al usuario?"""
        if self._from_cache(name) is not None:
            return True
        try:
            return bool(self._from_bitwarden(name) or self._from_keyring(name))
        except Exception:
            return False

    def stats(self) -> dict:
        """Diagnóstico. Nombres sí, secretos jamás."""
        with self._lock:
            names = list(self._cache.keys())
        return {
            "cached": len(names),
            "names": names,
            "ttl_seconds": self._settings.credential_cache_ttl,
            "bitwarden_enabled": self._settings.enable_bitwarden,
            "bitwarden": self.bitwarden_status(),
            "prompt_channel": self._prompt is not None,
        }


_vault: CredentialVault | None = None
_vault_lock = threading.Lock()


def get_vault() -> CredentialVault:
    global _vault
    if _vault is not None:
        return _vault
    with _vault_lock:
        if _vault is None:
            _vault = CredentialVault()
    return _vault
