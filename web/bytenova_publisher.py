"""ByteNova — publicador de redes sociales.

Publica los posts/tarjetas de ByteNova en LinkedIn (Instagram queda pendiente
hasta resolver el error de la plataforma Meta).

Credenciales: config/bytenova_social.json (las llena setup_linkedin.py).
Sin dependencias externas — solo la librería estándar.

LinkedIn: usa la Posts API versionada (/rest/posts) + Images API para subir la
imagen. Requiere el scope w_member_social que otorga el OAuth del setup.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional, Union

_BASE   = Path(__file__).resolve().parent.parent
_CONFIG = _BASE / "config" / "bytenova_social.json"
_API    = "https://api.linkedin.com"

# Versión de la API de LinkedIn (formato AAAAMM). LinkedIn mantiene cada versión
# ~1 año. Si una llamada falla con HTTP 426, sube este número al mes vigente.
LINKEDIN_VERSION = "202506"

# Caracteres que la Posts API de LinkedIn interpreta como formato/menciones:
# hay que escaparlos con "\" para que aparezcan literales en el post.
# "#" se deja fuera a propósito: así los hashtags siguen siendo clicables.
_LI_SPECIAL = r"\|{}@[]()<>*_~"


class PublishError(RuntimeError):
    """Error al publicar — el mensaje es apto para mostrarse al usuario."""


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def _load_config() -> dict[str, Any]:
    if not _CONFIG.exists():
        raise PublishError("Falta config/bytenova_social.json.")
    try:
        return json.loads(_CONFIG.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PublishError(f"config/bytenova_social.json está dañado: {exc}")


# ---------------------------------------------------------------------------
# HTTP (stdlib)
# ---------------------------------------------------------------------------
def _request(url: str, method: str = "GET",
             headers: Optional[dict[str, str]] = None,
             data: Optional[bytes] = None) -> tuple[int, dict[str, str], bytes]:
    """Devuelve (status, headers-en-minúscula, body). No lanza en errores HTTP."""
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except urllib.error.URLError as e:
        raise PublishError(f"Sin conexión a LinkedIn: {e.reason}")


# ---------------------------------------------------------------------------
# LinkedIn
# ---------------------------------------------------------------------------
def linkedin_status() -> dict[str, Any]:
    """Estado de la conexión de LinkedIn — para diagnóstico y para el portal."""
    li      = _load_config().get("linkedin", {})
    token   = (li.get("access_token") or "").strip()
    urn     = (li.get("person_urn") or "").strip()
    expires = int(li.get("token_expires", 0) or 0)
    now     = int(time.time())
    return {
        "connected":       bool(token and urn),
        "expired":         bool(expires and now >= expires),
        "expires_in_days": max(0, (expires - now) // 86400) if expires else 0,
        "person_urn":      urn,
        "target":          (li.get("target") or "member").strip(),
    }


def _linkedin_creds() -> tuple[str, str]:
    """(access_token, author_urn) o PublishError si no está listo.

    author_urn es el perfil personal o la Página de empresa según el campo
    "target" del config ("member" | "organization"). Publicar como organización
    requiere que el token tenga el scope w_organization_social.
    """
    li    = _load_config().get("linkedin", {})
    token = (li.get("access_token") or "").strip()
    if not token:
        raise PublishError("LinkedIn no está conectado. Corre setup_linkedin.py.")
    expires = int(li.get("token_expires", 0) or 0)
    if expires and int(time.time()) >= expires:
        raise PublishError("El token de LinkedIn caducó. Corre setup_linkedin.py otra vez.")
    if (li.get("target") or "member").strip() == "organization":
        urn = (li.get("organization_urn") or "").strip()
        if not urn:
            raise PublishError("Falta organization_urn en el config para publicar en la Página.")
    else:
        urn = (li.get("person_urn") or "").strip()
        if not urn:
            raise PublishError("LinkedIn no está conectado. Corre setup_linkedin.py.")
    return token, urn


def _escape_commentary(text: str) -> str:
    """Escapa los caracteres especiales de la Posts API de LinkedIn."""
    out = []
    for ch in text:
        if ch in _LI_SPECIAL:
            out.append("\\")
        out.append(ch)
    return "".join(out)


def _versioned_headers(token: str) -> dict[str, str]:
    return {
        "Authorization":             f"Bearer {token}",
        "LinkedIn-Version":          LINKEDIN_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type":              "application/json",
    }


def _linkedin_upload_image(token: str, owner_urn: str, image: Path) -> str:
    """Sube una imagen a LinkedIn y devuelve su URN (urn:li:image:...)."""
    init = json.dumps({"initializeUploadRequest": {"owner": owner_urn}}).encode()
    status, _, body = _request(
        f"{_API}/rest/images?action=initializeUpload",
        method="POST", headers=_versioned_headers(token), data=init,
    )
    if status not in (200, 201):
        raise PublishError(
            f"LinkedIn rechazó la imagen (init {status}): "
            f"{body.decode(errors='replace')[:300]}")
    value      = json.loads(body)["value"]
    upload_url = value["uploadUrl"]
    image_urn  = value["image"]

    ctype = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
    status, _, body = _request(
        upload_url, method="PUT",
        headers={"Authorization": f"Bearer {token}", "Content-Type": ctype},
        data=image.read_bytes(),
    )
    if status not in (200, 201):
        raise PublishError(
            f"Falló la subida de la imagen a LinkedIn ({status}): "
            f"{body.decode(errors='replace')[:200]}")
    return image_urn


def publish_linkedin(text: str,
                     image_path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    """Publica un post en el perfil personal de LinkedIn.

    text       — cuerpo del post.
    image_path — ruta a una imagen (PNG/JPG) para adjuntar; opcional.

    Devuelve {ok, post_urn, url}. Lanza PublishError con mensaje legible.
    """
    text = (text or "").strip()
    if not text:
        raise PublishError("El texto del post está vacío.")
    token, owner_urn = _linkedin_creds()

    post: dict[str, Any] = {
        "author":     owner_urn,
        "commentary": _escape_commentary(text),
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution":               "MAIN_FEED",
            "targetEntities":                 [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState":          "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }

    if image_path is not None:
        img = Path(image_path)
        if not img.exists():
            raise PublishError(f"No existe la imagen: {img}")
        image_urn = _linkedin_upload_image(token, owner_urn, img)
        post["content"] = {"media": {"title": "ByteNova", "id": image_urn}}

    status, headers, body = _request(
        f"{_API}/rest/posts", method="POST",
        headers=_versioned_headers(token), data=json.dumps(post).encode(),
    )
    if status not in (200, 201):
        raise PublishError(
            f"LinkedIn rechazó el post ({status}): "
            f"{body.decode(errors='replace')[:300]}")

    post_urn = headers.get("x-restli-id", "")
    url      = f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else ""
    return {"ok": True, "post_urn": post_urn, "url": url}


if __name__ == "__main__":
    import sys
    if "--check" in sys.argv or len(sys.argv) == 1:
        st = linkedin_status()
        print("LinkedIn:")
        print("  conectado :", "sí" if st["connected"] else "no")
        print("  token     :", "caducado" if st["expired"]
              else f"vigente ({st['expires_in_days']} días)")
        print("  perfil    :", st["person_urn"] or "—")
        print("  publica en:", "Página de empresa" if st["target"] == "organization"
              else "perfil personal")
