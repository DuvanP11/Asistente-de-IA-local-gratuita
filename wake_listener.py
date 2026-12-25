"""
Wake-word listener for J.A.R.V.I.S. — Mark XXXIX.

Runs invisibly in the background. Listens for "Despierta" (and close variants),
then launches Mark-XXXIX.bat. Pauses itself while Mark-XXXIX is running, so it
does not fight for the microphone.

Detection is 100% offline via Vosk (no audio leaves the machine).
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import psutil
import sounddevice as sd
import vosk

try:
    import win32con
    import win32gui
    _WIN32_OK = True
except Exception:
    _WIN32_OK = False

BASE_DIR     = Path(__file__).resolve().parent
MODEL_PATH   = BASE_DIR / "wake_model"
LAUNCH_BAT   = BASE_DIR / "Mark-XXXIX.bat"
LOG_PATH     = BASE_DIR / "wake_listener.log"

SAMPLE_RATE  = 16000
BLOCK_SIZE   = 8000   # bytes per block read

# Phrases that trigger the wake. Matched after Unicode-stripping accents and lowercasing.
WAKE_PHRASES = [
    "despierta",
    "despiertate",
    "despierta jarvis",
    "jarvis despierta",
    "yarvis despierta",       # Vosk often hears "yarvis" / "llarvis"
    "llarvis despierta",
    "buenos dias jarvis",
    "hola jarvis",
]

# Restrict the recognizer's vocabulary to only what matters. This *massively*
# improves accuracy and reduces false positives.
GRAMMAR = json.dumps(
    [
        "despierta",
        "despiertate",
        "jarvis",
        "yarvis",
        "llarvis",
        "buenos",
        "dias",
        "hola",
        "[unk]",
    ],
    ensure_ascii=False,
)

# After triggering, ignore audio for this many seconds (lets JARVIS start and
# avoids re-triggering on JARVIS's own greeting if it bleeds through the mic).
COOLDOWN_AFTER_LAUNCH = 12.0

# When JARVIS is running, poll this often to see if it has closed.
RUNNING_POLL_INTERVAL = 2.0

# Clap detection — picks up sharp transients (claps, snaps) as a second wake mode.
# These thresholds are tuned for int16 PCM at 16 kHz. If you find it too sensitive
# or not sensitive enough, tweak CLAP_PEAK_THRESHOLD up/down.
import struct as _struct
CLAP_PEAK_THRESHOLD = 12000   # absolute amplitude (max ~32767 for int16)
CLAP_DETECTION_ENABLED = True


def _block_peak_amplitude(raw_pcm: bytes) -> int:
    """Return the max abs amplitude of an int16-LE PCM block. Pure stdlib, fast."""
    if not raw_pcm:
        return 0
    # struct.unpack is plenty fast for our 8 KB blocks (~8000 samples → 16 KB).
    samples = _struct.unpack(f"<{len(raw_pcm)//2}h", raw_pcm)
    return max(abs(s) for s in samples)


def log(msg: str) -> None:
    """Append a timestamped line to the log file. Never raises."""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}\n")
    except Exception:
        pass


def normalize(text: str) -> str:
    """Lowercase + strip accents."""
    text = text.lower().strip()
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text


def is_jarvis_running() -> bool:
    """True if a Mark-XXXIX python process is alive."""
    for p in psutil.process_iter(attrs=["name", "cmdline"]):
        try:
            cmdline = p.info.get("cmdline") or []
            joined = " ".join(str(c) for c in cmdline).lower()
            if "mark-xxxix" in joined and "main.py" in joined:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _find_jarvis_hwnd():
    """Return the JARVIS top-level window handle, or None."""
    if not _WIN32_OK:
        return None
    found: list[int] = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            up = title.upper()
            if "FLUX" in up or "NOVA" in up or "JARVIS" in up or "MARK XXXIX" in up:
                found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass
    return found[0] if found else None


def _force_to_front(hwnd: int) -> None:
    """Best-effort bring-to-foreground that works around Windows focus rules."""
    if not _WIN32_OK:
        return
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        # Topmost flip-flop is the canonical workaround for SetForegroundWindow restrictions.
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    except Exception as exc:
        log(f"force_to_front error: {exc!r}")


def _wait_and_focus_jarvis(timeout: float = 20.0) -> None:
    """Background task: wait until the JARVIS window appears, then focus it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = _find_jarvis_hwnd()
        if hwnd:
            _force_to_front(hwnd)
            log(f"JARVIS window brought to front (hwnd={hwnd}).")
            return
        time.sleep(0.4)
    log("JARVIS window not found within focus-timeout.")


def launch_jarvis() -> None:
    """Fire-and-forget launch of Mark-XXXIX.bat, then bring the GUI to front."""
    try:
        # CREATE_NO_WINDOW = 0x08000000  → no flashing cmd window
        subprocess.Popen(
            ["cmd.exe", "/c", str(LAUNCH_BAT)],
            cwd=str(BASE_DIR),
            creationflags=0x08000000,
        )
        log("Launched Mark-XXXIX.bat")
    except Exception as exc:
        log(f"Failed to launch: {exc!r}")
        return

    # Spin a side thread to bring the GUI window to the foreground once it appears.
    threading.Thread(target=_wait_and_focus_jarvis, daemon=True).start()


def matches_wake(text: str) -> bool:
    norm = normalize(text)
    if not norm:
        return False
    return any(phrase in norm for phrase in WAKE_PHRASES)


def run() -> None:
    if not MODEL_PATH.exists():
        log(f"Model not found at {MODEL_PATH}")
        sys.exit(1)
    if not LAUNCH_BAT.exists():
        log(f"Launcher not found at {LAUNCH_BAT}")
        sys.exit(1)

    log("Loading Vosk model...")
    model = vosk.Model(str(MODEL_PATH))
    recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)
    recognizer.SetWords(False)

    audio_q: "queue.Queue[bytes]" = queue.Queue()

    def audio_callback(indata, frames, time_info, status):
        if status:
            log(f"Audio status: {status}")
        audio_q.put(bytes(indata))

    last_trigger_at = 0.0
    log("Wake listener active. Listening for 'Despierta'...")

    while True:
        # If JARVIS is already running, release the mic and wait.
        if is_jarvis_running():
            log("JARVIS is running. Pausing listener.")
            while is_jarvis_running():
                time.sleep(RUNNING_POLL_INTERVAL)
            log("JARVIS closed. Resuming listener.")
            # Reset recognizer state after the pause.
            recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)

        try:
            with sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_SIZE,
                dtype="int16",
                channels=1,
                callback=audio_callback,
            ):
                while not is_jarvis_running():
                    try:
                        data = audio_q.get(timeout=1.0)
                    except queue.Empty:
                        continue

                    # In cooldown? Drain audio without processing.
                    if time.time() - last_trigger_at < COOLDOWN_AFTER_LAUNCH:
                        continue

                    # --- Clap detector: short-circuit on a single sharp transient. ---
                    if CLAP_DETECTION_ENABLED:
                        try:
                            peak = _block_peak_amplitude(data)
                        except Exception:
                            peak = 0
                        if peak >= CLAP_PEAK_THRESHOLD:
                            log(f"Clap detected (peak={peak}). Triggering wake.")
                            launch_jarvis()
                            last_trigger_at = time.time()
                            recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)
                            continue

                    if recognizer.AcceptWaveform(data):
                        result = json.loads(recognizer.Result())
                        text = result.get("text", "")
                    else:
                        partial = json.loads(recognizer.PartialResult())
                        text = partial.get("partial", "")

                    if text and matches_wake(text):
                        log(f"Wake detected on: {text!r}")
                        launch_jarvis()
                        last_trigger_at = time.time()
                        # Reset recognizer so the trigger phrase doesn't linger.
                        recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE, GRAMMAR)
        except Exception as exc:
            log(f"Stream error: {exc!r}. Retrying in 3s...")
            time.sleep(3)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        log("Interrupted by user.")
    except Exception as exc:
        log(f"Fatal: {exc!r}")
        raise
