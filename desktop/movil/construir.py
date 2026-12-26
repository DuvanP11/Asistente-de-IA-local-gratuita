"""Arma la versión para celular y tablet en movil/dist, con la misma interfaz del computador.

Antes: `npm install` dentro de movil/ (solo para empaquetar el SDK de Claude).
"""
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

AQUI = Path(__file__).parent
WEB, FUENTE, DIST = AQUI.parent / "flux/web", AQUI / "fuente", AQUI / "dist"
BASE = "/flux/"  # se publica copiando dist a fluxa-ia/flux_movil
PROVEEDORES = ("https://generativelanguage.googleapis.com https://api.mistral.ai https://api.groq.com "
               "https://openrouter.ai https://api.anthropic.com")
CSP = (f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; worker-src 'self'; "
       f"connect-src 'self' {PROVEEDORES}; base-uri 'none'; form-action 'none'")


def cambiar(texto, *pares):
    for a, b in pares:
        if texto.count(a) != 1:
            raise SystemExit(f"No encontré una sola vez: {a[:60]}")
        texto = texto.replace(a, b)
    return texto


shutil.rmtree(DIST, ignore_errors=True)
DIST.mkdir()
for n in ("app.js", "logo.svg"):
    shutil.copy(WEB / n, DIST)
for n in ("icono-192.png", "icono-512.png"):
    shutil.copy(FUENTE / n, DIST)
shutil.copy(FUENTE / "movil.js", DIST)
(DIST / "app.css").write_text((WEB / "app.css").read_text("utf-8") + (FUENTE / "movil.css").read_text("utf-8"), "utf-8")
html = (WEB / "index.html").read_text("utf-8")
html = re.sub(r'(href|src)="/', rf'\1="{BASE}', html)
html = re.sub(r"\n  <h3>Ollama.*?</div>", "", html)
html = cambiar(
    html,
    ('width=device-width,initial-scale=1">', f'width=device-width,initial-scale=1,viewport-fit=cover">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
     '<meta name="description" content="Flux, tu asistente de IA en el celular. Hecho por Fluxa.">\n<meta name="theme-color" content="#101218">\n'
     '<meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Flux">\n'
     '<link rel="manifest" href="/flux/app.webmanifest"><link rel="apple-touch-icon" href="/flux/icono-192.png">'),
    ('  <button class="b" id="nuevoCodigo">Abrir proyecto con FluxCode</button>\n', '  <button class="b" id="nuevoCodigo" hidden></button>\n'),
    ("Las claves quedan en el Administrador de credenciales de Windows.", "Las claves quedan guardadas en este dispositivo: no conectes Flux en uno prestado."),
    ('<script src="/flux/app.js"></script>', '<script src="/flux/movil.js"></script><script src="/flux/app.js"></script>'))
(DIST / "index.html").write_text(html, "utf-8")
(DIST / "app.webmanifest").write_text(json.dumps({
    "name": "Flux", "short_name": "Flux", "lang": "es", "id": BASE, "start_url": BASE, "scope": BASE, "display": "standalone",
    "background_color": "#101218", "theme_color": "#101218",
    "icons": [{"src": f"icono-{t}.png", "sizes": f"{t}x{t}", "type": "image/png", "purpose": p}
              for t in (192, 512) for p in ("any", "maskable")]}, ensure_ascii=False), "utf-8")
subprocess.run(["node", str(AQUI / "node_modules/esbuild/bin/esbuild"), str(FUENTE / "claude.mjs"), "--bundle", "--minify", "--format=esm",
                "--target=es2022", "--platform=browser", f"--outfile={DIST / 'claude.js'}", "--legal-comments=eof"], check=True)
nombres = sorted(p.name for p in DIST.iterdir())
version = hashlib.sha256(b"".join((DIST / n).read_bytes() for n in nombres)).hexdigest()[:12]
(DIST / "sw.js").write_text((FUENTE / "sw.js").read_text("utf-8").replace("__VERSION__", version).replace(
    "__ARCHIVOS__", json.dumps(["./", *[f"./{n}" for n in nombres if n != "index.html"]])), "utf-8")
print("listo", version, sum(p.stat().st_size for p in DIST.iterdir()) // 1024, "KB")
