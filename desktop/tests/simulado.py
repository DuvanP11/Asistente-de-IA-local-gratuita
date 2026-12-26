"""Proveedores de mentira para probar sin gastar cuota ni salir a internet."""
import json

import httpx


def sse(*deltas, fin="stop"):
    trozos = [{"choices": [{"delta": d}]} for d in deltas]
    if fin:
        trozos.append({"choices": [{"delta": {}, "finish_reason": fin}]})
    return "".join(f"data: {json.dumps(t)}\n\n" for t in trozos) + ("data: [DONE]\n\n" if fin else "")


def llamada(nombre, args, i=0, cid="c1", **extra):
    return {"tool_calls": [{"index": i, "id": cid, "function": {
        "name": nombre, "arguments": args if isinstance(args, str) else json.dumps(args)}, **extra}]}


class Guion:
    """Responde en orden; guarda cada petición. Un elemento es texto SSE o (código, texto, cabeceras)."""

    def __init__(self, *pasos):
        self.pasos, self.pedidos = list(pasos), []
        self.cliente = httpx.Client(transport=httpx.MockTransport(self._r))

    def _r(self, req):
        self.pedidos.append((req.url.host, json.loads(req.content)) if req.content else (req.url.host, None))
        p = self.pasos.pop(0)
        if isinstance(p, tuple):
            return httpx.Response(p[0], text=p[1], headers=p[2] if len(p) > 2 else {})
        return httpx.Response(200, text=p)
