"""
Shared Google OAuth helper for JARVIS.

Handles TWO independent Google accounts:

  • The "main" account — Calendar + Chat.
    Token cached at config/google_token.json
  • The "brand" account — Gmail inbox monitoring.
    Token cached at config/gmail_token.json

Both reuse the same OAuth client (config/credentials.json). The first call for
each account opens a browser for consent; subsequent calls use the cache and
auto-refresh.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

_BASE_DIR         = Path(__file__).resolve().parent.parent
_CREDENTIALS_PATH = _BASE_DIR / "config" / "credentials.json"

# --- Main account (Calendar + Chat) ---------------------------------------
_TOKEN_PATH = _BASE_DIR / "config" / "google_token.json"
SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
]

# --- ByteNova account (Gmail) ---------------------------------------------
_GMAIL_TOKEN_PATH = _BASE_DIR / "config" / "gmail_token.json"
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
]


class GoogleAuthError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Generic core
# ---------------------------------------------------------------------------
def _load_cached(token_path: Path, scopes: list[str]) -> Optional[Credentials]:
    if not token_path.exists():
        return None
    try:
        return Credentials.from_authorized_user_file(str(token_path), scopes)
    except Exception:
        return None


def _credentials(token_path: Path, scopes: list[str], interactive: bool) -> Credentials:
    if not _CREDENTIALS_PATH.exists():
        raise GoogleAuthError(
            f"No se encontró credentials.json en {_CREDENTIALS_PATH}."
        )

    creds = _load_cached(token_path, scopes)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), encoding="utf-8")
            return creds
        except Exception:
            creds = None  # refresh token dead → fall through to fresh consent

    if not interactive:
        raise GoogleAuthError(
            f"No hay credenciales válidas en caché ({token_path.name}) y el "
            "llamador pidió modo no-interactivo. Ejecuta una vez con consentimiento."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(_CREDENTIALS_PATH), scopes)
    creds = flow.run_local_server(port=0, prompt="consent", open_browser=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def get_credentials(interactive: bool = True) -> Credentials:
    """Authorized credentials for the MAIN account (Calendar + Chat)."""
    return _credentials(_TOKEN_PATH, SCOPES, interactive)


def get_gmail_credentials(interactive: bool = True) -> Credentials:
    """Authorized credentials for the BYTENOVA Gmail account.

    First call opens a browser — log in with the brand account there
    (see `cuentas_google` in config/perfil.json).
    """
    return _credentials(_GMAIL_TOKEN_PATH, GMAIL_SCOPES, interactive)


def revoke_cached_token() -> bool:
    """Delete the main cached token so the next call forces fresh consent."""
    if _TOKEN_PATH.exists():
        _TOKEN_PATH.unlink()
        return True
    return False


def revoke_gmail_token() -> bool:
    if _GMAIL_TOKEN_PATH.exists():
        _GMAIL_TOKEN_PATH.unlink()
        return True
    return False


if __name__ == "__main__":
    import sys
    which = sys.argv[1] if len(sys.argv) > 1 else "main"
    if which == "gmail":
        print("Flujo OAuth de Gmail — logueate con la cuenta de marca")
        print("(la tienes en config/perfil.json → cuentas_google.marca)")
        creds = get_gmail_credentials(interactive=True)
        print(f"OK. Token en {_GMAIL_TOKEN_PATH}")
        print(f"  Scopes: {creds.scopes}")
    else:
        print("Flujo OAuth principal (Calendar + Chat)")
        creds = get_credentials(interactive=True)
        print(f"OK. Token en {_TOKEN_PATH}")
        print(f"  Scopes: {creds.scopes}")
