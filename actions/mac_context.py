"""Contexto de pantalla en macOS para Nova.

Responde "¿dónde estoy?", "¿qué pestaña tengo abierta?", "¿qué app estoy
usando?" SIN capturar imagen ni gastar tokens de visión.

Por qué no usar siempre la captura de pantalla:
screen_process manda un PNG a Gemini y le pide que lo describa. Funciona, pero
es lento, cuesta tokens y adivina. La app activa y el título de la pestaña de
Chrome son datos EXACTOS que macOS ya expone por AppleScript. Preguntarle al
sistema es instantáneo y no se equivoca.

Regla práctica: para "¿qué app/pestaña/ventana?" usar esta herramienta. Para
"¿qué dice este gráfico?" o "¿qué ves?", usar screen_process.

Requiere permiso de Automatización (macOS lo pide la primera vez, por app).
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

TIMEOUT = 8


def _osa(script: str) -> tuple[bool, str]:
    """Ejecuta AppleScript. Devuelve (ok, salida_o_error)."""
    try:
        r = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=TIMEOUT)
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        if r.returncode != 0:
            return False, err or "error de AppleScript"
        return True, out
    except subprocess.TimeoutExpired:
        return False, "AppleScript no respondió a tiempo"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _app_frontmost() -> str:
    ok, out = _osa(
        'tell application "System Events" to get name of first '
        'application process whose frontmost is true')
    return out if ok else "desconocida"


def _ventana_frontmost() -> str:
    ok, out = _osa(
        'tell application "System Events" to tell (first application process '
        'whose frontmost is true) to get name of front window')
    # Muchas apps no exponen ventana (o no hay ninguna abierta) — no es un error.
    return out if ok and out else ""


def _navegador(app: str) -> dict[str, Any]:
    """Pestaña activa y lista de pestañas de un navegador tipo Chrome/Safari."""
    corriendo, _ = _osa(f'application "{app}" is running')
    if _.lower() != "true":
        return {}

    if app == "Safari":
        s_act = f'tell application "Safari" to get {{name, URL}} of current tab of front window'
        s_all = f'tell application "Safari" to get name of every tab of front window'
    else:
        s_act = f'tell application "{app}" to get {{title, URL}} of active tab of front window'
        s_all = f'tell application "{app}" to get title of every tab of front window'

    info: dict[str, Any] = {}
    ok, out = _osa(s_act)
    if ok and out:
        partes = [p.strip() for p in out.split(", ")]
        # La URL es la última parte; el título puede llevar comas.
        if len(partes) >= 2:
            info["pestana_activa"] = ", ".join(partes[:-1])
            info["url"] = partes[-1]
        else:
            info["pestana_activa"] = out

    ok, out = _osa(s_all)
    if ok and out:
        tabs = [t.strip() for t in out.split(", ") if t.strip()]
        info["total_pestanas"] = len(tabs)
        info["pestanas"] = tabs[:15]
    return info


def _apps_abiertas() -> list[str]:
    ok, out = _osa(
        'tell application "System Events" to get name of every application '
        'process whose background only is false')
    if not ok or not out:
        return []
    return sorted({a.strip() for a in out.split(", ") if a.strip()})


def mac_context(detalle: str = "resumen") -> str:
    """Describe qué está pasando en la pantalla del señor ahora mismo.

    detalle:
      "resumen"     — app activa, ventana y pestaña del navegador (por defecto)
      "navegador"   — todas las pestañas abiertas
      "apps"        — lista de aplicaciones abiertas
      "completo"    — todo lo anterior
    """
    if sys.platform != "darwin":
        return json.dumps({"error": "mac_context solo funciona en macOS."},
                          ensure_ascii=False)

    detalle = (detalle or "resumen").strip().lower()
    ctx: dict[str, Any] = {"app_activa": _app_frontmost()}

    ventana = _ventana_frontmost()
    if ventana:
        ctx["ventana"] = ventana

    if detalle in ("resumen", "navegador", "completo"):
        for nav in ("Google Chrome", "Safari", "Brave Browser", "Microsoft Edge", "Arc"):
            info = _navegador(nav)
            if info:
                if detalle == "resumen":
                    info.pop("pestanas", None)
                ctx.setdefault("navegadores", {})[nav] = info

    if detalle in ("apps", "completo"):
        ctx["apps_abiertas"] = _apps_abiertas()

    if len(ctx) == 1 and ctx.get("app_activa") == "desconocida":
        ctx["aviso"] = ("No pude leer el contexto. Probablemente falta el permiso "
                        "de Automatización: Ajustes → Privacidad y seguridad → "
                        "Automatización, habilita Nova para System Events.")

    return json.dumps(ctx, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    print(mac_context(sys.argv[1] if len(sys.argv) > 1 else "completo"))
