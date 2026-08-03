"""
Gestor de navegador: un Playwright vivo, reutilizado entre llamadas.

Relación con `actions/browser_control.py`: **conviven, no compiten**. Aquel
módulo abre el navegador con el perfil REAL del usuario (su Chrome, con sus
sesiones) y sigue siendo el que responde a la tool `browser_control` de la
voz. Este gestor usa un perfil **propio de Nova** en `browser_profiles/` y
está pensado para automatización desatendida: descargas, subidas, formularios,
WhatsApp Web, Gmail.

Por qué perfiles separados: Chrome no permite dos procesos sobre el mismo
`user-data-dir`. Si Nova abriera el perfil real mientras el usuario tiene
Chrome abierto, o bien falla o bien corrompe el perfil. Con directorio propio
las sesiones (cookies de WhatsApp, de Gmail) persisten igual entre reinicios,
que es lo que se pedía, sin pelearse con el navegador del usuario.

Arquitectura: Playwright es asíncrono y Nova es mayormente síncrona con hilos.
Se levanta **un** event loop en un hilo dedicado y todas las llamadas se
despachan ahí con `run_coroutine_threadsafe`. Así el navegador se abre una vez
y se reutiliza — arrancar Chromium cuesta 1-3 s que no hay que pagar en cada
acción.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nova.logging_setup import get_logger

_log = get_logger("browser")


class BrowserError(RuntimeError):
    """Fallo en la automatización del navegador."""


class BrowserManager:
    """Contexto de navegador persistente, manejado desde código síncrono."""

    def __init__(self, profile: str = "default"):
        from nova.settings import get_settings
        self._settings = get_settings()
        self._profile_name = profile

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.RLock()

        self._playwright = None
        self._context = None
        self._page = None
        self._last_used = 0.0
        self._launch_error = ""

    # ── Ciclo de vida del hilo/loop ───────────────────────────────────

    @property
    def profile_dir(self) -> Path:
        base = self._settings.browser_profile_path.parent
        return base / self._profile_name

    def _ensure_loop(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()

            def _runner():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._ready.set()
                try:
                    loop.run_forever()
                finally:
                    # Cierre ordenado: sin esto quedan tareas pendientes que
                    # imprimen "Task was destroyed but it is pending" al salir.
                    try:
                        pending = asyncio.all_tasks(loop)
                        for task in pending:
                            task.cancel()
                        if pending:
                            loop.run_until_complete(
                                asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    loop.close()

            self._thread = threading.Thread(
                target=_runner, name=f"nova-browser-{self._profile_name}", daemon=True)
            self._thread.start()

            if not self._ready.wait(timeout=10):
                raise BrowserError("el hilo del navegador no arrancó en 10s")

    def _run(self, coro, timeout: int | None = None) -> Any:
        """Ejecuta una corrutina en el loop del navegador y espera su resultado."""
        self._ensure_loop()
        timeout = timeout or max(30, self._settings.browser_timeout // 1000 + 10)
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except asyncio.TimeoutError:
            future.cancel()
            raise BrowserError(f"la operación del navegador excedió {timeout}s")

    # ── Arranque del navegador ────────────────────────────────────────

    async def _alaunch(self):
        if self._context is not None:
            return self._context

        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        profile = self.profile_dir
        profile.mkdir(parents=True, exist_ok=True)

        s = self._settings
        kwargs: dict[str, Any] = {
            "headless": s.browser_headless,
            "accept_downloads": True,
            "viewport": {"width": 1440, "height": 900},
            "downloads_path": str(s.base_dir / "workspace" / "downloads"),
            "args": [
                "--disable-blink-features=AutomationControlled",  # menos captchas
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=TranslateUI",
            ],
        }
        Path(kwargs["downloads_path"]).mkdir(parents=True, exist_ok=True)

        # Chrome real si está instalado; si no, el Chromium de Playwright.
        # WhatsApp Web y Gmail se portan mejor con Chrome de verdad.
        channel = s.browser_channel
        engine = self._playwright.chromium
        attempts = [
            {"channel": channel} if channel in ("chrome", "msedge") else {},
            {},   # Chromium empaquetado
        ]

        last_error: Exception | None = None
        for extra in attempts:
            try:
                self._context = await engine.launch_persistent_context(
                    str(profile), **{**kwargs, **extra})
                which = extra.get("channel", "chromium")
                _log.info("Navegador abierto (%s) con perfil %s", which, profile.name)
                self._launch_error = ""
                break
            except Exception as exc:
                last_error = exc
                _log.debug("no pude abrir con %s: %r", extra or "chromium", exc)

        if self._context is None:
            self._launch_error = str(last_error)
            raise BrowserError(
                f"No pude abrir el navegador: {last_error}. "
                f"Si es la primera vez, ejecuta: python -m playwright install chromium"
            )

        self._context.set_default_timeout(s.browser_timeout)
        # Cierre desde la UI del navegador: hay que enterarse para no seguir
        # usando un contexto muerto en la siguiente llamada.
        self._context.on("close", lambda _: self._on_context_closed())

        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        self._last_used = time.time()
        return self._context

    def _on_context_closed(self) -> None:
        _log.info("El navegador se cerró; la próxima acción lo abrirá de nuevo")
        self._context = None
        self._page = None

    async def _apage(self):
        """Página activa, resucitando el contexto si hizo falta."""
        if self._context is None:
            await self._alaunch()
        if self._page is None or self._page.is_closed():
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._page = pages[-1] if pages else await self._context.new_page()
        self._last_used = time.time()
        return self._page

    # ── API síncrona ──────────────────────────────────────────────────

    def start(self) -> bool:
        """Abre el navegador. Devuelve False en vez de lanzar."""
        if not self._settings.enable_browser:
            _log.info("Navegador desactivado por configuración (.env)")
            return False
        try:
            self._run(self._alaunch(), timeout=60)
            return True
        except Exception as exc:
            _log.error("arranque del navegador falló: %r", exc)
            return False

    @property
    def is_running(self) -> bool:
        return self._context is not None

    def goto(self, url: str, wait: str = "domcontentloaded") -> str:
        """Navega a una URL. Acepta 'gmail' o 'gmail.com' o la URL entera."""
        url = _normalize_url(url)

        async def _do():
            page = await self._apage()
            try:
                await page.goto(url, wait_until=wait,
                                timeout=self._settings.browser_timeout)
            except Exception as exc:
                # Timeout de carga no es fallo: muchas páginas siguen
                # cargando recursos secundarios eternamente y el contenido
                # que interesa ya está.
                _log.warning("carga parcial de %s: %r", url, exc)
            return f"{page.url}"

        result = self._run(_do(), timeout=self._settings.browser_timeout // 1000 + 20)
        _log.info("goto %s", result)
        return result

    def current_url(self) -> str:
        async def _do():
            page = await self._apage()
            return page.url
        return self._run(_do())

    def text(self, selector: str = "body", limit: int = 8000) -> str:
        async def _do():
            page = await self._apage()
            try:
                content = await page.inner_text(selector, timeout=10000)
            except Exception:
                content = await page.inner_text("body", timeout=10000)
            return content
        content = self._run(_do())
        return content[:limit] if content else ""

    def click(self, selector: str = "", text: str = "", timeout: int = 15000) -> str:
        """Clic por selector CSS o por texto visible."""
        async def _do():
            page = await self._apage()
            if selector:
                await page.click(selector, timeout=timeout)
                return f"clic en {selector}"
            if text:
                # get_by_text falla si hay varias coincidencias; .first evita
                # el error de "strict mode violation" que rompe la automatización.
                await page.get_by_text(text, exact=False).first.click(timeout=timeout)
                return f"clic en texto {text!r}"
            raise BrowserError("hay que indicar selector o texto")
        return self._run(_do(), timeout=timeout // 1000 + 10)

    def type(self, selector: str, value: str, *, enter: bool = False,
             clear: bool = True, timeout: int = 15000) -> str:
        async def _do():
            page = await self._apage()
            locator = page.locator(selector).first
            await locator.wait_for(state="visible", timeout=timeout)
            if clear:
                await locator.fill("")
            await locator.type(value, delay=25)   # delay: parece humano
            if enter:
                await locator.press("Enter")
            return f"escrito en {selector}"
        return self._run(_do(), timeout=timeout // 1000 + 15)

    def fill_form(self, fields: dict[str, str], submit: str = "") -> str:
        """Rellena varios campos y opcionalmente envía."""
        async def _do():
            page = await self._apage()
            done = []
            for selector, value in fields.items():
                try:
                    await page.fill(selector, str(value), timeout=10000)
                    done.append(selector)
                except Exception as exc:
                    _log.warning("no pude rellenar %s: %r", selector, exc)
            if submit:
                try:
                    await page.click(submit, timeout=10000)
                except Exception as exc:
                    _log.warning("no pude enviar el formulario: %r", exc)
            return f"{len(done)}/{len(fields)} campos rellenados"
        return self._run(_do(), timeout=60)

    def new_tab(self, url: str = "") -> str:
        async def _do():
            if self._context is None:
                await self._alaunch()
            page = await self._context.new_page()
            self._page = page
            if url:
                await page.goto(_normalize_url(url), wait_until="domcontentloaded")
            return f"pestaña nueva: {page.url}"
        return self._run(_do(), timeout=45)

    def tabs(self) -> list[str]:
        async def _do():
            if self._context is None:
                return []
            return [p.url for p in self._context.pages if not p.is_closed()]
        return self._run(_do())

    def switch_tab(self, index: int) -> str:
        async def _do():
            if self._context is None:
                raise BrowserError("no hay navegador abierto")
            pages = [p for p in self._context.pages if not p.is_closed()]
            if not 0 <= index < len(pages):
                raise BrowserError(f"pestaña {index} fuera de rango (hay {len(pages)})")
            self._page = pages[index]
            await self._page.bring_to_front()
            return self._page.url
        return self._run(_do())

    def close_tab(self) -> str:
        async def _do():
            page = await self._apage()
            url = page.url
            await page.close()
            self._page = None
            return f"pestaña cerrada: {url}"
        return self._run(_do())

    def screenshot(self, path: str | Path | None = None, full_page: bool = False) -> str:
        async def _do():
            page = await self._apage()
            target = Path(path) if path else (
                self._settings.workspace_dir / f"nova_shot_{int(time.time())}.png")
            target.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(target), full_page=full_page)
            return str(target)
        result = self._run(_do(), timeout=45)
        try:
            from nova.persistence.session import get_session_manager
            get_session_manager().track_temp_file(result, purpose="screenshot")
        except Exception:
            pass
        return result

    def download(self, trigger_selector: str, save_dir: str | Path | None = None,
                 timeout: int = 120000) -> str:
        """Dispara una descarga y espera a que termine.

        Playwright resuelve esto con `expect_download`, que es la única forma
        fiable: si solo se hace clic y se espera, no hay manera de saber
        cuándo acabó ni dónde quedó el archivo.
        """
        async def _do():
            page = await self._apage()
            destination = Path(save_dir) if save_dir else (
                self._settings.workspace_dir / "downloads")
            destination.mkdir(parents=True, exist_ok=True)

            async with page.expect_download(timeout=timeout) as info:
                await page.click(trigger_selector, timeout=30000)
            download = await info.value
            target = destination / download.suggested_filename
            await download.save_as(str(target))
            return str(target)

        result = self._run(_do(), timeout=timeout // 1000 + 30)
        _log.info("descargado: %s", result)
        return result

    def upload(self, file_selector: str, file_path: str | Path) -> str:
        """Sube un archivo por un <input type=file>, validando la ruta."""
        from nova.security import check_path, resolve_path
        verdict = check_path(file_path, must_exist=True)
        if not verdict.allowed:
            raise BrowserError(verdict.reason)
        source = resolve_path(file_path, must_exist=True)

        async def _do():
            page = await self._apage()
            await page.set_input_files(file_selector, str(source), timeout=30000)
            return f"subido: {source.name}"
        return self._run(_do(), timeout=60)

    def wait_for(self, selector: str, timeout: int = 30000,
                 state: str = "visible") -> bool:
        async def _do():
            page = await self._apage()
            try:
                await page.wait_for_selector(selector, timeout=timeout, state=state)
                return True
            except Exception:
                return False
        return self._run(_do(), timeout=timeout // 1000 + 10)

    def evaluate(self, script: str) -> Any:
        async def _do():
            page = await self._apage()
            return await page.evaluate(script)
        return self._run(_do())

    def press(self, key: str) -> str:
        async def _do():
            page = await self._apage()
            await page.keyboard.press(key)
            return f"tecla {key}"
        return self._run(_do())

    # ── Cierre ────────────────────────────────────────────────────────

    def close(self) -> None:
        """Cierra navegador, loop e hilo. Idempotente."""
        try:
            if self._context is not None:
                async def _do():
                    try:
                        await self._context.close()
                    except Exception:
                        pass
                    if self._playwright is not None:
                        try:
                            await self._playwright.stop()
                        except Exception:
                            pass
                self._run(_do(), timeout=20)
        except Exception as exc:
            _log.debug("cierre del navegador: %r", exc)
        finally:
            self._context = None
            self._page = None
            self._playwright = None
            loop = self._loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(loop.stop)
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=5)
            self._thread = None
            self._loop = None
            _log.info("Navegador cerrado")

    def stats(self) -> dict:
        return {
            "enabled": self._settings.enable_browser,
            "running": self.is_running,
            "profile": str(self.profile_dir),
            "channel": self._settings.browser_channel,
            "headless": self._settings.browser_headless,
            "tabs": len(self.tabs()) if self.is_running else 0,
            "last_used": self._last_used,
            "last_error": self._launch_error,
        }


def _normalize_url(url: str) -> str:
    """'gmail' → https://gmail.com. Misma regla que actions/browser_control."""
    url = (url or "").strip()
    if not url:
        return "about:blank"
    if "://" in url:
        return url
    shortcuts = {
        "whatsapp": "https://web.whatsapp.com",
        "gmail": "https://mail.google.com",
        "calendar": "https://calendar.google.com",
        "drive": "https://drive.google.com",
        "youtube": "https://youtube.com",
    }
    key = url.lower()
    if key in shortcuts:
        return shortcuts[key]
    if "." not in url:
        url += ".com"
    return "https://" + url


_managers: dict[str, BrowserManager] = {}
_managers_lock = threading.Lock()


def get_browser(profile: str = "default") -> BrowserManager:
    """Gestor por perfil, reutilizado. Nunca abre dos veces el mismo perfil."""
    with _managers_lock:
        manager = _managers.get(profile)
        if manager is None:
            manager = BrowserManager(profile)
            _managers[profile] = manager
        return manager


def close_all_browsers() -> None:
    with _managers_lock:
        managers = list(_managers.values())
        _managers.clear()
    for manager in managers:
        try:
            manager.close()
        except Exception:
            pass
