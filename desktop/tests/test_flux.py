import http.client
import json
import os
import threading
import time

import httpx2
import pytest

from flux.agente import Agente, Turno
from flux.datos import Datos
from flux.herramientas import Error, Herramientas, validar_proyecto
from flux.memoria import Memoria
from flux.proveedores import Fallo, Modelos, SinModelos, recortar
from flux.servidor import Flux
from tests.simulado import Guion, llamada, sse

TODAS = {"gemini": "k1", "groq": "k2", "openrouter": "k3"}


class SO:
    """Un Windows de mentira: nunca se toca el Obsidian real."""

    def __init__(self, datos, instalado=True, abierto=False):
        self.base = datos.base
        self.config, self.documentos = self.base / "ob" / "obsidian.json", self.base / "docs"
        self.instalado, self.abierto = lambda: instalado, lambda: abierto

    def con(self, *nombres):
        vs = {}
        for i, n in enumerate(nombres):
            (self.base / n).mkdir(exist_ok=True)
            vs[str(i)] = {"path": str(self.base / n), "ts": i}
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(json.dumps({"vaults": vs, "otro": 1}))
        return self


@pytest.fixture
def datos(tmp_path_factory):
    base = tmp_path_factory.mktemp("datos")
    d = Datos(base / "t.db")
    d.base = base
    return d


def armar(datos, *pasos, claves=TODAS):
    g = Guion(*pasos)
    return g, Agente(datos, Modelos(datos, claves.get, g.cliente), Memoria(datos, SO(datos)))


def correr(agente, datos, texto="hola", proyecto=None, permitir=True):
    cid, turno, ev = datos.crear("t", str(proyecto) if proyecto else None), Turno(), []

    def emitir(e):
        ev.append(e)
        if e["t"] == "permiso":
            threading.Thread(target=turno.decidir, args=(e["id"], permitir)).start()
    agente.correr(cid, texto, turno, emitir)
    return cid, ev


def test_responde_y_guarda(datos):
    g, a = armar(datos, sse({"content": "Ho"}, {"content": "la"}))
    cid, ev = correr(a, datos)
    assert [m["content"] for m in datos.mensajes(cid)] == ["hola", "Hola"]
    assert g.pedidos[0][0] == "generativelanguage.googleapis.com" and datos.uso_hoy() == {"gemini": 1}


def test_relevo_por_cuota_y_pausa(datos):
    g, a = armar(datos, (429, "quota PerDay"), (429, "x", {"retry-after": "7"}), (503, "x"), sse({"content": "soy groq"}),
                 sse({"content": "otra vez"}))
    cid, ev = correr(a, datos)
    assert datos.mensajes(cid)[-1]["_modelo"].startswith("Groq")
    assert sum(e["t"] == "relevo" for e in ev) == 3
    correr(a, datos)
    assert g.pedidos[-1][0] == "api.groq.com" and len(g.pedidos) == 5  # Gemini sigue en pausa
    assert a.modelos.estado()[0]["pausa"] > 0


@pytest.mark.parametrize("malo", [sse({"content": "a medi"}, fin=None), sse({"content": ""}), "data: {roto\n\n",
                                  'data: {"error":{"code":429,"message":"x"}}\n\n', (500, "x"), (404, "x"), (400, "x")])
def test_respuesta_mala_no_se_guarda(datos, malo):
    _, a = armar(datos, malo, sse({"content": "bien"}))
    cid, _ = correr(a, datos)
    assert [m["content"] for m in datos.mensajes(cid)] == ["hola", "bien"]


def test_clave_mala_salta_el_proveedor(datos):
    g, a = armar(datos, (400, "API key not valid"), sse({"content": "ok"}))
    correr(a, datos)
    assert [p[0] for p in g.pedidos] == ["generativelanguage.googleapis.com", "api.groq.com"]


def test_sin_claves_y_todos_caidos(datos):
    _, a = armar(datos, claves={})
    assert "Falta una clave" in correr(a, datos)[1][-1]["v"]
    _, a = armar(datos, *[(429, "x")] * 6)
    assert "Ningún modelo" in correr(a, datos)[1][-1]["v"]


def test_firma_de_gemini_ida_y_relevo(datos, tmp_path):
    firma = {"google": {"thought_signature": "ABC"}}
    (tmp_path / "p").mkdir()
    g, a = armar(datos, sse(llamada("listar", {"ruta": "."}, extra_content=firma), fin="tool_calls"),
                 *[(429, "x")] * 3, sse({"content": "fin"}))
    correr(a, datos, proyecto=tmp_path / "p")
    con = [p[1]["messages"][2]["tool_calls"][0] for p in g.pedidos[1:]]
    assert con[0]["extra_content"] == firma and "extra_content" not in con[3]
    assert not any(k.startswith("_") for m in g.pedidos[4][1]["messages"] for k in m)


def test_llamadas_en_fragmentos_y_mismo_indice(datos, tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p/a.txt").write_text("uno")
    g, a = armar(datos, sse(llamada("leer", '{"ru'), {"tool_calls": [{"index": 0, "function": {"arguments": 'ta":"a.txt"}'}}]},
                            llamada("listar", {"ruta": "."}, cid="c2"), fin="tool_calls"), sse({"content": "fin"}))
    correr(a, datos, proyecto=tmp_path / "p")
    res = [m["content"] for m in g.pedidos[1][1]["messages"] if m["role"] == "tool"]
    assert res == ["1\tuno", "a.txt"]


@pytest.mark.parametrize("ok", [True, False])
def test_editar_pide_permiso(datos, tmp_path, ok):
    p = tmp_path / "p"
    p.mkdir()
    (p / "a.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    _, a = armar(datos, sse(llamada("editar", {"ruta": "a.py", "antes": "x = 1\ny", "despues": "x = 9\ny"}), fin="tool_calls"),
                 sse({"content": "fin"}))
    cid, ev = correr(a, datos, proyecto=p, permitir=ok)
    assert (p / "a.py").read_bytes() == (b"x = 9\r\ny = 2\r\n" if ok else b"x = 1\r\ny = 2\r\n")
    assert "+x = 9" in next(e for e in ev if e["t"] == "permiso")["detalle"]
    assert datos.mensajes(cid)[2]["_ok"] is ok


def test_argumentos_cortados_no_se_ejecutan(datos, tmp_path):
    p = tmp_path / "p"
    p.mkdir()
    _, a = armar(datos, sse(llamada("escribir", '{"ruta":"a","contenido":"medi'), fin="length"),
                 sse(llamada("escribir", '{"ruta":"a"'), fin="tool_calls"), sse({"content": "fin"}))
    correr(a, datos, proyecto=p)
    assert list(p.iterdir()) == []


def test_rutas_y_secretos(datos, tmp_path):
    p = tmp_path / "p"
    (p / ".git").mkdir(parents=True)
    (p / ".env").write_text("CLAVE=secreto")
    (tmp_path / "fuera.txt").write_text("secreto")
    h = Herramientas(None, p)
    for r in ["../fuera.txt", str(tmp_path / "fuera.txt"), ".env", ".ENV", ".git/config", "sub/.env.local", "id_rsa"]:
        with pytest.raises(Error):
            h.preparar("leer", {"ruta": r})
        with pytest.raises(Error):
            h.preparar("escribir", {"ruta": r, "contenido": "x"})
    assert h.preparar("buscar", {"texto": "secreto"})[1](lambda: False) == "Sin resultados."
    with pytest.raises(Error):
        validar_proyecto(os.path.expanduser("~"))
    with pytest.raises(Error):
        Herramientas(None).preparar("ejecutar", {"comando": "echo x"})


def test_archivo_cambia_mientras_espera(datos, tmp_path):
    (tmp_path / "a.txt").write_text("uno")
    _, hacer = Herramientas(None, tmp_path).preparar("escribir", {"ruta": "a.txt", "contenido": "dos"})
    (tmp_path / "a.txt").write_text("otra persona")
    with pytest.raises(Error):
        hacer(lambda: False)
    assert (tmp_path / "a.txt").read_text() == "otra persona"


def test_ejecutar_y_detener(datos, tmp_path):
    h = Herramientas(None, tmp_path)
    permiso, hacer = h.preparar("ejecutar", {"comando": "echo canción"})
    assert permiso["tipo"] == "comando" and "canción" in hacer(lambda: False)
    t = time.time()
    dormir = "Start-Sleep 30" if os.name == "nt" else "sleep 30"
    assert "detenido" in h.preparar("ejecutar", {"comando": dormir})[1](lambda: time.time() - t > 1)
    assert time.time() - t < 12


def test_mistral_recibe_ids_validos(datos, tmp_path):
    g, a = armar(datos, sse(llamada("listar", {"ruta": "."}, cid="function-call-123"), fin="tool_calls"),
                 *[(503, "x")] * 3, sse({"content": "fin"}), claves={"gemini": "a", "mistral": "b"})
    cid, _ = correr(a, datos, proyecto=tmp_path)
    ms = g.pedidos[-1][1]["messages"]
    assert g.pedidos[-1][0] == "api.mistral.ai" and len(ms[3]["tool_call_id"]) == 9
    assert ms[2]["tool_calls"][0]["id"] == ms[3]["tool_call_id"] and "extra_content" not in ms[2]["tool_calls"][0]
    assert datos.mensajes(cid)[1]["tool_calls"][0]["id"] == "function-call-123"


def test_modelo_colgado_no_hace_esperar(datos):
    g, a = armar(datos, sse({"content": "tarde"}), sse({"content": "rápido"}), sse({"content": "otra"}))
    normal, suelta = a.modelos._pedir, threading.Event()

    def pedir_lento(pid, p, modelo, *r):
        if modelo == "gemini-3.5-flash-lite":
            suelta.wait(10)
        return normal(pid, p, modelo, *r)
    a.modelos._pedir, a.modelos.paciencia = pedir_lento, {False: 0.3, True: 0.3}
    t = time.time()
    cid, ev = correr(a, datos)
    assert time.time() - t < 3 and datos.mensajes(cid)[-1]["_modelo"].endswith("3.1-flash-lite")
    assert a.modelos.pausas[("gemini", "gemini-3.5-flash-lite")][1] == "está lento"
    suelta.set()


def test_detener_corta_aunque_el_modelo_este_colgado(datos):
    _, a = armar(datos)
    a.modelos._pedir = lambda *_: time.sleep(8)
    cid, turno, ev = datos.crear("t"), Turno(), []
    threading.Timer(0.5, turno.parar.set).start()
    t = time.time()
    a.correr(cid, "hola", turno, ev.append)
    assert time.time() - t < 2 and ev[-1]["v"] == "Detenido."


def test_orden_segun_el_uso(datos):
    m = Modelos(datos, TODAS.get)
    assert next(m._orden(False))[1] == "gemini-3.5-flash-lite" and next(m._orden(True))[1] == "gemini-3.8-flash"


def test_memoria_en_obsidian(datos):
    so = SO(datos).con("vieja", "nueva")
    m = Memoria(datos, so)
    datos.recordar("dato de la versión anterior")
    nota = datos.base / "nueva" / "Flux" / "Memoria.md"
    assert m.recuerdos() == ["dato de la versión anterior"] and datos.recuerdos() == []
    m.recordar("usa\nPython")
    m.recordar("usa Python")
    nota.write_text(nota.read_text("utf-8") + "\nUna línea mía\n- escrito en Obsidian", "utf-8")
    m.olvidar("usa Python")
    assert m.recuerdos() == ["dato de la versión anterior", "escrito en Obsidian"]
    assert "Una línea mía" in nota.read_text("utf-8")
    m.elegir(str(datos.base / "vieja"))
    assert m.recuerdos() == []
    with pytest.raises(Error):
        m.elegir(str(datos.base))


def test_sin_obsidian_pide_descargarlo(datos):
    m = Memoria(datos, SO(datos, instalado=False))
    e = m.estado()
    assert not e["instalado"] and e["boveda"] is None and e["descarga"] == "https://obsidian.md/download"
    with pytest.raises(Error, match="obsidian.md/download"):
        Herramientas(m).preparar("recordar", {"texto": "x"})


@pytest.mark.parametrize("abierto", [False, True])
def test_obsidian_sin_bovedas_crea_una(datos, abierto):
    so = SO(datos, abierto=abierto)
    m = Memoria(datos, so)
    m.recordar("x")
    assert (so.documentos / "Flux Memoria/Flux/Memoria.md").is_file()
    assert m.estado()["registrada"] is not abierto and so.config.exists() is not abierto


def test_buscar_notas_pide_permiso(datos):
    so = SO(datos).con("b")
    (datos.base / "b/Viaje.md").write_text("El viaje a Cali es en mayo", "utf-8")
    permiso, hacer = Herramientas(Memoria(datos, so)).preparar("buscar_notas", {"texto": "viaje cali"})
    assert permiso["tipo"] == "notas" and "Viaje.md" in permiso["detalle"] and "mayo" in hacer(None)


def test_recortar_respeta_turnos():
    ms = [{"role": "user", "content": "a" * 500}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
    assert recortar(ms, 200) == ms[2:]
    with pytest.raises(Fallo):
        recortar([{"role": "user", "content": "a" * 500}], 200)


def test_memoria_llega_al_modelo(datos):
    g, a = armar(datos, sse(llamada("recordar", {"texto": "Trabaja en Fluxa"}), fin="tool_calls"), sse({"content": "ok"}))
    correr(a, datos)
    assert "Trabaja en Fluxa" in g.pedidos[1][1]["messages"][0]["content"]


class LlavesDePrueba(dict):
    leer = dict.get
    guardar = dict.__setitem__


@pytest.fixture
def app(datos):
    g = Guion(sse({"content": "Hola"}))
    f = Flux(datos, LlavesDePrueba(gemini="k-secreta"), g.cliente, SO(datos))
    f.servir()
    yield f
    f.cerrar()


def pedir(f, metodo, ruta, cuerpo=None, **cab):
    c = http.client.HTTPConnection("127.0.0.1", f.puerto, timeout=10)
    cabeceras = {"Cookie": f"flux{f.puerto}={f.pase}", "Origin": f"http://127.0.0.1:{f.puerto}", **cab}
    c.request(metodo, ruta, json.dumps(cuerpo) if cuerpo is not None else None, {k: v for k, v in cabeceras.items() if v})
    r = c.getresponse()
    return r, r.read().decode()


def test_servidor_cierra_la_puerta(app):
    assert pedir(app, "GET", "/api/estado", Cookie=None)[0].status == 403
    assert pedir(app, "GET", "/api/estado", Host="malo.com")[0].status == 403
    assert pedir(app, "GET", "/?pase=otro", Cookie=None)[0].status == 403
    assert pedir(app, "POST", "/api/borrar", {"id": 1}, Origin="http://malo.com")[0].status == 403
    assert pedir(app, "POST", "/api/abrir", {"url": "file:///c:/x"})[0].status == 400
    assert pedir(app, "GET", "/api/__init__")[0].status == 404
    r, t = pedir(app, "GET", "/api/estado")
    assert r.status == 200 and "k-secreta" not in t


def test_servidor_chat_completo(app):
    r, t = pedir(app, "POST", "/api/chat", {"id": None, "texto": "hola"})
    ev = [json.loads(x) for x in t.splitlines()]
    cid = next(e for e in ev if e["t"] == "inicio")["id"]
    assert any(e["t"] == "texto" and e["v"] == "Hola" for e in ev)
    c = json.loads(pedir(app, "GET", f"/api/conversacion?id={cid}")[1])
    assert [m["rol"] for m in c["mensajes"]] == ["user", "assistant"] and not c["activo"]
    pedir(app, "POST", "/api/borrar", {"id": cid})
    assert json.loads(pedir(app, "GET", "/api/conversaciones")[1]) == []


def flujo_claude(bloques, motivo="end_turn"):
    """Eventos como los que envía la API de Claude."""
    ev = [("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "content": [],
           "model": "claude-opus-5-6", "stop_reason": None, "stop_sequence": None,
           "usage": {"input_tokens": 1, "output_tokens": 1}}})]
    for i, (inicio, *deltas) in enumerate(bloques):
        ev += [("content_block_start", {"index": i, "content_block": inicio})]
        ev += [("content_block_delta", {"index": i, "delta": d}) for d in deltas]
        ev += [("content_block_stop", {"index": i})]
    ev += [("message_delta", {"delta": {"stop_reason": motivo, "stop_sequence": None}, "usage": {"output_tokens": 5}}),
           ("message_stop", {})]
    return "".join(f"event: {n}\ndata: {json.dumps({'type': n, **d})}\n\n" for n, d in ev)


def con_claude(datos, *pasos):
    pedidos, cola = [], list(pasos)

    def r(req):
        pedidos.append((req, json.loads(req.content)))
        p = cola.pop(0)
        if isinstance(p, tuple):
            return httpx2.Response(p[0], json={"type": "error", "error": {"type": "x", "message": p[1]}})
        return httpx2.Response(200, text=p, headers={"content-type": "text/event-stream"})
    g, a = armar(datos, claves={"gemini": "k", "claude": "c"})
    a.modelos.http_claude = httpx2.Client(transport=httpx2.MockTransport(r))
    datos.fijar("proveedor", "claude/claude-opus-5-6")
    return g, a, pedidos


def test_claude_con_herramientas_conserva_sus_bloques(datos, tmp_path):
    (tmp_path / "a.txt").write_text("uno")
    g, a, ped = con_claude(datos, flujo_claude([
        ({"type": "thinking", "thinking": "", "signature": ""}, {"type": "signature_delta", "signature": "FIRMA"}),
        ({"type": "tool_use", "id": "toolu_1", "name": "leer", "input": {}},
         {"type": "input_json_delta", "partial_json": '{"ruta":'}, {"type": "input_json_delta", "partial_json": '"a.txt"}'})],
        "tool_use"), flujo_claude([({"type": "text", "text": ""}, {"type": "text_delta", "text": "Dice uno"})]))
    cid, ev = correr(a, datos, proyecto=tmp_path)
    assert datos.mensajes(cid)[-1]["content"] == "Dice uno" and ev[-1]["modelo"] == "Claude Opus 5.6"
    ms = ped[1][1]["messages"]
    assert ms[1]["content"][0]["signature"] == "FIRMA" and ms[1]["content"][1]["input"] == {"ruta": "a.txt"}
    assert ms[2]["content"][0] == {"type": "tool_result", "tool_use_id": "toolu_1", "content": "1\tuno", "is_error": False}
    assert ped[0][1]["fallbacks"] == "default" and "server-side-fallback" in ped[0][0].headers["anthropic-beta"]
    assert g.pedidos == []
    # la misma conversación puede seguir con un gratuito, sin los bloques de Claude
    datos.fijar("proveedor", "auto")
    g.pasos.append(sse({"content": "sigo"}))
    a.correr(cid, "¿y ahora?", Turno(), ev.append)
    assert "FIRMA" not in json.dumps(g.pedidos) and datos.mensajes(cid)[-1]["content"] == "sigo"
    assert "reasoning_effort" not in g.pedidos[-1][1]


@pytest.mark.parametrize("paso,dice", [((401, "x"), "no aceptó la clave"), ((400, "Your credit balance is too low"), "saldo"),
                                       (flujo_claude([], "refusal"), "no quiso")])
def test_claude_falla_sin_pasar_a_otro(datos, paso, dice):
    g, a, _ = con_claude(datos, paso)
    _, ev = correr(a, datos)
    assert dice in ev[-1]["v"] and g.pedidos == []


def test_traducir_de_otro_proveedor_a_claude():
    from flux.claude import traducir
    ll = [{"id": "función:1", "function": {"name": "leer", "arguments": '{"ruta":"a"}'}},
          {"id": "b", "function": {"name": "leer", "arguments": "{roto"}}]
    r = traducir([{"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": ll},
                  {"role": "tool", "tool_call_id": "función:1", "content": "1"}, {"role": "tool", "tool_call_id": "b", "content": "2", "_ok": False}])
    usos, res = r[1]["content"], r[2]["content"]
    assert [u["id"] for u in usos] == [x["tool_use_id"] for x in res] and usos[1]["input"] == {} and res[1]["is_error"]


def test_automatico_nunca_usa_claude_ni_ollama(datos):
    m = Modelos(datos, {"claude": "c", **TODAS}.get)
    assert {p for p, _ in m._orden(False)} == {p for p, _ in m._orden(True)} == {"gemini", "mistral", "groq", "openrouter"}
    _, a = armar(datos, claves={"claude": "c"})
    assert "Falta una clave gratuita" in correr(a, datos)[1][-1]["v"]


def test_ollama_se_detecta_y_se_usa(datos):
    g, a = armar(datos, '{"models":[{"name":"qwen3:4b"}]}', sse({"content": "local"}), (500, "x"), claves={"gemini": "k"})
    assert a.modelos.opciones()[-1] == {"valor": "ollama/qwen3:4b", "nombre": "qwen3:4b", "tipo": "Ollama"}
    datos.fijar("proveedor", "ollama/qwen3:4b")
    cid, _ = correr(a, datos)
    assert datos.mensajes(cid)[-1]["_modelo"] == "Ollama · qwen3:4b" and g.pedidos[-1][0] == "127.0.0.1"
    assert g.pedidos[-1][1]["reasoning_effort"] == "none"
    assert "elige Automático" in correr(a, datos)[1][-1]["v"] and len(g.pedidos) == 3


def test_solo_claude_queda_elegido(app):
    app.modelos.probar = lambda *_: ""
    pedir(app, "POST", "/api/clave", {"proveedor": "claude", "clave": "c"})
    assert app.datos.ajuste("proveedor", "auto") == "auto"  # ya hay una gratuita
    pedir(app, "POST", "/api/clave", {"proveedor": "gemini", "clave": ""})
    r, _ = pedir(app, "POST", "/api/clave", {"proveedor": "claude", "clave": "c"})
    assert r.status == 200 and app.datos.ajuste("proveedor") == "claude/claude-opus-5-6"
