"""Servidor local de la interfaz: solo 127.0.0.1, con un pase secreto por sesión."""
import hmac
import json
import secrets
import threading
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .agente import Agente, Turno, resumen
from .herramientas import Error, validar_proyecto
from .memoria import Memoria
from .proveedores import GRATIS, PROVEEDORES, Modelos

WEB = Path(__file__).parent / "web"
ARCHIVOS = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
            "/app.js": ("app.js", "text/javascript"), "/logo.svg": ("logo.svg", "image/svg+xml")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Llaves:
    """Las claves viven en el Administrador de credenciales de Windows, nunca en archivos."""

    def __init__(self):
        import keyring
        self._k, self._cache = keyring, {}

    def leer(self, pid):
        if pid not in self._cache:
            self._cache[pid] = self._k.get_password("Flux Desktop", pid)
        return self._cache[pid]

    def guardar(self, pid, clave):
        if clave:
            self._k.set_password("Flux Desktop", pid, clave)
        elif self.leer(pid):
            self._k.delete_password("Flux Desktop", pid)
        self._cache[pid] = clave or None


class Flux:
    def __init__(self, datos, llaves, cliente=None, sistema=None):
        self.datos, self.llaves = datos, llaves
        self.modelos = Modelos(datos, llaves.leer, cliente)
        self.memoria = Memoria(datos, sistema)
        self.agente = Agente(datos, self.modelos, self.memoria)
        self.turnos, self.cierre = {}, threading.Lock()
        self.pase = secrets.token_urlsafe(32)
        self.elegir_carpeta = None  # lo pone la ventana de escritorio

    def servir(self, puerto=0):
        self.modelos.preparar()
        self.http = ThreadingHTTPServer(("127.0.0.1", puerto), type("M", (Manejador,), {"flux": self}))
        self.http.daemon_threads = True
        self.puerto = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.puerto}/?pase={self.pase}"

    def cerrar(self):
        for t in list(self.turnos.values()):
            t.parar.set()
        self.http.shutdown()


class Manejador(BaseHTTPRequestHandler):
    flux: Flux
    server_version, sys_version = "Flux", ""

    def log_message(self, *_):
        pass

    def _enviar(self, codigo, cuerpo=b"", tipo="application/json", **extra):
        if not isinstance(cuerpo, bytes):
            cuerpo = json.dumps(cuerpo, ensure_ascii=False).encode()
        self.send_response(codigo)
        self._cabeceras(tipo + "; charset=utf-8")
        for k, v in extra.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _cabeceras(self, tipo):
        for k, v in {"Content-Type": tipo, "Cache-Control": "no-store", "Content-Security-Policy": CSP,
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}.items():
            self.send_header(k, v)

    def _host_ok(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.flux.puerto}"

    def _pase_ok(self):
        c = SimpleCookie(self.headers.get("Cookie", "")).get(f"flux{self.flux.puerto}")
        return bool(c) and hmac.compare_digest(c.value.encode(), self.flux.pase.encode())

    def do_GET(self):
        u = urlsplit(self.path)
        if not self._host_ok():
            return self._enviar(403, {"error": "No permitido"})
        pase = parse_qs(u.query).get("pase", [""])[0]
        if u.path == "/" and pase:
            if not hmac.compare_digest(pase.encode(), self.flux.pase.encode()):
                return self._enviar(403, {"error": "No permitido"})
            return self._enviar(303, b"", Location="/", Set_Cookie=(
                f"flux{self.flux.puerto}={pase}; HttpOnly; SameSite=Strict; Path=/"))
        if not self._pase_ok():
            return self._enviar(403, {"error": "Abre Flux desde su aplicación."})
        if u.path in ARCHIVOS:
            nombre, tipo = ARCHIVOS[u.path]
            return self._enviar(200, (WEB / nombre).read_bytes(), tipo)
        self._api("GET", u.path, {k: v[0] for k, v in parse_qs(u.query).items()})

    def do_POST(self):
        if not self._host_ok() or not self._pase_ok() or \
                self.headers.get("Origin") != f"http://127.0.0.1:{self.flux.puerto}":
            return self._enviar(403, {"error": "No permitido"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= 1_000_000:
                return self._enviar(413, {"error": "El mensaje es demasiado largo."})
            datos = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(datos, dict):
                raise ValueError
        except ValueError:
            return self._enviar(400, {"error": "Petición inválida"})
        self._api("POST", urlsplit(self.path).path, datos)

    def _api(self, metodo, ruta, d):
        f = getattr(self, f"{metodo.lower()}_{ruta.removeprefix('/api/').replace('/', '_')}", None) \
            if ruta.startswith("/api/") else None
        if not f:
            return self._enviar(404, {"error": "No existe"})
        try:
            r = f(d)
            if r is not None:
                self._enviar(200, r)
        except (Error, KeyError, TypeError, ValueError) as e:
            self._enviar(400, {"error": str(e) if isinstance(e, Error) else "Petición inválida"})

    # --- consultas
    def get_estado(self, _):
        x = self.flux
        return {"version": __version__, "modelos": x.modelos.estado(),
                "opciones": x.modelos.opciones(), "elegido": x.datos.ajuste("proveedor", "auto"),
                "claude": bool(x.llaves.leer("claude")), "tema": x.datos.ajuste("tema", "auto"),
                "memoria": x.memoria.estado(), "carpetas": x.elegir_carpeta is not None}

    def get_conversaciones(self, d):
        return self.flux.datos.lista(d.get("q", ""))

    def get_conversacion(self, d):
        cid = int(d["id"])
        conv = self.flux.datos.conversacion(cid)
        if not conv:
            raise Error("Esa conversación ya no existe.")
        ms, nombres = [], {}
        for m in self.flux.datos.mensajes(cid):
            if m["role"] == "tool":
                que = nombres.get(m["tool_call_id"], ("", ""))
                ms.append({"rol": "paso", "nombre": que[0], "que": que[1], "ok": m.get("_ok", True),
                           "salida": m["content"][:4000]})
                continue
            for c in m.get("tool_calls") or []:
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                nombres[c["id"]] = (c["function"]["name"], resumen(c["function"]["name"], args))
            if m["content"]:
                ms.append({"rol": m["role"], "texto": m["content"], "modelo": m.get("_modelo", ""),
                           "cortado": m.get("_cortado", False)})
        return {**conv, "mensajes": ms, "activo": cid in self.flux.turnos}

    # --- acciones
    def post_borrar(self, d):
        cid = int(d["id"])
        if cid in self.flux.turnos:
            raise Error("Detén la respuesta antes de borrar.")
        self.flux.datos.borrar(cid)
        return {}

    def post_renombrar(self, d):
        titulo = d["titulo"].strip()[:80]
        if not titulo:
            raise Error("Escribe un nombre.")
        self.flux.datos.renombrar(int(d["id"]), titulo)
        return {}

    def post_clave(self, d):
        pid, clave = d["proveedor"], d.get("clave", "").strip()
        if pid not in PROVEEDORES or pid == "ollama":
            raise Error("Proveedor desconocido.")
        if clave:
            if not clave.isascii() or any(c.isspace() for c in clave):
                raise Error("La clave tiene caracteres que no corresponden.")
            problema = self.flux.modelos.probar(pid, clave)
            if problema:
                raise Error(problema)
        self.flux.llaves.guardar(pid, clave)
        if not clave and self.flux.datos.ajuste("proveedor", "auto").split("/")[0] == pid:
            self.flux.datos.fijar("proveedor", "auto")
        self.flux.modelos.reactivar(pid)
        # quien solo conecta Claude quiere usar Claude: no dejar el selector en «Automático» sin nada gratis
        if clave and pid == "claude" and self.flux.datos.ajuste("proveedor", "auto") == "auto" \
                and not any(self.flux.llaves.leer(g) for g in GRATIS):
            self.flux.datos.fijar("proveedor", "claude/claude-opus-5-6")
        return self.get_estado({})

    def post_proveedor(self, d):
        if d["valor"] not in [o["valor"] for o in self.flux.modelos.opciones()]:
            raise Error("Ese modelo no está disponible.")
        self.flux.datos.fijar("proveedor", d["valor"])
        self.flux.modelos.preparar()
        return self.get_estado({})

    def post_tema(self, d):
        if d["tema"] not in ("auto", "claro", "oscuro"):
            raise Error("Tema desconocido.")
        self.flux.datos.fijar("tema", d["tema"])
        return {}

    def post_olvidar(self, d):
        self.flux.memoria.olvidar(d["texto"])
        return self.flux.memoria.estado()

    def post_boveda(self, d):
        self.flux.memoria.elegir(d["ruta"])
        return self.flux.memoria.estado()

    def post_carpeta(self, d):
        ruta = d.get("ruta") or (self.flux.elegir_carpeta() if self.flux.elegir_carpeta else None)
        return {"ruta": str(validar_proyecto(ruta)) if ruta else None}

    def post_abrir(self, d):
        if urlsplit(d["url"]).scheme not in ("http", "https"):
            raise Error("Ese enlace no se puede abrir.")
        webbrowser.open(d["url"])
        return {}

    def post_detener(self, d):
        t = self.flux.turnos.get(int(d["id"]))
        if t:
            t.parar.set()
        return {}

    def post_permiso(self, d):
        t = self.flux.turnos.get(int(d["conv"]))
        if not t or not t.decidir(d["id"], d.get("ok") is True):
            raise Error("Esa solicitud ya no está activa.")
        return {}

    def post_chat(self, d):
        x, texto = self.flux, d["texto"].strip()
        if not texto:
            raise Error("Escribe un mensaje.")
        cid = d.get("id")
        if cid is None:
            proyecto = str(validar_proyecto(d["proyecto"])) if d.get("proyecto") else None
            cid = x.datos.crear(" ".join(texto.split())[:60], proyecto)
        elif not x.datos.conversacion(int(cid)):
            raise Error("Esa conversación ya no existe.")
        cid, turno, cola = int(cid), Turno(), Queue()
        with x.cierre:
            if cid in x.turnos:
                raise Error("Flux todavía está respondiendo en este chat.")
            x.turnos[cid] = turno

        cola.put({"t": "inicio", "id": cid})

        def trabajar():
            try:
                x.agente.correr(cid, texto, turno, cola.put)
            except Exception as e:  # el turno falla, la aplicación sigue
                cola.put({"t": "error", "v": f"Algo falló dentro de Flux ({type(e).__name__})."})
            finally:
                x.turnos.pop(cid, None)
                cola.put(None)
        threading.Thread(target=trabajar, daemon=True).start()
        self.send_response(200)
        self._cabeceras("application/x-ndjson; charset=utf-8")
        self.end_headers()
        while True:
            try:
                e = cola.get(timeout=10)
            except Empty:
                e = {"t": "sigue"}
            if e is None:
                return
            try:
                self.wfile.write(json.dumps(e, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()
            except OSError:  # se cerró la ventana: no seguir gastando cuota
                turno.parar.set()
                return
