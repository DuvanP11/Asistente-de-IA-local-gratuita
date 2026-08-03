"""Control del Mac para Nova.

Cubre lo que los módulos heredados hacían solo en Windows (win32/pywinauto):
apps, ventanas, portapapeles, teclas, archivos, ajustes del sistema y shell.

SOBRE LOS COMANDOS DE SHELL
---------------------------
`shell` puede ejecutar cualquier cosa, así que hay una lista de patrones
destructivos que se rechazan siempre: borrados masivos, formateo de discos,
fork bombs, sobrescritura de dispositivos y `sudo`. No es un sandbox y no
pretende serlo — es una malla contra el desastre accidental, sobre todo cuando
quien redacta el comando es un modelo que puede malinterpretar una orden
ambigua. Para todo lo demás, la autorización la das tú al pedirlo.

Nada aquí pide contraseña ni escala privilegios: si algo requiere sudo, se
rechaza y se te dice, para que lo corras tú a conciencia.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

TIMEOUT = 25

# Patrones que nunca se ejecutan. Cubren destrucción irreversible, no
# "cosas avanzadas": mover archivos, instalar paquetes o editar código pasan.
BLOQUEADOS = [
    (r"\brm\s+(-[a-zA-Z]*\s+)*/(\s|$)",        "borrado de la raíz del disco"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+~/?(\s|$)", "borrado de tu carpeta de usuario"),
    (r"\bmkfs\b|\bdiskutil\s+erase|\bnewfs",    "formateo de disco"),
    (r"\bdd\b.*\bof=/dev/",                    "escritura directa sobre un dispositivo"),
    (r">\s*/dev/(disk|rdisk)",                 "sobrescritura de un disco"),
    (r":\(\)\s*\{.*\|.*&\s*\}\s*;",            "fork bomb"),
    (r"\bsudo\b",                              "elevación a root"),
    (r"\bchown\s+-R\s+.*\s+/(\s|$)",           "cambio de dueño de todo el sistema"),
    (r"\bkillall\s+-9\s+(kernel|launchd|WindowServer)", "apagado forzado del sistema"),
]


def _revisar(cmd: str) -> str | None:
    low = " ".join(cmd.split()).lower()
    for patron, motivo in BLOQUEADOS:
        if re.search(patron, low):
            return motivo
    return None


def _osa(script: str) -> tuple[bool, str]:
    try:
        r = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=TIMEOUT)
        if r.returncode != 0:
            return False, (r.stderr or "").strip() or "error de AppleScript"
        return True, (r.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return False, "AppleScript no respondió a tiempo"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _ok(msg: str, **extra: Any) -> str:
    return json.dumps({"ok": True, "mensaje": msg, **extra}, ensure_ascii=False)


def _err(msg: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": msg, **extra}, ensure_ascii=False)


# ── Acciones ───────────────────────────────────────────────────────────────
def _abrir_app(objetivo: str) -> str:
    r = subprocess.run(["open", "-a", objetivo], capture_output=True, text=True)
    if r.returncode != 0:
        # Puede ser una URL o una ruta en vez del nombre de una app.
        r2 = subprocess.run(["open", objetivo], capture_output=True, text=True)
        if r2.returncode != 0:
            return _err(f"No pude abrir '{objetivo}'. ¿Está instalada?")
        return _ok(f"Abrí {objetivo}.")
    return _ok(f"Abrí {objetivo}.")


def _cerrar_app(objetivo: str) -> str:
    ok, out = _osa(f'tell application "{objetivo}" to quit')
    return _ok(f"Cerré {objetivo}.") if ok else _err(f"No pude cerrar {objetivo}: {out}")


def _ventana(accion: str, objetivo: str) -> str:
    mapa = {
        "minimizar": 'set miniaturized of front window to true',
        "restaurar": 'set miniaturized of front window to false',
        "enfocar":   None,
    }
    if accion == "enfocar":
        ok, out = _osa(f'tell application "{objetivo}" to activate')
        return _ok(f"Traje {objetivo} al frente.") if ok else _err(out)
    inner = mapa.get(accion)
    if inner is None:
        return _err(f"Acción de ventana no soportada: {accion}")
    ok, out = _osa(f'tell application "{objetivo}" to {inner}')
    return _ok(f"{accion.capitalize()} listo en {objetivo}.") if ok else _err(out)


def _portapapeles(accion: str, texto: str) -> str:
    if accion == "leer":
        r = subprocess.run(["pbpaste"], capture_output=True, text=True)
        return _ok("Leí el portapapeles.", contenido=(r.stdout or "")[:4000])
    p = subprocess.run(["pbcopy"], input=texto or "", text=True)
    if p.returncode != 0:
        return _err("No pude escribir en el portapapeles.")
    return _ok("Copié el texto al portapapeles.")


def _teclas(combo: str) -> str:
    """Envía un atajo. Formato: 'cmd+shift+4', 'cmd+t', 'return'."""
    partes = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not partes:
        return _err("No entendí la combinación de teclas.")
    mods = {"cmd": "command down", "command": "command down",
            "ctrl": "control down", "control": "control down",
            "alt": "option down", "option": "option down",
            "shift": "shift down"}
    especiales = {"return": 36, "enter": 36, "tab": 48, "space": 49,
                  "delete": 51, "escape": 53, "esc": 53,
                  "left": 123, "right": 124, "down": 125, "up": 126}
    usados = [mods[p] for p in partes if p in mods]
    tecla   = [p for p in partes if p not in mods]
    if not tecla:
        return _err("Falta la tecla principal (ej. 'cmd+t').")
    t = tecla[-1]
    con = f" using {{{', '.join(usados)}}}" if usados else ""
    if t in especiales:
        script = f'tell application "System Events" to key code {especiales[t]}{con}'
    else:
        script = f'tell application "System Events" to keystroke "{t}"{con}'
    ok, out = _osa(script)
    return _ok(f"Envié {combo}.") if ok else _err(out)


def _escribir(texto: str) -> str:
    seguro = (texto or "").replace("\\", "\\\\").replace('"', '\\"')
    ok, out = _osa(f'tell application "System Events" to keystroke "{seguro}"')
    return _ok("Escribí el texto.") if ok else _err(out)


def _sistema(accion: str, valor: str) -> str:
    acciones = {
        "volumen":  lambda v: f"set volume output volume {int(v)}",
        "silencio": lambda v: "set volume with output muted",
        "sonido":   lambda v: "set volume without output muted",
        "dormir":   lambda v: 'tell application "System Events" to sleep',
        "bloquear": lambda v: 'tell application "System Events" to keystroke "q" using {command down, control down}',
    }
    f = acciones.get(accion)
    if not f:
        return _err(f"Acción de sistema no soportada: {accion}")
    try:
        ok, out = _osa(f(valor or "50"))
    except ValueError:
        return _err("El volumen debe ser un número de 0 a 100.")
    return _ok(f"Hecho: {accion}.") if ok else _err(out)


def _archivos(accion: str, objetivo: str, destino: str) -> str:
    p = Path(objetivo).expanduser()
    try:
        if accion == "listar":
            if not p.is_dir():
                return _err(f"No es una carpeta: {p}")
            items = sorted(x.name + ("/" if x.is_dir() else "") for x in p.iterdir())
            return _ok(f"{len(items)} elementos en {p}", items=items[:200])
        if accion == "leer":
            if not p.is_file():
                return _err(f"No existe el archivo: {p}")
            return _ok(f"Leí {p}", contenido=p.read_text(encoding="utf-8", errors="replace")[:8000])
        if accion == "revelar":
            subprocess.run(["open", "-R", str(p)], capture_output=True)
            return _ok(f"Mostré {p} en el Finder.")
        if accion == "mover":
            d = Path(destino).expanduser()
            p.rename(d)
            return _ok(f"Moví {p} a {d}.")
        if accion == "papelera":
            ok, out = _osa(f'tell application "Finder" to delete POSIX file "{p}"')
            return _ok(f"Mandé {p} a la papelera.") if ok else _err(out)
        return _err(f"Acción de archivos no soportada: {accion}")
    except Exception as exc:
        return _err(f"{type(exc).__name__}: {exc}")


def _shell(cmd: str) -> str:
    motivo = _revisar(cmd)
    if motivo:
        return _err(f"No ejecuto ese comando: implica {motivo}. "
                    f"Si de verdad lo necesitas, córrelo tú en la Terminal.")
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=TIMEOUT, cwd=str(Path.home()))
        salida = ((r.stdout or "") + (("\n" + r.stderr) if r.stderr else ""))[:6000]
        return json.dumps({"ok": r.returncode == 0, "codigo": r.returncode,
                           "salida": salida.strip()}, ensure_ascii=False)
    except subprocess.TimeoutExpired:
        return _err(f"El comando pasó de {TIMEOUT}s y lo corté.")
    except Exception as exc:
        return _err(f"{type(exc).__name__}: {exc}")


def _navegador(accion: str, objetivo: str) -> str:
    if accion == "abrir_url":
        subprocess.run(["open", objetivo], capture_output=True)
        return _ok(f"Abrí {objetivo}.")
    if accion == "nueva_pestana":
        ok, out = _osa('tell application "Google Chrome" to make new tab at end of tabs of front window')
        return _ok("Nueva pestaña lista.") if ok else _err(out)
    if accion == "cerrar_pestana":
        ok, out = _osa('tell application "Google Chrome" to close active tab of front window')
        return _ok("Cerré la pestaña.") if ok else _err(out)
    return _err(f"Acción de navegador no soportada: {accion}")


def mac_control(accion: str, objetivo: str = "", valor: str = "",
                destino: str = "") -> str:
    """Controla el Mac. Ver TOOL_DECLARATIONS en main.py para el catálogo."""
    if sys.platform != "darwin":
        return _err("mac_control solo funciona en macOS.")

    a = (accion or "").strip().lower()
    o = (objetivo or "").strip()
    v = (valor or "").strip()

    try:
        if a == "abrir_app":        return _abrir_app(o)
        if a == "cerrar_app":       return _cerrar_app(o)
        if a in ("minimizar", "restaurar", "enfocar"): return _ventana(a, o)
        if a == "copiar":           return _portapapeles("escribir", v or o)
        if a == "pegar_leer":       return _portapapeles("leer", "")
        if a == "teclas":           return _teclas(o or v)
        if a == "escribir":         return _escribir(v or o)
        if a in ("volumen", "silencio", "sonido", "dormir", "bloquear"):
            return _sistema(a, v or o)
        if a in ("listar", "leer", "revelar", "mover", "papelera"):
            return _archivos(a, o, destino)
        if a == "shell":            return _shell(o or v)
        if a in ("abrir_url", "nueva_pestana", "cerrar_pestana"):
            return _navegador(a, o)
        return _err(f"Acción desconocida: '{accion}'.")
    except Exception as exc:
        return _err(f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    print(mac_control(*sys.argv[1:]) if len(sys.argv) > 1
          else mac_control("pegar_leer"))
