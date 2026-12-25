"""
Tareas concretas de navegador: WhatsApp Web, Gmail, descargas y subidas.

Advertencia honesta sobre los selectores: WhatsApp Web y Gmail cambian su
DOM sin avisar y sin versionar. Los selectores de aquí funcionan hoy; el día
que cambien, fallarán. Por eso cada función:

  * prueba **varios** selectores alternativos antes de rendirse,
  * devuelve un mensaje claro cuando ninguno funciona (en vez de un
    stacktrace incomprensible),
  * nunca deja el navegador en un estado a medias.

El primer uso de WhatsApp o Gmail requiere iniciar sesión a mano una vez.
Como el perfil es persistente, la sesión se conserva entre reinicios de Flux
— que es justo el motivo de usar `launch_persistent_context`.
"""

from __future__ import annotations

import time
from pathlib import Path

from nova.logging_setup import get_logger

_log = get_logger("browser")

# Varios candidatos por elemento: el primero que exista, gana.
_WA_SEARCH = [
    'div[contenteditable="true"][data-tab="3"]',
    'div[title="Cuadro de texto de búsqueda"]',
    'div[title="Search input textbox"]',
    '#side div[contenteditable="true"]',
]
_WA_INPUT = [
    'div[contenteditable="true"][data-tab="10"]',
    'div[contenteditable="true"][data-tab="6"]',
    'footer div[contenteditable="true"]',
]
_WA_LOGGED_IN = ['#pane-side', 'div[data-testid="chat-list"]']


def _first_visible(browser, selectors: list[str], timeout: int = 8000) -> str | None:
    """Devuelve el primer selector que aparece, o None."""
    for selector in selectors:
        try:
            if browser.wait_for(selector, timeout=timeout // len(selectors) or 2000):
                return selector
        except Exception:
            continue
    return None


def whatsapp_send(contact: str, message: str, *, profile: str = "default",
                  wait_login: int = 60) -> str:
    """Envía un mensaje por WhatsApp Web al contacto indicado.

    Devuelve siempre un texto explicativo — nunca lanza — porque quien la
    llama suele ser una tool de voz que necesita algo que decir en alto.
    """
    from nova.browser.manager import get_browser, BrowserError

    if not contact or not message:
        return "Falta el contacto o el mensaje."

    browser = get_browser(profile)
    try:
        browser.goto("https://web.whatsapp.com")

        # ¿Sesión iniciada? Si no, hay que esperar al QR.
        if not _first_visible(browser, _WA_LOGGED_IN, timeout=15000):
            _log.info("WhatsApp Web pide login; esperando hasta %ds", wait_login)
            deadline = time.time() + wait_login
            logged = False
            while time.time() < deadline:
                if _first_visible(browser, _WA_LOGGED_IN, timeout=5000):
                    logged = True
                    break
            if not logged:
                return ("WhatsApp Web necesita que escanees el código QR. "
                        "Está abierto en el navegador de Flux: escanéalo y "
                        "vuelve a pedírmelo. La sesión queda guardada.")

        search = _first_visible(browser, _WA_SEARCH, timeout=10000)
        if not search:
            return "No encontré el buscador de WhatsApp (la interfaz cambió)."

        browser.click(selector=search)
        browser.type(search, contact, clear=True)
        time.sleep(1.5)                     # deja que filtre los resultados
        browser.press("Enter")
        time.sleep(1.2)

        box = _first_visible(browser, _WA_INPUT, timeout=10000)
        if not box:
            return (f"Abrí la búsqueda de «{contact}» pero no encontré el chat. "
                    f"¿El nombre está exactamente igual que en tu agenda?")

        browser.type(box, message, clear=False)
        browser.press("Enter")
        _log.info("WhatsApp enviado a %s", contact)
        return f"Mensaje enviado a {contact} por WhatsApp."

    except BrowserError as exc:
        return f"No pude usar el navegador: {exc}"
    except Exception as exc:
        _log.error("whatsapp_send falló: %r", exc)
        return f"Falló el envío por WhatsApp: {exc}"


def gmail_search(query: str, *, limit: int = 5, profile: str = "default") -> str:
    """Busca en Gmail por la interfaz web y devuelve los asuntos encontrados.

    Nota: el proyecto ya tiene `actions/gmail_inbox.py` con la API oficial de
    Google, que es más fiable. Esta versión existe para cuando no hay OAuth
    configurado o hace falta ver la bandeja como la ve el usuario.
    """
    from nova.browser.manager import get_browser, BrowserError

    browser = get_browser(profile)
    try:
        url = f"https://mail.google.com/mail/u/0/#search/{query.replace(' ', '+')}"
        browser.goto(url)
        time.sleep(3)                       # Gmail carga por JS

        if not browser.wait_for("table.F", timeout=15000):
            if "accounts.google.com" in browser.current_url():
                return ("Gmail pide iniciar sesión. Está abierto en el "
                        "navegador de Flux: entra una vez y la sesión queda guardada.")
            return "No pude leer la bandeja de Gmail (la interfaz cambió)."

        rows = browser.evaluate("""
            () => Array.from(document.querySelectorAll('tr.zA')).slice(0, 20).map(r => ({
                from: (r.querySelector('.yW span[email]')||{}).getAttribute
                      ? r.querySelector('.yW span[email]').getAttribute('email') : '',
                subject: (r.querySelector('.y6 span')||{}).textContent || '',
                snippet: (r.querySelector('.y2')||{}).textContent || '',
                unread: r.classList.contains('zE')
            }))
        """)
        if not rows:
            return f"No hay resultados para «{query}»."

        lines = []
        for row in rows[:limit]:
            mark = "●" if row.get("unread") else "○"
            lines.append(f"{mark} {row.get('from','')}: {row.get('subject','')[:80]}")
        return "\n".join(lines)

    except BrowserError as exc:
        return f"No pude usar el navegador: {exc}"
    except Exception as exc:
        _log.error("gmail_search falló: %r", exc)
        return f"Falló la búsqueda en Gmail: {exc}"


def download_from(url: str, trigger_selector: str,
                  save_dir: str | Path | None = None,
                  *, profile: str = "default") -> str:
    """Abre una URL, pulsa el enlace de descarga y espera al archivo."""
    from nova.browser.manager import get_browser, BrowserError
    browser = get_browser(profile)
    try:
        browser.goto(url)
        path = browser.download(trigger_selector, save_dir)
        return f"Descargado en {path}"
    except BrowserError as exc:
        return f"No pude descargar: {exc}"
    except Exception as exc:
        _log.error("download_from falló: %r", exc)
        return f"Falló la descarga: {exc}"


def upload_to(url: str, file_selector: str, file_path: str | Path,
              submit_selector: str = "", *, profile: str = "default") -> str:
    """Abre una URL, adjunta un archivo y opcionalmente envía el formulario."""
    from nova.browser.manager import get_browser, BrowserError
    browser = get_browser(profile)
    try:
        browser.goto(url)
        result = browser.upload(file_selector, file_path)
        if submit_selector:
            browser.click(selector=submit_selector)
            return f"{result} y formulario enviado"
        return result
    except BrowserError as exc:
        return f"No pude subir el archivo: {exc}"
    except Exception as exc:
        _log.error("upload_to falló: %r", exc)
        return f"Falló la subida: {exc}"


def read_page(url: str, selector: str = "body", *, profile: str = "default") -> str:
    """Abre una página y devuelve su texto. Útil para leer detrás de un login."""
    from nova.browser.manager import get_browser
    browser = get_browser(profile)
    try:
        browser.goto(url)
        return browser.text(selector)
    except Exception as exc:
        _log.error("read_page falló: %r", exc)
        return f"No pude leer la página: {exc}"
