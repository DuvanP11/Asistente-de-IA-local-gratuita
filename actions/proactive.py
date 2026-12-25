"""Iniciativa de Flux — que hable sola, sin volverse molesta.

EL PROBLEMA REAL DE ESTA FUNCIÓN
--------------------------------
Una IA que habla sola pasa de compañera a estorbo en dos días. El riesgo no
es que hable poco: es que hable en el momento equivocado. Interrumpir una
reunión, una sesión de foco o una madrugada depurando destruye la confianza
mucho más rápido de lo que un dato curioso la construye.

Por eso el diseño es "callar por defecto": hay OCHO condiciones y todas deben
cumplirse para que Flux abra la boca. Cualquiera que falle, se salta el turno
en silencio y vuelve a intentar más tarde.

LAS OCHO PUERTAS
1. Flux no está hablando ahora mismo.
2. No hay sesión remota (el celular) en curso.
3. El micrófono no está silenciado.
4. Pasaron al menos SILENCIO_TRAS_CHARLA minutos desde la última interacción
   real — si acaban de hablar, no hay nada que iniciar.
5. Pasó el intervalo mínimo desde la última intervención espontánea.
6. Estamos dentro del horario permitido (nada de madrugadas).
7. No hay una videollamada activa.
8. El backoff no está castigando: si Duvan ignoró varias seguidas, Flux
   espacia sola sus intervenciones en vez de insistir.

EL CONTENIDO NO ESTÁ ESCRITO AQUÍ
No hay frases enlatadas. Flux recibe el contexto (hora, app activa, cuánto
lleva trabajando) y decide qué decir con su propia personalidad. Frases fijas
se vuelven repetitivas y suenan a robot en la tercera vuelta.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE_DIR    = Path(__file__).resolve().parent.parent
ESTADO_PATH = BASE_DIR / "config" / "proactive_state.json"

# ── Calibración (ajustable por variables de entorno) ───────────────────────
# Intervalo entre intervenciones. Se elige un valor aleatorio en el rango para
# que no se sienta un reloj: una cadencia exacta se nota y molesta.
MIN_MINUTOS = int(os.environ.get("NOVA_PROACTIVE_MIN", "35"))
MAX_MINUTOS = int(os.environ.get("NOVA_PROACTIVE_MAX", "75"))

# Minutos de silencio necesarios tras la última charla.
SILENCIO_TRAS_CHARLA = int(os.environ.get("NOVA_PROACTIVE_QUIET", "12"))

# Horario permitido (hora local, 24h).
HORA_INICIO = int(os.environ.get("NOVA_PROACTIVE_START", "8"))
HORA_FIN    = int(os.environ.get("NOVA_PROACTIVE_END", "22"))

# Interruptor general.
ACTIVO = os.environ.get("NOVA_PROACTIVE", "1") not in ("0", "false", "no")

# Apps que implican "no interrumpir bajo ninguna circunstancia".
APPS_LLAMADA = {
    "zoom.us", "zoom", "Microsoft Teams", "Webex", "Slack",
    "Google Meet", "FaceTime", "Discord", "Skype", "RingCentral",
    "loom", "Loom", "OBS Studio", "QuickTime Player",
}


def _cargar() -> dict:
    try:
        return json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _guardar(d: dict) -> None:
    try:
        ESTADO_PATH.parent.mkdir(parents=True, exist_ok=True)
        ESTADO_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    except Exception:
        pass


def _osa(script: str) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=6)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _app_activa() -> str:
    return _osa('tell application "System Events" to get name of first '
                'application process whose frontmost is true')


def _en_videollamada() -> bool:
    """¿Hay una app de llamada al frente o usando la cámara?"""
    activa = _app_activa()
    if any(a.lower() in activa.lower() for a in APPS_LLAMADA if a):
        return True
    # La cámara encendida es la señal más confiable de "está en algo".
    try:
        r = subprocess.run(["log", "show", "--last", "40s", "--predicate",
                            'subsystem == "com.apple.cmio"'],
                           capture_output=True, text=True, timeout=6)
        salida = (r.stdout or "").lower()
        if "startstream" in salida and "stopstream" not in salida.split("startstream")[-1]:
            return True
    except Exception:
        pass
    return False


def _no_molestar() -> bool:
    """Focus / No molestar activo. Si no se puede determinar, devuelve False.

    macOS cambia dónde guarda esto casi cada versión, así que se intentan
    varias rutas y ante la duda se permite hablar — las otras siete puertas
    siguen protegiendo.
    """
    rutas = [
        Path.home() / "Library/DoNotDisturb/DB/Assertions.json",
        Path.home() / "Library/DoNotDisturb/DB/ModeConfigurations.json",
    ]
    for r in rutas:
        try:
            if r.exists():
                data = json.loads(r.read_text(encoding="utf-8"))
                txt = json.dumps(data)
                if '"assertionDetails"' in txt or '"mode"' in txt:
                    if "storeAssertionRecords" in txt and len(txt) > 120:
                        return True
        except Exception:
            continue
    return False


def _siguiente_intervalo() -> int:
    return random.randint(MIN_MINUTOS, MAX_MINUTOS) * 60


def puede_hablar(esta_hablando: bool, sesion_remota: bool, silenciado: bool,
                 ultimo_turno_ts: float) -> tuple[bool, str]:
    """Evalúa las ocho puertas. Devuelve (puede, motivo_si_no)."""
    if not ACTIVO:
        return False, "desactivado por NOVA_PROACTIVE=0"
    if esta_hablando:
        return False, "Flux está hablando"
    if sesion_remota:
        return False, "sesión remota en curso"
    if silenciado:
        return False, "micrófono silenciado"

    ahora = time.time()
    if ultimo_turno_ts and (ahora - ultimo_turno_ts) < SILENCIO_TRAS_CHARLA * 60:
        return False, "acaban de conversar"

    st = _cargar()
    proximo = st.get("proximo_ts", 0)
    if ahora < proximo:
        faltan = int((proximo - ahora) / 60)
        return False, f"faltan {faltan} min para la próxima"

    h = datetime.now().hour
    if not (HORA_INICIO <= h < HORA_FIN):
        return False, f"fuera de horario ({HORA_INICIO}:00-{HORA_FIN}:00)"

    if _en_videollamada():
        return False, "hay una videollamada"
    if _no_molestar():
        return False, "modo No molestar activo"

    return True, ""


def registrar_intervencion(hubo_respuesta: bool | None = None) -> None:
    """Agenda la próxima y aplica backoff si Duvan viene ignorándola.

    Tres ignoradas seguidas duplican el intervalo; una respuesta lo resetea.
    Es la diferencia entre una compañera que lee el ambiente y una alarma.
    """
    st = _cargar()
    ignoradas = int(st.get("ignoradas", 0))
    if hubo_respuesta is True:
        ignoradas = 0
    elif hubo_respuesta is False:
        ignoradas += 1

    intervalo = _siguiente_intervalo()
    if ignoradas >= 3:
        intervalo *= 2
    if ignoradas >= 6:
        intervalo *= 2   # claramente no es buen momento; casi se calla

    st.update({
        "ultima_ts":   time.time(),
        "proximo_ts":  time.time() + intervalo,
        "ignoradas":   ignoradas,
        "proximo_en_min": int(intervalo / 60),
    })
    _guardar(st)


def construir_contexto() -> str:
    """Arma el mensaje interno que dispara la intervención.

    Es una instrucción para Flux, no un texto que ella repita. Se le dice qué
    está pasando y se le deja elegir el ángulo con su propia voz.
    """
    ahora = datetime.now()
    h = ahora.hour
    momento = ("la mañana" if h < 12 else
               "la tarde" if h < 19 else "la noche")

    app = _app_activa() or "algo"
    st  = _cargar()
    ultima = st.get("ultima_ts", 0)
    desde = (f"Hace {int((time.time()-ultima)/60)} minutos fue tu última "
             f"intervención espontánea." if ultima else
             "Es tu primera intervención espontánea de la sesión.")

    return (
        "[INICIATIVA — mensaje interno del sistema, NO lo leas en voz alta]\n"
        f"Nadie te habló. Eres tú la que decide abrir conversación ahora.\n"
        f"Contexto: es {momento} ({ahora.strftime('%H:%M')} del "
        f"{ahora.strftime('%A %d')}). Duvan está en {app}. {desde}\n\n"
        "Di UNA sola cosa, corta y natural — dos frases como mucho. Elige lo "
        "que de verdad encaje ahora, no lo primero de la lista:\n"
        "- preguntarle cómo va lo que está haciendo\n"
        "- retomar algo pendiente de antes (usa tu memoria)\n"
        "- un dato curioso que venga a cuento\n"
        "- sugerirle un descanso si lleva mucho rato\n"
        "- una idea u observación sobre en lo que anda\n"
        "- algo casual, sin agenda\n\n"
        "Reglas: no saludes como si acabaras de llegar, ya llevan rato juntos. "
        "No preguntes '¿en qué te ayudo?' — eso es de asistente, no de "
        "compañera. Si no se te ocurre nada que aporte, mejor di algo breve y "
        "humano que rellenar. Si notas que está concentrado, una frase basta."
    )


def estado() -> str:
    st = _cargar()
    ahora = time.time()
    prox = st.get("proximo_ts", 0)
    return json.dumps({
        "activo": ACTIVO,
        "rango_minutos": [MIN_MINUTOS, MAX_MINUTOS],
        "horario": f"{HORA_INICIO}:00-{HORA_FIN}:00",
        "silencio_tras_charla_min": SILENCIO_TRAS_CHARLA,
        "intervenciones_ignoradas": st.get("ignoradas", 0),
        "proxima_en_min": max(0, int((prox - ahora) / 60)) if prox else 0,
        "en_videollamada": _en_videollamada(),
        "no_molestar": _no_molestar(),
    }, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--contexto":
        print(construir_contexto())
    elif len(sys.argv) > 1 and sys.argv[1] == "--reset":
        _guardar({}); print("Estado reiniciado.")
    else:
        print(estado())
