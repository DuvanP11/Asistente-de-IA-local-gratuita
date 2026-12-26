"""Claude, con el SDK oficial de Anthropic. Es de pago: solo se usa si la persona lo elige.

Flux guarda la conversación en un formato común. Aquí se traduce al de Claude y se conservan sus
bloques originales (`_claude`) para que no pierda el hilo entre herramientas.
"""
import hashlib
import json
import re

MODELOS = {"claude-opus-5-6": "Claude Opus 5.6", "claude-sonnet-5-6": "Claude Sonnet 5.6",
           "claude-haiku-5-5": "Claude Haiku 5.5"}
BETAS = ["thinking-binding-controls-2026-08-01"]
RESPALDO = "server-side-fallback-2026-07-01"


def cliente(clave, http=None):
    import anthropic  # se carga solo si se usa Claude, para no gastar memoria
    return anthropic.Anthropic(api_key=clave, max_retries=1, timeout=120, http_client=http)


def _id(cid):
    return cid if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", cid) else "h" + hashlib.sha256(cid.encode()).hexdigest()[:24]


def traducir(mensajes):
    salida = []
    for m in mensajes:
        if m["role"] == "tool":
            bloque = {"type": "tool_result", "tool_use_id": _id(m["tool_call_id"]), "content": m["content"],
                      "is_error": not m.get("_ok", True)}
            if salida and salida[-1]["role"] == "user" and isinstance(salida[-1]["content"], list):
                salida[-1]["content"].append(bloque)
            else:
                salida.append({"role": "user", "content": [bloque]})
        elif m["role"] == "user":
            salida.append({"role": "user", "content": m["content"]})
        elif m.get("_claude"):
            salida.append({"role": "assistant", "content": m["_claude"]})
        else:
            bloques = [{"type": "text", "text": m["content"]}] if m["content"].strip() else []
            for c in m.get("tool_calls") or []:
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                bloques.append({"type": "tool_use", "id": _id(c["id"]), "name": c["function"]["name"],
                                "input": args if isinstance(args, dict) else {}})
            if bloques:
                salida.append({"role": "assistant", "content": bloques})
    return salida


def pedir(api, modelo, mensajes, herramientas, emitir, cancelado):
    from .proveedores import Cancelado, Fallo
    import anthropic
    extra = {}
    betas = list(BETAS)
    if "haiku" not in modelo:  # si un filtro rechaza la petición, Anthropic la repite con otro Claude
        betas.append(RESPALDO)
        extra["fallbacks"] = "default"
    tools = [{"name": f["name"], "description": f["description"], "input_schema": f["parameters"],
              "eager_input_streaming": True} for f in (h["function"] for h in herramientas)]
    try:
        with api.beta.messages.stream(
                model=modelo, max_tokens=32000, system=mensajes[0]["content"], messages=traducir(mensajes[1:]),
                tools=tools, betas=betas, cache_control={"type": "ephemeral"}, output_config={"effort": "medium"},
                # el historial puede recortarse: que se descarte el razonamiento viejo en vez de fallar
                thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
                **extra) as flujo:
            for e in flujo:
                if cancelado():
                    raise Cancelado
                if e.type == "text":
                    emitir({"t": "texto", "v": e.text})
            r = flujo.get_final_message()
    except anthropic.AuthenticationError:
        raise Fallo("no aceptó la clave", 0, True) from None
    except anthropic.PermissionDeniedError:
        raise Fallo("dice que la clave no tiene permiso", 0, True) from None
    except anthropic.RateLimitError:
        raise Fallo("llegó a su límite por ahora") from None
    except anthropic.APITimeoutError:
        raise Fallo("tardó demasiado en responder") from None
    except anthropic.APIConnectionError:
        raise Fallo("no se pudo conectar") from None
    except anthropic.APIStatusError as e:
        if "credit balance" in str(e).lower():
            raise Fallo("dice que tu cuenta no tiene saldo") from None
        raise Fallo("está saturado o no responde" if e.status_code >= 500
                    else f"rechazó la petición (error {e.status_code})") from None
    except ValueError:
        raise Fallo("envió una acción que no se entiende") from None
    if r.stop_reason not in ("end_turn", "tool_use", "max_tokens", "stop_sequence"):
        raise Fallo("no quiso responder esta petición" if r.stop_reason == "refusal" else "no terminó la respuesta")
    usos = [b for b in r.content if b.type == "tool_use"]
    if usos and r.stop_reason != "tool_use":
        raise Fallo("no alcanzó a terminar la acción")
    texto = "".join(b.text for b in r.content if b.type == "text")
    if not usos and not texto.strip():
        raise Fallo("devolvió una respuesta vacía")
    m = {"role": "assistant", "content": texto, "_modelo": MODELOS.get(r.model, r.model)}
    if not any(b.type == "fallback" for b in r.content):
        m["_claude"] = [b.model_dump(mode="json", exclude_unset=True) for b in r.content]
    if r.stop_reason == "max_tokens":
        m["_cortado"] = True
    if usos:
        m["tool_calls"] = [{"id": b.id, "type": "function", "function": {
            "name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)}} for b in usos]
    return m
