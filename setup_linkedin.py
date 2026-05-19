#!/usr/bin/env python3
"""Conecta LinkedIn con el publicador ByteNova (OAuth, una sola vez).

Antes de correrlo:
  1. Crea la app en linkedin.com/developers (ver GUIA_REDES_BYTENOVA.md, Parte 3A).
  2. Pon client_id y client_secret en config/bytenova_social.json.

Uso (desde la carpeta Mark-XXXIX):
  .venv\\Scripts\\python.exe setup_linkedin.py
"""
import json
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

CONFIG = Path(__file__).parent / "config" / "bytenova_social.json"
REDIRECT = "http://localhost:8765/callback"
SCOPES = "openid profile w_member_social"

_result = {}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        _result.update({k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()})
        ok = "code" in _result
        msg = ("Listo. Cierra esta pestana y vuelve a la terminal." if ok
               else "Error: " + _result.get("error_description", _result.get("error", "?")))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            f"<html><body style='font-family:sans-serif;background:#0b1020;"
            f"color:#eef1ff;padding:60px;text-align:center'><h2>{msg}</h2>"
            f"</body></html>".encode("utf-8"))


def _post_form(url, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read().decode())


def _get_json(url, token):
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read().decode())


def main():
    if not CONFIG.exists():
        sys.exit(f"No existe {CONFIG}")
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    li = cfg.setdefault("linkedin", {})
    cid = (li.get("client_id") or "").strip()
    csec = (li.get("client_secret") or "").strip()
    if not cid or not csec:
        sys.exit("Falta client_id / client_secret en config/bytenova_social.json")

    auth_url = "https://www.linkedin.com/oauth/v2/authorization?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": REDIRECT,
        "scope": SCOPES,
        "state": "bytenova",
    })

    server = HTTPServer(("localhost", 8765), _Handler)
    print("Abriendo LinkedIn para autorizar la publicacion...")
    print("Si el navegador no abre solo, pega esta URL:\n" + auth_url + "\n")
    webbrowser.open(auth_url)

    while "code" not in _result and "error" not in _result:
        server.handle_request()
    server.server_close()

    if "error" in _result:
        sys.exit("Autorizacion cancelada: "
                 + _result.get("error_description", _result["error"]))

    print("Autorizado. Obteniendo token de acceso...")
    tok = _post_form("https://www.linkedin.com/oauth/v2/accessToken", {
        "grant_type": "authorization_code",
        "code": _result["code"],
        "redirect_uri": REDIRECT,
        "client_id": cid,
        "client_secret": csec,
    })
    access = tok["access_token"]

    info = _get_json("https://api.linkedin.com/v2/userinfo", access)
    person_urn = "urn:li:person:" + info["sub"]

    li["access_token"] = access
    li["person_urn"] = person_urn
    li["token_expires"] = int(time.time()) + int(tok.get("expires_in", 5184000))
    if tok.get("refresh_token"):
        li["refresh_token"] = tok["refresh_token"]
    CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n  LinkedIn conectado para: " + info.get("name", "(sin nombre)"))
    print("  URN: " + person_urn)
    print("  Token guardado en config/bytenova_social.json (caduca en ~60 dias).")


if __name__ == "__main__":
    main()
