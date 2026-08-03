#!/usr/bin/env python3
"""Detector de aplausos — arranca Nova (MARK XXXIX) al aplaudir.

Alternativa al wake_listener.py original, que escucha la palabra "despierta"
con Vosk. Este no necesita modelo de voz ni descargas: analiza la amplitud
del micrófono en crudo, así que arranca al instante y gasta muy poca CPU.

Por qué DOS aplausos y no uno
-----------------------------
Un solo golpe fuerte lo produce cualquier cosa: una puerta, algo que se cae,
una tos cerca del micrófono. Exigir dos aplausos seguidos dentro de una
ventana corta elimina prácticamente todos los falsos positivos, porque ese
patrón rítmico casi no aparece por accidente.

Cómo detecta un aplauso
-----------------------
No basta con "sonido fuerte". Un aplauso es un TRANSITORIO: pasa de silencio
a pico en milisegundos. Por eso se exige que el bloque anterior estuviera
callado (ATTACK_RATIO). Así la música alta o una conversación fuerte —que son
continuas— no disparan nada.

Uso:
  python3 clap_listener.py --calibrate   mide tu sala y sugiere el umbral
  python3 clap_listener.py --test        muestra los aplausos SIN abrir Nova
  python3 clap_listener.py               escucha y abre Nova al aplaudir
  python3 clap_listener.py --install     lo deja activo al iniciar sesión
  python3 clap_listener.py --uninstall   lo desactiva
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import numpy as np
    import sounddevice as sd
except ImportError:
    sys.exit("Faltan dependencias. Corre:\n"
             "  .venv/bin/python -m pip install sounddevice numpy")

BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "config" / "clap_listener.log"

# Intérprete del venv — el del sistema no tiene las librerías de Nova.
VENV_PY  = BASE_DIR / ".venv" / "bin" / "python"
PYTHON   = str(VENV_PY if VENV_PY.exists() else sys.executable)
NOVA     = BASE_DIR / "main.py"

LAUNCHD_LABEL = "com.bytenova.claplistener"
LAUNCHD_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

# Bundle .app que envuelve este script. Necesario para que macOS conceda el
# permiso de micrófono — ver el comentario extenso en install().
APP_BUNDLE = BASE_DIR / "NovaClapListener.app"

# ── Parámetros de detección ────────────────────────────────────────────────
SAMPLE_RATE  = 16000
BLOCK        = 512          # 32 ms — suficientemente corto para ver el ataque

# Pico mínimo (int16, escala 0-32767) para considerar un golpe.
# Ajustable con --calibrate o la variable de entorno CLAP_THRESHOLD.
THRESHOLD    = int(os.environ.get("CLAP_THRESHOLD", "6000"))

# El bloque previo debe estar por debajo de este % del umbral. Es lo que
# distingue un aplauso (transitorio) de un ruido sostenido.
ATTACK_RATIO = 0.35

# Ventana entre el primer y el segundo aplauso.
# MAX_GAP empezó en 0.90 y se quedaba corto: en la prueba real muchos pares
# legítimos caían cerca de 1.0s y se perdían. El ritmo natural al aplaudir a
# propósito es más lento de lo que parece. 1.35 cubre desde un aplauso rápido
# hasta uno pausado sin abrir tanto la ventana como para emparejar ruidos.
MIN_GAP      = float(os.environ.get("CLAP_MIN_GAP", "0.12"))   # menos = eco/rebote
MAX_GAP      = float(os.environ.get("CLAP_MAX_GAP", "1.35"))

# Tras disparar, ignora todo por este tiempo (evita repeticiones).
COOLDOWN     = 8.0

# Tras detectar un golpe, ignora los ecos inmediatos.
DEBOUNCE     = 0.09


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ── ¿Nova ya está abierta? ─────────────────────────────────────────────────
def nova_corriendo() -> bool:
    """True si ya hay un proceso corriendo main.py.

    Usa pgrep para no depender de psutil. El -f busca en la línea de comando
    completa, que es donde aparece la ruta a main.py.
    """
    try:
        r = subprocess.run(["pgrep", "-f", str(NOVA)],
                           capture_output=True, text=True)
        pids = [p for p in (r.stdout or "").split() if p.strip()]
        # pgrep se encuentra a sí mismo si el patrón coincide con este script.
        return any(int(p) != os.getpid() for p in pids)
    except Exception:
        return False


def abrir_nova() -> None:
    if nova_corriendo():
        log("Nova ya está abierta — no hago nada.")
        return
    if not NOVA.exists():
        log(f"ERROR: no existe {NOVA}")
        return
    log("¡Aplauso doble detectado! Abriendo Nova...")
    try:
        subprocess.Popen(
            [PYTHON, str(NOVA)],
            cwd=str(BASE_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            start_new_session=True,   # sobrevive si matas el listener
        )
    except Exception as exc:
        log(f"ERROR al abrir Nova: {exc}")


# ── Calibración ────────────────────────────────────────────────────────────
def _picos_por_bloque(audio) -> "np.ndarray":
    """Picos por bloque de 32 ms — la misma unidad que ve el detector."""
    a = np.abs(audio.flatten().astype(np.int32))
    usable = len(a) // BLOCK * BLOCK
    return a[:usable].reshape(-1, BLOCK).max(axis=1)


def _grabar(segundos: float):
    audio = sd.rec(int(segundos * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype="int16")
    sd.wait()
    return audio


def calibrar(segundos: int = 6) -> int:
    # Margen antes de grabar: si empezamos de inmediato, el propio Enter con
    # que se lanzó el comando entra en la muestra y falsea el ruido de fondo.
    print("Preparando... no toques el teclado.")
    time.sleep(1.5)

    print(f"Midiendo el ruido de fondo {segundos}s — quédate en silencio...")
    bloques = _picos_por_bloque(_grabar(segundos))
    # Percentil 95 y no el máximo: un golpe suelto (una tecla, una silla) no
    # puede definir el nivel de "silencio" de toda la sala.
    fondo    = int(np.percentile(bloques, 95))
    fondo_p50 = int(np.percentile(bloques, 50))
    print(f"  Nivel típico (p50)   : {fondo_p50}")
    print(f"  Nivel de fondo (p95) : {fondo}")
    if int(bloques.max()) > fondo * 4:
        print(f"  (hubo un pico suelto de {int(bloques.max())} — ignorado)")

    print("\nAhora aplaude 3 veces, normal, desde donde sueles estar...")
    time.sleep(1.2)
    bloques_clap = _picos_por_bloque(_grabar(6))
    aplauso = int(bloques_clap.max())
    print(f"  Pico de tus aplausos : {aplauso}")
    if aplauso >= 32767:
        print("  (satura el micrófono — perfecto, se distingue de sobra)")

    if aplauso <= fondo * 3:
        print("\n⚠️  Tus aplausos no destacan sobre el ruido de fondo.")
        print("   Acércate al micrófono o busca un sitio más silencioso.")
        return THRESHOLD

    # A un tercio del camino entre fondo y aplauso: lejos del ruido, pero con
    # margen para aplausos algo más flojos o desde más lejos.
    sugerido = int(fondo + (aplauso - fondo) * 0.30)
    sugerido = max(1200, min(sugerido, 25000))
    print(f"\n✅ Umbral sugerido: {sugerido}")
    print(f"   (fondo {fondo} · aplauso {aplauso} — hay {aplauso // max(fondo,1)}x de separación)")
    print(f"\nPruébalo con:\n  CLAP_THRESHOLD={sugerido} .venv/bin/python clap_listener.py --test")
    return sugerido


# ── Bucle de escucha ───────────────────────────────────────────────────────
def escuchar(solo_test: bool = False) -> int:
    modo = "TEST (no abre Nova)" if solo_test else "activo"
    log(f"Escuchando aplausos — modo {modo} · umbral={THRESHOLD} · Ctrl+C para salir")

    ultimo_golpe = 0.0      # timestamp del golpe anterior
    primer_clap  = 0.0      # timestamp del primer aplauso del par
    hasta        = 0.0      # cooldown
    prev_peak    = 0

    def callback(indata, frames, time_info, status):
        nonlocal ultimo_golpe, primer_clap, hasta, prev_peak
        ahora = time.time()
        peak  = int(np.abs(indata).max())

        if ahora < hasta:
            prev_peak = peak
            return

        # Transitorio: pico alto AHORA y silencio ANTES.
        es_golpe = (peak >= THRESHOLD
                    and prev_peak < THRESHOLD * ATTACK_RATIO
                    and (ahora - ultimo_golpe) > DEBOUNCE)
        prev_peak = peak
        if not es_golpe:
            return

        ultimo_golpe = ahora
        gap = ahora - primer_clap

        if primer_clap and MIN_GAP <= gap <= MAX_GAP:
            # Segundo aplauso dentro de la ventana → disparo.
            primer_clap = 0.0
            hasta = ahora + COOLDOWN
            if solo_test:
                log(f"[TEST] Aplauso doble OK (pico={peak}, intervalo={gap:.2f}s)")
            else:
                abrir_nova()
        else:
            # Primero del par (o el anterior quedó muy lejos).
            primer_clap = ahora
            if solo_test:
                log(f"[TEST] Primer aplauso (pico={peak}) — esperando el segundo...")

    try:
        with sd.InputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK,
                            channels=1, dtype="int16", callback=callback):
            while True:
                time.sleep(0.2)
    except KeyboardInterrupt:
        log("Detenido.")
        return 0
    except Exception as exc:
        log(f"ERROR de audio: {type(exc).__name__}: {exc}")
        return 1


# ── launchd ────────────────────────────────────────────────────────────────
def install() -> int:
    if sys.platform != "darwin":
        print("--install solo está implementado para macOS.")
        return 1

    # Lanzamos el ejecutable DENTRO del bundle .app, no el script pelado.
    #
    # En macOS el permiso de micrófono (TCC) se concede por aplicación, y una
    # app se identifica por su bundle + firma. Un script suelto lanzado por
    # launchd no tiene identidad: macOS nunca muestra el diálogo de permiso,
    # el proceso ni siquiera aparece en Ajustes → Privacidad → Micrófono, y
    # el stream de audio se abre sin error pero solo entrega silencio.
    # Con el bundle firmado (aunque sea ad-hoc) el sistema sí lo reconoce.
    app_exe = APP_BUNDLE / "Contents" / "MacOS" / "NovaClapListener"
    if not app_exe.exists():
        print(f"Falta el bundle: {APP_BUNDLE}")
        print("Sin él macOS no concede acceso al micrófono a un proceso de launchd.")
        return 1

    # El ejecutable del bundle es una COPIA del intérprete de Python, no un
    # script que lo invoque. Si fuera un wrapper que hace exec a python, el
    # proceso final tendría la identidad de Python y TCC atribuiría el permiso
    # a ese binario, no a esta app. Como la copia no conoce el venv, le
    # pasamos site-packages por PYTHONPATH.
    import site as _site
    site_pkgs = _site.getsitepackages()[0]

    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LAUNCHD_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{app_exe}</string>
        <string>{BASE_DIR / 'clap_listener.py'}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{BASE_DIR}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>CLAP_THRESHOLD</key>
        <string>{THRESHOLD}</string>
        <key>CLAP_MIN_GAP</key>
        <string>{MIN_GAP}</string>
        <key>CLAP_MAX_GAP</key>
        <string>{MAX_GAP}</string>
        <key>PYTHONPATH</key>
        <string>{site_pkgs}</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{BASE_DIR / 'config' / 'clap_launchd.out.log'}</string>
    <key>StandardErrorPath</key>
    <string>{BASE_DIR / 'config' / 'clap_launchd.err.log'}</string>
</dict>
</plist>
"""
    LAUNCHD_PLIST.parent.mkdir(parents=True, exist_ok=True)
    LAUNCHD_PLIST.write_text(plist, encoding="utf-8")

    target = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{target}/{LAUNCHD_LABEL}"],
                   capture_output=True, text=True)
    r = subprocess.run(["launchctl", "bootstrap", target, str(LAUNCHD_PLIST)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        r = subprocess.run(["launchctl", "load", "-w", str(LAUNCHD_PLIST)],
                           capture_output=True, text=True)
    if r.returncode != 0:
        print("No se pudo cargar:", (r.stderr or r.stdout).strip())
        return 1
    print(f"Detector activo (umbral {THRESHOLD}). Arranca solo al iniciar sesión.")
    print("Si macOS no pide permiso de micrófono, revisa Ajustes → Privacidad → Micrófono.")
    return 0


def uninstall() -> int:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
                   capture_output=True, text=True)
    subprocess.run(["launchctl", "unload", "-w", str(LAUNCHD_PLIST)],
                   capture_output=True, text=True)
    try:
        LAUNCHD_PLIST.unlink(missing_ok=True)
    except Exception as exc:
        print("No se pudo borrar el plist:", exc)
        return 1
    print("Detector de aplausos desactivado.")
    return 0


def status() -> int:
    r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    activo = LAUNCHD_LABEL in (r.stdout or "")
    print("Detector  :", "activo (arranca al iniciar sesión)" if activo else "NO activo")
    print("Umbral    :", THRESHOLD)
    print("Intérprete:", PYTHON)
    print("Nova      :", "abierta" if nova_corriendo() else "cerrada")
    if not (BASE_DIR / "config" / "api_keys.json").exists():
        print("\n⚠️  Falta config/api_keys.json con la key de Gemini —")
        print("   al aplaudir, Nova va a arrancar y cerrarse sola.")
    return 0


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--calibrate":
        calibrar(); sys.exit(0)
    if arg == "--install":
        sys.exit(install())
    if arg == "--uninstall":
        sys.exit(uninstall())
    if arg == "--status":
        sys.exit(status())
    sys.exit(escuchar(solo_test=(arg == "--test")))
