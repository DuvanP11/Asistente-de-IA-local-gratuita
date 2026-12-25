"""Puente entre Flux y el teléfono Android.

El teléfono manda lo que dijo el usuario ("llama a mamá", "pon música");
esto lo convierte en una acción concreta que la app de Android sabe ejecutar.

Por qué es un servicio aparte y no una ruta más en `nova/api/server.py`:
ese servidor se ata a 127.0.0.1 por decisión explícita ("solo local, nunca
0.0.0.0 por defecto"). El teléfono necesita entrar por la red local, así que
esa exposición vive aquí, aislada y con su propio token, sin relajar la
postura del servidor principal.

Arranque:  ./.venv/bin/python phone_bridge.py
"""

# OJO: nada de `from __future__ import annotations` aquí. Con él las
# anotaciones quedan como texto y FastAPI, que se importa dentro de
# build_app(), no logra resolver el modelo del cuerpo: lo toma como parámetro
# de query y toda petición responde 422. Mismo motivo que en nova/api/server.py.

import json
import os
import secrets
import socket
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
TOKEN_FILE = BASE / "config" / "phone_token.txt"

PUERTO = int(os.environ.get("NOVA_PHONE_PORT", "8757"))
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
MODELO = os.environ.get("NOVA_PHONE_MODEL", "llama3.1:latest")

# API principal de Flux, por si está encendida: las preguntas de conversación
# se le pasan a ella para que respondan con su memoria y su personalidad.
NOVA_API = os.environ.get("NOVA_API_URL", "http://127.0.0.1:8756")
NOVA_API_TOKEN = os.environ.get("NOVA_API_TOKEN", "")

# --------------------------------------------------------------------- token


def token_del_puente() -> str:
    """Token compartido con el teléfono. Se genera una vez y se guarda."""
    if TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    t = secrets.token_urlsafe(24)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(t + "\n", encoding="utf-8")
    TOKEN_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 600: nadie más lo lee
    return t


# ------------------------------------------------------------------ acciones

# Catálogo que la app de Android sabe ejecutar. Si agregas una acción aquí,
# tiene que existir también del lado del teléfono.
ACCIONES = {
    "llamar":      "params: {contacto}. Llamar por teléfono a un contacto.",
    "mensaje":     "params: {contacto, texto}. Mandar un mensaje de WhatsApp o SMS.",
    "musica":      "params: {control} con uno de: reproducir|pausar|siguiente|anterior. "
                   "Opcional {busqueda} si pidió algo puntual (artista, canción, lista).",
    "abrir_app":   "params: {app}. Abrir una aplicación por su nombre común.",
    "calendario":  "params: {cuando} con uno de: hoy|manana|semana. Leer los eventos.",
    "alarma":      "params: {hora} en formato HH:MM de 24 h. Poner una alarma.",
    "temporizador": "params: {minutos} entero. Poner un temporizador.",
    "volumen":     "params: {nivel} de 0 a 100, o {control} con subir|bajar|silenciar.",
    "linterna":    "params: {estado} con encender|apagar.",
    # Estas tres solo funcionan si el teléfono tiene activado el servicio de
    # accesibilidad de Flux ("las manos").
    "tocar":       "params: {que}. Tocar un botón o algo visible en la pantalla, por su texto.",
    "escribir":    "params: {texto}. Escribir en el campo de texto que esté activo.",
    "leer_pantalla": "params: {}. Contar qué se ve en la pantalla ahora mismo.",
    "navegar":     "params: {a} con uno de: atras|inicio|recientes|notificaciones.",
    "responder":   "params: {}. No hay nada que ejecutar: solo hay que contestar hablando.",
}

INSTRUCCIONES = (
    "Eres el enrutador de comandos de un teléfono Android. El usuario habla en español "
    "(Colombia). Traduces lo que dijo a UNA acción del catálogo.\n\n"
    "Catálogo:\n"
    + "\n".join(f"- {n}: {d}" for n, d in ACCIONES.items())
    + "\n\nDevuelves SOLO un objeto JSON con esta forma exacta:\n"
    '{"accion": "<una del catálogo>", "params": {…}, "decir": "<frase corta para leer en voz alta>"}\n\n'
    "Reglas:\n"
    "- Si no es una orden para el teléfono (una pregunta, una charla), usa accion=\"responder\".\n"
    "- \"decir\" va en primera persona, máximo 12 palabras, sin emojis.\n"
    "- Nunca inventes un contacto ni una app que el usuario no nombró.\n"
    "- Nada de texto fuera del JSON."
)

EJEMPLOS = [
    ("llama a mi mamá",              {"accion": "llamar", "params": {"contacto": "mamá"}, "decir": "Llamando a mamá."}),
    ("pon música",                   {"accion": "musica", "params": {"control": "reproducir"}, "decir": "Poniendo música."}),
    ("ponme algo de bad bunny",      {"accion": "musica", "params": {"control": "reproducir", "busqueda": "Bad Bunny"}, "decir": "Va Bad Bunny."}),
    ("abre whatsapp",                {"accion": "abrir_app", "params": {"app": "WhatsApp"}, "decir": "Abriendo WhatsApp."}),
    ("qué tengo mañana",             {"accion": "calendario", "params": {"cuando": "manana"}, "decir": "Miro tu agenda de mañana."}),
    ("despiértame a las seis y media", {"accion": "alarma", "params": {"hora": "06:30"}, "decir": "Alarma a las 6:30."}),
    ("dale al botón de enviar",       {"accion": "tocar", "params": {"que": "enviar"}, "decir": "Listo."}),
    ("qué dice en la pantalla",       {"accion": "leer_pantalla", "params": {}, "decir": "Miro la pantalla."}),
    ("devuélvete",                    {"accion": "navegar", "params": {"a": "atras"}, "decir": "Vuelvo atrás."}),
]


def _mensajes(texto: str) -> list[dict[str, str]]:
    msgs: list[dict[str, str]] = [{"role": "system", "content": INSTRUCCIONES}]
    for pedido, salida in EJEMPLOS:
        msgs.append({"role": "user", "content": pedido})
        msgs.append({"role": "assistant", "content": json.dumps(salida, ensure_ascii=False)})
    msgs.append({"role": "user", "content": texto})
    return msgs


def _post_json(url: str, cuerpo: dict, timeout: int = 60, token: str = "") -> dict:
    datos = json.dumps(cuerpo).encode("utf-8")
    req = urllib.request.Request(url, data=datos, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def clasificar(texto: str) -> dict[str, Any]:
    """Texto libre -> acción del catálogo. Nunca lanza: siempre devuelve algo usable."""
    try:
        r = _post_json(
            f"{OLLAMA}/api/chat",
            {
                "model": MODELO,
                "messages": _mensajes(texto),
                "stream": False,
                "format": "json",          # Ollama fuerza JSON válido
                "options": {"temperature": 0},
            },
        )
        crudo = r.get("message", {}).get("content", "")
        datos = json.loads(crudo)
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, TimeoutError) as e:
        return {"accion": "responder", "params": {},
                "decir": "No pude pensar la respuesta.", "error": str(e)}

    accion = str(datos.get("accion", "responder"))
    if accion not in ACCIONES:
        accion = "responder"
    params = datos.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    # El modelo a veces devuelve "10" en vez de 10; el teléfono espera número.
    for clave in ("minutos", "nivel"):
        if clave in params:
            try:
                params[clave] = int(str(params[clave]).strip())
            except (TypeError, ValueError):
                params.pop(clave)
    decir = str(datos.get("decir") or "").strip()

    if accion == "responder":
        decir = responder_conversando(texto) or decir or "No entendí."

    return {"accion": accion, "params": params, "decir": decir}


def responder_conversando(texto: str) -> str:
    """Para lo que no es una orden. Primero Flux; si está apagada, el modelo pelado."""
    if NOVA_API_TOKEN:
        try:
            r = _post_json(f"{NOVA_API}/chat", {"text": texto}, timeout=90, token=NOVA_API_TOKEN)
            respuesta = (r.get("reply") or r.get("response") or r.get("text") or "").strip()
            if respuesta:
                return respuesta[:400]
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
            pass  # Flux apagada o sin la ruta: seguimos con el modelo local
    try:
        r = _post_json(
            f"{OLLAMA}/api/chat",
            {
                "model": MODELO,
                "messages": [
                    {"role": "system", "content": "Eres Flux. Respondes en español, en una o dos frases, "
                                                  "para que se lean en voz alta por el celular."},
                    {"role": "user", "content": texto},
                ],
                "stream": False,
                "options": {"temperature": 0.4},
            },
        )
        return (r.get("message", {}).get("content") or "").strip()[:400]
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return ""


# ------------------------------------------------------------------ servidor


def _ruta_apk() -> Path | None:
    """Dónde está el APK que se sirve en /apk.

    Orden: NOVA_PHONE_APK (ruta explícita), el que compila `nova-phone/` dentro
    de este repositorio y, por compatibilidad, ~/dev/nova-phone.
    """
    candidatas = []
    explicita = os.environ.get("NOVA_PHONE_APK", "").strip()
    if explicita:
        candidatas.append(Path(explicita).expanduser())
    rel = Path("app") / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
    candidatas.append(BASE / "nova-phone" / rel)
    candidatas.append(Path.home() / "dev" / "nova-phone" / rel)
    return next((c for c in candidatas if c.is_file()), None)


def build_app(token: str):
    from fastapi import FastAPI, Header, HTTPException
    from pydantic import BaseModel

    app = FastAPI(title="Flux · puente del teléfono", version="1.0")

    class EntradaVoz(BaseModel):
        texto: str
        # El teléfono puede mandar lo que tiene instalado para afinar "abrir_app".
        apps: list[str] | None = None

    def revisar(authorization: str | None) -> None:
        esperado = f"Bearer {token}"
        if not authorization or not secrets.compare_digest(authorization, esperado):
            raise HTTPException(status_code=401, detail="token inválido")

    @app.get("/health")
    def health():
        return {"ok": True, "modelo": MODELO, "acciones": sorted(ACCIONES)}

    @app.get("/apk")
    def apk():
        """Para instalar la app: el celular abre esta dirección y la descarga."""
        from fastapi.responses import FileResponse

        ruta = _ruta_apk()
        if ruta is None:
            raise HTTPException(
                status_code=404,
                detail="todavía no hay APK compilado (ver nova-phone/README.md, "
                       "o apunta NOVA_PHONE_APK a uno ya hecho)")
        return FileResponse(ruta, media_type="application/vnd.android.package-archive",
                            filename="nova.apk")

    @app.post("/phone/intent")
    def intent(cuerpo: EntradaVoz, authorization: str | None = Header(default=None)):
        revisar(authorization)
        texto = cuerpo.texto.strip()
        if not texto:
            raise HTTPException(status_code=400, detail="texto vacío")
        salida = clasificar(texto)
        print(f"  «{texto}»  ->  {salida['accion']} {salida.get('params')}", flush=True)
        return salida

    return app


def ip_local() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    finally:
        s.close()


def main() -> int:
    import uvicorn

    token = token_del_puente()
    ip = ip_local()
    print()
    print("  Flux · puente del teléfono")
    print("  ─────────────────────────────────────────────")
    print(f"  URL para el celular:  http://{ip}:{PUERTO}")
    print(f"  Token:                {token}")
    print(f"  Modelo:               {MODELO}")
    print()
    print("  Queda expuesto en la red local. El token es la única barrera:")
    print(f"  vive en {TOKEN_FILE.relative_to(BASE)} y se puede borrar para rotarlo.")
    print()
    uvicorn.run(build_app(token), host="0.0.0.0", port=PUERTO, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
