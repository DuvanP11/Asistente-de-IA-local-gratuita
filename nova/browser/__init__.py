"""Automatización del navegador con Playwright y sesión persistente."""

from nova.browser.manager import BrowserManager, get_browser, BrowserError
from nova.browser.tasks import whatsapp_send, gmail_search, download_from, upload_to

__all__ = [
    "BrowserManager", "get_browser", "BrowserError",
    "whatsapp_send", "gmail_search", "download_from", "upload_to",
]
