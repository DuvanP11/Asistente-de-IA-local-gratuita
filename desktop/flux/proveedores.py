"""Proveedores de IA.

En automático solo participan los gratuitos: si uno agota su cuota o falla, la petición pasa al
siguiente. Claude (de pago) y Ollama (en el equipo) se usan únicamente si la persona los elige, y
entonces no hay relevo a otro proveedor sin que lo sepa.
"""
import hashlib
import json
import queue
import re
import threading
import time

import httpx

from . import claude

# presupuesto: caracteres de historial que se envían (≈4 por token). Groq gratis admite 8K tokens/min.
PROVEEDORES = {
    "gemini": {
        "nombre": "Gemini", "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "modelos": ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"], "presupuesto": 400_000,
        "max_tokens": 16384, "prueba": "/models", "claves": "https://aistudio.google.com/apikey"},
    "mistral": {
        "nombre": "Mistral", "base": "https://api.mistral.ai/v1",
        "modelos": ["mistral-medium-latest", "mistral-small-latest"], "presupuesto": 200_000,
        "max_tokens": 8192, "prueba": "/models", "claves": "https://console.mistral.ai/api-keys"},
    "groq": {
        "nombre": "Groq", "base": "https://api.groq.com/openai/v1",
        "modelos": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"], "presupuesto": 14_000,
        "max_tokens": 2048, "prueba": "/models", "claves": "https://console.groq.com/keys"},
    "openrouter": {
        "nombre": "OpenRouter", "base": "https://openrouter.ai/api/v1",
        "modelos": ["openrouter/free"], "presupuesto": 200_000,
        "max_tokens": 8192, "prueba": "/key", "claves": "https://openrouter.ai/settings/keys"},
    "claude": {
        "nombre": "Claude", "modelos": list(claude.MODELOS), "presupuesto": 300_000, "tipo": "pago",
        "claves": "https://platform.claude.com/settings/keys"},
    "ollama": {
        "nombre": "Ollama", "base": "http://127.0.0.1:11434/v1", "modelos": [], "presupuesto": 14_000,
        "max_tokens": 2048, "tipo": "local", "claves": "https://ollama.com/download"},
}
GRATIS = [k for k, p in PROVEEDORES.items() if "tipo" not in p]
RAPIDOS = {"gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "mistral-small-latest", "openai/gpt-oss-20b"}
FIRMA_AJENA = {"google": {"thought_signature": "skip_thought_signature_validator"}}


class Fallo(Exception):
    def __init__(self, motivo, espera=0, todo_el_proveedor=False):
        super().__init__(motivo)
        self.motivo, self.espera, self.todo = motivo, espera, todo_el_proveedor


class SinModelos(Exception):
    pass


class Cancelado(Exception):
    pass


def recortar(mensajes, presupuesto):
    """Quita los turnos más viejos (completos, desde un mensaje del usuario) hasta que quepa."""
    def peso(ms):
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in ms)
    inicios = [i for i, m in enumerate(mensajes) if m["role"] == "user"] or [0]
    for i in inicios:
        if peso(mensajes[i:]) <= presupuesto:
            return mensajes[i:]
    ultimo = [dict(m) for m in mensajes[inicios[-1]:]]
    for m in ultimo:  # el turno actual no cabe: se acortan los resultados viejos de herramientas
        if peso(ultimo) <= presupuesto:
            break
        if m["role"] == "tool" and len(m["content"]) > 600:
            m["content"] = m["content"][:500] + "\n[…recortado para que quepa…]"
    if peso(ultimo) > presupuesto:
        raise Fallo("la conversación es muy larga para este modelo")
    return ultimo


def _id_corto(cid):
    """Mistral solo acepta identificadores de 9 letras o números; el mismo id da siempre el mismo resultado."""
    return cid if re.fullmatch(r"[a-zA-Z0-9]{9}", cid) else hashlib.sha256(cid.encode()).hexdigest()[:9]


def adaptar(mensajes, proveedor):
    """Gemini exige devolver su firma en las llamadas; los demás no conocen ese campo."""
    salida = []
    for m in mensajes:
        m = {k: v for k, v in m.items() if not k.startswith("_")}
        if proveedor == "mistral" and m.get("tool_call_id"):
            m["tool_call_id"] = _id_corto(m["tool_call_id"])
        if m.get("tool_calls"):
            llamadas = []
            for i, c in enumerate(m["tool_calls"]):
                c = dict(c)
                extra = c.pop("extra_content", None)
                if proveedor == "gemini" and (extra or i == 0):
                    c["extra_content"] = extra or FIRMA_AJENA
                if proveedor == "mistral":
                    c["id"] = _id_corto(c["id"])
                llamadas.append(c)
            m["tool_calls"] = llamadas
        salida.append(m)
    return salida


def _fallo_http(codigo, texto, cabeceras):
    bajo = texto.lower()
    if codigo in (401, 403) or (codigo == 400 and "api key" in bajo):
        return Fallo("la clave no es válida o no tiene permiso", 600, True)
    if codigo == 402:
        return Fallo("pide saldo; Flux solo usa lo gratuito", 3600, True)
    if codigo == 429:
        try:
            espera = float(cabeceras.get("retry-after", ""))
        except ValueError:
            espera = 3600 if "perday" in bajo or "per day" in bajo or "per-day" in bajo else 60
        return Fallo("llegó a su límite gratuito", max(espera, 5))
    if codigo == 404:
        return Fallo("el modelo ya no está disponible", 3600)
    if codigo == 413:
        return Fallo("la conversación es muy larga para este modelo")
    if codigo >= 500:
        return Fallo("está saturado o no responde", 120)
    return Fallo(f"rechazó la petición (error {codigo})")


class Modelos:
    def __init__(self, datos, leer_clave, cliente=None):
        self.datos, self.leer_clave = datos, leer_clave
        self.http = cliente or httpx.Client(timeout=httpx.Timeout(30, connect=10))
        self.pausas = {}
        self._claude = None
        self._ollama = (0, [])
        self.paciencia = {False: 4, True: 6}  # segundos antes de preguntarle también a otro; True es FluxCode

    def reactivar(self, proveedor):
        self.pausas = {k: v for k, v in self.pausas.items() if k[0] != proveedor}

    def estado(self):
        uso, ahora = self.datos.uso_hoy(), time.time()
        salida = []
        for pid in GRATIS:
            p = PROVEEDORES[pid]
            pausas = [self.pausas.get((pid, m), (0, "")) for m in p["modelos"]]
            libre = min(pausas)
            salida.append({"id": pid, "nombre": p["nombre"], "clave": bool(self.leer_clave(pid)),
                           "uso": uso.get(pid, 0), "claves": p["claves"],
                           "pausa": max(0, int(libre[0] - ahora)), "motivo": libre[1] if libre[0] > ahora else ""})
        return salida

    def ollama(self):
        """Modelos de Ollama en este equipo, o lista vacía si no está abierto. Se recuerda unos segundos."""
        if time.time() - self._ollama[0] > 5:
            try:
                r = self.http.get("http://127.0.0.1:11434/api/tags", timeout=1.5)
                nombres = [m["name"] for m in r.json()["models"]] if r.is_success else []
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                nombres = []
            self._ollama = (time.time(), nombres)
        return self._ollama[1]

    def opciones(self):
        """Lo que se puede elegir ahora mismo: [{valor, nombre, tipo}]."""
        salida = [{"valor": "auto", "nombre": "Automático", "tipo": "gratis"}]
        salida += [{"valor": pid, "nombre": PROVEEDORES[pid]["nombre"], "tipo": "gratis"}
                   for pid in GRATIS if self.leer_clave(pid)]
        if self.leer_clave("claude"):
            salida += [{"valor": f"claude/{m}", "nombre": n, "tipo": "de pago"} for m, n in claude.MODELOS.items()]
        return salida + [{"valor": f"ollama/{m}", "nombre": m, "tipo": "Ollama"} for m in self.ollama()]

    def _api_claude(self, clave):
        if not self._claude or self._claude[0] != clave:
            self._claude = (clave, claude.cliente(clave, self.http_claude))
        return self._claude[1]

    def preparar(self):
        """Carga el SDK de Claude en segundo plano si está elegido, para que el primer mensaje no espere."""
        clave = self.leer_clave("claude")
        if clave and self.datos.ajuste("proveedor", "auto").startswith("claude/"):
            threading.Thread(target=lambda: self._api_claude(clave).beta.messages, daemon=True).start()

    http_claude = None  # lo usan las pruebas

    def _probar_claude(self, clave):
        import anthropic
        try:
            self._api_claude(clave).models.list(limit=1)
        except anthropic.APIConnectionError:
            return "No pude conectarme para comprobar la clave. Revisa tu conexión."
        except anthropic.APIStatusError as e:
            return "" if e.status_code == 429 else f"Claude no aceptó la clave (error {e.status_code})."
        return ""

    def probar(self, pid, clave):
        p = PROVEEDORES[pid]
        if pid == "claude":
            return self._probar_claude(clave)
        try:
            r = self.http.get(p["base"] + p["prueba"], headers={"Authorization": f"Bearer {clave}"})
        except httpx.HTTPError:
            return "No pude conectarme para comprobar la clave. Revisa tu conexión."
        if r.status_code == 429 or r.is_success:
            return ""
        return f"{p['nombre']} no aceptó la clave (error {r.status_code})."

    def _orden(self, codigo, elegido="auto"):
        """Para conversar, primero los rápidos; para código, primero el más capaz."""
        pid, _, modelo = elegido.partition("/")
        if modelo:
            yield pid, modelo
            return
        for pid in ([pid] if pid in GRATIS else GRATIS):
            p = PROVEEDORES[pid]
            modelos = p["modelos"] if codigo else sorted(p["modelos"], key=lambda m: m not in RAPIDOS)
            for modelo in modelos:
                yield pid, modelo

    def responder(self, mensajes, herramientas, emitir, cancelado, codigo=False):
        """Devuelve el mensaje del asistente.

        Si un modelo no empieza a contestar en unos segundos, se le pregunta también al siguiente y
        gana el primero que responda. Así un modelo colgado no deja esperando a la persona.
        """
        problemas, turnos, claves = [], [], {}
        elegido = self.datos.ajuste("proveedor", "auto")
        aparte = elegido.startswith(("claude/", "ollama/"))
        for pid, modelo in self._orden(codigo, elegido):
            claves.setdefault(pid, "local" if pid == "ollama" else self.leer_clave(pid))
            if not claves[pid]:
                continue
            hasta, motivo = self.pausas.get((pid, modelo), (0, ""))
            if hasta > time.time() and not aparte:
                problemas.append(f"{PROVEEDORES[pid]['nombre']}: {motivo}")
            else:
                turnos.append((pid, modelo))
        if not any(claves.values()):
            raise SinModelos("Falta una clave gratuita. Agrégala en Ajustes para empezar." if elegido == "auto"
                             else "El modelo elegido no tiene clave. Agrégala en Ajustes o elige Automático.")
        cola, vivos, ganador, sin_proveedor = queue.Queue(), {}, None, set()
        paciencia = self.paciencia[codigo]
        limite = 0

        def intentar(n, pid, modelo, alto):
            try:
                m = self._pedir(pid, PROVEEDORES[pid], modelo, claves[pid], mensajes, herramientas,
                                lambda e: cola.put((n, "evento", e)), lambda: alto.is_set() or cancelado())
                cola.put((n, "fin", m))
            except Fallo as f:
                cola.put((n, "fallo", f))
            except Cancelado:
                pass
            except Exception as e:
                cola.put((n, "fallo", Fallo(f"falló ({type(e).__name__})", 30)))
        try:
            siguiente = 0
            while True:
                if cancelado():
                    raise Cancelado
                if ganador is None and time.monotonic() >= limite:
                    while siguiente < len(turnos) and turnos[siguiente][0] in sin_proveedor:
                        siguiente += 1
                    if siguiente < len(turnos):
                        n, siguiente = siguiente, siguiente + 1
                        vivos[n] = threading.Event()
                        threading.Thread(target=intentar, args=(n, *turnos[n], vivos[n]), daemon=True).start()
                        limite = time.monotonic() + paciencia
                    elif not vivos:
                        if elegido != "auto":
                            raise SinModelos(". ".join(dict.fromkeys(problemas))
                                             + ". Prueba de nuevo o elige Automático junto al mensaje.")
                        raise SinModelos("Ningún modelo gratuito está disponible ahora. "
                                         + ". ".join(dict.fromkeys(problemas)) + ".")
                try:
                    n, que, dato = cola.get(timeout=0.1)
                except queue.Empty:
                    continue
                if n not in vivos:
                    continue
                pid, modelo = turnos[n]
                if que == "fallo":
                    vivos.pop(n)
                    nombre = PROVEEDORES[pid]["nombre"]
                    problemas.append(f"{nombre}: {dato.motivo}")
                    if dato.todo:
                        sin_proveedor.add(pid)
                    if dato.espera:
                        for m in (PROVEEDORES[pid]["modelos"] if dato.todo else [modelo]):
                            self.pausas[(pid, m)] = (time.time() + dato.espera, dato.motivo)
                    if ganador == n or not vivos:
                        emitir({"t": "relevo", "texto": f"{nombre} {dato.motivo}."
                                + (" Pruebo con otro modelo…" if siguiente < len(turnos) else "")})
                        ganador, limite = None, 0
                    continue
                if ganador is None:
                    ganador = n
                    for otro in [x for x in vivos if x != n]:
                        vivos.pop(otro).set()
                        if otro < n:  # empezó antes y sigue callado: no hacer esperar en el próximo mensaje
                            self.pausas[turnos[otro]] = (time.time() + 180, "está lento")
                if que == "evento":
                    emitir(dato)
                else:
                    return dato
        finally:
            for alto in vivos.values():
                alto.set()

    def _pedir(self, pid, p, modelo, clave, mensajes, herramientas, emitir, cancelado):
        if pid != "claude":
            mensajes = [{k: v for k, v in m.items() if k != "_claude"} for m in mensajes]
        fijo = len(json.dumps([mensajes[0], herramientas], ensure_ascii=False))
        recientes = recortar(mensajes[1:], p["presupuesto"] - fijo)
        if pid == "claude":
            self.datos.contar(pid)
            return claude.pedir(self._api_claude(clave), modelo, [mensajes[0], *recientes], herramientas,
                                emitir, cancelado)
        cuerpo = {"model": modelo, "stream": True, "max_tokens": p["max_tokens"],
                  "messages": adaptar([mensajes[0], *recientes], pid)}
        if herramientas:
            cuerpo["tools"] = herramientas
        if pid == "ollama":  # sin tarjeta gráfica, «pensar» antes de contestar multiplica la espera
            cuerpo["reasoning_effort"] = "none"
        self.datos.contar(pid)
        texto, llamadas, fin = [], [], None
        try:
            with self.http.stream("POST", p["base"] + "/chat/completions", json=cuerpo,
                                  headers={"Authorization": f"Bearer {clave}"},
                                  # en este equipo, cargar el modelo puede tardar minutos
                                  timeout=httpx.Timeout(300 if pid == "ollama" else 30, connect=10)) as r:
                if r.status_code != 200:
                    r.read()
                    raise _fallo_http(r.status_code, r.text, r.headers)
                for linea in r.iter_lines():
                    if cancelado():
                        raise Cancelado("".join(texto))
                    if not linea.startswith("data:"):
                        continue
                    dato = linea[5:].strip()
                    if dato == "[DONE]":
                        break
                    trozo = json.loads(dato)
                    if trozo.get("error"):
                        cod = trozo["error"].get("code")
                        raise _fallo_http(cod if isinstance(cod, int) else 500, json.dumps(trozo["error"]), {})
                    if not trozo.get("choices"):
                        continue
                    op = trozo["choices"][0]
                    fin = op.get("finish_reason") or fin
                    delta = op.get("delta") or {}
                    if delta.get("content"):
                        texto.append(delta["content"])
                        emitir({"t": "texto", "v": delta["content"]})
                    for c in delta.get("tool_calls") or []:
                        self._sumar(llamadas, c)
        except httpx.TimeoutException:
            raise Fallo("tardó demasiado en responder", 300) from None
        except httpx.HTTPError:
            raise Fallo("no se pudo conectar", 15, True) from None
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            raise Fallo("envió una respuesta que no se entiende", 30) from None
        if fin is None:
            raise Fallo("cortó la respuesta a la mitad", 15)
        if fin == "length" and llamadas:
            raise Fallo("no alcanzó a terminar la acción")
        if not llamadas and not "".join(texto).strip():
            raise Fallo("devolvió una respuesta vacía", 15)
        mensaje = {"role": "assistant", "content": "".join(texto), "_modelo": f"{p['nombre']} · {modelo}"}
        if fin == "length":
            mensaje["_cortado"] = True
        if llamadas:
            mensaje["tool_calls"] = [{k: v for k, v in c.items() if k != "_i"} for c in llamadas]
        return mensaje

    @staticmethod
    def _sumar(llamadas, c):
        """Une los fragmentos. Algunos proveedores repiten el índice en llamadas distintas."""
        i, cid = c.get("index", 0), c.get("id")
        actual = next((x for x in reversed(llamadas) if x["_i"] == i), None)
        if actual is None or (cid and actual["id"] and cid != actual["id"]):
            actual = {"_i": i, "id": cid or f"llamada_{len(llamadas)}_{time.time_ns()}", "type": "function",
                      "function": {"name": "", "arguments": ""}}
            llamadas.append(actual)
        f = c.get("function") or {}
        actual["function"]["name"] = actual["function"]["name"] or f.get("name") or ""
        actual["function"]["arguments"] += f.get("arguments") or ""
        if c.get("extra_content"):
            actual["extra_content"] = c["extra_content"]
